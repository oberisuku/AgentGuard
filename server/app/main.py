"""FastAPI 主入口：REST 端点 + 服务端核心处理流程。

这是整个服务端的"大脑"。数据流：

  Hook/采集器 ──HTTP POST /events──▶ FastAPI
                                      │
                                      ▼
                              规则引擎评估(L1→L2→L4)
                                      │
                            ┌─────────┴─────────┐
                            ▼                   ▼
                       verdict=OK         verdict=BLOCK
                       存审计             存审计 + 触发熔断
                                          （回传 Hook / kill PID）

其他端点：
  GET  /audit/{session_id}        查审计（给可视化/调试用）
  GET  /snapshots/{session_id}    列快照
  POST /rollback                  回滚到指定快照
  GET  /health                    健康检查

启动：
  uvicorn app.main:app --host 0.0.0.0 --port 8080 --reload
"""
from __future__ import annotations

import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, HTTPException

from .audit import AuditStore
from .config import settings
from .merkle import MerkleTree
from .models import AgentSource, AuditRecord, Event, EventType, RollbackRequest, Verdict
from .rules import L1Structure, L2Hash, L4Behavior, RuleEngine
from .rules.engine import SessionContext

# ---- 全局单例 ----
store = AuditStore(settings.db_path)
engine = RuleEngine(layers=[
    L1Structure(),
    L2Hash(),
    L4Behavior(rules_path=f"{settings.rules_dir}/agentguard.yaml"),
])
# 每会话的运行时上下文。生产应用 Redis/DB，demo 用内存字典。
sessions: dict[str, SessionContext] = {}


@asynccontextmanager
async def lifespan(app: FastAPI):
    """FastAPI 生命周期：启动时初始化审计库。"""
    await store.init()
    yield


app = FastAPI(title="AgentGuard", lifespan=lifespan)


def _get_ctx(session_id: str) -> SessionContext:
    """取或建某会话的运行时上下文。"""
    if session_id not in sessions:
        sessions[session_id] = SessionContext(
            session_id=session_id, merkle_tree=MerkleTree()
        )
    return sessions[session_id]


def _check_auth(x_agentguard_token: str | None) -> None:
    """简单 token 认证，防止别人乱发事件。"""
    if x_agentguard_token != settings.auth_token:
        raise HTTPException(status_code=401, detail="unauthorized")


@app.post("/events")
async def receive_event(ev: Event, x_agentguard_token: str | None = Header(None)):
    """接收一个事件 → 规则评估 → 存审计 → 必要时熔断。

    这是 Hook 和 L2 采集器发事件的统一入口。
    """
    _check_auth(x_agentguard_token)
    await store.insert_event(ev)

    ctx = _get_ctx(ev.session_id)
    # 首次见到该会话时，把基线从库读出来（如果有）
    if ctx.baseline_root is None:
        ctx.baseline_root = await store.get_baseline(ev.session_id)

    # 会话开始时，把当前根哈希存为基线（首次）
    if ev.type == EventType.SESSION_START:
        root = ctx.merkle_tree.root_hash() if ctx.merkle_tree else ""
        if root and not ctx.baseline_root:
            await store.set_baseline(ev.session_id, root)
            ctx.baseline_root = root

    # 规则引擎评估
    verdict, reasons = await engine.evaluate(ev, ctx)
    reason_text = "; ".join(reasons)

    # 算当前根哈希（用于审计记录）
    current_root = ctx.merkle_tree.root_hash() if ctx.merkle_tree else None

    # 存审计
    rec = AuditRecord(
        session_id=ev.session_id, agent=ev.agent, type=ev.type,
        timestamp=ev.timestamp, verdict=verdict, reason=reason_text,
        payload=ev.payload, merkle_root=current_root,
    )
    await store.insert_audit(rec)

    # 周期性存快照（每条 MESSAGE_ADDED 都存一份，demo 简化；生产应降频）
    if ev.type == EventType.MESSAGE_ADDED and ctx.merkle_tree is not None:
        await store.save_snapshot(
            ev.session_id, current_root or "",
            json_dumps(ctx.merkle_tree.to_dict()),
        )

    # 熔断动作：demo 只返回指令，由 Hook/采集器执行
    action = "continue"
    if verdict == Verdict.BLOCK:
        action = "freeze"  # 暂停 Agent；具体执行在 Hook 侧

    return {"verdict": verdict.value, "reason": reason_text, "action": action}


def json_dumps(obj) -> str:
    import json
    return json.dumps(obj, ensure_ascii=False)


@app.get("/audit/{session_id}")
async def get_audit(session_id: str, limit: int = 100):
    """查某会话审计记录（可视化/调试用）。"""
    return await store.list_audit(session_id, limit)


@app.get("/snapshots/{session_id}")
async def get_snapshots(session_id: str):
    """列某会话快照。"""
    return await store.list_snapshots(session_id)


@app.post("/rollback")
async def rollback(req: RollbackRequest, x_agentguard_token: str | None = Header(None)):
    """回滚：把指定快照的根哈希重新设为基线。

    注意：真正的"恢复文件内容"由 CodeArts Checkpoint 完成（复用内置能力）。
    我们这里只重置基线，让后续事件按这个基线校验。
    """
    _check_auth(x_agentguard_token)
    snap = await store.get_snapshot(req.snapshot_id)
    if not snap or snap["session_id"] != req.session_id:
        raise HTTPException(status_code=404, detail="snapshot not found")
    await store.set_baseline(req.session_id, snap["root_hash"])
    # 重置内存上下文
    ctx = _get_ctx(req.session_id)
    ctx.baseline_root = snap["root_hash"]
    ctx.merkle_tree = MerkleTree()  # 清空，从基线重新累加
    return {"ok": True, "new_baseline": snap["root_hash"]}


@app.get("/health")
async def health():
    return {"status": "ok", "time": time.time()}