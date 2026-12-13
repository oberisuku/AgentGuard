"""Single-process coordination boundary. File locks are local deployment guards, not distributed leases."""
from __future__ import annotations

import logging
import os
import uuid
from contextlib import contextmanager
from pathlib import Path

from starlette.responses import JSONResponse

INSTANCE_ID = uuid.uuid4().hex
log = logging.getLogger(__name__)


def diagnostics():
    return dict(deploy_mode='single_process', state_store_type={'persistent': 'sqlite', 'coordination': 'memory'},
                instance_id=INSTANCE_ID, supported_workers=1, distributed_coordination=False)


@contextmanager
def single_process(database):
    for name in ('WEB_CONCURRENCY', 'UVICORN_WORKERS'):
        value = os.getenv(name, '1')
        if not value.isdecimal() or int(value) != 1:
            log.error('AgentGuard requires exactly one worker; %s is unsupported', name)
            raise RuntimeError('E_DEPLOY_SINGLE_PROCESS_REQUIRED')
    path = Path(database).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(str(path) + '.runtime.lock', 'a+b')
    locked = False
    try:
        # Keep this inode/file for the full process lifetime; never unlink an active lock.
        if handle.seek(0, 2) == 0:
            handle.write(b'0'); handle.flush()
        handle.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            locked = True
        except OSError:
            log.error('Another Hub already owns this database coordination boundary')
            raise RuntimeError('E_DEPLOY_SINGLE_PROCESS_REQUIRED') from None
        yield
    finally:
        if locked:
            handle.seek(0)
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_UN)
        handle.close()


class InstanceBoundary:
    """Clients may pin a request to the instance reported by /health. Drift never mutates state."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope['type'] in ('http', 'websocket'):
            expected = dict(scope.get('headers', [])).get(b'x-agentguard-instance')
            if expected is not None and expected != INSTANCE_ID.encode():
                if scope['type'] == 'http':
                    await JSONResponse({'detail': 'E_SESSION_NOT_LOCAL'}, status_code=409)(scope, receive, send)
                else:
                    await send({'type': 'websocket.close', 'code': 4409, 'reason': 'E_SESSION_NOT_LOCAL'})
                return
        await self.app(scope, receive, send)
