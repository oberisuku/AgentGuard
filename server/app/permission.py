"""任务权限裁决服务（创新点一）。

职责：给定「会话 + 操作类型 + 目标路径」，裁决文件操作是否被允许：
  allow  : 放行
  deny   : 拒绝（命中 deny 规则，或无匹配规则且已绑定任务的安全默认，或路径越界）
  ask    : 需用户确认（read-only 路径上的写操作）

裁决流程（check）：
  1) 归一化路径；2) 解析会话绑定任务；3) 越界检测（以任务 work_dir 为根）；
  4) 授权三重约束（任务+会话+操作）+ 确认门控；5) 权限规则匹配（最长前缀优先）。

授权记录优先于 deny 规则；授权与权限规则匹配均基于归一化路径。
"""
from __future__ import annotations

import fnmatch
import posixpath
from dataclasses import dataclass

from .pathutil import is_escape, normalize_path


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
                auths: list[dict], task_id: str, session_id: str) -> Decision:
        """纯函数：不依赖 IO，便于单元测试。

        operation ∈ {read, write}；perms/auths 均为 store 返回的 dict 列表；
        path 可为原始写法，内部统一归一化后匹配（口径唯一）。
        """
        normalized = normalize_path(path)

        # 授权覆盖：命中任一「有效」授权记录即放行，并记录来源（先于 deny 规则）。
        # 有效授权须同时满足：会话约束 + 操作约束 + 确认门控 + 路径约束（五重判定）。
        # 存量缺 session_id/operation（为 None）或未确认的 agent_suggestion 不命中。
        for a in auths:
            if (a.get("session_id") == session_id
                    and a.get("operation") == operation
                    and (a.get("source") == "user" or a.get("confirmed") == 1)
                    and fnmatch.fnmatch(normalized, normalize_path(a["path"]))):
                return Decision(
                    "allow", basis=f"授权放行：{a['path']}",
                    authorization_source=a["source"], task_id=task_id,
                )

        # 最长前缀匹配权限规则（取命中最长者，基于归一化路径）。
        best: dict | None = None
        for p in perms:
            if fnmatch.fnmatch(normalized, normalize_path(p["path"])):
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
        normalized = normalize_path(path)
        binding = await self.store.get_binding(session_id)
        if binding is None:
            # 未绑定任务：聚焦「绑定后行为」，默认放行（保持既有未绑定会话不受影响）。
            return Decision("allow", basis="未绑定任务（默认放行）")

        task_id = binding["task_id"]
        task = await self.store.get_task(task_id)
        if task is None:
            # 绑定指向已删除任务：安全默认拒绝。
            return Decision("deny", basis=f"绑定任务不存在：{task_id}", task_id=task_id)

        root = normalize_path(task["work_dir"])
        if not posixpath.isabs(normalized):
            # 相对路径先相对任务工作目录解析为绝对路径，再做越界/规则匹配（缺陷 3b）。
            normalized = normalize_path(posixpath.join(root, normalized))
        if is_escape(normalized, root):
            return Decision("deny", basis=f"路径越界：{normalized} 逃逸 {root}", task_id=task_id)

        perms = await self.store.list_permissions(task_id)
        auths = await self.store.list_authorizations(task_id)
        return self.resolve(operation, normalized, perms, auths, task_id, session_id)