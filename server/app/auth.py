"""凭证与主体（F-003 / D-3）。

背景：原实现只有一个全局 token，执行插件与人工管理共用同一凭证，
执行面可以调用任务配置、授权确认等管理端点。

本模块把 token 映射为 `Principal`，再由端点声明所需角色：
- `single`：兼容模式，旧 token 同时具备 admin + exec（既有部署不改即可用）；
- `split`：验收模式，exec token 只能执行，admin token 才能管理。

注意：D-3 尚未最终裁决，本模块默认 `single`，不会悄悄改变现有行为；
`split` 只有在环境变量显式配置后才生效。
"""
from __future__ import annotations

import hmac
from dataclasses import dataclass

from .config import settings


@dataclass(frozen=True)
class Principal:
    """一次请求的可信主体。

    `roles` 使用集合而不是布尔字段，便于后续增加 reader / auditor 角色；
    `allowed_sessions` 留给会话作用域（P1/F-006）继续扩展。
    """
    subject: str
    roles: frozenset[str]
    auth_mode: str
    allowed_sessions: frozenset[str] = frozenset()


def _same_token(left: str, right: str) -> bool:
    """常量时间比较，避免通过响应时间猜测 token。"""
    if not left or not right:
        return False
    return hmac.compare_digest(left.encode("utf-8"), right.encode("utf-8"))


def resolve_principal(
    token: str | None,
    *,
    auth_mode: str | None = None,
    exec_token: str | None = None,
    admin_token: str | None = None,
    legacy_token: str | None = None,
) -> Principal | None:
    """把请求凭证映射为可信主体；无法识别返回 None（调用方转 401）。

    参数可显式传入，便于单元测试在不修改全局配置的情况下覆盖 split 分支。
    """
    if not token:
        return None

    mode = (auth_mode or settings.auth_mode or "single").strip().lower()
    if mode == "single":
        expected = legacy_token if legacy_token is not None else settings.auth_token
        if _same_token(str(token), str(expected)):
            return Principal(
                subject="legacy", roles=frozenset({"admin", "exec"}),
                auth_mode="single",
            )
        return None

    expected_admin = admin_token if admin_token is not None else settings.admin_token
    expected_exec = exec_token if exec_token is not None else settings.exec_token

    if expected_admin and _same_token(str(token), str(expected_admin)):
        return Principal(
            subject="admin", roles=frozenset({"admin", "exec", "reader"}),
            auth_mode="split",
        )
    if expected_exec and _same_token(str(token), str(expected_exec)):
        return Principal(
            subject="exec", roles=frozenset({"exec"}),
            auth_mode="split",
        )
    return None


def require_role(principal: Principal | None, roles: set[str] | tuple[str, ...]) -> bool:
    """判断主体是否具备所需角色；不抛异常，由调用方决定 401/403。"""
    if principal is None:
        return False
    return bool(principal.roles & set(roles))

# ---- T13 / spec 7.7：审批可信加固 ----

LOW_TRUST_WARNING = (
    "W_LOW_TRUST_APPROVAL：single 凭证模式下审批人来自请求体自报或共享凭证，"
    "执行侧与审批侧无法区分；生产环境请改用 AGENTGUARD_AUTH_MODE=split")


def validate_auth_config(*, auth_mode: str | None = None, exec_token: str | None = None,
                         admin_token: str | None = None) -> list[str]:
    """split 配置自检：缺钥匙或两把钥匙相同即视为配置错误（启动 fail-closed）。

    两把钥匙相同时 `resolve_principal` 会优先匹配 admin，执行侧就静默拿到管理权。
    """
    mode = (auth_mode or settings.auth_mode or "single").strip().lower()
    if mode == "single":
        return []
    if mode != "split":
        return [f"E_AUTH_MODE_UNKNOWN：未知凭证模式 {mode!r}（仅支持 single/split）"]
    admin = admin_token if admin_token is not None else settings.admin_token
    exe = exec_token if exec_token is not None else settings.exec_token
    errors = []
    if not admin or not exe:
        errors.append("E_SPLIT_TOKEN_MISSING：split 模式必须同时配置 "
                      "AGENTGUARD_ADMIN_TOKEN 与 AGENTGUARD_EXEC_TOKEN")
    elif _same_token(str(admin), str(exe)):
        errors.append("E_SPLIT_TOKEN_REUSED：split 模式下管理凭证与执行凭证不能相同")
    return errors


def approval_trust(principal: Principal, provenance: str | None) -> tuple[str, str | None]:
    """审批结论的可信等级：split 下来自凭证主体为 high；single 一律 low 并给出告警。"""
    if principal.auth_mode == "split" and provenance in (None, "endpoint"):
        return "high", None
    return "low", LOW_TRUST_WARNING


def is_self_approval(principal: Principal, requester: str | None) -> bool:
    """审批人与申请会话的绑定主体相同即为自批。

    仅 split 模式可判定；single 下所有请求同为 legacy，无法区分（由 approval_trust 告警）。
    """
    return (principal.auth_mode == "split" and bool(requester)
            and requester == principal.subject)
