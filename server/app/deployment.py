"""部署边界与多实例一致性（T17 / spec 7.11，已决 B8：本期单机 demo）。

为什么需要它：会话上下文（Merkle 树）、文件租约、WS 连接注册都是**进程内存态**。
多 worker / 多机共用同一个 SQLite 库时，这些状态不共享——负载均衡把同一会话的请求
分到另一个实例，就会出现“看似正常、实则各算各的”的静默不一致。

本模块不实现多机共享（B8 明确不投入），只把边界**显式化**并 fail-closed：
  1. `/health` 暴露部署模式与各类状态的存储类型；
  2. 启动时在共享库登记本实例，发现其他存活实例或多 worker 配置即告警（或按策略拒绝启动）；
  3. 会话首次被某实例处理时登记归属；另一存活实例再处理同一会话返回 `E_SESSION_NOT_LOCAL`。

存活判定：心跳未超时，且（不同主机，或同主机 PID 仍存在）。同主机进程崩溃后
即刻视为失效，重启不会被自己上一次的残留记录卡住。
"""
from __future__ import annotations

import asyncio
import logging
import os
import socket
import time
import uuid
from pathlib import Path

import aiosqlite

log = logging.getLogger("agentguard.deployment")

SCHEMA = """
CREATE TABLE IF NOT EXISTS hub_instances (
    instance_id TEXT PRIMARY KEY,
    host TEXT NOT NULL,
    pid INTEGER NOT NULL,
    started_at REAL NOT NULL,
    last_seen REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS session_owners (
    session_id TEXT PRIMARY KEY,
    instance_id TEXT NOT NULL,
    claimed_at REAL NOT NULL
);
"""

# 进程内存态的状态清单：如实声明，不宣称多机可用。
STATE_STORES = {
    "audit": "sqlite",
    "sessions": "memory",
    "leases": "memory",
    "connections": "memory",
}

MULTI_INSTANCE_POLICIES = ("warn", "refuse")


class MultiInstanceRefused(RuntimeError):
    """策略为 refuse 且检测到多实例/多 worker 时拒绝启动。"""


def configured_workers() -> int:
    """uvicorn/gunicorn 的 worker 数（WEB_CONCURRENCY）或显式 AGENTGUARD_WORKERS。"""
    for name in ("AGENTGUARD_WORKERS", "WEB_CONCURRENCY"):
        raw = os.getenv(name)
        if raw:
            try:
                return max(1, int(raw))
            except ValueError:
                continue
    return 1


def _pid_alive(pid: int) -> bool:
    try:
        import psutil
        return psutil.pid_exists(pid)
    except Exception:
        return True  # 无法判断时按存活处理（保守，宁可告警不可漏报）


class DeploymentRegistry:
    def __init__(self, db_path: str, *, deploy_mode: str = "single",
                 multi_instance_policy: str = "warn",
                 heartbeat_s: float = 10.0, stale_after_s: float = 30.0,
                 instance_id: str | None = None, host: str | None = None,
                 pid: int | None = None):
        self.db_path = db_path
        self.deploy_mode = deploy_mode
        self.multi_instance_policy = (multi_instance_policy
                                      if multi_instance_policy in MULTI_INSTANCE_POLICIES
                                      else "warn")
        self.heartbeat_s = heartbeat_s
        self.stale_after_s = stale_after_s
        self.instance_id = instance_id or uuid.uuid4().hex[:12]
        self.host = host or socket.gethostname()
        self.pid = pid if pid is not None else os.getpid()
        self.started_at = time.time()
        self.active = False
        self.warnings: list[str] = []
        self._claimed: set[str] = set()
        self._task: asyncio.Task | None = None

    # ---- 生命周期 ----
    async def start(self) -> list[str]:
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        async with aiosqlite.connect(self.db_path) as db:
            await db.executescript(SCHEMA)
            await db.commit()
        peers = await self.live_peers()
        warnings: list[str] = []
        if peers:
            warnings.append(
                f"E_MULTI_INSTANCE：检测到 {len(peers)} 个其他存活实例共用同一数据库"
                f"（{', '.join(p['instance_id'] + '@' + p['host'] for p in peers)}）；"
                "会话/租约/连接为进程内存态，不跨实例共享")
        workers = configured_workers()
        if workers > 1:
            warnings.append(
                f"E_MULTI_WORKER：配置了 {workers} 个 worker；会话/租约/连接不跨 worker 共享，"
                "本期仅支持单进程部署")
        if self.deploy_mode != "single":
            warnings.append(
                f"E_DEPLOY_MODE_UNSUPPORTED：部署模式 {self.deploy_mode!r} 未实现共享状态存储，"
                "按单机语义运行")
        self.warnings = warnings
        for w in warnings:
            log.warning(w)
        if warnings and self.multi_instance_policy == "refuse" and (peers or workers > 1):
            raise MultiInstanceRefused("; ".join(warnings))
        now = time.time()
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                "INSERT OR REPLACE INTO hub_instances(instance_id, host, pid, started_at, last_seen)"
                " VALUES (?,?,?,?,?)",
                (self.instance_id, self.host, self.pid, self.started_at, now))
            await db.commit()
        self.active = True
        self._task = asyncio.create_task(self._heartbeat_loop())
        return warnings

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None
        if not self.active:
            return
        self.active = False
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute("DELETE FROM hub_instances WHERE instance_id=?", (self.instance_id,))
            await db.execute("DELETE FROM session_owners WHERE instance_id=?", (self.instance_id,))
            await db.commit()
        self._claimed.clear()

    async def heartbeat(self) -> None:
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute("UPDATE hub_instances SET last_seen=? WHERE instance_id=?",
                             (time.time(), self.instance_id))
            await db.commit()

    async def _heartbeat_loop(self) -> None:
        while True:
            await asyncio.sleep(self.heartbeat_s)
            try:
                await self.heartbeat()
            except Exception as exc:  # 心跳失败不影响主流程，仅记录
                log.warning("deployment heartbeat failed: %s", exc)

    # ---- 存活判定 ----
    def _is_live(self, row: dict, now: float) -> bool:
        if row["instance_id"] == self.instance_id:
            return True
        if now - row["last_seen"] > self.stale_after_s:
            return False
        if row["host"] == self.host and not _pid_alive(int(row["pid"])):
            return False
        return True

    async def live_peers(self) -> list[dict]:
        now = time.time()
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            rows = [dict(r) for r in await (await db.execute(
                "SELECT instance_id, host, pid, started_at, last_seen FROM hub_instances"
                " WHERE instance_id != ?", (self.instance_id,))).fetchall()]
        return [r for r in rows if self._is_live(r, now)]

    # ---- 会话归属 ----
    async def claim_session(self, session_id: str) -> dict | None:
        """登记/校验会话归属。返回 None 表示本实例可处理；否则返回占有者信息。

        未启动（测试或嵌入式调用）时不做检查，保持既有行为。
        """
        if not self.active or session_id in self._claimed:
            return None
        now = time.time()
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            await db.execute("BEGIN IMMEDIATE")
            row = await (await db.execute(
                "SELECT o.instance_id, i.host, i.pid, i.last_seen FROM session_owners o"
                " LEFT JOIN hub_instances i ON i.instance_id = o.instance_id"
                " WHERE o.session_id=?", (session_id,))).fetchone()
            if row is not None and row["instance_id"] != self.instance_id \
                    and row["last_seen"] is not None and self._is_live(dict(row), now):
                await db.rollback()
                return {"instance_id": row["instance_id"], "host": row["host"]}
            await db.execute(
                "INSERT OR REPLACE INTO session_owners(session_id, instance_id, claimed_at)"
                " VALUES (?,?,?)", (session_id, self.instance_id, now))
            await db.commit()
        self._claimed.add(session_id)
        return None

    # ---- 诊断 ----
    def describe(self) -> dict:
        return {
            "deploy_mode": self.deploy_mode,
            "instance_id": self.instance_id,
            "workers": configured_workers(),
            "multi_instance_policy": self.multi_instance_policy,
            "state_store_type": dict(STATE_STORES),
            "shared_state": False,
            "deployment_warnings": list(self.warnings),
        }
