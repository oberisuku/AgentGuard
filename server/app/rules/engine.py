"""规则引擎核心：编排各层规则，对事件给出判定。

判定结果用 Verdict 枚举：
  OK          : 正常，放行
  SUSPICIOUS  : 可疑，记录告警但不熔断
  BLOCK       : 命中熔断，应阻止 Agent 继续

每层规则是一个 callable，签名：
  (event, context) -> LayerResult
其中 context 是该会话的运行时上下文（当前 Merkle 树、基线等）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Awaitable

from ..models import Event, Verdict


@dataclass
class LayerResult:
    """单层规则的判定结果。"""
    verdict: Verdict
    reason: str = ""


# 规则层签名（异步，因为可能要查库/调模型）
RuleLayer = Callable[[Event, "SessionContext"], Awaitable[LayerResult]]


@dataclass
class SessionContext:
    """某会话的运行时上下文，规则层会读写它。

    每个会话一个实例，由引擎在处理事件时维护。
    """
    session_id: str
    # 当前消息序列的 Merkle 树（见 merkle.py）
    merkle_tree: "object" = None  # type: ignore  # 避免循环导入，运行时是 MerkleTree
    # 可信基线根哈希（从审计库读）
    baseline_root: str | None = None
    # 上次见到的时间戳，用于 L1 检查单调性
    last_timestamp: float = 0.0
    # 任意扩展槽
    extra: dict = field(default_factory=dict)


class RuleEngine:
    """规则引擎：按顺序跑各层规则。

    用法：
      engine = RuleEngine(layers=[L1Structure(), L2Hash(store), L4Behavior(rules)])
      verdict, reasons = await engine.evaluate(event, context)
    """

    def __init__(self, layers: list[RuleLayer]):
        self.layers = layers

    async def evaluate(self, event: Event, ctx: SessionContext) -> tuple[Verdict, list[str]]:
        """对事件跑所有层，返回最终判定和各层理由。

        短路逻辑：任一层返回 BLOCK 立即停止（不再跑更贵的层）。
        SUSPICIOUS 不短路（继续跑，可能升级为 BLOCK）。
        """
        reasons: list[str] = []
        final = Verdict.OK
        for layer in self.layers:
            res = await layer(event, ctx)
            if res.reason:
                reasons.append(f"{layer.__class__.__name__}: {res.reason}")
            if res.verdict == Verdict.BLOCK:
                final = Verdict.BLOCK
                break  # 短路
            if res.verdict == Verdict.SUSPICIOUS and final == Verdict.OK:
                final = Verdict.SUSPICIOUS
        return final, reasons