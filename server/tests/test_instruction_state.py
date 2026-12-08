"""F-011 / M4：指令状态机、能力门控与查询测试。

覆盖：
- accepted → sent → executed / failed；重复 ack 记 late_ack；未知 id 记 orphan；
- 超时清扫把仍 accepted/sent 的指令收口为 timeout；
- 未声明 control 能力：409，不落 accepted、不发帧；
- agent 未连接：404，不落 accepted、不发帧；
- 正常发送后可查询到 sent / executed。
"""
import sqlite3

import pytest
from fastapi import HTTPException

from _sandbox_loop import run

from app.audit import AuditStore
from app.config import settings
from app.control import build_router
from app.models import AgentSource, ControlRequest


class _FakeHub:
    def __init__(self, capabilities=None, connected=True):
        self._caps = dict(capabilities or {})
        self._connected = connected
        self.sent = []

    def capabilities(self, agent):
        return dict(self._caps)

    def is_connected(self, agent):
        return self._connected

    async def send_instruction(self, agent, action, scope, args,
                               instruction_id=None):
        self.sent.append((agent, action, instruction_id))
        return True


def _endpoints(router):
    post = next(r.endpoint for r in router.routes
                if r.path == "/control" and "POST" in r.methods)
    get = next(r.endpoint for r in router.routes
               if r.path == "/control/{instruction_id}" and "GET" in r.methods)
    return post, get


def test_store_state_machine(tmp_path):
    run(_store_state(tmp_path))


async def _store_state(tmp_path):
    store = AuditStore(str(tmp_path / "db.sqlite"))
    await store.init()
    await store.insert_instruction("i-1", "dsh", "pause", "turn", {})
    assert (await store.get_instruction("i-1"))["state"] == "accepted"

    assert await store.mark_instruction_sent("i-1") is True
    assert (await store.get_instruction("i-1"))["state"] == "sent"

    outcome = await store.finalize_instruction("i-1", "executed")
    assert outcome == "updated"
    row = await store.get_instruction("i-1")
    assert row["state"] == "executed"

    # 迟到 ack：状态保持，late_ack 加一
    outcome = await store.finalize_instruction("i-1", "failed", reason="late")
    assert outcome == "late_ack"
    row = await store.get_instruction("i-1")
    assert row["state"] == "executed"
    assert row["late_ack"] == 1

    # 未知 id → orphan
    assert await store.finalize_instruction("nope", "executed") == "orphan"


def test_expire_unacked(tmp_path):
    run(_expire(tmp_path))


async def _expire(tmp_path):
    db_path = str(tmp_path / "db.sqlite")
    store = AuditStore(db_path)
    await store.init()
    await store.insert_instruction("i-old", "dsh", "pause", "turn", {})
    conn = sqlite3.connect(db_path)
    conn.execute("UPDATE instructions SET created_at=1.0 WHERE instruction_id='i-old'")
    conn.commit()
    conn.close()

    assert await store.expire_instructions(1) == 1
    assert (await store.get_instruction("i-old"))["state"] == "timeout"


def test_capability_unsupported_no_accepted_no_send(tmp_path):
    run(_unsupported(tmp_path))


async def _unsupported(tmp_path):
    db_path = str(tmp_path / "db.sqlite")
    store = AuditStore(db_path)
    await store.init()
    hub = _FakeHub({"control": False}, connected=True)
    post, _ = _endpoints(build_router(hub, store))

    with pytest.raises(HTTPException) as denied:
        await post(ControlRequest(agent=AgentSource.DSH, action="pause"),
                   x_agentguard_token=settings.auth_token)
    assert denied.value.status_code == 409
    assert denied.value.detail == "E_CAPABILITY_UNSUPPORTED"
    assert hub.sent == []
    assert _instruction_count(db_path) == 0


def test_agent_not_connected_no_accepted_no_send(tmp_path):
    run(_not_connected(tmp_path))


async def _not_connected(tmp_path):
    db_path = str(tmp_path / "db.sqlite")
    store = AuditStore(db_path)
    await store.init()
    hub = _FakeHub({"control": True}, connected=False)
    post, _ = _endpoints(build_router(hub, store))

    with pytest.raises(HTTPException) as missing:
        await post(ControlRequest(agent=AgentSource.DSH, action="pause"),
                   x_agentguard_token=settings.auth_token)
    assert missing.value.status_code == 404
    assert hub.sent == []
    assert _instruction_count(db_path) == 0


def test_send_then_query_and_finalize(tmp_path):
    run(_send_query(tmp_path))


async def _send_query(tmp_path):
    store = AuditStore(str(tmp_path / "db.sqlite"))
    await store.init()
    hub = _FakeHub({"control": True}, connected=True)
    post, get = _endpoints(build_router(hub, store))

    result = await post(
        ControlRequest(agent=AgentSource.DSH, action="pause"),
        x_agentguard_token=settings.auth_token)
    instruction_id = result["instruction_id"]
    assert result["state"] == "sent"
    assert hub.sent and hub.sent[0][2] == instruction_id

    queried = await get(instruction_id, x_agentguard_token=settings.auth_token)
    assert queried["state"] == "sent"

    await store.finalize_instruction(instruction_id, "failed",
                                     reason="host rejected",
                                     error_code="E_HOST")
    queried = await get(instruction_id, x_agentguard_token=settings.auth_token)
    assert queried["state"] == "failed"
    assert queried["reason"] == "host rejected"
    assert queried["error_code"] == "E_HOST"

    with pytest.raises(HTTPException) as absent:
        await get("missing-id", x_agentguard_token=settings.auth_token)
    assert absent.value.status_code == 404


def _instruction_count(db_path):
    conn = sqlite3.connect(db_path)
    try:
        return conn.execute("SELECT COUNT(*) FROM instructions").fetchone()[0]
    finally:
        conn.close()