"""Accepted sales report -> linked plan -> independently reviewed versions."""
import base64
import copy
import json

from _sandbox_loop import run
from app import dependencies as dag, main
from test_dependencies import CSV
from test_live_recheck import contract, fixture
from test_planning import ADMIN, EXEC, api, evidence, plan_data, run_data
from test_verification import review_body


def accepted_chain(api, monkeypatch, *, fixed_total=False):
    current = fixture(monkeypatch)
    store = main.get_store()
    run(store.bind_session('purchasing', 'other', principal='exec'))
    run(store.insert_permission('other', '/other/report.json', 'read'))

    def approve(task, data, raw, content, candidate_data=None):
        def post(path, payload):
            response = api.post('/tasks/' + task + '/planning/' + path, headers=ADMIN, json=payload)
            assert response.status_code == 201, response.text
            return response.json()

        current[0] = raw
        cid = post('contracts', data)['id']
        if candidate_data is None:
            plan = plan_data(cid)
            plan['input_versions']['source'] = dag.digest(raw)
        else:
            plan = dict(candidate_data, contract_id=cid)
            assert plan['input_versions'] == {'source': dag.digest(raw)}
            assert plan['grants'] == plan_data(cid)['grants']
        candidate = post('candidates', plan)['id']
        post('reviews', dict(candidate_id=candidate, feasible=True, reason='Checked'))
        body = run_data(candidate, content)
        body.update(inputs=[evidence('source', raw)], verification_session_id='chat' if task == 'task' else 'purchasing')
        record = post('runs', body)
        assert post('run-reviews', review_body(record['id']))['document']['status'] == 'accepted'
        return record['id']

    data = contract()
    data['artifacts'][0]['resource_id'] = 'quarter.sales'
    data['criteria'][0].update(pointer='/year', expected=2026)
    data['verification']['recheck']['targets'][0]['pointer'] = '/sales/0'
    if fixed_total:
        data['criteria'][0].update(pointer='/sales/0', expected=12.5)
    report = b'{"year":2026,"sales":[12.5],"rows":2,"note":"keep"}'
    rid = approve('task', data, CSV, report)
    data = contract()
    data['inputs'][0].update(resource_id='quarter.sales', sha256=dag.digest(report))
    data['criteria'][0].update(pointer='/year', expected=2026)
    data['verification']['requirements'][0]['path'] = '/other/report.json'
    data['verification']['dependency_graph'] = [
        dict(id='amounts', kind='json', selector='/sales', evidence_id='source'),
        dict(id='total', kind='sum', depends_on=['amounts']),
        dict(id='rows', kind='count', depends_on=['amounts'])]
    order = b'{"year":2026,"total":12.5,"rows":1}'
    other = approve('other', data, report, order)
    url = '/tasks/task/planning/runs/' + rid + '/recovery'
    plan = api.get(url, headers=ADMIN)
    assert plan.status_code == 200, plan.text
    assert [s['run_id'] for s in plan.json()['steps']] == [rid, other]
    changed = CSV.replace(b'A,6', b'A,7')
    body = dict(snapshot=plan.json()['snapshot'], uploads=[
        dict(run_id=rid, inputs=[evidence('source', changed)], artifacts=[evidence('report', report)]),
        dict(run_id=other, artifacts=[evidence('report', order)])])
    return url, body, changed, approve


def test_new_value_must_pass_original_criterion(api, monkeypatch):
    url, body, _, _ = accepted_chain(api, monkeypatch, fixed_total=True)
    response = api.post(url, headers=ADMIN, json=body)
    assert response.status_code == 409
    assert '验收条件' in response.json()['detail']['message']
    assert 'steps' not in response.json()


def test_cascade_and_reaccept(api, monkeypatch):
    url, body, changed, approve = accepted_chain(api, monkeypatch)
    def history():
        return [api.get('/tasks/' + task + '/planning', headers=ADMIN).json() for task in ('task', 'other')]
    initial = history()
    result = api.post(url, headers=ADMIN, json=body)
    assert result.status_code == 200, result.text
    assert result.json()['status'] == 'needs_review'
    first, second = result.json()['steps']
    assert first['recomputed'] == ['total'] and first['reused'] == ['rows']
    assert second['recomputed'] == ['rows', 'total']
    assert initial == history()
    report, order = [base64.b64decode(s['artifacts'][0]['content_base64']) for s in (first, second)]
    assert report == b'{"year":2026,"sales":[13.5],"rows":2,"note":"keep"}'
    assert json.loads(order)['total'] == 13.5
    assert second['contract']['inputs'][0]['sha256'] == dag.digest(report)
    approve('task', first['contract'], changed, report, first['candidate'])
    approve('other', second['contract'], report, order, second['candidate'])
    assert api.post(url, headers=ADMIN, json=body).status_code == 409


def test_no_partial_outputs_or_unapproved_updates(api, monkeypatch):
    url, body, _, _ = accepted_chain(api, monkeypatch)
    assert api.get(url, headers=EXEC).status_code == 403
    assert api.post(url, json=body, headers=EXEC).status_code == 403
    for problem in ('missing', 'wrong', 'stale', 'invalid', 'duplicate'):
        attempt = copy.deepcopy(body)
        if problem == 'missing':
            attempt['uploads'].pop()
        if problem == 'wrong':
            attempt['uploads'][1]['artifacts'] = [evidence('report', b'{}')]
        if problem == 'stale':
            attempt['snapshot'] = 'a' * 64
        if problem == 'invalid':
            attempt['uploads'][0]['inputs'] = [evidence('source', b'owner\nA\nB\n')]
        if problem == 'duplicate':
            attempt['uploads'].append(attempt['uploads'][0])
        response = api.post(url, headers=ADMIN, json=attempt)
        assert response.status_code == 409 and 'content_base64' not in response.text
        assert response.json()['detail']['code'] == 'E_RECOVERY_REVIEW'
    body['uploads'][0]['inputs'] = [evidence('source', CSV.replace(b'A,6', b'C,6'))]
    first, second = api.post(url, headers=ADMIN, json=body).json()['steps']
    assert first['updated'] == second['updated'] == []
    assert second['reused'] == ['rows', 'total'] and not second['recomputed']
