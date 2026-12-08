"""事务与并发（F-010）。

为什么需要这一层：
- 原实现里 events / admitted / audit / snapshot 分四个连接各写各的，任何一步失败
  都会留下“半条记录”，verify 与重放就可能不一致；
- 同一会话的并发消息会交错，产生假“不一致”。

本模块只放与存储无关的编排：每会话一把锁 + 超时语义。
真正的单事务 SQL 在 `AuditStore.apply_event` 内（同一连接、BEGIN IMMEDIATE）。
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

E_STORE_BUSY = "E_STORE_BUSY"


class StoreBusyError(RuntimeError):
    """会话锁等待超时：调用方应返回 503 / BLOCK，绝不放行。"""

    def __init__(self, message: str = "存储繁忙，请稍后重试"):
        super().__init__(message)
        self.code = E_STORE_BUSY


class WriteCoordinator:
    """每会话一把 asyncio.Lock。

    锁顺序固定：调用方先拿 session_lock，再由 SQLite 的单一写者处理
    BEGIN IMMEDIATE；本类不引入全局业务锁，避免所有会话串成一条线。
    """

    def __init__(self) -> None:
        self._locks: dict[str, asyncio.Lock] = {}

    def _lock_for(self, session_id: str) -> asyncio.Lock:
        lock = self._locks.get(session_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[session_id] = lock
        return lock

    @asynccontextmanager
    async def lock(self, session_id: str, timeout_ms: int = 5000):
        lock = self._lock_for(session_id)
        try:
            await asyncio.wait_for(lock.acquire(), timeout=max(timeout_ms, 1) / 1000)
        except asyncio.TimeoutError as exc:
            raise StoreBusyError() from exc
        try:
            yield
        finally:
            lock.release()


async def read_view(store, session_id: str) -> tuple[dict | None, list[dict]]:
    """一致性读视图：同一会话的 head 与 admitted 消息取自同一快照语义。

    SQLite WAL 下单个连接内的两次 SELECT 看到的是一致视图；调用方不需要
    在读取时持有写锁，避免读阻塞写。
    """
    head = await store.get_head(session_id)
    events = await store.list_admitted_messages(session_id)
    return head, events