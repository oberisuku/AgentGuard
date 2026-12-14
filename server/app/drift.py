"""Sequential comparison of channel-specific and pooled recheck predictions.

Offline only. A completed task can change the model for the next task.
"""
from __future__ import annotations

from collections import Counter
from math import isfinite, log, log1p

from .recheck import risk


def pool(model):
    """Combine D05-B histograms by batch size, applying add-one smoothing only once."""
    if not model:
        raise ValueError('empty model')
    totals = {}
    for (_, size), counts in model.items():
        if type(size) is not int or not 1 <= size <= 64 or len(counts) != size + 1:
            raise ValueError('invalid batch histogram')
        risk(counts, 0, 0)  # Validate the fitted counts before processing observations.
        total = totals.setdefault(size, [1] * (size + 1))
        for i, count in enumerate(counts):
            total[i] += count - 1
    return {key: tuple(totals[key[1]]) for key in model}


def log_ratio(nodes, trace, historical, pooled):
    """Log likelihood of the same observed sequence under pooled vs historical priors."""
    by_key = {n.key: n for n in nodes}
    sizes = Counter(n.batch for n in nodes)
    channels = {}
    if len(by_key) != len(nodes) or any(channels.setdefault(n.batch, n.channel) != n.channel for n in nodes):
        raise ValueError('inconsistent task metadata')
    checked, hits = Counter(), Counter()
    evidence = 0.0
    for step in trace:
        node = by_key.pop(step['node'], None)
        mismatch = step['mismatch']
        if node is None or type(mismatch) is not bool or step['batch'] != node.batch:
            raise ValueError('invalid or repeated observation')
        batch = node.batch
        key = (node.channel, sizes[batch])
        # Condition only on preceding observations in this batch, including for the
        # model which did not choose this particular check.
        p = risk(historical[key], checked[batch], hits[batch])
        q = risk(pooled[key], checked[batch], hits[batch])
        evidence += log(q) - log(p) if mismatch else log1p(-q) - log1p(-p)
        checked[batch] += 1
        hits[batch] += int(mismatch)
    return evidence


class DriftGuard:
    """Two directional CUSUM tests with a reset on transition. One instance per stream."""

    def __init__(self, model, *, evidence_ratio):
        if not isfinite(evidence_ratio) or evidence_ratio <= 1:
            raise ValueError('evidence ratio must exceed one')
        self.threshold = log(evidence_ratio)
        self.historical = {key: tuple(counts) for key, counts in model.items()}
        self.pooled = pool(self.historical)
        self.mode = 'adaptive'
        self.score = 0.0

    def observe(self, nodes, trace):
        """Only use the chosen checks. Do not consume task labels or the unchosen arm."""
        delta = log_ratio(nodes, trace, self.historical, self.pooled)
        before = self.mode
        change = delta if before == 'adaptive' else -delta
        accumulated = max(0.0, self.score + change)
        if accumulated >= self.threshold:
            self.mode = 'pooled' if before == 'adaptive' else 'adaptive'
            self.score = 0.0
        else:
            self.score = accumulated
        return dict(mode=before, next_mode=self.mode, observed=len(trace),
                    log_ratio=delta, accumulated=accumulated)
