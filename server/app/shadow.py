"""Read-only comparisons. Nothing in this module dispatches an action."""
from __future__ import annotations

import math
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator


Situation = Literal['missing', 'expired', 'semantic', 'version_changed']
Action = Literal['collect', 'source_owner', 'model', 'human', 'selective', 'full']
# First entry is the current policy's reference choice within this step.
OPTIONS = {
    'missing': ('collect', 'source_owner'),
    'expired': ('collect', 'source_owner'),
    'semantic': ('model', 'human'),
    'version_changed': ('selective', 'full'),
}
METHOD = 'paired_empirical_v1'


def wilson_upper(failures, n):
    """One-sided 95% upper bound for a binary residual error."""
    if not n:
        return 1.0
    z = 1.6448536269514722
    p = failures / n
    return min(1.0, (p + z * z / (2 * n) +
                     z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))) / (1 + z * z / n))


class Model(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False, str_strip_whitespace=True, strict=True)


class Costs(Model):
    verification: float = Field(ge=0, le=1e12)
    recovery: float = Field(ge=0, le=1e12)


class PairedCase(Model):
    case_id: str = Field(min_length=1, max_length=120)
    split: Literal['calibration', 'holdout']
    situation: Situation
    residual_error: dict[Action, StrictBool]
    evidence_ref: str = Field(min_length=1, max_length=500)

    @model_validator(mode='after')
    def paired(self):
        if set(self.residual_error) != set(OPTIONS[self.situation]):
            raise ValueError('each case requires both independent action outcomes')
        return self


class ShadowProfile(Model):
    impact: Literal['draft', 'shared', 'publication']
    verifier_model: str | None = Field(default=None, min_length=1, max_length=200)
    minimum_cases: int = Field(ge=1, le=2000)
    maximum_residual_risk: float = Field(gt=0, lt=1)
    loss_per_error: float = Field(gt=0, le=1e12)
    cost_unit: str = Field(min_length=1, max_length=40)
    costs: dict[Action, Costs]
    rationale: str = Field(min_length=1, max_length=1500)
    cases: list[PairedCase] = Field(min_length=2, max_length=2000)

    @model_validator(mode='after')
    def independent(self):
        if len({c.case_id for c in self.cases}) != len(self.cases):
            raise ValueError('duplicate case or overlapping splits')
        situations = {c.situation for c in self.cases}
        if 'semantic' in situations and not self.verifier_model:
            raise ValueError('semantic comparisons require the independent model ID')
        if set(self.costs) != {a for s in situations for a in OPTIONS[s]}:
            raise ValueError('declare all and only the costs for the observed situations')
        for s in situations:
            if {c.split for c in self.cases if c.situation == s} != {'calibration', 'holdout'}:
                raise ValueError('both splits required for each situation')
        return self


def estimate(profile):
    """Freeze the ranking on calibration cases. Holdout never selects a different action."""
    groups = {}
    for situation in sorted({c.situation for c in profile.cases}):
        rows = [c for c in profile.cases if c.situation == situation]
        estimates = []
        for action in OPTIONS[situation]:
            cost = profile.costs[action]
            item = dict(action=action, **cost.model_dump())
            for split in ('calibration', 'holdout'):
                errors = [c.residual_error[action] for c in rows if c.split == split]
                count, failed = len(errors), sum(errors)
                upper = wilson_upper(failed, count)
                item[split] = dict(cases=count, errors=failed, risk=failed / count, upper_95=upper,
                                   passes=count >= profile.minimum_cases and upper <= profile.maximum_residual_risk)
            item['residual_loss'] = item['calibration']['risk'] * profile.loss_per_error
            item['expected_loss'] = cost.verification + cost.recovery + item['residual_loss']
            estimates.append(item)
        feasible = [item for item in estimates if item['calibration']['passes']]
        best = min(feasible, key=lambda item: item['expected_loss'], default=None)
        reason = None
        if any(item[split]['cases'] < profile.minimum_cases for item in estimates
               for split in ('calibration', 'holdout')):
            reason = 'insufficient_samples'
        elif not best:
            reason = 'risk_limit'
        elif all(math.isclose(item['expected_loss'], best['expected_loss'], rel_tol=1e-12)
                 for item in estimates) and len(feasible) == 2:
            reason = 'tie'
        elif not best['holdout']['passes']:
            reason = 'holdout_failed'
        groups[situation] = dict(candidates=estimates, reason=reason,
                                 recommendation=None if reason else best['action'])
    return dict(method=METHOD, impact=profile.impact, verifier_model=profile.verifier_model,
                cost_unit=profile.cost_unit, loss_per_error=profile.loss_per_error,
                minimum_cases=profile.minimum_cases, maximum_residual_risk=profile.maximum_residual_risk,
                groups=groups)


def situation_for(snapshot, *, model_available):
    """Only compare alternatives within a permitted step. Never rank approval or execution."""
    rule = snapshot['action']
    gaps = snapshot['gaps']
    reasons = {g['reason'] for g in gaps}
    if rule == 'collect' and snapshot['remaining']['supplements'] > 0 and len(reasons) == 1:
        if reasons <= {'missing', 'expired'} and all(
                snapshot['observations'][g['id']]['source'] == 'file' for g in gaps):
            return gaps[0]['reason']
    if rule == 'model' and not gaps and model_available and snapshot['remaining']['model_calls'] > 0:
        return 'semantic'
    recovery = snapshot.get('recovery', {})
    if (rule == 'reconcile' and reasons == {'changed'} and recovery.get('mode') == 'selective'
            and any(node['status'] == 'reused' for node in recovery['nodes'])):
        return 'version_changed'
    return None


def compare(snapshot, profile_id, estimates, *, model=None):
    situation = situation_for(snapshot, model_available=bool(model))
    result = dict(mode='shadow', method=METHOD, rule_action=snapshot['action'],
                  profile_id=profile_id, revision=snapshot['revision'], fingerprint=snapshot['fingerprint'],
                  impact=snapshot['impact'], situation=situation, recommendation=None, agrees=None)
    if not situation:
        return dict(**result, reason='fixed_rule')
    result['reference'] = OPTIONS[situation][0]
    if not profile_id:
        return dict(**result, reason='no_profile')
    if not estimates or estimates.get('method') != METHOD or estimates.get('impact') != snapshot['impact']:
        return dict(**result, reason='profile_mismatch')
    if situation not in estimates['groups']:
        return dict(**result, reason='no_samples')
    if situation == 'semantic' and estimates['verifier_model'] != model:
        return dict(**result, reason='model_mismatch')
    result.update(estimates['groups'][situation])
    for key in ('cost_unit', 'loss_per_error', 'minimum_cases', 'maximum_residual_risk'):
        result[key] = estimates[key]
    if result['recommendation']:
        result['agrees'] = result['recommendation'] == result['reference']
    return result
