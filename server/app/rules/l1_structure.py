"""L1 结构校验：检查事件载荷的字段、格式、时间戳单调性。

最便宜的一层，纯内存判断。能挡住"格式明显畸形"的篡改。
"""
from __future__ import annotations

from ..models import Event, EventType, Verdict
from .engine import LayerResult, SessionContext


class L1Structure:
    async def __call__(self, event: Event, ctx: SessionContext) -> LayerResult:
        # 检查 1：时间戳单调不减。倒退说明上下文被插/改。
        if event.timestamp < ctx.last_timestamp:
            return LayerResult(Verdict.BLOCK,
                               f"时间戳倒退：{event.timestamp} < {ctx.last_timestamp}")
        ctx.last_timestamp = event.timestamp

        # 检查 2：MESSAGE_ADDED 事件必须有 message 字段，且 role 合法
        if event.type == EventType.MESSAGE_ADDED:
            msg = event.payload.get("message")
            if not isinstance(msg, dict):
                return LayerResult(Verdict.BLOCK, "MESSAGE_ADDED 缺 message 字段")
            role = msg.get("role")
            if role not in {"user", "assistant", "system", "tool"}:
                return LayerResult(Verdict.BLOCK, f"非法 role: {role}")
            if not msg.get("content"):
                return LayerResult(Verdict.BLOCK, "消息内容为空")

        # 检查 3：FILE_EDITED 必须有 path
        if event.type == EventType.FILE_EDITED:
            if not event.payload.get("path"):
                return LayerResult(Verdict.BLOCK, "FILE_EDITED 缺 path")

        return LayerResult(Verdict.OK)