import json

import pytest
from pydantic import ValidationError

from app import verification_api
from app.shadow import OPTIONS, ShadowProfile, compare, estimate
from test_planning import api, ADMIN, EXEC, contract_data, create
from test_verification import policy, request, review_body, setup_case, submit_fact


def samples(situation='semantic', loss=100):
    first, second = OPTIONS[situation]
    return dict(impact='draft', verifier_model='independent', minimum_cases=20,
                maximum_residual_risk=0.4, loss_per_error=loss, cost_unit='points',
                costs={first: dict(verification=1, recovery=1), second: dict(verification=6, recovery=0)},
                rationale='Synthetic paired decisions for tests only',
                cases=[dict(case_id=f'{situation}-{split}-{i}', split=split, situation=situation,
                            evidence_ref=f'private-reference-{i}',
                            residual_error={first: i < 2, second: False})
                       for split in ('calibration', 'holdout') for i in range(20)])


def snapshot(action='model', reasons=()):
    return dict(action=action, impact='draft', revision=2, fingerprint='digest',
                observations={'source': dict(source='file')},
                gaps=[dict(id='source', reason=r) for r in reasons],
                remaining=dict(supplements=1, model_calls=1))


def test_loss_changes_preference_and_holdout_never_trains_or_promotes_runner_up():
    data = samples(loss=10)
    def group():
        return estimate(ShadowProfile(**data))['groups']['semantic']
    result = group()
    assert result['recommendation'] == 'model'
    assert result['candidates'][0]['expected_loss'] == 3
    data['loss_per_error'] = 100
    assert group()['recommendation'] == 'human'
    data['loss_per_error'] = 40
    assert group()['reason'] == 'tie'
    data['loss_per_error'] = 10
    for row in data['cases']:
        if row['split'] == 'holdout':
            row['residual_error']['model'] = True
    assert group()['reason'] == 'holdout_failed'
    assert group()['recommendation'] is None
    assert group()['candidates'][0]['expected_loss'] == 3
    data['maximum_residual_risk'] = 0.05
    assert group()['reason'] == 'risk_limit'
    data['minimum_cases'] = 21
    assert group()['reason'] == 'insufficient_samples'


@pytest.mark.parametrize('action', ['ready', 'blocked', 'revise', 'configure', 'human', 'human_authorization',
                                    'collect_pending', 'model_pending', 'reconcile'])
def test_hard_decisions_never_become_shadow_choices(action):
    assessment = compare(snapshot(action), 'id', estimate(ShadowProfile(**samples())), model='independent')
    assert assessment['reason'] == 'fixed_rule' and assessment['recommendation'] is None


@pytest.mark.parametrize('reason', ['missing', 'expired'])
def test_automatic_queries_exclude_manual_facts_and_obey_budget(reason):
    estimates = estimate(ShadowProfile(**samples(reason)))
    state = snapshot('collect', [reason])
    assert compare(state, None, None)['reason'] == 'no_profile'
    assert compare(state, 'id', estimates)['recommendation'] == 'source_owner'
    state['observations']['source']['source'] = 'review'
    assert compare(state, 'id', estimates)['reason'] == 'fixed_rule'
    state['observations']['source']['source'] = 'file'
    state['remaining']['supplements'] = 0
    assert compare(state, 'id', estimates)['reason'] == 'fixed_rule'


def test_recovery_keeps_reconciliation_and_requires_verified_reuse():
    estimates = estimate(ShadowProfile(**samples('version_changed')))
    state = snapshot('reconcile', ['changed'])
    state['recovery'] = dict(mode='selective', nodes=[dict(status='reused')])
    result = compare(state, 'id', estimates)
    assert (result['rule_action'], result['reference'], result['recommendation']) == ('reconcile', 'selective', 'full')
    state['recovery']['mode'] = 'strict'
    assert compare(state, 'id', estimates)['reason'] == 'fixed_rule'
    state['recovery']['mode'] = 'selective'
    state['gaps'].append(dict(id='other', reason='unknown'))
    assert compare(state, 'id', estimates)['reason'] == 'fixed_rule'


def test_bad_profile_inputs_are_refused():
    for change in [dict(loss_per_error=float('nan')), dict(maximum_residual_risk=1),
                   dict(costs={}), dict(verifier_model=None), dict(cases=samples()['cases'][:20])]:
        with pytest.raises(ValidationError):
            ShadowProfile(**{**samples(), **change})
    for change in [dict(residual_error={'model': False}), dict(residual_error={'model': 'false', 'human': False}),
                   dict(case_id='semantic-calibration-1')]:
        data = samples()
        data['cases'][0].update(change)
        with pytest.raises(ValidationError):
            ShadowProfile(**data)


PROFILES = '/tasks/task/verification/shadow-profiles'


def test_task_profile_scope_and_holdout_isolation(api):
    body = samples()
    assert api.post(PROFILES, json=body, headers=EXEC).status_code == 403
    response = api.post(PROFILES, json=body, headers=ADMIN)
    assert response.status_code == 201, response.text
    profile = response.json()
    path = PROFILES + '/' + profile['id']
    assert api.get(path, headers=ADMIN).json() == profile
    assert api.get(path, headers=EXEC).status_code == 403
    assert api.get(path.replace('/task/', '/other/'), headers=ADMIN).status_code == 404
    for row in body['cases']:
        row['split'] = 'holdout' if row['split'] == 'calibration' else 'calibration'
    assert api.post(PROFILES, json=body, headers=ADMIN).status_code == 409
    data = contract_data()
    data['verification'] = policy(impact='publication', shadow_profile_id=profile['id'])
    assert create(api, 'contracts', data, status=422)['detail'] == 'E_SHADOW_PROFILE'


def test_shadow_disagreement_never_executes_or_changes_routing(api, monkeypatch):
    class Verifier:
        model = 'independent'
        calls = 0

        async def verify(self, *_):
            self.calls += 1
            return dict(verdict='unclear', explanation='Manual review required')

    verifier = Verifier()
    monkeypatch.setattr(verification_api, 'configured_verifier', lambda: verifier)
    profile = api.post(PROFILES, json=samples(), headers=ADMIN).json()
    run_id, case_id = setup_case(api, policy(semantic_question='Is the total supported?',
        semantic_artifact_id='report', generation_model='actor', model_processing_allowed=True,
        shadow_profile_id=profile['id']))
    response = submit_fact(api, case_id)
    assert response['decision']['action'] == 'model'
    shadow = response['shadow']
    assert shadow['recommendation'] == 'human' and shadow['agrees'] is False
    assert shadow['revision'] == response['revision']
    assert response['history'][0]['document']['shadow'] == shadow
    assert 'private-reference' not in json.dumps(response) and 'Revenue' not in json.dumps(shadow)
    again = request(api, case_id, headers=EXEC)
    assert again['shadow'] == shadow and again['history'] == response['history']
    assert again['state']['model_calls'] == verifier.calls == 0
    verifier.model = 'different'
    assert request(api, case_id)['shadow']['reason'] == 'model_mismatch'
    verifier.model = 'independent'
    async def obsolete_profile(*_):
        return {'method': shadow['method'], 'impact': 'draft', 'groups': {'semantic': {}}}
    with monkeypatch.context() as patch:
        patch.setattr(verification_api, 'shadow_profile', obsolete_profile)
        unavailable = request(api, case_id)
        assert unavailable['shadow']['reason'] == 'profile_mismatch'
        assert unavailable['decision'] == again['decision']
    request(api, case_id, '/decide', dict(outcome='approve', reason='cannot skip',
            attest_current_artifact=True), expected=409)
    create(api, 'run-reviews', review_body(run_id), status=409)
    actual = request(api, case_id, '/model', {}, headers=EXEC)
    assert actual['decision']['action'] == 'human' and actual['shadow']['reason'] == 'fixed_rule'
    assert actual['state']['model_calls'] == verifier.calls == 1
