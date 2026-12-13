"""T22-1: explicit absence evidence, guarded deletion and acknowledged completion."""
import sqlite3

import pytest

from _sandbox_loop import run
from app import main
from app.file_rollbacks import SCHEMA, content_hash
from app.hub import HubManager
from app.lease import LeaseStore
from app.pathutil import PathContext
from test_security_hardening import client, emit, isolated


def setup_host(tmp_path, monkeypatch, *, removal_ack=True):
    store = isolated(tmp_path, monkeypatch)
    target = tmp_path / 'created.txt'
    hub = HubManager('test-exec', main.process_event, LeaseStore())
    monkeypatch.setattr(main, 'hub', hub)
    sent = []

    class Socket:
        async def send_json(self, instruction):
            args = instruction['args']; sent.append(args)
            ack = dict(type='instruction_ack', instruction_id=instruction['instruction_id'], operation_id=args['operation_id'])
            await hub.check_file_lease(self, args['path'], 'write', 's', lease_id=args['lease_id'])
            if content_hash(target.read_bytes()) != args['expect_current_digest']:
                ack.update(ok=False, result='conflict')
            elif args.get('remove'):
                assert 'content' not in args and 'content_digest' not in args
                target.unlink()
                ack.update(ok=True, result='success')
                if removal_ack:
                    ack['removed'] = True
            else:
                target.write_bytes(args['content'].encode())
                ack.update(ok=True, result='success', content_digest=content_hash(target.read_bytes()))
            await hub._dispatch('dsh', self, ack)

    socket = Socket()
    hub.conns['dsh'] = socket
    hub.connection_ids[socket] = 'origin'
    hub.conn_caps['dsh'] = {'rollback': True}
    hub.conn_ctx['dsh'] = {'client_os': 'windows', 'workspace_root': str(tmp_path)}
    return store, target, sent, hub


async def seed(store, target):
    await store.init()
    await store.insert_task('task', 'New file recovery', str(target.parent), client_os='windows')
    await store.insert_permission('task', str(target), 'write')
    await store.bind_session('s', 'task', principal='exec', client_os='windows', workspace_root=str(target.parent))


async def snapshot(target, operation, before, at, **extra):
    fields = dict(snapshot_state='missing', file_existed=False) if before is None else dict(
        snapshot_state='captured', file_existed=True, content=before.decode(), content_digest=content_hash(before))
    fields.update(extra)
    await emit('s', 'fs_write_intent', dict(operation_id=operation, write_intent=True, path=str(target), **fields),
               at, agent='dsh', connection_id='origin')


async def result(target, operation, content, at):
    target.write_bytes(content)
    await emit('s', 'tool_result', dict(operation_id=operation, state='success', target=str(target),
               content_digest=content_hash(content)), at, agent='dsh', connection_id='origin')


def test_new_file_chain_conflicts_authorization_idempotency_and_history(tmp_path, monkeypatch):
    store, target, sent, hub = setup_host(tmp_path, monkeypatch)
    async def scenario():
        await seed(store, target)
        await emit('s', 'tool_pre_execute', dict(operation_id='create', write_intent=True, path=str(target)),
                   1, agent='dsh', connection_id='origin')
        await snapshot(target, 'create', None, 2)
        await result(target, 'create', b'first', 3)
        await snapshot(target, 'edit', b'first', 4)
        await result(target, 'edit', b'second', 5)
        async with client('test-admin') as api, client('test-exec') as exec_api:
            candidates = (await api.get('/sessions/s/rollback-candidates')).json()['items']
            assert candidates[0]['rollbackable'] and candidates[0]['snapshot_ref']
            assert candidates[0]['restore_action'] == 'remove' and candidates[0]['operation_count'] == 2
            assert not sent and target.read_bytes() == b'second'
            body = dict(mode='file_chain', operation_id='create', triggered_by='admin')
            assert (await exec_api.post('/sessions/s/rollback', json=body)).status_code == 403
            target.write_bytes(b'external')
            assert (await api.post('/sessions/s/rollback', json=body, headers={'Idempotency-Key': 'conflict'})).status_code == 409
            assert target.read_bytes() == b'external'
            target.write_bytes(b'second')
            restored = await api.post('/sessions/s/rollback', json=body, headers={'Idempotency-Key': 'restore'})
            assert restored.status_code == 200, restored.text
            assert restored.json()['summary']['success'] == 2 and not target.exists()
            assert all(item['removed'] and item['restore_state'] == 'missing' and item['restore_digest'] is None
                       for item in restored.json()['results'])
            assert (await api.post('/sessions/s/rollback', json=body, headers={'Idempotency-Key': 'restore'})).json()['replayed']
            assert len(sent) == 2 and not hub.file_grants
            assert (await api.get('/sessions/s/rollbacks')).json()['items'][0]['response']['results'][0]['removed']
    run(scenario())


def test_selected_edit_preserves_created_file_and_all_confirmation_removes_it(tmp_path, monkeypatch):
    store, target, sent, _ = setup_host(tmp_path, monkeypatch)
    async def scenario():
        await seed(store, target)
        await snapshot(target, 'create', None, 1)
        await result(target, 'create', b'first', 2)
        await snapshot(target, 'edit', b'first', 3)
        await result(target, 'edit', b'second', 4)
        async with client('test-admin') as api:
            body = dict(mode='selected', operation_ids=['create'], triggered_by='admin')
            assert (await api.post('/sessions/s/rollback', json=body)).status_code == 409
            assert not sent and target.read_bytes() == b'second'
            body['operation_ids'] = ['edit']
            assert (await api.post('/sessions/s/rollback', json=body)).json()['summary']['success'] == 1
            assert target.read_bytes() == b'first'
            assert (await api.post('/sessions/s/rollback', json=dict(mode='session_all', triggered_by='admin'))).status_code == 409
            challenge = (await api.post('/sessions/s/rollback-confirmation')).json()
            assert challenge['remove_file_count'] == 1
            response = await api.post('/sessions/s/rollback', json=dict(mode='session_all', triggered_by='admin',
                                      confirm_token=challenge['confirm_token']))
            assert response.json()['summary']['success'] == 1 and not target.exists()
    run(scenario())


def test_missing_deletion_ack_keeps_unconfirmed_and_reserved_lease(tmp_path, monkeypatch):
    store, target, _, hub = setup_host(tmp_path, monkeypatch, removal_ack=False)
    async def scenario():
        await seed(store, target)
        await snapshot(target, 'create', None, 1)
        await result(target, 'create', b'first', 2)
        async with client('test-admin') as api:
            response = (await api.post('/sessions/s/rollback', json=dict(operation_id='create', triggered_by='admin'))).json()
            assert response['summary']['unconfirmed'] == 1 and not target.exists()
            assert hub.file_grants
        with sqlite3.connect(store.db_path) as db:
            assert db.execute('SELECT count(*) FROM file_rollbacks_completed').fetchone()[0] == 0
    run(scenario())


def test_new_file_removal_requires_original_host_and_exclusive_write_lease(tmp_path, monkeypatch):
    store, target, sent, hub = setup_host(tmp_path, monkeypatch)
    async def scenario():
        await seed(store, target)
        await snapshot(target, 'create', None, 1)
        await result(target, 'create', b'keep', 2)
        async with client('test-admin') as api:
            body = dict(operation_id='create', triggered_by='admin')
            granted, _, lease = hub.lease.acquire_scoped(PathContext(os_family='windows', workspace_root=str(tmp_path)),
                str(target), 'other-reader', 'read', connection_id='other')
            assert granted
            locked = await api.post('/sessions/s/rollback', json=body, headers={'Idempotency-Key': 'locked'})
            assert locked.status_code == 409 and locked.json()['results'][0]['error_code'] == 'E_LEASE_CONFLICT'
            assert not sent and target.read_bytes() == b'keep'
            hub.lease.release_by_id(lease, 'other')
            socket = hub.conns.pop('dsh')
            unavailable = (await api.post('/sessions/s/rollback', json=body, headers={'Idempotency-Key': 'offline'})).json()
            assert unavailable['summary']['failed'] == 1 and not sent and target.exists()
            hub.conns['dsh'] = socket
            restored = (await api.post('/sessions/s/rollback', json=body, headers={'Idempotency-Key': 'retry'})).json()
            assert restored['summary']['success'] == 1 and not target.exists()
    run(scenario())


@pytest.mark.parametrize('fields', [
    {}, dict(file_existed=False, snapshot_state='unreadable'),
    dict(file_existed=False, snapshot_state='missing', content='not empty'),
    dict(file_existed=False, existed=True, snapshot_state='missing'),
    dict(file_existed=False, snapshot_state='missing', content_digest=content_hash(b'other')),
])
def test_unknown_or_contradictory_absence_never_authorizes_deletion(tmp_path, monkeypatch, fields):
    store, target, sent, _ = setup_host(tmp_path, monkeypatch)
    async def scenario():
        await seed(store, target)
        await emit('s', 'fs_write_intent', dict(operation_id='create', write_intent=True, path=str(target), **fields),
                   1, agent='dsh', connection_id='origin')
        await result(target, 'create', b'keep', 2)
        async with client('test-admin') as api:
            item, = (await api.get('/sessions/s/rollback-candidates')).json()['items']
            assert not item['rollbackable'] and item['restore_state'] == 'unavailable'
            assert (await api.post('/sessions/s/rollback', json=dict(operation_id='create', triggered_by='admin'))).status_code == 409
            assert not sent and target.read_bytes() == b'keep'
    run(scenario())


def test_empty_original_is_restored_as_file_and_not_deleted(tmp_path, monkeypatch):
    store, target, sent, _ = setup_host(tmp_path, monkeypatch)
    async def scenario():
        await seed(store, target)
        await snapshot(target, 'edit', b'', 1)
        await result(target, 'edit', b'new', 2)
        async with client('test-admin') as api:
            response = (await api.post('/sessions/s/rollback', json=dict(operation_id='edit', triggered_by='admin'))).json()
            assert response['summary']['success'] == 1
            assert target.is_file() and target.read_bytes() == b'' and not sent[0].get('remove')
    run(scenario())


def test_legacy_snapshot_migration_is_idempotent_and_does_not_infer_absence(tmp_path, monkeypatch):
    store = isolated(tmp_path, monkeypatch)
    legacy = SCHEMA.replace(",\n    before_state TEXT NOT NULL DEFAULT 'unavailable'", '')
    with sqlite3.connect(store.db_path) as db:
        db.executescript(legacy)
        db.execute('INSERT INTO file_snapshots VALUES(?,?,?,?,?,?,?,?,?)', (1, 's', 'empty', 'origin', 'dsh', '/work/a', '/work/a', '', content_hash(b'')))
        db.execute('INSERT INTO file_snapshots VALUES(?,?,?,?,?,?,?,?,?)', (2, 's', 'unknown', 'origin', 'dsh', '/work/b', '/work/b', None, None))
    run(store.init()); run(store.init())
    with sqlite3.connect(store.db_path) as db:
        assert db.execute('SELECT before_state FROM file_snapshots ORDER BY event_id').fetchall() == [('present',), ('unavailable',)]


def test_conflicting_verified_snapshots_cannot_be_overwritten_to_enable_deletion(tmp_path, monkeypatch):
    store, target, sent, _ = setup_host(tmp_path, monkeypatch)
    async def scenario():
        await seed(store, target)
        await snapshot(target, 'create', b'original', 1)
        await snapshot(target, 'create', None, 2)
        await snapshot(target, 'create', None, 3)
        await result(target, 'create', b'keep', 4)
        async with client('test-admin') as api:
            item, = (await api.get('/sessions/s/rollback-candidates')).json()['items']
            assert not item['rollbackable']
            assert (await api.post('/sessions/s/rollback', json=dict(operation_id='create', triggered_by='admin'))).status_code == 409
            assert not sent and target.read_bytes() == b'keep'
    run(scenario())
