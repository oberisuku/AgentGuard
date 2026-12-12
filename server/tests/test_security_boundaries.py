from _sandbox_loop import run
from app.hub import HubManager
from app.lease import LeaseStore
from app.pathutil import PathContext


def test_file_permits_require_live_matching_call_leases():
    async def scenario():
        calls = []
        async def handler(event):
            calls.append(event)
            return {'verdict': 'ok'}
        hub = HubManager('fixture', handler, LeaseStore())
        class Socket:
            async def send_json(self, message):
                self.reply = message
        first, second = Socket(), Socket()
        hub.connection_ids.update({first: 'first', second: 'second'})
        common = dict(client_os='posix', workspace_root='/work', session_id='chat', path='/work/file')
        async def acquire(mode='write', **fields):
            await hub._dispatch('codearts', first, dict(common, type='lease_request', mode=mode,
                                                      per_call=True, **fields))
            assert first.reply['granted']
            return first.reply['lease_id']
        async def permit(ws=first, **fields):
            frame = dict(common, type='permit_request', tool='write', operation='write', operation_id='operation')
            frame.update(fields)
            await hub._dispatch('codearts', ws, frame)
            return ws.reply
        assert (await permit())['decision'] == 'deny'
        read = await acquire('read')
        assert (await permit(lease_id=read))['decision'] == 'deny'
        hub.lease.release_by_id(read, 'first')
        held = await acquire()
        assert (await permit(second, lease_id=held))['decision'] == 'deny'
        assert (await permit(lease_id=held, session_id='other'))['decision'] == 'deny'
        assert (await permit(lease_id=held, path='/work/other'))['decision'] == 'deny'
        assert not calls
        assert (await permit(lease_id=held))['decision'] == 'allow'
        assert (await permit(lease_id=held, operation_id='another'))['decision'] == 'deny'
        hub.lease.release_by_id(held, 'first')
        assert (await permit(lease_id=held))['decision'] == 'deny'
        assert len(calls) == 1
    run(scenario())


def test_rollback_competes_for_and_holds_a_write_lease_until_ack():
    async def scenario():
        async def handler(event):
            return {'verdict': 'ok'}
        hub = HubManager('fixture', handler, LeaseStore())
        class Socket:
            sent = 0
            async def send_json(self, message):
                self.sent += 1
                args = message['args']
                assert hub.lease.owns(args['lease_id'], 'posix:///work/file', 'host', 'write')
                await hub._dispatch('codearts', self, dict(type='instruction_ack',
                    instruction_id=message['instruction_id'], operation_id=args['operation_id'],
                    ok=True, result='success', content_digest=args['content_digest']))
        ws = Socket()
        hub.conns['codearts'] = ws
        hub.connection_ids[ws] = 'host'
        hub.conn_ctx['codearts'] = dict(client_os='posix', workspace_root='/work')
        hub.conn_caps['codearts'] = {'rollback': True}
        granted, _, held = hub.lease.acquire_scoped(PathContext('posix', '/work'), '/work/file', 'reader', 'read')
        assert granted
        args = dict(session_id='chat', operation_id='operation', path='/work/file', content='original',
                    content_digest='digest', triggered_by='admin')
        result = await hub.restore_snapshot('codearts', 'host', args)
        assert result['error_code'] == 'E_LEASE_CONFLICT' and ws.sent == 0
        hub.lease.release_by_id(held, None)
        result = await hub.restore_snapshot('codearts', 'host', args)
        assert result['result'] == 'success'
        assert hub.lease.status() == {}
    run(scenario())
