"""F-007 / M7：服务端消息幂等与派生身份测试。

覆盖：
- 同一 message_id + 同一内容：第二次返回 deduped，不追加事件/审计；
- 同一 message_id + 不同内容：409 E_MESSAGE_ID_CONFLICT；
- 缺 message_id：服务端派生（串带落库行号），同秒同内容不碰撞。
"""
import pytest
from fastapi import HTTPException

from _sandbox_loop import run

from app.audit import AuditStore
from app.config import settings
from app.models import AgentSource, Event, EventType
from app.permission import PermissionService
from app.rules import L1Structure, L2Hash, L4Behavior, L5TaskPermission, RuleEngine

import app.main as m


@pytest.fixture(autouse=True)
def isolated_engine(tmp_path, monkeypatch):
    store = AuditStore(str(tmp_path / "db.sqlite"))
    permission_service = PermissionService(store)
    monkeypatch.setattr(m, "store", store)
    monkeypatch.setattr(m, "permission_service", permission_service)
    monkeypatch.setattr(m, "engine", RuleEngine(layers=[
        L1Structure(),
        L2Hash(),
        L4Behavior(rules_path=f"{settings.rules_dir}/agentguard.yaml"),
        L5TaskPermission(permission_service),
    ]))
    monkeypatch.setattr(m, "sessions", {})


def _msg(content, ts, message_id=None, sequence=None):
    payload = {"message": {"role": "user", "content": content, "timestamp": ts}}
    if message_id:
        payload["message_id"] = message_id
    if sequence is not None:
        payload["sequence"] = sequence
    return Event(
        session_id="s1", agent=AgentSource.CODEARTS,
        type=EventType.MESSAGE_ADDED, timestamp=ts, payload=payload,
    )


def test_dedup_same_id_same_content(tmp_path):
    run(_dedup(tmp_path))


async def _dedup(tmp_path):
    await m.store.init()
    await m.process_event(_msg("a", 1.0, "m-1"))
    second = await m.process_event(_msg("a", 1.0, "m-1"))

    assert second.get("deduped") is True
    assert len(await m.store.list_events("s1")) == 1
    assert len(await m.store.list_audit("s1", limit=100)) == 1
    assert (await m.store.get_head("s1"))["head_version"] == 1


def test_conflict_same_id_different_content(tmp_path):
    run(_conflict(tmp_path))


async def _conflict(tmp_path):
    await m.store.init()
    await m.process_event(_msg("a", 1.0, "m-1"))

    with pytest.raises(HTTPException) as conflict:
        await m.receive_event(
            _msg("b", 2.0, "m-1"), x_agentguard_token=settings.auth_token)
    assert conflict.value.status_code == 409
    assert conflict.value.detail == "E_MESSAGE_ID_CONFLICT"
    assert len(await m.store.list_events("s1")) == 1


def test_derived_identity_does_not_collide(tmp_path):
    run(_derived(tmp_path))


async def _derived(tmp_path):
    await m.store.init()
    await m.process_event(_msg("same", 1.0))
    await m.process_event(_msg("same", 1.0))

    rows = await m.store.list_events("s1")
    assert len(rows) == 2
    ids = [row["message_id"] for row in rows]
    assert all(isinstance(value, str) and value.startswith("m_") for value in ids)
    assert ids[0] != ids[1]  # 同秒同内容，靠落库行号区分
    assert all(row["identity_source"] == "server_derived" for row in rows)

def test_sequence_gap_is_suspicious_but_not_blocked(tmp_path):
    run(_seq_gap(tmp_path))


async def _seq_gap(tmp_path):
    await m.store.init()
    event = _msg("a", 1.0, sequence=2)
    event.payload["sequence_semantics"] = "message_append"
    result = await m.process_event(event)

    assert result["verdict"] == "suspicious"
    assert "E_SEQ_GAP" in result["reason"]
    # 只记可疑，不熔断：消息仍追加
    assert len(await m.store.list_events("s1")) == 1
    assert (await m.store.get_head("s1"))["head_version"] == 1
