"""F-015：REST 缺字段拒绝审计测试。

覆盖：
- /events 的 RequestValidationError 仍返回 422；
- 同时写一条 event_rejected 管理审计（error_code=E_EVENT_MISSING_FIELD）；
- 非 /events 路径不写该审计。
"""
import sqlite3

from fastapi.exceptions import RequestValidationError
from starlette.requests import Request

from _sandbox_loop import run

from app.audit import AuditStore

import app.main as m


def test_event_validation_rejection_is_audited(tmp_path):
    run(_go(tmp_path))


async def _go(tmp_path):
    db_path = str(tmp_path / "db.sqlite")
    store = AuditStore(db_path)
    await store.init()
    old_store = m.store
    m.store = store
    try:
        errors = [{
            "loc": ("body", "timestamp"),
            "msg": "field required",
            "type": "missing",
        }]
        exc = RequestValidationError(errors)

        request = Request({
            "type": "http", "method": "POST", "path": "/events",
            "headers": [], "query_string": b"", "scheme": "http",
            "server": ("test", 80),
        })
        response = await m._event_validation_handler(request, exc)
        assert response.status_code == 422

        conn = sqlite3.connect(db_path)
        rows = list(conn.execute(
            "SELECT action, result, error_code FROM admin_audit"))
        conn.close()
        assert ("event_rejected", "invalid", "E_EVENT_MISSING_FIELD") in rows

        # 非 /events 不写
        other = Request({
            "type": "http", "method": "POST", "path": "/tasks",
            "headers": [], "query_string": b"", "scheme": "http",
            "server": ("test", 80),
        })
        await m._event_validation_handler(other, exc)
        conn = sqlite3.connect(db_path)
        count = conn.execute(
            "SELECT COUNT(*) FROM admin_audit WHERE action='event_rejected'"
        ).fetchone()[0]
        conn.close()
        assert count == 1
    finally:
        m.store = old_store