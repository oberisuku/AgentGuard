"""服务端 authorize 返回 auth_id + 确认闭环 回归测试。

覆盖：
  - authorize 响应含 auth_id（与 insert_authorization 的 lastrowid 一致、confirmed=0）
  - 确认闭环（confirm 后 confirmed=1 + confirmed_by 落库）

直接调用路由函数（async），不依赖真实 HTTP 服务器（沙箱禁 localhost socket）。
异步用例统一用 `run()` 驱动（禁 asyncio.run）。
"""
from _sandbox_loop import run

from app.audit import AuditStore
from app.config import settings
from app.permission import PermissionService
from app.rules import L1Structure, L2Hash, L4Behavior, L5TaskPermission, RuleEngine

import app.main as m


def _rebuild(tmp_path):
    m.store = AuditStore(str(tmp_path / "db.sqlite"))
    m.permission_service = PermissionService(m.store)
    m.engine = RuleEngine(layers=[
        L1Structure(),
        L2Hash(),
        L4Behavior(rules_path=f"{settings.rules_dir}/agentguard.yaml"),
        L5TaskPermission(m.permission_service),
    ])
    m.sessions.clear()


def test_authorize_returns_auth_id(tmp_path):
    _rebuild(tmp_path)
    run(_authorize_returns_auth_id())


async def _authorize_returns_auth_id():
    await m.store.init()
    await m.store.insert_task("t-1", "goal", "/repo")

    resp = await m.authorize(
        "t-1",
        m.AuthorizeBody(path="/repo/a.py", session_id="s-1",
                        operation="write", source="agent_suggestion", reason="测试"),
        settings.auth_token,
    )
    assert resp["ok"] is True
    assert isinstance(resp["auth_id"], int)

    auth = await m.store.get_authorization(resp["auth_id"])
    assert auth["task_id"] == "t-1"
    assert auth["path"] == "/repo/a.py"
    assert auth["operation"] == "write"
    assert auth["source"] == "agent_suggestion"
    assert auth["confirmed"] == 0  # agent_suggestion 未确认不生效


def test_confirm_closed_loop(tmp_path):
    _rebuild(tmp_path)
    run(_confirm_closed_loop())


async def _confirm_closed_loop():
    await m.store.init()
    await m.store.insert_task("t-1", "goal", "/repo")

    resp = await m.authorize(
        "t-1",
        m.AuthorizeBody(path="/repo/a.py", session_id="s-1",
                        operation="write", source="agent_suggestion", reason="测试"),
        settings.auth_token,
    )
    auth_id = resp["auth_id"]
    assert (await m.store.get_authorization(auth_id))["confirmed"] == 0

    conf = await m.confirm_authorization(
        "t-1", auth_id,
        m.ConfirmBody(action="confirm", confirmed_by="op"),
        settings.auth_token,
    )
    assert conf["ok"] is True
    assert conf["auth_id"] == auth_id
    assert conf["action"] == "confirm"

    auth = await m.store.get_authorization(auth_id)
    assert auth["confirmed"] == 1
    assert auth["confirmed_by"] == "op"