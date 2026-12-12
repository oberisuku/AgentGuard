import asyncio
import sqlite3
import uuid
from dataclasses import replace

import httpx
from fastapi.testclient import TestClient

from _sandbox_loop import SandboxLoop, run
from app import auth, main, permission_reviews
from app.audit import AuditStore
from app.config import settings
from app.hub import HubManager
from app.lease import LeaseStore
from app.permission import PermissionService
from app.rules import L1Structure, L2Hash, L5TaskPermission, RuleEngine


ADMIN = {'X-AgentGuard-Token': 'test-admin'}
EXEC = {'X-AgentGuard-Token': 'test-exec'}


class Socket:
    async def send_json(self, data):
        self.response = data


async def permit(session_id, path, operation='write', *, operation_id=None):
    ws = Socket()
    hub = HubManager('test-exec', main.process_event, LeaseStore())
    hub.conn_principal['codearts'] = auth.resolve_principal('test-exec')
    await hub._dispatch('codearts', ws, {
        'type': 'lease_request', 'session_id': session_id, 'path': path, 'mode': operation,
        'per_call': True, 'client_os': 'windows', 'workspace_root': 'C:/work'})
    lease_id = ws.response['lease_id']
    await hub._dispatch('codearts', ws, {
        'type': 'permit_request', 'request_id': 'request-1', 'session_id': session_id,
        'tool': 'edit_file', 'path': path, 'operation': operation, 'client_os': 'windows',
        'workspace_root': 'C:/work',
        'operation_id': operation_id or uuid.uuid4().hex, 'lease_id': lease_id,
    })
    return ws.response


def set_up(tmp_path, monkeypatch):
    store = AuditStore(str(tmp_path / 'reviews.sqlite'))
    monkeypatch.setattr(main, 'store', store)
    monkeypatch.setattr(main.hub, 'instruction_store', store)
    monkeypatch.setattr(main, 'sessions', {})
    monkeypatch.setattr(main, 'engine', RuleEngine([
        L1Structure(), L2Hash(), L5TaskPermission(PermissionService(store)),
    ]))
    monkeypatch.setattr(auth, 'settings', replace(settings, auth_mode='split',
                                                  exec_token='test-exec', admin_token='test-admin'))
    return store


def client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='http://test')


async def seed(store):
    await store.init()
    await store.insert_task('t', 'review files', 'C:/work', client_os='windows')
    await store.insert_task('other-task', 'separate task', 'C:/work', client_os='windows')
    await store.insert_permission('t', 'C:/work/**', 'read')
    await store.insert_permission('t', 'C:/work/private/**', 'deny')


def test_session_binding_and_approval_lifecycle(tmp_path, monkeypatch):
    store = set_up(tmp_path, monkeypatch)

    async def scenario():
        await seed(store)
        async with client() as api:
            for sid, headers in [('chat-1', EXEC), ('chat-2', ADMIN)]:
                bound = await api.post(f'/sessions/{sid}/bind', json={'task_id': 't'}, headers=headers)
                assert bound.json()['session_id'] == sid
            other = await api.post('/sessions/chat-2/bind', json={'task_id': 't'}, headers=EXEC)
            assert other.status_code == 403
            missing = await api.post('/sessions/no-task/bind', json={'task_id': 'missing'}, headers=EXEC)
            assert missing.json()['detail']['missing'] == ['task_id']
            assert (await permit('unbound', 'note.txt'))['error_code'] == 'E_UNBOUND_SESSION'

            response = await permit('chat-1', 'note.txt', operation_id='write-note')
            assert response['decision'] == 'ask'
            assert response['request_id'] == 'request-1'
            approval_id = response['approval_id']
            assert (await permit('chat-1', 'NOTE.txt'))['approval_id'] == approval_id
            listing = await api.get('/approvals/pending?session_id=chat-1', headers=EXEC)
            waiting, = listing.json()['items']
            assert waiting['approval_id'] == approval_id and waiting['state'] == 'Waiting'
            assert 'note.txt' not in listing.text
            assert (await api.get('/approvals/pending?session_id=chat-2', headers=EXEC)).status_code == 403
            path = f'/approvals/{approval_id}'
            assert (await api.post(path + '/decide', json={'action': 'approve'}, headers=EXEC)).status_code == 403

            results = await asyncio.gather(*[
                api.post(path + '/decide', headers=ADMIN, json={'action': 'approve', 'scope': 'once'})
                for _ in range(2)
            ])
            assert sorted(result.status_code for result in results) == [200, 409]
            assert (await api.get(path, headers=EXEC)).json()['state'] == 'Approved'
            assert (await permit('chat-1', 'note.txt', operation_id='write-note'))['decision'] == 'allow'
            ledger = (await api.get('/operations/write-note', headers=EXEC)).json()
            assert ledger['permission']['approval_id'] == approval_id
            assert ledger['permission']['approval_state'] == 'Approved'
            assert ledger['retry_count'] == 1
            assert (await permit('chat-1', 'note.txt'))['decision'] == 'ask'
            assert len(await store.list_authorizations('t')) == 1

            rejected_id = (await permit('chat-1', 'reject.txt'))['approval_id']
            rejected = await api.post(f'/approvals/{rejected_id}/decide', headers=ADMIN,
                                      json={'action': 'reject_with_reason', 'reason': 'keep read-only'})
            assert rejected.json()['state'] == 'Rejected'

            cancelled_id = (await permit('chat-1', 'cancel.txt'))['approval_id']
            cancelled = await api.post(f'/approvals/{cancelled_id}/decide', headers=ADMIN,
                                       json={'action': 'cancel'})
            assert cancelled.json()['state'] == 'Cancelled'

            monkeypatch.setattr(permission_reviews, 'APPROVAL_TTL_SECONDS', 0)
            expired_id = (await permit('chat-1', 'expire.txt'))['approval_id']
            expired = await api.post(f'/approvals/{expired_id}/decide', headers=ADMIN,
                                     json={'action': 'approve'})
            assert expired.status_code == 410
            assert (await api.get(f'/approvals/{expired_id}', headers=EXEC)).json()['state'] == 'Expired'
            assert len(await store.list_authorizations('t')) == 1

            monkeypatch.setattr(permission_reviews, 'APPROVAL_TTL_SECONDS', 120)
            stale_id = (await permit('chat-1', 'rebind.txt'))['approval_id']
            for task_id in ('other-task', 't'):
                rebound = await api.post('/sessions/chat-1/bind', json={'task_id': task_id}, headers=EXEC)
                assert rebound.status_code == 200
            assert (await api.get(f'/approvals/{stale_id}', headers=EXEC)).json()['state'] == 'Cancelled'

    run(scenario())


def test_denied_release_is_scoped_audited_and_idempotent(tmp_path, monkeypatch):
    store = set_up(tmp_path, monkeypatch)

    async def scenario():
        await seed(store)
        for sid, task in [('s1', 't'), ('s2', 't'), ('s3', 'other-task')]:
            await store.bind_session(sid, task, principal='exec', client_os='windows', workspace_root='C:/work')
        assert (await permit('s1', 'private/[a].txt'))['decision'] == 'deny'
        assert (await permit('s1', 'C:/elsewhere/outside.txt'))['decision'] == 'deny'
        async with client() as api:
            first = await api.get('/denied?session_id=s1&status=pending&limit=1', headers=EXEC)
            outside, = first.json()['items']
            assert outside['permission_basis'] == '目标超出任务工作区'
            blocked = await api.post(f"/denied/{outside['denied_id']}/release", json={'scope': 'task'},
                                     headers=ADMIN)
            assert blocked.status_code == 403
            ignored = await api.post(f"/denied/{outside['denied_id']}/ignore", headers=ADMIN)
            assert ignored.json()['status'] == 'ignored'
            pending = await api.get(f"/denied?status=pending&cursor={first.json()['next_cursor']}", headers=EXEC)
            row, = pending.json()['items']
            assert row['permission_basis'].startswith('命中拒绝规则')
            assert '[a].txt' not in pending.text
            endpoint = f"/denied/{row['denied_id']}/release"
            assert (await api.post(endpoint, headers=EXEC, json={'scope': 'task'})).status_code == 403
            resolved = await api.post(endpoint, headers=ADMIN, json={'scope': 'task', 'reason': 'reviewed'})
            assert resolved.json()['scope'] == 'task'
            assert resolved.json()['status'] == 'released'
            repeat = await api.post(endpoint, headers=ADMIN, json={'scope': 'task'})
            assert repeat.status_code == 409 and repeat.json()['detail'] == 'E_ALREADY_RESOLVED'
        assert (await permit('s2', 'private/[a].txt'))['decision'] == 'allow'
        assert (await permit('s2', 'private/a.txt'))['decision'] == 'deny'
        assert (await permit('s3', 'private/[a].txt'))['decision'] == 'deny'
        with sqlite3.connect(store.db_path) as db:
            actor, scope = db.execute("SELECT principal,request_digest FROM admin_audit "
                                      "WHERE action='denied_release'").fetchone()
        assert (actor, scope) == ('admin', 'task')

    run(scenario())


def test_websocket_permit_preserves_each_connection_principal(tmp_path, monkeypatch):
    store = set_up(tmp_path, monkeypatch)
    run(seed(store))
    hello = {'type': 'hello', 'agent': 'codearts', 'client_os': 'windows',
             'workspace_root': 'C:/work'}
    request = {'type': 'permit_request', 'request_id': 'request-1',
               'session_id': 'admin-session', 'tool': 'edit_file',
               'operation': 'write', 'path': 'note.txt'}
    with TestClient(main.app, backend_options={"loop_factory": SandboxLoop}) as api:
        assert api.post('/sessions/admin-session/bind', headers=ADMIN, json={'task_id': 't'}).status_code == 200
        with api.websocket_connect('/ws/agent?token=test-admin') as admin:
            admin.send_json(hello)
            assert admin.receive_json()['type'] == 'hello_ack'
            with api.websocket_connect('/ws/agent?token=test-exec') as executor:
                executor.send_json(hello)
                assert executor.receive_json()['type'] == 'hello_ack'
                executor.send_json(request)
                assert executor.receive_json()['error_code'] == 'E_SESSION_SCOPE'
                admin.send_json({'type': 'lease_request', 'session_id': 'admin-session',
                                 'path': 'note.txt', 'mode': 'write', 'per_call': True})
                lease = admin.receive_json()
                admin.send_json({**request, 'lease_id': lease['lease_id'], 'operation_id': 'admin-call'})
                response = admin.receive_json()
                assert response['decision'] == 'ask'
                approval = api.get(f"/approvals/{response['approval_id']}", headers=ADMIN)
                assert approval.json()['state'] == 'Waiting'
