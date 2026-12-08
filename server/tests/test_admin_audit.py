"""F-003 / F-006 / F-011 / F-020：管理端点与审计覆盖测试。

覆盖：
- 删除任务仅 admin；exec 403；成功 204；不存在 404；级联清理权限/授权/绑定；
- 删除成功与不存在都写 admin_audit；
- confirm / reject / rollback / reconcile / read_sensitive 均记录主体与结果；
- admin_audit 没有删除/更新端点，audit_log 没有更新/删除端点。
"""
import pytest
from fastapi import HTTPException

from _sandbox_loop import run

from app.audit import AuditStore
from app.config import settings
from app.main import ConfirmBody
from app.models import AgentSource, AuditRecord, EventType, RollbackRequest, Verdict

import app.main as m


def test_delete_task_admin_only_cascade_and_audit(tmp_path):
    run(_delete_task(tmp_path))


async def _delete_task(tmp_path):
    db_path = str(tmp_path / "db.sqlite")
    store = AuditStore(db_path)
    await store.init()
    await store.insert_task("t-del", "goal", "C:\\work", client_os="windows")
    await store.insert_permission("t-del", "C:\\work\\**", "write")
    await store.insert_authorization(
        "t-del", "C:\\work\\a.txt", "s-del", "write",
        "agent_suggestion", "request", legacy_auto_confirm=True)
    await store.bind_session("s-del", "t-del", principal="exec")

    old_store = m.store
    old_mode = settings.auth_mode
    old_exec = settings.exec_token
    old_admin = settings.admin_token
    m.store = store
    object.__setattr__(settings, "auth_mode", "split")
    object.__setattr__(settings, "exec_token", "exec-token")
    object.__setattr__(settings, "admin_token", "admin-token")
    try:
        # exec 不能删除任务
        with pytest.raises(HTTPException) as denied:
            await m.delete_task("t-del", x_agentguard_token="exec-token")
        assert denied.value.status_code == 403

        response = await m.delete_task("t-del", x_agentguard_token="admin-token")
        assert response.status_code == 204
        assert await store.get_task("t-del") is None
        assert await store.list_permissions("t-del") == []
        assert await store.list_authorizations("t-del") == []
        assert await store.get_binding("s-del") is None

        # 幂等删除：第二次 404，但仍留审计
        with pytest.raises(HTTPException) as missing:
            await m.delete_task("t-del", x_agentguard_token="admin-token")
        assert missing.value.status_code == 404

        rows = await _admin_actions(db_path)
        assert ("delete_task", "ok") in rows
        assert ("delete_task", "not_found") in rows
    finally:
        m.store = old_store
        object.__setattr__(settings, "auth_mode", old_mode)
        object.__setattr__(settings, "exec_token", old_exec)
        object.__setattr__(settings, "admin_token", old_admin)


def test_admin_actions_are_recorded(tmp_path):
    run(_admin_actions_flow(tmp_path))


async def _admin_actions_flow(tmp_path):
    db_path = str(tmp_path / "db.sqlite")
    store = AuditStore(db_path)
    await store.init()
    await store.insert_task("t-a", "goal", "C:\\work", client_os="windows")

    old_store = m.store
    m.store = store
    token = settings.auth_token
    try:
        auth_id = await store.insert_authorization(
            "t-a", "C:\\work\\a.txt", "s-a", "write",
            "agent_suggestion", "request", legacy_auto_confirm=True)
        await m.confirm_authorization(
            "t-a", auth_id,
            ConfirmBody(action="confirm", confirmed_by="admin"),
            x_agentguard_token=token)

        reject_id = await store.insert_authorization(
            "t-a", "C:\\work\\b.txt", "s-a", "write",
            "agent_suggestion", "request")
        await m.confirm_authorization(
            "t-a", reject_id,
            ConfirmBody(action="reject"),
            x_agentguard_token=token)

        await store.save_snapshot("s-r", "root-r", "{}")
        snapshot = (await store.list_snapshots("s-r"))[0]
        await m.rollback(
            RollbackRequest(session_id="s-r", snapshot_id=snapshot["id"]),
            x_agentguard_token=token)

        await m.reconcile_endpoint("s-r", x_agentguard_token=token)

        await store.insert_audit(AuditRecord(
            session_id="s-r", agent=AgentSource.DSH,
            type=EventType.MESSAGE_ADDED, timestamp=1.0,
            verdict=Verdict.OK, reason="ok",
            payload={"message": {"content": "secret"}}, merkle_root="root-r",
        ))
        await m.get_audit("s-r", include_payload=True,
                          x_agentguard_token=token)

        actions = {row[0] for row in await _admin_actions(db_path)}
        assert {
            "confirm_authorization", "reject_authorization",
            "rollback", "reconcile", "read_sensitive",
        } <= actions
    finally:
        m.store = old_store


def test_no_mutation_endpoint_for_audit_tables():
    routes = [(getattr(route, "path", ""), getattr(route, "methods", set()))
              for route in m.app.routes]
    assert not any("admin_audit" in path and "DELETE" in methods
                   for path, methods in routes)
    assert not any("audit_log" in path and ("PUT" in methods or "DELETE" in methods)
                   for path, methods in routes)


async def _admin_actions(db_path):
    import sqlite3
    conn = sqlite3.connect(db_path)
    try:
        return list(conn.execute("SELECT action, result FROM admin_audit"))
    finally:
        conn.close()