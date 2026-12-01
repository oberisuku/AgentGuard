"""L2 审计校验：用 Merkle 根哈希做**链式**完整性校验（2026-12-01 重设计）。

--- 为什么重设计（修复 dsh 指出的误熔断）---
旧实现：拿"累积根哈希"去比一个"固定的会话初始基线"。但根哈希每追加一条消息就变，
正常对话第二条消息就会 BLOCK —— 语义错误。

新语义（链式/连续校验）：
- 正常追加消息：根哈希变化是**正常的**，不比对任何"固定基线"，不熔断。
- 篡改检测：事件可携带 `payload.expected_prev_root`（上报方本地记录的上一条根）。
  若它 ≠ 服务端当前的 prev_root，说明历史被分叉/改写 → BLOCK。
- 对"历史被静默改写"的兜底：由 `/verify/{session_id}` 从审计库重放消息、重算根，
  与存证的累计根比对（见 main.py 的 verify），不一致即篡改。

一句话：**追加正常放行；只有"声称的历史"与"实际历史"对不上才拦。**
"""
from __future__ import annotations

from ..merkle import MerkleTree
from ..models import Event, EventType, Message, Verdict
from .engine import LayerResult, SessionContext


class L2Hash:
    async def __call__(self, event: Event, ctx: SessionContext) -> LayerResult:
        # 只对"加消息"事件做链式校验；其他事件不影响上下文完整性。
        if event.type != EventType.MESSAGE_ADDED:
            return LayerResult(Verdict.OK)

        if ctx.merkle_tree is None:
            ctx.merkle_tree = MerkleTree()

        # 追加前记录当前根（作为"上一条根"）
        prev_root = ctx.merkle_tree.root_hash()

        msg = Message(**event.payload["message"])
        ctx.merkle_tree.add(msg)
        new_root = ctx.merkle_tree.root_hash()

        # 链式校验：上报方若有本地记录的 prev_root，必须与我们的 prev_root 一致。
        claimed_prev = event.payload.get("expected_prev_root")
        if claimed_prev is not None and claimed_prev != prev_root:
            return LayerResult(
                Verdict.BLOCK,
                f"链式根不一致：上报方上一条根 {str(claimed_prev)[:12]}… ≠ 实际 {prev_root[:12]}…",
            )

        # 记录最新根，供审计与外部查询
        ctx.last_root = new_root
        return LayerResult(Verdict.OK)