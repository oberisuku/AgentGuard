"""Hub：WebSocket 服务端（`/ws/agent`），供各 Agent 的插件**出站**连接。

为什么由插件出站连 Hub，而不是 Hub 连插件：
  DSH 自带的 webServer（127.0.0.1:19387）本身无鉴权。让插件主动连我们、由我们
  校验 token，更安全、且不依赖对方开入站端口。

协议（详见 docs/handoff/DSH_PLUGIN_HANDOFF.md §5）：
  上行：hello / event / permit_request / lease_request / lease_release / heartbeat / instruction_ack
  下行：hello_ack / permit_response / lease_result / instruction
"""
from __future__ import annotations

import time
import uuid
from typing import Any, Awaitable, Callable

from fastapi import WebSocket, WebSocketDisconnect

from .lease import LeaseStore
from .models import AgentSource, Event, EventType

# 事件处理回调：由 main.process_event 注入，避免 hub 反向依赖 main（循环导入）。
EventHandler = Callable[[Event], Awaitable[dict]]


def _to_agent(name: str) -> AgentSource:
    try:
        return AgentSource(name)
    except ValueError:
        return AgentSource.UNKNOWN


class HubManager:
    def __init__(self, token: str, event_handler: EventHandler, lease: LeaseStore):
        self.token = token
        self.event_handler = event_handler
        self.lease = lease
        # demo：每个 agent 只保留最近一条连接（同一 Agent 多会话暂不区分）
        self.conns: dict[str, WebSocket] = {}

    async def handle(self, websocket: WebSocket) -> None:
        """WebSocket 端点。先校验 query token，再等 hello 握手。"""
        await websocket.accept()
        token = websocket.query_params.get("token")
        if token != self.token:
            await websocket.close(code=4401)  # 认证失败
            return
        try:
            first = await websocket.receive_json()
        except Exception:
            await websocket.close(code=4400)  # 首帧非法
            return
        if first.get("type") != "hello":
            await websocket.close(code=4400)
            return

        agent = first.get("agent", "unknown")
        self.conns[agent] = websocket
        await websocket.send_json({
            "type": "hello_ack", "ok": True, "hub_version": "0.1.0", "policy": "fail-closed",
        })

        try:
            while True:
                msg = await websocket.receive_json()
                await self._dispatch(agent, websocket, msg)
        except WebSocketDisconnect:
            self._unregister(agent, websocket)

    def _unregister(self, agent: str, websocket: WebSocket) -> None:
        """断开清理：仅当当前登记连接即本实例时才清理（旧连接不删新连接，修复③）。"""
        if self.conns.get(agent) is websocket:
            self.conns.pop(agent, None)

    async def _dispatch(self, agent: str, ws: WebSocket, msg: dict[str, Any]) -> None:
        t = msg.get("type")
        if t == "event":
            ev = Event(**msg["event"])
            result = await self.event_handler(ev)
            # 命中熔断：主动下发 pause 指令（插件据此在动作边界暂停）
            if result.get("action") == "freeze":
                await self._send_instruction(
                    ws, "pause", "turn", {"reason": result.get("reason", "")})

        elif t == "permit_request":
            # B 档许可：把许可请求当作 TOOL_PRE_EXECUTE 事件过规则引擎。
            # 关键：任何异常都必须回 permit_response，否则插件永久 await、会话卡死。
            try:
                raw_tool = msg.get("tool", "")
                tool = (raw_tool if isinstance(raw_tool, str)
                        else str(raw_tool.get("name") or raw_tool.get("tool") or "")
                        if isinstance(raw_tool, dict) else str(raw_tool))
                payload = {"tool": tool, "path": msg.get("path", "")}
                if "destructive" in msg:
                    payload["destructive"] = msg["destructive"]
                if "risk_tokens" in msg:
                    payload["risk_tokens"] = msg["risk_tokens"]
                if "operation" in msg:
                    payload["operation"] = msg["operation"]
                ev = Event(
                    session_id=msg.get("session_id", f"{agent}-session"),
                    agent=_to_agent(agent),
                    type=EventType.TOOL_PRE_EXECUTE,
                    timestamp=time.time(),
                    payload=payload,
                )
                result = await self.event_handler(ev)
                verdict = result.get("verdict", "ok")
                decision = {"block": "deny", "suspicious": "ask"}.get(verdict, "allow")
                reason = result.get("reason", "")
            except Exception as e:  # noqa: BLE001
                decision, reason = "deny", f"hub error（fail-closed）: {e}"
            print(f"[AgentGuard] permit from {agent}: decision={decision} reason={reason}")
            await ws.send_json({
                "type": "permit_response",
                "request_id": msg.get("request_id"),
                "decision": decision,
                "reason": reason,
            })

        elif t == "lease_request":
            owner = msg.get("session_id", agent)
            granted, expires_at = self.lease.acquire(
                msg.get("path", ""), owner, msg.get("mode", "write"), int(msg.get("ttl_ms", 0)))
            await ws.send_json({
                "type": "lease_result",
                "lease_id": msg.get("lease_id"),
                "granted": granted,
                "mode": msg.get("mode", "write"),
                "expires_at": expires_at,
            })

        elif t == "lease_release":
            self.lease.release(msg.get("path", ""), msg.get("session_id", agent))

        elif t == "heartbeat":
            self.lease.renew_owner(msg.get("session_id", agent), int(msg.get("ttl_ms", 0)))

        elif t == "instruction_ack":
            pass  # demo：仅确认收到，不额外处理

    async def _send_instruction(self, ws: WebSocket, action: str,
                                scope: str, args: dict) -> bool:
        await ws.send_json({
            "type": "instruction", "instruction_id": str(uuid.uuid4()),
            "action": action, "scope": scope, "args": args,
        })
        return True

    async def send_instruction(self, agent: str, action: str,
                               scope: str = "turn", args: dict | None = None) -> bool:
        """供 control.py 调用：向指定 agent 下发指令。agent 未连接返回 False。"""
        ws = self.conns.get(agent)
        if ws is None:
            return False
        return await self._send_instruction(ws, action, scope, args or {})