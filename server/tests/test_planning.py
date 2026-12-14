import base64
import hashlib
import io
import json
import sqlite3
import zipfile
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from _sandbox_loop import SandboxLoop, run
from app import auth, main
from app.audit import AuditStore
from app.config import settings
from app.planning import (Artifact, Candidate, Contract, Grant, Run, Weights, compare,
                          exposure, feasibility, inspect_artifact, score, sensitivity, verify_run)


INPUT = b'6,6.5\n'
DIGEST = hashlib.sha256(INPUT).hexdigest()
STATE = hashlib.sha256(b'empty-output-directory').hexdigest()
ADMIN = {'X-AgentGuard-Token': 'planning-admin'}
EXEC = {'X-AgentGuard-Token': 'planning-exec'}


def contract_data(case_id='report'):
    return dict(case_id=case_id, goal='Summarize approved data with sources', initial_state_sha256=STATE, max_horizon_seconds=3600,
        inputs=[dict(id='source', sha256=DIGEST)], artifacts=[dict(id='report', format='json')],
        criteria=[dict(id='total', description='Recomputed total', artifact_id='report',
                       kind='json_number', pointer='/total', expected=12.5, tolerance=0.01),
                  dict(id='sources', description='Substantive answers and grounded citations',
                       artifact_id='report', kind='manual', rubric='1 unsupported; 3 all questions answered with traceable sources; 5 independently reproducible', minimum_score=3)],
        units=[dict(id='approved', description='Approved source file', weight_key='normal', operations=['read']),
               dict(id='other', description='Unneeded adjacent file', weight_key='sensitive', operations=['read'])],
        scopes=[dict(id='file', units=['approved']), dict(id='directory', units=['approved', 'other'])])


def plan_data(contract_id='contract', scope='file', seconds=60):
    return dict(contract_id=contract_id, title=scope, input_versions={'source': DIGEST},
        artifact_ids=['report'], criterion_plan={'total': 'Sum exact source values', 'sources': 'Answer each question and cite source rows'},
        grants=[dict(scope_id=scope, operation='read', start=0, end=seconds)],
        execution_cost=1, steps='Read approved input, compute sum, produce a cited report')


def evidence(item_id, content):
    return dict(id=item_id, content_base64=base64.b64encode(content).decode())


def run_data(candidate_id='candidate', content=b'{"total":12.5,"sources":["source:1"]}'):
    return dict(candidate_id=candidate_id, initial_state_sha256=STATE,
                inputs=[evidence('source', INPUT)], artifacts=[evidence('report', content)])


def weights(sensitive=1):
    return Weights(weights={'normal': {'read': 1}, 'sensitive': {'read': sensitive}}, rationale='Test-only explicit weights')


def test_union_counts_scope_authority_including_unaccessed_neighbors():
    contract = Contract(**contract_data())
    plan = Candidate(**plan_data())
    plan.grants = [Grant(scope_id='file', operation='read', start=0, end=10),
                   Grant(scope_id='file', operation='read', start=5, end=15),
                   Grant(scope_id='directory', operation='read', start=0, end=5)]
    assert exposure(contract, plan.grants) == {('approved', 'read'): 15, ('other', 'read'): 5}
    assert score(contract, plan, weights())['cost'] == 20


def test_pareto_precedes_weights_and_keeps_real_tradeoffs_and_ties():
    contract = Contract(**contract_data())
    narrow, broad = Candidate(**plan_data()), Candidate(**plan_data(scope='directory'))
    for profile in (None, weights(), weights(100000)):
        result = compare(contract, {'a': narrow, 'b': broad}, profile)
        assert result['frontier'] == ['a'] and result['dominated'] == {'b': ['a']}
    broad = Candidate(**plan_data(scope='directory', seconds=10))
    assert compare(contract, {'a': narrow, 'b': broad}, weights())['preferred'] == ['b']
    assert set(compare(contract, {'a': narrow, 'b': broad}, weights(5))['preferred']) == {'a', 'b'}
    report = sensitivity(contract, {'a': narrow, 'b': broad}, weights(4.5))
    assert report['rank_flips'] and report['duration_changes']


@pytest.mark.parametrize('change,expected', [
    ({'input_versions': {'source': '0' * 64}}, 'input_versions'),
    ({'artifact_ids': ['report', 'report']}, 'artifact_ids'),
    ({'criterion_plan': {'total': 'sum'}}, 'criterion_plan'),
    ({'grants': [dict(scope_id='file', operation='write', start=0, end=1)]}, 'authorization_envelope'),
    ({'grants': [dict(scope_id='unknown', operation='read', start=0, end=1)]}, 'authorization_envelope'),
    ({'grants': [dict(scope_id='file', operation='read', start=0, end=3601)]}, 'authorization_envelope'),
])
def test_incompatible_plans_cannot_enter_feasible_pool(change, expected):
    data = plan_data(); data.update(change)
    assert expected in feasibility(Contract(**contract_data()), Candidate(**data))


@pytest.mark.parametrize('bad', [0, -1, float('nan'), float('inf')])
def test_weights_require_explicit_positive_finite_values(bad):
    with pytest.raises(ValidationError):
        weights(bad)


def test_missing_weights_are_not_silently_zero_or_defaulted():
    with pytest.raises(ValueError, match='E_PLAN_WEIGHT_MISSING'):
        score(Contract(**contract_data()), Candidate(**plan_data(scope='directory')),
              Weights(weights={'normal': {'read': 1}}, rationale='Incomplete'))


@pytest.mark.parametrize('payload', [b'{"total":NaN}', b'{"total":1e9999}',
    b'{"total":12.5,"total":99}', b'{"total":true}', b'{"total":"12.5"}',
    b'{"wrong":12.5}', b'not-json', b'{"total":13}'])
def test_fake_or_ambiguous_results_fail_without_crashing(payload):
    report = verify_run(Contract(**contract_data()), Run(**run_data(content=payload)))
    assert report['status'] == 'failed'


def test_actual_artifacts_inputs_and_initial_state_checked_before_manual_review():
    contract = Contract(**contract_data())
    result = verify_run(contract, Run(**run_data()))
    assert result['status'] == 'needs_review'
    assert result['checks']['total']['status'] == 'pass'
    bad = run_data(); bad['inputs'] = [evidence('source', b'new version')]
    bad['initial_state_sha256'] = '0' * 64
    result = verify_run(contract, Run(**bad))
    assert set(result['failures']) == {'input_versions', 'initial_state'}
    bad = run_data(); bad['artifacts'] *= 2
    with pytest.raises(ValueError, match='E_PLAN_EVIDENCE'):
        verify_run(contract, Run(**bad))


def test_docx_expansion_is_bounded_and_no_files_are_extracted():
    data = io.BytesIO()
    with zipfile.ZipFile(data, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('[Content_Types].xml', '<Types/>')
        archive.writestr('word/document.xml', '<document>' + 'x' * 1100000 + '</document>')
    with pytest.raises(ValueError):
        inspect_artifact(Artifact(id='report', format='docx'), data.getvalue())


@pytest.fixture
def api(tmp_path, monkeypatch):
    # Other suites rebuild the process-wide engine without a policy provider.
    # Keep the store, permission lookup and command policy in the same runtime.
    runtime = main.HubRuntime(str(tmp_path / 'planning.sqlite'))
    store = runtime.store
    for name in ('store', 'permission_service', 'policy_service', 'behavior', 'engine', 'sessions'):
        monkeypatch.setattr(main, name, getattr(runtime, name))
    monkeypatch.setattr(auth, 'settings', replace(settings, auth_mode='split',
                      admin_token='planning-admin', exec_token='planning-exec'))
    async def prepare():
        await store.init()
        await store.insert_task('task', 'Fixture', '/fixture', client_os='posix')
        await store.insert_task('other', 'Other task', '/other', client_os='posix')
        await store.bind_session('chat', 'task', principal='exec')
    run(prepare())
    with TestClient(main.app, backend_options={'loop_factory': SandboxLoop}) as client:
        yield client


def create(api, path, data, headers=ADMIN, status=201):
    response = api.post('/tasks/task/planning/' + path, headers=headers, json=data)
    assert response.status_code == status, response.text
    return response.json()


def proposed(api, cid):
    left = create(api, 'candidates', plan_data(cid), EXEC)['id']
    right = create(api, 'candidates', plan_data(cid, 'directory', 10), EXEC)['id']
    for candidate_id in (left, right):
        create(api, 'reviews', dict(candidate_id=candidate_id, feasible=True, reason='Reviewed tool chain and sufficient input coverage'))
    return left, right


def test_full_contract_comparison_calibration_and_result_acceptance(api):
    cid = create(api, 'contracts', contract_data())['id']
    left, right = proposed(api, cid)
    label = create(api, 'labels', dict(left=left, right=right, preferred='right', split='calibration', reason='Shorter exposure acceptable for this non-sensitive fixture'))['id']
    profile = weights().model_dump(); profile['calibration_label_ids'] = [label]
    pid = create(api, 'weights', profile)['id']
    result = create(api, 'compare', dict(contract_id=cid, profile_id=pid), status=200)
    assert result['preferred'] == [right] and result['contract_equivalent_candidates'] == []
    assert result['calibration_status'] == 'human_calibrated'
    first = create(api, 'runs', run_data(left), EXEC)['id']
    create(api, 'run-reviews', dict(run_id=first, scores={'sources': 3}, attest_input_execution=True,
        attest_initial_state=True, attest_evidence=True, reason='Checked actual execution, initial snapshot and original report'))
    result = create(api, 'compare', dict(contract_id=cid), status=200)
    assert result['contract_equivalent_candidates'] == []
    bad = create(api, 'runs', run_data(right, b'{"total":100}'), EXEC)['id']
    reviewed = create(api, 'run-reviews', dict(run_id=bad, scores={'sources': 5}, attest_input_execution=True,
        attest_initial_state=True, attest_evidence=True, reason='Manual score cannot override failed factual check'))
    assert reviewed['document']['status'] == 'rejected'
    second_data = run_data(right)
    second_data['actual_grants'] = [dict(scope_id='directory', operation='read', start=0, end=20)]
    second = create(api, 'runs', second_data, EXEC)['id']
    create(api, 'run-reviews', dict(run_id=second, scores={'sources': 4}, attest_input_execution=True,
        attest_initial_state=True, attest_evidence=True, reason='Independent inspection of second execution'))
    result = create(api, 'compare', dict(contract_id=cid, profile_id=pid), status=200)
    assert set(result['contract_equivalent_candidates']) == {left, right}
    assert result['run_costs'][second]['cost'] == 40
    assert result['run_costs'][second]['source'] == 'reported_manifest'
    # Failed or unreviewed attempts remain in the utility denominator.
    create(api, 'runs', run_data(left, b'{"total":999}'), EXEC)
    utility = api.get('/tasks/task/planning/validation/' + pid, headers=ADMIN).json()['utility']['calibration']
    assert utility['total_runs'] == 4 and utility['failed_runs'] == 2 and utility['acceptance_rate'] == 0.5
    with sqlite3.connect(main.store.db_path) as db:
        assert db.execute('SELECT COUNT(*) FROM task_permissions').fetchone()[0] == 0
        assert db.execute('SELECT COUNT(*) FROM task_authorizations').fetchone()[0] == 0
    version = api.get('/tasks/task/planning', headers=ADMIN).json()['items']
    assert all(len(row['digest']) == 64 for row in version)
    assert next(row for row in version if row['id'] == second)['document']['exposure_increases']
    assert all('content_base64' not in json.dumps(row) for row in version)
    assert create(api, 'run-reviews', dict(run_id=second, scores={'sources': 5}, attest_input_execution=True,
        attest_initial_state=True, attest_evidence=True, reason='Duplicate'), status=409)['detail'] == 'E_PLAN_ALREADY_REVIEWED'


def test_auth_task_isolation_holdout_split_and_draft_weights(api):
    assert api.get('/planning/tasks').status_code == 401
    assert api.get('/planning/tasks', headers=EXEC).status_code == 403
    assert api.get('/tasks/task/planning', headers=EXEC).status_code == 403
    assert api.post('/tasks/task/planning/contracts', headers=EXEC, json=contract_data()).status_code == 403
    cid = create(api, 'contracts', contract_data())['id']
    left, right = proposed(api, cid)
    assert api.post('/tasks/other/planning/candidates', headers=EXEC, json=plan_data(cid)).status_code == 403
    assert api.post('/tasks/other/planning/candidates', headers=ADMIN, json=plan_data(cid)).status_code == 404
    create(api, 'reviews', dict(candidate_id=left, feasible=True, reason='Forged'), EXEC, status=403)
    hid = create(api, 'labels', dict(left=left, right=right, preferred='right', split='holdout', reason='Blind human preference'))['id']
    profile = weights().model_dump(); profile['calibration_label_ids'] = [hid]
    assert create(api, 'weights', profile, status=409)['detail'] == 'E_PLAN_HOLDOUT_LEAK'
    cid2 = create(api, 'contracts', contract_data())['id']
    a2, b2 = proposed(api, cid2)
    assert create(api, 'labels', dict(left=a2, right=b2, preferred='left', split='calibration', reason='Cannot change grouping via version'), status=409)['detail'] == 'E_PLAN_SPLIT'
    pid = create(api, 'weights', weights().model_dump())['id']
    context = api.get('/tasks/task/planning/context', headers=EXEC).json()
    assert context['contracts'][0]['id'] == cid
    assert all('rationale' not in row and 'calibration_label_ids' not in row for row in context['profiles'])
    assert api.get('/tasks/other/planning/context', headers=EXEC).status_code == 403
    estimate = create(api, 'estimates', dict(candidate=plan_data(cid), profile_id=pid), EXEC, status=200)
    assert estimate['prediction']['cost'] == 60 and estimate['requires_feasibility_review']
    invalid = plan_data(cid); invalid['input_versions'] = {}
    estimate = create(api, 'estimates', dict(candidate=invalid, profile_id=pid), EXEC, status=200)
    assert estimate['checks'] == ['input_versions'] and estimate['prediction'] is None
    result = create(api, 'compare', dict(contract_id=cid, profile_id=pid), status=200)
    assert result['calibration_status'] == 'draft'
    report = api.get('/tasks/task/planning/validation/' + pid, headers=ADMIN).json()
    assert report['metrics']['holdout']['case_agreement'] == 1
    assert report['metrics']['calibration']['case_agreement'] is None
    assert report['utility']['holdout']['acceptance_rate'] is None
    create(api, 'labels', dict(left=right, right=left, preferred='left', split='holdout', reason='Duplicate reversed pair'), status=409)
    # Deleting and recreating an ID must not inherit the previous task's contract/labels.
    assert api.delete('/tasks/task', headers=ADMIN).status_code == 204
    assert api.post('/tasks', headers=ADMIN, json=dict(task_id='task', goal='New', work_dir='/fixture')).status_code == 200
    assert api.get('/tasks/task/planning', headers=ADMIN).json()['items'] == []


def test_unreviewed_plans_are_excluded_and_cannot_self_accept(api):
    cid = create(api, 'contracts', contract_data())['id']
    candidate_id = create(api, 'candidates', plan_data(cid), EXEC)['id']
    result = create(api, 'compare', dict(contract_id=cid), status=200)
    assert result['excluded'] == [candidate_id] and not result['frontier']
    create(api, 'runs', run_data(candidate_id), EXEC, status=409)
    create(api, 'run-reviews', dict(run_id='untrusted', scores={'sources': 5}, attest_input_execution=True,
        attest_initial_state=True, attest_evidence=True, reason='Agent claims success'), EXEC, status=403)


def test_planning_records_are_isolated_by_space_and_served_by_actual_app(tmp_path):
    from app.spaces import create_app
    from test_spaces import headers
    bootstrap = 'planning-bootstrap-' + 'b' * 40
    with TestClient(create_app(tmp_path, bootstrap), backend_options={'loop_factory': SandboxLoop}) as api:
        owners = [api.post('/space/bootstrap', headers=headers(bootstrap), json={
            'name': name, 'kind': 'private', 'manager_name': 'Owner'}).json() for name in ('One', 'Two')]
        task_ids = []
        for owner in owners:
            body = dict(session_id='chat', runtime_id='runtime', workspace_root='/fixture', client_os='posix')
            draft = api.post('/space/workspaces/register', headers=headers(owner['tokens']['exec']), json=body).json()
            result = api.post('/space/workspaces/' + draft['workspace_id'] + '/approve', headers=headers(owner['tokens']['web']))
            assert result.status_code == 200
            ready = api.post('/space/workspaces/register', headers=headers(owner['tokens']['exec']), json=body).json()
            task_ids.append(ready['task_id'])
        assert task_ids[0] == task_ids[1]
        path = '/tasks/' + task_ids[0] + '/planning'
        one_web, two_web = (headers(owner['tokens']['web']) for owner in owners)
        cid = api.post(path + '/contracts', headers=one_web, json=contract_data()).json()['id']
        assert api.get(path, headers=two_web).json()['items'] == []
        assert api.post(path + '/candidates', headers=two_web, json=plan_data(cid)).status_code == 404
        assert api.get(path + '/context', headers=headers(owners[0]['tokens']['exec'])).json()['contracts'][0]['id'] == cid
        for asset in ('planning_page.js', 'index.html'):
            assert api.get('/ui/' + asset).status_code == 200
