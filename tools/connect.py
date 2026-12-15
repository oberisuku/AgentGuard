"""Windows / CodeArts terminal setup. Run with the project Python, outside the target workspace."""
import argparse
import getpass
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit

import httpx

PROJECT = Path(__file__).resolve().parents[1]
ORIGIN = 'https://agentguard.gsr1.cn'
ROLES = ('CodeArts','DSH')


def read(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def save(path, content):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as f:
        f.write(content if isinstance(content,bytes) else
                json.dumps(content,ensure_ascii=False,indent=2).encode())
    os.replace(f.name,path)


def folder(target):
    key=hashlib.sha256(os.path.normcase(str(target)).encode()).hexdigest()[:20]
    return Path.home()/'.agentguard'/'projects'/key


def client(origin,token):
    url=urlsplit(origin)
    if (url.scheme!='https' and not (url.scheme=='http' and url.hostname in ('127.0.0.1','localhost'))) or not url.netloc or url.username or url.password or url.path or url.query or url.fragment:
        raise ValueError('需要 HTTPS 服务地址，不能包含路径或凭证')
    return httpx.Client(base_url=origin,headers={'X-AgentGuard-Token':token},
                        trust_env=False,follow_redirects=False,timeout=10)


def validate_pair(api,pair):
    for role in ROLES:
        response=api.post('/collaboration/'+pair['room']+'/sync',
                          headers={'X-Collaboration-Key':pair['keys'][role]})
        response.raise_for_status()
        if response.json()['actor']!=role:
            raise ValueError('协作身份不一致')


def project_mode(base):
    path=base/'client-mode.json'
    if not path.exists():
        # R3/R4 projects were always installed for collaboration.
        return 'team' if (base/'dsh-mcp/package.json').is_file() else 'solo'
    mode=read(path)['mode']
    if mode not in ('solo','team'):
        raise ValueError('项目接入方式无效，请选 1 重新配置')
    return mode


def bundled_runtime(config):
    entry=config/'plugin/index.js'
    return (entry.is_file() and entry.read_bytes().strip()==b"export { AgentGuardPlugin } from '../agentguard-runtime/index.js';"
            and (config/'agentguard-runtime/index.js').is_file()
            and (config/'agentguard-runtime/node_modules/ws/package.json').is_file())


def plans(target,base,mode='team'):
    config=target/'.codeartsdoer'
    plugin=config/'plugin'
    mcp=config/'mcp'/'mcp_settings.json'
    def settings(role):
        args=[str(Path(__file__).resolve()),'serve','--role',role]
        if role=='CodeArts':
            args.extend(['--workspace',str(target)])
        return {'command':sys.executable,'args':args}
    dist=PROJECT/'extension'/'hooks'/'dist'
    if not (dist/'index.js').exists():
        raise ValueError('请先构建 extension/hooks')
    if not bundled_runtime(config) and not (config/'node_modules'/'ws'/'package.json').exists():
        raise ValueError('请先在目标项目中执行 npm install --prefix .codeartsdoer ws@8')
    result={}
    package=plugin/'package.json'
    if package.exists() and read(package).get('type')!='module':
        raise ValueError('现有插件目录与 ES 模块不兼容，未写入')
    if not package.exists():
        result[package]={'type':'module'}
    entry=plugin/'index.js'
    managed=entry.is_file() and entry.read_bytes().strip()==b"export { AgentGuardPlugin } from '../agentguard-runtime/index.js';"
    for p in list(dist.glob('*.js'))+[dist/'build-info.json']:
        result[(config/'agentguard-runtime' if managed else plugin)/p.name]=p.read_bytes()
    if mode=='solo':
        return result
    existing=read(mcp) if mcp.exists() else {}
    existing.setdefault('mcpServers',{})['agentguard-collaboration']=settings('CodeArts')
    result[mcp]=existing
    result[config/'skills'/'agentguard-collaboration'/'SKILL.md']=(PROJECT/'extension'/'skills'/'agentguard-collaboration'/'SKILL.md').read_bytes()
    bundle=base/'dsh-mcp'
    result[bundle/'package.json']={'name':'agentguard-collaboration-mcp-config','version':'0.2.0',
        'dsh':{'bundle':{'patch':'./cordis.patch.yml'}}}
    result[bundle/'cordis.patch.yml']=[{'insert':[{'id':'agentguard-collaboration-mcp',
        'name':'@deepseek-ai/dsh-mcp-client','config':{'serverName':'agentguard_collab',
        'transport':'stdio',**settings('DSH')}}]}]
    return result


def install(target,base,origin,token,mode='team'):
    with client(origin,token) as api:
        identity=api.get('/space').raise_for_status().json()
    if identity['credential_kind']!='exec':
        raise ValueError('请使用客户端接入码')
    plan=plans(target,base,mode)
    profile=base/'profile.json'
    plan[profile]=dict(origin=origin,spaceId=identity['space_id'],memberId=identity['member_id'],token=token)
    plan[base/'client-mode.json']={'mode':mode}
    for dest in plan:
        if not (dest.resolve().is_relative_to(target) or dest.resolve().is_relative_to(base)):
            raise ValueError('路径超出安装目录')
    print('目标目录',target,'\n服务',origin)
    print('仅 CodeArts · 安装操作守卫和空间配置。保留已有协作配置和配对记录。'
          if mode=='solo' else '双端协作 · 安装操作守卫、空间配置、协作技能和 MCP 配置。')
    if input('确认备份并写入？[y/N] ').lower()!='y':
        raise ValueError('已取消配置写入')
    base.mkdir(parents=True,exist_ok=True,mode=0o700)
    backup=Path(tempfile.mkdtemp(dir=base,prefix='backup-'))
    for dest in plan:
        if dest.is_file():
            rel=dest.relative_to(base) if dest.is_relative_to(base) else Path('workspace')/dest.relative_to(target)
            save(backup/rel,dest.read_bytes())
    print('备份目录',backup)
    for dest,content in plan.items():
        save(dest,content)
    if mode=='solo':
        print('仅 CodeArts 配置完成。安装侧栏扩展后选 2 启动，选 4 检查连接。')
        return
    print('DSH 可通过插件管理器安装 MCP 配置包',base/'dsh-mcp')
    print('首次安装或从 0.1.0 升级时安装一次 MCP 配置包。之后用同一客户端选 2 切换项目。')


def serve(base,role):
    sys.path.insert(0,str(PROJECT/'server'))
    from app import collaboration_mcp as bridge
    original=bridge.sync
    async def sync(**body):
        if not (base/'pair.json').exists():
            raise ValueError('请在网页配对并运行 connect.py pair')
        cfg,pair=read(base/'profile.json'),read(base/'pair.json')
        if pair['member']!=cfg['memberId'] or pair['origin']!=cfg['origin']:
            raise ValueError('空间已切换，请重新配对')
        os.environ.update(AGENTGUARD_MCP_HUB_URL=cfg['origin'],AGENTGUARD_EXEC_TOKEN=cfg['token'],
                          AGENTGUARD_COLLAB_ROOM=pair['room'],AGENTGUARD_COLLAB_KEY=pair['keys'][role])
        return await original(**body)
    bridge.sync=sync
    bridge.mcp.run(transport='stdio')


def dsh_workspace():
    root=os.environ.get('AGENTGUARD_WORKSPACE')
    profile=os.environ.get('AGENTGUARD_DSH_PROFILE')
    if root and profile:
        target=Path(root).resolve(strict=True)
        if target.is_dir() and Path(profile).resolve(strict=True)==folder(target)/'profile.json':
            return target
    raise ValueError('DSH 项目与连接配置不匹配，请完全退出后用助手选 2 启动')


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('action',choices=['install','check','pair','serve','dsh'])
    parser.add_argument('--exe',type=Path,default=Path(r'D:\ds_agent\DeepSeek Harness.exe'))
    parser.add_argument('--workspace',type=Path)
    parser.add_argument('--origin',default=ORIGIN)
    parser.add_argument('--role',choices=ROLES)
    parser.add_argument('--mode',choices=['solo','team'])
    parser.add_argument('--reuse',action='store_true')
    args=parser.parse_args()
    if args.action=='serve' and args.role=='DSH' and not args.workspace:
        target=dsh_workspace()
    elif args.workspace:
        target=args.workspace.resolve(strict=True)
    else:
        parser.error('需要 --workspace')
    base=folder(target)
    if not target.is_dir() or base.is_relative_to(target) or base.resolve()!=base:
        raise ValueError('请选择独立的测试项目目录')
    if args.action=='install':
        print('接入地址',args.origin)
        if args.reuse:
            saved=read(base/'profile.json')
            if saved['origin']!=args.origin:
                raise ValueError('已保存的空间地址不同，请重新输入客户端接入码')
            token=saved['token']
        else:
            token=getpass.getpass('客户端接入码：')
        return install(target,base,args.origin,token,args.mode or project_mode(base))
    if args.action=='serve':
        if not args.role:
            parser.error('需要指定宿主')
        return serve(base,args.role)
    solo=project_mode(base)=='solo'
    if solo and args.action!='check':
        raise ValueError('当前项目仅使用 CodeArts，无须配对。需要协作时选 1 切换到双端模式。')
    cfg=read(base/'profile.json')
    with client(cfg['origin'],cfg['token']) as api:
        identity=api.get('/space').raise_for_status().json()
        if identity['member_id']!=cfg['memberId'] or identity['space_id']!=cfg['spaceId'] or identity['credential_kind']!='exec':
            raise ValueError('请重新配置空间')
        print('客户端与空间连接正常')
        if solo:
            if not (target/'.codeartsdoer/plugin/index.js').is_file():
                raise ValueError('缺少 CodeArts 操作守卫，请选 1 重新安装')
            print('仅 CodeArts · 操作守卫文件已安装，无须配对。请在宿主发起一次只读操作确认工作区。')
            return
        if args.action=='dsh':
            exe=args.exe.resolve(strict=True)
            if exe.name.lower()!='deepseek harness.exe':
                raise ValueError('请选择 DeepSeek Harness.exe')
            env=dict({k:v for k,v in os.environ.items() if not k.startswith('AGENTGUARD_')},
                     AGENTGUARD_DSH_PROFILE=str(base/'profile.json'),
                     AGENTGUARD_WORKSPACE=str(target),AGENTGUARD_DSH_MODE='spaces',
                     AGENTGUARD_DSH_TASK='',AGENTGUARD_DSH_COLLAB='1',
                     AGENTGUARD_HTTP=cfg['origin'],AGENTGUARD_DSH_WS='ws'+cfg['origin'][4:]+'/ws/agent')
            subprocess.Popen([str(exe)],cwd=target,env=env)
            print('已请求启动 DSH。请在 DSH 中打开',target,'并在网页核对会话。')
            return
        if args.action=='pair':
            pair=json.loads(getpass.getpass('粘贴网页复制的本机助手配置：'))
            import re
            if not re.fullmatch('[a-f0-9]{24}',pair['room']):
                raise ValueError('任务编号格式不正确')
            validate_pair(api,pair)
            save(base/'pair.json',dict(room=pair['room'],keys={r:pair['keys'][r] for r in ROLES},
                                       member=cfg['memberId'],origin=cfg['origin']))
        elif not (base/'pair.json').exists():
            print('尚未配对，请先在网页协同中心创建任务')
            return
        else:
            pair=read(base/'pair.json')
            if pair['member']!=cfg['memberId'] or pair['origin']!=cfg['origin']:
                raise ValueError('空间已切换，请重新配对')
            validate_pair(api,pair)
        print('CodeArts 与 DSH 配对身份均已验证。请在各宿主实际调用 project_overview 验收。')


if __name__=='__main__':
    try:
        main()
    except (OSError,ValueError,TypeError,KeyError,httpx.HTTPError) as exc:
        print('接入未完成，请检查网络、目录、依赖及接入码。',type(exc).__name__,file=sys.stderr)
        if type(exc) is ValueError:
            print(str(exc),file=sys.stderr)
        sys.exit(1)
