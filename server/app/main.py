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

import hashlib
import json
import sys
import time
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import FastAPI, Header, HTTPException, Response
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel
from starlette.requests import Request

from . import interaction
from .audit import AuditStore, MessageIdConflict, redact_payload
from .auth import Principal, require_role, resolve_principal
from .config import settings
from .control import build_router
from .hub import HubManager
from .integrity import reconcile_all, reconcile_session
from .lease import LeaseStore
from .merkle import MerkleTree
from .models import (AgentSource, AuditRecord, Event, EventType, Message,
                     PermissionLevel, RollbackRequest, Task, Verdict)
from .pathutil import PathContext, PathError, canonicalize, resolve_path_context
from .permission import PermissionService
from .rules import L1Structure, L2Hash, L4Behavior, L5TaskPermission, RuleEngine
from .rules.engine import SessionContext
from .tx import StoreBusyError, WriteCoordinator


# ---- 任务/权限 REST 请求体（创新点一） ----
class PermissionBody(BaseModel):
    path: str
    level: PermissionLevel
    # F-002/M1a：路径规则登记时的 OS 与工作区根（可选，但新任务建议显式提供）
    client_os: str | None = None
    workspace_root: str | None = None


class BindBody(BaseModel):
    task_id: str
    client_os: str | None = None
    workspace_root: str | None = None
    host: str | None = None


class AuthorizeBody(BaseModel):
    path: str
    session_id: str | None = None
    operation: str = "write"
    source: Literal["user", "agent_suggestion"]
    reason: str = ""
    # 授权写入即按该上下文计算 path_canonical，重放时与原始写法无关（F-009）。
    client_os: str | None = None
    workspace_root: str | None = None


class ConfirmBody(BaseModel):
    action: Literal["confirm", "reject"]
    confirmed_by: str = ""
    one_time: bool = False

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


def _check_auth(x_agentguard_token: str | None,
                roles: tuple[str, ...] = ("admin",)) -> Principal:
    """认证 + 角色门控。

    F-003：`single` 模式下旧 token 同时具备 admin/exec，既有部署不改即可用；
    `split` 模式下执行凭证不能调用 `/tasks*`、`/confirm`、`/control` 等管理端点。
    """
    principal = resolve_principal(x_agentguard_token)
    if principal is None:
        raise HTTPException(status_code=401, detail="unauthorized")
    if not require_role(principal, roles):
        raise HTTPException(status_code=403, detail="E_AUTH_FORBIDDEN")
    return principal


def _check_approval(x_agentguard_approval: str | None) -> Principal:
    """审批主体：独立审批凭证（settings.approval_key）或具备 admin 角色的凭证。

    执行/管理/审批分离时，只有审批凭证（或 admin）可访问 /approvals 完整视图。
    """
    principal = resolve_principal(x_agentguard_approval)
    if principal is not None and "admin" in principal.roles:
        return principal
    key = settings.approval_key
    if key and x_agentguard_approval == key:
        return Principal(subject="approver", roles=frozenset({"admin", "reader"}),
                         auth_mode="approval")
    raise HTTPException(status_code=401, detail="approval unauthorized")


def _redact_payload(payload_text: str) -> str:
    """向后兼容包装：实现移至 audit.redact_payload，供 FastAPI 与 MCP 共用。"""
    return redact_payload(payload_text)


async def _check_session_scope(principal: Principal, session_id: str) -> None:
    """会话作用域：admin 全量；exec/reader 只能读自己绑定的会话（F-006）。"""
    if "admin" in principal.roles:
        return
    binding = await store.get_binding(session_id)
    if binding is None:
        raise HTTPException(status_code=403, detail="E_SESSION_SCOPE")
    owner = binding.get("principal")
    # 旧绑定没有 principal 时不阻断（兼容存量），有则必须一致。
    if owner and owner != principal.subject:
        raise HTTPException(status_code=403, detail="E_SESSION_SCOPE")


# F-010：每会话一把锁；同一会话事件串行，不同会话之间并行。
write_coordinator = WriteCoordinator()


async def _may_invalidate_session(session_id: str, principal: Principal | None) -> bool:
    """收权前校验归属：内部调用/管理员可失效；执行凭证仅限自身绑定的会话。"""
    if principal is None or "admin" in principal.roles:
        return True
    binding = await store.get_binding(session_id)
    return bool(binding and binding.get("principal") == principal.subject)


async def process_event(ev: Event, principal: Principal | None = None) -> dict:
    """核心处理：会话串行 + 单事务写入（F-010）。

    锁顺序固定：session_lock → SQLite 单一写者（BEGIN IMMEDIATE）。
    事务内不做网络/审批等待；任一步失败整体回滚，不写半条审计。
    """
    if ev.type == EventType.SESSION_END:
        # 会话结束：仅使 grant_scope=session 的授权失效；task/long_term 保持有效（T02）。
        # 短暂断线不发送 SESSION_END，不在此失效；同 session_id 重绑不会继承已失效会话授权。
        # 归属校验：非归属执行凭证伪造 SESSION_END 不得失效他人会话授权（拒绝记账）。
        if await _may_invalidate_session(ev.session_id, principal):
            count = await store.invalidate_session_authorizations(ev.session_id)
            if count:
                await store.insert_admin_audit(
                    "system", "session_authorizations_invalidated", ev.session_id,
                    result=f"count:{count}")
        else:
            await store.insert_admin_audit(
                principal.subject if principal else "system",
                "session_invalidation_denied", ev.session_id, result="not_owner")
    async with write_coordinator.lock(
            ev.session_id, settings.session_lock_timeout_ms):
        return await _process_event_locked(ev)


async def _process_event_locked(ev: Event) -> dict:
    # F-004：先与已确认存证核对；tampered 状态不允许新事件“洗白”。
    head = await reconcile_session(store, ev.session_id)
    if head.get("state") == "tampered" and settings.integrity_strict:
        await store.insert_audit(AuditRecord(
            session_id=ev.session_id, agent=ev.agent, type=ev.type,
            timestamp=ev.timestamp, verdict=Verdict.BLOCK,
            reason="完整性状态异常（tampered），拒绝续接",
            payload=ev.payload, merkle_root=head.get("root_hash"),
            error_code="E_INTEGRITY_TAMPERED",
            head_stage=head.get("head_stage"),
            head_version=head.get("head_version"),
            message_seq=head.get("message_seq"),
            recorded_root_source="session_head",
        ))
        return {"verdict": "block",
                "reason": "完整性状态异常，拒绝续接",
                "action": "freeze"}

    await ensure_ctx(ev.session_id)
    ctx = _get_ctx(ev.session_id)
    # 缺陷 5：每次事件裁决前重置权限裁决槽位，避免串用上一文件事件的授权依据。
    ctx.extra["permission_decision"] = None

    verdict, reasons = await engine.evaluate(ev, ctx)

    # F-007 序号缺口：客户端上报 sequence 时，必须与 head.message_seq+1 对齐；
    # 不连续只记可疑（E_SEQ_GAP），不阻断，避免网络乱序被误熔断。
    seq_raw = ev.payload.get("sequence")
    if ev.type == EventType.MESSAGE_ADDED and seq_raw is not None:
        expected = int(head.get("message_seq") or 0) + 1
        try:
            seq_value = int(seq_raw)
        except (TypeError, ValueError):
            seq_value = None
        if seq_value != expected:
            reasons.append(f"E_SEQ_GAP：期望 {expected}，收到 {seq_raw}")
            if verdict == Verdict.OK:
                verdict = Verdict.SUSPICIOUS
    reason_text = "; ".join(reasons)

    # 判定与副作用分离（修复②）：仅最终 verdict 非 BLOCK 的 message_added 进树。
    admitted = False
    if ev.type == EventType.MESSAGE_ADDED and verdict != Verdict.BLOCK:
        ctx.merkle_tree.add(Message(**ev.payload["message"]))
        admitted = True

    current_root = ctx.merkle_tree.root_hash() if ctx.merkle_tree else None

    # 仅文件类事件读取任务权限溯源字段（双保险：非文件事件强制为空）。
    if ev.type in L5TaskPermission.FILE_TYPES:
        perm = ctx.extra.get("permission_decision")
        task_id = perm.task_id if perm else None
        permission_basis = perm.basis if perm else None
        authorization_source = perm.authorization_source if perm else None
    else:
        perm = None
        task_id = permission_basis = authorization_source = None

    audit_rec = AuditRecord(
        session_id=ev.session_id, agent=ev.agent, type=ev.type,
        timestamp=ev.timestamp, verdict=verdict, reason=reason_text,
        payload=ev.payload, merkle_root=current_root,
        task_id=task_id,
        permission_basis=permission_basis,
        authorization_source=authorization_source,
        recorded_root_source="session_head",
    )
    tree_json = (
        json.dumps(ctx.merkle_tree.to_dict(), ensure_ascii=False)
        if admitted and ctx.merkle_tree else None
    )
    try:
        options = {}
        if ev._permit_request and verdict == Verdict.OK and perm and perm.one_time_authorization_id:
            options["one_time_authorization_id"] = perm.one_time_authorization_id
        _event_id, deduped = await store.apply_event(
            ev, verdict, admitted, audit_rec, tree_json, **options)
    except Exception:
        # 内存树可能已追加；丢弃后由下次重放重建，避免与库不一致。
        sessions.pop(ev.session_id, None)
        raise

    if deduped:
        # 幂等：库里已有同 id 同内容，本次不再追加；内存树也回退到重放状态。
        sessions.pop(ev.session_id, None)
        return {"verdict": "ok", "reason": "deduped",
                "action": "continue", "deduped": True}

    action = "freeze" if verdict == Verdict.BLOCK else "continue"
    return {"verdict": verdict.value, "reason": reason_text, "action": action}


# Hub 需要 process_event，但 main 又要用 hub；这里先建 hub 再注册路由。
hub = HubManager(token=settings.auth_token, event_handler=process_event,
                 lease=lease_store, principal_resolver=resolve_principal,
                 instruction_store=store)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await store.init()
    # T19：权限交互（审批/被拒/权限视图）所需的附加表随启动幂等创建。
    import aiosqlite
    async with aiosqlite.connect(store.db_path) as _interaction_db:
        await _interaction_db.executescript(interaction.SCHEMA)
        await _interaction_db.commit()
    # F-004：启动先核对所有会话；篡改/超时保持异常，不能因重启而“洗白”。
    await reconcile_all(store)
    # F-011：启动清扫超时未回执的指令，避免“永远停在 sent”。
    await store.expire_instructions(settings.control_ack_timeout_ms)
    yield


app = FastAPI(title="AgentGuard", lifespan=lifespan)


@app.exception_handler(RequestValidationError)
async def _event_validation_handler(request: Request,
                                    exc: RequestValidationError):
    """F-015：/events 的缺字段/类型错误也留一笔拒绝审计。

    不改变 422 响应体（继续用 FastAPI 默认处理器），只在进入端点前补留痕。
    """
    if request.url.path == "/events":
        await store.insert_admin_audit(
            None, "event_rejected", "events",
            result="invalid", error_code="E_EVENT_MISSING_FIELD")
    return await request_validation_exception_handler(request, exc)


app.add_api_websocket_route("/ws/agent", hub.handle)
app.include_router(build_router(hub, store))
# T19：挂载权限交互路由（/console、/approvals、/denied、/session-permissions、
# /command-records、/denied/{id}/resolve 等）；侧边栏与本地 Web 复用同一 REST，
# 审批走既有授权状态机，先到者为准。
app.include_router(interaction.build_router(sys.modules[__name__]))


@app.post("/events")
async def receive_event(ev: Event, x_agentguard_token: str | None = Header(None)):
    """REST 事件入口（旁路采集器/调试）。执行面与管理员均可上报事件。"""
    principal = _check_auth(x_agentguard_token, roles=("exec", "admin"))
    try:
        return await process_event(ev, principal)
    except MessageIdConflict as exc:
        raise HTTPException(status_code=409, detail="E_MESSAGE_ID_CONFLICT") from exc
    except StoreBusyError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/audit/{session_id}")
async def get_audit(session_id: str, limit: int = 100,
                    include_payload: bool = False,
                    x_agentguard_token: str | None = Header(None)):
    """审计查询：认证 + 会话作用域 + 默认脱敏（F-006）。"""
    principal = _check_auth(x_agentguard_token, roles=("admin", "exec", "reader"))
    await _check_session_scope(principal, session_id)
    rows = await store.list_audit(session_id, limit)

    if include_payload:
        if "admin" not in principal.roles:
            raise HTTPException(status_code=403, detail="E_PAYLOAD_FORBIDDEN")
        # 敏感读取必须留痕（只增）。
        await store.insert_admin_audit(
            principal.subject, "read_sensitive", session_id,
            result="ok", error_code=None)
        return rows

    if settings.redact_payload:
        for row in rows:
            row["payload"] = _redact_payload(row.get("payload") or "")
    return rows


@app.get("/snapshots/{session_id}")
async def get_snapshots(session_id: str,
                        x_agentguard_token: str | None = Header(None)):
    """快照列表：认证 + 会话作用域；默认不返回 tree_json（F-006）。"""
    principal = _check_auth(x_agentguard_token, roles=("admin", "exec", "reader"))
    await _check_session_scope(principal, session_id)
    return await store.list_snapshots(session_id)


@app.post("/rollback")
async def rollback(req: RollbackRequest, x_agentguard_token: str | None = Header(None)):
    """标记可信快照。真正的文件恢复由 CodeArts Checkpoint 完成。

    demo 简化：只记录可信点（baseline），不破坏已存事件（避免 verify 不一致）。
    """

    principal = _check_auth(x_agentguard_token)
    snap = await store.get_snapshot(req.snapshot_id)
    if not snap or snap["session_id"] != req.session_id:
        raise HTTPException(status_code=404, detail="snapshot not found")
    await store.set_baseline(req.session_id, snap["root_hash"])
    await store.insert_admin_audit(
        principal.subject, "rollback", req.session_id,
        request_digest=str(req.snapshot_id), result="ok")
    return {"ok": True, "trusted_snapshot_id": req.snapshot_id,
            "root_hash": snap["root_hash"],
            "note": "文件恢复请用 CodeArts Checkpoint；服务端已标记可信点"}


@app.get("/verify/{session_id}")
async def verify(session_id: str):
    """完整性校验：重放 admitted 消息，与明确版本的存证根比对。

    F-004 / M5：优先使用 `session_heads` 的根（明确版本 + 消息序号）；
    无 head 时才回退最后一条审计根，并标 `degraded=true`；
    任何 tampered/unknown 状态都不得返回“正常”。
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

    head = await store.get_head(session_id)
    if head is not None:
        recorded = head["root_hash"]
        recorded_source = "session_head"
        degraded = int(head.get("head_stage") or 0) == 0
        state = head.get("state") or "unknown"
    else:
        recent = await store.list_audit(session_id, limit=1)
        recorded = recent[0]["merkle_root"] if recent else None
        recorded_source = "legacy_latest_audit_row"
        degraded = True
        state = "unknown"

    ok = (recomputed == recorded)
    if state in ("tampered", "unknown"):
        ok = False

    return {
        "session_id": session_id,
        "ok": ok,
        "recomputed_root": recomputed,
        "recorded_root": recorded,
        "verdict": "正常" if ok else "检测到篡改/存疑",
        # 新增字段（只增不删）：
        "state": state,
        "head_stage": head.get("head_stage") if head else None,
        "head_version": head.get("head_version") if head else None,
        "message_seq": head.get("message_seq") if head else None,
        "algo_version": head.get("algo_version") if head else None,
        "recorded_root_source": recorded_source,
        "degraded": degraded,
        "checked_at": time.time(),
    }


@app.post("/sessions/{session_id}/reconcile")
async def reconcile_endpoint(session_id: str,
                             x_agentguard_token: str | None = Header(None)):
    """显式核对（admin）：只有核对成功才允许从 tampered 回到 ok。"""
    principal = _check_auth(x_agentguard_token)
    head = await reconcile_session(store, session_id, explicit=True)
    await store.insert_admin_audit(
        principal.subject, "reconcile", session_id,
        result="ok" if head.get("state") == "ok" else str(head.get("state")))
    return {
        "ok": head.get("state") == "ok",
        "session_id": session_id,
        "state": head.get("state"),
        "head_stage": head.get("head_stage"),
        "head_version": head.get("head_version"),
        "message_seq": head.get("message_seq"),
        "root_hash": head.get("root_hash"),
    }


# ---- 任务绑定权限 REST（创新点一） ----

@app.post("/tasks")
async def create_task(req: Task, x_agentguard_token: str | None = Header(None)):
    """创建任务。task_id 重复 -> 409；缺字段 -> 422（Pydantic）；鉴权 -> 401。"""
    _check_auth(x_agentguard_token)
    if await store.get_task(req.task_id):
        raise HTTPException(status_code=409, detail="task already exists")
    await store.insert_task(req.task_id, req.goal, req.work_dir,
                           client_os=req.client_os, workspace_root=req.workspace_root)
    return {"ok": True, "task_id": req.task_id}


@app.get("/tasks/{task_id}")
async def get_task(task_id: str, x_agentguard_token: str | None = Header(None)):
    """查询任务。不存在 -> 404。"""
    _check_auth(x_agentguard_token)
    task = await store.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="task not found")
    return task


@app.delete("/tasks/{task_id}", status_code=204)
async def delete_task(task_id: str,
                      x_agentguard_token: str | None = Header(None)):
    """删除任务（仅 admin）；不存在 404；成功 204；写管理审计。"""
    principal = _check_auth(x_agentguard_token)
    deleted = await store.delete_task(task_id)
    if not deleted:
        await store.insert_admin_audit(
            principal.subject, "delete_task", task_id,
            result="not_found", error_code="404")
        raise HTTPException(status_code=404, detail="task not found")
    await store.insert_admin_audit(
        principal.subject, "delete_task", task_id, result="ok")
    return Response(status_code=204)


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
    principal = _check_auth(x_agentguard_token, roles=("exec", "admin"))
    if not session_id.strip() or session_id.startswith("<") or req.task_id.startswith("<"):
        raise HTTPException(status_code=422, detail="E_BIND_PLACEHOLDER")
    if not await store.get_task(req.task_id):
        raise HTTPException(status_code=404, detail="task not found")
    existing = await store.get_binding(session_id)
    if existing and existing.get("task_id") != req.task_id:
        # 任务绑定切换：旧会话级授权失效；同任务重绑不失效，task/long_term 不受影响（T02）。
        changed = await store.invalidate_session_authorizations(session_id)
        if changed:
            await store.insert_admin_audit(
                principal.subject, "session_rebind_invalidated", session_id,
                result=f"count:{changed}")
    await store.bind_session(session_id, req.task_id,
                             principal=principal.subject,
                             client_os=req.client_os,
                             workspace_root=req.workspace_root,
                             host=req.host)
    return {"ok": True, "session_id": session_id, "task_id": req.task_id}


@app.get("/agents")
async def get_agents(x_agentguard_token: str | None = Header(None)):
    """Expose active connection and observed session metadata to the operator."""
    _check_auth(x_agentguard_token, roles=("admin",))
    agents = hub.connected_agents()
    for agent in agents:
        agent["sessions"] = []
        for session_id in agent.pop("session_ids"):
            binding = await store.get_binding(session_id)
            agent["sessions"].append({
                "session_id": session_id,
                "task_id": binding["task_id"] if binding else None,
            })
    return {"agents": agents}


@app.post("/tasks/{task_id}/authorize")
async def authorize(task_id: str, req: AuthorizeBody,
                    x_agentguard_token: str | None = Header(None)):
    """追加授权。任务不存在 -> 404；source=user -> 403；鉴权 -> 401/403。"""
    _check_auth(x_agentguard_token, roles=("exec", "admin"))
    task = await store.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="task not found")
    # M6 / T-110：REST 不再接受 source=user；用户直接授权只能走 /confirm，
    # 避免执行插件自称“我是用户”就绕过人工确认。
    if req.source == "user":
        raise HTTPException(status_code=403, detail="E_SOURCE_FORBIDDEN")

    # F-009：写入即计算规范身份；重放时与原始相对/绝对写法无关。
    # 工作区根按「请求 → 会话绑定 → 任务」逐级兜底（与裁决同一函数）。
    binding = await store.get_binding(req.session_id) if req.session_id else None
    ctx_or_error = resolve_path_context(
        {"client_os": req.client_os, "workspace_root": req.workspace_root},
        binding, task,
    )
    path_canonical = None
    canonical_os = None
    canonical_root = None
    if isinstance(ctx_or_error, PathContext):
        resolved = canonicalize(req.path, ctx_or_error)
        if not resolved.error_code and not resolved.unresolved:
            path_canonical = resolved.identity
            canonical_os = ctx_or_error.os_family
            canonical_root = ctx_or_error.workspace_root

    auth_id = await store.insert_authorization(
        task_id, req.path, req.session_id, req.operation, req.source, req.reason,
        path_canonical=path_canonical, client_os=canonical_os,
        workspace_root=canonical_root,
    )
    return {"ok": True, "task_id": task_id, "path": req.path, "source": req.source,
            "auth_id": auth_id, "path_canonical": path_canonical}


@app.post("/tasks/{task_id}/authorizations/{auth_id}/confirm")
async def confirm_authorization(task_id: str, auth_id: int, req: ConfirmBody,
                                x_agentguard_token: str | None = Header(None),
                                x_agentguard_approval: str | None = Header(None)):
    """人工确认/拒绝授权。

    审批主体：优先独立审批凭证（X-AgentGuard-Approval），无效则回退管理凭证；
    `confirmed_by` 仅作展示，可信主体取自凭证。不存在/跨任务 -> 404。
    """
    principal = None
    if isinstance(x_agentguard_approval, str) and x_agentguard_approval:
        try:
            principal = _check_approval(x_agentguard_approval)
        except HTTPException:
            principal = None
    if principal is None:
        principal = _check_auth(x_agentguard_token, roles=("admin",))
    auth = await store.get_authorization(auth_id)
    if auth is None or auth["task_id"] != task_id:
        raise HTTPException(status_code=404, detail="authorization not found")
    if req.action == "confirm":
        if req.one_time and (not auth.get("path_canonical") or not auth.get("session_id")
                             or auth.get("operation") not in ("read", "write")):
            raise HTTPException(status_code=422, detail="E_SINGLE_USE_SCOPE_REQUIRED")
        if principal.auth_mode == "approval":
            # 独立审批凭证：主体即审批人；confirmed_by 仅展示（P2）。
            operator = principal.subject
            principal_id = principal.subject
            provenance = "endpoint"
        elif principal.auth_mode == "split":
            # split 管理凭证：自报 confirmed_by 须与凭证主体一致，防自报冒充。
            body_value = (req.confirmed_by or "").strip()
            if body_value and body_value != principal.subject:
                raise HTTPException(status_code=400, detail="E_CONFIRMED_BY_MISMATCH")
            operator = principal.subject
            principal_id = principal.subject
            provenance = "endpoint"
        else:
            # single：保持旧行为（body 必填），审计标 legacy_body。
            if not req.confirmed_by:
                raise HTTPException(status_code=422, detail="confirmed_by is required")
            operator = req.confirmed_by
            principal_id = None
            provenance = "legacy_body"
        if not await store.confirm_authorization(
            auth_id, operator,
            confirmed_by_principal=principal_id,
            confirmation_provenance=provenance,
            one_time=req.one_time,
        ):
            raise HTTPException(status_code=409, detail="E_AUTHORIZATION_STATE")
    else:
        # 晚到拒绝不得覆盖已批准/已消费结果：仅待处理可删，否则冲突（先到者为准，P3）。
        if not await store.reject_authorization(auth_id):
            raise HTTPException(status_code=409, detail="E_ALREADY_RESOLVED")
    # 管理面留痕：确认/拒绝都必须记录主体、目标、结果（F-003/F-006）。
    await store.insert_admin_audit(
        principal.subject,
        "confirm_authorization" if req.action == "confirm" else "reject_authorization",
        f"{task_id}:{auth_id}", result="ok")
    return {"ok": True, "auth_id": auth_id, "action": req.action}


@app.get("/tasks/{task_id}/authorizations/{auth_id}")
async def get_authorization(task_id: str, auth_id: int,
                            x_agentguard_token: str | None = Header(None)):
    _check_auth(x_agentguard_token, roles=("admin",))
    auth = await store.get_authorization(auth_id)
    if not auth or auth["task_id"] != task_id:
        raise HTTPException(status_code=404, detail="authorization not found")
    return auth


@app.get("/health")
async def health():
    # F-017：采集器指标（lazy import，避免 main 启动即依赖 watchdog/psutil）。
    from .collectors.process_sidecar import collector_stats
    return {"status": "ok", "time": time.time(), **collector_stats}
