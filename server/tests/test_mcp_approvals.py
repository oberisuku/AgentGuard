import asyncio
from dataclasses import replace

import httpx
import pytest

from _sandbox_loop import run
from app import main
from app.mcp_approvals import ApprovalBridge, ApprovalBridgeError
from test_permission_reviews import ADMIN, client, permit, seed, set_up


def test_mcp_uses_existing_state_machine_and_web_first_wins(tmp_path, monkeypatch):
    store = set_up(tmp_path, monkeypatch)
    bridge = ApprovalBridge('http://localhost', 'test-exec', 'test-admin', True,
                            transport=httpx.ASGITransport(app=main.app))
    async def scenario():
        await seed(store)
        await store.bind_session('chat', 't', principal='exec', client_os='windows', workspace_root='C:/work')
        approval = (await permit('chat', 'note.txt'))['approval_id']
        pending = await bridge.pending('chat')
        assert pending['items'][0]['approval_id'] == approval
        assert 'note.txt' not in str(pending)
        with pytest.raises(ApprovalBridgeError, match='E_MCP_READ_ONLY'):
            await replace(bridge, allow_writes=False).decide(approval, 'approve')
        with pytest.raises(ApprovalBridgeError, match='E_MCP_ADMIN_REQUIRED'):
            await replace(bridge, admin_token='test-exec').decide(approval, 'approve')
        async with client() as api:
            results = await asyncio.gather(bridge.decide(approval, 'approve', reason='Operator approved'),
                api.post(f'/approvals/{approval}/decide', headers=ADMIN, json={'action': 'reject'}), return_exceptions=True)
            mcp_result, web_result = results
            assert (isinstance(mcp_result, ApprovalBridgeError) and web_result.status_code == 200
                    or isinstance(mcp_result, dict) and web_result.status_code == 409)
            row = (await api.get(f'/approvals/{approval}', headers=ADMIN)).json()
            assert row['decided_by'] == 'admin'
        assert not (await bridge.pending('chat'))['items']
        with pytest.raises(ApprovalBridgeError, match='E_ALREADY_RESOLVED'):
            await bridge.decide(approval, 'reject')
        second = (await permit('chat', 'other.txt'))['approval_id']
        assert (await bridge.decide(second, 'reject', reason='Operator denied'))['state'] == 'Rejected'
    run(scenario())


@pytest.mark.parametrize('url', ['http://remote.invalid', 'https://user:pass@example.com',
                                'https://example.com/path', 'https://example.com?token=secret'])
def test_mcp_rejects_unsafe_origins(url):
    with pytest.raises(ApprovalBridgeError, match='E_MCP_HUB_ORIGIN'):
        ApprovalBridge(url)


def test_mcp_does_not_follow_redirects_or_expose_upstream_secrets():
    seen = []
    def reply(request):
        seen.append(str(request.url))
        return httpx.Response(302, headers={'Location': 'https://other.invalid/?secret=hidden'},
                              text='secret private admin token')
    bridge = ApprovalBridge('https://hub.invalid', 'fixture-secret', transport=httpx.MockTransport(reply))
    with pytest.raises(ApprovalBridgeError, match='^E_MCP_UPSTREAM$'):
        run(bridge.pending())
    assert len(seen) == 1 and 'fixture-secret' not in repr(bridge)


def test_default_stdio_tools_are_read_only(monkeypatch):
    import importlib
    from app import mcp_server
    monkeypatch.setenv('AGENTGUARD_MCP_ALLOW_APPROVALS', '0')
    monkeypatch.delenv('AGENTGUARD_MCP_ALLOW_DELIVERY', raising=False)
    module = importlib.reload(mcp_server)
    names = {tool.name for tool in run(module.mcp.list_tools())}
    assert {'audit', 'snapshots', 'report', 'list_pending'} <= names
    assert not {'approve', 'deny', 'submit_delivery', 'delivery_status'} & names


def test_mcp_write_rejection_is_audited(tmp_path, monkeypatch):
    from app import mcp_server
    store = set_up(tmp_path, monkeypatch)
    monkeypatch.setattr(mcp_server, '_store', store)
    monkeypatch.setattr(mcp_server, '_approvals', ApprovalBridge('http://localhost'))
    async def scenario():
        await seed(store)
        with pytest.raises(ApprovalBridgeError, match='E_MCP_READ_ONLY'):
            await mcp_server.operator_decision(1, 'approve')
        import sqlite3
        with sqlite3.connect(store.db_path) as db:
            row = db.execute("SELECT action,error_code FROM admin_audit WHERE action='mcp_approval_rejected'").fetchone()
        assert row == ('mcp_approval_rejected', 'E_MCP_READ_ONLY')
    run(scenario())


def test_mcp_configured_reads_use_hub_scope_instead_of_local_database(tmp_path, monkeypatch):
    from app import mcp_server
    store = set_up(tmp_path, monkeypatch)
    monkeypatch.setattr(mcp_server, '_approvals', ApprovalBridge('http://localhost', 'test-exec',
                        transport=httpx.ASGITransport(app=main.app)))
    async def scenario():
        await seed(store)
        await store.bind_session('private', 't', principal='admin')
        await store.bind_session('mine', 't', principal='exec')
        with pytest.raises(ApprovalBridgeError, match='E_MCP_FORBIDDEN'):
            await mcp_server.audit('private')
        with pytest.raises(ApprovalBridgeError, match='E_MCP_FORBIDDEN'):
            await mcp_server.snapshots('private')
        with pytest.raises(ApprovalBridgeError, match='E_MCP_FORBIDDEN'):
            await mcp_server.report('private')
        assert await mcp_server.audit('mine') == '[]'
    run(scenario())
