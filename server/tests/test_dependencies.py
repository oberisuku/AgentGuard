import copy
import json
from pathlib import Path
import runpy
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app import dependencies as deps, main, verification_api
from app.planning import Candidate, Contract, Run, feasibility, verify_run
from app.verification import VerificationPolicy
from test_planning import api, EXEC, contract_data, create, plan_data, run_data, evidence
from test_verification import policy, request, review_body
from _sandbox_loop import run


CSV = b'owner,amount\nA,6\nB,6.5\n'


def test_recovery_example_and_offline_trace_match_current_engine():
    root = Path(__file__).resolve().parents[2]
    folder = root / 'server/examples/planning/recovery'
    contract = Contract.model_validate_json((folder / 'contract.json').read_bytes())
    candidate = Candidate.model_validate_json((folder / 'candidate.json').read_bytes())
    assert not feasibility(contract, candidate)
    actual = Run(candidate_id='sample', initial_state_sha256=deps.digest(
        (folder.parent / 'initial-state.json').read_bytes()),
        inputs=[evidence('sales', (folder / 'sales.csv').read_bytes())],
        artifacts=[evidence('report', (folder / 'report.json').read_bytes())])
    assert verify_run(contract, actual)['status'] == 'needs_review'
    script = runpy.run_path(str(root / 'tools/build_recovery_examples.py'))
    assert (root / 'server/web/recovery_examples.js').read_text(encoding='utf-8') == script['render']()
    first, second, incomplete = script['examples']()
    totals = [next(n for n in item['nodes'] if n['kind'] == 'sum') for item in [first, second]]
    assert [(row['status'], row['value']) for row in totals] == [('reused', '300'), ('recomputed', '350')]
    assert incomplete['mode'] == 'strict'
    low, high, sparse = script['shadow_examples'](first)
    assert low['recommendation'] == 'selective' and high['recommendation'] == 'full'
    assert sparse['recommendation'] is None and sparse['reason'] == 'insufficient_samples'


def graph():
    return [
        dict(id='report', kind='bundle', depends_on=['total', 'owners']),
        dict(id='amount', kind='csv', evidence_id='source', selector='amount'),
        dict(id='owner', kind='csv', evidence_id='source', selector='owner'),
        dict(id='total', kind='sum', depends_on=['amount']),
        dict(id='owners', kind='bundle', depends_on=['owner']),
    ]


def settings():
    return policy(dependency_graph=graph(), requirements=[dict(id='source', source='file',
        path='/fixture/source.csv', input_id='source', include_text=True, max_age_seconds=300,
        question='Are the inputs current?')])


@pytest.mark.parametrize('bad', [
    dict(id='other', kind='bundle', depends_on=['other']),
    dict(id='other', kind='bundle', depends_on=['unknown']),
    dict(id='other', kind='bundle', depends_on=['report', 'report']),
    dict(id='other', kind='sum', depends_on=['owners']),
    dict(id='other', kind='json', evidence_id='source', selector='/~3'),
    dict(id='amount', kind='file', evidence_id='source'),
    dict(id='other', kind='file', evidence_id='nonexistent'),
])
def test_invalid_contract_edges(bad):
    raw = settings()
    raw['dependency_graph'].append(bad)
    with pytest.raises(ValidationError):
        VerificationPolicy(**raw)


def test_projection_requires_explicit_body_permission():
    raw = settings()
    raw['requirements'][0]['include_text'] = False
    with pytest.raises(ValidationError):
        VerificationPolicy(**raw)


def test_disagreeing_hosts_cannot_mix_fields_from_different_versions():
    raw = settings()
    raw['requirements'].append(dict(raw['requirements'][0], id='second-host', agent='dsh'))
    raw['dependency_graph'][2]['evidence_id'] = 'second-host'
    spec = VerificationPolicy(**raw)
    original = (deps.digest(CSV), CSV)
    baseline, _ = deps.evaluate(spec.dependency_graph, {'source': original, 'second-host': original})
    files = {'source': CSV, 'second-host': CSV.replace(b'A,', b'C,')}
    facts = {key: dict(status='conflict', value=dict(exists=True, sha256=deps.digest(data), bytes=len(data)))
             for key, data in files.items()}
    assert deps.recover(spec, baseline, facts, files) == dict(
        mode='strict', reason='source_disagreement', nodes=[])


def test_graph_prunes_propagation_when_aggregate_stays_identical():
    nodes = VerificationPolicy(**settings()).dependency_graph
    baseline, _ = deps.evaluate(nodes, {'source': (deps.digest(CSV), CSV)})
    raw = CSV.replace(b'A,6', b'A,5').replace(b'B,6.5', b'B,7.5')
    _, rows = deps.evaluate(nodes, {'source': (deps.digest(raw), raw)}, baseline,
                            anchors=deps.pin(nodes, baseline, 'run'), scope='run')
    states = {row['id']: row['status'] for row in rows}
    assert states['total'] == 'recomputed'
    assert states['report'] == 'reused'


def test_unaffected_calculation_is_skipped(monkeypatch):
    spec = VerificationPolicy(**settings())
    nodes = spec.dependency_graph
    baseline, _ = deps.evaluate(nodes, {'source': (deps.digest(CSV), CSV)})
    original = copy.deepcopy(baseline)
    raw = CSV.replace(b'A,', b'C,')
    monkeypatch.setattr(deps, 'aggregate', lambda *_: pytest.fail('sum should not run twice'))
    results, rows = deps.evaluate(nodes, {'source': (deps.digest(raw), raw)}, baseline,
                                  anchors=deps.pin(nodes, original, 'run'), scope='run')
    assert baseline == original
    assert results['total'] is baseline['total']
    assert results['report']['digest'] != baseline['report']['digest']
    assert {r['id'] for r in rows if r['status'] == 'recomputed'} == {'owners', 'report'}


def test_json_shape_and_decimal_precision():
    nodes = [deps.DependencyNode(**node) for node in [
        dict(id='doc', kind='file', evidence_id='source'),
        dict(id='section', kind='json', evidence_id='source', selector='/a~1b'),
        dict(id='column', kind='json', evidence_id='source', selector='/a~1b/amount'),
        dict(id='n', kind='count', depends_on=['column']),
        dict(id='total', kind='sum', depends_on=['column']),
    ]]
    before = b'{"a/b":{"amount":[0.1,0.2],"owner":"a"}}'
    after = b'{"a/b":{"owner":"b","amount":[0.1,0.2]}}'
    baseline, _ = deps.evaluate(nodes, {'source': (deps.digest(before), before)})
    result, rows = deps.evaluate(nodes, {'source': (deps.digest(after), after)}, baseline,
                                 anchors=deps.pin(nodes, baseline, 'run'), scope='run')
    assert result['total']['value'] == '0.3' and result['n']['value'] == 2
    assert {r['id'] for r in rows if r['status'] == 'changed'} == {'section', 'doc'}
    assert {r['id'] for r in rows if r['status'] == 'reused'} == {'n', 'total'}
    for invalid in (b'{"a/b":1,"a/b":{}}', b'{"a/b":{"amount":[NaN]}}', b'{}'):
        result, _ = deps.evaluate(nodes, {'source': (deps.digest(invalid), invalid)}, baseline)
        assert 'total' not in result


@pytest.mark.parametrize('raw', [b'owner,owner\nA,1', b'owner,amount\nA', b'owner,amount\nA,NaN',
                                  b'owner,amount\nA,2,3', b'x' * 8193, b'\xff'])
def test_unreliable_sources_require_strict_recheck(raw):
    spec = VerificationPolicy(**settings())
    cache, _ = deps.evaluate(spec.dependency_graph, {'source': (deps.digest(CSV), CSV)})
    facts = {'source': dict(status='conflict', value=dict(exists=True, sha256=deps.digest(raw), bytes=len(raw)))}
    assert deps.recover(spec, cache, facts, {'source': raw})['mode'] == 'strict'
    assert deps.recover(spec, cache, facts, {})['mode'] == 'strict'


@pytest.mark.parametrize('change,reason', [
    ({'value': '21'}, 'value_mismatch'),
    ({'value': 12.5, 'digest': deps.fingerprint(12.5)}, 'value_mismatch'),
    ({'value': '21', 'digest': deps.fingerprint('21')}, 'reference_mismatch'),
    (None, 'cache_missing'),
])
def test_corrupt_value_recomputed_without_invalidating_unchanged_descendants(change, reason):
    nodes = VerificationPolicy(**settings()).dependency_graph
    sources = {'source': (deps.digest(CSV), CSV)}
    baseline, _ = deps.evaluate(nodes, sources)
    original = copy.deepcopy(baseline)
    anchors = deps.pin(nodes, baseline, 'run')
    if change is None:
        del baseline['total']
    else:
        baseline['total'].update(change)
    damaged = copy.deepcopy(baseline)
    result, rows = deps.evaluate(nodes, sources, baseline, anchors=anchors, scope='run')
    assert result == original and baseline == damaged
    assert {n['id']: n['integrity'] for n in rows if n['status'] == 'recomputed'} == {'total': reason}
    assert {n['id'] for n in rows if n['status'] == 'reused'} == {'owners', 'report'}


def test_references_are_run_specific_and_old_cases_recompute():
    nodes = VerificationPolicy(**settings()).dependency_graph
    sources = {'source': (deps.digest(CSV), CSV)}
    baseline, _ = deps.evaluate(nodes, sources)
    anchors = deps.pin(nodes, baseline, 'original')
    for refs, reason in [(None, 'reference_missing'), (anchors, 'reference_mismatch')]:
        result, rows = deps.evaluate(nodes, sources, baseline, anchors=refs, scope='different')
        assert result == baseline
        assert [n['integrity'] for n in rows if n['status'] == 'recomputed'] == [reason] * 3


def create_recovery_case(api):
    data = contract_data()
    data['verification'] = settings()
    data['inputs'][0]['sha256'] = deps.digest(CSV)
    cid = create(api, 'contracts', data)['id']
    plan = plan_data(cid)
    plan['input_versions']['source'] = deps.digest(CSV)
    candidate = create(api, 'candidates', plan, EXEC)['id']
    create(api, 'reviews', dict(candidate_id=candidate, feasible=True, reason='Checked'))
    body = run_data(candidate)
    body.update(inputs=[evidence('source', CSV)], verification_session_id='chat')
    record = create(api, 'runs', body, EXEC)
    return record, record['document']['verification_id']


def test_collect_checks_independent_creation_record(api, monkeypatch):
    _, case = create_recovery_case(api)
    store = main.get_store()
    run(store.insert_permission('task', '/fixture/source.csv', 'read'))

    async def damage_cache():
        async with verification_api.transaction(store, write=True) as db:
            row = await verification_api.load_case(db, 'task', case)
            row['state']['dependency_baseline']['total'].update(value='999', digest=deps.fingerprint('999'))
            await verification_api.save_case(db, row, row['state'])

    async def query(*args):
        return dict(ok=True, evidence=dict(exists=True, sha256=deps.digest(CSV), bytes=len(CSV),
                                           text=CSV.decode()))

    run(damage_cache())
    monkeypatch.setattr(main.get_hub(), 'query_file_evidence', query)
    result = request(api, case, '/collect', {}, headers=EXEC)
    assert result['trusted_state']['remaining']['supplements'] == 1
    nodes = {n['id']: n for n in result['trusted_state']['recovery']['nodes']}
    assert nodes['total']['value'] == '12.5' and nodes['total']['status'] == 'recomputed'
    assert nodes['report']['status'] == 'reused'
    assert result['history'][0]['document']['integrity']['total'] == 'reference_mismatch'
    assert 'dependency_anchors' not in json.dumps(result)
    assert request(api, case)['trusted_state']['recovery'] == result['trusted_state']['recovery']


def test_legacy_snapshot_hidden_and_missing_anchors_force_recalculation(api, monkeypatch):
    _, case = create_recovery_case(api)
    store = main.get_store()
    run(store.insert_permission('task', '/fixture/source.csv', 'read'))

    async def query(*args):
        return dict(ok=True, evidence=dict(exists=True, sha256=deps.digest(CSV), bytes=len(CSV),
                                           text=CSV.decode()))

    async def restore_legacy_state():
        async with verification_api.transaction(store, write=True) as db:
            row = await verification_api.load_case(db, 'task', case)
            for node in row['state']['recovery']['nodes']:
                node.pop('integrity', None)
            await verification_api.save_case(db, row, row['state'])
            await db.execute("""UPDATE verification_audit SET document=json_remove(document,'$.dependency_anchors')
                WHERE case_id=? AND action='created'""", (case,))

    monkeypatch.setattr(main.get_hub(), 'query_file_evidence', query)
    request(api, case, '/collect', {}, headers=EXEC)
    run(restore_legacy_state())
    assert request(api, case)['trusted_state']['recovery'] == dict(
        mode='strict', reason='legacy_snapshot', nodes=[])
    result = request(api, case, '/collect', {}, headers=EXEC)
    nodes = result['trusted_state']['recovery']['nodes']
    assert [n['integrity'] for n in nodes if n['status'] == 'recomputed'] == ['reference_missing'] * 3
    assert not any(n['status'] == 'reused' for n in nodes)


def test_recovery_api_does_not_accept_changed_versions_or_stale_results(api, monkeypatch):
    record, case = create_recovery_case(api)
    raw, fake = CSV, False

    async def query(*args):
        assert args[-1] is True
        return dict(ok=True, evidence=dict(exists=True, sha256=deps.digest(raw), bytes=len(raw),
                                           text='unverified' if fake else raw.decode()))

    monkeypatch.setattr(main.get_hub(), 'query_file_evidence', query)
    denied = request(api, case, '/collect', {}, headers=EXEC)
    assert denied['trusted_state']['recovery']['mode'] == 'strict'
    run(main.get_store().insert_permission('task', '/fixture/source.csv', 'read'))
    raw = CSV.replace(b'A,', b'C,')
    changed = request(api, case, '/collect', {}, headers=EXEC)
    assert changed['decision']['action'] == 'reconcile'
    assert 'dependency_baseline' not in json.dumps(changed)
    assert changed['history'][0]['document']['dependencies']['total'] == 'reused'
    snapshot = changed['trusted_state']
    assert snapshot['remaining']['supplements'] == 0
    assert snapshot['recovery']['mode'] == 'selective'
    with monkeypatch.context() as patch:
        patch.setattr(verification_api, 'time', SimpleNamespace(time=lambda: snapshot['assessed_at'] + 301))
        old = request(api, case)['trusted_state']
        assert old['recovery']['mode'] == 'strict'
        assert old['gaps'] == [dict(id='source', reason='expired')]
    review = review_body(record['id'])
    create(api, 'run-reviews', review, status=409)
    raw, fake = CSV, True
    create(api, 'run-reviews', review, status=409)
    assert request(api, case)['trusted_state']['recovery']['mode'] == 'strict'
    fake = False
    assert create(api, 'run-reviews', review)['document']['status'] == 'accepted'
    store = main.get_store()
    run(store.bind_session('spare', 'task', principal='exec'))
    run(store.bind_session('chat', 'other', principal='exec'))
    request(api, case, headers=EXEC, expected=403)
