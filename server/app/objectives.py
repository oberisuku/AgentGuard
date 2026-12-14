"""D10-B. Budgeted recheck selection over declared local and successor dependencies."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter
from math import comb, prod
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .dependencies import ordered


Name = Annotated[str, Field(min_length=1, max_length=100, pattern=r'\S')]
Weight = Annotated[int, Field(strict=True, ge=0, le=1000)]


class Successor(BaseModel):
    """Local planning labels only. They are never resolved as Hub task IDs."""
    model_config = ConfigDict(extra='forbid')
    id: Name
    inputs: list[Name] = Field(default_factory=list, max_length=32)
    after: list[Name] = Field(default_factory=list, max_length=32)

    @model_validator(mode='after')
    def dependencies(self):
        if not self.inputs and not self.after:
            raise ValueError('a successor must consume a result or depend on another successor')
        if any(len(keys) != len(set(keys)) for keys in (self.inputs, self.after)):
            raise ValueError('duplicate successor dependency')
        return self


class Policy(BaseModel):
    model_config = ConfigDict(extra='forbid')
    completion: Weight
    propagation: Weight
    future: Weight
    successors: list[Successor] = Field(default_factory=list, max_length=32)
    discover: bool = Field(default=False, strict=True)

    def compile(self, graph, keys):
        keys = frozenset(keys)
        if self.discover and (not self.future or not (self.completion + self.propagation)):
            raise ValueError('discovery requires both a future weight and a local fallback')
        if not self.completion + self.propagation + self.future or (self.future and not self.successors and not self.discover):
            raise ValueError('supply objective weights and declare any weighted successors')
        cells = {}
        for node in ordered(graph):
            if node.id in keys:
                cells[node.id] = frozenset([node.id])
            elif node.kind == 'bundle':
                parents = frozenset().union(*(cells.get(k, ()) for k in node.depends_on))
                if parents:
                    cells[node.id] = parents
        tasks = {task.id: task for task in self.successors}
        if len(tasks) != len(self.successors):
            raise ValueError('duplicate successor ID')
        for task in tasks.values():
            if set(task.inputs) - cells.keys() or set(task.after) - tasks.keys():
                raise ValueError('unknown successor or input outside recheck coverage')
        future = {}
        try:
            for key in TopologicalSorter({k: t.after for k, t in tasks.items()}).static_order():
                task = tasks[key]
                future[key] = frozenset().union(*(cells[k] for k in task.inputs),
                                                *(future[k] for k in task.after))
        except CycleError:
            raise ValueError('cyclic successor graph') from None
        weights = (self.completion, self.propagation, self.future if future else 0)
        return Objectives(keys, cells, future, tuple(w / sum(weights) for w in weights))


def clean_probabilities(counts, checked, hits):
    """P(k specific remaining fields are all correct | observed batch), for every k."""
    size = len(counts) - 1
    left = size - checked
    posterior = [(n - hits, freq * comb(n, hits) * comb(size - n, checked - hits))
                 for n, freq in enumerate(counts) if hits <= n <= left + hits]
    total = sum(w for _, w in posterior)
    return [sum(w * comb(left - wrong, k) for wrong, w in posterior) / (total * comb(left, k))
            for k in range(left + 1)]


@dataclass(frozen=True)
class Objectives:
    keys: frozenset
    cells: dict
    future: dict
    weights: tuple

    def exposure(self, trace):
        """Observed divergence and unverified dependencies are distinct, possibly overlapping sets."""
        bad = {s['node'] for s in trace if s['mismatch']}
        unchecked = self.keys - {s['node'] for s in trace}
        return dict(total=len(self.future),
                    divergent=[k for k, inputs in self.future.items() if inputs & bad],
                    unchecked=[k for k, inputs in self.future.items() if inputs & unchecked])

    def choose(self, pending, priors, checked, hits, left):
        """Reverse greedy budget allocation. Replan after each actual observation.

        A covered field is assumed corrected if necessary. The loss of dropping a
        check is the added chance of leaving at least one wrong input in each
        affected group. Within a batch use the joint hypergeometric posterior.
        """
        batch = {k: n.batch for k, n in pending.items()}
        q = {b: clean_probabilities(priors[b], checked[b], hits[b]) for b in set(batch.values())}
        groups = [(self.keys, self.weights[0])]
        for records, weight in ((self.cells, self.weights[1]), (self.future, self.weights[2])):
            if weight:
                groups.extend((deps, weight / len(records)) for deps in records.values())
        chosen = {k: n for k, n in pending.items() if n.cost <= left}
        cost = sum(n.cost for n in chosen.values())
        while True:
            excluded = pending.keys() - chosen.keys()
            losses = dict.fromkeys(chosen, 0.0)
            for deps, weight in groups:
                candidates = deps & chosen.keys()
                if not candidates or not weight:
                    continue
                unverified = Counter(batch[k] for k in deps & excluded)
                clean = prod(q[b][count] for b, count in sorted(unverified.items()))
                for key in candidates:
                    b = batch[key]
                    count = unverified[b]
                    losses[key] += weight * clean * (1 - q[b][count + 1] / q[b][count])
            ranking = sorted(chosen, key=lambda k: (-losses[k] / chosen[k].cost, k))
            if cost <= left:
                key = ranking[0]
                return chosen[key], dict(priority=losses[key] / chosen[key].cost,
                                         future_tasks=sum(key in deps for deps in self.future.values()),
                                         planned=len(chosen))
            cost -= chosen.pop(ranking[-1]).cost
