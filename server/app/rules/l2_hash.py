"""L2 哈希校验：用 Merkle 根哈希比对基线，发现上下文被篡改。

工作流：
  - 收到 MESSAGE_ADDED 事件时，把消息加进会话的 Merkle 树。
  - 算当前根哈希。
  - 如果该会话有基线根哈希，且当前根哈希 != 基线 → 篡改，BLOCK。
  - 没有基线时不拦（首次见到，由上层决定是否设为基线）。

注意：本层只做"加消息 + 比对"。基线的设置在 main.py 的处理流程里
（会话开始时把第一个快照设为基线）。
"""
from __future__ import annotations

from ..merkle import MerkleTree
from ..models import Event, EventType, Message, Verdict
from .engine import LayerResult, SessionContext


class L2Hash:
    async def __call__(self, event: Event, ctx: SessionContext) -> LayerResult:
        # 只对"加消息"事件做哈希校验。其他事件不影响上下文完整性。
        if event.type != EventType.MESSAGE_ADDED:
            return LayerResult(Verdict.OK)

        # 确保 context 有 Merkle 树
        if ctx.merkle_tree is None:
            ctx.merkle_tree = MerkleTree()

        msg_data = event.payload["message"]
        msg = Message(**msg_data)
        ctx.merkle_tree.add(msg)
        current_root = ctx.merkle_tree.root_hash()

        if ctx.baseline_root and current_root != ctx.baseline_root:
            return LayerResult(
                Verdict.BLOCK,
                f"Merkle 根哈希不匹配：当前 {current_root[:12]}… ≠ 基线 {ctx.baseline_root[:12]}…",
            )
        return LayerResult(Verdict.OK)