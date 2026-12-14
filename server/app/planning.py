"""Contract-bound planning. Authority atoms describe effective grants, not accessed files.

No default weights, inferred semantic equivalence, or execution grants live here.
Times are seconds relative to the beginning of a run.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import io
import json
import math
import zipfile
import zlib
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from .verification import VerificationPolicy

Op = Literal['read', 'write', 'execute', 'delete']
MAX_FILE = 256 * 1024
MAX_EVIDENCE = 2 * 1024 * 1024


class Model(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)


class Unit(Model):
    id: str = Field(min_length=1, max_length=200)
    description: str = Field(min_length=1, max_length=1000)
    weight_key: str = Field(min_length=1, max_length=100)
    operations: list[Op] = Field(min_length=1, max_length=4)


class Scope(Model):
    id: str = Field(min_length=1, max_length=200)
    units: list[str] = Field(min_length=1, max_length=64)


ResourceID = Annotated[str, Field(max_length=160, pattern=r'^[\w.-]+$')]


class Input(Model):
    id: str = Field(min_length=1, max_length=200)
    resource_id: ResourceID | None = None
    sha256: str = Field(pattern=r'^[0-9a-f]{64}$')


class Artifact(Model):
    id: str = Field(min_length=1, max_length=200)
    resource_id: ResourceID | None = None
    format: Literal['text', 'markdown', 'json', 'docx', 'pdf']
    min_bytes: int = Field(default=1, ge=1, le=MAX_FILE)


class Criterion(Model):
    id: str = Field(min_length=1, max_length=100)
    description: str = Field(min_length=1, max_length=1500)
    artifact_id: str = Field(min_length=1, max_length=200)
    kind: Literal['json_equal', 'json_number', 'manual']
    pointer: str = Field(default='', max_length=500)
    expected: str | float | bool | None = None
    tolerance: float = Field(default=0, ge=0, le=1e12)
    rubric: str = Field(default='', max_length=3000)
    minimum_score: int | None = Field(default=None, ge=1, le=5)

    @model_validator(mode='after')
    def valid(self):
        if isinstance(self.expected, str) and len(self.expected) > 3000:
            raise ValueError('expected text exceeds limit')
        if self.kind == 'manual' and (not self.rubric.strip() or self.minimum_score is None):
            raise ValueError('manual criteria require an explicit rubric and pass threshold')
        if self.kind == 'json_number' and type(self.expected) not in (int, float):
            raise ValueError('numeric criteria require a finite number')
        if self.pointer and not self.pointer.startswith('/'):
            raise ValueError('use an RFC 6901 JSON pointer')
        return self


class HostDelivery(Model):
    session_id: str = Field(min_length=1, max_length=200)
    initial_path: str = Field(min_length=1, max_length=4096)
    draft_path: str = Field(min_length=1, max_length=4096)
    revision_path: str = Field(min_length=1, max_length=4096)


class Contract(Model):
    case_id: str = Field(min_length=1, max_length=120)
    goal: str = Field(min_length=1, max_length=3000)
    initial_state_sha256: str = Field(pattern=r'^[0-9a-f]{64}$')
    inputs: list[Input] = Field(min_length=1, max_length=8)
    artifacts: list[Artifact] = Field(min_length=1, max_length=8)
    criteria: list[Criterion] = Field(min_length=1, max_length=32)
    units: list[Unit] = Field(min_length=1, max_length=64)
    scopes: list[Scope] = Field(min_length=1, max_length=64)
    max_horizon_seconds: float = Field(gt=0, le=604800)
    verification: VerificationPolicy | None = None
    delivery: HostDelivery | None = None

    @model_validator(mode='after')
    def consistent(self):
        for entries in (self.inputs, self.artifacts, self.criteria, self.units, self.scopes):
            if len({item.id for item in entries}) != len(entries):
                raise ValueError('duplicate contract IDs')
        for entries in (self.inputs, self.artifacts):
            names = [item.resource_id for item in entries if item.resource_id]
            if len(set(names)) != len(names):
                raise ValueError('duplicate resource binding')
        units = {item.id for item in self.units}
        artifacts = {item.id: item for item in self.artifacts}
        for scope in self.scopes:
            if len(set(scope.units)) != len(scope.units) or not set(scope.units) <= units:
                raise ValueError('scope contains duplicate or unknown authority atoms')
        for check in self.criteria:
            if check.artifact_id not in artifacts:
                raise ValueError('unknown criterion artifact')
            if check.kind.startswith('json_') and artifacts[check.artifact_id].format != 'json':
                raise ValueError('JSON criteria require a JSON artifact')
        if self.delivery:
            policy, host = self.verification, self.delivery
            if (not policy or not policy.recheck or policy.recheck.repair or policy.impact == 'publication'
                    or policy.max_supplements < 1 or policy.recheck.budget < len(policy.recheck.targets)
                    or len(self.artifacts) != 1 or self.artifacts[0].format != 'json'):
                raise ValueError('host delivery requires one non-publication JSON, full recheck and agent revision')
            files = [r for r in policy.requirements if r.source == 'file']
            if ({r.input_id for r in files} != {i.id for i in self.inputs}
                    or any(not r.include_text or r.agent != 'codearts' or r.session_id not in (None, host.session_id)
                           for r in files)):
                raise ValueError('bind all delivery inputs to the CodeArts session')
            paths = {host.initial_path.strip(), host.draft_path.strip(), host.revision_path.strip()}
            if not host.session_id.strip() or len(paths) != 3 or '' in paths or paths.intersection(r.path for r in files):
                raise ValueError('delivery paths must be distinct from each other and inputs')
        if self.verification:
            if self.verification.recheck and any(
                t.artifact_id not in artifacts or artifacts[t.artifact_id].format != 'json'
                for t in self.verification.recheck.targets
            ):
                raise ValueError('rechecks require declared JSON artifacts')
            if (self.verification.semantic_artifact_id is not None
                    and self.verification.semantic_artifact_id not in artifacts):
                raise ValueError('semantic verification requires a declared artifact')
            input_ids = {item.id for item in self.inputs}
            if any(item.input_id and item.input_id not in input_ids for item in self.verification.requirements):
                raise ValueError('verification references an unknown input')
        return self


class Grant(Model):
    scope_id: str = Field(min_length=1, max_length=200)
    operation: Op
    start: float = Field(ge=0, le=604800)
    end: float = Field(gt=0, le=604800)

    @model_validator(mode='after')
    def ordered(self):
        if self.end <= self.start:
            raise ValueError('grant interval must have positive duration')
        return self


class Candidate(Model):
    contract_id: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=200)
    input_versions: dict[str, str] = Field(max_length=8)
    artifact_ids: list[str] = Field(min_length=1, max_length=8)
    criterion_plan: dict[str, str] = Field(max_length=32)
    grants: list[Grant] = Field(default_factory=list, max_length=128)
    execution_cost: float = Field(ge=0, le=1e12)
    steps: str = Field(min_length=1, max_length=12000)


class Weights(Model):
    weights: dict[str, dict[Op, float]] = Field(min_length=1, max_length=64)
    rationale: str = Field(min_length=1, max_length=3000)
    calibration_label_ids: list[str] = Field(default_factory=list, max_length=128)

    @model_validator(mode='after')
    def positive(self):
        if not self.rationale.strip():
            raise ValueError('weight rationale is required')
        for key, operations in self.weights.items():
            if not key or len(key) > 100 or not operations:
                raise ValueError('empty weight category')
            if any(not math.isfinite(value) or not 0 < value <= 1e9 for value in operations.values()):
                raise ValueError('weights must be finite and positive')
        return self


def exposure(contract: Contract, grants: list[Grant]):
    units = {unit.id: unit for unit in contract.units}
    scopes = {scope.id: scope for scope in contract.scopes}
    intervals = {}
    for grant in grants:
        scope = scopes.get(grant.scope_id)
        if scope is None or grant.end > contract.max_horizon_seconds:
            raise ValueError('E_PLAN_ENVELOPE')
        for unit_id in scope.units:
            if grant.operation not in units[unit_id].operations:
                raise ValueError('E_PLAN_ENVELOPE')
            intervals.setdefault((unit_id, grant.operation), []).append((grant.start, grant.end))
    totals = {}
    for key, spans in intervals.items():
        merged = []
        for start, end in sorted(spans):
            if merged and start <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], end)
            else:
                merged.append([start, end])
        totals[key] = sum(end - start for start, end in merged)
    return totals


def feasibility(contract: Contract, plan: Candidate):
    errors = []
    if plan.input_versions != {item.id: item.sha256 for item in contract.inputs}:
        errors.append('input_versions')
    if len(set(plan.artifact_ids)) != len(plan.artifact_ids) or set(plan.artifact_ids) != {item.id for item in contract.artifacts}:
        errors.append('artifact_ids')
    if set(plan.criterion_plan) != {item.id for item in contract.criteria} or any(
            not value.strip() or len(value) > 3000 for value in plan.criterion_plan.values()):
        errors.append('criterion_plan')
    try:
        exposure(contract, plan.grants)
    except ValueError:
        errors.append('authorization_envelope')
    return errors


def score(contract, plan, weights, *, durations=None):
    units = {unit.id: unit for unit in contract.units}
    details = []
    for (unit_id, op), seconds in (exposure(contract, plan.grants) if durations is None else durations).items():
        category = units[unit_id].weight_key
        weight = weights.weights.get(category, {}).get(op)
        if weight is None:
            raise ValueError('E_PLAN_WEIGHT_MISSING')
        details.append(dict(unit_id=unit_id, operation=op, seconds=seconds,
                            weight_key=category, weight=weight, cost=seconds * weight))
    return {'cost': math.fsum(item['cost'] for item in details), 'breakdown': details}


def compare(contract, plans, weights, *, vectors=None):
    vectors = vectors if vectors is not None else {key: exposure(contract, plan.grants) for key, plan in plans.items()}
    dominated = {}
    for key, vector in vectors.items():
        dominators = []
        for other, alternative in vectors.items():
            if key == other:
                continue
            axes = set(vector) | set(alternative)
            no_worse = all(alternative.get(axis, 0) <= vector.get(axis, 0) for axis in axes)
            cheaper = plans[other].execution_cost <= plans[key].execution_cost
            strict = any(alternative.get(axis, 0) < vector.get(axis, 0) for axis in axes)
            if no_worse and cheaper and (strict or plans[other].execution_cost < plans[key].execution_cost):
                dominators.append(other)
        if dominators:
            dominated[key] = dominators
    frontier = [key for key in plans if key not in dominated]
    scores = {key: score(contract, plan, weights, durations=vectors[key]) for key, plan in plans.items()} if weights else {}
    best = min((scores[key]['cost'] for key in frontier), default=None) if weights else None
    winners = [key for key in frontier if math.isclose(scores[key]['cost'], best,
               rel_tol=1e-12, abs_tol=1e-12)] if weights else frontier
    return dict(frontier=frontier, dominated=dominated, scores=scores, preferred=winners)


def sensitivity(contract, plans, weights, fraction=0.2):
    baseline = compare(contract, plans, weights)
    vectors = {key: exposure(contract, plan.grants) for key, plan in plans.items()}
    changes, duration_changes = [], []
    used = {(row['weight_key'], row['operation']) for result in baseline['scores'].values() for row in result['breakdown']}
    for category, operation in sorted(used):
        for multiplier in (1 - fraction, 1 + fraction):
            adjusted = weights.model_copy(deep=True)
            adjusted.weights[category][operation] *= multiplier
            changed = compare(contract, plans, adjusted, vectors=vectors)
            if changed['preferred'] != baseline['preferred']:
                changes.append(dict(weight_key=category, operation=operation,
                                    multiplier=multiplier, preferred=changed['preferred']))
    for key, plan in plans.items():
        for multiplier in (1 - fraction, 1 + fraction):
            adjusted = plan.model_copy(update={'grants': [grant.model_copy(update={
                'start': grant.start * multiplier, 'end': grant.end * multiplier}) for grant in plan.grants]})
            try:
                changed_vectors = dict(vectors, **{key: exposure(contract, adjusted.grants)})
                changed = compare(contract, dict(plans, **{key: adjusted}), weights, vectors=changed_vectors)
                if changed['preferred'] != baseline['preferred']:
                    duration_changes.append(dict(candidate_id=key, multiplier=multiplier, preferred=changed['preferred']))
            except ValueError:
                duration_changes.append(dict(candidate_id=key, multiplier=multiplier, error='E_PLAN_ENVELOPE'))
    return {'fraction': fraction, 'rank_flips': changes, 'duration_changes': duration_changes}


class Evidence(Model):
    id: str = Field(min_length=1, max_length=200)
    content_base64: str = Field(min_length=1, max_length=4 * ((MAX_FILE + 2) // 3))


class Run(Model):
    candidate_id: str = Field(min_length=1, max_length=64)
    initial_state_sha256: str = Field(pattern=r'^[0-9a-f]{64}$')
    inputs: list[Evidence] = Field(min_length=1, max_length=8)
    artifacts: list[Evidence] = Field(min_length=1, max_length=8)
    actual_grants: list[Grant] | None = Field(default=None, max_length=128)
    verification_session_id: str | None = Field(default=None, min_length=1, max_length=200)


def decode(entries):
    result = {}
    for item in entries:
        if item.id in result:
            raise ValueError('E_PLAN_EVIDENCE')
        try:
            value = base64.b64decode(item.content_base64, validate=True)
        except (ValueError, binascii.Error):
            raise ValueError('E_PLAN_EVIDENCE') from None
        if not value or len(value) > MAX_FILE:
            raise ValueError('E_PLAN_EVIDENCE')
        result[item.id] = value
    return result


def pointer(value, path):
    for token in path.split('/')[1:] if path else []:
        token = token.replace('~1', '/').replace('~0', '~')
        if isinstance(value, list):
            if not token.isdigit() or (len(token) > 1 and token.startswith('0')):
                raise ValueError('invalid array index')
            value = value[int(token)]
        else:
            value = value[token]
    return value


def inspect_artifact(spec, content):
    if len(content) < spec.min_bytes:
        raise ValueError('artifact too small')
    if spec.format in ('text', 'markdown', 'json'):
        text = content.decode('utf-8-sig')
        if not text.strip() or '\x00' in text:
            raise ValueError('empty or binary text')
        if spec.format == 'json':
            def no_constants(_value):
                raise ValueError('non-finite JSON')
            def finite_number(value):
                result = float(value)
                if not math.isfinite(result):
                    raise ValueError('non-finite JSON')
                return result
            def unique_object(pairs):
                result = {}
                for key, value in pairs:
                    if key in result:
                        raise ValueError('duplicate JSON key')
                    result[key] = value
                return result
            return json.loads(text, parse_constant=no_constants, parse_float=finite_number, object_pairs_hook=unique_object)
    elif spec.format == 'pdf':
        if not content.startswith(b'%PDF-') or b'%%EOF' not in content[-1024:]:
            raise ValueError('invalid PDF container')
    elif spec.format == 'docx':
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            if (sum(entry.file_size for entry in archive.infolist()) > 4 * MAX_FILE
                    or '[Content_Types].xml' not in archive.namelist()
                    or 'word/document.xml' not in archive.namelist()):
                raise ValueError('invalid DOCX container')
            from xml.etree import ElementTree
            ElementTree.fromstring(archive.read('word/document.xml'))
    return None


def verify_run(contract, run):
    inputs, artifacts = decode(run.inputs), decode(run.artifacts)
    if sum(map(len, inputs.values())) + sum(map(len, artifacts.values())) > MAX_EVIDENCE:
        raise ValueError('E_PLAN_EVIDENCE')
    failures = []
    if run.initial_state_sha256 != contract.initial_state_sha256:
        failures.append('initial_state')
    if set(inputs) != {item.id for item in contract.inputs} or any(
            hashlib.sha256(inputs.get(item.id, b'')).hexdigest() != item.sha256 for item in contract.inputs):
        failures.append('input_versions')
    if set(artifacts) != {item.id for item in contract.artifacts}:
        failures.append('artifact_ids')
    parsed = {}
    for spec in contract.artifacts:
        try:
            parsed[spec.id] = inspect_artifact(spec, artifacts[spec.id])
        except (KeyError, ValueError, UnicodeError, zipfile.BadZipFile, RuntimeError,
                SyntaxError, RecursionError, OverflowError, OSError, zlib.error):
            failures.append('artifact:' + spec.id)
    checks = {}
    for check in contract.criteria:
        if check.kind == 'manual':
            checks[check.id] = {'status': 'needs_review', 'rubric': check.rubric, 'minimum_score': check.minimum_score}
            continue
        try:
            observed = pointer(parsed[check.artifact_id], check.pointer)
            passed = (type(observed) is type(check.expected) and observed == check.expected)
            if type(observed) in (float, int) and type(check.expected) in (float, int):
                passed = observed == check.expected
            if check.kind == 'json_number':
                passed = (type(observed) in (float, int) and math.isfinite(observed)
                          and abs(observed - check.expected) <= check.tolerance)
            summary = observed
            if isinstance(observed, (dict, list)) or isinstance(observed, str) and len(observed) > 512:
                encoded = json.dumps(observed, sort_keys=True, ensure_ascii=False).encode()
                summary = {'type': type(observed).__name__, 'sha256': hashlib.sha256(encoded).hexdigest()}
            checks[check.id] = {'status': 'pass' if passed else 'fail', 'observed': summary}
        except (KeyError, IndexError, TypeError, ValueError, OverflowError):
            checks[check.id] = {'status': 'fail', 'reason': 'missing_or_invalid_value'}
    if run.actual_grants is not None:
        exposure(contract, run.actual_grants)
    return dict(failures=failures, checks=checks,
                inputs={key: hashlib.sha256(value).hexdigest() for key, value in inputs.items()},
                artifacts={key: {'sha256': hashlib.sha256(value).hexdigest(), 'bytes': len(value)} for key, value in artifacts.items()},
                status='failed' if failures or any(row['status'] == 'fail' for row in checks.values()) else 'needs_review')
