"""Local development only. Never pass production credentials to this helper."""
import argparse, json, os, secrets, socket, subprocess, sys, tempfile, time
from pathlib import Path
from urllib import request, error

ROOT = Path(__file__).resolve().parents[1]

def launch():
    ap = argparse.ArgumentParser(description='AgentGuard isolated local review')
    ap.add_argument('--native', action='store_true', help='use current Python environment, no Docker')
    ap.add_argument('--stop', action='store_true', help='stop this local Compose service; keep the named volume')
    ap.add_argument('--port', type=int, default=18726)
    args = ap.parse_args()
    if not 1024 <= args.port <= 65535: ap.error('Invalid local port')
    if args.stop and args.native: ap.error('Use Ctrl+C to stop native mode')
    base = f'http://127.0.0.1:{args.port}'
    boot=secrets.token_urlsafe(36)
    env={k:v for k,v in os.environ.items() if not k.startswith(('AGENTGUARD_', 'AG_LOCAL_', 'UVICORN_','COMPOSE_'))}
    env.update(AG_LOCAL_BOOTSTRAP=boot, AG_LOCAL_PORT=str(args.port))
    compose=['docker','compose','--env-file',os.devnull,'-f',str(ROOT/'compose.local.yaml')]
    if args.stop:
        subprocess.run(compose+['stop','hub'],cwd=ROOT,env=env,check=True); return
    with socket.socket() as s:
        try: s.bind(('127.0.0.1',args.port))
        except OSError: ap.error('Local port is busy. Stop the previous preview or choose --port.')
    with tempfile.TemporaryDirectory(prefix='agentguard-preview-') as td:
        hub=None
        try:
            if args.native:
                env.update(AGENTGUARD_BOOTSTRAP_TOKEN=boot,AGENTGUARD_DB=str(Path(td)/'local.sqlite'),
                    AGENTGUARD_SPACES_DIR=str(Path(td)/'spaces'), AGENTGUARD_RULES_DIR=str(ROOT/'extension/rules'),
                    AGENTGUARD_PUBLIC_URL=base,UVICORN_WORKERS='1')
                hub=subprocess.Popen([sys.executable,'-B','-m','uvicorn','app.spaces:app','--host','127.0.0.1','--port',str(args.port),'--workers','1','--no-access-log'],cwd=ROOT/'server',env=env)
            else:
                subprocess.run(compose+['up','-d','--build','--wait','hub'],env=env,cwd=ROOT,check=True)
            opener=request.build_opener(request.ProxyHandler({}))
            for _ in range(100):
                if hub and hub.poll() is not None: raise SystemExit('Hub stopped during startup')
                try:
                    with opener.open(base+'/ui/',timeout=1) as rsp:
                        if b'ag-site' in rsp.read(): break
                except (TimeoutError,error.URLError): pass
                time.sleep(.25)
            else: raise SystemExit('Local Hub did not become ready')
            body=json.dumps(dict(name='Local review',kind='organization',manager_name='Local reviewer')).encode()
            req=request.Request(base+'/space/bootstrap',body,{'Content-Type':'application/json','X-AgentGuard-Token':boot})
            with opener.open(req,timeout=8) as response: workspace=json.load(response)
            print('Local review: '+base+'/ui/  (dedicated test space only)',flush=True)
            if sys.stdout.isatty():
                print('Local Web token (keep private, never paste in chat): '+workspace['tokens']['web'],flush=True)
            else: print('Web token hidden: run from an interactive terminal to see it.',flush=True)
            if hub:
                print('Ctrl+C stops the native server and discards the temporary space.',flush=True)
                hub.wait()
            else: print('Stop with python tools/local_hub.py --stop. Docker volume is retained.')
        except KeyboardInterrupt: pass
        finally:
            if hub and hub.poll() is None:
                hub.terminate(); hub.wait(timeout=10)
if __name__=='__main__': launch()