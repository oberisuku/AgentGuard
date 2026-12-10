"""T13 / spec 7.7：split 凭证自检、审批可信等级、执行侧不能自批。"""
from __future__ import annotations

import aiosqlite
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from _sandbox_loop import run

import app.main as m
from app import permission_reviews
from app.audit import AuditStore
from app.auth import (LOW_TRUST_WARNING, approval_trust, is_self_approval,
                      resolve_principal, validate_auth_config)
from app.config import settings
from app.main import ConfirmBody

SPLIT = dict(auth_mode="split", exec_token="exec-token", admin_token="admin-token")


@pytest.fixture
def auth_settings():
    """Settings 是 frozen dataclass：用 object.__setattr__ 临时改写并在结束后恢复。"""
    keys = ("auth_mode", "exec_token", "admin_token", "auth_token")
    old = {k: getattr(settings, k) for k in keys}

    def apply(**kw):
        for k, v in kw.items():
            object.__setattr__(settings, k, v)

    yield apply
    apply(**old)


def test_validate_auth_config():
    assert validate_auth_config(auth_mode="single") == []
    assert validate_auth_config(**SPLIT) == []
    assert "E_SPLIT_TOKEN_MISSING" in validate_auth_config(
        auth_mode="split", exec_token="", admin_token="a")[0]
    assert "E_SPLIT_TOKEN_REUSED" in validate_auth_config(
        auth_mode="split", exec_token="same", admin_token="same")[0]
    assert "E_AUTH_MODE_UNKNOWN" in validate_auth_config(auth_mode="splt")[0]


def test_trust_and_self_approval_helpers():
    admin = resolve_principal("admin-token", **SPLIT)
    legacy = resolve_principal("legacy", auth_mode="single", legacy_token="legacy")
    assert approval_trust(admin, "endpoint") == ("high", None)
    assert approval_trust(legacy, "legacy_body") == ("low", LOW_TRUST_WARNING)
    assert is_self_approval(admin, "admin") is True
    assert is_self_approval(admin, "exec") is False
    assert is_self_approval(admin, None) is False
    # single 下全员都是 legacy，无法区分申请人与审批人：不判自批，由低可信告警兜底。
    assert is_self_approval(legacy, "legacy") is False


async def _fixture(tmp_path, owner: str):
    store = AuditStore(str(tmp_path / "t13.sqlite"))
    await store.init()
    await store.insert_task("t-1", "g", "/repo", client_os="posix")
    await store.bind_session("s-1", "t-1", principal=owner)
    auth_id = await store.insert_authorization("t-1", "/repo/a.py", "s-1", "write",
                                               "agent_suggestion", "need write")
    return store, auth_id


async def _audit_rows(store, action):
    async with aiosqlite.connect(store.db_path) as db:
        cur = await db.execute("SELECT principal,result,error_code FROM admin_audit "
                               "WHERE action=? ORDER BY id", (action,))
        return await cur.fetchall()


def test_split_confirm_rejects_self_approval(tmp_path, monkeypatch, auth_settings):
    auth_settings(**SPLIT)

    async def go():
        store, auth_id = await _fixture(tmp_path, owner="admin")
        monkeypatch.setattr(m, "store", store)
        with pytest.raises(HTTPException) as exc:
            await m.confirm_authorization("t-1", auth_id, ConfirmBody(action="confirm"),
                                          x_agentguard_token="admin-token")
        assert exc.value.status_code == 403 and exc.value.detail == "E_SELF_APPROVAL"
        assert (await store.get_authorization(auth_id))["confirmed"] == 0
        return await _audit_rows(store, "confirm_authorization")

    assert run(go()) == [("admin", "denied", "E_SELF_APPROVAL")]


def test_split_confirm_by_other_principal_is_high_trust(tmp_path, monkeypatch, auth_settings):
    auth_settings(**SPLIT)

    async def go():
        store, auth_id = await _fixture(tmp_path, owner="exec")
        monkeypatch.setattr(m, "store", store)
        res = await m.confirm_authorization("t-1", auth_id, ConfirmBody(action="confirm"),
                                            x_agentguard_token="admin-token")
        return res, await _audit_rows(store, "confirm_authorization")

    res, rows = run(go())
    assert res["trust"] == "high" and "warnings" not in res
    assert rows == [("admin", "ok", None)]


def test_single_confirm_is_low_trust_with_warning(tmp_path, monkeypatch, auth_settings, caplog):
    auth_settings(auth_mode="single", auth_token="legacy-token")

    async def go():
        store, auth_id = await _fixture(tmp_path, owner="legacy")
        monkeypatch.setattr(m, "store", store)
        res = await m.confirm_authorization(
            "t-1", auth_id, ConfirmBody(action="confirm", confirmed_by="alice"),
            x_agentguard_token="legacy-token")
        return res, await _audit_rows(store, "confirm_authorization")

    with caplog.at_level("WARNING", logger="agentguard.main"):
        res, rows = run(go())
    assert res["ok"] is True and res["trust"] == "low"
    assert res["warnings"] == [LOW_TRUST_WARNING]
    assert rows == [("legacy", "ok", "W_LOW_TRUST_APPROVAL")]
    assert "W_LOW_TRUST_APPROVAL" in caplog.text


def test_review_router_self_approval_guard(tmp_path):
    admin = resolve_principal("admin-token", **SPLIT)

    async def go():
        store = AuditStore(str(tmp_path / "r.sqlite"))
        await store.init()
        async with permission_reviews.transaction(store, write=True) as db:
            with pytest.raises(HTTPException) as exc:
                await permission_reviews.deny_self_approval(
                    db, admin, "admin", "approval_approve", 7)
            assert exc.value.detail == "E_SELF_APPROVAL"
            # 其他主体的申请不受影响
            await permission_reviews.deny_self_approval(db, admin, "exec", "approval_approve", 8)
        return await _audit_rows(store, "approval_approve")

    assert run(go()) == [("admin", "denied", "E_SELF_APPROVAL")]


def test_startup_refuses_bad_split_config(auth_settings):
    auth_settings(auth_mode="split", exec_token="same", admin_token="same")
    with pytest.raises(RuntimeError, match="E_SPLIT_TOKEN_REUSED"):
        with TestClient(m.app):
            pass
