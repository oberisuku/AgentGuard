"""Contract-bound D07 shadow checks. No file I/O, writes to artifacts, or authorization."""
from __future__ import annotations

from collections import Counter
import csv
from decimal import Decimal
from fractions import Fraction
import io
import json
import re
from statistics import median
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import dependencies as dag
from . import recheck
from . import lineage
from .drift import DriftGuard
from .objectives import Policy as ObjectivePolicy
from .permission_reviews import one


INVALID_EVIDENCE = (KeyError, IndexError, TypeError, ValueError, csv.Error, RecursionError, ArithmeticError)


class Target(BaseModel):
    model_config = ConfigDict(extra='forbid')
    node_id: str = Field(min_length=1, max_length=100)
    artifact_id: str = Field(min_length=1, max_length=200)
    pointer: str = Field(max_length=500)

    @model_validator(mode='after')
    def valid(self):
        if self.pointer and (not self.pointer.startswith('/') or re.search(r'~(?![01])', self.pointer)):
            raise ValueError('invalid report pointer')
        return self


Frequency = Annotated[int, Field(strict=True, ge=0, le=1_000_000)]


class RepairLimits(BaseModel):
    model_config = ConfigDict(extra='forbid')
    max_attempts: int = Field(strict=True, ge=1, le=4)
    max_cost: int = Field(strict=True, ge=1, le=132)


class LiveRecheck(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    targets: list[Target] = Field(min_length=1, max_length=32)
    budget: int = Field(strict=True, ge=0, le=32)
    calibration: dict[str, list[Frequency]] = Field(default_factory=dict, max_length=12)
    evidence_ratio: float | None = Field(default=None, gt=1, le=1e12)
    repair: RepairLimits | None = None
    objectives: ObjectivePolicy | None = None

    def compile_objectives(self, graph):
        if self.objectives is None:
            return None
        if not self.calibration:
            raise ValueError('multi-objective scheduling requires explicit calibration')
        return self.objectives.compile(graph, [t.node_id for t in self.targets])

    def validate_graph(self, graph):
        by_id = {n.id: n for n in graph}
        if (len({t.node_id for t in self.targets}) != len(self.targets) or
                len({(t.artifact_id, t.pointer) for t in self.targets}) != len(self.targets)):
            raise ValueError('use distinct checks and output fields')
        sizes = Counter()
        for target in self.targets:
            node = by_id.get(target.node_id)
            if not node or node.kind not in dag.AGGREGATES:
                raise ValueError('recheck requires a numeric aggregate')
            sizes[by_id[node.depends_on[0]].evidence_id] += 1
        if self.calibration and (sizes.keys() != self.calibration.keys() or any(
                len(self.calibration[key]) != size + 1 or not sum(self.calibration[key])
                for key, size in sizes.items())):
            raise ValueError('histograms must cover every selected source and batch size')
        if self.evidence_ratio is not None and not self.calibration:
            raise ValueError('drift monitoring requires explicit calibration')
        self.compile_objectives(graph)


def _number(value):
    if type(value) not in (Decimal, int, str) or len(str(value)) > 136:
        raise ValueError('invalid numeric value')
    number = Decimal(value)
    if not number.is_finite() or abs(number.as_tuple().exponent) > 128:
        raise ValueError('numeric value outside recheck range')
    return Fraction(number)


def _json(raw):
    return json.loads(raw.decode('utf-8-sig'), parse_float=Decimal, parse_int=Decimal,
                      parse_constant=dag.reject_constant, object_pairs_hook=dag.unique_object)


def claims(config, artifacts):
    """Keep only exact numeric fingerprints of the submitted JSON fields."""
    from .planning import pointer

    documents, result = {}, {}
    for target in config.targets:
        if target.artifact_id not in documents:
            documents[target.artifact_id] = _json(artifacts[target.artifact_id])
        value = pointer(documents[target.artifact_id], target.pointer)
        if type(value) is not Decimal:
            raise ValueError('expected a numeric JSON field')
        result[target.node_id] = dag.fingerprint(str(_number(value)))
    return result


def _column(source, raw):
    from .planning import pointer

    if source.kind == 'csv':
        rows = csv.DictReader(io.StringIO(raw.decode('utf-8-sig'), newline=''), strict=True)
        if not rows.fieldnames or rows.fieldnames.count(source.selector) != 1:
            raise ValueError('missing or ambiguous column')
        items = [row[source.selector] for row in rows]
    else:
        items = pointer(_json(raw), source.selector)
    if not isinstance(items, list):
        raise ValueError('expected a column')
    return items


def independent(source, kind, raw, second=None):
    """Replay using rational arithmetic, without the DAG parser or its projections."""
    items = _column(source, raw)
    if kind == 'count':
        return Fraction(len(items))
    numbers = [_number(v) for v in items]
    if kind == 'sum':
        return sum(numbers, Fraction())
    if kind == 'shortfall':
        if len(numbers) != 2 or any(n < 0 for n in numbers):
            raise ValueError('expected nonnegative demand and inventory')
        demand, stock = numbers
        return demand - stock if demand > stock else Fraction(0)
    if kind == 'sum_product':
        if second is None or (second.kind, second.evidence_id) != (source.kind, source.evidence_id):
            raise ValueError('expected two columns from one source')
        other = _column(second, raw)
        if not items or len(other) != len(items):
            raise ValueError('unaligned inputs')
        return sum((n * _number(v) for n, v in zip(numbers, other)), Fraction())
    return {'min': min, 'max': max, 'median': median}[kind](numbers)


def replay(columns, kind, files):
    first, *rest = columns
    return independent(first, kind, files[first.evidence_id], *rest)


def prepare(graph, config):
    by_id = {n.id: n for n in graph}
    nodes, sources = [], {}
    for target in config.targets:
        node = by_id[target.node_id]
        source = by_id[node.depends_on[0]]
        sources[node.id] = tuple(by_id[key] for key in node.depends_on)
        nodes.append(recheck.Node(node.id, source.evidence_id, source.evidence_id, 1))
    # Each mapped field counts once, plus its distinct downstream bundle nodes.
    reach = {n.id: set() for n in graph}
    for n in reversed(dag.ordered(graph)):
        for parent in n.depends_on:
            reach[parent].update({n.id} | reach[n.id])
    return nodes, sources, {n.key: 1 + len(reach[n.key]) for n in nodes}


async def observe(db, row, raw_files, recovery):
    """Use the caller's write transaction. At most one observation per verification case."""
    policy = row['contract'].verification
    config = policy.recheck
    state = row['state']
    if 'recheck_result' in state or not config.budget:
        return
    if not state.get('recheck_claims'):
        return
    nodes, sources, impact = prepare(policy.dependency_graph, config)
    values = {n['id']: n['value'] for n in recovery['nodes'] if 'value' in n}
    kinds = {n.id: n.kind for n in policy.dependency_graph}
    model = {(key, len(freq) - 1): tuple(x + 1 for x in freq) for key, freq in config.calibration.items()}
    mode = 'adaptive' if model else 'fixed'
    scope = (row['task_id'], row['contract_id'], row['session_id'], row['actor'])
    guard = None
    if config.evidence_ratio is not None:
        guard = DriftGuard(model, evidence_ratio=config.evidence_ratio)
        previous = await one(db, '''SELECT mode, score FROM verification_recheck_streams
            WHERE task_id=? AND contract_id=? AND session_id=? AND actor=?''', scope)
        if previous:
            guard.mode, guard.score = previous['mode'], previous['score']
        mode = guard.mode
        if mode == 'pooled':
            model = guard.pooled

    findings = {}

    def verify(key):
        actual = replay(sources[key], kinds[key], raw_files)
        artifact = dag.fingerprint(str(actual)) != state['recheck_claims'][key]
        hub = actual != _number(values[key])
        findings[key] = dict(artifact_mismatch=artifact, hub_mismatch=hub)
        return artifact or hub

    objectives = config.compile_objectives(policy.dependency_graph)
    discovery = None
    if objectives and config.objectives.discover:
        report = await lineage.discover(db, row['task_id'], row['run_id'])
        objectives, discovery = lineage.integrate(config.objectives, objectives, report)
    trace = recheck.schedule(nodes, impact, model, config.budget,
                             'fixed' if mode == 'fixed' else 'adaptive', verify, seed=row['id'],
                             objectives=objectives)
    transition = guard.observe(nodes, trace) if guard else None
    if guard:
        await db.execute('''INSERT INTO verification_recheck_streams
            (task_id,contract_id,session_id,actor,mode,score) VALUES(?,?,?,?,?,?)
            ON CONFLICT(task_id,contract_id,session_id,actor)
            DO UPDATE SET mode=excluded.mode,score=excluded.score''', (*scope, guard.mode, guard.score))
    for step in trace:
        step.update(findings[step['node']])
    state['recheck_result'] = dict(mode=mode, transition=transition, trace=trace,
                                    budget=config.budget, total=len(nodes), spent=len(trace))
    if objectives:
        state['recheck_result']['successors'] = objectives.exposure(trace)
    if discovery:
        state['recheck_result']['discovery'] = discovery


def feedback(result):
    """No source text, values, paths, model prompts or operator decisions in the advisory."""
    fields = [s['node'] for s in result['trace'] if s['artifact_mismatch']]
    hub = [s['node'] for s in result['trace'] if s['hub_mismatch']]
    advice = ('review_calculation' if hub else 'revise_artifact' if fields else
              'partial_match' if result['spent'] < result['total'] else 'checked_match')
    return dict(advisory_only=True, advice=advice, checked=result['spent'], total=result['total'],
                artifact_nodes=fields, hub_nodes=hub)
