"""MCP server：把服务端能力包装成 MCP 工具，供 CodeArts（及其他 MCP 客户端）调用。

什么是 MCP server（一句话）：
  按 MCP 协议暴露一组"工具"（tools），AI Agent 连上来后可以像调用函数一样
  调这些工具。我们暴露的工具对应 Skill 里的斜杠命令：查审计、回滚、出报告。

运行方式：
  这个文件用官方 mcp SDK 的 FastMCP，走 stdio 传输（CodeArts 本地连）。
  与 main.py 的 FastAPI 共享同一个 AuditStore 实例。
  demo 阶段先独立跑；后续可改成 SSE 与 FastAPI 同端口。

启动：
  python -m app.mcp_server
"""
from __future__ import annotations

import asyncio
import json
import os
from typing import Literal
from urllib.parse import quote

from mcp.server.fastmcp import FastMCP

from .audit import AuditStore, redact_payload
from .config import settings
from .mcp_approvals import ApprovalBridge, ApprovalBridgeError

mcp = FastMCP("agentguard")
_store = AuditStore(settings.db_path)
_approvals = ApprovalBridge(
    base_url=os.getenv('AGENTGUARD_MCP_HUB_URL', 'http://127.0.0.1:8080'),
    read_token=os.getenv('AGENTGUARD_MCP_TOKEN', ''),
    admin_token=os.getenv('AGENTGUARD_MCP_ADMIN_TOKEN', ''),
    allow_writes=os.getenv('AGENTGUARD_MCP_ALLOW_APPROVALS', '0') == '1',
    member_id=os.getenv('AGENTGUARD_MCP_MEMBER_ID', ''),
)


@mcp.tool()
async def list_pending(session_id: str | None = None, task_id: str | None = None,
                       limit: int = 50, cursor: int | None = None) -> str:
    """查看当前配置凭证可见的待审批项；不返回正文或真实文件目标。"""
    return json.dumps(await _approvals.pending(session_id, task_id, limit, cursor), ensure_ascii=False)


async def operator_decision(approval_id, action, scope='once', reason=''):
    try:
        result = await _approvals.decide(approval_id, action, scope=scope, reason=reason)
    except ApprovalBridgeError as exc:
        await _store.insert_admin_audit(None, 'mcp_approval_rejected', str(approval_id),
                                        result='denied', error_code=str(exc))
        raise
    return json.dumps(result, ensure_ascii=False)


async def approve(approval_id: int | str, scope: Literal['once', 'session', 'task', 'long'] = 'once', reason: str = '') -> str:
    """受信操作员批准已有申请。仅限管理员显式开启的独立 MCP 进程，执行 Agent 不得使用。"""
    return await operator_decision(approval_id, 'approve', scope, reason)


async def deny(approval_id: int | str, reason: str = '') -> str:
    """受信操作员拒绝已有申请；与 Web/CLI 共用状态，重复处理不会再次生效。"""
    return await operator_decision(approval_id, 'reject', reason=reason)


if _approvals.allow_writes:
    mcp.tool()(approve)
    mcp.tool()(deny)


@mcp.tool()
async def audit(session_id: str, limit: int = 50) -> str:
    """查询某会话的审计记录（对应 /audit 斜杠命令）。

    本地 stdio 进程按管理员处理（没有跨端凭证）；但默认仍脱敏：
    只给摘要与字段名，不返回消息正文。需要原文请走带凭证的管理端点。
    """
    if not 1 <= limit <= 10000:
        raise ValueError('E_MCP_INVALID')
    rows = (await _approvals.request('GET', '/audit/' + quote(session_id, safe=''), params={'limit': limit})
            if _approvals.read_token else await _store.list_audit(session_id, limit))
    for row in rows:
        row["payload"] = redact_payload(row.get("payload") or "")
    return json.dumps(rows, ensure_ascii=False, indent=2)


@mcp.tool()
async def snapshots(session_id: str) -> str:
    """列出某会话的所有快照（对应 /rollback 选择快照）。"""
    rows = (await _approvals.request('GET', '/snapshots/' + quote(session_id, safe=''))
            if _approvals.read_token else await _store.list_snapshots(session_id))
    return json.dumps(rows, ensure_ascii=False, indent=2)


@mcp.tool()
async def report(session_id: str) -> str:
    """生成某会话的安全报告（对应 /report）。

    汇总：事件数、判定分布、是否有篡改、建议。
    demo 版做最简汇总，后续可接 LLM 生成自然语言报告。
    """
    rows = (await _approvals.request('GET', '/audit/' + quote(session_id, safe=''), params={'limit': 10000})
            if _approvals.read_token else await _store.list_audit(session_id, limit=10000))
    blocks = sum(1 for r in rows if r["verdict"] == "block")
    suspicious = sum(1 for r in rows if r["verdict"] == "suspicious")
    summary = {
        "session_id": session_id,
        "total_events": len(rows),
        "blocked": blocks,
        "suspicious": suspicious,
        "verdict": "有熔断" if blocks else ("有告警" if suspicious else "正常"),
    }
    return json.dumps(summary, ensure_ascii=False, indent=2)


async def main() -> None:
    """MCP server 入口。"""
    await _store.init()
    # FastMCP.run 自带事件循环，stdio 传输
    await mcp.run_stdio_async()


if __name__ == "__main__":
    asyncio.run(main())
