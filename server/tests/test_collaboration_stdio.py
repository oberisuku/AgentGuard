"""Isolated loopback exercise with two real MCP subprocesses, no model or IDE."""
import asyncio
import json
import secrets
import socket
import sys
from contextlib import AsyncExitStack
from pathlib import Path

import httpx
import pytest
import uvicorn
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from app.spaces import create_app
from app.collaboration_demo import seed_demo


@pytest.mark.asyncio
async def test_two_mcp_peers(tmp_path):
    seed = secrets.token_hex(32)
    sock = socket.socket()
    sock.bind(('127.0.0.1', 0))
    url = 'http://127.0.0.1:' + str(sock.getsockname()[1])
    hub = uvicorn.Server(uvicorn.Config(create_app(tmp_path, seed), log_level='error'))
    serving = asyncio.create_task(hub.serve(sockets=[sock]))
    try:
        for _ in range(100):
            if hub.started:
                break
            await asyncio.sleep(.05)
        assert hub.started
        async with httpx.AsyncClient(base_url=url, trust_env=False) as api, AsyncExitStack() as stack:
            demo = await seed_demo(url, seed)
            view = await api.get('/collaboration', headers={'X-AgentGuard-Token':demo})
            assert list(view.json()['rooms'][0]['uses'].values())[0]['stale']
            assert list(view.json()['rooms'][0]['versions'].values())[-1]['changes'] == [
                'returns 删除 session_id', 'returns 新增 access_token']
            assert (await api.get('/ui/collaboration.js')).is_success
            async def post(path, token, **body):
                r = await api.post(path, headers={'X-AgentGuard-Token':token}, json=body)
                r.raise_for_status()
                return r.json()
            tokens = (await post('/space/bootstrap',seed,name='Demo',kind='private',
                                 manager_name='Owner'))['tokens']
            web, agent = tokens['web'], tokens['exec']
            for name in ('a','b'):
                args = dict(session_id=name,workspace_root='/demo',client_os='posix',
                            runtime_id='demo-'+name,host=name)
                p = '/space/workspaces/register'
                r = await post(p,agent,**args)
                if r['state']=='pending':
                    await post('/space/workspaces/'+r['workspace_id']+'/approve',web)
                    await post(p,agent,**args)
            pair = await post('/collaboration',web,goal='Login',codearts='a',dsh='b')
            await post('/collaboration/'+pair['id']+'/mode/lead',web)
            async def peer(role):
                params = StdioServerParameters(command=sys.executable, args=['-m','app.collaboration_mcp'],
                    cwd=str(Path(__file__).resolve().parents[1]),env={
                     'AGENTGUARD_MCP_HUB_URL':url,'AGENTGUARD_EXEC_TOKEN':agent,
                     'AGENTGUARD_COLLAB_ROOM':pair['id'],'AGENTGUARD_COLLAB_KEY':pair['keys'][role]})
                streams = await stack.enter_async_context(stdio_client(params))
                client = await stack.enter_async_context(ClientSession(*streams))
                await client.initialize()
                async def call(tool='collaborate',**args):
                    result = await client.call_tool(tool,args)
                    assert not result.isError, result.content
                    return json.loads(result.content[0].text)
                return call
            ca, dsh = await peer('CodeArts'), await peer('DSH')
            assert (await ca('project_overview'))['lead']=='CodeArts'
            job = await ca(action='delegate',text='Build login page')
            assert (await dsh('collaboration_inbox'))['events'][-1]['id']==job['id']
            await dsh(action='accept',ref=job['id'])
            request = await dsh(action='ask',text='Which response field?')
            field = 'user_'+secrets.token_hex(4)
            version = await ca('publish_artifact',kind='api',title='Login',text=field,
                               stage='defined',ref=request['id'])
            fetched = await dsh(action='fetch',ref=version['id'])
            assert fetched['text']==field
            await dsh(action='adopt',ref=version['id'],text='fixture field mapping')
            await dsh('publish_artifact',title='Mapping',text=fetched['text'],ref=job['id'])
            summary = await ca('project_overview')
            assert summary['requests'][job['id']]['status']=='delivered'
            result = await ca(action='fetch',ref=summary['requests'][job['id']]['result'])
            assert result['text']==field
    finally:
        hub.should_exit = True
        await serving
        sock.close()
