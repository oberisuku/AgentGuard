"""L1 结构校验：检查事件载荷的字段、格式、时间戳单调性。

最便宜的一层，纯内存判断。能挡住“格式明显畸形”的篡改。

时间戳契约（2026-12-01 与 dsh 对齐）：
- 约定“单 session_id 内时间戳单调不减”，且“一个连接一个会话”。
- 违约（倒退）不再直接 BLOCK，改为 SUSPICIOUS 记录；但**不得提前 return**，
  否则会跳过后续 role/content/path 校验（F-015）。真正的熔断留给 L2 / verify。
"""
from __future__ import annotations

from ..models import Event, EventType, Verdict
from ..integrity import without_body
from .engine import LayerResult, SessionContext


class L1Structure:
    async def __call__(self, event: Event, ctx: SessionContext) -> LayerResult:
        reasons: list[str] = []

        # 时间戳单调性：倒退记为可疑，但继续往下校验（F-015）。
        if event.timestamp < ctx.last_timestamp:
            reasons.append(
                f"时间戳倒退（契约要求单会话单调）：{event.timestamp} < {ctx.last_timestamp}"
            )
        ctx.last_timestamp = max(ctx.last_timestamp, event.timestamp)

        # MESSAGE_ADDED 必须有合法 message
        if event.type == EventType.MESSAGE_ADDED and not without_body(event):
            msg = event.payload.get("message")
            if not isinstance(msg, dict):
                return LayerResult(Verdict.BLOCK, "MESSAGE_ADDED 缺 message 字段")
            role = msg.get("role")
            if role not in ("user", "assistant", "system", "tool", "reminder"):
                return LayerResult(Verdict.BLOCK, f"非法 role: {role}")
            if not msg.get("content"):
                return LayerResult(Verdict.BLOCK, "消息内容为空")

        # FILE_EDITED / FS_WRITE_INTENT 必须有 path
        if event.type in (EventType.FILE_EDITED, EventType.FS_WRITE_INTENT):
            if not event.payload.get("path"):
                return LayerResult(Verdict.BLOCK, "缺 path 字段")

        if reasons:
            return LayerResult(Verdict.SUSPICIOUS, "; ".join(reasons))
        return LayerResult(Verdict.OK)
