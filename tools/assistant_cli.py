"""Local menu for the Windows client bundle."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import connect

def shortcut():
    folder=connect.PROJECT
    if not (folder/'AgentGuard.cmd').is_file():
        folder=folder/'tools'
    script="""$ErrorActionPreference='Stop'
$shell=New-Object -ComObject WScript.Shell
$path=Join-Path ([Environment]::GetFolderPath('DesktopDirectory')) 'AgentGuard.lnk'
$target=Join-Path $env:AG_HELPER_DIR 'AgentGuard.cmd'
if (!(Test-Path -LiteralPath $target -PathType Leaf)){exit 1}
$link=$shell.CreateShortcut($path)
if ((Test-Path -LiteralPath $path) -and $link.TargetPath -ne $target){exit 2}
$link.TargetPath=$target
$link.Arguments=''
$link.WorkingDirectory=$env:AG_HELPER_DIR
$link.Save()
"""
    try:
        result=subprocess.run(['powershell.exe','-NoProfile','-NonInteractive','-Command',script],
                              env=dict(os.environ,AG_HELPER_DIR=str(folder)))
        print({0:'已创建桌面快捷方式 AgentGuard。',2:'桌面已有其他同名快捷方式，未覆盖。'}.get(result.returncode,'创建失败，可继续双击 AgentGuard.cmd。'))
    except OSError:
        print('无法创建快捷方式，可继续双击 AgentGuard.cmd。')


def guide_dsh(base):
    if connect.project_mode(base)!='team':
        print('请先选 1 更新项目，并选 2 添加 DSH。')
        return
    print('在 DSH 打开插件管理器 → 添加插件 → 本地目录。依次安装以下两个目录，勿选择包内的文件。')
    for label,path in [('操作守卫',connect.PROJECT/'extension-dsh'),('协作 MCP 配置',base/'dsh-mcp')]:
        if not (path/'package.json').is_file():
            raise ValueError('目录缺失，请重新解压并选 1 更新项目')
        print(label,path)
        if input('按回车复制此目录，安装完成后再继续；输入 n 跳过复制：').lower()!='n':
            try:
                subprocess.run(['powershell.exe','-NoProfile','-NonInteractive','-Command','Set-Clipboard -Value $env:AG_PLUGIN_DIR'],env=dict(os.environ,AG_PLUGIN_DIR=str(path)),check=True)
                print('已复制目录。请粘贴至 DSH 并确认安装。')
            except (OSError,subprocess.CalledProcessError):
                print('请手动复制上方路径。')
    print('同名同路径已安装可跳过。旧版配置包请仅卸载对应旧包，再添加新目录。保存工作并完全退出两端后选 2。')


def finish_setup(mode,base):
    if os.name!='nt' or not sys.stdin.isatty():
        return
    if input('创建桌面快捷方式？[Y/n] ').strip().lower() in ('','y'):
        shortcut()
    vsix=connect.PROJECT/'agentguard-console-0.3.4.vsix'
    cli=shutil.which('codearts-agent.cmd')
    if not cli and (Path('I:/CodeArts Agent/bin/codearts-agent.cmd')).is_file():
        cli='I:/CodeArts Agent/bin/codearts-agent.cmd'
    installed=False
    if cli and vsix.is_file() and input('通过 CodeArts 安装本包侧栏扩展？[y/N] ').lower()=='y':
        try:
            installed=subprocess.run([cli,'--install-extension',vsix.name],cwd=vsix.parent).returncode==0
        except OSError:
            pass
    if not installed:
        print('若尚未安装，请在 CodeArts 扩展 → … → 从 VSIX 安装中选择',vsix)
    if mode=='team' and input('现在逐步复制 DSH 插件路径？[Y/n] ').lower() in ('','y'):
        guide_dsh(base)
    print('保存工作并完全退出需启动的应用，再打开助手选 2。首次使用请在 CodeArts 侧栏添加空间。')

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
    print('6 创建桌面快捷方式    7 DSH 插件安装引导')
    choice=(sys.argv[1] if len(sys.argv)>1 else '') or input('选择序号：').strip()
    if choice=='6':
        return shortcut()
    if choice not in ('1','2','3','4','5','7'):
        raise ValueError('请选择 1 至 7')
    previous=os.environ.get('AGENTGUARD_ASSISTANT_TARGET') or (connect.read(last)['workspace'] if last.exists() else '')
    if choice=='1' and not previous:
        previous=str(Path.home()/'AgentGuardDemo')
    value=input(f'项目路径，回车使用 [{previous}]，输入 ? 浏览文件夹：').strip().strip('"') or previous
    if value=='?':
        try:
            from tkinter.filedialog import askdirectory
            value=askdirectory(title='选择项目文件夹（可在窗口中新建）',mustexist=False)
        except (ImportError,RuntimeError):
            value=input('请输入项目完整路径：').strip().strip('"')
    if not value:
        raise ValueError('请指定测试项目')
    target=Path(value).expanduser().resolve()
    base=connect.folder(target)
    if base.is_relative_to(target) or base.resolve()!=base or connect.PROJECT.is_relative_to(target) or target.is_relative_to(connect.PROJECT):
        raise ValueError('请选择与客户端解压目录分开的测试项目')
    if choice=='1' and not target.exists() and input(f'创建测试项目 {target} 和 README.md？[Y/n] ').strip().lower() in ('','y'):
        target.mkdir(parents=True)
        with (target/'README.md').open('x',encoding='utf8') as file:
            file.write('# AgentGuard 测试项目\n\n测试编号 AG-DEMO-01\n')
    if not target.is_dir():
        raise ValueError('请选择存在的项目文件夹')
    # A sidebar-created workspace has a profile but no explicit assistant mode.
    upgrade=False
    if choice in ('2','7') and (base/'profile.json').is_file() and connect.project_mode(base)=='solo':
        print('当前目录仅接入 CodeArts，单独打开 DSH 不会自动加入这个项目。')
        if choice=='7' or not (base/'client-mode.json').exists():
            upgrade=input('沿用此空间并补齐双端配置？[y/N] ').strip().lower()=='y'
            if upgrade:
                print('配置后先完成插件安装，再完全退出两个应用，用助手选 2 启动。')
                choice='1'
    if choice=='7':
        return guide_dsh(base)
    args=[sys.executable,str(connect.PROJECT/'tools/connect.py')]
    def command(action,*extra):
        subprocess.run([*args,action,'--workspace',str(target),*extra],check=True)
    if choice=='1':
        default='2' if connect.project_mode(base)=='team' else '1'
        answer='2' if upgrade else input(f'是否使用 DSH？1 仅 CodeArts    2 CodeArts + DSH（回车选 {default}）：').strip() or default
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
        if not connect.bundled_runtime(config) and not (config/'node_modules/ws/package.json').exists():
            npm=shutil.which('npm.cmd')
            if not npm or input('安装项目 Hook 所需的 ws@8？[y/N] ').lower()!='y':
                raise ValueError('请先安装 Node.js 和 ws@8')
            subprocess.run([npm,'install','--prefix','.','--ignore-scripts','--no-audit','--no-fund','ws@8'],cwd=ensure_dir(config),check=True)
        reuse=(base/'profile.json').is_file() and input('继续使用该项目原有的空间接入码？[Y/n] ').strip().lower() in ('','y')
        command('install','--mode',mode,*(['--reuse'] if reuse else []))
        if (base/'profile.json').exists():
            connect.save(last,{'workspace':str(target)})
            finish_setup(mode,base)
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
