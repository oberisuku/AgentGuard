import pytest
from pydantic import ValidationError

from _sandbox_loop import run
from app import dependencies as dag, main
from app.planning import Contract
from test_dependencies import CSV
from test_live_recheck import contract
from test_planning import ADMIN, EXEC, api, create, plan_data
from test_verification import review_body

URL = '/tasks/task/planning/delivery'
INITIAL = b'{"quarter":1}'
SOURCE = '/fixture/source.csv'
DRAFT = '/fixture/draft.json'
REVISION = '/fixture/revision.json'
STATE = '/fixture/initial.json'


def prepare(api, monkeypatch):
    files = {SOURCE: CSV, STATE: INITIAL, DRAFT: b'{"total":12.5,"rows":1,"note":"preserve"}'}
    for path in (*files, REVISION):
        run(main.get_store().insert_permission('task', path, 'read'))

    async def read(agent, session, path, include):
        assert (agent, session, include) == ('codearts', 'chat', True)
        if path not in files:
            return dict(ok=False)
        raw = files[path]
        return dict(ok=True, evidence=dict(exists=True, sha256=dag.digest(raw), bytes=len(raw),
                                           text=raw.decode(), resource_identity=path))

    monkeypatch.setattr(main.get_hub(), 'query_file_evidence', read)
    data = contract()
    data.update(delivery=dict(session_id='chat', initial_path=STATE, draft_path=DRAFT, revision_path=REVISION),
                initial_state_sha256=dag.digest(INITIAL))
    cid = create(api, 'contracts', data)['id']
    proposal = plan_data(cid)
    proposal['input_versions']['source'] = dag.digest(CSV)
    key = create(api, 'candidates', proposal, EXEC)['id']
    create(api, 'reviews', dict(candidate_id=key, feasible=True, reason='Approved plan'))
    return files, dict(candidate_id=key, session_id='chat')


def test_submit_fix_preserve_and_review(api, monkeypatch):
    files, request = prepare(api, monkeypatch)
    status = lambda: api.get(URL, headers=EXEC, params=request).json()
    assert status()['stage'] == 'write_draft'
    original = api.post(URL, headers=EXEC, json=request).json()
    assert original['stage'] == 'revise_fields', original
    assert [f['pointer'] for f in original['fields']] == ['/rows']
    assert status() == original == api.post(URL, headers=EXEC, json=request).json()
    assert api.post('/tasks/task/planning/run-reviews', headers=ADMIN,
                    json=review_body(original['run_id'])).status_code == 409
    fix = dict(request, parent_run_id=original['run_id'])
    files[REVISION] = b'{"total":12.5,"rows":2,"note":"changed"}'
    assert api.post(URL, headers=EXEC, json=fix).json()['detail'] == 'E_DELIVERY_FIELDS'
    files[REVISION] = files[DRAFT].replace(b'"rows":1', b'"rows":3')
    assert api.post(URL, headers=EXEC, json=fix).json()['detail'] == 'E_DELIVERY_FIELDS'
    files[REVISION] = files[DRAFT].replace(b'"rows":1', b'"rows":2')
    result = api.post(URL, headers=EXEC, json=fix).json()
    assert result['stage'] == 'await_acceptance', result
    assert result['parent_run_id'] == original['run_id']
    assert api.post(URL, headers=EXEC, json=fix).json() == result
    assert 'preserve' not in str(result) and '/fixture' not in str(result)
    review = lambda: api.post('/tasks/task/planning/run-reviews', headers=ADMIN, json=review_body(result['run_id']))
    files[REVISION] += b' '
    assert review().json()['detail'] == 'E_DELIVERY_CHANGED'
    files[REVISION] = files[REVISION].strip()
    files[SOURCE] = CSV.replace(b'A,6', b'A,7')
    assert review().status_code == 409
    assert status()['stage'] == 'source_changed'
    files[SOURCE] = CSV
    assert review().status_code == 201
    assert status()['stage'] == 'accepted'


def test_stale_source_and_wrong_session_do_not_submit(api, monkeypatch):
    files, request = prepare(api, monkeypatch)
    assert api.post(URL, headers=ADMIN, json=request).status_code == 403
    assert api.post(URL, headers=EXEC, json=dict(request, session_id='elsewhere')).status_code == 409
    assert api.get(URL, headers=EXEC, params=dict(request, candidate_id='bad')).status_code == 422
    files[SOURCE] += b'C,1\n'
    assert api.post(URL, headers=EXEC, json=request).json()['detail'] == 'E_DELIVERY_SOURCE'
    files[SOURCE] = CSV
    files[STATE] += b' '
    assert api.post(URL, headers=EXEC, json=request).json()['detail'] == 'E_DELIVERY_INITIAL'
    assert api.get(URL, headers=EXEC, params=request).json()['stage'] == 'write_draft'
    files[STATE] = INITIAL
    files[DRAFT] = b'{"total":12.5,"rows":2}'
    assert api.post(URL, headers=EXEC, json=request).json()['stage'] == 'await_acceptance'


@pytest.mark.parametrize('mode', ['publication', 'repair', 'partial', 'same_path'])
def test_delivery_limits(mode):
    data = contract()
    data['delivery'] = dict(session_id='chat', initial_path=STATE, draft_path=DRAFT, revision_path=REVISION)
    if mode == 'publication':
        data['verification']['impact'] = mode
    elif mode == 'repair':
        data['verification']['recheck']['repair'] = dict(max_attempts=1, max_cost=2)
    elif mode == 'partial':
        data['verification']['recheck']['budget'] = 1
    else:
        data['delivery']['revision_path'] = DRAFT
    with pytest.raises(ValidationError):
        Contract(**data)


def test_generated_sales_task(api, monkeypatch, tmp_path):
    import json
    import runpy
    from pathlib import Path
    prepare_example = runpy.run_path(str(Path(__file__).resolve().parents[2] / 'tools/prepare_delivery.py'))['prepare']
    folder = tmp_path / 'sales'
    prepare_example(folder, 'chat')
    with pytest.raises(FileExistsError):
        prepare_example(folder, 'chat')
    example = json.loads((folder / 'contract.json').read_bytes())
    proposal = json.loads((folder / 'candidate.json').read_bytes())
    assert not (folder / 'report.json').exists()
    # Use the POSIX host paths bound by the shared fixture.
    example['delivery'].update(initial_path=STATE, draft_path=DRAFT, revision_path=REVISION)
    example['verification']['requirements'][0]['path'] = SOURCE
    files = {STATE: (folder / 'initial-state.json').read_bytes(), SOURCE: (folder / 'sales.csv').read_bytes(),
             DRAFT: '{"total":299,"rows":2,"unit":"万元"}'.encode()}
    for path in (*files, REVISION):
        run(main.get_store().insert_permission('task', path, 'read'))

    async def read(agent, session, path, include):
        raw = files[path]
        return dict(ok=True, evidence=dict(exists=True, sha256=dag.digest(raw), bytes=len(raw), text=raw.decode()))

    monkeypatch.setattr(main.get_hub(), 'query_file_evidence', read)
    proposal['contract_id'] = create(api, 'contracts', example)['id']
    candidate_id = create(api, 'candidates', proposal, EXEC)['id']
    create(api, 'reviews', dict(candidate_id=candidate_id, feasible=True, reason='Test example'))
    body = dict(candidate_id=candidate_id, session_id='chat')
    draft = api.post(URL, headers=EXEC, json=body).json()
    assert draft['stage'] == 'revise_fields' and draft['fields'][0]['pointer'] == '/total'
    files[REVISION] = files[DRAFT].replace(b'299', b'300')
    result = api.post(URL, headers=EXEC, json=dict(body, parent_run_id=draft['run_id'])).json()
    assert result['stage'] == 'await_acceptance'
    review = dict(review_body(result['run_id']), scores={})
    assert create(api, 'run-reviews', review)['document']['status'] == 'accepted'
