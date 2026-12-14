from fastapi.testclient import TestClient
from app.spaces import create_app
from test_spaces import headers
import pytest
import json
import httpx
import time
from app import collaboration_analysis as analysis
from app.semantic_alerts import HuaweiJudge
from app.collaboration import Action, mutate, workspace_key
from fastapi import HTTPException


def test_workspace_key_normalizes_windows_and_preserves_owner_and_posix_case():
    key = workspace_key("owner", r"I:\Team\Login", "windows")
    assert key == workspace_key("owner", "i:/team/login", "windows")
    assert key != workspace_key("other", "i:/team/login", "windows")
    assert key != workspace_key("owner", "i:/team/another", "windows")
    assert workspace_key("owner", "/Team", "posix") != workspace_key("owner", "/team", "posix")
    assert workspace_key("owner", "relative", "windows") is None


def test_schema_description_preserves_sensitive_value_rejection():
    s = dict(events=[], requests={}, versions={}, uses={})
    def ask(text):
        return mutate(s, "DSH", Action(call_id="one", action="ask", text=text))
    assert "类型" in ask("字段 password: string，token: 字符串")["text"]
    for value in ["password: string123", "token: example", "password: string, token: example"]:
        with pytest.raises(HTTPException) as error:
            ask(value)
        assert error.value.detail == "E_COLLAB_SENSITIVE"


def test_receipts_require_matching_permission():
    import sqlite3
    from app.collaboration import SUCCESS_COUNT
    with sqlite3.connect(":memory:") as db:
        db.execute("CREATE TABLE operation_evidence(event_id,session_id,operation_id,at,segment,state,task_id)")
        for i, (sid,task,at) in enumerate([("s","t",2),("other","t",2),("s","other",2),("s","t",0)]):
            db.execute("INSERT INTO operation_evidence VALUES (1,?,?,?,'permission','allow',?)",(sid,i,at,task))
            db.execute("INSERT INTO operation_evidence VALUES (2,'s',?,3,'execution','success',NULL)",(i,))
        assert db.execute(SUCCESS_COUNT,("s",1,"t")).fetchone()[0] == 0
        db.execute("UPDATE operation_evidence SET task_id='t' WHERE operation_id=0 AND segment='execution'")
        assert db.execute(SUCCESS_COUNT,("s",1,"t")).fetchone()[0] == 1


def test_repair_delivery_keeps_history():
    s = dict(events=[], requests={}, versions={}, uses={})
    def op(actor, action, ref="", **kwargs):
        return mutate(s, actor, Action(call_id="x", action=action, ref=ref, text="reason", **kwargs))["id"]
    a,b = "CodeArts","DSH"
    request = op(b,"ask")
    old = op(a,"publish",request,title="draft")
    current = op(a,"publish",title="final")
    with pytest.raises(HTTPException):
        op(a,"withdraw",old)
    with pytest.raises(HTTPException):
        op(b,"correct",request,previous=current)
    op(a,"correct",request,previous=current)
    assert s["events"][-1]["old_result"] == old
    assert s["requests"][request]["result"] == current
    op(a,"withdraw",old)
    assert s["versions"][old]["withdrawn"] and not s["versions"][old]["current"]
    with pytest.raises(HTTPException):
        op(b,"fetch",old)


def test_transitive_review_uses_only_explicit_dependencies():
    s = dict(events=[],requests={},versions={},uses={})
    def op(actor, action, ref="", **fields):
        return mutate(s, actor, Action(call_id="test",action=action,ref=ref,text="item",**fields))["id"]
    a,b="CodeArts","DSH"
    v1=op(a,"publish",title="interface")
    op(b,"fetch",v1)
    op(b,"adopt",v1)
    page=op(b,"publish",title="page",inputs=[v1])
    op(a,"fetch",page)
    op(a,"adopt",page)
    report=op(a,"publish",title="test",inputs=[page])
    other=op(b,"publish",title="independent")
    v2=op(a,"publish",title="interface",previous=v1)
    assert s["versions"][page]["blocked_by"]==[v1]
    assert s["versions"][report]["blocked_by"]==[page]
    assert "blocked_by" not in s["versions"][other]
    with pytest.raises(HTTPException):
        op(a,"check",page)
    op(b,"fetch",v2)
    op(b,"check",v2)
    updated=op(b,"publish",title="page",previous=page,inputs=[v2])
    assert "blocked_by" not in s["versions"][updated]
    assert s["versions"][report]["blocked_by"]==[page]
    op(a,"fetch",updated)
    op(a,"check",updated)
    final=op(a,"publish",title="test",previous=report,inputs=[updated])
    assert "blocked_by" not in s["versions"][final]


@pytest.mark.asyncio
async def test_advisory_uses_only_intents(monkeypatch):
    data = dict(goal="login", intents={"DSH":"login", "CodeArts":"login"},
                versions={},requests={"1":{"actor":"DSH","status":"pending","text":"PRIVATE_BODY"},
                                      "2":{"actor":"CodeArts","status":"pending"}})
    assert len(analysis.rules(data)) == 2
    monkeypatch.setattr(analysis, "configured_judge", lambda: None)
    assert (await analysis.advise(data))["status"] == "unavailable"
    monkeypatch.setattr(analysis, "configured_judge", lambda: HuaweiJudge("https://example.invalid", "fixture", "test"))
    def mock(request):
        assert b"PRIVATE_BODY" not in request.content
        assert "progress" not in json.loads(json.loads(request.content)["messages"][1]["content"])
        value = '{"relation":"shared","potential_conflict":"review","next_step":"confirm"}'
        return httpx.Response(200,json={"choices":[{"message":{"content":value}}]})
    assert (await analysis.advise(data,httpx.MockTransport(mock)))["status"] == "suggestion"
    data.update(uses={"entry":{"stale":False}}, versions={
        "1":{"current":False},
        "2":dict(current=True,actor="CodeArts",kind="api",stage="implemented",
                 version=2,title="PRIVATE_TITLE",text="PRIVATE_BODY",source="PRIVATE_PATH")})
    def check_progress(request):
        assert b"PRIVATE_" not in request.content
        p = json.loads(json.loads(request.content)["messages"][1]["content"])["progress"]
        assert p["links"][0]["id"]=="2" and p["links"][0]["version"]==2
        assert p["published"] == [dict(actor="CodeArts",kind="api",stage="implemented",version=2)]
        assert p["pending_by_sender"] == {"CodeArts":1,"DSH":1}
        assert p["adoptions"] == 1 and p["stale"] == p["affected"] == 0
        return httpx.Response(200,json={"choices":[{"message":{"content":'{"relation":"a","potential_conflict":"b","next_step":"c"}'}}]})
    assert (await analysis.advise(data,httpx.MockTransport(check_progress),include_progress=True))["status"] == "suggestion"
    for req in data["requests"].values():
        req["status"] = "reply"
    assert not any(analysis.progress(data)["pending_by_sender"].values())


def test_handoff(tmp_path):
    seed = 'local-' + 'z'*40
    with TestClient(create_app(tmp_path, seed)) as c:
        account = c.post('/space/bootstrap', headers=headers(seed), json={
            'name': 'Dev', 'kind': 'private', 'manager_name': 'Owner'}).json()
        web, agent = [headers(account['tokens'][k]) for k in ('web', 'exec')]
        def bind(sid, root='/demo', runtime='1'):
            args = dict(session_id=sid, workspace_root=root, client_os='posix', host='test',
                        runtime_id=runtime)
            url = '/space/workspaces/register'
            r = c.post(url, headers=agent, json=args).json()
            if r['state'] == 'pending':
                c.post('/space/workspaces/'+r['workspace_id']+'/approve', headers=web)
                r = c.post(url, headers=agent, json=args).json()
            assert r['state'] == 'ready'
        bind('a')
        bind('b')
        bind('other','/other')
        path = '/collaboration'
        for sid, host in [('a','codearts'),('b','dsh'),('other','codearts')]:
            now = time.time()
            ev = dict(session_id=sid, agent=host, type="message_added", timestamp=now,
                      payload=dict(message_id="msg-"+sid, message=dict(role="user",content="task",timestamp=now)))
            assert c.post('/events',headers=agent,json=ev).is_success
        assert c.get(path,headers=web).json()["candidates"] == [{"codearts":["a"],"dsh":["b"]}]
        pair = dict(goal='登录功能', codearts='a', dsh='b')
        assert c.post(path, headers=web, json={**pair,'dsh':'other'}).status_code == 409
        created = c.post(path, headers=web, json=pair).json()
        assert not c.get(path,headers=web).json()["candidates"]
        room = path+'/'+created['id']
        a,b = [{**agent,'X-Collaboration-Key':created['keys'][k]} for k in ('CodeArts','DSH')]
        def act(who, n, op, text='', ref='', code=200, **more):
            res = c.post(room+'/sync', headers=who, json=dict(call_id=str(n),action=op,
                         text=text,ref=ref,**more))
            assert res.status_code == code, res.text
            if code == 200:
                return res.json()['result']['id']
        assert c.post(room+'/sync',headers=agent).status_code == 403
        assert c.post(room+'/mode/lead',headers=agent).status_code == 403
        act(a,1,'delegate','test',code=403)
        assert c.post(room+'/mode/lead',headers=web).is_success
        act(b,1,'delegate','test',code=403)
        act(b,2,'publish','secret=example',title='Demo',code=422)
        v = act(a,2,'publish','user_id',title='登录规范',kind='standard')
        task = act(a,3,'delegate','实现登录',v)
        marker = c.post(path+'/checkpoint', headers=agent, json=dict(session_id='b',runtime_id='1'))
        assert marker.json()['marker']
        assert c.post(path+'/checkpoint', headers=agent,
                      json=dict(session_id='b',runtime_id='old')).status_code == 403
        assert act(a,3,'delegate','实现登录',v) == task
        act(a,3,'delegate','变化',v,409)
        act(b,3,'accept',ref=task)
        act(b,4,'accept',ref=task,code=409)
        ask = act(b,5,'ask','接口?')
        notice = c.get('/collaboration/notices',headers=web).json()['items'][0]
        assert notice['actor']=='DSH' and notice['event']==ask and notice['action']=='ask'
        assert 'text' not in notice and 'goal' not in notice
        assert c.get('/collaboration/notices',headers=agent).status_code==403
        before = c.post(room+'/sync',headers=a).json()['project']
        preview = dict(call_id='4',action='preview',text='GET /login',ref=ask,title='接口',kind='api')
        checked = c.post(room+'/sync',headers=a,json=preview).json()
        assert checked['result'] == {'valid': True, 'published': False}
        assert checked['project'] == before
        act(a,4,'preview','secret=example',ask,title='接口',kind='api',code=422)
        assert c.post(room+'/sync',headers=a).json()['project'] == before
        first = act(a,4,'publish','GET /login',ask,title='接口',kind='api')
        act(b,6,'fetch',ref=first)
        act(b,7,'adopt','Login.vue',first)
        act(b,8,'publish','Login.vue',task,title='页面')
        new = act(a,5,'publish','POST /login',title='接口',kind='api',previous=first)
        def overview():
            return c.get(path,headers=web).json()['rooms'][0]
        assert list(overview()['uses'].values())[0]['stale']
        act(b,9,'check','ok',first,409)
        act(b,10,'fetch',ref=new)
        act(b,11,'check','Login.vue updated',new)
        assert not list(overview()['uses'].values())[0]['stale']
        pending = act(a,6,'delegate','更多测试')
        c.post(room+'/mode/free',headers=web)
        act(b,12,'accept',ref=pending,code=409)
        bind('b', runtime='2')
        assert c.post(room+'/sync',headers=b).status_code == 403
        prior=overview()
        resume=dict(resume=prior['id'],goal=prior['goal'],codearts='a',dsh='b')
        assert c.post(path,headers=agent,json=resume).status_code == 403
        restored=c.post(path,headers=web,json=resume)
        assert restored.is_success,restored.text
        assert overview()['versions']==prior['versions']
        assert c.post(room+'/sync',headers=a).status_code == 403
        assert c.post(room+'/sync',headers=b).status_code == 403
        assert c.post(room+'/sync',headers={**agent,'X-Collaboration-Key':restored.json()['keys']['DSH']}).is_success
        assert c.post(room+'/mode/close',headers=web).is_success
        assert overview()['closed']
