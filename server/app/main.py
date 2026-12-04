"""FastAPI 主入口：REST + WebSocket Hub + 服务端核心处理流程。

数据流：
  Hook / DSH 插件 ──WS /ws/agent──▶ Hub ──▶ process_event ──▶ 规则引擎(L1→L2→L4)
  旁路采集器     ──HTTP /events──▶                      ──▶ 审计库 + 熔断指令

端点：
  POST /events                 事件接收（REST，旁路采集器/调试用）
  WS   /ws/agent               插件出站连接（事件/许可/租约/心跳）
  POST /control                向指定 Agent 下发控制指令（CodeArts coordinate 用）
  GET  /audit/{session_id}     查审计
  GET  /snapshots/{session_id} 列快照
  POST /rollback               标记可信快照（文件恢复用 CodeArts Checkpoint）
  GET  /verify/{session_id}    重放审计、重算 Merkle 根、检测历史篡改
  GET  /health                 健康检查

启动：
  uvicorn app.main:app --host 0.0.0.0 --port 8080 --reload
"""
from __future__ import annotations

import json
import time
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel

from .audit import AuditStore
from .config import settings
from .control import build_router
from .hub import HubManager
from .lease import LeaseStore
from .merkle import MerkleTree
from .models import (AgentSource, AuditRecord, Event, EventType, Message,
                     PermissionLevel, RollbackRequest, Task, Verdict)
from .permission import PermissionService
from .rules import L1Structure, L2Hash, L4Behavior, L5TaskPermission, RuleEngine
from .rules.engine import SessionContext


# ---- 任务/权限 REST 请求体（创新点一） ----
class PermissionBody(BaseModel):
    path: str
    level: PermissionLevel


class BindBody(BaseModel):
    task_id: str


class AuthorizeBody(BaseModel):
    path: str
    session_id: str | None = None
    operation: str = "write"
    source: Literal["user", "agent_suggestion"]
    reason: str = ""


class ConfirmBody(BaseModel):
    action: Literal["confirm", "reject"]
    confirmed_by: str = ""

# ---- 全局单例 ----
store = AuditStore(settings.db_path)
permission_service = PermissionService(store)
engine = RuleEngine(layers=[
    L1Structure(),
    L2Hash(),
    L4Behavior(rules_path=f"{settings.rules_dir}/agentguard.yaml"),
    L5TaskPermission(permission_service),
])
# 每会话运行时上下文（demo 内存；生产应落 Redis/DB）
sessions: dict[str, SessionContext] = {}
lease_store = LeaseStore()


def _get_ctx(session_id: str) -> SessionContext:
    if session_id not in sessions:
        sessions[session_id] = SessionContext(session_id=session_id, merkle_tree=MerkleTree())
    return sessions[session_id]


async def ensure_ctx(session_id: str) -> SessionContext:
    """首次遇到会话时，从持久化库重放已放行（admitted=1）消息重建 Merkle 树（修复④）。

    必须在 insert_event 之前调用，避免当前事件被重放重复追加。
    """
    if session_id not in sessions:
        tree = MerkleTree()
        for row in await store.list_admitted_messages(session_id):
            try:
                payload = json.loads(row["payload"])
                tree.add(Message(**payload["message"]))
            except Exception:
                continue
        sessions[session_id] = SessionContext(session_id=session_id, merkle_tree=tree)
    return sessions[session_id]


def _check_auth(x_agentguard_token: str | None) -> None:
    if x_agentguard_token != settings.auth_token:
        raise HTTPException(status_code=401, detail="unauthorized")


async def process_event(ev: Event) -> dict:
    """核心处理：恢复上下文 -> 存事件 -> 规则评估 -> 判定后追加 -> 存审计 -> 存快照。

    被 REST /events 和 Hub(WS) 共用。返回 {"verdict","reason","action"}。

    判定与副作用分离（修复②）：仅最终 verdict 非 BLOCK 的 message_added 才追加
    Merkle 叶子并标记 admitted；被拒消息不进树、不生成快照。
    """
    await ensure_ctx(ev.session_id)
    event_id = await store.insert_event(ev)
    ctx = _get_ctx(ev.session_id)
    # 缺陷 5：每次事件裁决前重置权限裁决槽位，避免「被 L4 阻断的文件事件（L5 短路未运行）
    # 」串用上一文件事件残留的授权依据。
    ctx.extra["permission_decision"] = None

    verdict, reasons = await engine.evaluate(ev, ctx)
    reason_text = "; ".join(reasons)

    # 追加叶子 + 标记 admitted（仅放行消息）
    admitted = False
    if ev.type == EventType.MESSAGE_ADDED and verdict != Verdict.BLOCK:
        ctx.merkle_tree.add(Message(**ev.payload["message"]))
        await store.mark_admitted(event_id)
        admitted = True

    current_root = ctx.merkle_tree.root_hash() if ctx.merkle_tree else None

    # 仅文件类事件读取任务权限溯源字段（双保险：非文件事件强制为空，避免跨事件残留）
    if ev.type in L5TaskPermission.FILE_TYPES:
        perm = ctx.extra.get("permission_decision")
        task_id = perm.task_id if perm else None
        permission_basis = perm.basis if perm else None
        authorization_source = perm.authorization_source if perm else None
    else:
        task_id = permission_basis = authorization_source = None
    await store.insert_audit(AuditRecord(
        session_id=ev.session_id, agent=ev.agent, type=ev.type,
        timestamp=ev.timestamp, verdict=verdict, reason=reason_text,
        payload=ev.payload, merkle_root=current_root,
        task_id=task_id,
        permission_basis=permission_basis,
        authorization_source=authorization_source,
    ))

    # 仅在放行消息追加后存快照（demo 简化；生产应降频）
    if admitted:
        await store.save_snapshot(
            ev.session_id, current_root or "",
            json.dumps(ctx.merkle_tree.to_dict(), ensure_ascii=False),
        )

    action = "freeze" if verdict == Verdict.BLOCK else "continue"
    return {"verdict": verdict.value, "reason": reason_text, "action": action}


# Hub 需要 process_event，但 main 又要用 hub；这里先建 hub 再注册路由。
hub = HubManager(token=settings.auth_token, event_handler=process_event, lease=lease_store)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await store.init()
    yield


app = FastAPI(title="AgentGuard", lifespan=lifespan)
app.add_api_websocket_route("/ws/agent", hub.handle)
app.include_router(build_router(hub))


@app.post("/events")
async def receive_event(ev: Event, x_agentguard_token: str | None = Header(None)):
    """REST 事件入口（旁路采集器/调试）。"""
    _check_auth(x_agentguard_token)
    return await process_event(ev)


@app.get("/audit/{session_id}")
async def get_audit(session_id: str, limit: int = 100):
    return await store.list_audit(session_id, limit)


@app.get("/snapshots/{session_id}")
async def get_snapshots(session_id: str):
    return await store.list_snapshots(session_id)


@app.post("/rollback")
async def rollback(req: RollbackRequest, x_agentguard_token: str | None = Header(None)):
    """标记可信快照。真正的文件恢复由 CodeArts Checkpoint 完成。

    demo 简化：只记录可信点（baseline），不破坏已存事件（避免 verify 不一致）。
    """
    _check_auth(x_agentguard_token)
    snap = await store.get_snapshot(req.snapshot_id)
    if not snap or snap["session_id"] != req.session_id:
        raise HTTPException(status_code=404, detail="snapshot not found")
    await store.set_baseline(req.session_id, snap["root_hash"])
    return {"ok": True, "trusted_snapshot_id": req.snapshot_id,
            "root_hash": snap["root_hash"],
            "note": "文件恢复请用 CodeArts Checkpoint；服务端已标记可信点"}


@app.get("/verify/{session_id}")
async def verify(session_id: str):
    """完整性校验：从审计库重放所有「已放行」message_added，重算 Merkle 根，与存证比对。

    - 无篡改：recomputed_root == recorded_root。
    - 历史被改写：不一致（即检测到篡改）。
    recorded_root 取该会话最新一条审计记录的 merkle_root。
    仅重放 admitted=1 的消息（被拒消息不进树，与记录根同源）。
    """
    events = await store.list_admitted_messages(session_id)
    tree = MerkleTree()
    for e in events:
        try:
            payload = json.loads(e["payload"])
            tree.add(Message(**payload["message"]))
        except Exception:
            continue
    recomputed = tree.root_hash()

    recent = await store.list_audit(session_id, limit=1)
    recorded = recent[0]["merkle_root"] if recent else None
    ok = (recomputed == recorded)
    return {
        "session_id": session_id,
        "ok": ok,
        "recomputed_root": recomputed,
        "recorded_root": recorded,
        "verdict": "正常" if ok else "检测到篡改",
    }


# ---- 任务绑定权限 REST（创新点一） ----

@app.post("/tasks")
async def create_task(req: Task, x_agentguard_token: str | None = Header(None)):
    """创建任务。task_id 重复 -> 409；缺字段 -> 422（Pydantic）；鉴权 -> 401。"""
    _check_auth(x_agentguard_token)
    if await store.get_task(req.task_id):
        raise HTTPException(status_code=409, detail="task already exists")
    await store.insert_task(req.task_id, req.goal, req.work_dir)
    return {"ok": True, "task_id": req.task_id}


@app.get("/tasks/{task_id}")
async def get_task(task_id: str, x_agentguard_token: str | None = Header(None)):
    """查询任务。不存在 -> 404。"""
    _check_auth(x_agentguard_token)
    task = await store.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="task not found")
    return task


@app.post("/tasks/{task_id}/permissions")
async def add_permission(task_id: str, req: PermissionBody,
                         x_agentguard_token: str | None = Header(None)):
    """配置路径权限。任务不存在 -> 404；非法 level -> 422；鉴权 -> 401。"""
    _check_auth(x_agentguard_token)
    if not await store.get_task(task_id):
        raise HTTPException(status_code=404, detail="task not found")
    await store.insert_permission(task_id, req.path, req.level.value)
    return {"ok": True, "task_id": task_id, "path": req.path, "level": req.level.value}


@app.post("/sessions/{session_id}/bind")
async def bind_session(session_id: str, req: BindBody,
                       x_agentguard_token: str | None = Header(None)):
    """绑定会话到任务（upsert 覆盖旧绑定）。任务不存在 -> 404；鉴权 -> 401。"""
    _check_auth(x_agentguard_token)
    if not await store.get_task(req.task_id):
        raise HTTPException(status_code=404, detail="task not found")
    await store.bind_session(session_id, req.task_id)
    return {"ok": True, "session_id": session_id, "task_id": req.task_id}


@app.post("/tasks/{task_id}/authorize")
async def authorize(task_id: str, req: AuthorizeBody,
                    x_agentguard_token: str | None = Header(None)):
    """追加授权。任务不存在 -> 404；source 非法 -> 422；鉴权 -> 401。"""
    _check_auth(x_agentguard_token)
    if not await store.get_task(task_id):
        raise HTTPException(status_code=404, detail="task not found")
    auth_id = await store.insert_authorization(
        task_id, req.path, req.session_id, req.operation, req.source, req.reason)
    return {"ok": True, "task_id": task_id, "path": req.path, "source": req.source,
            "auth_id": auth_id}


@app.post("/tasks/{task_id}/authorizations/{auth_id}/confirm")
async def confirm_authorization(task_id: str, auth_id: int, req: ConfirmBody,
                                x_agentguard_token: str | None = Header(None)):
    """人工确认/拒绝授权。确认缺 confirmed_by -> 422；不存在/跨任务 -> 404；鉴权 -> 401。"""
    _check_auth(x_agentguard_token)
    auth = await store.get_authorization(auth_id)
    if auth is None or auth["task_id"] != task_id:
        raise HTTPException(status_code=404, detail="authorization not found")
    if req.action == "confirm":
        if not req.confirmed_by:
            raise HTTPException(status_code=422, detail="confirmed_by is required")
        await store.confirm_authorization(auth_id, req.confirmed_by)
    else:
        await store.reject_authorization(auth_id)
    return {"ok": True, "auth_id": auth_id, "action": req.action}


@app.get("/health")
async def health():
    return {"status": "ok", "time": time.time()}