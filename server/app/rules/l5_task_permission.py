"""L5 任务权限裁决层（创新点一）。

在 L4 之后运行，对含 path 的文件类事件调用 PermissionService，将三态映射为：
  deny  -> BLOCK
  ask   -> SUSPICIOUS
  allow -> OK

只读权限/授权，不写任何状态；裁决结果挂到 ctx.extra["permission_decision"]，
供 main.process_event 落审计字段（task_id / permission_basis / authorization_source）。

F-016：命令工具（bash/pwsh/shell）判定**先于**“有 path”判定，统一跳过 L5；
文件工具缺 operation 在新协议（strict_context）下拒绝，旧通道保留默认 write
以守护既有 66 项基线；非法 operation 一律拒绝。
"""
from __future__ import annotations

from ..command_decision import COMMAND_TOOLS, VERDICTS
from ..config import settings
from ..models import Event, EventType, Verdict
from ..permission import Decision
from .engine import LayerResult, SessionContext


class L5TaskPermission:
    FILE_TYPES = (
        EventType.FILE_EDITED,
        EventType.FS_WRITE_INTENT,
        EventType.TOOL_PRE_EXECUTE,
        EventType.TOOL_CALLED,
    )

    # 命令工具：不要求 path，不进入文件裁决（F-008 的 B 档范围由契约裁决）。
    # 名单必须覆盖两端实际工具名，否则 CodeArts 的命令会被误当文件工具。
    COMMAND_TOOLS = COMMAND_TOOLS


    def __init__(self, permission_service):
        self.permission_service = permission_service

    async def __call__(self, event: Event, ctx: SessionContext) -> LayerResult:
        if event.type not in self.FILE_TYPES:
            # 非文件事件显式清空裁决槽位，避免残留污染后续事件（审计隔离）。
            ctx.extra["permission_decision"] = None
            return LayerResult(Verdict.OK)

        payload = event.payload or {}
        tool = str(payload.get("tool") or "")
        tool_key = tool.lower()

        command = ctx.extra.get('command_decision')
        if command:
            task_id, readonly = await self.permission_service.command_task_access(event.session_id)
            command.readonly_task = readonly
            if command.policy.guardCommands and command.in_guard_list and task_id is None:
                command.action, command.basis = 'deny', 'E_UNBOUND_SESSION'
            elif (readonly and command.policy.guardCommands and command.in_guard_list
                  and not command.known_read_only and command.action != 'deny'):
                command.action = command.policy.readonly_task_command_action
                command.basis = f'readonly_task_command_action ({command.basis})'
            ctx.extra['permission_decision'] = Decision(
                command.action, basis=command.basis, task_id=task_id,
                error_code='E_UNBOUND_SESSION' if command.basis == 'E_UNBOUND_SESSION' else None,
            )
            return LayerResult(VERDICTS[command.action], command.basis)

        # 命令工具先于“有 path”判定：即使带 path 也不进入文件裁决。
        if tool_key in self.COMMAND_TOOLS:
            ctx.extra["permission_decision"] = None
            return LayerResult(Verdict.OK)

        path = str(payload.get("path") or "")
        operation_raw = payload.get("operation")
        strict_context = bool(payload.get("strict_context"))

        if not path and operation_raw is not None and strict_context:
            return LayerResult(Verdict.BLOCK, 'E_EMPTY_PATH')
        if not path and ctx.extra.get('review_preset'):
            return LayerResult(Verdict.OK)
        if operation_raw is None:
            if strict_context:
                # F-016 严格语义：文件工具缺 operation 必须拒绝。
                # 工具名差异由客户端负责补齐 operation，服务端不猜。
                ctx.extra["permission_decision"] = None
                return LayerResult(Verdict.BLOCK, "E_OPERATION_REQUIRED")
            # 旧通道兼容：历史上缺 operation 按 write 处理（仅此分支）。
            operation_raw = "write"

        if operation_raw not in ("read", "write"):
            ctx.extra["permission_decision"] = None
            return LayerResult(Verdict.BLOCK, "E_OPERATION_INVALID")

        if not path:
            # 无路径的工具（命令类已提前跳过）不进入文件裁决。
            ctx.extra["permission_decision"] = None
            return LayerResult(Verdict.OK)

        # M1a：把本次请求的 OS / 工作区根交给裁决；没有时由 check 按
        # 「绑定 -> 任务」逐级兜底。旧 /events 通道纯相对/ POSIX 绝对路径
        # 保留 legacy 回退（保既有测试），盘符/UNC 等 OS 特征一律拒绝。
        request_ctx = {
            "client_os": event.client_os or payload.get("client_os"),
            "workspace_root": event.workspace_root or payload.get("workspace_root"),
        }
        decision = await self.permission_service.check(
            str(operation_raw), path, event.session_id,
            request_ctx=request_ctx,
            strict=True,
            legacy_fallback=not strict_context,
            # D-8：真实事件通道注入 deny；PermissionService 默认不改，保护基线。
            unbound_policy=settings.unbound_policy,
            permit_request=event._permit_request,
        )

        # 供 process_event 读取裁决依据，落审计（创新点一溯源）。
        ctx.extra["permission_decision"] = decision

        if decision.decision == "deny":
            return LayerResult(Verdict.BLOCK, f"任务权限拒绝：{decision.basis}")
        if decision.observed:
            return LayerResult(Verdict.SUSPICIOUS, f"任务权限仅观测：{decision.basis}")
        if decision.decision == "ask":
            return LayerResult(Verdict.SUSPICIOUS, f"任务权限需确认：{decision.basis}")
        return LayerResult(Verdict.OK)
