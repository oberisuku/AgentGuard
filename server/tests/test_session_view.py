import json
import sqlite3
from dataclasses import replace

import httpx

from _sandbox_loop import run
from app import auth, main
from app.audit import AuditStore
from app.config import settings


def test_session_view_and_atomic_permission_batch(tmp_path, monkeypatch):
    store = AuditStore(str(tmp_path / 'session-view.sqlite'))
    monkeypatch.setattr(main, 'store', store)
    monkeypatch.setattr(auth, 'settings', replace(settings, auth_mode='split',
                                                  admin_token='view-admin', exec_token='view-exec'))
    admin = {'X-AgentGuard-Token': 'view-admin'}
    executor = {'X-AgentGuard-Token': 'view-exec'}
    endpoint = '/tasks/project/permissions/batch'
    view = '/sessions/my-chat/permission-view'

    async def scenario():
        await store.init()
        await store.insert_task('project', 'Project demo', 'C:/work', client_os='windows')
        await store.insert_task('other-task', 'Another workspace', 'C:/other', client_os='windows')
        await store.bind_session('my-chat', 'project', principal='exec')
        await store.bind_session('other-chat', 'project', principal='admin')
        rule = await store.insert_permission('project', 'C:/work/docs/**', 'write', updated_by='admin')
        for sid, source, path in (('my-chat', 'user', 'public.txt'),
                                  ('my-chat', 'agent_suggestion', 'notes.txt'),
                                  ('other-chat', 'user', 'private.txt')):
            auth_id = await store.insert_authorization('project', path, sid, 'read', source, 'fixture')
            assert await store.confirm_authorization(auth_id, 'admin')

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),
                                     base_url='http://test') as api:
            assert (await api.get(view)).status_code == 401
            assert (await api.get('/sessions/other-chat/permission-view', headers=executor)).status_code == 403
            assert (await api.get('/sessions/permission-views', headers=executor)).json()['items'][0]['session_id'] == 'my-chat'
            result = (await api.get(view, headers=executor)).json()
            assert result['task_id'] == 'project' and result['task_goal'] == 'Project demo'
            assert [(item['type'], item['scope']) for item in result['sources']] == [
                ('preset', 'task'), ('user_release', 'session'), ('suggestion_confirmed', 'session'),
            ]
            assert 'private.txt' not in str(result)

            narrow = {'action': 'narrow', 'permission_id': rule, 'level': 'read', 'expected_level': 'write'}
            outside = {'action': 'add', 'path': 'C:/other/**', 'level': 'read'}
            add = {'action': 'add', 'path': 'reports/**', 'level': 'read'}
            assert (await api.post(endpoint, headers=executor, json={'changes': [narrow]})).status_code == 403
            blocked = await api.post(endpoint, headers=admin, json={'changes': [narrow, outside]})
            assert blocked.status_code == 403 and blocked.json()['detail'] == 'E_POLICY_RESTRICTED'
            assert (await store.list_permissions('project'))[0]['level'] == 'write'

            applied = await api.post(endpoint, headers=admin, json={'changes': [narrow, add]})
            assert applied.status_code == 200
            assert (await api.post(endpoint, headers=admin, json={'changes': [narrow]})).status_code == 409
            added = applied.json()['changes'][1]['after']
            assert added['path'] == 'c:/work/reports/**'
            result = (await api.get(view, headers=executor)).json()
            assert result['sources'][0]['operation'] == 'read'
            assert result['latest_change']['by'] == 'admin'
            assert [result['latest_change']['changes'][0][side]['level'] for side in ('before', 'after')] == ['write', 'read']

            assert (await api.delete(f'/tasks/other-task/permissions/{rule}', headers=admin)).status_code == 404
            assert (await api.delete(f"/tasks/project/permissions/{added['permission_id']}", headers=admin)).status_code == 200
            assert (await api.delete(f'/tasks/project/permissions/{rule}', headers=executor)).status_code == 403

        with sqlite3.connect(store.db_path) as db:
            batch, removal = db.execute("SELECT request_digest FROM admin_audit WHERE action='permission_batch' ORDER BY id").fetchall()
            assert len(json.loads(batch[0])) == 2
            assert json.loads(removal[0])[0]['after'] is None

    run(scenario())
