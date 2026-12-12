import sqlite3

from _sandbox_loop import run
from app import main
from app.rules import L1Structure, L2Hash, L5TaskPermission, RuleEngine
from app.permission import PermissionService
from test_permission_reviews import ADMIN, EXEC, client, seed, set_up, Socket
from app.auth import resolve_principal
from app.hub import HubManager
from app.lease import LeaseStore


def test_session_presets_and_runtime_authorizations(tmp_path, monkeypatch):
    store = set_up(tmp_path, monkeypatch)
    monkeypatch.setattr(main, 'engine', RuleEngine([
        L1Structure(), L2Hash(), main.behavior, L5TaskPermission(PermissionService(store)),
    ]))

    async def scenario():
        await seed(store)
        hub = HubManager('test-exec', main.process_event, LeaseStore())
        principal = resolve_principal('test-exec')
        runtime = 'first-agent'
        ws = Socket()

        async def permit(tool, session='chat-a', **fields):
            lease_id = None
            if fields.get('path'):
                await hub._dispatch('codearts', ws, {'type': 'lease_request', 'session_id': session,
                    'path': fields['path'], 'mode': fields.get('operation', 'write'), 'per_call': True,
                    'client_os': 'windows', 'workspace_root': 'C:/work'})
                lease_id = ws.response['lease_id']
            await hub._dispatch('codearts', ws, {
                'type': 'permit_request', 'session_id': session, 'request_id': 'fixture',
                'tool': tool, 'runtime_id': runtime, 'call_id': 'call', 'args_digest': 'a' * 64,
                'lease_id': lease_id,
                **fields,
            }, principal=principal, connection_path={'client_os': 'windows', 'workspace_root': 'C:/work'})
            result = ws.response
            if lease_id:
                await hub._dispatch('codearts', ws, {'type': 'lease_release', 'lease_id': lease_id})
            return result

        async with client() as api:
            async def bind(session):
                result = await api.post(f'/sessions/{session}/bind', headers=EXEC, json={
                    'task_id': 't', 'runtime_id': runtime, 'workspace_root': 'C:/work', 'client_os': 'windows',
                })
                assert result.status_code == 200, result.text

            async def select(preset):
                result = await api.put('/review-presets/sessions/chat-a', headers=ADMIN, json={'preset': preset})
                assert result.status_code == 200, result.text

            await bind('chat-a')
            await bind('chat-b')
            closed_hash = '1' * 24
            closed_session = 'codearts-' + closed_hash
            await bind(closed_session)
            assert await store.end_runtime(closed_session, runtime)
            sessions = (await api.get('/review-presets/sessions', headers=ADMIN)).json()
            assert sessions[0]['preset'] == 'moderate'
            assert all(item['session_id'] != closed_session for item in sessions)
            focused = (await api.get('/review-presets/sessions', headers=ADMIN,
                                     params={'focused_chat': closed_hash})).json()
            assert focused[0]['session_id'] == closed_session
            assert (await api.put('/review-presets/sessions/chat-a', headers=EXEC, json={'preset': 'off'})).status_code == 403
            config = {
                'risk_tools': ['previewer', 'double-hit'], 'blacklist_tools': ['stop-tool', 'double-hit'],
                'presets': [{'id': 'custom', 'label': 'Sandbox', 'risk': 'deny', 'blacklist': 'allow'}],
            }
            assert (await api.put('/review-presets', json=config, headers=ADMIN)).status_code == 200
            assert (await permit('double-hit'))['decision'] == 'deny'
            assert (await permit('ordinary'))['decision'] == 'allow'
            listed = (await api.get('/review-presets/sessions', headers=ADMIN)).json()
            assert listed[0]['session_id'] == 'chat-a'
            assert listed[0]['last_used_at'] > listed[1]['last_used_at']
            ask = await permit('previewer')
            assert ask['decision'] == 'ask'
            approval_url = '/approvals/' + ask['approval_id']
            assert (await api.get(approval_url + '/target', headers=EXEC)).status_code == 403
            assert (await api.get(approval_url + '/target', headers=ADMIN)).json()['target'] == 'tool:previewer'
            assert (await api.post(approval_url + '/decide', headers=ADMIN, json={'action': 'approve'})).status_code == 200
            assert (await permit('previewer'))['decision'] == 'allow'
            assert (await permit('previewer'))['decision'] == 'ask'

            await select('relaxed')
            assert (await permit('stop-tool'))['decision'] == 'ask'
            assert (await permit('previewer'))['decision'] == 'allow'
            await select('strict')
            assert (await permit('previewer'))['decision'] == 'deny'
            await select('custom')
            assert (await permit('double-hit'))['decision'] == 'allow'
            assert (await permit('previewer'))['decision'] == 'deny'
            await select('readonly')
            assert (await permit('read', path='file.txt', operation='read'))['decision'] == 'allow'
            assert (await permit('edit_file', path='file.txt', operation='write'))['decision'] == 'deny'
            assert (await permit('unknown'))['decision'] == 'deny'
            await select('minimal')
            assert (await permit('double-hit'))['decision'] == 'allow'
            assert (await permit('edit_file', path='C:/other/file.txt', operation='write'))['decision'] == 'deny'
            await select('off')
            before = len(await store.list_audit('chat-a'))
            assert (await permit('edit_file', path='C:/other/file.txt', operation='write'))['decision'] == 'allow'
            assert len(await store.list_audit('chat-a')) == before
            assert (await permit('double-hit', session='chat-b'))['decision'] == 'deny'

            await select('moderate')
            challenge = await permit('edit_file', path='note.txt', operation='write')
            assert challenge['decision'] == 'ask'
            endpoint = '/approvals/' + challenge['approval_id'] + '/decide'
            assert (await api.post(endpoint, headers=ADMIN, json={'action': 'approve', 'scope': 'session'})).status_code == 200
            await bind('chat-b')
            await bind('chat-a')
            assert (await permit('edit_file', path='note.txt', operation='write'))['decision'] == 'allow'

            runtime = 'new-process'
            await bind('chat-a')
            assert (await permit('edit_file', path='note.txt', operation='write'))['decision'] == 'ask'

    run(scenario())


def test_nod1fk_denial_resolution_migration(tmp_path, monkeypatch):
    store = set_up(tmp_path, monkeypatch)
    with sqlite3.connect(store.db_path) as db:
        db.execute('''CREATE TABLE denied_resolutions(
            audit_id INTEGER PRIMARY KEY, action TEXT NOT NULL, scope TEXT,
            auth_id INTEGER, principal TEXT NOT NULL, at REAL NOT NULL)''')
        db.execute("INSERT INTO denied_resolutions VALUES (1,'allow','long_term',12,'human',123)")

    run(store.init())
    run(store.init())
    with sqlite3.connect(store.db_path) as db:
        assert db.execute('SELECT denied_id,status,scope,auth_id,decided_by,decided_at FROM denied_resolutions').fetchall() == [
            (1, 'released', 'long', 12, 'human', 123),
        ]
