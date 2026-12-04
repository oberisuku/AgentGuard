"""L5 任务权限裁决层（创新点一）。

在 L4 之后运行，对含 path 的文件类事件调用 PermissionService，将三态映射为：
  deny  -> BLOCK
  ask   -> SUSPICIOUS
  allow -> OK

只读权限/授权，不写任何状态；裁决结果挂到 ctx.extra["permission_decision"]，
供 main.process_event 落审计字段（task_id / permission_basis / authorization_source）。
"""
from __future__ import annotations

from ..models import Event, EventType, Verdict
from .engine import LayerResult, SessionContext


class L5TaskPermission:
    FILE_TYPES = (
        EventType.FILE_EDITED,
        EventType.FS_WRITE_INTENT,
        EventType.TOOL_PRE_EXECUTE,
        EventType.TOOL_CALLED,
    )

    def __init__(self, permission_service):
        self.permission_service = permission_service

    async def __call__(self, event: Event, ctx: SessionContext) -> LayerResult:
        if event.type == EventType.TOOL_PRE_EXECUTE and not event.payload.get("operation"):
            # 命令类工具（无 operation）不进入文件裁决，交由 L4 危险检测（缺陷 3a）。
            ctx.extra["permission_decision"] = None
            return LayerResult(Verdict.OK)

        if event.type not in self.FILE_TYPES:
            # 非文件事件显式清空裁决槽位，避免残留污染后续事件（审计隔离）。
            ctx.extra["permission_decision"] = None
            return LayerResult(Verdict.OK)

        path = str(event.payload.get("path") or "")
        operation = str(event.payload.get("operation") or "write")
        decision = await self.permission_service.check(operation, path, event.session_id)

        # 供 process_event 读取裁决依据，落审计（创新点一溯源）。
        ctx.extra["permission_decision"] = decision

        if decision.decision == "deny":
            return LayerResult(Verdict.BLOCK, f"任务权限拒绝：{decision.basis}")
        if decision.decision == "ask":
            return LayerResult(Verdict.SUSPICIOUS, f"任务权限需确认：{decision.basis}")
        return LayerResult(Verdict.OK)