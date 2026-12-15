"""Apply R8 static assets only to an active R3 Hub."""
import hashlib,os,sys,subprocess,tempfile,zipfile
from pathlib import Path
BEFORE = {}
AFTER = {}
server=Path('/opt/agentguard-hub/releases/collaboration-20261214-r3/server')
def digest(b):
    return hashlib.sha256(b).hexdigest()
def require(ok,msg):
    if not ok:raise RuntimeError(msg)
def get(path):
    return subprocess.check_output(['curl','--noproxy','*','-fsS','--max-time','12','http://127.0.0.1:18190'+path])
def put(path,data):
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as f:
        tmp=Path(f.name)
        try:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
            os.fchmod(f.fileno(),0o644)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp,path)
    finally:
        tmp.unlink(missing_ok=True)
def deploy(web,package,apply,base):
    require(set(BEFORE)==set(AFTER)=={'clients.zip','security_pages.js','work_queue.js','index.html','tour.html','experience.js'},'use the packaged release')
    require(web.resolve()==web and web.is_dir(),'unexpected web path')
    with zipfile.ZipFile(package) as z:
        assets={n:z.read(n) for n in AFTER}
    require({n:digest(b) for n,b in assets.items()}==AFTER,'package integrity failed')
    require(get('/health'),'hub offline')
    require(all((web/n).is_file() and not (web/n).is_symlink() for n in assets),'invalid destinations')
    prev={n:(web/n).read_bytes() for n in assets}
    for n,b in prev.items():
        require(digest(b) in (*BEFORE[n],AFTER[n]),'unexpected local change: '+n)
        require(get('/ui/'+n)==b,'unexpected running version: '+n)
    print('PREFLIGHT_PASS',flush=True)
    if not apply:return
    if prev==assets:
        print('R8_ALREADY_INSTALLED')
        return
    backup=Path(tempfile.mkdtemp(dir=base,prefix='agentguard-r8-'))
    print('Backup:',backup,flush=True)
    for n,b in prev.items():
        (backup/n).write_bytes(b)
        require((backup/n).read_bytes()==b,'backup failed')
    changed=[]
    try:
        for n in ['clients.zip','security_pages.js','work_queue.js','experience.js','tour.html','index.html']:
            require((web/n).read_bytes()==prev[n],'file changed during deployment')
            changed.append(n)
            put(web/n,assets[n])
        for n,b in assets.items():
            require(get('/ui/'+n)==b,'verification failed: '+n)
        require(get('/health'),'health check failed')
        print('R8_DEPLOY_PASS')
    except BaseException:
        for n in reversed(changed):put(web/n,prev[n])
        print('R8_FILES_RESTORED')
        raise
if __name__=='__main__':
    require(sys.argv[1:] in (['--check'],['--apply']),'use --check or --apply')
    require(os.geteuid()==0,'root required')
    pid=int(subprocess.check_output(['systemctl','show','agentguard-hub.service','-p','MainPID','--value']))
    require(pid>0 and Path('/proc',str(pid),'cwd').resolve()==server,'expected running R3 release')
    deploy(server/'web',sys.argv[0],sys.argv[1]=='--apply','/root')
