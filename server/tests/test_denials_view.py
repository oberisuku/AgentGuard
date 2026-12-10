import sqlite3
import time
from pathlib import Path
from app.models import AuditRecord
from test_permission_reviews import ADMIN, EXEC, client, seed, set_up
from _sandbox_loop import run


async def add_denial(store, path, *, strict, call_id=None, session='chat'):
    payload = {'tool': 'write', 'operation': 'write', 'path': path,
               'client_os': 'windows', 'workspace_root': 'C:/work'}
    if strict:
        payload['strict_context'] = True
    if call_id:
        payload['call_id'] = call_id
    return await store.insert_audit(AuditRecord(
        session_id=session, agent='codearts', type='tool_pre_execute', timestamp=time.time(),
        verdict='block', task_id='t', permission_basis='权限禁止：C:/work/private/**',
        payload=payload,
    ))


def test_denial_details_group_legacy_attempts_and_preserve_scope(tmp_path: Path, monkeypatch):
    store = set_up(tmp_path, monkeypatch)

    async def scenario():
        await seed(store)
        await store.bind_session('chat', 't', principal='exec', client_os='windows', workspace_root='C:/work')
        await store.bind_session('other', 't', principal='admin', client_os='windows', workspace_root='C:/work')
        path = 'C:/work/private/sensitive-name.txt'
        observed = await add_denial(store, path, strict=False, call_id='legacy')
        permit = await add_denial(store, path, strict=True)
        separate_obs = await add_denial(store, path, strict=False, call_id='call-A')
        separate_permit = await add_denial(store, path, strict=True, call_id='call-B')
        other = await add_denial(store, path, strict=True, session='other')

        async with client() as api:
            detail = await api.get(f'/denied/{observed}', headers=EXEC)
            item = detail.json()
            assert item['denied_id'] == permit
            assert item['records'] == [{'id': observed, 'type': 'observation'}, {'id': permit, 'type': 'permit'}]
            assert item['record_type'] == 'permit' and item['rule_id'] and item['can_release']
            assert 'sensitive-name.txt' not in detail.text and 'C:/work' not in detail.text
            assert (await api.get(f'/denied/{other}', headers=EXEC)).status_code == 404
            assert (await api.get(f'/denied/{other}', headers=ADMIN)).status_code == 200

            raw = await api.get('/denied', headers=EXEC)
            assert [row['denied_id'] for row in raw.json()['items']] == [separate_permit, separate_obs, permit, observed]
            first = await api.get('/denied?grouped=true&limit=2', headers=EXEC)
            assert [row['denied_id'] for row in first.json()['items']] == [separate_permit, separate_obs]
            last = await api.get(f"/denied?grouped=true&limit=2&cursor={first.json()['next_cursor']}", headers=EXEC)
            assert [row['denied_id'] for row in last.json()['items']] == [permit]
            assert last.json()['next_cursor'] is None

            release_url = f'/denied/{permit}/release'
            assert (await api.post(release_url, headers=EXEC, json={'scope': 'session'})).status_code == 403
            assert (await api.post(release_url, headers=ADMIN, json={'scope': 'session'})).status_code == 200
            assert (await api.post(release_url, headers=ADMIN, json={'scope': 'session'})).status_code == 409
            assert (await api.get(f'/denied/{observed}', headers=EXEC)).json()['status'] == 'released'
            ignore_url = f'/denied/{separate_permit}/ignore'
            assert (await api.post(ignore_url, headers=ADMIN)).json()['status'] == 'ignored'
            assert (await api.post(ignore_url, headers=ADMIN)).status_code == 409
            pending = await api.get('/denied?grouped=true&status=pending', headers=EXEC)
            assert [row['denied_id'] for row in pending.json()['items']] == [separate_obs]

        with sqlite3.connect(store.db_path) as db:
            actions = db.execute("SELECT action FROM admin_audit WHERE action LIKE 'denied_%' ORDER BY id").fetchall()
            assert actions == [('denied_release',), ('denied_ignore',)]
            assert db.execute("SELECT session_id,operation FROM task_authorizations").fetchall() == [('chat', 'write')]

    run(scenario())
