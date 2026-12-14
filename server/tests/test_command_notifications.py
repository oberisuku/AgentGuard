from _sandbox_loop import run
from app.policy import DEFAULT_POLICY
from test_security_hardening import client, emit, isolated
from app import main


def test_notifications_use_real_permit_decisions_and_are_read_only(tmp_path, monkeypatch):
    store = isolated(tmp_path, monkeypatch)
    monkeypatch.setattr(main.policy_service, '_snapshot', DEFAULT_POLICY)
    async def scenario():
        await store.init()
        await store.insert_task('task', 'Commands', '/work', client_os='posix')
        await store.insert_permission('task', '/work/**', 'write')
        await store.bind_session('mine', 'task', principal='exec', client_os='posix', workspace_root='/work')
        await store.bind_session('other', 'task', principal='admin', client_os='posix', workspace_root='/work')
        for index, (sid, tokens) in enumerate([('mine', ['echo']), ('mine', ['rm', 'raw-secret-argument']), ('other', ['rm'])], 1):
            result = await emit(sid, 'tool_pre_execute', dict(tool='bash', operation_id=f'op-{index}', call_id=f'op-{index}',
                strict_context=True, command_guard='on', in_guard_list=True, parsed=True,
                risk_tokens=tokens, risk_tokens_version=DEFAULT_POLICY.risk_tokens_version,
                command='raw-secret-command', runtime_id=None), index, permit=True)
            assert result['verdict'] == ('ok' if tokens == ['echo'] else 'block')
        # Observation-only frames must not duplicate the authoritative permit notification.
        await emit('mine', 'tool_pre_execute', dict(tool='bash', command_guard='on', risk_tokens=['rm'], parsed=True), 4)
        async with client('test-exec') as api:
            path = '/notifications?type=command'
            # A permit is not an execution result; a later receipt must still appear after the cursor.
            waiting = (await api.get(path + '&after_id=0')).json()['items']
            assert len(waiting) == 1 and waiting[0]['decision'] == 'deny'
            watermark = waiting[0]['notification_id']
            await emit('mine', 'tool_result', dict(tool='bash', operation_id='op-1', call_id='op-1', state='success'), 5)
            late = (await api.get(path + '&after_id=' + str(watermark))).json()['items']
            assert len(late) == 1 and late[0]['decision'] == 'allow' and late[0]['status'] == 'result_recorded'
            assert late[0]['occurred_at'] == 5, 'a late result uses receipt time, not the old permit time'
            result = await api.get(path)
            assert result.status_code == 200, result.text
            entries = result.json()['items']
            assert len(entries) == 2 and all(row['session_id'] == 'mine' for row in entries)
            assert {row['decision'] for row in entries} == {'allow', 'deny'}
            assert 'raw-secret' not in result.text and 'command=' not in result.text
            assert (await api.get(path + '&session_id=other')).status_code == 403
            assert (await api.get(path + '&limit=1')).json()['next_cursor']
            first = (await api.get(path + '&after_id=0&limit=1')).json()
            assert first['next_after'] == first['items'][0]['notification_id']
            following = (await api.get(path + '&after_id=' + str(first['next_after']))).json()['items']
            assert len(following) == 1 and following[0]['notification_id'] > first['next_after']
            assert (await api.get(path + '&cursor=1&after_id=0')).status_code == 422
            assert (await api.get('/notifications?type=preference')).status_code == 200
        async with client('invalid') as api:
            assert (await api.get('/notifications?type=command')).status_code == 401
    run(scenario())
