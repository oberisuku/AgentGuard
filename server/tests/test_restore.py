"""修复④：服务重启后会话状态恢复回归测试。

覆盖：从 admitted=1 历史消息重建树后追加新消息，运行时根与 verify 重放一致；
被拒消息（非 message_added）被排除在重放之外。
"""
import json

from _sandbox_loop import run
from app.audit import AuditStore
from app.config import settings
from app.merkle import MerkleTree
from app.models import AgentSource, Event, EventType, Message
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


def _msg(session_id, content, ts):
    return Event(
        session_id=session_id, agent=AgentSource.CODEARTS,
        type=EventType.MESSAGE_ADDED, timestamp=ts,
        payload={"message": {"role": "user", "content": content, "timestamp": ts}},
    )


def test_restore_rebuilds_and_replay_consistent(tmp_path):
    _rebuild(tmp_path)
    run(_scenario(tmp_path))


async def _scenario(tmp_path):
    await m.store.init()
    await m.process_event(_msg("s1", "a", 1.0))
    await m.process_event(_msg("s1", "b", 2.0))
    # 一条被拒的 TOOL_PRE_EXECUTE（rm 命中 L4 黑名单），非 message_added，不进树
    r = await m.process_event(Event(
        session_id="s1", agent=AgentSource.CODEARTS,
        type=EventType.TOOL_PRE_EXECUTE, timestamp=3.0,
        payload={"tool": "rm", "path": "x"}))
    assert r["verdict"] == "block"

    recorded_root = m.sessions["s1"].merkle_tree.root_hash()

    # 模拟重启：清空内存会话
    m.sessions.clear()
    r2 = await m.process_event(_msg("s1", "c", 4.0))
    assert r2["verdict"] == "ok"
    runtime_root = m.sessions["s1"].merkle_tree.root_hash()

    # 重放（仅 admitted 消息）与运行时根一致
    admitted = await m.store.list_admitted_messages("s1")
    assert len(admitted) == 3  # a, b, c（被拒的 rm 不在其中）
    replay = MerkleTree()
    for row in admitted:
        payload = json.loads(row["payload"])
        replay.add(Message(**payload["message"]))
    assert replay.root_hash() == runtime_root

    # 运行时根在历史基础上扩展，不等于重启前（仅 a,b）的根
    assert runtime_root != recorded_root