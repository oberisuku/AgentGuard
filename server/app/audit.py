"""审计库：用 SQLite 存事件、Merkle 快照、根哈希基线。

表结构：
  events        : 每个收到的事件原始记录（溯源 + verify 重放用）
  snapshots     : 上下文快照（某时刻某会话的 Merkle 树 + 根哈希）
  audit_log     : 处理判定记录（verdict=ok/suspicious/block）
  baselines     : 可信根哈希标记（rollback 可信点）

用 aiosqlite 做异步访问，配合 FastAPI 的异步路由。
"""
from __future__ import annotations

import json
from pathlib import Path

import aiosqlite

from .models import AuditRecord

_SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    agent TEXT NOT NULL,
    type TEXT NOT NULL,
    timestamp REAL NOT NULL,
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    root_hash TEXT NOT NULL,
    tree_json TEXT NOT NULL,
    created_at REAL NOT NULL,
    trusted INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    agent TEXT NOT NULL,
    type TEXT NOT NULL,
    timestamp REAL NOT NULL,
    verdict TEXT NOT NULL,
    reason TEXT,
    payload TEXT,
    merkle_root TEXT
);
CREATE TABLE IF NOT EXISTS baselines (
    session_id TEXT PRIMARY KEY,
    root_hash TEXT NOT NULL,
    set_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_session ON events(session_id);
CREATE INDEX IF NOT EXISTS idx_audit_session ON audit_log(session_id);
"""


class AuditStore:
    """审计库封装。所有方法都是 async 的。"""

    def __init__(self, db_path: str):
        self.db_path = db_path

    async def init(self) -> None:
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        async with aiosqlite.connect(self.db_path) as db:
            await db.executescript(_SCHEMA)
            await db.commit()

    async def insert_event(self, ev) -> int:
        async with aiosqlite.connect(self.db_path) as db:
            cur = await db.execute(
                "INSERT INTO events(session_id,agent,type,timestamp,payload) VALUES(?,?,?,?,?)",
                (ev.session_id, ev.agent.value, ev.type.value, ev.timestamp,
                 json.dumps(ev.payload, ensure_ascii=False)),
            )
            await db.commit()
            return cur.lastrowid  # type: ignore[return-value]

    async def list_events(self, session_id: str) -> list[dict]:
        """按写入顺序取某会话所有原始事件（verify 重放用）。"""
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute(
                "SELECT * FROM events WHERE session_id=? ORDER BY id ASC", (session_id,)
            )
            rows = await cur.fetchall()
            return [dict(r) for r in rows]

    async def save_snapshot(self, session_id: str, root_hash: str,
                            tree_json: str, trusted: bool = False) -> int:
        import time
        async with aiosqlite.connect(self.db_path) as db:
            cur = await db.execute(
                "INSERT INTO snapshots(session_id,root_hash,tree_json,created_at,trusted) "
                "VALUES(?,?,?,?,?)",
                (session_id, root_hash, tree_json, time.time(), int(trusted)),
            )
            await db.commit()
            return cur.lastrowid  # type: ignore[return-value]

    async def set_baseline(self, session_id: str, root_hash: str) -> None:
        import time
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                "INSERT OR REPLACE INTO baselines(session_id,root_hash,set_at) VALUES(?,?,?)",
                (session_id, root_hash, time.time()),
            )
            await db.commit()

    async def get_baseline(self, session_id: str) -> str | None:
        async with aiosqlite.connect(self.db_path) as db:
            cur = await db.execute(
                "SELECT root_hash FROM baselines WHERE session_id=?", (session_id,)
            )
            row = await cur.fetchone()
            return row[0] if row else None

    async def insert_audit(self, rec: AuditRecord) -> int:
        async with aiosqlite.connect(self.db_path) as db:
            cur = await db.execute(
                "INSERT INTO audit_log(session_id,agent,type,timestamp,verdict,reason,payload,merkle_root) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (rec.session_id, rec.agent.value, rec.type.value, rec.timestamp,
                 rec.verdict.value, rec.reason,
                 json.dumps(rec.payload, ensure_ascii=False), rec.merkle_root),
            )
            await db.commit()
            return cur.lastrowid  # type: ignore[return-value]

    async def list_audit(self, session_id: str, limit: int = 100) -> list[dict]:
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute(
                "SELECT * FROM audit_log WHERE session_id=? ORDER BY id DESC LIMIT ?",
                (session_id, limit),
            )
            rows = await cur.fetchall()
            return [dict(r) for r in rows]

    async def list_snapshots(self, session_id: str) -> list[dict]:
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute(
                "SELECT id,root_hash,created_at,trusted FROM snapshots "
                "WHERE session_id=? ORDER BY id DESC", (session_id,)
            )
            rows = await cur.fetchall()
            return [dict(r) for r in rows]

    async def get_snapshot(self, snapshot_id: int) -> dict | None:
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute("SELECT * FROM snapshots WHERE id=?", (snapshot_id,))
            row = await cur.fetchone()
            return dict(row) if row else None