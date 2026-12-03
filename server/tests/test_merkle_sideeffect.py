"""修复②：判定与副作用分离回归测试。

覆盖：
  - L2 链式校验不产生副作用（调用前后 root_hash 不变）
  - block 消息（L4 黑名单工具）不进树、根哈希不变、不生成 admitted
  - 放行消息追加进树并更新根哈希；审计 merkle_root 与「仅含放行消息」重放一致
"""
import json

from _sandbox_loop import run
from app.audit import AuditStore
from app.config import settings
from app.merkle import MerkleTree
from app.models import AgentSource, Event, EventType, Message, Verdict
from app.permission import PermissionService
from app.rules import L1Structure, L2Hash, L4Behavior, L5TaskPermission, RuleEngine
from app.rules.engine import SessionContext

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


def _msg_event(session_id, content, ts=1.0):
    return Event(
        session_id=session_id, agent=AgentSource.CODEARTS,
        type=EventType.MESSAGE_ADDED, timestamp=ts,
        payload={"message": {"role": "user", "content": content, "timestamp": ts}},
    )


def test_l2_has_no_side_effect():
    ctx = SessionContext(session_id="s1", merkle_tree=MerkleTree())
    before = ctx.merkle_tree.root_hash()
    res = run(L2Hash()(_msg_event("s1", "hello"), ctx))
    assert res.verdict == Verdict.OK
    assert ctx.merkle_tree.root_hash() == before  # 无副作用


def test_block_message_not_in_tree(tmp_path):
    _rebuild(tmp_path)
    run(_block_scenario(tmp_path))


async def _block_scenario(tmp_path):
    await m.store.init()
    ev = Event(
        session_id="s1", agent=AgentSource.CODEARTS,
        type=EventType.TOOL_PRE_EXECUTE, timestamp=1.0,
        payload={"tool": "rm", "path": "README.md"},
    )
    r = await m.process_event(ev)
    assert r["verdict"] == "block"
    assert m.sessions["s1"].merkle_tree.root_hash() == ""
    assert await m.store.list_admitted_messages("s1") == []


def test_admitted_message_updates_root_and_replay_consistent(tmp_path):
    _rebuild(tmp_path)
    run(_admitted_scenario(tmp_path))


async def _admitted_scenario(tmp_path):
    await m.store.init()
    await m.process_event(_msg_event("s1", "first", ts=1.0))
    await m.process_event(_msg_event("s1", "second", ts=2.0))

    admitted = await m.store.list_admitted_messages("s1")
    assert len(admitted) == 2

    runtime_root = m.sessions["s1"].merkle_tree.root_hash()
    replay = MerkleTree()
    for row in admitted:
        payload = json.loads(row["payload"])
        replay.add(Message(**payload["message"]))
    assert replay.root_hash() == runtime_root

    audit = await m.store.list_audit("s1", limit=1)
    assert audit[0]["merkle_root"] == runtime_root