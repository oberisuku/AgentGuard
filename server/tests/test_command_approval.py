import json
import sqlite3
import time
from dataclasses import replace

from fastapi.testclient import TestClient

from _sandbox_loop import SandboxLoop, run
from app import auth, main, permission_reviews
from app.audit import AuditStore
from app.config import settings
from app.policy import DEFAULT_POLICY


ADMIN = {'X-AgentGuard-Token': 'b17-admin'}
EXEC = {'X-AgentGuard-Token': 'b17-exec'}


def test_command_policy_and_approval_over_real_routes(tmp_path, monkeypatch):
    store = AuditStore(str(tmp_path / 'b17.sqlite'))
    monkeypatch.setattr(main, 'store', store)
    monkeypatch.setattr(main.hub, 'instruction_store', store)
    monkeypatch.setattr(main, 'sessions', {})
    monkeypatch.setattr(main.permission_service, 'store', store)
    monkeypatch.setattr(main.policy_service, '_snapshot', DEFAULT_POLICY)
    monkeypatch.setattr(auth, 'settings', replace(settings, auth_mode='split',
                                                  exec_token='b17-exec', admin_token='b17-admin'))

    async def prepare():
        await store.init()
        await store.insert_task('readonly', 'Read-only fixture', '/fixture', client_os='posix')
        await store.insert_permission('readonly', '/fixture/**', 'read')

    run(prepare())
    with TestClient(main.app, backend_options={"loop_factory": SandboxLoop}) as api:
        assert api.post('/sessions/b17-session/bind', headers=EXEC,
                        json={'task_id': 'readonly'}).status_code == 200
        policy = api.get('/policy/command-guard', headers=EXEC).json()
        assert policy['policy_version'] == 1
        assert api.get('/policy/command-guard/history', headers=EXEC).status_code == 403
        with api.websocket_connect('/ws/agent?token=b17-exec') as ws:
            ws.send_json({'type': 'hello', 'agent': 'codearts', 'client_os': 'posix'})
            assert ws.receive_json()['type'] == 'hello_ack'

            def permit(tokens, call_id=None, **fields):
                ws.send_json({'type': 'permit_request', 'session_id': 'b17-session', 'tool': 'pwsh',
                              'risk_tokens': tokens, 'request_id': 'r', 'parsed': True,
                              'command_guard': 'on', 'in_guard_list': True, 'call_id': call_id,
                              'operation_id': call_id,
                              'risk_tokens_version': 'dsh-risk-2026-12', **fields})
                return ws.receive_json()

            assert permit(['ls'], 'safe')['decision'] == 'allow'
            assert permit(['echo'], 'literal-probe', soft_risk_tokens=[
                'remove-item', 'REMOVE-ITEM', 'unrecognized argument text', None,
            ])['decision'] == 'allow'
            assert permit(['get-childitem', 'select-string'], 'readonly-cmdlets')['decision'] == 'allow'
            assert permit(['get-content', 'remove-item'], 'cmdlet-destructive')['decision'] == 'deny'
            assert permit(['foreach-object'], 'script-block')['decision'] == 'ask'
            assert permit(['ls', 'rm'], 'deny')['decision'] == 'deny'
            assert permit(['ls'], 'file-with-command-marker', tool='read')['decision'] == 'deny'
            assert permit(['ls'], 'unparsed', parsed=False)['decision'] == 'ask'
            assert permit(['ls'], 'no-match', tool='command-fixture')['decision'] == 'allow'
            challenge = permit(['ls', 'mv'], 'call-one')
            assert challenge['decision'] == 'ask'
            assert permit(['mv', 'ls'], 'call-one')['approval_id'] == challenge['approval_id']
            other = permit(['ls', 'mv'], 'call-two')
            assert other['approval_id'] != challenge['approval_id']
            endpoint = f"/approvals/{challenge['approval_id']}"
            detail = api.get(endpoint, headers=EXEC).json()
            assert (detail['target_type'], detail['target'], detail['operation']) == ('tool', 'tool:pwsh', 'execute')
            assert 'readonly_task_command_action' in detail['reason']
            decide = endpoint + '/decide'
            assert api.post(decide, headers=ADMIN,
                            json={'action': 'approve', 'scope': 'session'}).status_code == 422
            assert api.post(decide, headers=ADMIN, json={'action': 'approve'}).status_code == 200
            assert api.post(decide, headers=ADMIN, json={'action': 'approve'}).status_code == 409
            assert permit(['ls', 'mv', 'rm'], 'call-one')['decision'] == 'deny'
            assert permit(['ls', 'mv'], 'call-two')['decision'] == 'ask'
            assert permit(['ls', 'mv'], 'call-one')['decision'] == 'allow'
            ws.send_json({'type': 'event', 'event': {
                'type': 'tool_result', 'session_id': 'b17-session', 'agent': 'codearts',
                'timestamp': time.time(), 'payload': {
                    'operation_id': 'call-one', 'tool': 'pwsh', 'state': 'success',
                },
            }})
            assert ws.receive_json()['type'] == 'event_ack'
            ledger = api.get('/operations/call-one', headers=EXEC).json()
            assert ledger['reconciliation']['conclusion'] == 'applied'
            assert ledger['permission']['decision'] == 'allow'
            assert ledger['permission']['approver_source'] == 'user'
            assert ledger['permission']['approval_state'] == 'Approved'
            assert ledger['permission']['approval_id'] == challenge['approval_id']
            assert permit(['ls', 'mv'], 'call-one')['decision'] == 'ask'

            rejected = api.post(f"/approvals/{other['approval_id']}/decide", headers=ADMIN,
                                json={'action': 'reject_with_reason', 'reason': 'fixture'})
            assert rejected.json()['state'] == 'Rejected'
            ledger = api.get('/operations/call-two', headers=EXEC).json()
            assert ledger['reconciliation']['conclusion'] == 'not_executed'
            assert ledger['permission']['approval_state'] == 'Rejected'
            assert permit(['ls', 'mv'], 'call-two')['decision'] == 'ask'

            digest = 'a' * 64
            matched = permit(['mv'], request_digest=digest)
            digest_endpoint = f"/approvals/{matched['approval_id']}/decide"
            assert api.post(digest_endpoint, headers=ADMIN, json={'action': 'approve'}).status_code == 200
            assert permit(['mv'], request_digest='b' * 64)['decision'] == 'ask'
            assert permit(['mv'])['decision'] == 'ask'
            assert permit(['mv'], request_digest=digest)['decision'] == 'allow'

            reusable = permit(['cp'], 'first-session-call', request_digest=digest)
            assert api.post(f"/approvals/{reusable['approval_id']}/decide", headers=ADMIN,
                            json={'action': 'approve', 'scope': 'session'}).status_code == 200
            assert permit(['cp'], 'second-session-call', request_digest=digest)['decision'] == 'allow'
            assert permit(['cp'], 'third-session-call', request_digest=digest)['decision'] == 'allow'
            assert permit(['cp'], 'changed-session-call', request_digest='c' * 64)['decision'] == 'ask'

            updated = {**policy, 'readonly_task_command_action': 'deny'}
            assert api.put('/policy/command-guard', headers=ADMIN,
                           json={'policy': updated, 'updated_by': 'admin'}).status_code == 200
            assert permit(['ls'], 'safe-after-change')['decision'] == 'allow'
            assert permit(['mv'], 'write-after-change')['decision'] == 'deny'
            assert permit(['ls'], 'unparsed-after-change', parsed=False)['decision'] == 'deny'

            current = api.get('/policy/command-guard', headers=ADMIN).json()
            assert api.put('/policy/command-guard', headers=ADMIN, json={
                'policy': {**current, 'readonly_task_command_action': 'ask'}, 'updated_by': 'admin',
            }).status_code == 200
            monkeypatch.setattr(permission_reviews, 'APPROVAL_TTL_SECONDS', 0)
            expired = permit(['mv'], 'expires')
            assert api.post(f"/approvals/{expired['approval_id']}/decide", headers=ADMIN,
                            json={'action': 'approve'}).status_code == 410

    with sqlite3.connect(store.db_path) as db:
        assert db.execute('SELECT count(*) FROM task_authorizations').fetchone()[0] == 0
        literal = next(json.loads(row[0]) for row in db.execute("SELECT payload FROM audit_log")
                       if json.loads(row[0]).get('call_id') == 'literal-probe')
        assert literal['soft_risk_tokens'] == ['remove-item']
        assert literal['command_decision']['soft_risk_tokens'] == ['remove-item']
        assert literal['command_decision']['risk_tokens'] == ['echo']
        row = db.execute('SELECT consumed_at FROM approvals WHERE id=?', (challenge['approval_id'],)).fetchone()
        assert row[0] is not None
        rows = db.execute("SELECT payload FROM audit_log WHERE authorization_source='user'").fetchall()
        assert any('"basis": "command_approval"' in row[0] for row in rows)
