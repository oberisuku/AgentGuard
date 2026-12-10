import asyncio
import sqlite3
from dataclasses import replace

import httpx

from _sandbox_loop import run
from app import auth, main
from app.audit import AuditStore
from app.config import settings
from app.policy import DEFAULT_POLICY


def test_command_policy_lifecycle(tmp_path, monkeypatch):
    store = AuditStore(str(tmp_path / 'policy.sqlite'))
    monkeypatch.setattr(main, 'store', store)
    monkeypatch.setattr(main.policy_service, '_snapshot', DEFAULT_POLICY)
    monkeypatch.setattr(auth, 'settings', replace(settings, auth_mode='split',
                                                  exec_token='policy-exec', admin_token='policy-admin'))
    admin = {'X-AgentGuard-Token': 'policy-admin'}
    executor = {'X-AgentGuard-Token': 'policy-exec'}
    endpoint = '/policy/command-guard'

    async def scenario():
        await store.init()
        async with httpx.AsyncClient(base_url='http://test', transport=httpx.ASGITransport(
                app=main.app, raise_app_exceptions=False)) as api:
            initial = (await api.get(endpoint, headers=admin)).json()
            assert initial == DEFAULT_POLICY.model_dump(mode='json')
            assert {'dir', 'type', 'git status'} <= set(initial['allow_tokens'])
            assert (await api.get(endpoint)).status_code == 401
            assert (await api.get('/policy/command-policy', headers=admin)).status_code == 404
            assert (await api.put(endpoint, headers=executor, json={})).status_code == 403

            bad = await api.put(endpoint, headers=admin, json={'updated_by': 'fixture',
                                'policy': {**initial, 'unparsable_action': 'allow'}})
            assert bad.status_code == 422
            assert bad.json()['detail'] == {'code': 'E_POLICY_INVALID', 'field': 'policy.unparsable_action'}
            same = await api.put(endpoint, headers=admin, json={'policy': initial, 'updated_by': 'fixture'})
            assert same.json() == initial

            async def update(action):
                return await api.put(endpoint, headers=admin, json={'updated_by': 'fixture',
                                     'policy': {**initial, 'unknown_action': action}})

            results = await asyncio.gather(update('allow'), update('deny'))
            assert sorted(response.status_code for response in results) == [200, 409]
            conflict = next(response for response in results if response.status_code == 409)
            assert conflict.json()['detail'] == 'E_POLICY_VERSION_CONFLICT'
            winner = next(response.json() for response in results if response.status_code == 200)
            assert winner['policy_version'] == 2
            assert winner['updated_by'] == 'admin'
            assert main.policy_service.current().model_dump(mode='json') == winner

            history = (await api.get(f'{endpoint}/history', headers=admin)).json()['items']
            item, = history
            assert item['principal'] == 'admin' and item['new_version'] == 2
            assert item['changed_keys'] == ['unknown_action']
            assert item['before'] == {'unknown_action': 'ask'}
            assert item['after'] == {'unknown_action': winner['unknown_action']}

            with sqlite3.connect(store.db_path) as db:
                records = db.execute("SELECT principal,result FROM admin_audit WHERE action='policy_update' "
                                     'ORDER BY id').fetchall()
                assert records == [('exec', 'denied'), ('admin', 'ok')]
                db.execute("CREATE TRIGGER test_audit_failure BEFORE INSERT ON admin_audit "
                           "WHEN NEW.action='policy_update' BEGIN SELECT RAISE(ABORT,'test'); END")
            failed = await api.put(endpoint, headers=admin, json={'updated_by': 'fixture',
                                   'policy': {**winner, 'guardCommands': False}})
            assert failed.status_code == 500
            assert main.policy_service.current().model_dump(mode='json') == winner
            assert (await api.get(endpoint, headers=admin)).json() == winner
            assert len((await api.get(f'{endpoint}/history', headers=admin)).json()['items']) == 1

        await store.init()
        with sqlite3.connect(store.db_path) as db:
            assert db.execute('SELECT policy_version FROM command_policy WHERE id=1').fetchone() == (2,)

    run(scenario())


def test_existing_policy_default_migration_preserves_custom_rules(tmp_path):
    async def scenario():
        base_tokens = ('ls', 'dir', 'cat', 'type', 'pwd', 'echo', 'head', 'tail', 'grep', 'find',
                       'git status', 'git diff', 'git log')
        legacy = DEFAULT_POLICY.model_copy(update={'allow_tokens': base_tokens})
        customized = legacy.model_copy(update={
            'policy_version': 2, 'updated_by': 'operator', 'updated_at': 10.0,
            'allow_tokens': (*base_tokens, 'fixture-token'),
        })
        for initial, should_upgrade in ((legacy, True), (customized, False)):
            store = AuditStore(str(tmp_path / f'policy-{initial.policy_version}.sqlite'))
            await store.init()
            with sqlite3.connect(store.db_path) as db:
                db.execute('UPDATE command_policy SET payload=?,policy_version=?,updated_by=?,updated_at=?',
                           (initial.model_dump_json(), initial.policy_version, initial.updated_by, initial.updated_at))
            await store.init()
            await store.init()
            with sqlite3.connect(store.db_path) as db:
                data, = db.execute('SELECT payload FROM command_policy').fetchone()
                policy = type(initial).model_validate_json(data)
                history = db.execute('SELECT principal,new_version FROM command_policy_audit').fetchall()
                if should_upgrade:
                    assert policy.allow_tokens == DEFAULT_POLICY.allow_tokens
                    assert policy.policy_version == 2
                    assert history == [('system', 2)]
                    assert db.execute("SELECT principal FROM admin_audit WHERE action='policy_update'").fetchone() == ('system',)
                else:
                    assert policy == initial and history == []

    run(scenario())
