"""F-004 / F-009：迁移 v2 幂等、表结构与 path_canonical 回填测试。

覆盖：
- 两次 init 幂等，新表/新列稳定存在；
- WAL 生效；
- 任务有 client_os 时，相对授权可回填为规范身份（win32://...）；
- 任务无 client_os 时不得默认 posix，标 canonical_status=legacy；
- session_heads 具备 head_stage/head_version/last_event_id 等列。
"""
import sqlite3

from _sandbox_loop import run

from app.audit import AuditStore


def test_migration_v2_idempotent_and_backfill(tmp_path):
    run(_migrate(str(tmp_path / "db.sqlite")))


async def _migrate(db_path):
    store = AuditStore(db_path)
    await store.init()
    await store.init()  # 幂等

    conn = sqlite3.connect(db_path)
    tables = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    for name in ("session_heads", "schema_meta", "admin_audit"):
        assert name in tables

    heads = {r[1] for r in conn.execute("PRAGMA table_info(session_heads)")}
    for name in ("head_stage", "head_version", "message_seq", "root_hash",
                 "algo_version", "state", "last_event_id"):
        assert name in heads

    auth_cols = {r[1] for r in conn.execute("PRAGMA table_info(task_authorizations)")}
    for name in ("path_canonical", "canonical_status", "client_os",
                 "workspace_root", "confirmation_provenance",
                 "confirmed_by_principal"):
        assert name in auth_cols

    journal = conn.execute("PRAGMA journal_mode").fetchone()[0]
    assert journal.lower() == "wal"

    # 场景 1：任务有 client_os → 回填 ok
    await store.insert_task("t-1", "goal", "C:\\work", client_os="windows")
    # 场景 2：任务无 client_os → 不得默认 posix，标 legacy
    await store.insert_task("t-2", "goal", "/repo")

    conn.execute(
        "INSERT INTO task_authorizations(task_id,path,session_id,operation,"
        "source,confirmed) VALUES('t-1','notes.txt','s-1','write',"
        "'agent_suggestion',1)")
    conn.execute(
        "INSERT INTO task_authorizations(task_id,path,session_id,operation,"
        "source,confirmed) VALUES('t-2','README.md','s-2','write',"
        "'agent_suggestion',1)")
    conn.commit()
    conn.close()

    await store.init()  # 触发回填

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    rows = {r["task_id"]: dict(r) for r in conn.execute(
        "SELECT task_id,path_canonical,canonical_status FROM task_authorizations")}
    assert rows["t-1"]["path_canonical"] == "win32://c:/work/notes.txt"
    assert rows["t-1"]["canonical_status"] == "ok"
    assert rows["t-2"]["canonical_status"] == "legacy"

    # 回滚脚本可执行：删表后重新 init 可恢复
    conn.execute("DROP TABLE IF EXISTS session_heads")
    conn.commit()
    conn.close()
    await store.init()
    conn = sqlite3.connect(db_path)
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='session_heads'"
    ).fetchone()
    assert exists is not None
    conn.close()