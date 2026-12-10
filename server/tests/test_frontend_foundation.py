import sqlite3
from dataclasses import replace

import httpx

from _sandbox_loop import run
from app import auth, main
from app.audit import AuditStore
from app.config import settings
from app.models import Event


def test_console_and_verify_auth(tmp_path, monkeypatch):
    store = AuditStore(str(tmp_path / 'console.sqlite'))
    monkeypatch.setattr(main, 'store', store)
    monkeypatch.setattr(auth, 'settings', replace(
        settings, auth_mode='split', exec_token='test-exec', admin_token='test-admin',
    ))

    async def scenario():
        await store.init()
        await store.insert_task('task', 'goal', '/work')
        await store.bind_session('owned', 'task', principal='exec')
        await store.bind_session('unowned', 'task', principal='admin')
        await store.bind_session('legacy', 'task')

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),
                                     base_url='http://test') as client:
            exec_headers = {'X-AgentGuard-Token': 'test-exec'}
            admin_headers = {'X-AgentGuard-Token': 'test-admin'}
            assert 'AgentGuard' in (await client.get('/ui/')).text
            assert (await client.get('/ui/app.js')).status_code == 200
            assert (await client.get('/ui/data/agentguard.db')).status_code == 404
            assert (await client.get('/ui/auth')).status_code == 401
            assert (await client.get('/ui/auth', headers=exec_headers)).json() == {'roles': ['exec']}
            assert (await client.get('/verify/owned')).status_code == 401
            for session in ('unowned', 'legacy'):
                result = await client.get(f'/verify/{session}', headers=exec_headers)
                assert result.status_code == 403
                assert result.json() == {'detail': 'E_SESSION_SCOPE'}
            assert (await client.get('/verify/owned', headers=exec_headers)).status_code == 200
            assert (await client.get('/verify/unowned', headers=admin_headers)).status_code == 200

        with sqlite3.connect(store.db_path) as db:
            assert db.execute(
                "SELECT COUNT(*) FROM admin_audit WHERE action='verify' AND result='ok'"
            ).fetchone()[0] == 2

    run(scenario())


def test_observation_identity_reminder_and_default_hit(tmp_path, monkeypatch):
    store = AuditStore(str(tmp_path / 'observations.sqlite'))
    monkeypatch.setattr(main, 'store', store)
    monkeypatch.setattr(main, 'sessions', {})
    monkeypatch.setattr(main.permission_service, 'store', store)

    async def emit(event_type, payload, timestamp):
        return await main.process_event(Event(session_id='s', agent='codearts',
                                              type=event_type, payload=payload,
                                              timestamp=timestamp))

    async def scenario():
        await store.init()
        await store.insert_task('task', 'goal', '/work', client_os='linux')
        await store.bind_session('s', 'task', principal='exec')
        await emit('message_added', {'message': {
            'role': 'user', 'content': 'test', 'timestamp': 1,
        }}, 1)
        head = await store.get_head('s')
        reminder = await emit('message_added', {'sequence': 80, 'message': {
            'role': 'reminder', 'content': 'test reminder', 'timestamp': 2,
        }}, 2)
        assert reminder['verdict'] == 'ok'
        assert (await store.get_head('s'))['message_seq'] == head['message_seq']
        assert (await store.get_head('s'))['root_hash'] == head['root_hash']

        await emit('tool_result', {'call_id': 'call-1'}, 3)
        duplicate = await emit('tool_result', {'call_id': 'call-1'}, 4)
        assert duplicate['deduped'] is True
        await emit('tool_result', {'call_id': 'call-2'}, 5)
        result = await emit('fs_write_intent', {'path': '/work/example.txt'}, 6)
        assert result['verdict'] == 'block'
        audit = await store.list_audit('s')
        assert sum(row['type'] == 'tool_result' for row in audit) == 2
        assert audit[0]['default_hit'] == 1
        assert audit[0]['permission_basis']

    run(scenario())
