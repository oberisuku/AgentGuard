"""D07: real artifact and source binding, scoped feedback and bounded shadow execution."""
import json
from fractions import Fraction
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app import dependencies as dag, live_recheck as live, main, verification_api
from app.planning import Contract
from test_dependencies import CSV, settings
from test_planning import api, EXEC, contract_data, create, plan_data, run_data, evidence
from test_verification import request, review_body
from _sandbox_loop import run


def contract(budget=2):
    data = contract_data()
    policy = settings()
    policy['dependency_graph'].append(dict(id='rows', kind='count', depends_on=['owner']))
    policy['recheck'] = dict(budget=budget, targets=[
        dict(node_id='total', artifact_id='report', pointer='/total'),
        dict(node_id='rows', artifact_id='report', pointer='/rows')])
    data['verification'] = policy
    data['inputs'][0]['sha256'] = dag.digest(CSV)
    return data


def submit(api, data, content):
    cid = create(api, 'contracts', data)['id']
    plan = plan_data(cid)
    plan['input_versions']['source'] = dag.digest(CSV)
    candidate = create(api, 'candidates', plan, EXEC)['id']
    create(api, 'reviews', dict(candidate_id=candidate, feasible=True, reason='Checked'))
    body = run_data(candidate, content)
    body.update(inputs=[evidence('source', CSV)], verification_session_id='chat')
    record = create(api, 'runs', body, EXEC)
    return record['id'], record['document']['verification_id']


def fixture(monkeypatch, allow=True):
    files = [CSV]
    if allow:
        run(main.get_store().insert_permission('task', '/fixture/source.csv', 'read'))

    async def query(*args):
        raw = files[0]
        return dict(ok=True, evidence=dict(exists=True, sha256=dag.digest(raw), bytes=len(raw), text=raw.decode()))

    monkeypatch.setattr(main.get_hub(), 'query_file_evidence', query)
    return files


@pytest.mark.parametrize('change', [
    {'budget': -1}, {'budget': True}, {'evidence_ratio': 10},
    {'calibration': {'source': [0, 0, 0]}}, {'calibration': {'source': [1, 2]}},
    {'calibration': {'unknown': [1, 2, 3]}},
])
def test_invalid_settings(change):
    data = contract()
    data['verification']['recheck'].update(change)
    with pytest.raises(ValidationError):
        Contract(**data)


@pytest.mark.parametrize('change', [
    {'node_id': 'owners'}, {'node_id': 'missing'}, {'node_id': 'total'},
    {'artifact_id': 'unlisted'}, {'pointer': '/bad~'}, {'pointer': '/total'},
])
def test_invalid_target(change):
    data = contract()
    data['verification']['recheck']['targets'][1].update(change)
    with pytest.raises(ValidationError):
        Contract(**data)


def test_exact_json_and_csv_replay_and_fingerprints():
    node = dag.DependencyNode(id='x', kind='json', evidence_id='e', selector='/a~1b')
    raw = b'{"a/b":[0.1,0.2,-0.01]}'
    assert live.independent(node, 'sum', raw) == Fraction(29, 100)
    assert live.independent(node, 'count', raw) == 3
    column = dag.DependencyNode(id='x', kind='csv', evidence_id='e', selector='amount')
    assert live.independent(column, 'sum', CSV) == Fraction(25, 2)
    config = Contract(**contract()).verification.recheck
    for wrong in [b'{"total":true,"rows":2}', b'{"total":12.5,"rows":"2"}',
                  b'{"total":0,"total":12.5,"rows":2}', b'{"total":1e100000,"rows":2}']:
        with pytest.raises(ValueError):
            live.claims(config, {'report': wrong})
    claims = live.claims(config, {'report': b'{"total":12.5000000000000001,"rows":2}'})
    assert claims['total'] != dag.fingerprint(str(Fraction(25, 2)))


def test_feedback_detects_incorrect_report_then_suspends_on_change_and_expiry(api, monkeypatch):
    files = fixture(monkeypatch)
    _, case = submit(api, contract(), b'{"total":12.5,"rows":1}')
    path = '/tasks/task/verification/cases/' + case + '/feedback'
    assert api.get(path, headers=EXEC).json()['advice'] == 'wait_for_evidence'
    collected = request(api, case, '/collect', {}, headers=EXEC)
    state = collected['trusted_state']
    assert state['feedback'] == dict(advice='revise_artifact', checked=2, total=2, advisory_only=True,
                                     artifact_nodes=['rows'], hub_nodes=[])
    assert state['recheck']['mode'] == 'fixed'
    assert 'recheck_claims' not in json.dumps(collected)
    assert api.get(path, headers=EXEC).json() == state['feedback']
    assert request(api, case)['revision'] == collected['revision']
    with monkeypatch.context() as patch:
        patch.setattr(verification_api, 'time', SimpleNamespace(time=lambda: state['assessed_at'] + 400))
        assert api.get(path, headers=EXEC).json()['advice'] == 'wait_for_evidence'
    files[0] = CSV.replace(b'A,6', b'A,7')
    changed = request(api, case, '/collect', {}, headers=EXEC)
    assert changed['decision']['action'] == 'reconcile'
    assert 'recheck' not in changed['trusted_state']
    assert api.get(path, headers=EXEC).json()['advice'] == 'wait_for_evidence'
    run(main.get_store().bind_session('chat', 'other', principal='exec'))
    assert api.get(path, headers=EXEC).status_code == 403


def test_denied_evidence_never_starts_independent_replay(api, monkeypatch):
    fixture(monkeypatch, allow=False)
    _, case = submit(api, contract(), b'{"total":12.5,"rows":2}')
    monkeypatch.setattr(live, 'independent', lambda *args: pytest.fail('unexpected replay'))
    result = request(api, case, '/collect', {}, headers=EXEC)
    assert result['trusted_state']['feedback']['advice'] == 'wait_for_evidence'
    assert 'recheck' not in result['history'][0]['document']


@pytest.mark.parametrize('budget,content,expected', [
    (0, b'{"total":12.5,"rows":2}', 'no_budget'),
    (1, b'{"total":12.5,"rows":2}', 'partial_match'),
    (2, b'{"total":12.5}', 'invalid_report_field'),
])
def test_incomplete_results_never_report_full_match(api, monkeypatch, budget, content, expected):
    fixture(monkeypatch)
    _, case = submit(api, contract(budget), content)
    result = request(api, case, '/collect', {}, headers=EXEC)
    assert result['trusted_state']['feedback']['advice'] == expected


def test_one_observation_across_collect_and_acceptance(api, monkeypatch):
    fixture(monkeypatch)
    data = contract()
    data['verification']['recheck'].update(calibration={'source': [5, 2, 1]}, evidence_ratio=100)
    rid, case = submit(api, data, b'{"total":12.5,"rows":2}')
    first = request(api, case, '/collect', {}, headers=EXEC)
    observed = first['trusted_state']['recheck']
    assert observed['transition']['observed'] == 2
    assert first['trusted_state']['feedback']['advice'] == 'checked_match'
    monkeypatch.setattr(live, 'independent', lambda *_: pytest.fail('duplicate check'))
    second = request(api, case, '/collect', {}, headers=EXEC)
    assert second['trusted_state']['recheck'] == observed
    assert second['history'][0]['document']['recheck']['spent'] == 0
    assert second['history'][0]['document']['recheck']['transition'] is None
    review = create(api, 'run-reviews', review_body(rid))
    assert review['document']['status'] == 'accepted'


def test_untrusted_dag_value_separately_reported(api, monkeypatch):
    fixture(monkeypatch)
    monkeypatch.setattr(dag, 'aggregate', lambda kind, items: '99' if kind == 'sum' else len(items))
    _, case = submit(api, contract(), b'{"total":12.5,"rows":2}')
    result = request(api, case, '/collect', {}, headers=EXEC)
    feedback = result['trusted_state']['feedback']
    assert feedback['advice'] == 'review_calculation'
    assert feedback['artifact_nodes'] == [] and feedback['hub_nodes'] == ['total']


def test_unsupported_replay_does_not_replace_official_decision(api, monkeypatch):
    fixture(monkeypatch)
    _, case = submit(api, contract(), b'{"total":11,"rows":2}')

    def error(*args):
        raise ValueError('cannot independently replay')

    monkeypatch.setattr(live, 'independent', error)
    result = request(api, case, '/collect', {}, headers=EXEC)
    assert result['decision']['action'] == 'revise'
    assert result['trusted_state']['feedback']['advice'] == 'unavailable'
    assert 'recheck' not in result['trusted_state']
    assert result['history'][0]['document']['recheck']['advice'] == 'unavailable'
