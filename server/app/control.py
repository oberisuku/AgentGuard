"""控制路由：HTTP `POST /control` -> 经 Hub 向指定 Agent 下发控制指令。

CodeArts 侧后续会通过 MCP 工具 `coordinate(agent, action, ...)` 调用这里，
实现"CodeArts 协调 DSH"（如 pause / resume / approve）。

注意：能远程控制其他 Agent 本身是敏感能力，demo 用统一 token 鉴权；
生产需最小权限 + 操作人确认 + 审计。
"""
from __future__ import annotations

from fastapi import APIRouter, Header, HTTPException

from .config import settings
from .models import ControlRequest


def build_router(hub) -> APIRouter:
    router = APIRouter()

    @router.post("/control")
    async def control(req: ControlRequest, x_agentguard_token: str | None = Header(None)):
        if x_agentguard_token != settings.auth_token:
            raise HTTPException(status_code=401, detail="unauthorized")
        ok = await hub.send_instruction(req.agent.value, req.action, req.scope, req.args)
        if not ok:
            raise HTTPException(status_code=404, detail=f"agent '{req.agent.value}' 未连接")
        return {"ok": True, "agent": req.agent.value, "action": req.action}

    return router