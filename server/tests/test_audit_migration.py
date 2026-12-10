"""旧库迁移与授权确认存储回归测试。

覆盖：旧库缺列幂等补齐、存量行安全默认（confirmed=0 / session_id / operation 为空）、
迁移幂等、授权确认/拒绝/查询存储方法。
"""
import sqlite3

import aiosqlite
from _sandbox_loop import run

from app.audit import AuditStore

LEGACY_SCHEMA = """
CREATE TABLE task_authorizations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT,
    path TEXT NOT NULL,
    source TEXT NOT NULL CHECK(source IN ('user','agent_suggestion')),
    reason TEXT,
    granted_at REAL
);
"""


def _legacy_db(path):
    conn = sqlite3.connect(path)
    conn.executescript(LEGACY_SCHEMA)
    conn.execute(
        "INSERT INTO task_authorizations(task_id,path,source,reason,granted_at) "
        "VALUES(?,?,?,?,?)", ("t-1", "/repo/a.py", "user", "旧记录", 1.0))
    conn.commit()
    conn.close()


async def _columns(db_path, table):
    async with aiosqlite.connect(db_path) as db:
        cur = await db.execute(f"PRAGMA table_info({table})")
        rows = await cur.fetchall()
        return {r[1] for r in rows}


def test_legacy_migration_backfills_columns(tmp_path):
    db_path = str(tmp_path / "db.sqlite")
    _legacy_db(db_path)
    run(_migrate_and_assert(db_path))


async def _migrate_and_assert(db_path):
    store = AuditStore(db_path)
    await store.init()

    cols = await _columns(db_path, "task_authorizations")
    for col in ("session_id", "operation", "confirmed", "confirmed_by", "confirmed_at"):
        assert col in cols

    auths = await store.list_authorizations("t-1")
    assert len(auths) == 1
    assert auths[0]["confirmed"] == 0
    assert auths[0]["session_id"] is None
    assert auths[0]["operation"] is None

    # 幂等：再次 init 不报错、列不重复
    await store.init()
    cols2 = await _columns(db_path, "task_authorizations")
    assert cols2 == cols


LEGACY_TASKS_SCHEMA = """
CREATE TABLE tasks (
    task_id TEXT PRIMARY KEY,
    goal TEXT NOT NULL,
    work_dir TEXT NOT NULL
);
CREATE TABLE session_bindings (
    session_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL
);
"""


def _legacy_tasks_db(path):
    conn = sqlite3.connect(path)
    conn.executescript(LEGACY_TASKS_SCHEMA)
    conn.execute(
        "INSERT INTO tasks(task_id,goal,work_dir) VALUES(?,?,?)",
        ("t-1", "goal", "/repo"))
    conn.execute(
        "INSERT INTO session_bindings(session_id,task_id) VALUES(?,?)",
        ("s-1", "t-1"))
    conn.commit()
    conn.close()


def test_migration_tasks_session_bindings(tmp_path):
    db_path = str(tmp_path / "db.sqlite")
    _legacy_tasks_db(db_path)
    run(_migrate_tasks_and_assert(db_path))


async def _migrate_tasks_and_assert(db_path):
    store = AuditStore(db_path)
    await store.init()

    task_cols = await _columns(db_path, "tasks")
    assert "created_at" in task_cols
    binding_cols = await _columns(db_path, "session_bindings")
    assert "bound_at" in binding_cols

    task = await store.get_task("t-1")
    assert task is not None
    assert task["created_at"] is None

    binding = await store.get_binding("s-1")
    assert binding is not None
    assert binding["bound_at"] is None

    # 幂等：再次 init 不报错、列集合不变
    await store.init()
    assert (await _columns(db_path, "tasks")) == task_cols
    assert (await _columns(db_path, "session_bindings")) == binding_cols


def test_confirm_reject_storage(tmp_path):
    run(_confirm_reject(tmp_path))


async def _confirm_reject(tmp_path):
    store = AuditStore(str(tmp_path / "db.sqlite"))
    await store.init()

    uid = await store.insert_authorization("t-1", "/repo/a.py", "s-1", "write", "user", "人工",
                                           legacy_auto_confirm=True)
    sid = await store.insert_authorization("t-1", "/repo/b.py", "s-1", "write",
                                           "agent_suggestion", "建议")

    assert (await store.get_authorization(uid))["confirmed"] == 1
    assert (await store.get_authorization(sid))["confirmed"] == 0

    # confirm 缺 confirmed_by 返回 False，不落库
    assert await store.confirm_authorization(sid, "") is False
    assert (await store.get_authorization(sid))["confirmed"] == 0

    # confirm 写入确认者/时间
    assert await store.confirm_authorization(sid, "operator-1") is True
    confirmed = await store.get_authorization(sid)
    assert confirmed["confirmed"] == 1
    assert confirmed["confirmed_by"] == "operator-1"
    assert confirmed["confirmed_at"] is not None

    # reject 仅待处理可删；已批准的拒绝被拒（先到者为准，P3）
    assert await store.reject_authorization(sid) is False
    assert (await store.get_authorization(sid))["confirmed"] == 1
    rid = await store.insert_authorization("t-1", "/repo/c.py", "s-1", "write",
                                           "agent_suggestion", "待拒")
    assert await store.reject_authorization(rid) is True
    assert await store.get_authorization(rid) is None

    # 不存在 id 返回 None
    assert await store.get_authorization(9999) is None