"""审计库：用 SQLite 存事件、Merkle 快照、根哈希基线。

表结构：
  events        : 每个收到的事件原始记录（溯源 + verify 重放用）
  snapshots     : 上下文快照（某时刻某会话的 Merkle 树 + 根哈希）
  audit_log     : 处理判定记录（verdict=ok/suspicious/block）
  baselines     : 可信根哈希标记（rollback 可信点）
  tasks         : 任务（创新点一：任务绑定权限）
  task_permissions : 任务的路径权限规则（read/write/deny）
  task_authorizations : 越权操作的追加授权记录（source=user/agent_suggestion）
  session_bindings : 会话 -> 任务 绑定

用 aiosqlite 做异步访问，配合 FastAPI 的异步路由。
"""
from __future__ import annotations

import json
import time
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
    payload TEXT NOT NULL,
    admitted INTEGER NOT NULL DEFAULT 0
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
    merkle_root TEXT,
    task_id TEXT,
    permission_basis TEXT,
    authorization_source TEXT
);
CREATE TABLE IF NOT EXISTS baselines (
    session_id TEXT PRIMARY KEY,
    root_hash TEXT NOT NULL,
    set_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS tasks (
    task_id TEXT PRIMARY KEY,
    goal TEXT NOT NULL,
    work_dir TEXT NOT NULL,
    created_at REAL
);
CREATE TABLE IF NOT EXISTS task_permissions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT,
    path TEXT NOT NULL,
    level TEXT NOT NULL CHECK(level IN ('read','write','deny'))
);
CREATE TABLE IF NOT EXISTS task_authorizations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT,
    path TEXT NOT NULL,
    session_id TEXT,
    operation TEXT,
    source TEXT NOT NULL CHECK(source IN ('user','agent_suggestion')),
    reason TEXT,
    granted_at REAL
);
CREATE TABLE IF NOT EXISTS session_bindings (
    session_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    bound_at REAL
);
CREATE INDEX IF NOT EXISTS idx_events_session ON events(session_id);
CREATE INDEX IF NOT EXISTS idx_audit_session ON audit_log(session_id);
CREATE INDEX IF NOT EXISTS idx_task_permissions_task ON task_permissions(task_id);
CREATE INDEX IF NOT EXISTS idx_task_authorizations_task ON task_authorizations(task_id);
"""


async def _column_names(db: aiosqlite.Connection, table: str) -> set[str]:
    """读取某表的现有列名，用于兼容迁移（旧库不重建、增量加列）。"""
    cur = await db.execute(f"PRAGMA table_info({table})")
    rows = await cur.fetchall()
    return {r[1] for r in rows}


class AuditStore:
    """审计库封装。所有方法都是 async 的。"""

    def __init__(self, db_path: str):
        self.db_path = db_path

    async def init(self) -> None:
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        async with aiosqlite.connect(self.db_path) as db:
            await db.executescript(_SCHEMA)
            await db.commit()
            # 兼容迁移：旧库已存在 events/audit_log 时，CREATE IF NOT EXISTS 不会加列，
            # 这里按需 ALTER TABLE ADD COLUMN，保证存量数据默认 admitted=0、新字段可空。
            if "admitted" not in await _column_names(db, "events"):
                await db.execute(
                    "ALTER TABLE events ADD COLUMN admitted INTEGER NOT NULL DEFAULT 0")
            audit_cols = await _column_names(db, "audit_log")
            if "task_id" not in audit_cols:
                await db.execute("ALTER TABLE audit_log ADD COLUMN task_id TEXT")
            if "permission_basis" not in audit_cols:
                await db.execute("ALTER TABLE audit_log ADD COLUMN permission_basis TEXT")
            if "authorization_source" not in audit_cols:
                await db.execute("ALTER TABLE audit_log ADD COLUMN authorization_source TEXT")
            await db.commit()

    async def insert_event(self, ev) -> int:
        async with aiosqlite.connect(self.db_path) as db:
            cur = await db.execute(
                "INSERT INTO events(session_id,agent,type,timestamp,payload,admitted) "
                "VALUES(?,?,?,?,?,0)",
                (ev.session_id, ev.agent.value, ev.type.value, ev.timestamp,
                 json.dumps(ev.payload, ensure_ascii=False)),
            )
            await db.commit()
            return cur.lastrowid  # type: ignore[return-value]

    async def mark_admitted(self, event_id: int) -> None:
        """把某条消息事件标记为「已放行、进入 Merkle 树」（供 verify/恢复重放用）。"""
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute("UPDATE events SET admitted=1 WHERE id=?", (event_id,))
            await db.commit()

    async def list_events(self, session_id: str) -> list[dict]:
        """按写入顺序取某会话所有原始事件（verify 重放用）。"""
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute(
                "SELECT * FROM events WHERE session_id=? ORDER BY id ASC", (session_id,)
            )
            rows = await cur.fetchall()
            return [dict(r) for r in rows]

    async def list_admitted_messages(self, session_id: str) -> list[dict]:
        """仅取已放行（admitted=1）的 message_added，按写入顺序（恢复与 verify 同源）。"""
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute(
                "SELECT * FROM events WHERE session_id=? AND type='message_added' "
                "AND admitted=1 ORDER BY id ASC",
                (session_id,),
            )
            rows = await cur.fetchall()
            return [dict(r) for r in rows]

    async def save_snapshot(self, session_id: str, root_hash: str,
                            tree_json: str, trusted: bool = False) -> int:
        async with aiosqlite.connect(self.db_path) as db:
            cur = await db.execute(
                "INSERT INTO snapshots(session_id,root_hash,tree_json,created_at,trusted) "
                "VALUES(?,?,?,?,?)",
                (session_id, root_hash, tree_json, time.time(), int(trusted)),
            )
            await db.commit()
            return cur.lastrowid  # type: ignore[return-value]

    async def set_baseline(self, session_id: str, root_hash: str) -> None:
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
                "INSERT INTO audit_log(session_id,agent,type,timestamp,verdict,reason,"
                "payload,merkle_root,task_id,permission_basis,authorization_source) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (rec.session_id, rec.agent.value, rec.type.value, rec.timestamp,
                 rec.verdict.value, rec.reason,
                 json.dumps(rec.payload, ensure_ascii=False), rec.merkle_root,
                 rec.task_id, rec.permission_basis, rec.authorization_source),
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

    # ---- 任务/权限/授权/绑定 存储（创新点一） ----

    async def insert_task(self, task_id: str, goal: str, work_dir: str) -> None:
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                "INSERT INTO tasks(task_id,goal,work_dir,created_at) VALUES(?,?,?,?)",
                (task_id, goal, work_dir, time.time()),
            )
            await db.commit()

    async def get_task(self, task_id: str) -> dict | None:
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute("SELECT * FROM tasks WHERE task_id=?", (task_id,))
            row = await cur.fetchone()
            return dict(row) if row else None

    async def insert_permission(self, task_id: str, path: str, level: str) -> int:
        async with aiosqlite.connect(self.db_path) as db:
            cur = await db.execute(
                "INSERT INTO task_permissions(task_id,path,level) VALUES(?,?,?)",
                (task_id, path, level),
            )
            await db.commit()
            return cur.lastrowid  # type: ignore[return-value]

    async def list_permissions(self, task_id: str) -> list[dict]:
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute(
                "SELECT * FROM task_permissions WHERE task_id=? ORDER BY id ASC", (task_id,)
            )
            rows = await cur.fetchall()
            return [dict(r) for r in rows]

    async def insert_authorization(self, task_id: str, path: str, session_id: str | None,
                                   operation: str | None, source: str,
                                   reason: str | None) -> int:
        async with aiosqlite.connect(self.db_path) as db:
            cur = await db.execute(
                "INSERT INTO task_authorizations(task_id,path,session_id,operation,"
                "source,reason,granted_at) VALUES(?,?,?,?,?,?,?)",
                (task_id, path, session_id, operation, source, reason, time.time()),
            )
            await db.commit()
            return cur.lastrowid  # type: ignore[return-value]

    async def list_authorizations(self, task_id: str) -> list[dict]:
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute(
                "SELECT * FROM task_authorizations WHERE task_id=? ORDER BY id ASC", (task_id,)
            )
            rows = await cur.fetchall()
            return [dict(r) for r in rows]

    async def bind_session(self, session_id: str, task_id: str) -> None:
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                "INSERT OR REPLACE INTO session_bindings(session_id,task_id,bound_at) "
                "VALUES(?,?,?)",
                (session_id, task_id, time.time()),
            )
            await db.commit()

    async def get_binding(self, session_id: str) -> dict | None:
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute(
                "SELECT * FROM session_bindings WHERE session_id=?", (session_id,)
            )
            row = await cur.fetchone()
            return dict(row) if row else None