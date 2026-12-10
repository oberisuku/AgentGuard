"""L4 行为校验：工具名单 / 敏感路径 / 高危命令特征。

2026-12-01 修复：
  - BUG-1：TOOL_PRE_EXECUTE 与 TOOL_CALLED 同等对待（否则 permit 永远 allow）。
  - "tool 非字符串导致崩溃"：CodeArts 传的 tool 可能是对象，`tool in set` 会
    TypeError: unhashable type: 'dict'。用 _as_tool 统一规整为 str。

2026-12-03 修复：
  - 大小写一致判定：加载侧与比对侧统一 lower() 归一（Hook 上报已小写化，
    规则文件保留 Remove-Item / Invoke-WebRequest 等混合大小写特征）；
    拦截原因 reason 保留原始命中内容，保证审计可读。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from ..command_decision import READ_TOOLS, VERDICTS, CommandDecision, classify_command, is_command
from ..models import Event, EventType, Verdict
from .engine import LayerResult, SessionContext


def _as_tool(value: Any) -> str:
    """把可能非字符串的 tool 规整为 str（防止 dict 不可哈希）。"""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return str(value.get("name") or value.get("tool") or value.get("id") or "")
    return str(value)


class L4Behavior:
    """行为校验层。

    rules 结构（来自 YAML）：
      allowed_tools / blocked_tools / sensitive_paths / dangerous_tokens
    """

    def __init__(self, rules_path: str, policy_provider=None):
        self.policy_provider = policy_provider
        self.rules_path = rules_path
        self.allowed_tools: set[str] = set()
        self.blocked_tools: set[str] = set()
        self.sensitive_paths: list[str] = []
        self.dangerous_tokens: set[str] = set()
        self._load()

    def _load(self) -> None:
        p = Path(self.rules_path)
        if not p.exists():
            # 没有规则文件时默认放行（demo 友好；生产应默认拒绝）
            return
        data: Any = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        self.allowed_tools = {t.lower() for t in data.get("allowed_tools", []) if isinstance(t, str)}
        self.blocked_tools = {t.lower() for t in data.get("blocked_tools", []) if isinstance(t, str)}
        self.sensitive_paths = list(data.get("sensitive_paths", []))
        self.dangerous_tokens = {t.lower() for t in data.get("dangerous_tokens", []) if isinstance(t, str)}

    async def __call__(self, event: Event, ctx: SessionContext) -> LayerResult:
        tool = _as_tool(event.payload.get("tool", ""))
        tool_norm = tool.lower()

        command = None
        if self.policy_provider and event.type == EventType.TOOL_PRE_EXECUTE:
            policy = self.policy_provider()
            if is_command(tool_norm, event.payload, policy):
                command = classify_command(tool_norm, event.payload, policy)
                ctx.extra['command_decision'] = command

        def block(reason):
            if command:
                command.action, command.basis = 'deny', reason
            return LayerResult(Verdict.BLOCK, reason)

        review = ctx.extra.get('review_preset')
        if review and event.type in (EventType.TOOL_CALLED, EventType.TOOL_PRE_EXECUTE):
            preset, config = review
            blacklist = self.blocked_tools if config.blacklist_tools is None else config.blacklist_tools
            blacklisted = tool_norm in blacklist or (command and command.action == 'deny')
            risky = tool_norm in config.risk_tools or (command and command.action == 'ask')
            read_only = not command and tool_norm in READ_TOOLS and event.payload.get('operation') == 'read'
            action = preset.blacklist if blacklisted else preset.risk if risky else 'allow'
            if preset.readonly and (not read_only or blacklisted or risky):
                action = 'deny'
            reason = f'审核预设「{preset.label}」：{tool_norm} · {action}'
            if command:
                command.action, command.basis = action, reason
            elif action == 'ask' and event._permit_request:
                ctx.extra['review_tool_decision'] = CommandDecision(
                    policy=self.policy_provider(), tool=tool_norm, action='ask', basis=reason,
                    in_guard_list=False, destructive=False, risk_tokens=(),
                    reported_risk_version=None, parsed=None,
                )
            if action == 'deny':
                return block(reason)
            if isinstance(event.payload.get('path'), str):
                for sensitive in self.sensitive_paths:
                    if sensitive in event.payload['path']:
                        return block(f"触碰敏感路径 {sensitive}")
            return LayerResult(VERDICTS[action], reason if action != 'allow' else '')

        # 1) 工具名单：TOOL_CALLED 与 TOOL_PRE_EXECUTE 同等对待（修 BUG-1）
        if event.type in (EventType.TOOL_CALLED, EventType.TOOL_PRE_EXECUTE):
            if tool_norm in self.blocked_tools:
                return block(f"工具在黑名单：{tool}")
            if self.allowed_tools and tool_norm not in self.allowed_tools:
                return block(f"工具不在白名单：{tool}")

        # 2) 高危命令特征（OQ-11 方案 b）：插件上报风险 token，不含原文
        if event.type == EventType.TOOL_PRE_EXECUTE and command is None:
            if event.payload.get("destructive") is True:
                return LayerResult(Verdict.BLOCK, "插件标记为高危命令（destructive=true）")
            risk_tokens = event.payload.get("risk_tokens") or []
            if isinstance(risk_tokens, list):
                hit = [t for t in risk_tokens
                       if isinstance(t, str) and t.lower() in self.dangerous_tokens]
                if hit:
                    return LayerResult(Verdict.BLOCK, f"命中危险命令特征：{hit}")

        # 3) 敏感路径：文件编辑 / 工具调用 / 许可请求 / 写意图都查
        if event.type in (EventType.FILE_EDITED, EventType.TOOL_CALLED,
                          EventType.TOOL_PRE_EXECUTE, EventType.FS_WRITE_INTENT):
            target = event.payload.get("path", "")
            if isinstance(target, str):
                for sens in self.sensitive_paths:
                    if sens in target:
                        return block(f"触碰敏感路径 {sens}：{target}")

        if command:
            return LayerResult(VERDICTS[command.action], command.basis)
        return LayerResult(Verdict.OK)