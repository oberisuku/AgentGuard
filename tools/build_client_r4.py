"""Build the Windows download and three-file R3 static upgrade."""
from pathlib import Path
import zipfile,hashlib,json,io,re
root=Path(__file__).resolve().parents[1]
out=root/'server/data/acceptance/release-1214-r4'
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
    with zipfile.ZipFile(ide/'dist/agentguard-console-0.3.0.vsix') as oldvs:
        vsix={k:oldvs.read(k).replace(b'Version="0.3.0"',f'Version="{ver}"'.encode()) if not k.startswith('extension/') else (ide/Path(k).name).read_bytes() for k in oldvs.namelist()}
    filename=f'agentguard-console-{ver}.vsix'
    with zipfile.ZipFile(old/'clients.zip') as baseline:
        client={n:(root/n).read_bytes() for n in baseline.namelist() if n not in ('AgentGuard.cmd','README.txt') and not n.endswith('.vsix')}
    p='extension-dsh/cordis.patch.yml'
    client[p]=re.sub(rb'(?m)^ +token: dev-token-change-me\r?\n',b'',client[p])
    client[filename]=build(filename,vsix)
    client['AgentGuard.cmd']=(root/'tools/AgentGuard.cmd').read_bytes().replace(b'\r\n',b'\n').replace(b'\n',b'\r\n')
    client['README.txt']='''AgentGuard Windows R4
解压到固定目录。准备 Python 3.11 至 3.13 与 Node.js LTS（含 npm），安装后重开终端。
PowerShell 运行 .\\AgentGuard.cmd check-env 检查环境，双击 AgentGuard.cmd 选择操作。
1 安装或更新项目。安装 VSIX、extension-dsh 和助手给出的 dsh-mcp 目录。
  旧版配置包 0.1.0 需在 DSH 中卸载并换成 0.2.0，旧守卫插件也应更新。切换项目时先对新目录运行 1。
2 完全退出两个应用后启动。双方打开同一目录。首次使用在 CodeArts 侧栏添加空间。
3 在网页配对并复制本机助手配置后粘贴。也可从 CodeArts 侧栏点击「启动本机助手」。
4 检查空间和配对。请勿在聊天或录屏中泄露接入码或配对配置。
5 若工具缺失，保留 DSH，关闭全部 CodeArts 窗口后单独启动 CodeArts。绑定失效时从网页原任务恢复后选 3。
https://agentguard.gsr1.cn/ui/#/guide
'''.encode('utf-8-sig')
    web={n:(root/'server/web'/n).read_bytes() for n in ['index.html','tour.html']}
    web['clients.zip']=build('clients.zip',client)
    with zipfile.ZipFile(old/'ecs.zip') as z:
        before={n:sha(z.read('server/web/'+n)) for n in web}
    after={n:sha(b) for n,b in web.items()}
    script=(root/'tools/patch_web_r4.py').read_text('utf8').replace('BEFORE = {}','BEFORE = '+repr(before)).replace('AFTER = {}','AFTER = '+repr(after))
    build('release1214r4.pyz',{'__main__.py':script.encode(),**web})
    checks=''.join(sha((out/n).read_bytes())+'  '+n+'\n' for n in ('release1214r4.pyz','clients.zip',filename))
    (out/'SHA256SUMS.txt').write_text(checks)
    print(checks)
if __name__=='__main__':bundle()
