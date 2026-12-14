"""Local menu for the Windows client bundle."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import connect

def choose_exe(label, default, filename, optional=False):
    default=Path(default)
    hint=f'回车使用 {default}' if default.is_file() else ('回车跳过' if optional else '请输入完整路径')
    if optional:
        hint+='，输入 0 仅启动 CodeArts'
    while True:
        value=input(f'{label} 程序路径（{hint}）：').strip().strip('"')
        if optional and (value=='0' or (not value and not default.is_file())):
            return None
        p=Path(value or default)
        if p.is_file() and p.name.lower()==filename.lower():
            return p.resolve(strict=True)
        print(f'未找到 {filename}，请重新选择。')
        if optional:
            hint='回车跳过，仅启动 CodeArts'
            default=Path()

def require_closed(*names):
    import csv
    listing=subprocess.check_output([str(Path(os.environ['SystemRoot'])/'System32/tasklist.exe'),'/fo','csv','/nh'])
    running={row[0].lower() for row in csv.reader(listing.decode('mbcs',errors='replace').splitlines()) if row}
    for name in names:
        if name.lower() in running:
            raise ValueError(f'请保存工作并完全退出 {name} 后再试，避免沿用旧工作区。')


def run():
    last=Path.home()/'.agentguard'/'last-project.json'
    print('1 安装或更新    2 启动项目    3 配对或恢复（仅双端）    4 检查连接\n5 仅启动 CodeArts（无需 DSH）')
    choice=(sys.argv[1] if len(sys.argv)>1 else '') or input('选择序号：').strip()
    if choice not in ('1','2','3','4','5'):
        raise ValueError('请选择 1 至 5')
    previous=os.environ.get('AGENTGUARD_ASSISTANT_TARGET') or (connect.read(last)['workspace'] if last.exists() else '')
    value=input(f'测试项目路径，回车使用上次目录 [{previous}]：').strip().strip('"') or previous
    if not value:
        raise ValueError('请指定测试项目')
    target=Path(value).resolve(strict=True)
    base=connect.folder(target)
    if not target.is_dir() or base.is_relative_to(target) or base.resolve()!=base or connect.PROJECT.is_relative_to(target) or target.is_relative_to(connect.PROJECT):
        raise ValueError('请选择与客户端解压目录分开的测试项目')
    args=[sys.executable,str(connect.PROJECT/'tools/connect.py')]
    def command(action,*extra):
        subprocess.run([*args,action,'--workspace',str(target),*extra],check=True)
    if choice=='1':
        default='2' if connect.project_mode(base)=='team' else '1'
        answer=input(f'是否使用 DSH？1 仅 CodeArts    2 CodeArts + DSH（回车选 {default}）：').strip() or default
        if answer not in ('1','2'):
            raise ValueError('请选择 1 或 2')
        mode='team' if answer=='2' else 'solo'
        if mode=='team':
            try:
                from mcp.server.fastmcp import FastMCP
            except ImportError:
                subprocess.run([sys.executable,'-I','-m','pip','install','mcp>=1.2,<2'],check=True)
        config=target/'.codeartsdoer'
        if config.resolve()!=config or (config/'node_modules').resolve()!=config/'node_modules':
            raise ValueError('请使用独立配置目录')
        if not (config/'node_modules/ws/package.json').exists():
            npm=shutil.which('npm.cmd')
            if not npm or input('安装项目 Hook 所需的 ws@8？[y/N] ').lower()!='y':
                raise ValueError('请先安装 Node.js 和 ws@8')
            subprocess.run([npm,'install','--prefix','.','--ignore-scripts','--no-audit','--no-fund','ws@8'],cwd=ensure_dir(config),check=True)
        reuse=(base/'profile.json').is_file() and input('继续使用该项目原有的空间接入码？[Y/n] ').strip().lower() in ('','y')
        command('install','--mode',mode,*(['--reuse'] if reuse else []))
        if (base/'profile.json').exists():
            connect.save(last,{'workspace':str(target)})
            if mode=='team':
                print('请按快速开始的双端说明安装插件，完全退出后选 2。')
    elif choice in ('2','5'):
        if not (base/'profile.json').exists():
            raise ValueError('先选择 1 安装')
        require_closed('codearts-agent.exe')
        ca=choose_exe('CodeArts',Path(shutil.which('codearts-agent.cmd') or 'I:/CodeArts Agent/bin/codearts-agent.cmd').parent.parent/'codearts-agent.exe','codearts-agent.exe')
        ds=None
        if choice=='2' and connect.project_mode(base)=='team':
            ds=choose_exe('DSH',r'D:\ds_agent\DeepSeek Harness.exe','DeepSeek Harness.exe',optional=True)
            if ds:
                require_closed('DeepSeek Harness.exe')
                command('dsh','--exe',str(ds))
        env={k:v for k,v in os.environ.items() if not k.startswith('AGENTGUARD_')}
        env.update(AGENTGUARD_CODEARTS_PROFILE=str(base/'profile.json'),AGENTGUARD_WORKSPACE_ROOT=str(target),
                   AGENTGUARD_ASSISTANT_DIR=str(connect.PROJECT))
        subprocess.Popen([str(ca),'--new-window',str(target)],cwd=target,env=env)
        connect.save(last,{'workspace':str(target)})
        if ds:
            print('双端已请求启动。工具未加载时选 5，绑定变化时在原任务恢复协作后选 3。')
        else:
            print('已请求启动 CodeArts。请在侧栏确认空间，打开项目后发起一次只读操作。')
    else:
        if not (base/'profile.json').is_file():
            raise ValueError('请先选择 1 安装')
        if choice=='3' and connect.project_mode(base)=='solo':
            print('仅 CodeArts 无须配对。如需添加 DSH，选 1 更新并选择双端。')
            return
        command('pair' if choice=='3' else 'check')

def ensure_dir(path):
    path.mkdir(exist_ok=True)
    return path

if __name__=='__main__':
    try:
        run()
    except (ValueError,KeyError,OSError,subprocess.CalledProcessError) as exc:
        print('操作未完成。',str(exc) if type(exc) is ValueError else type(exc).__name__)
        sys.exit(1)
