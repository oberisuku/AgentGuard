"""D11 version joins, field projection, timing, member-local scheduling and evidence grades."""
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from app import dependencies as dag, lineage, main
from app.planning import Contract
from test_dependencies import CSV
from test_live_recheck import contract, fixture
from test_planning import ADMIN, EXEC, api, contract_data, create, evidence, plan_data, run_data
from test_verification import policy, request, review_body
from _sandbox_loop import run


def producer():
    data = contract(1)
    data['artifacts'][0]['resource_id'] = 'quarter.sales'
    data['verification']['recheck'].update(calibration={'source': [6, 2, 6]},
        objectives=dict(completion=1, propagation=1, future=1, discover=True))
    return data


def test_end_to_end_historical_consumer_and_scheduling(api, monkeypatch):
    files = fixture(monkeypatch)
    store = main.get_store()
    run(store.bind_session('consumer', 'other', principal='exec'))
    run(store.insert_permission('other', '/other/sales.json', 'read'))
    content = b'{"total":12.5,"rows":2}'
    cid = create(api, 'contracts', producer())['id']
    plan = plan_data(cid)
    plan['input_versions']['source'] = dag.digest(CSV)
    candidate = create(api, 'candidates', plan, EXEC)['id']
    create(api, 'reviews', dict(candidate_id=candidate, feasible=True, reason='Reviewed'))

    def produce(raw):
        files[0] = CSV
        body = run_data(candidate, raw)
        body.update(inputs=[evidence('source', CSV)], verification_session_id='chat')
        record = create(api, 'runs', body, EXEC)
        case = record['document']['verification_id']
        snapshot = request(api, case, '/collect', {}, headers=EXEC)['trusted_state']['recheck']
        return record['id'], case, snapshot

    rid, case, first = produce(content)
    path = f'/tasks/task/planning/runs/{rid}/dependencies'
    assert first['discovery']['count'] == 0 and first['trace'][0]['node'] == 'total'
    assert api.get(path, headers=EXEC).status_code == 403
    assert api.get(path.replace('/task/', '/other/'), headers=ADMIN).status_code == 404
    assert api.get(path, headers=ADMIN).json()['edges'] == []
    create(api, 'run-reviews', review_body(rid))

    def other(path, body):
        response = api.post('/tasks/other/planning/' + path, json=body, headers=ADMIN)
        assert response.status_code == 201, response.text
        return response.json()

    downstream = contract_data('distribution')
    downstream['inputs'][0].update(resource_id='quarter.sales', sha256=dag.digest(content))
    downstream['verification'] = policy(requirements=[dict(id='raw', source='file', input_id='source',
        path='/other/sales.json', include_text=True, question='Check report', max_age_seconds=300)],
        dependency_graph=[dict(id='items', kind='json', selector='/rows', evidence_id='raw')])
    target = other('contracts', downstream)['id']
    assert api.get(path, headers=ADMIN).json()['edges'][0]['reason'] == 'unverified'
    plan = plan_data(target)
    plan['input_versions']['source'] = dag.digest(content)
    consumer = other('candidates', plan)['id']
    other('reviews', dict(candidate_id=consumer, feasible=True, reason='Reviewed'))
    body = run_data(consumer)
    body.update(inputs=[evidence('source', content)], verification_session_id='consumer')
    files[0] = content
    execution = other('runs', body)
    assert api.get(path, headers=ADMIN).json()['edges'][0]['reason'] == 'unverified'
    review = other('run-reviews', review_body(execution['id']))
    assert review['document']['status'] == 'accepted'
    graph = api.get(path, headers=ADMIN).json()
    edge, = graph['edges']
    assert edge['reason'] == 'observed' and edge['checks'] == ['rows'] and edge['projections'] == ['items']
    assert '/other/' not in json.dumps(graph) and dag.digest(content) not in json.dumps(graph)
    files[0] = CSV
    assert request(api, case)['trusted_state']['recheck'] == first
    _, _, second = produce(content)
    assert second['discovery']['count'] == 1 and second['trace'][0]['node'] == 'rows'
    assert 'other' not in json.dumps(second)
    updated, _, changed = produce(b'{"total":12.5,"rows":3}')
    assert changed['discovery']['count'] == 0 and changed['trace'][0]['node'] == 'total'
    new = api.get(path.replace(rid, updated), headers=ADMIN).json()
    assert new['edges'][0]['reason'] == 'version_changed'
    run(store.delete_task('other'))
    assert not api.get(path, headers=ADMIN).json()['edges']


def origin():
    return dict(task='sales', artifact='summary', resource='quarter', version='v1', seq=2,
                fields=[('/entries/0', {'first'}), ('/entries_total', {'total'})],
                terms={'sales'}, valid=True)


def consumer():
    return dict(task='costs', seq=4, result=dict(inputs={'raw': 'v1'}, artifacts={'cost': {'sha256': 'v2'}}),
        contract=dict(goal='计算营业收入', inputs=[dict(id='raw', resource_id='quarter', sha256='v1')],
            artifacts=[dict(id='cost', resource_id='cost')],
            verification=dict(dependency_graph=[
                dict(id='calc', kind='sum', depends_on=['column']),
                dict(id='column', kind='json', evidence_id='read', selector='/entries', depends_on=[])],
                recheck=dict(targets=[dict(node_id='calc', artifact_id='cost', pointer='/value')]))),
        evidence=dict(files={'read': dict(input='raw', operation=True)}, observed=['column', 'calc'], matched=['calc']))


@pytest.mark.parametrize('mode,reason', [
    ('copy', 'content_only'), ('earlier', 'unverified'), ('changed', 'version_changed'),
    ('missing', 'unverified'), ('wrong_input', 'unverified'), ('similar', 'semantic')])
def test_hints_never_vote(mode, reason):
    row = consumer()
    spec = row['contract']['inputs'][0]
    if mode == 'copy':
        spec.pop('resource_id')
    elif mode == 'earlier':
        row['seq'] = 1
    elif mode == 'changed':
        spec['sha256'] = 'v2'
    elif mode == 'missing':
        row['evidence'] = {}
    elif mode == 'wrong_input':
        row['result']['inputs']['raw'] = 'wrong'
    else:
        spec.update(resource_id='different', sha256='v3')
    graph = lineage.connect([origin()], [row])
    edge, = graph['edges']
    assert edge['reason'] == reason and not edge['checks']
    cfg = Contract(**producer()).verification
    obj = cfg.recheck.compile_objectives(cfg.dependency_graph)
    assert lineage.integrate(cfg.recheck.objectives, obj, graph)[0] is obj


def test_transitive_lineage_requires_checked_projection():
    row = consumer()
    last = consumer()
    last.update(task='budget', seq=6)
    last['contract']['inputs'][0].update(resource_id='cost', sha256='v2')
    last['contract']['verification']['dependency_graph'][1]['selector'] = '/value'
    last['result']['inputs']['raw'] = 'v2'
    edges = lineage.connect([origin()], [row, last])['edges']
    verified = [e for e in edges if e['reason'] == 'observed']
    assert [e['consumer'] for e in verified] == ['costs', 'budget']
    assert all(e['checks'] == ['first'] and e['operation'] for e in verified)
    row['evidence']['matched'] = []
    assert not any(e['producer'] == 'costs' for e in lineage.connect([origin()], [row, last])['edges'])


@pytest.mark.parametrize('state,path,expected', [('success', '/q', True), ('fail', '/q', False),
                                                ('success', '/different', False)])
def test_capture_attaches_only_matching_successful_operations(state, path, expected):
    data = producer()
    data['verification']['requirements'][0]['path'] = '/q'
    data['verification']['requirements'].append(dict(id='op', source='operation', operation_id='read',
        expected_states=['success'], question='Read complete?', max_age_seconds=60))
    facts = dict(source=dict(status='ok', value=dict(exists=True, sha256=dag.digest(CSV))),
                 op=dict(status='ok', value=dict(states=[state], evidence=[
                     dict(segment='permission', event_id=1, state='allow', target=path),
                     dict(segment='execution', event_id=2, state=state)])))
    snapshot = lineage.capture(Contract(**data), dict(state=dict(facts=facts), trusted_state={}, session_id='s'))
    assert snapshot['files']['source']['operation'] is expected
    assert '/q' not in json.dumps(snapshot)


def test_explicit_discovery_and_identity_validation():
    for config in [dict(discover='yes'), dict(completion=0, propagation=0), dict(future=0)]:
        data = producer()
        data['verification']['recheck']['objectives'].update(config)
        with pytest.raises(ValidationError):
            Contract(**data)
    data = producer()
    data['artifacts'][0]['resource_id'] = '/tmp/invalid'
    with pytest.raises(ValidationError):
        Contract(**data)


def test_ambiguous_origins_and_limits_do_not_vote():
    duplicate = consumer()
    duplicate.update(task='unrelated', seq=3)
    duplicate['contract']['inputs'][0].update(resource_id='unrelated', sha256='different')
    duplicate['contract']['artifacts'][0]['resource_id'] = 'quarter'
    duplicate['result']['artifacts']['cost']['sha256'] = 'v1'
    graph = lineage.connect([origin()], [duplicate, consumer()])
    edge = graph['edges'][-1]
    assert edge['reason'] == 'ambiguous' and not edge['checks']
    cfg = Contract(**producer()).verification
    obj = cfg.recheck.compile_objectives(cfg.dependency_graph)
    assert lineage.integrate(cfg.recheck.objectives, obj, dict(truncated=True, edges=[]))[0] is obj


def test_demo_is_generated_by_scheduler():
    from experiments import lineage_demo
    cases = lineage_demo.run()
    for reason, case in cases.items():
        assert case['reason'] == reason
        assert case['selected'] == ('low' if reason == 'observed' else 'total')
        assert case['count'] == (2 if reason == 'observed' else 0)
    dest = Path(__file__).resolve().parents[1] / 'web/lineage_demo.js'
    assert dest.read_text(encoding='utf8') == lineage_demo.web_module()
