"""文件租约（lease）：跨 Agent 文件读写互斥。

Hub 维护 `资源身份 -> owner -> Lease` 的内存表（demo 内存版；生产可落 Redis）。
规则：
  - 写与任何其他持有者互斥（写-写、写-读、读-写冲突一律拒绝）。
  - 读-读 允许：不同 owner 各自独立持有（含独立到期时间）。
  - 同 owner 再申请视为续约（更新到期时间与 mode，不新增记录）。
  - 租约带 TTL，过期按持有者粒度自动失效（防进程崩溃后死锁）；heartbeat 可续约。
  - 释放仅移除该 owner 自身的持有记录，不影响他人。

D-4（已按方案 A 定稿）：
  - `lease_id` 在 lease_result 回显，释放优先按编号，回退“路径 + 会话”；
  - `acquire_scoped` 用与裁决/授权相同的 `canonicalize` 生成资源身份，
    因此 Windows 大小写等价路径共用一把锁，不同工作区同名相对路径不互斥；
  - 旧 `acquire` 二元组、`release(path,owner)`、`status()` 的键与语义保持不变。
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass

from .pathutil import PathContext, canonicalize, normalize_path


class LeasePathError(RuntimeError):
    """租约请求缺少可确定的路径身份（调用方应回 422/拒绝，不得放行）。"""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def canonical_lease_key(path: str, ctx: PathContext | None = None) -> str:
    """租约资源身份（M1a/M3）。

    - 有路径上下文时，用与裁决/授权相同的 `canonicalize` 结果；
    - 无上下文时回退旧 `normalize_path`，保持既有租约 API 语义不变。
    """
    if ctx is not None:
        resolved = canonicalize(path, ctx)
        if not resolved.error_code and not resolved.unresolved:
            return resolved.identity
    return normalize_path(path)


@dataclass
class Lease:
    path: str
    owner: str          # 通常是 session_id
    mode: str           # read | write
    expire_at: float
    lease_id: str = ""
    connection_id: str | None = None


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

    def _acquire_key(self, key: str, owner: str, mode: str,
                     ttl_ms: int, connection_id: str | None = None) -> tuple[bool, float, str]:
        if mode not in ("read", "write"):
            return False, 0.0, ""
        self._expire()
        ttl = (ttl_ms / 1000.0) if ttl_ms else self.default_ttl_s
        now = time.time()
        holders = self._leases.get(key)

        if not holders:
            lease = Lease(key, owner, mode, now + ttl, uuid.uuid4().hex, connection_id)
            self._leases[key] = {owner: lease}
            return True, lease.expire_at, lease.lease_id

        if owner in holders:  # 续约/升级：不新增记录
            if holders[owner].connection_id != connection_id:
                return False, 0.0, ""
            if mode == "read" or len(holders) == 1:
                holders[owner].expire_at = now + ttl
                holders[owner].mode = mode
                return True, holders[owner].expire_at, holders[owner].lease_id
            return False, 0.0, ""

        # 不同 owner：写与任何持有者冲突；读与写持有者冲突；读-读共存
        if mode == "write":
            return False, 0.0, ""
        if any(l.mode == "write" for l in holders.values()):
            return False, 0.0, ""
        lease = Lease(key, owner, mode, now + ttl, uuid.uuid4().hex, connection_id)
        holders[owner] = lease
        return True, lease.expire_at, lease.lease_id

    def acquire(self, path: str, owner: str, mode: str,
                ttl_ms: int = 0) -> tuple[bool, float]:
        """旧接口：返回 (是否授予, 到期时间)，语义完全不变。"""
        granted, expires_at, _lease_id = self._acquire_key(
            normalize_path(path), owner, mode, ttl_ms)
        return granted, expires_at

    def acquire_scoped(self, ctx: PathContext, path: str, owner: str, mode: str,
                       ttl_ms: int = 0, *, connection_id: str | None = None) -> tuple[bool, float, str]:
        """新接口：返回 (是否授予, 到期时间, lease_id)；无路径身份则拒绝。"""
        resolved = canonicalize(path, ctx)
        if resolved.error_code or resolved.unresolved:
            raise LeasePathError(resolved.error_code or "E_PATH_UNRESOLVED")
        return self._acquire_key(resolved.identity, owner, mode, ttl_ms, connection_id)

    def release(self, path: str, owner: str, connection_id: str | None = None) -> bool:
        key = normalize_path(path)
        holders = self._leases.get(key)
        if holders and owner in holders and holders[owner].connection_id == connection_id:
            del holders[owner]
            if not holders:
                del self._leases[key]
            return True
        return False

    def release_by_id(self, lease_id: str, connection_id: str | None = None) -> bool:
        """按租约编号释放；找不到返回 False（端点/回执据此报 not_found）。"""
        if not lease_id:
            return False
        for key, holders in list(self._leases.items()):
            for owner, lease in list(holders.items()):
                if lease.lease_id == lease_id and lease.connection_id == connection_id:
                    del holders[owner]
                    if not holders:
                        del self._leases[key]
                    return True
        return False

    def renew_owner(self, owner: str, ttl_ms: int = 0, connection_id: str | None = None) -> int:
        """heartbeat 续约某 owner 的所有租约，返回续约数量。"""
        self._expire()
        ttl = (ttl_ms / 1000.0) if ttl_ms else self.default_ttl_s
        now = time.time()
        n = 0
        for holders in self._leases.values():
            lease = holders.get(owner)
            if lease is not None and lease.connection_id == connection_id:
                lease.expire_at = now + ttl
                n += 1
        return n

    def renew_ids(self, connection_id: str, ids: set[str]) -> None:
        self._expire()
        expiry = time.time() + self.default_ttl_s
        for holders in self._leases.values():
            for lease in holders.values():
                if lease.connection_id == connection_id and lease.lease_id in ids:
                    lease.expire_at = expiry

    def owns(self, lease_id: str, key: str, connection_id: str, mode: str | None = None) -> bool:
        self._expire()
        return any(lease.lease_id == lease_id and lease.connection_id == connection_id
                   and (mode is None or lease.mode == 'write' or lease.mode == mode)
                   for lease in self._leases.get(key, {}).values())

    def status(self) -> dict[str, dict]:
        """状态只增字段：resource_identity 与 lease_id，不改变旧键语义。"""
        self._expire()
        return {
            path: {
                "resource_identity": path,
                "holders": [
                    {"owner": l.owner, "mode": l.mode,
                     "expire_at": l.expire_at, "lease_id": l.lease_id}
                    for l in holders.values()
                ],
            }
            for path, holders in self._leases.items()
        }
