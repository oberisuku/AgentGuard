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

import hashlib
import json
import time
from pathlib import Path

import aiosqlite

from .config import settings
from .models import AuditRecord
from .pathutil import PathContext, canonicalize, normalize_os_family
from .tx import StoreBusyError

_SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    agent TEXT NOT NULL,
    type TEXT NOT NULL,
    timestamp REAL NOT NULL,
    payload TEXT NOT NULL,
    admitted INTEGER NOT NULL DEFAULT 0,
    message_id TEXT,
    message_seq INTEGER,
    prev_root TEXT,
    event_id TEXT,
    identity_source TEXT,
    error_code TEXT,
    client_os TEXT,
    workspace_root TEXT
);
CREATE TABLE IF NOT EXISTS snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    root_hash TEXT NOT NULL,
    tree_json TEXT NOT NULL,
    created_at REAL NOT NULL,
    trusted INTEGER NOT NULL DEFAULT 0,
    message_seq INTEGER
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
    default_hit INTEGER NOT NULL DEFAULT 0,
    authorization_source TEXT,
    head_stage INTEGER,
    head_version INTEGER,
    root_version INTEGER,
    message_seq INTEGER,
    recorded_root_source TEXT,
    error_code TEXT,
    principal TEXT,
    request_id TEXT,
    redacted INTEGER DEFAULT 0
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
    created_at REAL,
    client_os TEXT,
    workspace_root TEXT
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
    granted_at REAL,
    confirmed INTEGER NOT NULL DEFAULT 0,
    confirmed_by TEXT,
    confirmed_at REAL,
    path_canonical TEXT,
    canonical_status TEXT,
    client_os TEXT,
    workspace_root TEXT,
    confirmation_provenance TEXT,
    confirmed_by_principal TEXT
);
CREATE TABLE IF NOT EXISTS session_bindings (
    session_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    bound_at REAL,
    principal TEXT,
    client_os TEXT,
    workspace_root TEXT,
    host TEXT
);
CREATE TABLE IF NOT EXISTS session_heads (
    session_id TEXT PRIMARY KEY,
    head_stage INTEGER NOT NULL DEFAULT 0 CHECK(head_stage IN (0,1)),
    head_version INTEGER NOT NULL DEFAULT 0,
    message_seq INTEGER NOT NULL DEFAULT 0,
    root_hash TEXT NOT NULL DEFAULT '',
    algo_version TEXT NOT NULL DEFAULT 'sha256-dup-odd-v1',
    state TEXT NOT NULL DEFAULT 'unknown' CHECK(state IN ('unknown','ok','tampered','locked')),
    trusted_root_hash TEXT,
    reconciled_at REAL,
    last_event_id INTEGER,
    root_version INTEGER,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS instructions (
    instruction_id TEXT PRIMARY KEY,
    agent TEXT NOT NULL,
    action TEXT NOT NULL,
    scope TEXT,
    args TEXT,
    state TEXT NOT NULL DEFAULT 'accepted'
        CHECK(state IN ('accepted','sent','executed','failed','timeout')),
    error_code TEXT,
    reason TEXT,
    principal TEXT,
    created_at REAL NOT NULL,
    sent_at REAL,
    finalized_at REAL,
    late_ack INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS schema_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS admin_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    principal TEXT,
    action TEXT NOT NULL,
    target TEXT,
    request_digest TEXT,
    result TEXT,
    error_code TEXT,
    at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_session ON events(session_id);
CREATE INDEX IF NOT EXISTS idx_audit_session ON audit_log(session_id);
CREATE INDEX IF NOT EXISTS idx_task_permissions_task ON task_permissions(task_id);
CREATE INDEX IF NOT EXISTS idx_task_authorizations_task ON task_authorizations(task_id);
CREATE INDEX IF NOT EXISTS idx_heads_state ON session_heads(state);
CREATE INDEX IF NOT EXISTS idx_heads_stage ON session_heads(head_stage);
CREATE INDEX IF NOT EXISTS idx_admin_audit_target ON admin_audit(target, at);
CREATE INDEX IF NOT EXISTS idx_instructions_agent_state ON instructions(agent, state);
CREATE INDEX IF NOT EXISTS idx_instructions_created ON instructions(created_at);
"""


async def _column_names(db: aiosqlite.Connection, table: str) -> set[str]:
    """读取某表的现有列名，用于兼容迁移（旧库不重建、增量加列）。"""
    cur = await db.execute(f"PRAGMA table_info({table})")
    rows = await cur.fetchall()
    return {r[1] for r in rows}


async def mark_authorization_confirmed(db, auth_id, confirmed_by, principal, provenance, one_time):
    cursor = await db.execute(
        "UPDATE task_authorizations SET confirmed=1, confirmed_by=?, confirmed_at=?, "
        "confirmed_by_principal=?, confirmation_provenance=?, one_time=? WHERE id=? "
        "AND consumed_at IS NULL AND one_time=0 AND suggestion_state IS NULL AND (?=0 OR confirmed=0) "
        "AND (expires_at IS NULL OR expires_at>?)",
        (confirmed_by, time.time(), principal, provenance, int(one_time), auth_id, int(one_time), time.time()),
    )
    return cursor.rowcount > 0


class MessageIdConflict(Exception):
    """同一 message_id 但内容摘要不同（F-007），调用方应返回 409。"""

    def __init__(self, message_id: str, existing_event_id: int):
        super().__init__(f"message_id 冲突：{message_id}")
        self.message_id = message_id
        self.existing_event_id = existing_event_id


def redact_payload(payload_text: str) -> str:
    """读取默认脱敏：只返回摘要与字段名，不返回正文（F-006）。

    放在 audit 模块，供 FastAPI 与 MCP（本地 stdio）共用，避免两套口径。
    """
    digest = "sha256:" + hashlib.sha256(
        (payload_text or "").encode("utf-8")).hexdigest()
    redacted = {
        "_redacted": True,
        "digest": digest,
        "fields": ["message.role", "message.content", "path"],
    }
    return json.dumps(redacted, ensure_ascii=False)


def _canonical_payload(text: str) -> str:
    """把 payload 字符串规范化为可比较形式；解析失败退回原串。"""
    try:
        return json.dumps(json.loads(text), sort_keys=True, ensure_ascii=False)
    except Exception:
        return str(text)


def _derive_message_id(ev, event_id: int) -> str:
    """M7：缺 message_id 时由服务端派生，串里带落库行号，避免同秒碰撞。"""
    msg = ev.payload.get("message") or {}
    role = str(msg.get("role") or "")
    content = str(msg.get("content") or "")
    timestamp = str(msg.get("timestamp") or ev.timestamp)
    raw = f"{role}|{content}|{timestamp}|{event_id}"
    return "m_" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


async def _ensure_columns(db: aiosqlite.Connection, table: str,
                          columns: dict[str, str]) -> None:
    """幂等补齐表列（旧库增量迁移用）。

    SQLite 的 ``ALTER TABLE ADD COLUMN`` 不支持 ``IF NOT EXISTS``，所以先读
    ``PRAGMA table_info`` 再逐列补齐；表名与列定义都来自本模块常量，不接受
    外部输入，f-string 拼 SQL 在这里是安全的。
    """
    existing = await _column_names(db, table)
    for name, ddl in columns.items():
        if name not in existing:
            await db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")


async def _backfill_path_canonical(db: aiosqlite.Connection) -> None:
    """为旧授权记录回填规范路径身份（只做一次，幂等）。

    M1a 口径：没有任务 ``client_os`` 时无法确定身份前缀，**不得默认 posix**，
    该行标 ``canonical_status='legacy'``，由裁决侧回退旧匹配逻辑；只有任务
    已登记操作系统、且路径可规范解析时才写 ``ok``。
    """
    cur = await db.execute(
        "SELECT id, task_id, path FROM task_authorizations WHERE path_canonical IS NULL"
    )
    rows = await cur.fetchall()
    if not rows:
        return

    task_cur = await db.execute("SELECT task_id, work_dir, client_os FROM tasks")
    tasks = {row[0]: (row[1], row[2]) for row in await task_cur.fetchall()}

    for auth_id, task_id, path in rows:
        task_info = tasks.get(task_id) if task_id else None
        os_family = normalize_os_family(task_info[1]) if task_info else None
        if not task_info or os_family is None:
            await db.execute(
                "UPDATE task_authorizations SET canonical_status='legacy' WHERE id=?",
                (auth_id,),
            )
            continue

        resolved = canonicalize(path, PathContext(
            os_family=os_family, workspace_root=task_info[0],
        ))
        if resolved.error_code or resolved.unresolved:
            await db.execute(
                "UPDATE task_authorizations SET canonical_status='legacy' WHERE id=?",
                (auth_id,),
            )
            continue

        await db.execute(
            "UPDATE task_authorizations SET path_canonical=?, canonical_status='ok', "
            "client_os=?, workspace_root=? WHERE id=?",
            (resolved.identity, os_family, task_info[0], auth_id),
        )


class AuditStore:
    """审计库封装。所有方法都是 async 的。"""

    def __init__(self, db_path: str):
        self.db_path = db_path

    async def init(self) -> None:
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        async with aiosqlite.connect(self.db_path) as db:
            # WAL：读不阻塞写；busy_timeout：并发写等待而不是立刻报 database is locked；
            # synchronous=NORMAL：WAL 下兼顾安全与写性能。
            await db.execute("PRAGMA journal_mode=WAL")
            await db.execute(f"PRAGMA busy_timeout={int(settings.tx_busy_timeout_ms)}")
            await db.execute("PRAGMA synchronous=NORMAL")
            from .permission_reviews import SCHEMA as review_schema

            from .policy import SCHEMA as policy_schema, initialize_policy

            from .preferences import SCHEMA as preference_schema
            from .suggestions import SCHEMA as suggestion_schema

            from .review_presets import SCHEMA as review_presets_schema

            from .integrity import REPORTING_SCHEMA
            from .operations import SCHEMA as operation_schema
            from .semantic_alerts import SCHEMA as semantic_schema
            from .file_rollbacks import SCHEMA as rollback_schema

            await db.executescript(_SCHEMA + review_schema + policy_schema + preference_schema
                                   + suggestion_schema + review_presets_schema + REPORTING_SCHEMA
                                   + operation_schema + semantic_schema + rollback_schema)
            await db.execute('BEGIN IMMEDIATE')
            await _ensure_columns(db, 'file_snapshots', {'before_state': "TEXT NOT NULL DEFAULT 'unavailable'"})
            await db.execute("UPDATE file_snapshots SET before_state='present' "
                             "WHERE before_state='unavailable' AND digest IS NOT NULL AND content IS NOT NULL")
            if 'audit_id' in await _column_names(db, 'denied_resolutions'):
                await db.execute('ALTER TABLE denied_resolutions RENAME TO denied_resolutions_legacy')
                await db.execute("""CREATE TABLE denied_resolutions (
                    denied_id INTEGER PRIMARY KEY,
                    status TEXT NOT NULL CHECK(status IN ('released','ignored')),
                    scope TEXT, reason TEXT, decided_by TEXT NOT NULL,
                    decided_at REAL NOT NULL, auth_id INTEGER
                )""")
                await db.execute("""INSERT INTO denied_resolutions
                    (denied_id,status,scope,decided_by,decided_at,auth_id)
                    SELECT audit_id,CASE action WHEN 'allow' THEN 'released' ELSE 'ignored' END,
                    CASE scope WHEN 'long_term' THEN 'long' ELSE scope END,principal,at,auth_id
                    FROM denied_resolutions_legacy""")
                await db.execute('DROP TABLE denied_resolutions_legacy')
            await initialize_policy(db)
            await _ensure_columns(db, 'approvals', {
                'target_type': "TEXT NOT NULL DEFAULT 'file'", 'request_digest': 'TEXT',
                'call_id': 'TEXT', 'command_basis': 'TEXT', 'consumed_at': 'REAL',
                'has_digest': 'INTEGER NOT NULL DEFAULT 0',
            })
            # The legacy file index also covered command targets. Split their identities.
            await db.execute('DROP INDEX IF EXISTS idx_approval_waiting')
            await db.execute(
                'CREATE UNIQUE INDEX IF NOT EXISTS idx_approval_waiting_file '
                'ON approvals(session_id,task_id,agent,operation,path_canonical) '
                "WHERE state='Waiting' AND target_type='file'"
            )
            await db.execute(
                'CREATE UNIQUE INDEX IF NOT EXISTS idx_approval_waiting_tool '
                "ON approvals(session_id,task_id,agent,tool,request_digest,COALESCE(call_id,'')) "
                "WHERE state='Waiting' AND target_type='tool'"
            )

            # 旧库增量补列：CREATE TABLE IF NOT EXISTS 不会给已存在的表加列，
            # 因此新列必须在这里逐列幂等补齐（不重建表、不删旧列）。
            await _ensure_columns(db, "events", {
                "admitted": "INTEGER NOT NULL DEFAULT 0",
                "message_id": "TEXT",
                "message_seq": "INTEGER",
                "prev_root": "TEXT",
                "event_id": "TEXT",
                "identity_source": "TEXT",
                "error_code": "TEXT",
                "client_os": "TEXT",
                "workspace_root": "TEXT",
            })
            await _ensure_columns(db, "snapshots", {"message_seq": "INTEGER"})
            await _ensure_columns(db, "audit_log", {
                "task_id": "TEXT",
                "permission_basis": "TEXT",
                "default_hit": "INTEGER NOT NULL DEFAULT 0",
                "authorization_source": "TEXT",
                "head_stage": "INTEGER",
                "head_version": "INTEGER",
                "root_version": "INTEGER",
                "message_seq": "INTEGER",
                "recorded_root_source": "TEXT",
                "error_code": "TEXT",
                "principal": "TEXT",
                "request_id": "TEXT",
                "redacted": "INTEGER DEFAULT 0",
            })
            await _ensure_columns(db, "tasks", {
                "created_at": "REAL",
                "client_os": "TEXT",
                "workspace_root": "TEXT",
            })
            await _ensure_columns(db, "task_permissions", {"updated_by": "TEXT", "updated_at": "REAL"})
            await _ensure_columns(db, "task_authorizations", {
                "session_id": "TEXT",
                "operation": "TEXT",
                "confirmed": "INTEGER NOT NULL DEFAULT 0",
                "confirmed_by": "TEXT",
                "confirmed_at": "REAL",
                "path_canonical": "TEXT",
                "canonical_status": "TEXT",
                "client_os": "TEXT",
                "workspace_root": "TEXT",
                "confirmation_provenance": "TEXT",
                "confirmed_by_principal": "TEXT",
                "one_time": "INTEGER NOT NULL DEFAULT 0",
                "consumed_at": "REAL",
                "suggestion_state": "TEXT",
                "grant_scope": "TEXT",
                "expires_at": "REAL",
            })
            await db.execute("UPDATE task_authorizations SET grant_scope='long' WHERE grant_scope='long_term'")
            await _ensure_columns(db, "session_bindings", {
                "bound_at": "REAL",
                "principal": "TEXT",
                "client_os": "TEXT",
                "workspace_root": "TEXT",
                "host": "TEXT",
                "conversation_title": "TEXT",
                "runtime_id": "TEXT",
                "runtime_active": "INTEGER",
            })
            # session_heads 是新表；补列用于兼容“早期版本已建表但缺字段”的开发库。
            await _ensure_columns(db, "session_heads", {
                "last_event_id": "INTEGER",
            })

            # 依赖新列的索引必须在补列之后创建：旧库在 executescript 阶段
            # 还没有这些列，提前建索引会报 "no such column"。
            await db.execute(
                "CREATE INDEX IF NOT EXISTS idx_events_session_seq "
                "ON events(session_id, message_seq)")
            await db.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_events_message_id "
                "ON events(session_id, message_id) "
                "WHERE message_id IS NOT NULL AND type='message_added'")
            await db.execute(
                "CREATE INDEX IF NOT EXISTS idx_audit_session_error "
                "ON audit_log(session_id, error_code)")
            await db.execute(
                "CREATE INDEX IF NOT EXISTS idx_authz_task_canonical "
                "ON task_authorizations(task_id, path_canonical)")

            await db.execute(
                "CREATE INDEX IF NOT EXISTS idx_audit_default_hits ON audit_log(task_id,id) WHERE default_hit=1")

            # 旧授权回填规范身份；无法确定 client_os 的行标 legacy（M1a）。
            await _backfill_path_canonical(db)

            await db.execute(
                "INSERT OR REPLACE INTO schema_meta(key,value) VALUES('schema_version','2')")
            await db.execute(
                "INSERT OR REPLACE INTO schema_meta(key,value) "
                "VALUES('algo_version','sha256-dup-odd-v1')")
            await db.commit()

    @staticmethod
    def _observation_key(ev, event_kind: str) -> str | None:
        # 许可重试必须重新裁决，只有带宿主调用标识的观测事件参与去重。
        if ev._permit_request or event_kind not in ("tool_result", "fs_write_intent"):
            return None
        call_id = ev.payload.get("call_id")
        if not isinstance(call_id, str) or not call_id.strip():
            return None
        path = ev.payload.get("path") if event_kind == "fs_write_intent" else None
        if event_kind == "fs_write_intent" and not isinstance(path, str):
            return None
        return json.dumps([call_id, path], ensure_ascii=False)

    async def apply_event(self, ev, verdict, admitted: bool, audit_rec,
                          tree_json: str | None = None, *,
                          authorization_id: int | None = None,
                          one_time_authorization_id: int | None = None,
                          command_approval: tuple[int, int] | None = None,
                          once_preference_id: int | None = None,
                          managed_suggestion_id: int | None = None,
                          alignment: dict | None = None) -> tuple[int, bool]:
        """单事务写入：events + admitted + head + audit + snapshot（F-010）。

        返回 ``(event_id, deduped)``：
        - `deduped=True` 表示同一 message_id、同一内容已存在，本次不追加；
        - 同 message_id 但内容不同 → ``MessageIdConflict``（调用方转 409）。
        其余语义：BEGIN IMMEDIATE、失败整体回滚、head 乐观校验、快照仅 admitted。
        """
        message_id = str(ev.payload.get("message_id") or "")
        event_kind = getattr(ev.type, "value", str(ev.type))
        observation_key = self._observation_key(ev, event_kind)
        async with aiosqlite.connect(self.db_path) as db:
            try:
                await db.execute("BEGIN IMMEDIATE")
                if observation_key is not None:
                    async with db.execute(
                        "SELECT id FROM events WHERE session_id=? AND agent=? AND type=? AND event_id=?",
                        (ev.session_id, ev.agent.value, event_kind, observation_key),
                    ) as cursor:
                        duplicate = await cursor.fetchone()
                    if duplicate:
                        await db.commit()
                        return int(duplicate[0]), True

                if command_approval is not None:
                    approval_id, version = command_approval
                    now = time.time()
                    replay = await db.execute(
                        "UPDATE approvals SET consumed_at=CASE WHEN scope='once' THEN ? ELSE NULL END "
                        "WHERE id=? AND state='Approved' AND target_type='tool' AND consumed_at IS NULL "
                        'AND expires_at>? AND session_id=? '
                        'AND EXISTS (SELECT 1 FROM session_bindings b WHERE b.session_id=approvals.session_id '
                        'AND b.task_id=approvals.task_id AND b.principal IS approvals.principal) '
                        'AND EXISTS (SELECT 1 FROM command_policy WHERE id=1 AND policy_version=?)',
                        (now, approval_id, now, ev.session_id, version),
                    )
                    if replay.rowcount != 1:
                        raise StoreBusyError('命令审批已使用或失效，请重新申请')

                if one_time_authorization_id is not None:
                    consumed = await db.execute(
                        "UPDATE task_authorizations SET consumed_at=? WHERE id=? "
                        "AND one_time=1 AND confirmed=1 AND consumed_at IS NULL "
                        "AND (expires_at IS NULL OR expires_at>?) "
                        "AND EXISTS (SELECT 1 FROM session_bindings b "
                        "WHERE b.session_id=task_authorizations.session_id "
                        "AND b.task_id=task_authorizations.task_id)",
                        (time.time(), one_time_authorization_id, time.time()))
                    if consumed.rowcount != 1:
                        raise StoreBusyError("本次授权已使用或失效，请重新申请")
                if managed_suggestion_id is not None:
                    async with db.execute(
                        "SELECT 1 FROM task_authorizations a JOIN session_bindings b "
                        "ON b.session_id=a.session_id AND b.task_id=a.task_id "
                        "WHERE a.id=? AND a.session_id=? AND a.confirmed=1 AND a.suggestion_state IS NULL",
                        (managed_suggestion_id, ev.session_id),
                    ) as active:
                        if await active.fetchone() is None:
                            raise StoreBusyError("建议授权已撤销或会话已变更，请重新申请")
                if once_preference_id is not None:
                    consumed = await db.execute(
                        "UPDATE preferences SET consumed_at=? WHERE id=? AND scope='once' AND consumed_at IS NULL "
                        "AND session_id=? AND EXISTS(SELECT 1 FROM session_bindings b "
                        "WHERE b.session_id=preferences.session_id AND b.task_id=preferences.task_id)",
                        (time.time(), once_preference_id, ev.session_id))
                    if consumed.rowcount != 1:
                        raise StoreBusyError("本次偏好已使用或失效，请重新申请")
                # F-007 幂等：同一会话 + 同一 message_id 只追加一次。
                if message_id and event_kind == "message_added":
                    dup_cur = await db.execute(
                        "SELECT id,payload FROM events WHERE session_id=? "
                        "AND message_id=? AND type='message_added' LIMIT 1",
                        (ev.session_id, message_id))
                    dup = await dup_cur.fetchone()
                    if dup is not None:
                        current = json.dumps(ev.payload, ensure_ascii=False)
                        if _canonical_payload(dup[1]) == _canonical_payload(current):
                            await db.commit()
                            return int(dup[0]), True
                        await db.rollback()
                        raise MessageIdConflict(message_id, int(dup[0]))

                from .file_rollbacks import record_evidence, without_snapshot_content

                stored_payload = without_snapshot_content(ev)
                cur = await db.execute(
                    "INSERT INTO events(session_id,agent,type,timestamp,payload,admitted,"
                    "client_os,workspace_root,message_id,event_id) VALUES(?,?,?,?,?,0,?,?,?,?)",
                    (ev.session_id, ev.agent.value, ev.type.value, ev.timestamp,
                     json.dumps(stored_payload, ensure_ascii=False),
                     getattr(ev, "client_os", None),
                     getattr(ev, "workspace_root", None),
                     message_id or None, observation_key),
                )
                event_id = cur.lastrowid

                # M7：缺 message_id 时服务端派生；串带落库行号，同秒同内容不碰撞。
                derived = None
                if not message_id and event_kind == "message_added":
                    derived = _derive_message_id(ev, event_id)
                    await db.execute(
                        "UPDATE events SET message_id=?, identity_source='server_derived' "
                        "WHERE id=?", (derived, event_id))

                if verdict.value != "block" and (alignment is not None or event_kind == "session_start"):
                    from .integrity import write_reporting

                    await write_reporting(db, ev, event_id, message_id or derived, alignment)

                if admitted:
                    await db.execute(
                        "UPDATE events SET admitted=1 WHERE id=?", (event_id,))
                    head_cur = await db.execute(
                        "SELECT head_stage,head_version,message_seq,root_hash,last_event_id,state "
                        "FROM session_heads WHERE session_id=?", (ev.session_id,))
                    head_row = await head_cur.fetchone()
                    seq_cur = await db.execute(
                        "SELECT COUNT(*) FROM events WHERE session_id=? "
                        "AND type='message_added' AND admitted=1", (ev.session_id,))
                    seq = (await seq_cur.fetchone())[0]
                    root = audit_rec.merkle_root or ""
                    now = time.time()
                    if head_row is None:
                        stage = int(seq == 1)
                        version = 1
                        await db.execute(
                            "INSERT INTO session_heads(session_id,head_stage,head_version,"
                            "message_seq,root_hash,algo_version,state,reconciled_at,"
                            "last_event_id,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                            (ev.session_id, stage, version, seq, root,
                             "sha256-dup-odd-v1", "ok", now, event_id, now),
                        )
                    else:
                        stage, old_version, old_seq, old_root, old_event, old_state = head_row
                        if (seq == 1 and old_version == 0 and old_seq == 0 and old_root == ""
                                and old_event is None and old_state in ("unknown", "ok")):
                            # Reconcile may have reserved an empty head before the first message.
                            stage = 1
                        version = old_version + 1
                        upd = await db.execute(
                            "UPDATE session_heads SET head_stage=?, head_version=?, message_seq=?, "
                            "root_hash=?, state='ok', last_event_id=?, updated_at=? "
                            "WHERE session_id=? AND head_version=?",
                            (stage, version, seq, root, event_id, now,
                             ev.session_id, old_version),
                        )
                        if upd.rowcount == 0:
                            raise StoreBusyError("head_version 冲突")
                    audit_rec.head_stage = stage
                    audit_rec.head_version = version
                    audit_rec.message_seq = seq

                audit_cursor = await db.execute(
                    "INSERT INTO audit_log(session_id,agent,type,timestamp,verdict,reason,"
                    "payload,merkle_root,task_id,permission_basis,authorization_source,"
                    "head_stage,head_version,root_version,message_seq,"
                    "recorded_root_source,error_code,principal,request_id,redacted,default_hit) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (audit_rec.session_id, audit_rec.agent.value,
                     audit_rec.type.value, audit_rec.timestamp,
                     audit_rec.verdict.value, audit_rec.reason,
                     json.dumps(without_snapshot_content(ev, audit_rec.payload), ensure_ascii=False),
                     audit_rec.merkle_root, audit_rec.task_id,
                     audit_rec.permission_basis,
                     audit_rec.authorization_source,
                     audit_rec.head_stage, audit_rec.head_version, None,
                     audit_rec.message_seq, audit_rec.recorded_root_source,
                     audit_rec.error_code, audit_rec.principal,
                     audit_rec.request_id, audit_rec.redacted, audit_rec.default_hit),
                )
                from .operations import write_evidence

                await write_evidence(
                    db, ev, event_id, audit_cursor.lastrowid, audit_rec,
                    approval_id=command_approval[0] if command_approval else None,
                    authorization_id=authorization_id,
                )
                await record_evidence(db, ev, event_id)
                if admitted and settings.semantic_alerts_enabled:
                    await db.execute(
                        "INSERT INTO semantic_alerts(alert_id,session_id,related_message_id,at) VALUES(?,?,?,?)",
                        (event_id, ev.session_id, message_id or derived, ev.timestamp),
                    )

                if admitted and tree_json is not None:
                    await db.execute(
                        "INSERT INTO snapshots(session_id,root_hash,tree_json,"
                        "created_at,trusted,message_seq) VALUES(?,?,?,?,0,?)",
                        (ev.session_id, audit_rec.merkle_root or "", tree_json,
                         time.time(), seq),
                    )
                await db.commit()
                return event_id, False
            except MessageIdConflict:
                raise
            except Exception:
                await db.rollback()
                raise

    async def insert_event(self, ev) -> int:
        async with aiosqlite.connect(self.db_path) as db:
            cur = await db.execute(
                "INSERT INTO events(session_id,agent,type,timestamp,payload,admitted,"
                "client_os,workspace_root) VALUES(?,?,?,?,?,0,?,?)",
                (ev.session_id, ev.agent.value, ev.type.value, ev.timestamp,
                 json.dumps(ev.payload, ensure_ascii=False),
                 getattr(ev, "client_os", None), getattr(ev, "workspace_root", None)),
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
                "payload,merkle_root,task_id,permission_basis,authorization_source,"
                "head_stage,head_version,root_version,message_seq,recorded_root_source,"
                "error_code,principal,request_id,redacted,default_hit) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (rec.session_id, rec.agent.value, rec.type.value, rec.timestamp,
                 rec.verdict.value, rec.reason,
                 json.dumps(rec.payload, ensure_ascii=False), rec.merkle_root,
                 rec.task_id, rec.permission_basis, rec.authorization_source,
                 getattr(rec, "head_stage", None),
                 getattr(rec, "head_version", None),
                 None,
                 getattr(rec, "message_seq", None),
                 getattr(rec, "recorded_root_source", None),
                 getattr(rec, "error_code", None),
                 getattr(rec, "principal", None),
                 getattr(rec, "request_id", None),
                 getattr(rec, "redacted", 0), rec.default_hit),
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

    async def insert_task(self, task_id: str, goal: str, work_dir: str,
                          client_os: str | None = None,
                          workspace_root: str | None = None) -> None:
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                "INSERT INTO tasks(task_id,goal,work_dir,created_at,client_os,workspace_root) "
                "VALUES(?,?,?,?,?,?)",
                (task_id, goal, work_dir, time.time(), client_os, workspace_root),
            )
            await db.commit()

    async def get_task(self, task_id: str) -> dict | None:
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute("SELECT * FROM tasks WHERE task_id=?", (task_id,))
            row = await cur.fetchone()
            return dict(row) if row else None

    async def insert_permission(self, task_id: str, path: str, level: str, *,
                                updated_by: str | None = None) -> int:
        async with aiosqlite.connect(self.db_path) as db:
            cur = await db.execute(
                "INSERT INTO task_permissions(task_id,path,level,updated_by,updated_at) VALUES(?,?,?,?,?)",
                (task_id, path, level, updated_by, time.time()),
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
                                   reason: str | None,
                                   legacy_auto_confirm: bool = False,
                                   path_canonical: str | None = None,
                                   client_os: str | None = None,
                                   workspace_root: str | None = None,
                                   confirmation_provenance: str | None = None) -> int:
        """写入一条授权记录（默认不自动确认）。

        M6 安全边界：`source="user"` 不再无条件置 confirmed=1。
        - 默认 `legacy_auto_confirm=False`：来源即便写成 user，也必须走
          `/confirm` 才能生效，生产路径不可能“自称用户即放行”；
        - 仅既有测试为保持历史断言显式传 True；该开关是兼容口，不是业务默认。

        F-009：`path_canonical` 在写入时由调用方用同一路径上下文算好，
        重放时与原始相对/绝对写法无关。
        """
        confirmed = 1 if (source == "user" and legacy_auto_confirm) else 0
        async with aiosqlite.connect(self.db_path) as db:
            cur = await db.execute(
                "INSERT INTO task_authorizations("
                "task_id,path,session_id,operation,source,reason,granted_at,confirmed,"
                "path_canonical,canonical_status,client_os,workspace_root,"
                "confirmation_provenance) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (task_id, path, session_id, operation, source, reason, time.time(),
                 confirmed, path_canonical, "ok" if path_canonical else None,
                 client_os, workspace_root, confirmation_provenance),
            )
            await db.commit()
            return cur.lastrowid  # type: ignore[return-value]

    # ---- 指令状态机（F-011 / T-310） ----

    async def insert_instruction(self, instruction_id: str, agent: str,
                                 action: str, scope: str, args: dict,
                                 principal: str | None = None) -> None:
        """落一条 accepted 指令；调用方必须在能力/连接校验通过后调用。"""
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                "INSERT INTO instructions(instruction_id,agent,action,scope,args,"
                "state,principal,created_at) VALUES(?,?,?,?,?,'accepted',?,?)",
                (instruction_id, agent, action, scope,
                 json.dumps(args, ensure_ascii=False), principal, time.time()),
            )
            await db.commit()

    async def mark_instruction_sent(self, instruction_id: str) -> bool:
        """accepted -> sent；已不是 accepted 时不覆盖（幂等）。"""
        async with aiosqlite.connect(self.db_path) as db:
            cur = await db.execute(
                "UPDATE instructions SET state='sent', sent_at=? "
                "WHERE instruction_id=? AND state='accepted'",
                (time.time(), instruction_id),
            )
            await db.commit()
            return cur.rowcount > 0

    async def finalize_instruction(self, instruction_id: str, state: str,
                                   reason: str | None = None,
                                   error_code: str | None = None) -> str:
        """终态收口：executed / failed / timeout。

        返回：updated | late_ack | orphan | idempotent
        - 未知 id → orphan（调用方写 orphan 审计）；
        - 已终态再 ack → late_ack（保留原状态，只记迟到）。
        """
        if state not in ("executed", "failed", "timeout"):
            raise ValueError(f"非法终态：{state}")
        async with aiosqlite.connect(self.db_path) as db:
            cur = await db.execute(
                "SELECT state FROM instructions WHERE instruction_id=?",
                (instruction_id,))
            row = await cur.fetchone()
            if row is None:
                return "orphan"
            if row[0] in ("executed", "failed", "timeout"):
                await db.execute(
                    "UPDATE instructions SET late_ack=late_ack+1 "
                    "WHERE instruction_id=?", (instruction_id,))
                await db.commit()
                return "late_ack"
            upd = await db.execute(
                "UPDATE instructions SET state=?, reason=?, error_code=?, "
                "finalized_at=? WHERE instruction_id=? AND state IN ('accepted','sent')",
                (state, reason, error_code, time.time(), instruction_id),
            )
            await db.commit()
            if upd.rowcount == 0:
                return "idempotent"
            return "updated"

    async def get_instruction(self, instruction_id: str) -> dict | None:
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute(
                "SELECT * FROM instructions WHERE instruction_id=?",
                (instruction_id,))
            row = await cur.fetchone()
            return dict(row) if row else None

    async def expire_instructions(self, timeout_ms: int) -> int:
        """把超时仍未回执的 accepted/sent 置为 timeout；返回条数。"""
        cutoff = time.time() - max(timeout_ms, 1) / 1000
        async with aiosqlite.connect(self.db_path) as db:
            cur = await db.execute(
                "UPDATE instructions SET state='timeout', finalized_at=? "
                "WHERE state IN ('accepted','sent') AND created_at < ?",
                (time.time(), cutoff),
            )
            await db.commit()
            return cur.rowcount

    # ---- 完整性头（F-004 / M5） ----

    async def insert_admin_audit(self, principal: str, action: str, target: str,
                                 request_digest: str | None = None,
                                 result: str = "ok",
                                 error_code: str | None = None) -> int:
        """管理面操作审计（只增不改不删）。F-006：敏感读取必须留痕。"""
        async with aiosqlite.connect(self.db_path) as db:
            cur = await db.execute(
                "INSERT INTO admin_audit(principal,action,target,request_digest,"
                "result,error_code,at) VALUES(?,?,?,?,?,?,?)",
                (principal, action, target, request_digest, result,
                 error_code, time.time()),
            )
            await db.commit()
            return cur.lastrowid  # type: ignore[return-value]

    async def get_head(self, session_id: str) -> dict | None:
        """读取会话完整性头；无记录返回 None（首次访问会惰性建立）。"""
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute(
                "SELECT * FROM session_heads WHERE session_id=?", (session_id,))
            row = await cur.fetchone()
            return dict(row) if row else None

    async def upsert_head(self, session_id: str, *, head_stage: int,
                          head_version: int, message_seq: int, root_hash: str,
                          state: str, algo_version: str = "sha256-dup-odd-v1",
                          trusted_root_hash: str | None = None,
                          reconciled_at: float | None = None,
                          last_event_id: int | None = None,
                          root_version: int | None = None) -> dict:
        """写入/更新完整性头。head_version 只在消息追加时递增，reconcile 不重置。"""
        now = time.time()
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                "INSERT INTO session_heads(session_id,head_stage,head_version,message_seq,"
                "root_hash,algo_version,state,trusted_root_hash,reconciled_at,last_event_id,"
                "root_version,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(session_id) DO UPDATE SET "
                "head_stage=excluded.head_stage, head_version=excluded.head_version, "
                "message_seq=excluded.message_seq, root_hash=excluded.root_hash, "
                "algo_version=excluded.algo_version, state=excluded.state, "
                "trusted_root_hash=COALESCE(session_heads.trusted_root_hash, "
                "excluded.trusted_root_hash), "
                "reconciled_at=excluded.reconciled_at, "
                "last_event_id=excluded.last_event_id, "
                "root_version=excluded.root_version, updated_at=excluded.updated_at",
                (session_id, head_stage, head_version, message_seq, root_hash,
                 algo_version, state, trusted_root_hash, reconciled_at,
                 last_event_id, root_version, now),
            )
            await db.commit()
        head = await self.get_head(session_id)
        assert head is not None
        return head

    async def mark_tampered(self, session_id: str, evidence: str = "") -> None:
        """把会话标记为篡改；状态单调，不因自动核对成功而被洗白。"""
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                "UPDATE session_heads SET state='tampered', reconciled_at=?, updated_at=? "
                "WHERE session_id=?",
                (time.time(), time.time(), session_id),
            )
            await db.commit()

    async def list_sessions(self) -> list[str]:
        """列出有事件的会话，供启动核对遍历。"""
        async with aiosqlite.connect(self.db_path) as db:
            cur = await db.execute("SELECT DISTINCT session_id FROM events")
            rows = await cur.fetchall()
            return [r[0] for r in rows]

    async def list_authorizations(self, task_id: str) -> list[dict]:
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute(
                "SELECT * FROM task_authorizations WHERE task_id=? ORDER BY id ASC", (task_id,)
            )
            rows = await cur.fetchall()
            return [dict(r) for r in rows]

    async def get_authorization(self, auth_id: int) -> dict | None:
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute(
                "SELECT * FROM task_authorizations WHERE id=?", (auth_id,)
            )
            row = await cur.fetchone()
            return dict(row) if row else None

    async def confirm_authorization(self, auth_id: int, confirmed_by: str,
                                    *, confirmed_by_principal: str | None = None,
                                    confirmation_provenance: str | None = None,
                                    one_time: bool = False) -> bool:
        """确认授权：confirmed_by 为空时拒绝落库并返回 False（spec 5.2.3-2）。

        F-003：`confirmed_by_principal` 记录可信主体（来自凭证），
        `confirmed_by` 只作展示；`confirmation_provenance` 区分
        `endpoint`（split，主体派生）与 `legacy_body`（single，请求体）。
        """
        if not confirmed_by:
            return False
        async with aiosqlite.connect(self.db_path) as db:
            changed = await mark_authorization_confirmed(
                db, auth_id, confirmed_by, confirmed_by_principal, confirmation_provenance, one_time,
            )
            await db.commit()
            return changed

    async def reject_authorization(self, auth_id: int) -> None:
        """拒绝授权：作废该记录（删除方案，design 允许）。"""
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute("DELETE FROM task_authorizations WHERE id=?", (auth_id,))
            await db.commit()

    async def delete_task(self, task_id: str) -> bool:
        """删除任务及其权限/授权/绑定（应用层级联）。

        返回 False 表示任务不存在（端点转 404）；整个过程单事务，失败不留半删状态。
        """
        async with aiosqlite.connect(self.db_path) as db:
            try:
                await db.execute("BEGIN IMMEDIATE")
                cur = await db.execute(
                    "SELECT 1 FROM tasks WHERE task_id=?", (task_id,))
                if (await cur.fetchone()) is None:
                    await db.rollback()
                    return False
                await db.execute(
                    "DELETE FROM task_permissions WHERE task_id=?", (task_id,))
                await db.execute(
                    "DELETE FROM task_authorizations WHERE task_id=?", (task_id,))
                await db.execute(
                    "UPDATE approvals SET state='Cancelled',decided_at=? "
                    "WHERE task_id=? AND state='Waiting'", (time.time(), task_id))
                await db.execute(
                    "DELETE FROM session_bindings WHERE task_id=?", (task_id,))
                await db.execute("DELETE FROM automation_boundaries WHERE task_id=?", (task_id,))
                await db.execute("DELETE FROM preferences WHERE task_id=?", (task_id,))
                for table in ('planning_records', 'planning_cases', 'verification_cases',
                              'verification_audit', 'verification_profiles', 'verification_splits',
                              'verification_shadow_profiles', 'verification_recheck_streams'):
                    cur = await db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,))
                    if await cur.fetchone():
                        await db.execute(f"DELETE FROM {table} WHERE task_id=?", (task_id,))
                await db.execute("DELETE FROM tasks WHERE task_id=?", (task_id,))
                await db.commit()
                return True
            except Exception:
                await db.rollback()
                raise

    async def bind_session(self, session_id: str, task_id: str,
                           principal: str | None = None,
                           client_os: str | None = None,
                           workspace_root: str | None = None,
                           host: str | None = None, *, restrict_owner: bool = False,
                           conversation_title: str | None = None,
                           runtime_id: str | None = None) -> bool:
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute("BEGIN IMMEDIATE")
            old = await (await db.execute(
                "SELECT task_id,principal,runtime_id,runtime_active FROM session_bindings WHERE session_id=?",
                (session_id,),
            )).fetchone()
            if old and old[2] and not runtime_id and restrict_owner and (
                    old[0] != task_id or (restrict_owner and old[1] != principal)):
                await db.rollback()
                return False
            cursor = await db.execute(
                "INSERT INTO session_bindings(session_id,task_id,bound_at,principal,client_os,"
                "workspace_root,host,conversation_title,runtime_id,runtime_active) VALUES(?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(session_id) DO UPDATE SET "
                "runtime_id=coalesce(excluded.runtime_id,session_bindings.runtime_id),"
                "runtime_active=coalesce(excluded.runtime_active,session_bindings.runtime_active),"
                "task_id=excluded.task_id,bound_at=excluded.bound_at,principal=excluded.principal,"
                "client_os=excluded.client_os,workspace_root=excluded.workspace_root,host=excluded.host, "
                "conversation_title=CASE WHEN session_bindings.task_id=excluded.task_id "
                "AND session_bindings.principal IS excluded.principal "
                "THEN coalesce(excluded.conversation_title,session_bindings.conversation_title) "
                "ELSE excluded.conversation_title END "
                "WHERE ?=0 OR session_bindings.principal=excluded.principal OR "
                "(session_bindings.principal IS NULL AND session_bindings.task_id=excluded.task_id)",
                (session_id, task_id, time.time(), principal, client_os, workspace_root,
                 host, conversation_title, runtime_id, 1 if runtime_id else None, int(restrict_owner)),
            )
            updated = cursor.rowcount == 1
            if updated:
                if old and (old[:2] != (task_id, principal) or (runtime_id and old[2] != runtime_id)):
                    await self._expire_session_grants(db, session_id)
                await db.execute(
                    "UPDATE approvals SET state='Cancelled',decided_at=? "
                    "WHERE session_id=? AND state='Waiting' AND (task_id<>? OR principal IS NOT ?)",
                    (time.time(), session_id, task_id, principal),
                )
            await db.commit()
            return updated

    async def end_runtime(self, session_id: str, runtime_id: str) -> bool:
        async with aiosqlite.connect(self.db_path) as db:
            async with db.execute(
                "UPDATE session_bindings SET runtime_active=0 "
                "WHERE session_id=? AND runtime_id=? AND runtime_active=1",
                (session_id, runtime_id),
            ) as cursor:
                ended = cursor.rowcount == 1
            if ended:
                await self._expire_session_grants(db, session_id)
            await db.commit()
            return ended

    @staticmethod
    async def _expire_session_grants(db, session_id):
        await db.execute(
            "UPDATE task_authorizations SET confirmed=0, expires_at=? WHERE session_id=? AND grant_scope IN ('once','session')",
            (time.time(), session_id),
        )
        await db.execute(
            "UPDATE approvals SET state='Cancelled', decided_at=? "
            "WHERE session_id=? AND state IN ('Waiting','Approved') AND consumed_at IS NULL",
            (time.time(), session_id),
        )

    async def get_binding(self, session_id: str) -> dict | None:
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute(
                "SELECT * FROM session_bindings WHERE session_id=?", (session_id,)
            )
            row = await cur.fetchone()
            return dict(row) if row else None
