import time

from _sandbox_loop import run
from app.models import AuditRecord, Event, Verdict
from test_permission_reviews import ADMIN, EXEC, client, permit, seed, set_up


def test_onboarding_checks_rules_and_scope(tmp_path, monkeypatch):
    store = set_up(tmp_path, monkeypatch)

    async def scenario():
        await seed(store)
        async with client() as api:
            result = await api.get('/onboarding/check', headers=ADMIN)
            assert result.json()['missing'] == ['task_id', 'session_id']
            await store.insert_task('new', 'guide', 'C:/work', client_os='windows')
            await store.insert_permission('new', 'C:/work/reports', 'read')
            await store.bind_session('chat', 'new', principal='exec')
            await store.bind_session('private', 't', principal='admin')
            reply = await api.get('/onboarding/check?session_id=chat', headers=EXEC)
            assert reply.json()['ok']
            assert any('/**' in hint for hint in reply.json()['hints'])
            assert reply.json()['can_bind']
            assert not (await api.get('/onboarding/check?session_id=chat', headers=ADMIN)).json()['can_bind']
            assert (await api.get('/onboarding/check?session_id=private', headers=EXEC)).status_code == 403
            rule = '/onboarding/tasks/new/permissions'
            assert (await api.post(rule, headers=EXEC, json={'path': 'reports/**', 'level': 'read'})).status_code == 403
            assert (await api.post(rule, headers=ADMIN, json={'path': 'C:/elsewhere/**', 'level': 'write'})).status_code == 403
            assert (await api.post(rule, headers=ADMIN, json={'path': 'reports/**', 'level': 'read'})).status_code == 200
            covered = (await api.get('/onboarding/check?session_id=chat', headers=EXEC)).json()
            assert covered['ok'] and not covered['hints']

    run(scenario())


def test_suggestions_confirm_boundary_and_revocation(tmp_path, monkeypatch):
    store = set_up(tmp_path, monkeypatch)

    async def scenario():
        await seed(store)
        await store.bind_session('chat', 't', principal='exec', client_os='windows', workspace_root='C:/work')
        await store.bind_session('other', 't', principal='admin', client_os='windows', workspace_root='C:/work')
        async with client() as api:
            async def suggest(path, headers=EXEC, session='chat'):
                return await api.post('/tasks/t/authorize', headers=headers, json={
                    'path': path, 'session_id': session, 'operation': 'write',
                    'reason': 'export report', 'source': 'agent_suggestion',
                })

            response = await suggest('reports/manual.txt')
            assert response.status_code == 200, response.text
            first = response.json()['auth_id']
            assert (await permit('chat', 'reports/manual.txt'))['decision'] == 'ask'
            assert (await suggest('C:/elsewhere/escape.txt')).json()['detail'] == 'E_SUGGESTION_OUT_OF_SCOPE'
            assert (await suggest('reports/private.txt', session='other')).status_code == 422
            await suggest('reports/admin-only.txt', headers=ADMIN, session='other')
            items = (await api.get('/suggestions', headers=EXEC)).json()['items']
            assert [row['suggestion_id'] for row in items] == [first]
            assert items[0]['reason'] == 'export report'
            endpoint = f'/suggestions/{first}/decide'
            assert (await api.post(endpoint, headers=EXEC, json={'action': 'confirm'})).status_code == 403
            assert (await api.post(endpoint, headers=ADMIN, json={'action': 'confirm'})).json()['status'] == 'confirmed'
            assert (await api.post(endpoint, headers=ADMIN, json={'action': 'reject'})).status_code == 409
            assert (await permit('chat', 'reports/manual.txt'))['decision'] == 'allow'

            boundary = '/tasks/t/automation-boundary'
            fail = await api.put(boundary, headers=ADMIN, json={'path': 'C:/elsewhere', 'operation': 'write'})
            assert fail.status_code == 422
            assert (await api.put(boundary, headers=EXEC, json={'path': 'reports'})).status_code == 403
            assert (await api.put(boundary, headers=ADMIN, json={'path': 'reports', 'operation': 'write'})).json()['enabled']
            assert (await suggest('reports/auto.txt')).json()['status'] == 'confirmed'
            assert (await permit('chat', 'reports/auto.txt'))['decision'] == 'allow'
            outside = (await suggest('reports-neighbor/pending.txt')).json()
            assert outside['status'] == 'pending'
            assert (await permit('chat', 'reports-neighbor/pending.txt'))['decision'] == 'ask'
            reject = await api.post(f"/suggestions/{outside['auth_id']}/decide", headers=ADMIN, json={'action': 'reject'})
            assert reject.json()['status'] == 'rejected'
            legacy = await api.post(f"/tasks/t/authorizations/{outside['auth_id']}/confirm",
                                    headers=ADMIN, json={'action': 'confirm'})
            assert legacy.status_code == 409
            assert not (await api.put(boundary, headers=ADMIN, json={'enabled': False})).json()['enabled']
            assert (await permit('chat', 'reports/auto.txt'))['decision'] == 'ask'
            assert (await permit('chat', 'reports/manual.txt'))['decision'] == 'allow'
            await store.insert_permission('t', 'C:/work/reports/manual.txt', 'deny')
            assert (await permit('chat', 'reports/manual.txt'))['decision'] == 'deny'

    run(scenario())


def test_preferences_are_scoped_confirmed_and_single_use(tmp_path, monkeypatch):
    store = set_up(tmp_path, monkeypatch)

    async def scenario():
        await store.init()
        await store.insert_task('t', 'review', 'C:/work', client_os='windows')
        await store.insert_permission('t', 'C:/work/allowed/**', 'write')
        await store.insert_permission('t', 'C:/work/private/**', 'deny')
        for sid in ('chat', 'second'):
            await store.bind_session(sid, 't', principal='exec', client_os='windows', workspace_root='C:/work')
        for path in ('allowed/a.txt', 'allowed/b.txt', 'private/key.txt', 'missing.txt'):
            await permit('chat', path)

        async with client() as api:
            entries = (await api.get('/preferences/pending', headers=EXEC)).json()['items']
            assert len(entries) == 3
            assert all(item['target'].startswith('目标 #') for item in entries)
            alias = (await api.get('/notifications?type=preference&session_id=chat', headers=EXEC)).json()['items']
            assert alias == entries
            allowed = next(item for item in entries if item['default_behavior'] == 'allow')
            private = next(item for item in entries if not item['can_allow'])
            missing = next(item for item in entries if item['can_allow'] and item['default_behavior'] == 'deny')

            def body(item, choice, scope='session'):
                return {'rule_ref': item['rule_ref'], 'default_behavior': item['default_behavior'],
                        'choice': choice, 'scope': scope}

            assert (await permit('chat', 'allowed/a.txt'))['decision'] == 'allow'
            assert (await api.post('/preferences', headers=EXEC, json=body(allowed, 'once'))).status_code == 403
            conflict = await api.post('/preferences', headers=ADMIN, json=body(private, 'to_allow'))
            assert conflict.status_code == 409 and conflict.json()['detail'] == 'E_PREFERENCE_CONFLICT'
            assert (await api.post('/preferences', headers=ADMIN, json=body(private, 'keep'))).status_code == 200
            assert (await api.post('/preferences', headers=ADMIN, json=body(missing, 'to_allow'))).status_code == 200
            assert (await api.post('/preferences', headers=ADMIN, json=body(allowed, 'once'))).status_code == 200
            assert (await api.post('/preferences', headers=ADMIN, json=body(allowed, 'once'))).status_code == 409
            assert (await permit('chat', 'missing.txt'))['decision'] == 'allow'
            assert (await permit('second', 'missing.txt'))['decision'] == 'deny'
            assert (await permit('chat', 'allowed/b.txt'))['decision'] == 'allow'
            assert (await permit('chat', 'allowed/a.txt'))['decision'] == 'deny'
            assert (await permit('chat', 'allowed/a.txt'))['decision'] == 'allow'
            history = (await api.get('/preferences', headers=ADMIN)).json()['items']
            assert len(history) == 3 and all(item['decided_by'] == 'admin' for item in history)
            assert next(item for item in history if item['choice'] == 'once')['consumed_at']
            assert not (await api.get('/preferences/pending', headers=ADMIN)).json()['items']

            await store.insert_permission('t', 'C:/work/missing.txt', 'deny')
            assert (await permit('chat', 'missing.txt'))['decision'] == 'deny'

    run(scenario())


def test_preference_reminder_waits_for_correlated_completion(tmp_path, monkeypatch):
    store = set_up(tmp_path, monkeypatch)

    async def scenario():
        await seed(store)
        await store.bind_session('chat', 't', principal='exec')
        await store.insert_audit(AuditRecord(
            session_id='chat', agent='codearts', type='tool_pre_execute', timestamp=time.time(),
            task_id='t', default_hit=True, verdict='ok', permission_basis='权限放行（read）：C:/work/**',
            payload={'path': 'C:/work/note.txt', 'operation': 'read', 'call_id': 'before'},
        ))
        async with client() as api:
            async def pending():
                return (await api.get('/preferences/pending', headers=ADMIN)).json()['items']

            assert not await pending()
            for call_id in ('other', 'before'):
                event = Event(session_id='chat', agent='codearts', type='tool_result', timestamp=time.time(),
                              payload={'call_id': call_id, 'ok': True})
                audit = AuditRecord(session_id='chat', agent='codearts', type='tool_result',
                                    timestamp=event.timestamp, payload=event.payload, verdict='ok')
                await store.apply_event(event, Verdict.OK, False, audit)
                assert bool(await pending()) == (call_id == 'before')

    run(scenario())
