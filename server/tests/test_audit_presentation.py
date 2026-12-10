from _sandbox_loop import run
from test_denials_view import add_denial
from test_permission_reviews import ADMIN, EXEC, client, permit, seed, set_up


def test_audit_cards_keep_workspace_scope_and_role_boundaries(tmp_path, monkeypatch):
    store = set_up(tmp_path, monkeypatch)

    async def scenario():
        await seed(store)
        async with client() as api:
            bind = {'task_id': 't', 'client_os': 'windows', 'workspace_root': 'C:/work'}
            reply = await api.post('/sessions/chat/bind', headers=EXEC,
                                   json={**bind, 'conversation_title': '  Release notes  '})
            assert reply.status_code == 200
            assert (await api.post('/sessions/chat/bind', headers=EXEC, json=bind)).status_code == 200
            assert (await api.post('/sessions/private/bind', headers=ADMIN,
                                   json={**bind, 'conversation_title': 'Admin session'})).status_code == 200
            approval = int((await permit('chat', 'folder/notes.txt'))['approval_id'])
            denial = await add_denial(store, 'C:/work/private/draft.txt', strict=True)
            outside = await add_denial(store, 'C:/elsewhere/hidden.txt', strict=True)
            foreign = await add_denial(store, 'C:/work/private/secret.txt', strict=True, session='private')

            async def context(kind, ids, headers=ADMIN):
                response = await api.post('/ui/audit-context', json={'kind': kind, 'ids': ids}, headers=headers)
                assert response.status_code == 200 and response.headers['cache-control'] == 'no-store'
                assert 'C:/work' not in response.text
                return response.json()['items']

            found = (await context('approval', [approval]))[str(approval)]
            assert found['conversation_title'] == 'Release notes'
            assert found['relative_target'] == 'folder/notes.txt'
            assert found['occurred_at'] > 0 and found['agent'] == 'codearts'
            matches = await context('denial', [denial, outside, foreign], EXEC)
            assert str(foreign) not in matches
            assert matches[str(denial)]['relative_target'] is None
            items = await context('denial', [denial, outside])
            assert items[str(denial)]['relative_target'] == 'private/draft.txt'
            assert items[str(outside)]['relative_target'] is None
            await api.post('/sessions/chat/bind', headers=ADMIN, json={**bind, 'task_id': 'other-task'})
            assert (await context('approval', [approval]))[str(approval)]['conversation_title'] is None
            assert await context('approval', [approval], EXEC) == {}

    run(scenario())
