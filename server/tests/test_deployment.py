import os
import subprocess
import sys

import httpx
import pytest

from _sandbox_loop import run
from app import main
from app.deployment import diagnostics, single_process


def test_same_database_cannot_have_independent_memory_coordinators(tmp_path):
    database = tmp_path / 'hub.sqlite'
    script = 'from app.deployment import single_process; import sys;\nwith single_process(sys.argv[1]): print("acquired")'
    with single_process(database):
        attempt = subprocess.run([sys.executable, '-B', '-c', script, str(database)],
                                 capture_output=True, text=True, timeout=10)
        assert attempt.returncode != 0 and 'E_DEPLOY_SINGLE_PROCESS_REQUIRED' in attempt.stderr
    # OS releases the guard even when a previous owner exits; no manual deletion is required.
    with single_process(database):
        pass


@pytest.mark.parametrize('name,value', [('WEB_CONCURRENCY', '2'), ('UVICORN_WORKERS', '3'), ('WEB_CONCURRENCY', 'invalid')])
def test_multiple_workers_are_rejected_before_initializing_storage(tmp_path, monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(RuntimeError, match='E_DEPLOY_SINGLE_PROCESS_REQUIRED'):
        with single_process(tmp_path / 'hub.sqlite'):
            pytest.fail('must not initialize independent in-memory coordination')


def test_health_exposes_boundary_and_wrong_instance_never_mutates_state():
    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='http://test') as api:
            response = await api.get('/health')
            status = response.json()
            assert status['deploy_mode'] == 'single_process'
            assert status['state_store_type']['coordination'] == 'memory'
            assert status['instance_id'] == diagnostics()['instance_id']
            assert status['distributed_coordination'] is False
            response = await api.post('/events', headers={'X-AgentGuard-Instance': 'wrong-process'}, json={})
            assert response.status_code == 409 and response.json()['detail'] == 'E_SESSION_NOT_LOCAL'
    run(scenario())
