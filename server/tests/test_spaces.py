from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
import pytest

from app.spaces import create_app


def headers(token, member=None):
    result = {"X-AgentGuard-Token": token}
    if member:
        result["X-AgentGuard-Member"] = member
    return result


def test_space_registration_authorization_and_revocation(tmp_path):
    bootstrap = "fixture-bootstrap-" + "1" * 32
    with TestClient(create_app(tmp_path, bootstrap)) as api:
        def space(name, kind):
            response = api.post("/space/bootstrap", headers=headers(bootstrap),
                                json={"name": name, "kind": kind, "manager_name": "Owner"})
            assert response.status_code == 201
            return response.json()

        group = space("Organization", "organization")
        other_group = space("Other organization", "organization")
        personal = space("Personal", "private")
        second_personal = space("Other personal", "private")
        admin = headers(group["tokens"]["web"])
        member = api.post("/space/members", headers=admin, json={"name": "Member"}).json()
        second = api.post("/space/members", headers=admin, json={"name": "Other member"}).json()
        web = headers(member["tokens"]["web"])
        agent = headers(member["tokens"]["exec"])
        delegated = headers(group["tokens"]["web"], member["member_id"])
        assert api.get("/space", headers=delegated).json()["data_member_id"] == member["member_id"]
        assert api.get("/space", headers=headers(member["tokens"]["web"], second["member_id"])).status_code == 403
        for outsider in (other_group, personal, second_personal):
            assert api.get("/space", headers=headers(outsider["tokens"]["web"], member["member_id"])).status_code == 403
        assert api.get("/operations", headers=headers("dev-token-change-me")).status_code == 401
        assert api.post("/ui/audit-context", headers=headers("dev-token-change-me"), json={}).status_code == 401
        assert api.get("/ui/").status_code == 200
        assert api.get("/ui/work_queue.js").status_code == 200
        assert api.get("/space/workspaces", headers=agent).status_code == 403

        register = "/space/workspaces/register"
        registration = {"session_id": "chat", "workspace_root": "/workspace",
                        "client_os": "posix", "conversation_title": "Fixture chat",
                        "host": "fixture-host", "runtime_id": "fixture-runtime"}
        assert api.post("/sessions/chat/bind", headers=agent, json={"task_id": "anything"}).status_code == 403
        draft = api.post(register, headers=agent, json=registration).json()
        assert draft["state"] == "pending"
        draft_id = draft["workspace_id"]
        assert api.get("/space/workspaces", headers=delegated).json()["items"][0]["id"] == draft_id
        assert api.get("/space/workspaces", headers=headers(second["tokens"]["web"])).json()["items"] == []
        assert api.get("/space/workspaces", headers=headers(personal["tokens"]["web"])).json()["items"] == []
        assert api.post(f"/space/workspaces/{draft_id}/approve", headers=web).status_code == 200
        bound = api.post(register, headers=agent, json=registration).json()
        assert bound["state"] == "ready"
        assert api.post(register, headers=agent, json={**registration, "session_id": "new-chat"}).json() == bound
        assert api.post(register, headers=agent, json={**registration, "workspace_root": "/new"}).json()["state"] == "pending"

        with api.websocket_connect("/ws/agent?token=" + member["tokens"]["exec"]) as ws:
            ws.send_json({"type": "hello", "agent": "codearts", "client_os": "posix"})
            assert ws.receive_json()["type"] == "hello_ack"
            ws.send_json({'type': 'lease_request', 'request_id': 'lease', 'session_id': 'chat',
                          'path': '/workspace/a', 'mode': 'write', 'per_call': True,
                          'resource': {'device_key': 'a' * 64, 'resolved_path': '/workspace/a', 'mount': None}})
            lease = ws.receive_json()
            ws.send_json({
                "type": "permit_request", "request_id": "write", "session_id": "chat",
                "tool": "write", "operation": "write", "operation_id": "write",
                'lease_id': lease['lease_id'],
                "runtime_id": "fixture-runtime", "path": "/workspace/a",
            })
            request = ws.receive_json()
            assert request["decision"] == "ask"
            approval = "/approvals/" + str(request["approval_id"])
            assert api.get(approval, headers=headers(second["tokens"]["web"])).status_code == 404
            assert api.get(approval, headers=delegated).json()["state"] == "Waiting"
            assert api.get("/operations/write", headers=delegated).json()["conversation_title"] == "Fixture chat"
            assert api.get("/operations/write", headers=headers(personal["tokens"]["web"])).status_code == 404
            assert api.put("/space/policy", headers=admin,
                           json={"manager_approval": True, "manager_rollback": True, "report_body": False}).status_code == 200
            assert api.post(approval + "/decide", headers=web, json={"action": "approve"}).status_code == 403
            assert api.post("/sessions/chat/rollback", headers=web, json={}).status_code == 403
            assert api.post('/sessions/chat/rollback', headers=agent, json={}).status_code == 403
            assert api.post(approval + "/decide", headers=delegated, json={"action": "approve"}).status_code == 200
            assert api.get("/audit/chat", headers=delegated).status_code == 403
            secret_body = "private fixture body"
            event = {"type": "message_added", "agent": "codearts", "session_id": "chat",
                     "timestamp": 1, "payload": {"message_id": "m1", "message": {
                         "role": "user", "content": secret_body, "timestamp": 1
                     }}}
            assert api.post("/events", headers=agent, json=event).status_code == 200
            assert secret_body not in api.get("/audit/chat?include_payload=true", headers=web).text
            credentials = api.get("/space/members", headers=admin).json()["items"]
            member_record = next(row for row in credentials if row["id"] == member["member_id"])
            key = next(item["credential_id"] for item in member_record["credentials"] if item["kind"] == "exec")
            assert api.delete(f"/space/credentials/{key}", headers=admin).status_code == 200
            with pytest.raises(WebSocketDisconnect):
                ws.receive_json()
        assert api.get("/space", headers=agent).status_code == 401
