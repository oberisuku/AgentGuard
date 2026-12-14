"""Local-only walkthrough. Scripted participants, real collaboration routes and storage."""
import asyncio
import secrets
import socket
import tempfile
from pathlib import Path

import httpx
import uvicorn

from .spaces import create_app


async def seed_demo(url, bootstrap):
    async with httpx.AsyncClient(base_url=url, trust_env=False) as client:
        async def send(path, token, key='', **body):
            r = await client.post(path, headers={'X-AgentGuard-Token':token,
                                  'X-Collaboration-Key':key}, json=body)
            r.raise_for_status()
            return r.json()

        tokens = (await send('/space/bootstrap', bootstrap, name='协同演示 · 模拟会话',
                             kind='private', manager_name='Demo'))['tokens']
        web, agent = tokens['web'], tokens['exec']
        for name in ('CodeArts','DSH'):
            reg = dict(session_id=name+'-demo',runtime_id='demo',workspace_root='/sample',
                       host=name,client_os='posix')
            path = '/space/workspaces/register'
            row = await send(path, agent, **reg)
            if row['state']=='pending':
                await send('/space/workspaces/'+row['workspace_id']+'/approve',web)
                await send(path,agent,**reg)
        pair = await send('/collaboration',web,goal='登录功能联调 · 脚本演示',
                          codearts='CodeArts-demo',dsh='DSH-demo')
        room = '/collaboration/'+pair['id']
        await send(room+'/mode/lead',web)
        async def act(role, op, text='', ref='', **more):
            r = await send(room+'/sync',agent,pair['keys'][role],action=op,text=text,
                           ref=ref,call_id=secrets.token_hex(8),**more)
            return r['result']['id']
        a,b='CodeArts','DSH'
        await act(a,'intent','制定接口规范，开发后端并复核前端交付')
        standard = await act(a,'publish','统一使用 user_id，登录失败显示错误信息',
                             title='用户模块规范',kind='standard',stage='defined')
        job = await act(a,'delegate','开发登录页面，处理登录成功与错误状态',standard)
        await act(b,'accept',ref=job)
        req = await act(b,'ask','请提供登录地址和返回字段')
        v1 = await act(a,'publish','{"method":"POST","path":"/login","returns":["user_id","session_id"]}',req,
                       title='登录接口',stage='defined',kind='api')
        await act(b,'fetch',ref=v1)
        await act(b,'adopt','Login.vue 使用 session_id',v1)
        await act(b,'publish','已完成表单与错误提示，等待联调',job,title='登录页',
                  source='Login.vue',stage='implemented',inputs=[v1])
        v2 = await act(a,'publish','{"method":"POST","path":"/login","returns":["user_id","access_token"]}',previous=v1,
                       title='登录接口',stage='implemented',kind='api')
        await act(a,'review','请复核登录页使用的 session_id 字段',v2)
        return web


async def main():
    with tempfile.TemporaryDirectory() as tmp, socket.socket() as sock:
        sock.bind(('127.0.0.1',0))
        url = 'http://127.0.0.1:'+str(sock.getsockname()[1])
        seed = secrets.token_hex(32)
        hub = uvicorn.Server(uvicorn.Config(create_app(Path(tmp),seed),log_level='error'))
        serving = asyncio.create_task(hub.serve(sockets=[sock]))
        try:
            while not hub.started and not serving.done():
                await asyncio.sleep(.05)
            web = await seed_demo(url,seed)
            print('Local scripted demo / Ctrl+C to stop:',url+'/ui/#/collaboration',
                  '\nTemporary web login:',web,flush=True)
            await serving
        finally:
            hub.should_exit = True
            await serving


if __name__ == '__main__':
    asyncio.run(main())
