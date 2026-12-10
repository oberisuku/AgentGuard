"""T17 / spec 7.11：部署边界显式化与会话漂移 fail-closed。"""
from __future__ import annotations

import asyncio
import logging
import os

import pytest
from fastapi.testclient import TestClient

from app import deployment as dep
from app.deployment import DeploymentRegistry, MultiInstanceRefused


def _run(coro):
    return asyncio.run(coro)


def _reg(db, iid, **kw):
    kw.setdefault("host", "host-a")
    kw.setdefault("pid", os.getpid())
    return DeploymentRegistry(str(db), instance_id=iid, **kw)


def test_single_instance_no_warnings(tmp_path, monkeypatch):
    monkeypatch.delenv("WEB_CONCURRENCY", raising=False)
    monkeypatch.delenv("AGENTGUARD_WORKERS", raising=False)

    async def go():
        a = _reg(tmp_path / "x.db", "a")
        assert await a.start() == []
        assert await a.claim_session("s1") is None
        info = a.describe()
        await a.stop()
        return info

    info = _run(go())
    assert info["deploy_mode"] == "single"
    assert info["state_store_type"] == {"audit": "sqlite", "sessions": "memory",
                                        "leases": "memory", "connections": "memory"}
    assert info["shared_state"] is False
    assert info["deployment_warnings"] == []


def test_second_live_instance_warns_and_session_not_local(tmp_path, caplog):
    async def go():
        db = tmp_path / "x.db"
        a = _reg(db, "a", host="host-a")
        b = _reg(db, "b", host="host-b")
        await a.start()
        with caplog.at_level(logging.WARNING, logger="agentguard.deployment"):
            warnings = await b.start()
        assert await a.claim_session("s1") is None
        owner = await b.claim_session("s1")
        # 归属方自己再处理不受影响；另一会话 b 可正常登记
        assert await a.claim_session("s1") is None
        assert await b.claim_session("s2") is None
        await a.stop(); await b.stop()
        return warnings, owner

    warnings, owner = _run(go())
    assert any("E_MULTI_INSTANCE" in w for w in warnings)
    assert "E_MULTI_INSTANCE" in caplog.text
    assert owner == {"instance_id": "a", "host": "host-a"}


def test_refuse_policy_blocks_startup(tmp_path):
    async def go():
        db = tmp_path / "x.db"
        a = _reg(db, "a", host="host-a")
        await a.start()
        b = _reg(db, "b", host="host-b", multi_instance_policy="refuse")
        try:
            with pytest.raises(MultiInstanceRefused):
                await b.start()
            assert b.active is False
        finally:
            await a.stop()

    _run(go())


def test_multi_worker_env_warns(tmp_path, monkeypatch):
    monkeypatch.setenv("WEB_CONCURRENCY", "4")

    async def go():
        a = _reg(tmp_path / "x.db", "a")
        w = await a.start()
        await a.stop()
        return w

    assert any("E_MULTI_WORKER" in w for w in _run(go()))


def test_stale_or_dead_owner_is_taken_over(tmp_path, monkeypatch):
    """崩溃残留不应卡住重启：心跳超时或同主机 PID 已不存在即接管。"""
    monkeypatch.setattr(dep, "_pid_alive", lambda pid: pid != 999999)

    async def go():
        db = tmp_path / "x.db"
        dead = _reg(db, "dead", host="host-a", pid=999999)
        await dead.start()
        await dead.claim_session("s1")
        dead._task.cancel()
        dead.active = False  # 模拟崩溃：不走 stop()，记录残留
        fresh = _reg(db, "fresh", host="host-a")
        warnings = await fresh.start()
        owner = await fresh.claim_session("s1")

        old = _reg(db, "old", host="host-b", stale_after_s=0.0)
        await old.start()
        await old.claim_session("s2")
        old._task.cancel(); old.active = False
        await asyncio.sleep(0.01)
        fresh.stale_after_s = 0.001
        owner2 = await fresh.claim_session("s2")
        await fresh.stop()
        return warnings, owner, owner2

    warnings, owner, owner2 = _run(go())
    assert not any("E_MULTI_INSTANCE" in w for w in warnings)
    assert owner is None and owner2 is None


def test_inactive_registry_skips_check(tmp_path):
    """未经 lifespan 启动（测试/嵌入调用）时保持既有行为。"""
    a = _reg(tmp_path / "x.db", "a")
    assert _run(a.claim_session("s1")) is None


def test_health_exposes_deployment(tmp_path, monkeypatch):
    from app import main
    reg = DeploymentRegistry(str(tmp_path / "h.db"), instance_id="hx")
    monkeypatch.setattr(main, "deployment", reg)
    body = TestClient(main.app).get("/health").json()
    assert body["status"] == "ok"
    assert body["deploy_mode"] == "single"
    assert body["instance_id"] == "hx"
    assert body["state_store_type"]["sessions"] == "memory"
    assert body["shared_state"] is False


def test_process_event_returns_session_not_local(tmp_path, monkeypatch):
    from app import main
    from app.models import Event

    async def go():
        db = tmp_path / "p.db"
        other = _reg(db, "other", host="host-b")
        me = _reg(db, "me", host="host-a")
        await other.start(); await me.start()
        await other.claim_session("drift-1")
        monkeypatch.setattr(main, "deployment", me)
        ev = Event(session_id="drift-1", agent="codearts", type="message_added", timestamp=1.0,
                   payload={})
        res = await main.process_event(ev)
        await other.stop(); await me.stop()
        return res

    res = _run(go())
    assert res["verdict"] == "block"
    assert res["error_code"] == "E_SESSION_NOT_LOCAL"
