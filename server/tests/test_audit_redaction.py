"""F-006：审计脱敏稳定性和非破坏性测试。

覆盖：
- 同一 payload 的脱敏摘要稳定；
- 脱敏结果不含正文字段；
- `redacted=1` 可持久化（存储侧策略本身 blocked by D-7，此处只验证列可写）。
"""
from _sandbox_loop import run

from app.audit import AuditStore
from app.models import AgentSource, AuditRecord, EventType, Verdict

import app.main as m


def test_redaction_digest_stable_and_no_content():
    raw = '{"message": {"content": "top-secret"}}'
    first = m._redact_payload(raw)
    second = m._redact_payload(raw)
    assert first == second
    assert "top-secret" not in first
    assert '"digest": "sha256:' in first
    assert '"_redacted": true' in first


def test_redacted_flag_persisted(tmp_path):
    run(_scenario(tmp_path))


async def _scenario(tmp_path):
    store = AuditStore(str(tmp_path / "db.sqlite"))
    await store.init()
    await store.insert_audit(AuditRecord(
        session_id="s-1", agent=AgentSource.DSH, type=EventType.MESSAGE_ADDED,
        timestamp=1.0, verdict=Verdict.OK, reason="ok",
        payload={"message": {"content": "secret"}}, merkle_root="root",
        redacted=1,
    ))
    rows = await store.list_audit("s-1", limit=1)
    assert rows[0]["redacted"] == 1
    assert rows[0]["verdict"] == "ok"
    assert rows[0]["merkle_root"] == "root"