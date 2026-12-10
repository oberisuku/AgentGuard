"""T02 被拒清单聚合 + 作用域放行 回归测试（临时库 + 进程内 ASGI，无 socket）。

覆盖：分页/筛选/总数、幂等重复 409、四种作用域实际生效与范围外不生效、
单次原子消费、过期/撤销/已消费不放行、越界不可放行、鉴权、审计可追溯。
"""
import json
from dataclasses import replace

from _sandbox_loop import run

import httpx
import aiosqlite

import app.main as m
import app.interaction as interaction
from app.audit import AuditStore
from app.auth import Principal
from app.hub import HubManager
from app.lease import LeaseStore
from app.models import AgentSource, AuditRecord, Event, EventType, Verdict
from app.permission import PermissionService

CTX = {"client_os": "posix", "workspace_root": "/repo"}


async def _setup(tmp_path):
    db = str(tmp_path / "db.sqlite")
    st = AuditStore(db)
    await st.init()
    async with aiosqlite.connect(db) as d:
        await d.executescript(interaction.SCHEMA)
        await d.execute("UPDATE tasks SET client_os='posix', workspace_root='/repo' "
                        "WHERE task_id='t'")
        await d.commit()
    m.store = st
    m.permission_service = PermissionService(st)
    if not await st.get_task("t"):
        await st.insert_task("t", "g", "/repo")
        async with aiosqlite.connect(db) as d:
            await d.execute("UPDATE tasks SET client_os='posix', workspace_root='/repo' "
                            "WHERE task_id='t'")
            await d.commit()
    await st.bind_session("s1", "t")
    await st.bind_session("s2", "t")
    return st, db


async def _add_block(st, path, operation="write"):
    rec = AuditRecord(session_id="s1", agent=AgentSource.DSH, type=EventType.FILE_EDITED,
                      timestamp=1.0, verdict=Verdict.BLOCK, reason="当前路径规则禁止此操作",
                      payload={"path": path, "operation": operation, "tool": "write"},
                      merkle_root=None)
    return await st.insert_audit(rec)


def _admin():
    return {"X-AgentGuard-Token": m.settings.auth_token}


async def _check(session, path):
    return await m.permission_service.check(
        "write", path, session, request_ctx=CTX, strict=True, permit_request=True)


def test_denied_paging_filter_and_duplicate(tmp_path):
    run(_paging_filter_duplicate(tmp_path))


async def _paging_filter_duplicate(tmp_path):
    st, db = await _setup(tmp_path)
    p1 = await _add_block(st, "/repo/a.py")
    p2 = await _add_block(st, "/repo/b.py")
    tr = httpx.ASGITransport(app=m.app)
    async with httpx.AsyncClient(transport=tr, base_url="http://t02") as c:
        r = await c.get("/denied?state=pending&limit=1&offset=0", headers=_admin())
        assert r.status_code == 200
        assert r.headers["X-Total-Count"] == "2"
        assert len(r.json()) == 1
        assert (await c.post(f"/denied/{p1}/resolve", headers=_admin(),
                             json={"action": "ignore"})).status_code == 200
        pend = await c.get("/denied?state=pending", headers=_admin())
        assert [x["id"] for x in pend.json()] == [p2]
        assert pend.headers["X-Total-Count"] == "1"
        done = await c.get("/denied?state=resolved", headers=_admin())
        assert [x["id"] for x in done.json()] == [p1]
        dup = await c.post(f"/denied/{p1}/resolve", headers=_admin(),
                           json={"action": "ignore"})
        assert dup.status_code == 409
        assert dup.json()["detail"] == "E_ALREADY_RESOLVED"
        # 未认证不可查看/处理
        assert (await c.get("/denied")).status_code == 401
        assert (await c.post(f"/denied/{p2}/resolve",
                             json={"action": "ignore"})).status_code == 401


def test_scopes_and_consumption_expiry_revoke(tmp_path):
    run(_scopes(tmp_path))


async def _scopes(tmp_path):
    st, db = await _setup(tmp_path)
    tr = httpx.ASGITransport(app=m.app)
    async with httpx.AsyncClient(transport=tr, base_url="http://t02") as c:
        async def resolve(path, scope):
            aid = await _add_block(st, path)
            r = await c.post(f"/denied/{aid}/resolve", headers=_admin(),
                             json={"action": "allow", "scope": scope})
            assert r.status_code == 200, r.text
            return r.json()["auth_id"]

        # 本会话：仅 s1 生效
        await resolve("/repo/s.py", "session")
        assert (await _check("s1", "/repo/s.py")).decision == "allow"
        assert (await _check("s2", "/repo/s.py")).decision == "deny"
        # 本任务：同任务任意会话生效
        await resolve("/repo/t.py", "task")
        assert (await _check("s1", "/repo/t.py")).decision == "allow"
        assert (await _check("s2", "/repo/t.py")).decision == "allow"
        # 长期：同任务任意会话生效
        await resolve("/repo/l.py", "long_term")
        assert (await _check("s2", "/repo/l.py")).decision == "allow"
        # 仅本次：真实裁决命中一次性授权
        once = await resolve("/repo/o.py", "once")
        d = await _check("s1", "/repo/o.py")
        assert d.decision == "allow" and d.one_time_authorization_id == once
        # 原子消费：一次成功、二次冲突
        ev = Event(session_id="s1", agent=AgentSource.DSH, type=EventType.FILE_EDITED,
                   timestamp=2.0, payload={"path": "/repo/o.py", "operation": "write"})
        rec = AuditRecord(session_id="s1", agent=AgentSource.DSH, type=EventType.FILE_EDITED,
                          timestamp=2.0, verdict=Verdict.OK, reason="", payload=ev.payload,
                          merkle_root=None)
        await st.apply_event(ev, Verdict.OK, False, rec, None,
                             one_time_authorization_id=once)
        assert (await st.get_authorization(once))["consumed_at"] is not None
        consumed_again = False
        try:
            await st.apply_event(ev, Verdict.OK, False, rec, None,
                                 one_time_authorization_id=once)
        except Exception:
            consumed_again = True
        assert consumed_again
        # 已消费不再放行
        assert (await _check("s1", "/repo/o.py")).decision == "deny"
        # 过期不再放行
        exp = await resolve("/repo/e.py", "once")
        async with aiosqlite.connect(db) as d2:
            await d2.execute("UPDATE task_authorizations SET expires_at=1.0 WHERE id=?", (exp,))
            await d2.commit()
        assert (await _check("s1", "/repo/e.py")).decision == "deny"
        # 撤销不再放行
        rev = await resolve("/repo/r.py", "once")
        assert (await c.post(f"/tasks/t/authorizations/{rev}/revoke",
                             headers=_admin())).status_code == 200
        assert (await _check("s1", "/repo/r.py")).decision == "deny"


async def _resolve(c, st, path, scope):
    aid = await _add_block(st, path)
    r = await c.post(f"/denied/{aid}/resolve", headers=_admin(),
                     json={"action": "allow", "scope": scope})
    assert r.status_code == 200, r.text
    return r.json()["auth_id"]


def test_session_end_invalidates_session_scope_only(tmp_path):
    run(_session_end(tmp_path))


async def _session_end(tmp_path):
    """SESSION_END 仅失效本会话 session 级授权；task/long_term 不受误伤（经真实事件入口）。"""
    st, db = await _setup(tmp_path)
    tr = httpx.ASGITransport(app=m.app)
    async with httpx.AsyncClient(transport=tr, base_url="http://t02") as c:
        sid_auth = await _resolve(c, st, "/repo/s.py", "session")
        task_auth = await _resolve(c, st, "/repo/t.py", "task")
        long_auth = await _resolve(c, st, "/repo/l.py", "long_term")
        assert (await _check("s1", "/repo/s.py")).decision == "allow"
        r = await c.post("/events", headers=_admin(), json={
            "session_id": "s1", "agent": "dsh", "type": "session_end",
            "timestamp": 5.0, "payload": {}})
        assert r.status_code == 200, r.text
        assert await st.authorization_status(sid_auth) == "expired"
        assert await st.authorization_status(task_auth) == "confirmed"
        assert await st.authorization_status(long_auth) == "confirmed"
        # 经实际许可裁决路径验证：session 级不再放行，其余作用域仍放行
        assert (await _check("s1", "/repo/s.py")).decision == "deny"
        assert (await _check("s1", "/repo/t.py")).decision == "allow"
        assert (await _check("s1", "/repo/l.py")).decision == "allow"
    async with aiosqlite.connect(db) as d:
        rows = await (await d.execute(
            "SELECT result FROM admin_audit "
            "WHERE action='session_authorizations_invalidated'")).fetchall()
    assert any(r[0] == "count:1" for r in rows)


def test_rebind_task_switch_invalidates_session_scope(tmp_path):
    run(_rebind(tmp_path))


async def _rebind(tmp_path):
    """任务切换失效旧会话级授权；同任务重绑不失效；task/long_term 不受影响。"""
    st, db = await _setup(tmp_path)
    await st.insert_task("t2", "g2", "/repo", client_os="posix", workspace_root="/repo")
    tr = httpx.ASGITransport(app=m.app)
    async with httpx.AsyncClient(transport=tr, base_url="http://t02") as c:
        sid_auth = await _resolve(c, st, "/repo/s.py", "session")
        task_auth = await _resolve(c, st, "/repo/t.py", "task")
        # 同任务重绑：不失效
        r = await c.post("/sessions/s1/bind", headers=_admin(), json={"task_id": "t"})
        assert r.status_code == 200, r.text
        assert await st.authorization_status(sid_auth) == "confirmed"
        # 切换任务：旧会话级授权失效
        r = await c.post("/sessions/s1/bind", headers=_admin(),
                         json={"task_id": "t2", "client_os": "posix",
                               "workspace_root": "/repo"})
        assert r.status_code == 200, r.text
        assert await st.authorization_status(sid_auth) == "expired"
        assert await st.authorization_status(task_auth) == "confirmed"
        assert (await _check("s1", "/repo/s.py")).decision == "deny"
    async with aiosqlite.connect(db) as d:
        rows = await (await d.execute(
            "SELECT result FROM admin_audit "
            "WHERE action='session_rebind_invalidated'")).fetchall()
    assert any(r[0] == "count:1" for r in rows)


def test_denied_detail_permission_and_view_audit(tmp_path):
    run(_detail(tmp_path))


async def _detail(tmp_path):
    """列表默认脱敏；管理员带 include_targets 取实际目标；执行凭证越权 403；读取留痕。"""
    st, db = await _setup(tmp_path)
    await st.bind_session("s1", "t", principal="exec")
    await _add_block(st, "/repo/a.py")
    tr = httpx.ASGITransport(app=m.app)
    async with httpx.AsyncClient(transport=tr, base_url="http://t02") as c:
        red = await c.get("/denied?state=pending", headers=_admin())
        assert red.status_code == 200
        assert red.json()[0]["target"] == "<目标已脱敏>"
        full = await c.get("/denied?state=pending&include_targets=true", headers=_admin())
        assert full.status_code == 200
        assert full.json()[0]["target"] == "/repo/a.py"
        assert full.json()[0]["operation"] == "write"
    import app.auth as auth_mod
    old_settings = m.settings
    scoped = replace(old_settings, auth_mode="split",
                     exec_token="exec-tok-t02", admin_token="admin-tok-t02")
    m.settings = scoped
    auth_mod.settings = scoped
    try:
        async with httpx.AsyncClient(transport=tr, base_url="http://t02") as c:
            denied = await c.get("/denied?include_targets=true",
                                 headers={"X-AgentGuard-Token": "exec-tok-t02"})
            assert denied.status_code == 403
            assert denied.json()["detail"] == "E_PAYLOAD_FORBIDDEN"
            red2 = await c.get("/denied?state=pending",
                               headers={"X-AgentGuard-Token": "exec-tok-t02"})
            assert red2.status_code == 200
            assert red2.json()[0]["target"] == "<目标已脱敏>"
    finally:
        m.settings = old_settings
        auth_mod.settings = old_settings
    async with aiosqlite.connect(db) as d:
        rows = await (await d.execute(
            "SELECT result FROM admin_audit WHERE action='denied_view'")).fetchall()
    results = [r[0] for r in rows]
    assert "redacted" in results and "targets" in results


def test_out_of_root_rejected_and_audit(tmp_path):
    run(_out_of_root(tmp_path))


async def _out_of_root(tmp_path):
    st, db = await _setup(tmp_path)
    bad = await _add_block(st, "/etc/passwd")
    good = await _add_block(st, "/repo/g.py")
    tr = httpx.ASGITransport(app=m.app)
    async with httpx.AsyncClient(transport=tr, base_url="http://t02") as c:
        r = await c.post(f"/denied/{bad}/resolve", headers=_admin(),
                         json={"action": "allow", "scope": "task"})
        assert r.status_code == 422
        assert r.json()["detail"] == "E_POLICY_RESTRICTED"
        ok = await c.post(f"/denied/{good}/resolve", headers=_admin(),
                          json={"action": "allow", "scope": "task"})
        assert ok.status_code == 200
    rows = await st.list_admin_audit(limit=10) if hasattr(st, "list_admin_audit") else []
    if rows:
        assert any("allow:task" == x.get("result") for x in rows)

def test_session_end_requires_ownership(tmp_path):
    run(_session_end_owner(tmp_path))


async def _session_end_owner(tmp_path):
    """非归属执行凭证伪造 SESSION_END 不得失效他人会话授权；管理员可失效。"""
    st, db = await _setup(tmp_path)
    await st.bind_session("s1", "t", principal="admin")
    tr = httpx.ASGITransport(app=m.app)
    async with httpx.AsyncClient(transport=tr, base_url="http://t02") as c:
        sid_auth = await _resolve(c, st, "/repo/s.py", "session")
        import app.auth as auth_mod
        old_settings = m.settings
        scoped = replace(old_settings, auth_mode="split",
                         exec_token="exec-tok-owner", admin_token="admin-tok-owner")
        m.settings = scoped
        auth_mod.settings = scoped
        try:
            body = {"session_id": "s1", "agent": "dsh", "type": "session_end",
                    "timestamp": 6.0, "payload": {}}
            r = await c.post("/events", headers={"X-AgentGuard-Token": "exec-tok-owner"},
                             json=body)
            assert r.status_code == 200, r.text
            assert await st.authorization_status(sid_auth) == "confirmed"
            r = await c.post("/events", headers={"X-AgentGuard-Token": "admin-tok-owner"},
                             json=body)
            assert r.status_code == 200, r.text
            assert await st.authorization_status(sid_auth) == "expired"
        finally:
            m.settings = old_settings
            auth_mod.settings = old_settings
    async with aiosqlite.connect(db) as d:
        rows = await (await d.execute(
            "SELECT action FROM admin_audit "
            "WHERE action='session_invalidation_denied'")).fetchall()
    assert rows


def test_denied_detail_by_id_ignores_page_and_state(tmp_path):
    run(_detail_by_id(tmp_path))


async def _detail_by_id(tmp_path):
    """按 id 取详情不受分页偏移与 pending 窗口限制（P2）。"""
    st, db = await _setup(tmp_path)
    ids = []
    for p in ("/repo/a.py", "/repo/b.py", "/repo/c.py"):
        ids.append(await _add_block(st, p))
    tr = httpx.ASGITransport(app=m.app)
    async with httpx.AsyncClient(transport=tr, base_url="http://t02") as c:
        page = await c.get("/denied?state=pending&limit=1&offset=2", headers=_admin())
        assert page.status_code == 200
        deep_id = page.json()[0]["id"]
        deep = await c.get(f"/denied?id={deep_id}&include_targets=true", headers=_admin())
        assert deep.status_code == 200
        assert len(deep.json()) == 1 and deep.json()[0]["id"] == deep_id
        assert deep.json()[0]["target"].startswith("/repo/")
        done_id = ids[0]
        assert (await c.post(f"/denied/{done_id}/resolve", headers=_admin(),
                             json={"action": "ignore"})).status_code == 200
        pend = await c.get("/denied?state=pending&include_targets=true", headers=_admin())
        assert done_id not in [x["id"] for x in pend.json()]
        done = await c.get(f"/denied?id={done_id}&include_targets=true", headers=_admin())
        assert done.status_code == 200
        assert done.json()[0]["target"].startswith("/repo/")
    import app.auth as auth_mod
    old_settings = m.settings
    scoped = replace(old_settings, auth_mode="split",
                     exec_token="exec-tok-detail", admin_token="admin-tok-detail")
    m.settings = scoped
    auth_mod.settings = scoped
    try:
        async with httpx.AsyncClient(transport=tr, base_url="http://t02") as c:
            r = await c.get(f"/denied?id={deep_id}&include_targets=true",
                            headers={"X-AgentGuard-Token": "exec-tok-detail"})
            assert r.status_code == 403
            assert r.json()["detail"] == "E_PAYLOAD_FORBIDDEN"
    finally:
        m.settings = old_settings
        auth_mod.settings = old_settings

class _FakeWS:
    """记录 send_json 的最小 WebSocket 桩。"""

    def __init__(self):
        self.sent = []

    async def send_json(self, data):
        self.sent.append(data)


def _ws_end_msg():
    return {"type": "event", "event_id": "ws-e1", "event": {
        "session_id": "s1", "agent": "dsh", "type": "session_end",
        "timestamp": 7.0, "payload": {}}}


def test_ws_session_end_requires_connection_identity(tmp_path):
    run(_ws_identity(tmp_path))


async def _ws_identity(tmp_path):
    """身份绑定到具体连接：同名 Agent 的新连接覆盖登记不影响旧连接。"""
    st, db = await _setup(tmp_path)
    await st.bind_session("s1", "t", principal="admin")
    tr = httpx.ASGITransport(app=m.app)
    async with httpx.AsyncClient(transport=tr, base_url="http://t02") as c:
        sid_auth = await _resolve(c, st, "/repo/s.py", "session")
    hub = HubManager(token="t", event_handler=m.process_event, lease=LeaseStore())
    old_ws, new_ws = _FakeWS(), _FakeWS()
    exec_principal = Principal("exec", frozenset({"exec"}), "split")
    admin_principal = Principal(
        "admin", frozenset({"admin", "exec", "reader"}), "split")
    # 模拟新连接登记覆盖；旧连接仍用自己的 exec 身份，不得冒用新连接身份。
    hub.conn_principal["codearts"] = admin_principal
    await hub._dispatch("codearts", old_ws, _ws_end_msg(),
                        principal=exec_principal, require_identity=True)
    assert old_ws.sent[-1]["ok"] is True
    assert await st.authorization_status(sid_auth) == "confirmed"
    await hub._dispatch("codearts", new_ws, _ws_end_msg(),
                        principal=admin_principal, require_identity=True)
    assert new_ws.sent[-1]["ok"] is True
    assert await st.authorization_status(sid_auth) == "expired"
    async with aiosqlite.connect(db) as d:
        rows = await (await d.execute(
            "SELECT action FROM admin_audit "
            "WHERE action='session_invalidation_denied'")).fetchall()
    assert rows


def test_ws_identity_missing_is_rejected(tmp_path):
    run(_ws_identity_missing(tmp_path))


async def _ws_identity_missing(tmp_path):
    """网络入口身份缺失时 event/permit 均拒绝，不得退化为内部可信。"""
    st, db = await _setup(tmp_path)
    await st.bind_session("s1", "t", principal="admin")
    tr = httpx.ASGITransport(app=m.app)
    async with httpx.AsyncClient(transport=tr, base_url="http://t02") as c:
        sid_auth = await _resolve(c, st, "/repo/s.py", "session")
    hub = HubManager(token="t", event_handler=m.process_event, lease=LeaseStore())
    ws = _FakeWS()
    await hub._dispatch("codearts", ws, _ws_end_msg(),
                        principal=None, require_identity=True)
    assert ws.sent[-1]["ok"] is False
    assert ws.sent[-1]["error_code"] == "E_AUTH_REQUIRED"
    assert await st.authorization_status(sid_auth) == "confirmed"
    await hub._dispatch("codearts", ws, {
        "type": "permit_request", "request_id": "r1", "session_id": "s1",
        "tool": "write", "path": "/repo/x.py", "operation": "write",
    }, principal=None, require_identity=True)
    assert ws.sent[-1]["type"] == "permit_response"
    assert ws.sent[-1]["decision"] == "deny"