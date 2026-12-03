"""任务权限裁决服务（创新点一）。

职责：给定「会话 + 操作类型 + 目标路径」，裁决文件操作是否被允许：
  allow  : 放行
  deny   : 拒绝（命中 deny 规则，或无匹配规则且已绑定任务的安全默认）
  ask    : 需用户确认（read-only 路径上的写操作）

路径匹配：对任务权限规则用 fnmatch 通配匹配，取命中最长者（最长前缀优先），
保证更具体的规则覆盖更宽泛规则。授权记录优先于 deny 规则。
"""
from __future__ import annotations

import fnmatch
from dataclasses import dataclass


@dataclass
class Decision:
    """一次裁决结果。"""
    decision: str                # allow | deny | ask
    basis: str = ""              # 命中依据（权限规则或授权记录描述）
    authorization_source: str | None = None   # 若为授权放行，记录来源
    task_id: str | None = None   # 会话绑定的任务 id（无绑定则为 None）


class PermissionService:
    """权限裁决唯一入口，被 L5 规则层复用。只读存储，不写状态。"""

    def __init__(self, store):
        self.store = store

    @staticmethod
    def resolve(operation: str, path: str, perms: list[dict],
                auths: list[dict], task_id: str) -> Decision:
        """纯函数：不依赖 IO，便于单元测试。

        operation ∈ {read, write}；perms/auths 均为 store 返回的 dict 列表。
        """
        # 授权覆盖：命中任一授权记录即放行，并记录来源（先于 deny 规则）。
        for a in auths:
            if fnmatch.fnmatch(path, a["path"]):
                return Decision(
                    "allow", basis=f"授权放行：{a['path']}",
                    authorization_source=a["source"], task_id=task_id,
                )

        # 最长前缀匹配权限规则（取命中最长者）。
        best: dict | None = None
        for p in perms:
            if fnmatch.fnmatch(path, p["path"]):
                if best is None or len(p["path"]) > len(best["path"]):
                    best = p

        if best is None:
            return Decision("deny", basis="无匹配权限规则（安全默认拒绝）", task_id=task_id)

        level = best["level"]
        if level == "deny":
            return Decision("deny", basis=f"权限禁止：{best['path']}", task_id=task_id)
        if level == "read" and operation == "write":
            return Decision("ask", basis=f"只读路径的写操作需确认：{best['path']}", task_id=task_id)
        return Decision("allow", basis=f"权限放行（{level}）：{best['path']}", task_id=task_id)

    async def check(self, operation: str, path: str, session_id: str) -> Decision:
        binding = await self.store.get_binding(session_id)
        if binding is None:
            # 未绑定任务：聚焦「绑定后行为」，默认放行（保持既有未绑定会话不受影响）。
            return Decision("allow", basis="未绑定任务（默认放行）")

        task_id = binding["task_id"]
        perms = await self.store.list_permissions(task_id)
        auths = await self.store.list_authorizations(task_id)
        return self.resolve(operation, path, perms, auths, task_id)