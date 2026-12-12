"""任务权限裁决服务（创新点一）。

职责：给定「会话 + 操作类型 + 目标路径」，裁决文件操作是否被允许：
  allow  : 放行
  deny   : 拒绝（命中 deny 规则，或无匹配规则且已绑定任务的安全默认，或路径越界）
  ask    : 需用户确认（read-only 路径上的写操作）

两条路径：
1. **legacy**：旧调用方（未上报 client_os 的 /events 通道、既有测试）继续使用
   ``normalize_path`` 与 POSIX 语义，保证 66 项基线行为不变；
2. **strict**：新协议（WS permit / 授权 / 租约）携带 client_os 时，用
   ``canonicalize`` 生成规范身份，盘符绝对路径不会被拼进任务根，且裁决 /
   授权 / 租约共用同一结果（M1a）。

strict 模式下若完全没有 OS 来源：
- 纯相对路径在 ``legacy_fallback=True`` 时回退 legacy（仅为兼容旧通道）；
- 含盘符 / UNC / 反斜杠等 OS 特征，或 ``legacy_fallback=False``，一律拒绝。
"""
from __future__ import annotations

import time

import fnmatch
import posixpath
from dataclasses import dataclass, replace

from .pathutil import (
    E_PATH_CONTEXT_REQUIRED,
    E_PATH_ESCAPE,
    E_PATH_UNRESOLVED,
    PathContext,
    PathError,
    canonicalize,
    canonicalize_pattern,
    is_escape,
    is_within,
    normalize_path,
    resolve_path_context,
)


@dataclass
class Decision:
    """一次裁决结果。"""
    decision: str                # allow | deny | ask
    basis: str = ""              # 命中依据（权限规则或授权记录描述）
    authorization_source: str | None = None   # 若为授权放行，记录来源
    task_id: str | None = None   # 会话绑定的任务 id（无绑定则为 None）
    error_code: str | None = None  # 可预测错误码（E_PATH_* / E_UNBOUND_SESSION）
    observed: bool = False       # observe 策略：仅观测，不阻断（L5 映射 SUSPICIOUS）
    one_time_authorization_id: int | None = None
    managed_suggestion_id: int | None = None
    once_preference_id: int | None = None
    default_hit: bool = False
    authorization_id: int | None = None


def _is_pure_relative(raw: str) -> bool:
    """判断是否为「与操作系统无关」的纯相对路径。

    只要出现前导 /、盘符、UNC、反斜杠之一，就说明路径带有 OS 特征，
    不能在没有 client_os 的情况下安全解释。
    """
    if not raw:
        return True
    if raw.startswith("/") or raw.startswith("\\"):
        return False
    if len(raw) >= 2 and raw[1] == ":" and raw[0].isalpha():
        return False
    if "\\" in raw:
        return False
    return True


def _is_legacy_fallback_path(raw: str) -> bool:
    """旧 /events 通道是否允许回退 legacy 口径。

    仅为兼容既有 66 项：纯相对路径、以及前导 ``/`` 的 POSIX 绝对路径
    在旧通道里历史上就按 POSIX 解释。盘符 / UNC / 反斜杠代表明确的
    Windows 语义，绝不能在缺少 client_os 时猜测，必须拒绝。
    """
    if _is_pure_relative(raw):
        return True
    return raw.startswith("/") and "\\" not in raw


class PermissionService:
    """权限裁决唯一入口，被 L5 规则层复用。只读存储，不写状态。"""

    def __init__(self, store):
        self.store = store

    @staticmethod
    def resolve(operation: str, path: str, perms: list[dict],
                auths: list[dict], task_id: str, session_id: str,
                *, path_ctx: PathContext | None = None,
                permit_request: bool = False) -> Decision:
        """纯函数：不依赖 IO，便于单元测试。

        ``path_ctx`` 为 None 时走 legacy（``normalize_path``）；
        非 None 时 ``path`` 必须已经是由 ``canonicalize`` 生成的 identity，
        规则与授权也按同一规范形态匹配。
        """
        canonical = path_ctx is not None
        subject = path if canonical else normalize_path(path)

        def _auth_matches(auth: dict) -> bool:
            if auth.get("grant_scope"):
                return canonical and subject == auth.get("path_canonical")
            if not canonical:
                return fnmatch.fnmatch(subject, normalize_path(auth["path"]))
            stored = auth.get("path_canonical")
            if stored:
                # 已回填的规范身份：有通配符才按模式匹配，否则精确比较，
                # 避免路径里的 [ ] 被 fnmatch 当成字符集。
                if auth.get("one_time") != 1 and any(ch in stored for ch in "*?["):
                    return fnmatch.fnmatchcase(subject, stored)
                return subject == stored
            return fnmatch.fnmatchcase(
                subject, canonicalize_pattern(auth["path"], path_ctx))

        # 最长前缀匹配权限规则（取命中最长者）。
        best: dict | None = None
        for p in perms:
            if canonical:
                matched = fnmatch.fnmatchcase(
                    subject, canonicalize_pattern(p["path"], path_ctx))
            else:
                matched = fnmatch.fnmatch(subject, normalize_path(p["path"]))
            if matched and (best is None or len(p["path"]) > len(best["path"])):
                best = p

        # 授权覆盖：命中任一「有效」授权记录即放行，并记录来源（先于 deny 规则）。
        # 有效授权须同时满足：会话约束 + 操作约束 + 确认门控 + 路径约束（五重判定）。
        # M6：只有 confirmed=1 才算有效——source=user 不再自动生效，
        # 否则“来源写用户”仍会绕过人工确认。
        for a in auths:
            if a.get("expires_at") is not None and a["expires_at"] <= time.time():
                continue
            one_time = a.get("one_time") == 1
            if (best and best["level"] == "deny" and a.get("source") == "agent_suggestion"
                    and a.get("grant_scope") == "session"):
                continue
            if ((a.get("session_id") == session_id or a.get("grant_scope") in ("task", "long"))
                    and a.get("operation") == operation
                    and a.get("confirmed") == 1
                    and (not one_time or (canonical and permit_request and a.get("consumed_at") is None))
                    and _auth_matches(a)):
                return Decision(
                    "allow", basis=f"授权放行：{a['path']}",
                    authorization_source=a["source"], task_id=task_id,
                    authorization_id=a.get("id"),
                    one_time_authorization_id=a["id"] if one_time else None,
                    managed_suggestion_id=a["id"] if (a.get("source") == "agent_suggestion"
                                                      and a.get("grant_scope") == "session") else None,
                )

        if best is None:
            return Decision("deny", basis="无匹配权限规则（安全默认拒绝）",
                            task_id=task_id, default_hit=True)

        level = best["level"]
        if level == "deny":
            return Decision("deny", basis=f"权限禁止：{best['path']}",
                            task_id=task_id, default_hit=True)
        if level == "read" and operation == "write":
            return Decision("ask", basis=f"只读路径的写操作需确认：{best['path']}", task_id=task_id)
        return Decision("allow", basis=f"权限放行（{level}）：{best['path']}",
                        task_id=task_id, default_hit=True)

    async def command_task_access(self, session_id: str) -> tuple[str | None, bool | None]:
        binding = await self.store.get_binding(session_id)
        if not binding or not await self.store.get_task(binding['task_id']):
            return None, None
        task_id = binding['task_id']
        if any(rule['level'] == 'write' for rule in await self.store.list_permissions(task_id)):
            return task_id, False
        grants = await self.store.list_authorizations(task_id)
        writable = any(grant['confirmed'] == 1 and grant['operation'] == 'write'
                       and grant.get('consumed_at') is None
                       and (grant.get('session_id') == session_id
                            or grant.get('grant_scope') in ('task', 'long')) for grant in grants)
        return task_id, not writable

    async def _check_legacy(self, operation: str, path: str, session_id: str,
                            task_id: str, task: dict) -> Decision:
        """旧口径裁决：POSIX 归一化 + 相对任务根拼接（保持既有行为）。"""
        normalized = normalize_path(path)
        root = normalize_path(task["work_dir"])
        if not posixpath.isabs(normalized):
            normalized = normalize_path(posixpath.join(root, normalized))
        if is_escape(normalized, root):
            return Decision("deny", basis=f"路径越界：{normalized} 逃逸 {root}",
                            task_id=task_id, error_code=E_PATH_ESCAPE)

        perms = await self.store.list_permissions(task_id)
        auths = await self.store.list_authorizations(task_id)
        return self.resolve(operation, normalized, perms, auths, task_id, session_id)

    async def check(self, operation: str, path: str, session_id: str,
                    *, request_ctx: object = None,
                    strict: bool = False,
                    legacy_fallback: bool = True,
                    unbound_policy: str | None = None,
                    permit_request: bool = False) -> Decision:
        """裁决一个文件操作。

        - ``request_ctx``：本次请求的 ``client_os`` / ``workspace_root``（dict 或对象）；
        - ``strict``：显式要求按规范身份裁决（WS permit 使用）；
        - ``legacy_fallback``：无 client_os 的纯相对路径是否回退 legacy；
          旧 /events 通道为 True，新 WS 通道应为 False；
        - ``unbound_policy``：未绑定策略（P1/D-8 才切换，P0 默认 legacy allow）。
        """
        binding = await self.store.get_binding(session_id)
        if binding is None:
            # D-8：真实调用点（L5/WS）传 deny；直接调用默认仍 legacy allow，
            # 以守护既有的“未绑定放行”测试。
            if unbound_policy == "deny":
                return Decision("deny", basis="未绑定任务（策略拒绝）",
                                error_code="E_UNBOUND_SESSION")
            if unbound_policy == "observe":
                return Decision("allow", basis="未绑定任务（仅观测，不阻断）",
                                observed=True)
            if unbound_policy == "allow":
                return Decision("allow", basis="未绑定任务（策略放行）")
            return Decision("allow", basis="未绑定任务（默认放行）")

        task_id = binding["task_id"]
        task = await self.store.get_task(task_id)
        if task is None:
            return Decision("deny", basis=f"绑定任务不存在：{task_id}", task_id=task_id)

        raw_path = str(path or "")

        if strict or request_ctx is not None:
            ctx_or_error = resolve_path_context(request_ctx, binding, task)
            if isinstance(ctx_or_error, PathError):
                # 旧通道兼容：纯相对路径且允许回退时走 legacy；
                # 含 OS 特征或新通道（legacy_fallback=False）一律拒绝。
                if (legacy_fallback
                        and ctx_or_error.error_code == E_PATH_CONTEXT_REQUIRED
                        and _is_legacy_fallback_path(raw_path)):
                    return await self._check_legacy(
                        operation, raw_path, session_id, task_id, task)
                return Decision(
                    "deny",
                    basis=f"路径上下文不足（{ctx_or_error.error_code}）：{ctx_or_error.message}",
                    task_id=task_id, error_code=ctx_or_error.error_code,
                )

            ctx = ctx_or_error
            if not ctx.workspace_root and task.get("work_dir"):
                ctx = replace(ctx, workspace_root=task["work_dir"])

            resolved = canonicalize(raw_path, ctx)
            if resolved.error_code:
                return Decision(
                    "deny", basis=f"路径无法裁决（{resolved.error_code}）",
                    task_id=task_id, error_code=resolved.error_code,
                )
            if resolved.unresolved:
                return Decision(
                    "deny", basis="路径为空或无法解析",
                    task_id=task_id, error_code=E_PATH_UNRESOLVED,
                )

            root_resolved = canonicalize(task["work_dir"], ctx)
            if root_resolved.error_code or root_resolved.unresolved:
                return Decision(
                    "deny", basis="任务根无法规范化",
                    task_id=task_id, error_code=E_PATH_UNRESOLVED,
                )
            if not is_within(resolved.identity, root_resolved.identity):
                return Decision(
                    "deny",
                    basis=f"路径越界：{resolved.path} 逃逸 {task['work_dir']}",
                    task_id=task_id, error_code=E_PATH_ESCAPE,
                )

            perms = await self.store.list_permissions(task_id)
            auths = await self.store.list_authorizations(task_id)
            decision = self.resolve(
                operation, resolved.identity, perms, auths, task_id, session_id,
                path_ctx=ctx, permit_request=permit_request,
            )
            if decision.default_hit:
                from .preferences import effective_preference

                preference = await effective_preference(
                    self.store, task_id, session_id, resolved.identity, operation, decision,
                    permit_request=permit_request,
                )
                if preference:
                    return Decision(
                        preference['behavior'], basis=f"用户偏好 #{preference['id']}",
                        authorization_source="preference", task_id=task_id,
                        once_preference_id=preference['id'] if preference['scope'] == 'once' else None,
                    )
            return decision

        return await self._check_legacy(operation, raw_path, session_id, task_id, task)
