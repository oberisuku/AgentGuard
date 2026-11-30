"""L4 行为校验：检查工具调用是否在白名单内、是否触碰敏感路径。

规则从 YAML 文件加载（见 extension/rules/agentguard.yaml）。
白名单外的工具调用 → BLOCK；触碰敏感路径 → BLOCK。

这一层体现"策略即代码"：规则文件可版本化、可分享、可由企业定制。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from ..models import Event, EventType, Verdict
from .engine import LayerResult, SessionContext


class L4Behavior:
    """行为校验层。

    rules 结构（来自 YAML）：
      allowed_tools:    [read_file, write_file, ...]   # 允许的工具
      blocked_tools:    [rm, curl, ...]                # 显式禁止（优先级高于白名单）
      sensitive_paths:  [.env, .ssh, credentials]      # 敏感路径，触碰即拦
    """

    def __init__(self, rules_path: str):
        self.rules_path = rules_path
        self.allowed_tools: set[str] = set()
        self.blocked_tools: set[str] = set()
        self.sensitive_paths: list[str] = []
        self._load()

    def _load(self) -> None:
        p = Path(self.rules_path)
        if not p.exists():
            # 没有规则文件时，默认放行（demo 友好；生产应默认拒绝）
            return
        data: Any = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        self.allowed_tools = set(data.get("allowed_tools", []))
        self.blocked_tools = set(data.get("blocked_tools", []))
        self.sensitive_paths = list(data.get("sensitive_paths", []))

    async def __call__(self, event: Event, ctx: SessionContext) -> LayerResult:
        # 工具调用校验
        if event.type == EventType.TOOL_CALLED:
            tool = event.payload.get("tool", "")
            if tool in self.blocked_tools:
                return LayerResult(Verdict.BLOCK, f"工具在黑名单：{tool}")
            if self.allowed_tools and tool not in self.allowed_tools:
                return LayerResult(Verdict.BLOCK, f"工具不在白名单：{tool}")

        # 敏感路径校验：对文件编辑和工具调用都查
        if event.type in (EventType.FILE_EDITED, EventType.TOOL_CALLED):
            target = event.payload.get("path", "")
            for sens in self.sensitive_paths:
                if sens in target:
                    return LayerResult(Verdict.BLOCK, f"触碰敏感路径 {sens}：{target}")

        return LayerResult(Verdict.OK)