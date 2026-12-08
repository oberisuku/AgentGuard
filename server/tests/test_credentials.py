"""F-003 / M6：凭证主体、端点角色与确认来源回归测试。

覆盖：
- single 模式旧 token 同时具备 admin/exec；split 模式 exec 只有 exec；
- 无凭证 401；exec 调管理端点 403；admin 放行；
- `/authorize` 拒绝 source=user（403 E_SOURCE_FORBIDDEN）；
- 授权写入即计算 path_canonical（相对路径也能与绝对重放命中）；
- split 下 `/confirm` 忽略 body 的 confirmed_by，主体不一致 → 400；
- split 下确认落库 `confirmed_by_principal` / `confirmation_provenance`；
- M6：`insert_authorization` 默认不一自动确认，显式 `legacy_auto_confirm=True` 才保留旧语义。
"""
import pytest
from fastapi import HTTPException

from _sandbox_loop import run

from app.audit import AuditStore
from app.auth import resolve_principal
from app.config import settings
from app.main import AuthorizeBody, ConfirmBody
from app.models import Task

import app.main as m


def test_resolve_principal_single_and_split():
    single = resolve_principal(
        "legacy-token", auth_mode="single", legacy_token="legacy-token")
    assert single is not None
    assert single.roles == frozenset({"admin", "exec"})
    assert single.auth_mode == "single"

    exec_p = resolve_principal(
        "exec-token", auth_mode="split",
        exec_token="exec-token", admin_token="admin-token")
    assert exec_p is not None
    assert exec_p.roles == frozenset({"exec"})

    admin_p = resolve_principal(
        "admin-token", auth_mode="split",
        exec_token="exec-token", admin_token="admin-token")
    assert admin_p is not None
    assert "admin" in admin_p.roles

    assert resolve_principal(
        "bad-token", auth_mode="split",
        exec_token="exec-token", admin_token="admin-token") is None


def test_endpoint_role_boundary_authorize_and_confirm(tmp_path):
    async def _go():
        store = AuditStore(str(tmp_path / "db.sqlite"))
        await store.init()

        old_store = m.store
        old_mode = settings.auth_mode
        old_exec = settings.exec_token
        old_admin = settings.admin_token
        m.store = store
        # Settings 是 frozen dataclass；测试用 object.__setattr__ 临时绕过，
        # 结束后在 finally 恢复，不影响其他用例。
        object.__setattr__(settings, "auth_mode", "split")
        object.__setattr__(settings, "exec_token", "exec-token")
        object.__setattr__(settings, "admin_token", "admin-token")

        try:
            task = Task(task_id="t-1", goal="g", work_dir="C:\\work",
                        client_os="windows")

            # 无凭证 -> 401
            with pytest.raises(HTTPException) as e:
                await m.create_task(task, x_agentguard_token=None)
            assert e.value.status_code == 401

            # exec 调管理端点 -> 403
            with pytest.raises(HTTPException) as e2:
                await m.create_task(task, x_agentguard_token="exec-token")
            assert e2.value.status_code == 403

            # admin 创建任务 -> 成功
            created = await m.create_task(task, x_agentguard_token="admin-token")
            assert created["ok"] is True

            # exec 具备事件上报角色（角色判定，不启动真实事件流）
            principal = m._check_auth("exec-token", roles=("exec", "admin"))
            assert "exec" in principal.roles

            # /authorize 带 source=user -> 403（M6 门控）
            with pytest.raises(HTTPException) as e3:
                await m.authorize(
                    "t-1",
                    AuthorizeBody(path="notes.txt", session_id="s-1",
                                  operation="write", source="user"),
                    x_agentguard_token="exec-token",
                )
            assert e3.value.status_code == 403
            assert e3.value.detail == "E_SOURCE_FORBIDDEN"

            # 相对路径授权写入即 canonical；重放可命中该身份（F-009）
            auth = await m.authorize(
                "t-1",
                AuthorizeBody(path="notes.txt", session_id="s-1",
                              operation="write", source="agent_suggestion",
                              client_os="windows", workspace_root="C:\\work"),
                x_agentguard_token="exec-token",
            )
            assert auth["path_canonical"] == "win32://c:/work/notes.txt"
            auth_id = auth["auth_id"]

            # split 下 body confirmed_by 与主体不一致 -> 400
            with pytest.raises(HTTPException) as e4:
                await m.confirm_authorization(
                    "t-1", auth_id,
                    ConfirmBody(action="confirm", confirmed_by="operator"),
                    x_agentguard_token="admin-token",
                )
            assert e4.value.status_code == 400

            # 一致 -> 成功，操作者来自凭证主体
            done = await m.confirm_authorization(
                "t-1", auth_id,
                ConfirmBody(action="confirm", confirmed_by="admin"),
                x_agentguard_token="admin-token",
            )
            assert done["ok"] is True

            row = await store.get_authorization(auth_id)
            assert row["confirmed"] == 1
            assert row["confirmed_by_principal"] == "admin"
            assert row["confirmation_provenance"] == "endpoint"

            # M6：默认不自动确认；显式 legacy 开关才保留旧行为
            default_id = await store.insert_authorization(
                "t-1", "/repo/a.py", "s-1", "write", "user", "人工")
            legacy_id = await store.insert_authorization(
                "t-1", "/repo/b.py", "s-1", "write", "user", "人工",
                legacy_auto_confirm=True)
            assert (await store.get_authorization(default_id))["confirmed"] == 0
            assert (await store.get_authorization(legacy_id))["confirmed"] == 1
        finally:
            m.store = old_store
            object.__setattr__(settings, "auth_mode", old_mode)
            object.__setattr__(settings, "exec_token", old_exec)
            object.__setattr__(settings, "admin_token", old_admin)

    run(_go())