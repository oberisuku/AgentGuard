"""Budgeted independent rechecks. Pure planning logic, no Hub actions or authorization."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from graphlib import TopologicalSorter
from math import comb
from random import Random
from typing import Callable


STRATEGIES = ('random', 'fixed', 'frozen', 'adaptive')


@dataclass(frozen=True)
class Node:
    key: str
    batch: str
    channel: str
    cost: int


def impacts(keys, report):
    """Count distinct delivered cells reachable from each input, including indirect paths."""
    reach = {key: set() for key in keys}
    if reach.keys() & report.keys():
        raise ValueError('overlapping input and report IDs')
    parents = {key: set(values) for key, values in report.items()}
    if any(values - reach.keys() - parents.keys() for values in parents.values()):
        raise ValueError('unknown input')
    for key in reversed(tuple(TopologicalSorter(parents).static_order())):
        if key not in parents:
            continue
        if not parents[key]:
            raise ValueError('empty report cell')
        for parent in parents[key]:
            reach.setdefault(parent, set()).update({key} | reach.get(key, set()))
    if not all(reach.values()):
        raise ValueError('unconnected calculation')
    return {key: len(reach[key]) for key in reach if key not in parents}


def fit(samples):
    """Histogram of wrong results per (source channel, batch size), with add-one smoothing."""
    groups = {}
    for channel, size, wrong in samples:
        if type(size) is not int or not 1 <= size <= 64 or type(wrong) is not int or not 0 <= wrong <= size:
            raise ValueError('invalid calibration batch')
        counts = groups.setdefault((channel, size), [1] * (size + 1))
        counts[wrong] += 1
    return {key: tuple(counts) for key, counts in groups.items()}


def risk(counts, checked, hits):
    """Predict an unchecked error under exchangeability within a batch, without replacement."""
    size = len(counts) - 1
    if not 0 <= hits <= checked < size or any(type(x) is not int or x <= 0 for x in counts):
        raise ValueError('invalid posterior inputs')
    # The common hypergeometric denominator C(size, checked) cancels in normalization.
    weights = [n * comb(k, hits) * comb(size - k, checked - hits) for k, n in enumerate(counts)]
    remaining = sum(w * (k - hits) for k, w in enumerate(weights))
    return remaining / (sum(weights) * (size - checked))


def schedule(nodes: list[Node], impact: dict[str, int], model: dict, budget: int,
             strategy: str, verify: Callable[[str], bool], *, seed: str, objectives=None):
    """The verifier sees only the selected ID and returns whether independent replay disagrees."""
    pending = {node.key: node for node in nodes}
    if objectives is not None and (strategy != 'adaptive' or objectives.keys != pending.keys()):
        raise ValueError('multi-objective scheduling requires matching adaptive checks')
    if len(nodes) != len(pending) or strategy not in STRATEGIES or type(budget) is not int or budget < 0:
        raise ValueError('invalid scheduling request')
    sizes = Counter(node.batch for node in nodes)
    channels = {}
    for node in nodes:
        if (type(node.cost) is not int or node.cost < 1 or
                type(impact.get(node.key)) is not int or impact[node.key] < 1 or
                channels.setdefault(node.batch, node.channel) != node.channel):
            raise ValueError('invalid recheck metadata')
    learned = strategy in ('adaptive', 'frozen')
    priors = {}
    if learned:
        for batch, size in sizes.items():
            counts = model.get((channels[batch], size))
            if not counts or len(counts) != size + 1:
                raise ValueError('missing matched calibration data')
            priors[batch] = counts
    probabilities = {batch: risk(counts, 0, 0) for batch, counts in priors.items()}
    checked, hits = defaultdict(int), defaultdict(int)
    rng, trace, left = Random(seed), [], budget

    def priority(n):
        return probabilities.get(n.batch, 1) * impact[n.key] / n.cost

    while left:
        feasible = [node for node in pending.values() if node.cost <= left]
        if not feasible:
            break
        detail = {}
        if objectives is not None:
            node, detail = objectives.choose(pending, priors, checked, hits, left)
        elif strategy == 'random':
            node = rng.choice(feasible)
        else:
            node = min(feasible, key=lambda n: (-priority(n), n.key))
        key, batch = node.key, node.batch
        before = probabilities.get(batch)
        score = detail.pop('priority') if detail else priority(node) if strategy != 'random' else None
        del pending[key]
        left -= node.cost
        mismatch = verify(key)
        if type(mismatch) is not bool:
            raise ValueError('independent verification requires a definite outcome')
        checked[batch] += 1
        hits[batch] += int(mismatch)
        remaining = checked[batch] < sizes[batch]
        if strategy == 'adaptive' and remaining:
            probabilities[batch] = risk(priors[batch], checked[batch], hits[batch])
        trace.append(dict(node=key, batch=batch, cost=node.cost, left=left, mismatch=mismatch,
                          impact=impact[key], priority=score, risk_before=before,
                          risk_after=probabilities.get(batch) if remaining else None, **detail))
    return trace
