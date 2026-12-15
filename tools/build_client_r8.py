"""Build the Windows download and six-file R3/R4 static upgrade."""
from pathlib import Path
import zipfile,hashlib,json,re,sys
root=Path(__file__).resolve().parents[1]
client_only='--client-only' in sys.argv
out=root/'server/data/acceptance/release-1214-r8'
if client_only:out=root/'dist/r8'
out.mkdir(parents=True,exist_ok=True)
old=out.parent/'release-1214-r3'
def build(name,items):
    with zipfile.ZipFile(out/name,'w',zipfile.ZIP_DEFLATED) as z:
        for n,data in items.items():
            if n.endswith('.py'):compile(data,n,'exec')
            z.writestr(n,data)
    with zipfile.ZipFile(out/name) as z:
        assert not z.testzip() and all(z.read(k)==v for k,v in items.items())
    return (out/name).read_bytes()
def sha(data):
    return hashlib.sha256(data).hexdigest()
def bundle():
    ide=root/'extension/ide'
    ver=json.loads((ide/'package.json').read_text('utf8'))['version']
    templates=root/'tools/vsix'
    vsix={n:(templates/n).read_bytes().replace(b'@VERSION@',ver.encode()) for n in ('extension.vsixmanifest','[Content_Types].xml')}
    for name in ['package.json','README.md',*json.loads((ide/'package.json').read_text('utf8'))['files']]:
        vsix['extension/'+name.lower()]=(ide/name).read_bytes()
    filename=f'agentguard-console-{ver}.vsix'
    patterns=('extension-dsh/src/**/*.js','extension-dsh/package.json','extension-dsh/cordis.patch.yml',
              'extension-dsh/README.md','extension/hooks/dist/*.js','extension/hooks/dist/build-info.json',
              'extension/skills/agentguard-collaboration/SKILL.md','tools/connect.py','tools/assistant_cli.py',
              'server/app/__init__.py','server/app/collaboration_mcp.py')
    client={p.relative_to(root).as_posix():p.read_bytes() for pattern in patterns for p in sorted(root.glob(pattern))}
    if not {'extension/hooks/dist/index.js','extension/hooks/dist/build-info.json'}<=client.keys():
        raise SystemExit('Run npm ci and npm run build in extension/hooks first.')
    p='extension-dsh/cordis.patch.yml'
    client[p]=re.sub(rb'(?m)^ +token: dev-token-change-me\r?\n',b'',client[p])
    hooks=root/'extension/hooks'
    for file in (hooks/'dist').iterdir():
        if file.suffix=='.js' or file.name=='build-info.json':
            vsix['extension/guard/'+file.name]=file.read_bytes()
    vsix['extension/guard/package.json']=b'{"type":"module"}'
    ws=hooks/'node_modules/ws'
    for file in ws.rglob('*'):
        if file.is_file():
            vsix['extension/guard/node_modules/ws/'+file.relative_to(ws).as_posix()]=file.read_bytes()
    assert 'extension/guard/node_modules/ws/package.json' in vsix
    client[filename]=build(filename,vsix)
    client['AgentGuard.cmd']=(root/'tools/AgentGuard.cmd').read_bytes().replace(b'\r\n',b'\n').replace(b'\n',b'\r\n')
    client['README.txt']='''AgentGuard Windows R8
准备 CodeArts、Python 3.11 至 3.13、Node.js LTS（含 npm）。DSH 可选。
解压到固定目录，在 PowerShell 运行 .\\AgentGuard.cmd check-env 检查环境。双击 AgentGuard.cmd 选择操作。
1 安装或更新。输入单独的项目路径。新项目直接回车仅使用 CodeArts，选 2 添加 DSH。
  安装包内 .vsix 侧栏扩展。只有双端用户需要安装 extension-dsh 和助手给出的 dsh-mcp 目录。
2 启动项目。先退出所需应用。在 CodeArts 侧栏添加空间，读取项目文件并批准工作区，查看操作记录。
3 仅双端需要配对。复制网页本机助手配置后粘贴，勿将任何接入码或配对配置发给智能体。
4 检查连接。仅使用 CodeArts 无须配对。
5 仅启动 CodeArts。双端项目也可临时使用，不改变原有设置。
6 创建桌面快捷方式。7 逐个复制 DSH 插件路径，在插件管理器中分别添加两个本地目录。
从侧栏创建的项目可选 7 补齐双端配置。切换项目前完全退出 DSH，选 2 启动后在 DSH 打开相同文件夹。
首次安装可回车创建测试目录，或输入 ? 浏览。
后续添加 DSH 时，选 1 更新原项目，选双端并沿用原空间。安装 DSH 插件后重新启动两个应用并配对。
https://agentguard.gsr1.cn/ui/#/guide
'''.encode('utf-8-sig')
    web={n:(root/'server/web'/n).read_bytes() for n in ['index.html','tour.html','experience.js','security_pages.js','work_queue.js']}
    web['clients.zip']=build('clients.zip',client)
    if client_only:
        print(out/'clients.zip')
        return
    with zipfile.ZipFile(old/'ecs.zip') as z:
        before={n:sha(z.read('server/web/'+n)) for n in web}
    with zipfile.ZipFile(out.parent/'release-1214-r4/release1214r4.pyz') as r4:
        before={n:(before[n],sha(r4.read(n)) if n in r4.namelist() else before[n]) for n in web}
    with zipfile.ZipFile(out.parent/'release-1214-r5/release1214r5.pyz') as r5:
        before={n:(*before[n],sha(r5.read(n))) if n in r5.namelist() else before[n] for n in web}
    with zipfile.ZipFile(out.parent/'release-1214-r6/release1214r6.pyz') as r6:
        before={n:(*before[n],sha(r6.read(n))) if n in r6.namelist() else before[n] for n in web}
    with zipfile.ZipFile(out.parent/'release-1214-r7/release1214r7.pyz') as r7:
        before={n:(*before[n],sha(r7.read(n))) if n in r7.namelist() else before[n] for n in web}
    after={n:sha(b) for n,b in web.items()}
    script=(root/'tools/patch_web_r8.py').read_text('utf8').replace('BEFORE = {}','BEFORE = '+repr(before)).replace('AFTER = {}','AFTER = '+repr(after))
    build('release1214r8.pyz',{'__main__.py':script.encode(),**web})
    checks=''.join(sha((out/n).read_bytes())+'  '+n+'\n' for n in ('release1214r8.pyz','clients.zip',filename))
    (out/'SHA256SUMS.txt').write_text(checks)
    print(checks)
if __name__=='__main__':bundle()
