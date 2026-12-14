import json
import asyncio
import time

import httpx
import pytest
from pydantic import ValidationError

from app import main, verification_api
from app.verification import (Calibration, SemanticVerifier, VerificationPolicy, calibration_metrics,
                              checked_semantics, fingerprint, route_case, trusted_state)
from test_planning import api, ADMIN, EXEC, contract_data, create, plan_data, run_data
from _sandbox_loop import run


def policy(**changes):
    result = dict(impact='draft', requirements=[dict(id='source', source='review',
        question='Verify original source and request ID', max_age_seconds=300)],
        max_supplements=2, max_model_calls=1, escalation_owners=['admin'])
    result.update(changes)
    return result


def initial():
    return dict(facts={}, supplements=0, model_calls=0, answers={})


@pytest.mark.parametrize('actual,expected,action', [
    (['success'], ['success'], 'ready'), (['fail'], ['success'], 'revise'),
    (['not_executed'], ['success'], 'revise'), (['fail'], ['fail'], 'ready'),
    (['not_executed'], ['not_executed'], 'ready'),
    (['fail'], ['success', 'fail', 'not_executed'], 'ready'),
    (['unknown'], ['success'], 'reconcile'), (['fail', 'success'], ['success'], 'reconcile'),
    (['success'], None, 'configure'),
])
def test_operation_terminal_constraints_are_hard_conditions(actual, expected, action):
    state = initial()
    state['facts']['result'] = dict(status='ok', source='operation', at=10, value={'states': actual})
    state['resolution'] = dict(fingerprint=fingerprint(state['facts']), outcome='approve', reason='Approved')
    state['semantic'] = dict(fingerprint=fingerprint(state['facts']), verdict='supported', citations_verified=True)
    assert decision(state, requirements=[dict(id='result', source='operation', question='Check actual result',
        operation_id='request-1', max_age_seconds=300, expected_states=expected)])['action'] == action


@pytest.mark.parametrize('events,status', [
    (['deny', 'success'], 'conflict'), (['ask', 'fail'], 'conflict'),
    (['ask', 'allow', 'success'], 'ok'), (['deny', 'not_executed'], 'ok'),
    (['allow', 'success', 'allow'], 'conflict'), (['allow', 'success', 'fail'], 'conflict'),
])
def test_operation_status_reconciles_all_permission_attempts(events, status):
    evidence = [dict(segment='permission' if value in ('ask', 'allow', 'deny') else 'execution',
                     state=value) for value in events]
    assert verification_api.operation_status(evidence)[0] == status


def test_new_operation_contracts_require_explicit_states(api):
    requirement = dict(id='result', source='operation', question='Check result', operation_id='request-1', max_age_seconds=300)
    data = contract_data(); data['verification'] = policy(requirements=[requirement])
    assert create(api, 'contracts', data, status=422)['detail'] == 'E_VERIFY_EXPECTED_STATES'
    for states in ([], ['unknown'], ['success', 'success']):
        requirement['expected_states'] = states
        create(api, 'contracts', data, status=422)
    with pytest.raises(ValidationError):
        VerificationPolicy(**policy(requirements=[dict(id='source', source='review', question='Check source',
            max_age_seconds=300, expected_states=['success'])]))


def test_failed_operation_cannot_pass_actual_acceptance(api):
    run_id, case_id = setup_case(api, policy(requirements=[dict(id='result', source='operation',
        question='Did this request succeed?', operation_id='request-1', max_age_seconds=300, expected_states=['success'])]))
    async def insert_receipt():
        from app.permission_reviews import transaction
        async with transaction(main.get_store(), write=True) as db:
            await db.execute('INSERT INTO operation_evidence(event_id,audit_id,session_id,operation_id,segment,event_type,at,state,task_id) '
                'VALUES(?,?,?,?,?,?,?,?,?)', (999, 999, 'chat', 'request-1', 'execution', 'tool_result', 1, 'fail', 'task'))
    run(insert_receipt())
    result = request(api, case_id, '/collect', {}, headers=EXEC)
    assert result['decision']['action'] == 'revise'
    assert result['decision']['terminal_mismatches'] == ['result']
    request(api, case_id, '/decide', dict(question_id='__review__', outcome='approve',
        reason='Attempted override', attest_current_artifact=True), expected=409)
    create(api, 'run-reviews', review_body(run_id), status=409)


def test_legacy_operation_contract_requires_a_new_configured_version(api):
    run_id, case_id = setup_case(api, policy(requirements=[dict(id='result', source='operation',
        question='Check result', operation_id='request-1', max_age_seconds=300, expected_states=['success'])]))
    async def emulate_legacy():
        from app.permission_reviews import transaction
        async with transaction(main.get_store(), write=True) as db:
            async with db.execute("SELECT id,document FROM planning_records WHERE kind='contract'") as cursor:
                records = await cursor.fetchall()
            for record in records:
                document = json.loads(record['document'])
                document['verification']['requirements'][0].pop('expected_states')
                await db.execute('UPDATE planning_records SET document=? WHERE id=?', (json.dumps(document), record['id']))
    run(emulate_legacy())
    assert request(api, case_id)['decision']['action'] == 'configure'
    create(api, 'run-reviews', review_body(run_id), status=409)


def fact(status='ok', text='Revenue 12.5', at=10):
    return dict(status=status, source='review', at=at, value={'text': text, 'reference': 'source:row1'})


def decision(state, **changes):
    return route_case(VerificationPolicy(**policy(**changes)), state, now=20)


def test_router_chooses_by_problem_and_never_uses_model_to_replace_missing_facts():
    state = initial()
    assert decision(state)['action'] == 'collect'
    state['supplements'] = 2
    assert decision(state)['action'] == 'human'
    state['facts'] = {'source': fact('conflict')}
    assert decision(state)['action'] == 'reconcile'
    state['resolution'] = dict(fingerprint=fingerprint(state['facts']), outcome='approve', reason='Human cannot replace facts')
    assert decision(state)['action'] == 'reconcile'
    state['facts']['source'] = fact('forbidden')
    assert decision(state)['action'] == 'blocked'
    state['facts']['source'] = fact('authorization')
    assert decision(state)['action'] == 'human_authorization'
    state['facts']['source'] = fact()
    assert decision(state)['action'] == 'ready'


def test_refreshing_timestamps_does_not_create_new_model_evidence_and_expiry_reopens_checks():
    state = initial(); state['facts']['source'] = fact()
    old = fingerprint(state['facts'])
    state['facts']['source']['at'] = 11
    assert fingerprint(state['facts']) == old
    state['semantic'] = dict(fingerprint=old, verdict='supported', citations_verified=True)
    assert decision(state, semantic_question='Is the claim supported?', semantic_artifact_id='report', generation_model='actor', model_processing_allowed=True)['action'] == 'human'
    assert route_case(VerificationPolicy(**policy()), state, now=400)['action'] == 'collect'
    spec = VerificationPolicy(**policy())
    assert trusted_state(spec, state, now=311)['gaps'] == []
    expired = trusted_state(spec, state, now=312)
    assert expired['gaps'] == [dict(id='source', reason='expired')]
    assert expired['observations']['source']['expires_at'] == 311
    assert expired['fingerprint'] == old


@pytest.mark.parametrize('result', [
    dict(verdict='supported', explanation='yes', citations=[], unresolved=[]),
    dict(verdict='supported', explanation='yes', citations=[dict(evidence_id='claim', quote='12.5')], unresolved=[]),
    dict(verdict='supported', explanation='yes', citations=[dict(evidence_id='source', quote='fictional quote')], unresolved=[]),
    dict(verdict='supported', explanation='yes', citations=[dict(evidence_id='source', quote='   ')], unresolved=[]),
    dict(verdict='supported', explanation='yes', citations=[dict(evidence_id='source', quote='12.5')], unresolved=['Which tax basis?']),
])
def test_supported_requires_real_citations_and_no_unresolved_disagreement(result):
    assert checked_semantics(result, {'source': 'Revenue 12.5'})['verdict'] == 'unclear'


def calibration_data(count=60):
    return dict(model='independent-verifier', impact='draft', minimum_cases=30,
        maximum_false_allow_rate=0.05, rationale='Independently reviewed cases, frozen split', labels=[dict(
            case_id=f'{split}-{index}', split=split, verdict='supported', citations_verified=True,
            correct=True, needs_human=False, evidence_ref=f'fixture/{split}/{index}')
            for split in ('calibration', 'holdout') for index in range(count)])


def test_threshold_calibration_requires_holdout_coverage_and_bounds_not_model_confidence():
    result = calibration_metrics(Calibration(**calibration_data()))
    assert result['usable'] and result['metrics']['holdout']['false_allow_upper_95'] < 0.05
    assert not calibration_metrics(Calibration(**calibration_data(2)))['usable']
    data = calibration_data(); data['labels'][0]['needs_human'] = True
    assert not calibration_metrics(Calibration(**data))['usable']
    data['labels'][1]['case_id'] = data['labels'][0]['case_id']
    with pytest.raises(ValidationError): Calibration(**data)


def setup_case(client, verification_policy):
    data = contract_data(); data['verification'] = verification_policy
    cid = create(client, 'contracts', data)['id']
    candidate = create(client, 'candidates', plan_data(cid), EXEC)['id']
    create(client, 'reviews', dict(candidate_id=candidate, feasible=True, reason='Checked method'))
    body = run_data(candidate); body['verification_session_id'] = 'chat'
    record = create(client, 'runs', body, EXEC)
    return record['id'], record['document']['verification_id']


def request(client, case_id, action='', body=None, headers=ADMIN, expected=200):
    path = '/tasks/task/verification/cases/' + case_id + action
    result = client.get(path, headers=headers) if body is None and not action else client.post(path, headers=headers, json=body)
    assert result.status_code == expected, result.text
    return result.json()


def submit_fact(client, case_id, text='Revenue 12.5'):
    return request(client, case_id, '/facts', dict(evidence_id='source', text=text, reference='original-system/request-1', attest_source=True))


def review_body(run_id):
    return dict(run_id=run_id, scores={'sources': 4}, attest_input_execution=True,
                attest_initial_state=True, attest_evidence=True, reason='Checked current artifact')


@pytest.mark.parametrize('terminal,action', [('success', 'ready'), ('fail', 'revise')])
def test_hub_receipts_reach_contract_verification(api, monkeypatch, terminal, action):
    store = main.get_store()
    monkeypatch.setattr(main.permission_service, 'store', store)
    monkeypatch.setattr(main.hub, 'instruction_store', store)
    monkeypatch.setattr(main, 'sessions', {})
    run(store.insert_permission('task', '/fixture/**', 'read'))
    requirements = [dict(id=op, source='operation', question='Has the operation finished?',
                         operation_id=op, max_age_seconds=300, expected_states=['success'])
                    for op in ('first', 'second')]
    run_id, case_id = setup_case(api, policy(requirements=requirements))
    with api.websocket_connect('/ws/agent?token=planning-exec') as ws:
        ws.send_json(dict(type='hello', agent='codearts', client_os='posix'))
        assert ws.receive_json()['type'] == 'hello_ack'
        for op in ('first', 'second'):
            ws.send_json(dict(type='permit_request', session_id='chat', request_id=op, operation_id=op,
                              tool='bash', command_guard='on', risk_tokens=['echo'], parsed=True,
                              risk_tokens_version=main.policy_service.current().risk_tokens_version))
            assert ws.receive_json()['decision'] == 'allow'
            ws.send_json(dict(type='event', event=dict(session_id='chat', agent='codearts',
                              type='tool_result', timestamp=time.time(),
                              payload=dict(operation_id=op, tool='bash', state=terminal))))
            assert ws.receive_json()['ok']
    collected = request(api, case_id, '/collect', {}, headers=EXEC)
    assert collected['decision']['action'] == action, collected['state']['facts']
    snapshot = collected['trusted_state']
    assert snapshot['observations']['first']['states'] == [terminal]
    assert snapshot['remaining']['supplements'] == 1
    assert snapshot['gaps'] == ([] if action == 'ready' else [
        dict(id=op, reason='terminal_mismatch') for op in ('first', 'second')])
    if action == 'ready':
        assert create(api, 'run-reviews', review_body(run_id))['document']['status'] == 'accepted'
    else:
        create(api, 'run-reviews', review_body(run_id), status=409)


def test_late_receipts_follow_the_permit_and_ambiguous_receipts_stay_unassigned(api, monkeypatch):
    from app.permission_reviews import transaction
    from test_security_hardening import emit

    store = main.get_store()
    monkeypatch.setattr(main.permission_service, 'store', store)
    monkeypatch.setattr(main, 'sessions', {})

    async def scenario():
        async def permit(op, at):
            await emit('chat', 'tool_pre_execute', dict(tool='bash', operation_id=op, parsed=True,
                       command_guard='on', risk_tokens=['echo'],
                       risk_tokens_version=main.policy_service.current().risk_tokens_version), at, permit=True)

        async def receipt(op, at, agent='codearts', **extra):
            await emit('chat', 'tool_result', dict(tool='bash', operation_id=op, state='success',
                       task_id='other', **extra), at, agent=agent)

        await permit('late', 1)
        await permit('shared-id', 2)
        await store.bind_session('chat', 'other', principal='exec')
        await receipt('late', 3)
        await permit('shared-id', 4)
        await receipt('shared-id', 5)
        await receipt('unlinked', 6)
        await receipt('late', 7, agent='dsh')
        await receipt('late', 8, runtime_id='unrelated')
        async with transaction(store) as db:
            async with db.execute("SELECT task_id FROM operation_evidence WHERE segment='execution' ORDER BY event_id") as cur:
                return [row[0] for row in await cur.fetchall()]

    assert run(scenario()) == ['task', None, None, None, None]


def test_actual_acceptance_is_gated_and_human_choice_is_bound_to_current_evidence(api):
    run_id, case_id = setup_case(api, policy(human_questions=[dict(id='tax', kind='business',
        question='Which revenue definition?', owners=['admin'], options=['net', 'gross'])]))
    before = request(api, case_id, headers=EXEC)['trusted_state']
    assert before['gaps'] == [dict(id='source', reason='missing')]
    assert before['run_id'] == run_id and before['answers']['tax'] == 'absent'
    assert before['remaining'] == dict(supplements=2, model_calls=1)
    create(api, 'run-reviews', review_body(run_id), status=409)
    submit_fact(api, case_id)
    body = dict(question_id='tax', option='net', outcome='approve', reason='Net basis is required and reflected in current artifact', attest_current_artifact=True)
    request(api, case_id, '/decide', body, headers=EXEC, expected=403)
    approved = request(api, case_id, '/decide', body)
    assert approved['decision']['action'] == 'ready'
    assert approved['trusted_state']['answers']['tax'] == 'matching'
    assert 'Revenue 12.5' not in json.dumps(approved['trusted_state'])
    submit_fact(api, case_id, 'Revised source basis')
    changed = request(api, case_id)['trusted_state']
    assert changed['action'] == 'human' and changed['answers']['tax'] == 'changed'
    assert changed['remaining'] == before['remaining']
    create(api, 'run-reviews', review_body(run_id), status=409)
    request(api, case_id, '/decide', body)
    assert create(api, 'run-reviews', review_body(run_id))['document']['status'] == 'accepted'
    assert api.get('/tasks/other/verification/cases/' + case_id, headers=ADMIN).status_code == 404


def test_model_advice_uses_actual_artifact_and_cannot_repeat_without_new_evidence(api, monkeypatch):
    calls = []
    class Verifier:
        model = 'independent-verifier'
        async def verify(self, question, claim, sources):
            calls.append((question, claim, sources))
            return dict(verdict='supported', explanation='Source supports total', citations=[dict(evidence_id='source', quote='12.5')], unresolved=[])
    monkeypatch.setattr(verification_api, 'configured_verifier', lambda: Verifier())
    run_id, case_id = setup_case(api, policy(semantic_question='Does evidence support the report?',
        semantic_artifact_id='report', generation_model='actor', model_processing_allowed=True))
    request(api, case_id, '/model', {}, headers=EXEC, expected=409)
    submit_fact(api, case_id)
    response = request(api, case_id, '/model', {}, headers=EXEC)
    assert response['decision']['action'] == 'human'
    assert json.loads(calls[0][1])['total'] == 12.5
    assert calls[0][2] == {'source': 'Revenue 12.5'}
    request(api, case_id, '/model', {}, headers=EXEC, expected=409)
    assert len(calls) == 1
    assert response['state']['model_calls'] == 1
    assert response['trusted_state']['semantic'] == dict(binding='matching', verdict='supported', citations_verified=True)
    assert response['trusted_state']['remaining']['model_calls'] == 0
    assert any(item['action'] == 'model_finished' for item in response['history'])


def test_operation_supplement_does_not_use_an_old_tasks_receipt_for_a_rebound_session(api):
    _, case_id = setup_case(api, policy(requirements=[dict(id='result', source='operation',
        question='Did this request commit?', operation_id='request-1', max_age_seconds=300, expected_states=['success'])]))
    async def insert_receipt():
        from app.permission_reviews import transaction
        async with transaction(main.get_store(), write=True) as db:
            await db.execute('INSERT INTO operation_evidence(event_id,audit_id,session_id,operation_id,segment,event_type,at,state,task_id) '
                'VALUES(?,?,?,?,?,?,?,?,?)', (999, 999, 'chat', 'request-1', 'execution', 'tool_result', 1, 'success', 'previous-task'))
    run(insert_receipt())
    result = request(api, case_id, '/collect', {}, headers=EXEC)
    assert result['decision']['action'] == 'reconcile'
    assert result['state']['facts']['result']['value']['evidence'] == []
    assert result['trusted_state']['gaps'] == [dict(id='result', reason='unknown')]


def test_calibrated_verifier_can_finish_but_cannot_replace_manual_contract_rubrics(api, monkeypatch):
    profile = api.post('/tasks/task/verification/calibrations', headers=ADMIN, json=calibration_data()).json()
    class Verifier:
        model = 'independent-verifier'
        async def verify(self, *_):
            return dict(verdict='supported', explanation='Correct', citations=[dict(evidence_id='source', quote='12.5')], unresolved=[])
    monkeypatch.setattr(verification_api, 'configured_verifier', lambda: Verifier())
    run_id, case_id = setup_case(api, policy(semantic_question='Check total', semantic_artifact_id='report',
        generation_model='actor', model_processing_allowed=True, calibration_profile_id=profile['id']))
    submit_fact(api, case_id)
    assert request(api, case_id, '/model', {}, headers=EXEC)['decision']['action'] == 'ready'
    assert create(api, 'run-reviews', {**review_body(run_id), 'scores': {}}, status=422)['detail'] == 'E_PLAN_RUBRIC'
    assert create(api, 'run-reviews', review_body(run_id))['document']['status'] == 'accepted'


def test_model_disabled_by_default_even_with_complete_facts(api):
    _, case_id = setup_case(api, policy(semantic_question='Check total', semantic_artifact_id='report', generation_model='actor'))
    submit_fact(api, case_id)
    request(api, case_id, '/model', {}, headers=EXEC, expected=409)
    assert request(api, case_id)['decision']['action'] == 'human'


def test_explicit_decision_owner_and_fixed_calibration_split(api):
    _, case_id = setup_case(api, policy(escalation_owners=['different-owner']))
    request(api, case_id, '/facts', dict(evidence_id='source', text='fact', reference='receipt', attest_source=True), expected=403)
    data = calibration_data()
    assert api.post('/tasks/task/verification/calibrations', headers=ADMIN, json=data).status_code == 201
    for item in data['labels']: item['split'] = 'holdout' if item['split'] == 'calibration' else 'calibration'
    assert api.post('/tasks/task/verification/calibrations', headers=ADMIN, json=data).status_code == 409


def test_unconfirmed_work_after_restart_escalates_without_repeating_calls():
    state = initial(); state['facts']['source'] = fact()
    state['model_calls'] = 1
    state['semantic'] = dict(pending=True, fingerprint=fingerprint(state['facts']), started_at=1)
    assert decision(state, semantic_question='Check', generation_model='actor', semantic_artifact_id='report')['action'] == 'human'
    state['collecting'] = dict(id='interrupted', deadline=15)
    state['facts']['source'] = fact('missing')
    state['supplements'] = 2
    assert decision(state)['action'] == 'human'


def test_semantic_provider_uses_isolated_question_and_rejects_redirects(monkeypatch):
    requests, options = [], []
    original = httpx.AsyncClient
    def reply(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json={'choices': [{'message': {'content': json.dumps(dict(
            verdict='supported', explanation='Grounded', citations=[dict(evidence_id='source', quote='12.5')], unresolved=[]))}}]})
    def client(**kwargs):
        options.append(kwargs)
        return original(transport=httpx.MockTransport(reply), **kwargs)
    monkeypatch.setattr(httpx, 'AsyncClient', client)
    result = run(SemanticVerifier('https://verifier.invalid', 'verifier', 'fixture-secret').verify(
        'Check the total', 'Actor says 12.5', {'source': 'Revenue 12.5'}))
    assert result['citations_verified']
    assert options[0]['follow_redirects'] is False
    assert len(requests[0]['messages']) == 2
    assert 'untrusted' in requests[0]['messages'][0]['content']


def test_concurrent_model_requests_share_the_budget(api, monkeypatch):
    calls = []
    class Verifier:
        model = 'independent-verifier'
        async def verify(self, *_):
            calls.append(1)
            await asyncio.sleep(0.1)
            return dict(verdict='supported', explanation='Grounded', citations=[dict(evidence_id='source', quote='12.5')], unresolved=[])
    monkeypatch.setattr(verification_api, 'configured_verifier', lambda: Verifier())
    _, case_id = setup_case(api, policy(semantic_question='Check', semantic_artifact_id='report',
                                      generation_model='actor', model_processing_allowed=True))
    submit_fact(api, case_id)
    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='http://test') as client:
            path = '/tasks/task/verification/cases/' + case_id + '/model'
            results = await asyncio.gather(*[client.post(path, headers=EXEC, json={}) for _ in range(2)])
            assert sorted(result.status_code for result in results) == [200, 409]
    run(scenario())
    assert len(calls) == 1
    assert request(api, case_id)['state']['model_calls'] == 1


def test_business_choice_cannot_skip_semantics_and_semantic_review_cannot_choose_business_basis(api):
    _, case_id = setup_case(api, policy(semantic_question='Check grounding', generation_model='actor',
        semantic_artifact_id='report', human_questions=[dict(id='tax', kind='business',
        question='Which basis?', owners=['admin'], options=['net', 'gross'])]))
    submit_fact(api, case_id)
    request(api, case_id, '/decide', dict(question_id='tax', option='net', outcome='approve',
        reason='Choose net', attest_current_artifact=True), expected=403)
    semantic = request(api, case_id, '/decide', dict(question_id='__review__', outcome='approve',
        reason='Verified claim directly against original source', attest_current_artifact=True))
    assert semantic['decision']['questions'] == ['tax']
    final = request(api, case_id, '/decide', dict(question_id='tax', option='net', outcome='approve',
        reason='Net basis is reflected in the current artifact', attest_current_artifact=True))
    assert final['decision']['action'] == 'ready'


def test_model_response_for_changed_facts_cannot_authorize_acceptance(api, monkeypatch):
    class Verifier:
        model = 'independent-verifier'
        async def verify(self, *_):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='http://test') as client:
                response = await client.post('/tasks/task/verification/cases/' + case_id + '/facts',
                    headers=ADMIN, json=dict(evidence_id='source', text='Revenue revised to 9',
                        reference='original-system/request-2', attest_source=True))
                assert response.status_code == 200
            return dict(verdict='supported', explanation='Old evidence',
                        citations=[dict(evidence_id='source', quote='12.5')], unresolved=[])
    monkeypatch.setattr(verification_api, 'configured_verifier', lambda: Verifier())
    _, case_id = setup_case(api, policy(semantic_question='Check', generation_model='actor',
        semantic_artifact_id='report', model_processing_allowed=True))
    submit_fact(api, case_id)
    result = request(api, case_id, '/model', {}, headers=EXEC)
    assert result['state']['semantic']['stale'] is True
    assert result['decision']['action'] == 'human'
    request(api, case_id, '/model', {}, headers=EXEC, expected=409)


def test_organization_content_policy_cannot_be_bypassed_by_verification_consent(api):
    from app.auth import allow_message_body
    run_id, case_id = setup_case(api, policy())
    context = allow_message_body.set(False)
    try:
        request(api, case_id, expected=403)
        request(api, case_id, '/collect', {}, headers=EXEC, expected=403)
        request(api, case_id, '/facts', dict(evidence_id='source', text='private content',
            reference='original-system', attest_source=True), expected=403)
        create(api, 'run-reviews', review_body(run_id), status=403)
    finally:
        allow_message_body.reset(context)


def test_supplement_does_not_reuse_or_consume_single_use_tool_authorization(api, monkeypatch):
    from app.permission import PermissionService
    from app.pathutil import PathContext, canonicalize
    target = '/fixture/source.txt'
    _, case_id = setup_case(api, policy(requirements=[dict(id='source', source='file', path=target,
        question='Current source version', max_age_seconds=300)]))
    async def seed():
        store = main.get_store()
        aid = await store.insert_authorization('task', target, 'chat', 'read', 'user', 'Read once',
            path_canonical=canonicalize(target, PathContext('posix', '/fixture')).identity,
            client_os='posix', workspace_root='/fixture')
        await store.confirm_authorization(aid, 'admin', one_time=True)
        assert (await PermissionService(store).check('read', target, 'chat', strict=True,
            legacy_fallback=False, unbound_policy='deny', permit_request=True)).decision == 'allow'
        return aid
    aid = run(seed())
    calls = []
    async def query(*args):
        calls.append(args)
        return {'ok': True, 'evidence': {'exists': True, 'sha256': 'a' * 64, 'bytes': 1}}
    monkeypatch.setattr(main.get_hub(), 'query_file_evidence', query)
    assert request(api, case_id, '/collect', {}, headers=EXEC)['decision']['action'] == 'blocked'
    assert not calls and run(main.get_store().get_authorization(aid))['consumed_at'] is None
    run(main.get_store().insert_permission('task', target, 'read'))
    assert request(api, case_id, '/collect', {}, headers=EXEC)['decision']['action'] == 'ready'
    assert len(calls) == 1 and run(main.get_store().get_authorization(aid))['consumed_at'] is None
