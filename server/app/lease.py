"""文件租约（lease）：跨 Agent 文件读写互斥。

Hub 维护 `path -> Lease` 的内存表（demo 内存版；生产可落 Redis）。
规则：
  - 写-写互斥（第二个写请求被拒绝）。
  - 读-写/写-读 冲突（按策略拒绝；demo 一律拒绝）。
  - 读-读 允许。
  - 同 owner 再申请视为续约。
  - 租约带 TTL，过期自动释放（防进程崩溃后死锁）；heartbeat 可续约。
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field


@dataclass
class Lease:
    path: str
    owner: str          # 通常是 session_id
    mode: str           # read | write
    expire_at: float


class LeaseStore:
    def __init__(self, default_ttl_s: float = 30.0):
        self._leases: dict[str, Lease] = {}
        self.default_ttl_s = default_ttl_s

    def _expire(self) -> None:
        now = time.time()
        for p in [p for p, l in self._leases.items() if l.expire_at <= now]:
            del self._leases[p]

    def acquire(self, path: str, owner: str, mode: str, ttl_ms: int = 0) -> tuple[bool, float]:
        """申请租约。返回 (是否授予, 到期时间)。"""
        self._expire()
        ttl = (ttl_ms / 1000.0) if ttl_ms else self.default_ttl_s
        now = time.time()
        cur = self._leases.get(path)

        if cur is None:
            self._leases[path] = Lease(path, owner, mode, now + ttl)
            return True, now + ttl

        if cur.owner == owner:  # 续约
            cur.expire_at = now + ttl
            cur.mode = mode
            return True, cur.expire_at

        # 不同 owner：写与任何冲突；读-读允许
        if mode == "read" and cur.mode == "read":
            cur.expire_at = now + ttl  # 续期已有读锁
            return True, cur.expire_at
        return False, cur.expire_at  # 冲突

    def release(self, path: str, owner: str) -> bool:
        cur = self._leases.get(path)
        if cur and cur.owner == owner:
            del self._leases[path]
            return True
        return False

    def renew_owner(self, owner: str, ttl_ms: int = 0) -> int:
        """heartbeat 续约某 owner 的所有租约，返回续约数量。"""
        self._expire()
        ttl = (ttl_ms / 1000.0) if ttl_ms else self.default_ttl_s
        now = time.time()
        n = 0
        for l in self._leases.values():
            if l.owner == owner:
                l.expire_at = now + ttl
                n += 1
        return n

    def status(self) -> dict[str, dict]:
        self._expire()
        return {p: {"owner": l.owner, "mode": l.mode, "expire_at": l.expire_at}
                for p, l in self._leases.items()}