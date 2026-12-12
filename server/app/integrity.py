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
import re
import time

import aiosqlite

from .merkle import MerkleTree
from .models import Message

ALGO_VERSION = "sha256-dup-odd-v1"

REPORTING_SCHEMA = """
CREATE TABLE IF NOT EXISTS integrity_reports (
    event_id INTEGER PRIMARY KEY,
    session_id TEXT NOT NULL,
    agent TEXT NOT NULL,
    report_body TEXT,
    alignment TEXT,
    append_seq INTEGER,
    digest_only INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS integrity_reports_session
    ON integrity_reports(session_id, event_id DESC);
CREATE INDEX IF NOT EXISTS integrity_reports_sources
    ON integrity_reports(session_id, agent, append_seq DESC) WHERE append_seq IS NOT NULL;
CREATE INDEX IF NOT EXISTS integrity_reports_policy
    ON integrity_reports(agent, event_id DESC) WHERE report_body IS NOT NULL;
"""


def body_policy(payload):
    value = payload.get("report_body")
    source = payload.get("data_source")
    if value is None and isinstance(source, dict):
        value = source.get("report_body")
    if isinstance(value, bool):
        return "on" if value else "off"
    return value if value in ("on", "off", "undeclared") else None


def without_body(ev):
    message = ev.payload.get("message")
    return body_policy(ev.payload) == "off" and (
        message is None or isinstance(message, dict) and not message.get("content")
    )


def has_message_digest(payload):
    digest = payload.get("message_digest") or payload.get("content_digest")
    return isinstance(digest, str) and re.fullmatch(r"(?:sha256:)?[a-fA-F0-9]{64}", digest) is not None


async def sequence_alignment(store, ev, admitted_count):
    raw = ev.payload.get("sequence")
    actual = raw if type(raw) is int and 0 < raw < 2**63 else None
    explicit = ev.payload.get("sequence_semantics") == "message_append" and actual is not None
    expected = admitted_count + 1
    gap = "none"
    if explicit:
        async with aiosqlite.connect(store.db_path) as db:
            async with db.execute(
                "SELECT MAX(append_seq) FROM integrity_reports WHERE session_id=? AND agent=? "
                "AND append_seq IS NOT NULL", (ev.session_id, ev.agent.value)
            ) as cursor:
                highest = (await cursor.fetchone())[0]
        if highest is not None:
            expected = highest + 1
        if actual < expected:
            gap = "reorder"
        elif actual > expected:
            gap = "missing"
    return {
        "expected": expected, "actual": actual, "gap_type": gap,
        "semantics_source": "message_append" if explicit else "source_event_legacy",
    }


async def write_reporting(db, ev, event_id, message_id, alignment):
    declaration = body_policy(ev.payload)
    if alignment is None and (ev.type.value != "session_start" or declaration is None):
        return
    if alignment is not None:
        alignment = {**alignment, "message_id": message_id}
    append_seq = (alignment["actual"] if alignment and
                  alignment["semantics_source"] == "message_append" else None)
    await db.execute(
        "INSERT INTO integrity_reports VALUES(?,?,?,?,?,?,?)",
        (event_id, ev.session_id, ev.agent.value, declaration,
         json.dumps(alignment, ensure_ascii=False) if alignment else None, append_seq,
         bool(alignment) and without_body(ev) and has_message_digest(ev.payload)),
    )


async def reporting_status(store, session_id=None, *, owner=None):
    policy = {}
    alignment = None
    digest_only = False
    body_omitted = False
    conditions = ["r.agent=?", "r.report_body IS NOT NULL"]
    parameters = []
    if session_id is not None:
        conditions.append("r.session_id=?")
        parameters.append(session_id)
    if owner is not None:
        conditions.append("EXISTS (SELECT 1 FROM session_bindings b "
                          "WHERE b.session_id=r.session_id AND b.principal=?)")
        parameters.append(owner)
    where = " AND ".join(conditions)
    async with aiosqlite.connect(store.db_path) as db:
        for agent in ("codearts", "dsh"):
            async with db.execute(
                f"SELECT report_body,e.type FROM integrity_reports r "
                f"JOIN events e ON e.id=r.event_id WHERE {where} "
                "ORDER BY r.event_id DESC LIMIT 1", (agent, *parameters),
            ) as cursor:
                row = await cursor.fetchone()
            if row is None and session_id is not None:
                scope = ("AND EXISTS (SELECT 1 FROM session_bindings b WHERE "
                         "b.session_id=r.session_id AND b.principal=?)" if owner is not None else "")
                params = (agent, owner) if owner is not None else (agent,)
                async with db.execute(
                    "SELECT report_body,e.type FROM integrity_reports r JOIN events e ON e.id=r.event_id "
                    f"WHERE r.agent=? AND r.report_body IS NOT NULL {scope} ORDER BY r.event_id DESC LIMIT 1",
                    params,
                ) as cursor:
                    row = await cursor.fetchone()
            policy[agent] = {"report_body": row[0] if row else "undeclared",
                             "source": row[1] if row else "none"}
        if session_id is not None:
            async with db.execute(
                "SELECT alignment FROM integrity_reports WHERE session_id=? AND alignment IS NOT NULL "
                "ORDER BY event_id DESC LIMIT 1", (session_id,),
            ) as cursor:
                row = await cursor.fetchone()
            alignment = json.loads(row[0]) if row else None
            if alignment is None:
                async with db.execute(
                    "SELECT message_id,payload FROM events WHERE session_id=? AND type='message_added' "
                    "AND admitted=1 ORDER BY id DESC LIMIT 1", (session_id,),
                ) as cursor:
                    legacy = await cursor.fetchone()
                if legacy is not None:
                    try:
                        actual = json.loads(legacy[1]).get("sequence")
                    except (ValueError, AttributeError):
                        actual = None
                    alignment = {"expected": None, "actual": actual if type(actual) is int else None,
                                 "gap_type": "none", "semantics_source": "source_event_legacy",
                                 "message_id": legacy[0]}
            async with db.execute(
                "SELECT MAX(r.digest_only),MAX(e.admitted=0) FROM integrity_reports r "
                "JOIN events e ON e.id=r.event_id WHERE r.session_id=? AND r.alignment IS NOT NULL",
                (session_id,),
            ) as cursor:
                has_digest, has_omitted = await cursor.fetchone()
                digest_only = bool(has_digest)
                body_omitted = bool(has_omitted)
    left, right = (policy[agent]["report_body"] for agent in ("codearts", "dsh"))
    consistency = ("undeclared" if "undeclared" in (left, right)
                   else "consistent" if left == right else "inconsistent")
    notes = {"undeclared": "至少一端未声明正文上报策略。",
             "consistent": "两端正文上报策略一致。",
             "inconsistent": "两端正文上报策略不一致。"}
    return ({**policy, "consistent": consistency == "consistent",
             "dual_end_consistency": consistency, "note": notes[consistency]},
            alignment, digest_only, body_omitted)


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
