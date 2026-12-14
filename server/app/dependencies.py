"""Contract-scoped, deterministic recovery of intermediate calculations."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from decimal import Decimal, localcontext
from graphlib import CycleError, TopologicalSorter
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


AGGREGATES = frozenset(('sum', 'count', 'min', 'max', 'median', 'sum_product', 'shortfall'))


class DependencyNode(BaseModel):
    model_config = ConfigDict(extra='forbid')
    id: str = Field(min_length=1, max_length=100)
    kind: Literal['file', 'json', 'csv', 'sum', 'count', 'min', 'max', 'median', 'sum_product', 'shortfall', 'bundle']
    evidence_id: str | None = Field(default=None, min_length=1, max_length=100)
    selector: str = Field(default='', max_length=500)
    depends_on: list[str] = Field(default_factory=list, max_length=16)

    @model_validator(mode='after')
    def check_node(self):
        if not self.id.strip() or len(set(self.depends_on)) != len(self.depends_on):
            raise ValueError('invalid dependency ID or duplicate edge')
        if self.kind in ('file', 'json', 'csv'):
            if not self.evidence_id or self.depends_on:
                raise ValueError('source nodes require only a file evidence ID and selector')
            if self.kind == 'file' and self.selector:
                raise ValueError('whole file nodes do not take a selector')
            if self.kind == 'csv' and not self.selector.strip():
                raise ValueError('CSV requires an exact header')
            if self.kind == 'json' and self.selector and (
                    not self.selector.startswith('/') or re.search(r'~(?![01])', self.selector)):
                raise ValueError('invalid JSON pointer')
        elif self.evidence_id is not None or self.selector or not self.depends_on:
            raise ValueError('calculations must reference existing nodes')
        return self


def ordered(nodes):
    by_id = {node.id: node for node in nodes}
    try:
        keys = TopologicalSorter({n.id: n.depends_on for n in nodes}).static_order()
        return [by_id[key] for key in keys]
    except (CycleError, KeyError):
        raise ValueError('cyclic or unknown dependency') from None


def validate_graph(nodes, requirements):
    if not nodes:
        return
    files = {r.id: r for r in requirements if r.source == 'file'}
    ids = {n.id: n for n in nodes}
    if len(ids) != len(nodes) or {n.evidence_id for n in nodes if n.evidence_id} != set(files):
        raise ValueError('use unique node IDs and cover every file requirement')
    for node in ordered(nodes):
        if node.evidence_id:
            spec = files[node.evidence_id]
            if not spec.input_id or (node.kind != 'file' and not spec.include_text):
                raise ValueError('pin inputs and explicitly enable text for field extraction')
        if node.kind in AGGREGATES:
            columns = [ids[k] for k in node.depends_on]
            size = 2 if node.kind == 'sum_product' else 1
            if (len(columns) != size or columns[0].kind not in ('csv', 'json') or
                    len({(c.evidence_id, c.kind) for c in columns}) != 1 or
                    len({c.selector for c in columns}) != size):
                raise ValueError('use distinct columns from the same structured input')


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def fingerprint(value):
    return digest(json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode())


def unique_object(items):
    if len(dict(items)) != len(items):
        raise ValueError('duplicate JSON key')
    return dict(items)


def parse(kind, raw):
    if len(raw) > 8192 or b'\0' in raw:
        raise ValueError('outside host evidence bounds')
    text = raw.decode('utf-8-sig')
    if kind == 'json':
        return json.loads(text, object_pairs_hook=unique_object, parse_float=Decimal,
                          parse_constant=reject_constant)
    rows = csv.reader(io.StringIO(text, newline=''), strict=True)
    header = next(rows, [])
    if not header or not all(k.strip() for k in header) or len(set(header)) != len(header):
        raise ValueError('invalid header')
    columns = {key: [] for key in header}
    for row in rows:
        if len(row) != len(header):
            raise ValueError('ragged CSV')
        for key, value in zip(header, row):
            columns[key].append(value)
    return columns


def reject_constant(_):
    raise ValueError('non-finite JSON number')


def typed(value):
    # Preserve JSON types and exact decimal values without a binary float round trip.
    if isinstance(value, dict):
        return ['object', [[key, typed(item)] for key, item in sorted(value.items())]]
    if isinstance(value, list):
        return ['array', [typed(item) for item in value]]
    return [type(value).__name__, str(value)]


def _decimal(item):
    if not re.fullmatch(r'-?[0-9]{1,32}(?:\.[0-9]{1,32})?', str(item)):
        raise ValueError('invalid decimal')
    return Decimal(str(item))


def aggregate(kind, items, *others):
    if not isinstance(items, list) or kind not in AGGREGATES or len(others) != int(kind == 'sum_product'):
        raise ValueError('expected a column or array')
    if kind == 'count':
        return len(items)
    # Two 64-digit factors plus at most four carry digits for the 8 KiB input.
    with localcontext() as ctx:
        ctx.prec = 136
        numbers = [_decimal(item) for item in items]
        if kind == 'sum':
            value = sum(numbers, Decimal(0))
        elif kind == 'shortfall':
            if len(numbers) != 2 or min(numbers) < 0:
                raise ValueError('expected nonnegative demand and inventory')
            value = max(Decimal(0), numbers[0] - numbers[1])
        elif kind == 'sum_product':
            if not items or not isinstance(others[0], list) or len(others[0]) != len(items):
                raise ValueError('expected two non-empty, aligned columns')
            value = sum((a * _decimal(b) for a, b in zip(numbers, others[0])), Decimal(0))
        elif kind == 'median':
            if not numbers:
                raise ValueError('empty median')
            numbers.sort()
            size = len(numbers)
            value = (numbers[(size - 1) // 2] + numbers[size // 2]) / 2
        else:
            value = min(numbers) if kind == 'min' else max(numbers)
        return format(value, 'f')


def _anchor(scope, node, inputs, output):
    return fingerprint(['d05-v1', scope, node.id, node.kind, node.depends_on, inputs, output])


def pin(nodes, baseline, scope):
    """Create independent references once, while verified original inputs are available."""
    return {node.id: _anchor(scope, node, baseline[node.id]['inputs'], baseline[node.id]['digest'])
            for node in nodes if node.depends_on and node.id in baseline}


def _integrity(node, prior, signature, anchors, scope):
    if not isinstance(prior, dict):
        return 'cache_missing'
    if prior.get('inputs') != signature:
        return 'input_changed'
    value = prior.get('value')
    if type(value) is not (int if node.kind == 'count' else str):
        return 'value_mismatch'
    if node.kind == 'bundle' and value != signature:
        return 'value_mismatch'
    try:
        output = fingerprint(value)
    except ValueError:
        return 'value_mismatch'
    if output != prior.get('digest'):
        return 'value_mismatch'
    if not isinstance(anchors, dict) or node.id not in anchors or scope is None:
        return 'reference_missing'
    if anchors[node.id] != _anchor(scope, node, signature, output):
        return 'reference_mismatch'
    return 'verified'


def evaluate(nodes, sources, baseline=None, *, anchors=None, scope=None):
    """Sources map evidence IDs to (verified whole-file hash, optional bytes).
    Only Hub-computed values from the original pinned run can be reused.
    """
    from .planning import pointer

    values, parsed, results, rows = {}, {}, {}, []
    for node in ordered(nodes):
        key, kind = node.id, node.kind
        prior = baseline.get(key) if isinstance(baseline, dict) else None
        parents = node.depends_on
        row = dict(id=key, kind=kind, depends_on=parents, status='blocked')
        rows.append(row)
        try:
            if node.evidence_id:
                row['evidence_id'] = node.evidence_id
                sha, raw = sources[node.evidence_id]
                if kind == 'file':
                    signature = sha
                else:
                    cache_key = (node.evidence_id, kind)
                    if cache_key not in parsed:
                        parsed[cache_key] = parse(kind, raw)
                    doc = parsed[cache_key]
                    selected = doc[node.selector] if kind == 'csv' else pointer(doc, node.selector)
                    values[key] = selected
                    signature = fingerprint(typed(selected))
                results[key] = {'digest': signature}
                row['status'] = 'unchanged' if prior == results[key] else 'changed'
            else:
                signature = fingerprint([[p, results[p]['digest']] for p in parents])
                if baseline is not None:
                    row['integrity'] = _integrity(node, prior, signature, anchors, scope)
                if row.get('integrity') == 'verified':
                    results[key] = prior
                    row['status'] = 'reused'
                else:
                    value = signature if kind == 'bundle' else aggregate(kind, *(values[p] for p in parents))
                    results[key] = dict(inputs=signature, digest=fingerprint(value), value=value)
                    row['status'] = 'recomputed'
                if kind != 'bundle':
                    row['value'] = results[key]['value']
        except (KeyError, IndexError, TypeError, ValueError, csv.Error, RecursionError, ArithmeticError):
            row['reason'] = 'source_unavailable' if node.evidence_id else 'invalid_or_missing_input'
    return results, rows


def seed(contract, inputs):
    versions = {item.id: item.sha256 for item in contract.inputs}
    policy = contract.verification
    sources = {spec.id: (versions[spec.input_id], inputs[spec.input_id]) for spec in policy.requirements
               if spec.source == 'file' and spec.input_id in inputs and
               digest(inputs[spec.input_id]) == versions[spec.input_id]}
    result, _ = evaluate(policy.dependency_graph, sources)
    return result if len(result) == len(policy.dependency_graph) else {}


def recover(policy, baseline, facts, raw_files, *, anchors=None, scope=None, verified=None):
    """Compare only verified, complete host observations to the pinned baseline."""
    if not isinstance(baseline, dict) or not baseline:
        return dict(mode='strict', reason='baseline_unavailable', nodes=[])
    sources, versions = {}, {}
    for spec in policy.requirements:
        if spec.source != 'file':
            continue
        fact = facts.get(spec.id)
        if not fact or fact['status'] not in ('ok', 'conflict'):
            continue
        value = fact['value']
        sha = value.get('sha256')
        if not value.get('exists') or not sha:
            continue
        versions.setdefault(spec.input_id, set()).add(sha)
        raw = raw_files.get(spec.id)
        if raw is not None and (digest(raw) != sha or len(raw) != value['bytes']):
            return dict(mode='strict', reason='inconsistent_bytes', nodes=[])
        sources[spec.id] = (sha, raw)
    if any(len(group) > 1 for group in versions.values()):
        return dict(mode='strict', reason='source_disagreement', nodes=[])
    results, rows = evaluate(policy.dependency_graph, sources, baseline, anchors=anchors, scope=scope)
    if len(results) != len(policy.dependency_graph):
        return dict(mode='strict', reason='incomplete_evidence', nodes=[])
    if verified is not None:
        verified.update(results)
    return dict(mode='selective', nodes=rows)
