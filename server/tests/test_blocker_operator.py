import time

import pytest
from fastapi import HTTPException

from _sandbox_loop import run
from app import main
from app.audit import AuditStore
from app.auth import Principal
from app.models import Event
from app.permission import PermissionService
from app.rules import L1Structure, L2Hash, L5TaskPermission, RuleEngine


def test_operator_approval_consumed_by_permit_only(tmp_path, monkeypatch):
    store = AuditStore(str(tmp_path / "operator.sqlite"))
    monkeypatch.setattr(main, "store", store)
    monkeypatch.setattr(main, "sessions", {})
    monkeypatch.setattr(main, "engine", RuleEngine([
        L1Structure(), L2Hash(), L5TaskPermission(PermissionService(store)),
    ]))
    monkeypatch.setattr(main, "resolve_principal", lambda token: Principal(
        token, frozenset({token if token == "exec" else "admin"}), "split",
    ) if token in ("admin", "exec") else None)

    async def exercise():
        await store.init()
        await store.insert_task("review", "Edit sample", "/sample", client_os="posix")
        await store.insert_permission("review", "/sample/**", "read")
        await store.bind_session("session", "review", client_os="posix", workspace_root="/sample")
        result = await main.authorize("review", main.AuthorizeBody(
            path="note.txt", session_id="session", operation="write", source="agent_suggestion",
        ), "admin")
        auth_id = result["auth_id"]
        await main.confirm_authorization("review", auth_id, main.ConfirmBody(
            action="confirm", one_time=True,
        ), "admin")

        async def file_event(permit):
            ev = Event(session_id="session", agent="codearts", type="tool_pre_execute",
                       timestamp=time.time(), client_os="posix", workspace_root="/sample",
                       payload={"tool": "edit_file", "operation": "write", "path": "note.txt"})
            ev._permit_request = permit
            return await main.process_event(ev)

        assert (await file_event(False))["verdict"] == "suspicious"
        assert (await store.get_authorization(auth_id))["consumed_at"] is None
        assert (await file_event(True))["verdict"] == "ok"
        assert (await store.get_authorization(auth_id))["consumed_at"] is not None
        assert (await file_event(True))["verdict"] == "suspicious"

    run(exercise())


def test_agents_diagnostics_and_placeholder(tmp_path, monkeypatch):
    store = AuditStore(str(tmp_path / "diagnostics.sqlite"))
    monkeypatch.setattr(main, "store", store)
    monkeypatch.setattr(main.hub, "conn_diagnostics", {"codearts": {
        "plugin_version": "0.1.0+test", "connected_at": 123, "session_ids": {"session": None},
    }})
    monkeypatch.setattr(main, "resolve_principal", lambda token: Principal(
        token, frozenset({token}), "split",
    ) if token in ("admin", "exec") else None)

    async def exercise():
        await store.init()
        await store.insert_task("review", "Edit sample", "/sample")
        await main.bind_session("session", main.BindBody(task_id="review"), "admin")
        with pytest.raises(HTTPException) as failure:
            await main.bind_session("<session_id>", main.BindBody(task_id="review"), "admin")
        assert failure.value.detail == "E_BIND_PLACEHOLDER"
        with pytest.raises(HTTPException) as access:
            await main.get_agents("exec")
        assert access.value.status_code == 403
        agents = (await main.get_agents("admin"))["agents"]
        assert agents[0]["sessions"] == [{"session_id": "session", "task_id": "review"}]
        assert agents[0]["plugin_version"] == "0.1.0+test"

    run(exercise())
