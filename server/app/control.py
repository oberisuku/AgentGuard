"""控制路由：HTTP `POST /control` -> 经 Hub 向指定 Agent 下发控制指令。

为什么需要状态记录（F-011）：
- 旧实现只知道“帧写出去了”，不知道对端是否执行；查询永远拿不到结果。
- 现在把每条指令落成 accepted → sent → executed / failed / timeout，
  回执由 `instruction_ack` 更新，查询可追溯。

M4：能力声明是契约。`pause/resume` 只有在对方 hello 里明确声明
`capabilities.control=true` 时才发送；否则 409，且**不落 accepted、不发帧**。
"""
from __future__ import annotations

import time
import uuid

from fastapi import APIRouter, Header, HTTPException

from .auth import resolve_principal
from .config import settings
from .models import ControlRequest

# 仅对“需要真实执行能力”的动作做能力门控；
# deny/approve/inject 是否同样受控待 D-5 裁决。
CONTROL_ACTIONS = {"pause", "resume"}


def _require_admin(token: str | None):
    principal = resolve_principal(token)
    if principal is None:
        raise HTTPException(status_code=401, detail="unauthorized")
    if "admin" not in principal.roles:
        raise HTTPException(status_code=403, detail="E_AUTH_FORBIDDEN")
    return principal


def build_router(hub, store, *, get_hub=None, get_store=None) -> APIRouter:
    router = APIRouter()
    hub_for_request = get_hub or (lambda: hub)
    store_for_request = get_store or (lambda: store)

    @router.post("/control")
    async def control(req: ControlRequest,
                      x_agentguard_token: str | None = Header(None)):
        principal = _require_admin(x_agentguard_token)
        hub = hub_for_request()
        store = store_for_request()
        if req.action.strip().lower().startswith("rollback"):
            raise HTTPException(400, "E_ROLLBACK_NO_TRIGGER")
        agent = req.agent.value
        caps = hub.capabilities(agent)

        # M4：未声明能力 → 409，不落 accepted、不发帧，避免“假发送”。
        if req.action in CONTROL_ACTIONS and caps.get("control") is not True:
            await store.insert_admin_audit(
                principal.subject, "control", f"{agent}:{req.action}",
                result="unsupported", error_code="E_CAPABILITY_UNSUPPORTED")
            raise HTTPException(status_code=409,
                                detail="E_CAPABILITY_UNSUPPORTED")

        # 未连接：同样不落 accepted，避免留下永远等不到回执的幽灵。
        if not hub.is_connected(agent):
            await store.insert_admin_audit(
                principal.subject, "control", f"{agent}:{req.action}",
                result="not_connected", error_code="404")
            raise HTTPException(status_code=404,
                                detail=f"agent '{agent}' 未连接")

        instruction_id = uuid.uuid4().hex
        if settings.control_state:
            await store.insert_instruction(
                instruction_id, agent, req.action, req.scope, req.args,
                principal=principal.subject)

        ok = await hub.send_instruction(
            agent, req.action, req.scope, req.args, instruction_id)
        if not ok:
            if settings.control_state:
                await store.finalize_instruction(
                    instruction_id, "failed", reason="send failed",
                    error_code="E_SEND_FAILED")
            await store.insert_admin_audit(
                principal.subject, "control", f"{agent}:{req.action}",
                result="failed", error_code="E_SEND_FAILED")
            raise HTTPException(status_code=502, detail="E_SEND_FAILED")

        if settings.control_state:
            await store.mark_instruction_sent(instruction_id)
        await store.insert_admin_audit(
            principal.subject, "control", f"{agent}:{req.action}",
            result="ok")
        return {
            "ok": True, "agent": agent, "action": req.action,
            "instruction_id": instruction_id, "state": "sent",
        }

    @router.get("/control/{instruction_id}")
    async def get_control(instruction_id: str,
                          x_agentguard_token: str | None = Header(None)):
        _require_admin(x_agentguard_token)
        store = store_for_request()
        row = await store.get_instruction(instruction_id)
        if row is None:
            raise HTTPException(status_code=404, detail="instruction not found")

        # 惰性超时：查询仍停留 accepted/sent 且早于阈值 → 直接收口 timeout。
        if row["state"] in ("accepted", "sent"):
            cutoff = time.time() - settings.control_ack_timeout_ms / 1000
            if row["created_at"] < cutoff:
                outcome = await store.finalize_instruction(
                    instruction_id, "timeout", reason="ack timeout",
                    error_code="E_CONTROL_TIMEOUT")
                if outcome == "updated":
                    row = await store.get_instruction(instruction_id)

        return {
            "instruction_id": instruction_id,
            "agent": row["agent"],
            "action": row["action"],
            "state": row["state"],
            "reason": row["reason"],
            "error_code": row["error_code"],
            "late_ack": row["late_ack"],
            "created_at": row["created_at"],
            "finalized_at": row["finalized_at"],
        }

    return router
