"""F-006：读取端点认证、会话作用域与默认脱敏测试。

覆盖：
- 未认证 401；
- split 下 exec 读自己绑定的会话 200；读别的会话 403；
- 默认 payload 脱敏（不含正文）；
- exec 请求 include_payload → 403；
- admin 可看原文，并写 admin_audit 留痕。
"""
import json
import sqlite3

import pytest
from fastapi import HTTPException

from _sandbox_loop import run

from app.audit import AuditStore
from app.config import settings
from app.models import AgentSource, AuditRecord, EventType, Verdict

import app.main as m


def test_read_scope_and_redaction(tmp_path):
    run(_scenario(tmp_path))


async def _scenario(tmp_path):
    db_path = str(tmp_path / "db.sqlite")
    store = AuditStore(db_path)
    await store.init()
    await store.insert_task("t-1", "goal", "C:\\work", client_os="windows")
    await store.bind_session("s-1", "t-1", principal="exec")

    await store.insert_audit(AuditRecord(
        session_id="s-1", agent=AgentSource.DSH, type=EventType.MESSAGE_ADDED,
        timestamp=1.0, verdict=Verdict.OK, reason="ok",
        payload={"message": {"content": "secret-alpha"}}, merkle_root="root-1",
    ))
    await store.insert_audit(AuditRecord(
        session_id="s-2", agent=AgentSource.DSH, type=EventType.MESSAGE_ADDED,
        timestamp=2.0, verdict=Verdict.OK, reason="ok",
        payload={"message": {"content": "secret-beta"}}, merkle_root="root-2",
    ))

    old_store = m.store
    old_mode = settings.auth_mode
    old_exec = settings.exec_token
    old_admin = settings.admin_token
    m.store = store
    object.__setattr__(settings, "auth_mode", "split")
    object.__setattr__(settings, "exec_token", "exec-token")
    object.__setattr__(settings, "admin_token", "admin-token")
    try:
        with pytest.raises(HTTPException) as e:
            await m.get_audit("s-1")
        assert e.value.status_code == 401

        # exec 读自己绑定的会话：默认脱敏，不能出现正文
        rows = await m.get_audit("s-1", x_agentguard_token="exec-token")
        payload = rows[0]["payload"]
        assert json.loads(payload)["_redacted"] is True
        assert "secret-alpha" not in payload
        assert rows[0]["verdict"] == "ok"
        assert rows[0]["merkle_root"] == "root-1"

        # exec 读别的会话 → 403
        with pytest.raises(HTTPException) as e2:
            await m.get_audit("s-2", x_agentguard_token="exec-token")
        assert e2.value.status_code == 403
        assert e2.value.detail == "E_SESSION_SCOPE"

        # exec 请求原文 → 403
        with pytest.raises(HTTPException) as e3:
            await m.get_audit("s-1", include_payload=True,
                              x_agentguard_token="exec-token")
        assert e3.value.status_code == 403

        # admin 可看原文，并写 admin_audit
        raw = await m.get_audit("s-1", include_payload=True,
                                x_agentguard_token="admin-token")
        assert "secret-alpha" in raw[0]["payload"]

        conn = sqlite3.connect(db_path)
        count = conn.execute(
            "SELECT COUNT(*) FROM admin_audit WHERE action='read_sensitive'"
        ).fetchone()[0]
        conn.close()
        assert count >= 1
    finally:
        m.store = old_store
        object.__setattr__(settings, "auth_mode", old_mode)
        object.__setattr__(settings, "exec_token", old_exec)
        object.__setattr__(settings, "admin_token", old_admin)