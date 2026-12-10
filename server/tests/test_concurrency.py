"""F-010：会话串行、单事务与锁超时测试。

覆盖：
- 同会话两条消息并发 → 不产生假不一致，/verify ok；
- 不同会话并行不互相阻塞；
- 会话锁等待超时 → StoreBusyError（E_STORE_BUSY）；
- 单事务失败整体回滚：不写半条事件/审计，head 不变。
"""
import asyncio

import pytest

from _sandbox_loop import run

from app.audit import AuditStore
from app.config import settings
from app.models import AgentSource, AuditRecord, Event, EventType, Verdict
from app.permission import PermissionService
from app.rules import L1Structure, L2Hash, L4Behavior, L5TaskPermission, RuleEngine
from app.tx import StoreBusyError, WriteCoordinator

import app.main as m


def _rebuild(tmp_path):
    m.store = AuditStore(str(tmp_path / "db.sqlite"))
    m.permission_service = PermissionService(m.store)
    m.engine = RuleEngine(layers=[
        L1Structure(),
        L2Hash(),
        L4Behavior(rules_path=f"{settings.rules_dir}/agentguard.yaml"),
        L5TaskPermission(m.permission_service),
    ])
    m.sessions.clear()


def _msg(session_id, content, ts):
    return Event(
        session_id=session_id, agent=AgentSource.CODEARTS,
        type=EventType.MESSAGE_ADDED, timestamp=ts,
        payload={"message": {"role": "user", "content": content, "timestamp": ts}},
    )


def test_concurrent_same_session_consistent(tmp_path):
    _rebuild(tmp_path)
    run(_same_session())


async def _same_session():
    await m.store.init()
    await asyncio.gather(
        m.process_event(_msg("s1", "a", 1.0)),
        m.process_event(_msg("s1", "b", 2.0)),
    )
    assert len(await m.store.list_events("s1")) == 2
    verify = await m.verify("s1", x_agentguard_token=settings.auth_token)
    assert verify["ok"] is True
    assert verify["head_version"] == 2


def test_concurrent_different_sessions(tmp_path):
    _rebuild(tmp_path)
    run(_different_sessions())


async def _different_sessions():
    await m.store.init()
    await asyncio.gather(*[
        m.process_event(_msg(f"s{i}", "x", 1.0)) for i in range(3)
    ])
    for i in range(3):
        assert (await m.verify(f"s{i}", x_agentguard_token=settings.auth_token))["ok"] is True


def test_write_coordinator_timeout():
    async def _go():
        coordinator = WriteCoordinator()
        async with coordinator.lock("s", timeout_ms=1000):
            with pytest.raises(StoreBusyError):
                async with coordinator.lock("s", timeout_ms=1):
                    pass
    run(_go())


def test_apply_event_failure_rolls_back(tmp_path):
    run(_rollback(tmp_path))


async def _rollback(tmp_path):
    store = AuditStore(str(tmp_path / "db.sqlite"))
    await store.init()

    ev = _msg("s1", "a", 1.0)
    rec = AuditRecord(
        session_id="s1", agent=ev.agent, type=ev.type, timestamp=ev.timestamp,
        verdict=Verdict.OK, reason="ok", payload=ev.payload, merkle_root="root-1",
    )
    await store.apply_event(ev, Verdict.OK, True, rec, '{"tree": 1}')

    before_events = len(await store.list_events("s1"))
    before_audit = len(await store.list_audit("s1", limit=100))

    ev2 = _msg("s1", "b", 2.0)
    rec2 = AuditRecord(
        session_id="s1", agent=ev2.agent, type=ev2.type, timestamp=ev2.timestamp,
        verdict=Verdict.OK, reason="ok", payload=ev2.payload, merkle_root="root-2",
    )
    with pytest.raises(Exception):
        await store.apply_event(ev2, Verdict.OK, True, rec2, object())

    assert len(await store.list_events("s1")) == before_events
    assert len(await store.list_audit("s1", limit=100)) == before_audit
    assert (await store.get_head("s1"))["head_version"] == 1