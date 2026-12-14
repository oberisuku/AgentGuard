"""D08-B: opt-in draft repair only, preserving original uploads and approval boundaries."""
import base64
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from app import dependencies as dag, live_recheck, main, repair
from app.planning import Contract
from test_dependencies import CSV
from test_live_recheck import contract, fixture
from test_planning import api, create, plan_data, run_data, evidence, EXEC, ADMIN
from test_verification import request, review_body


def enabled(attempts=1, cost=3, budget=2):
    data = contract(budget)
    config = data['verification']
    config['max_supplements'] = attempts + 1
    config['recheck']['repair'] = dict(max_attempts=attempts, max_cost=cost)
    return data


def submit(api, data, content=b'{"total":12.5,"rows":1}', *, raw=CSV):
    cid = create(api, 'contracts', data)['id']
    plan = plan_data(cid)
    plan['input_versions']['source'] = dag.digest(raw)
    candidate = create(api, 'candidates', plan, EXEC)['id']
    create(api, 'reviews', dict(candidate_id=candidate, feasible=True, reason='Reviewed'))
    body = run_data(candidate, content)
    body.update(inputs=[evidence('source', raw)], verification_session_id='chat')
    return create(api, 'runs', body, EXEC)


@pytest.mark.parametrize('kind,expected', [('median', 6.25), ('min', 6), ('max', 6.5), ('sum_product', 31.5)])
def test_repair_extended_aggregate(api, monkeypatch, kind, expected):
    raw = b'owner,amount,units\nA,6,2\nB,6.5,3\n'
    fixture(monkeypatch)[0] = raw
    data = enabled()
    data['inputs'][0]['sha256'] = dag.digest(raw)
    data['criteria'][0]['expected'] = expected
    graph = data['verification']['dependency_graph']
    target = next(n for n in graph if n['id'] == 'total')
    target['kind'] = kind
    if kind == 'sum_product':
        graph.append(dict(id='units', kind='csv', evidence_id='source', selector='units'))
        target['depends_on'].append('units')
    result = submit(api, data, b'{"total":99,"rows":2}', raw=raw)['repair']
    assert result['status'] == 'revised' and result['changed'] == ['total']
    assert json.loads(base64.b64decode(result['artifacts'][0]['content_base64'])) == dict(total=expected, rows=2)


def test_patch_preserves_every_other_byte_including_bom_and_number_lexemes():
    raw = b'\xef\xbb\xbf{\r\n "k1": "test2\\"4", "x":[1.2000e+3,{"a/b": -17}], "y":9007199254740993 }'
    assert repair.patch_json(raw, {'/x/1/a~1b': '12.50'}) == raw.replace(b'-17', b'12.50')
    assert repair.patch_json(b' 123 ', {'': '0'}) == b' 0 '
    for original in (b'{"a":1,"a":2}', b'{"a":true}', b'{"a":"2"}'):
        with pytest.raises(ValueError):
            repair.patch_json(original, {'/a': '2'})


@pytest.mark.parametrize('invalid', [
    dict(impact='publication'), dict(max_supplements=1), dict(max_attempts=0),
    dict(max_cost=False), dict(budget=0), dict(max_cost=0)])
def test_bad_repair_policies_rejected(invalid):
    data = enabled()
    policy = data['verification']
    key, value = next(iter(invalid.items()))
    if key in policy:
        policy[key] = value
    elif key == 'budget':
        policy['recheck'][key] = value
    else:
        policy['recheck']['repair'][key] = value
    with pytest.raises(ValidationError):
        Contract(**data)


def test_repair_creates_one_child_and_reuses_correct_checks(api, monkeypatch):
    fixture(monkeypatch)
    calls = []
    original = live_recheck.independent

    def count_checks(source, kind, raw):
        calls.append(kind)
        return original(source, kind, raw)

    monkeypatch.setattr(live_recheck, 'independent', count_checks)
    source = b'{"total":99, "rows":2, "other":1.0000, "note":"preserve"}'
    result = submit(api, enabled(), source)
    outcome = result['repair']
    assert outcome['status'] == 'revised'
    assert calls == ['sum', 'count', 'sum']
    assert outcome['changed'] == ['total'] and outcome['reused'] == ['rows']
    assert set(outcome['affected']) == {'report', 'total'}
    assert outcome['spent'] == 2 and outcome['attempts'] == 1
    content = base64.b64decode(outcome['artifacts'][0]['content_base64'])
    assert content == source.replace(b'99', b'12.5')
    records = api.get('/tasks/task/planning', headers=ADMIN).json()['items']
    runs = {item['id']: item['document'] for item in records if item['kind'] == 'run'}
    assert len(runs) == 2 and 'content_base64' not in json.dumps(records)
    parent = runs[result['id']]
    child = runs[outcome['run_id']]
    assert child['repair']['parent_run_id'] == result['id']
    assert parent['verification']['artifacts']['report']['sha256'] == dag.digest(source)
    assert child['verification']['artifacts']['report']['sha256'] == dag.digest(content)
    for key in ('candidate_id', 'contract_id', 'actual_grants', 'initial_state_sha256'):
        assert child[key] == parent[key]
    assert request(api, parent['verification_id'])['decision']['action'] == 'revise'
    corrected = request(api, outcome['verification_id'])
    assert corrected['trusted_state']['feedback']['advice'] == 'checked_match'
    assert corrected['state']['answers'] == {}
    assert 'content_base64' not in json.dumps(corrected)
    create(api, 'run-reviews', review_body(result['id']), status=409)
    review = create(api, 'run-reviews', review_body(outcome['run_id']))
    assert review['document']['status'] == 'accepted'
    assert calls == ['sum', 'count', 'sum']


def test_retry_transient_read_then_stop_on_cost_cap(api, monkeypatch):
    fixture(monkeypatch)
    calls = []

    async def query(*args):
        calls.append(args)
        if len(calls) == 2:
            return dict(ok=False, error_code='E_EVIDENCE_UNAVAILABLE')
        return dict(ok=True, evidence=dict(exists=True, sha256=dag.digest(CSV), bytes=len(CSV), text=CSV.decode()))

    monkeypatch.setattr(main.get_hub(), 'query_file_evidence', query)
    result = submit(api, enabled(attempts=2, cost=3))['repair']
    assert len(calls) == 3 and result['status'] == 'revised'
    assert result['attempts'] == 2 and result['spent'] == 3
    calls.clear()
    stopped = submit(api, enabled(attempts=2, cost=2))['repair']
    assert stopped['reason'] == 'cost_limit' and stopped['spent'] == 2
    assert stopped['status'] == 'human' and not stopped['artifacts']


@pytest.mark.parametrize('reason', ['version', 'unavailable', 'denied'])
def test_version_change_and_unavailable_sources_cannot_produce_revision(api, monkeypatch, reason):
    fixture(monkeypatch, allow=reason != 'denied')
    calls = []

    async def query(*args):
        calls.append(args)
        if reason == 'unavailable':
            return dict(ok=False, error_code='E_EVIDENCE_UNAVAILABLE')
        raw = CSV if len(calls) == 1 else CSV.replace(b'A,6', b'A,7')
        return dict(ok=True, evidence=dict(exists=True, sha256=dag.digest(raw), bytes=len(raw), text=raw.decode()))

    monkeypatch.setattr(main.get_hub(), 'query_file_evidence', query)
    result = submit(api, enabled())['repair']
    assert len(calls) == (0 if reason == 'denied' else 2)
    assert result['status'] == 'human' and not result['artifacts']
    assert result['reason'] == ('attempt_limit' if reason == 'unavailable' else 'evidence_changed')


def test_valid_artifact_and_hub_disagreement_are_not_edited(api, monkeypatch):
    fixture(monkeypatch)
    correct = b'{"total":12.5,"rows":2}'
    result = submit(api, enabled(), correct)['repair']
    assert result['status'] == 'unchanged' and result['spent'] == 0
    monkeypatch.setattr(dag, 'aggregate', lambda kind, items: '90' if kind == 'sum' else len(items))
    result = submit(api, enabled(), correct)['repair']
    assert result['status'] == 'human' and result['reason'] == 'review_calculation'


def test_mismatched_noncriterion_parent_cannot_be_accepted(api, monkeypatch):
    fixture(monkeypatch)
    record = submit(api, enabled(cost=1))
    assert record['repair']['reason'] == 'cost_limit'
    assert record['document']['verification']['status'] == 'needs_review'
    failed = create(api, 'run-reviews', review_body(record['id']), status=409)
    assert failed['detail']['code'] == 'E_REPAIR_REQUIRED'


def test_repair_example_and_unchanged_source_digest():
    folder = Path(__file__).resolve().parents[1] / 'examples/planning/recovery'
    data = Contract.model_validate_json((folder / 'contract-repair.json').read_bytes())
    assert dag.digest((folder / 'sales.csv').read_bytes()) == data.inputs[0].sha256
    assert data.verification.recheck.repair.max_attempts == 2
    patched = repair.patch_json((folder / 'report-error.json').read_bytes(), {'/total': '300'})
    assert json.loads(patched) == json.loads((folder / 'report.json').read_bytes())


def test_no_partial_writes_when_multiple_repairs_exceed_budget(api, monkeypatch):
    fixture(monkeypatch)
    record = submit(api, enabled(cost=2), b'{"total":11,"rows":1}')
    assert record['repair']['reason'] == 'cost_limit'
    assert not record['repair']['artifacts']
    assert request(api, record['document']['verification_id'])['state']['repair']['status'] == 'human'
    records = api.get('/tasks/task/planning', headers=ADMIN).json()['items']
    assert len([item for item in records if item['kind'] == 'run']) == 1


def test_failing_unrelated_criterion_discards_revision(api, monkeypatch):
    fixture(monkeypatch)
    data = enabled()
    data['criteria'][0]['expected'] = 300
    result = submit(api, data)['repair']
    assert result['reason'] == 'revision_failed' and result['status'] == 'human'
    assert result['spent'] == 2 and not result['artifacts']
