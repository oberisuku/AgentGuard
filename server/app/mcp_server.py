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

from mcp.server.fastmcp import FastMCP

from .audit import AuditStore, redact_payload
from .config import settings

mcp = FastMCP("agentguard")
_store = AuditStore(settings.db_path)


@mcp.tool()
async def audit(session_id: str, limit: int = 50) -> str:
    """查询某会话的审计记录（对应 /audit 斜杠命令）。

    本地 stdio 进程按管理员处理（没有跨端凭证）；但默认仍脱敏：
    只给摘要与字段名，不返回消息正文。需要原文请走带凭证的管理端点。
    """
    rows = await _store.list_audit(session_id, limit)
    for row in rows:
        row["payload"] = redact_payload(row.get("payload") or "")
    return json.dumps(rows, ensure_ascii=False, indent=2)


@mcp.tool()
async def snapshots(session_id: str) -> str:
    """列出某会话的所有快照（对应 /rollback 选择快照）。"""
    rows = await _store.list_snapshots(session_id)
    return json.dumps(rows, ensure_ascii=False, indent=2)


@mcp.tool()
async def report(session_id: str) -> str:
    """生成某会话的安全报告（对应 /report）。

    汇总：事件数、判定分布、是否有篡改、建议。
    demo 版做最简汇总，后续可接 LLM 生成自然语言报告。
    """
    rows = await _store.list_audit(session_id, limit=10000)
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