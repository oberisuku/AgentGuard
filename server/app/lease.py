"""文件租约（lease）：跨 Agent 文件读写互斥。

Hub 维护 `path -> owner -> Lease` 的内存表（demo 内存版；生产可落 Redis）。
规则：
  - 写与任何其他持有者互斥（写-写、写-读、读-写冲突一律拒绝）。
  - 读-读 允许：不同 owner 各自独立持有（含独立到期时间）。
  - 同 owner 再申请视为续约（更新到期时间与 mode，不新增记录）。
  - 租约带 TTL，过期按持有者粒度自动失效（防进程崩溃后死锁）；heartbeat 可续约。
  - 释放仅移除该 owner 自身的持有记录，不影响他人。
"""
from __future__ import annotations

import time
from dataclasses import dataclass

from .pathutil import normalize_path


@dataclass
class Lease:
    path: str
    owner: str          # 通常是 session_id
    mode: str           # read | write
    expire_at: float


class LeaseStore:
    def __init__(self, default_ttl_s: float = 30.0):
        self._leases: dict[str, dict[str, Lease]] = {}
        self.default_ttl_s = default_ttl_s

    def _expire(self) -> None:
        now = time.time()
        for path in list(self._leases.keys()):
            holders = self._leases[path]
            for owner in [o for o, l in holders.items() if l.expire_at <= now]:
                del holders[owner]
            if not holders:
                del self._leases[path]

    def acquire(self, path: str, owner: str, mode: str, ttl_ms: int = 0) -> tuple[bool, float]:
        """申请租约。返回 (是否授予, 到期时间)。拒绝时返回 (False, 0.0)。"""
        if mode not in ("read", "write"):
            return False, 0.0
        key = normalize_path(path)
        self._expire()
        ttl = (ttl_ms / 1000.0) if ttl_ms else self.default_ttl_s
        now = time.time()
        holders = self._leases.get(key)

        if not holders:
            self._leases[key] = {owner: Lease(key, owner, mode, now + ttl)}
            return True, now + ttl

        if owner in holders:  # 续约/升级：不新增记录，但读→写升级需互斥检查
            # 仅当「仍为 read（或写→读降级）」或「路径上只剩自己一个持有者」时才更新 mode。
            # 若还有其他持有者，读锁升级写锁被拒，保持原记录（mode/expire_at）不变。
            if mode == "read" or len(holders) == 1:
                holders[owner].expire_at = now + ttl
                holders[owner].mode = mode
                return True, holders[owner].expire_at
            return False, 0.0

        # 不同 owner：写与任何持有者冲突；读与写持有者冲突；读-读共存
        if mode == "write":
            return False, 0.0
        if any(l.mode == "write" for l in holders.values()):
            return False, 0.0
        holders[owner] = Lease(key, owner, mode, now + ttl)
        return True, now + ttl

    def release(self, path: str, owner: str) -> bool:
        key = normalize_path(path)
        holders = self._leases.get(key)
        if holders and owner in holders:
            del holders[owner]
            if not holders:
                del self._leases[key]
            return True
        return False

    def renew_owner(self, owner: str, ttl_ms: int = 0) -> int:
        """heartbeat 续约某 owner 的所有租约，返回续约数量。"""
        self._expire()
        ttl = (ttl_ms / 1000.0) if ttl_ms else self.default_ttl_s
        now = time.time()
        n = 0
        for holders in self._leases.values():
            l = holders.get(owner)
            if l is not None:
                l.expire_at = now + ttl
                n += 1
        return n

    def status(self) -> dict[str, dict]:
        self._expire()
        return {
            path: {"holders": [{"owner": l.owner, "mode": l.mode, "expire_at": l.expire_at}
                               for l in holders.values()]}
            for path, holders in self._leases.items()
        }