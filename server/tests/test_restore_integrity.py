"""F-004 / M5：重启核对、篡改单调与 verify 版本化回归测试。

覆盖：
- 正常历史：verify ok，recorded_root 来自 session_head，head_version 单调；
- 篡改 admitted 消息后重启：reconcile 判 tampered；
- tampered 后追加新事件被拒绝，事件不落库、状态不被洗白；
- verify 返回 state/head_stage/head_version/message_seq/algo_version 等版本字段；
- 显式 reconcile 在没有独立可信根时仍保持 tampered（不得洗白）；
- 空会话建 legacy 头：head_stage=0、head_version=0、state=unknown。
"""
import json
import sqlite3

from _sandbox_loop import run

from app.audit import AuditStore
from app.config import settings
from app.integrity import reconcile_session
from app.models import AgentSource, Event, EventType
from app.permission import PermissionService
from app.rules import L1Structure, L2Hash, L4Behavior, L5TaskPermission, RuleEngine

import app.main as m


def _rebuild(tmp_path, monkeypatch):
    store = AuditStore(str(tmp_path / "db.sqlite"))
    permission_service = PermissionService(store)
    monkeypatch.setattr(m, 'store', store)
    monkeypatch.setattr(m, 'permission_service', permission_service)
    monkeypatch.setattr(m, 'engine', RuleEngine(layers=[
        L1Structure(),
        L2Hash(),
        L4Behavior(rules_path=f"{settings.rules_dir}/agentguard.yaml"),
        L5TaskPermission(permission_service),
    ]))
    monkeypatch.setattr(m, 'sessions', {})


def _msg(session_id, content, ts):
    return Event(
        session_id=session_id, agent=AgentSource.CODEARTS,
        type=EventType.MESSAGE_ADDED, timestamp=ts,
        payload={"message": {"role": "user", "content": content, "timestamp": ts}},
    )


def test_restore_tampered_monotonic_and_verify_versioned(tmp_path, monkeypatch):
    _rebuild(tmp_path, monkeypatch)
    run(_scenario_tampered(tmp_path))


async def _scenario_tampered(tmp_path):
    await m.store.init()
    await m.process_event(_msg("s1", "a", 1.0))
    await m.process_event(_msg("s1", "b", 2.0))

    normal = await m.verify("s1", x_agentguard_token=settings.auth_token)
    assert normal["ok"] is True
    assert normal["recorded_root_source"] == "session_head"
    assert normal["head_version"] == 2
    assert normal["head_stage"] == 1 and normal["degraded"] is False
    assert normal["state"] == "ok"

    # Existing inferred heads stay degraded when another message is admitted.
    await m.process_event(_msg("legacy", "old", 1.0))
    with sqlite3.connect(m.store.db_path) as db:
        db.execute("UPDATE session_heads SET head_stage=0 WHERE session_id='legacy'")
    await m.process_event(_msg("legacy", "new", 2.0))
    legacy = await m.verify("legacy", x_agentguard_token=settings.auth_token)
    assert legacy["ok"] and legacy["degraded"] and legacy["head_stage"] == 0

    # 直接改写库里的 admitted 消息，模拟“历史被篡改”
    db_path = str(tmp_path / "db.sqlite")
    conn = sqlite3.connect(db_path)
    row = conn.execute(
        "SELECT id,payload FROM events WHERE session_id='s1' "
        "AND type='message_added' AND admitted=1 ORDER BY id ASC LIMIT 1"
    ).fetchone()
    payload = json.loads(row[1])
    payload["message"]["content"] = "TAMPERED"
    conn.execute("UPDATE events SET payload=? WHERE id=?",
                 (json.dumps(payload, ensure_ascii=False), row[0]))
    conn.commit()
    conn.close()

    # 模拟重启：清内存后重新核对
    m.sessions.clear()
    head = await reconcile_session(m.store, "s1")
    assert head["state"] == "tampered"
    assert head["head_version"] == 2  # 核对不重置版本

    # tampered 后新事件不得落库（拒绝续接）
    before = len(await m.store.list_events("s1"))
    blocked = await m.process_event(_msg("s1", "c", 3.0))
    assert blocked["verdict"] == "block"
    after = len(await m.store.list_events("s1"))
    assert after == before
    assert (await m.store.get_head("s1"))["state"] == "tampered"

    verify = await m.verify("s1", x_agentguard_token=settings.auth_token)
    assert verify["ok"] is False
    assert verify["state"] == "tampered"
    for key in ("head_stage", "head_version", "message_seq", "algo_version",
                "recorded_root_source", "degraded", "checked_at"):
        assert key in verify

    # 无独立可信根时，显式 reconcile 也不能把 tampered 洗白
    explicit = await reconcile_session(m.store, "s1", explicit=True)
    assert explicit["state"] == "tampered"


def test_empty_session_builds_legacy_head(tmp_path):
    async def _go():
        store = AuditStore(str(tmp_path / "db.sqlite"))
        await store.init()
        head = await reconcile_session(store, "no-history")
        assert head["state"] == "unknown"
        assert head["head_stage"] == 0
        assert head["head_version"] == 0

    run(_go())