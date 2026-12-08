"""会话完整性核对（F-004 / M5）。

目标：Hub 重启后，先核对「重放出来的根」与「已确认存证根」，不能直接相信
审计表里最后插入的一行。篡改状态一旦成立就保持 tampered，后续新事件不得
把它“洗白”；只有显式 reconcile 成功才允许回到 ok。

关键字段语义（M5）：
- head_stage   ：0=legacy 推断（degraded），1=正式建立；
- head_version ：每成功追加一条 admitted 消息 +1，核对不重置；
- algo_version ：哈希/树算法版本，与版本号分开。
"""
from __future__ import annotations

import asyncio
import json
import time

from .merkle import MerkleTree
from .models import Message

ALGO_VERSION = "sha256-dup-odd-v1"


def replay_messages(rows: list[dict]) -> MerkleTree:
    """按 admitted 消息重放 Merkle 树；坏行跳过（与既有 verify 口径一致）。"""
    tree = MerkleTree()
    for row in rows:
        try:
            payload = json.loads(row["payload"])
            tree.add(Message(**payload["message"]))
        except Exception:
            continue
    return tree


async def reconcile_session(store, session_id: str, *, explicit: bool = False) -> dict:
    """核对单个会话的完整性头。

    - 无 head：用「最后一条 admitted 消息对应的审计根」建立 legacy 头；
      `head_stage=0`、`degraded=true`，并立即做一次重放比对；
    - 有 head：与 head.root_hash 比对；不一致 → tampered（单调）；
    - 已有 tampered：自动核对不覆盖，只有显式 reconcile 且一致才回 ok。
    """
    head = await store.get_head(session_id)
    rows = await store.list_admitted_messages(session_id)
    tree = replay_messages(rows)
    recomputed = tree.root_hash() or ""

    if head is None:
        recent = await store.list_audit(session_id, limit=1)
        recorded = recent[0]["merkle_root"] if recent else None
        if recorded is None:
            # 没有存证可核对：只能建立 unknown 头，不得宣称“正常”。
            return await store.upsert_head(
                session_id, head_stage=0, head_version=0,
                message_seq=len(rows), root_hash=recomputed, state="unknown",
                algo_version=ALGO_VERSION, reconciled_at=time.time(),
            )
        state = "ok" if recomputed == recorded else "tampered"
        return await store.upsert_head(
            session_id, head_stage=0, head_version=0,
            message_seq=len(rows), root_hash=recomputed, state=state,
            algo_version=ALGO_VERSION, reconciled_at=time.time(),
            last_event_id=recent[0].get("id") if recent else None,
        )

    recorded = head.get("root_hash") or ""
    if head.get("state") == "tampered":
        # 单调：自动核对不洗白；显式核对即使本次相等，也必须有独立可信根
        # 才允许回 ok（当前无独立根，故显式仍保持 tampered，只记录时间）。
        state = "tampered"
    else:
        state = "ok" if recomputed == recorded else "tampered"

    stage = 1 if (explicit and state == "ok") else int(head.get("head_stage") or 0)
    return await store.upsert_head(
        session_id,
        head_stage=stage,
        head_version=int(head.get("head_version") or 0),  # 核对不递增
        message_seq=len(rows),
        root_hash=recomputed if state != "tampered" else recorded,
        state=state,
        algo_version=head.get("algo_version") or ALGO_VERSION,
        trusted_root_hash=head.get("trusted_root_hash"),
        reconciled_at=time.time(),
        last_event_id=head.get("last_event_id"),
        root_version=head.get("root_version"),
    )


async def reconcile_all(store, *, concurrency: int = 4, timeout_s: float = 30.0) -> None:
    """启动时并发核对所有会话；单会话失败只影响自身，不阻断其他会话。"""
    sessions = await store.list_sessions()
    if not sessions:
        return
    semaphore = asyncio.Semaphore(concurrency)

    async def _one(session_id: str) -> None:
        async with semaphore:
            try:
                await asyncio.wait_for(
                    reconcile_session(store, session_id, explicit=False),
                    timeout=timeout_s,
                )
            except Exception:
                # 超时/异常：保持异常或 unknown，绝不能因此放行续接。
                await store.mark_tampered(session_id, evidence="reconcile failed")

    await asyncio.gather(*(_one(sid) for sid in sessions), return_exceptions=True)