import os
import sys
from pathlib import Path
import importlib
from unittest.mock import Mock
import httpx
import pytest


@pytest.fixture
def cli(tmp_path,monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]/'tools'))
    cli=importlib.import_module('assistant_cli')
    helper=cli.connect
    monkeypatch.setattr(Path,'home',classmethod(lambda cls:tmp_path/'home'))
    project=tmp_path/'client'
    monkeypatch.setattr(helper,'PROJECT',project)
    monkeypatch.delenv('AGENTGUARD_ASSISTANT_TARGET',raising=False)
    target=tmp_path/'demo'
    helper.save(target/'.codeartsdoer/node_modules/ws/package.json',{})
    helper.save(project/'extension/hooks/dist/index.js',b'hook')
    helper.save(project/'extension/hooks/dist/build-info.json',{})
    helper.save(project/'extension/skills/agentguard-collaboration/SKILL.md',b'fixture')
    def space(req):
        assert req.url.path=='/space'
        return httpx.Response(200,json={'space_id':'space','member_id':'member','credential_kind':'exec'})
    monkeypatch.setattr(helper,'client',lambda *a:httpx.Client(base_url='http://localhost',transport=httpx.MockTransport(space)))
    monkeypatch.setattr(helper.getpass,'getpass',lambda *a:'fixture')
    def run(args,**kwargs):
        assert args[2] in ('install','check','dsh')
        if args[2]!='dsh':
            with monkeypatch.context() as m:
                m.setattr(sys,'argv',args[1:])
                helper.main()
    monkeypatch.setattr(cli.subprocess,'run',run)
    monkeypatch.setattr(cli.subprocess,'Popen',Mock())
    monkeypatch.setattr(cli,'require_closed',Mock())
    def menu(choice,*answers):
        it=iter([str(target),*answers])
        monkeypatch.setattr('builtins.input',lambda prompt:next(it))
        monkeypatch.setattr(sys,'argv',['assistant_cli.py',choice])
        cli.run()
        assert list(it)==[]
    return cli,target,helper.folder(target),menu


def test_solo_and_later_add_dsh(cli,capsys):
    app,target,base,menu=cli
    menu('1','','y')
    config=target/'.codeartsdoer'
    assert (config/'plugin/index.js').exists()
    assert not (base/'dsh-mcp').exists()
    assert not (config/'mcp').exists() and not (config/'skills').exists()
    menu('4')
    menu('3')
    assert '无须配对' in capsys.readouterr().out
    ca=target/'codearts-agent.exe'
    ca.touch()
    menu('2',str(ca))
    app.require_closed.assert_called_once_with('codearts-agent.exe')
    assert app.subprocess.Popen.call_args.args[0]==[str(ca),'--new-window',str(target)]
    menu('1','2','','y')
    assert (base/'dsh-mcp/package.json').exists()
    assert (config/'mcp/mcp_settings.json').exists()
    assert app.connect.project_mode(base)=='team'
    menu('2',str(ca),'0')
    menu('2',str(ca),str(target/'missing.exe'),'')
    menu('5',str(ca))
    assert app.subprocess.Popen.call_count==4
    ds=target/'DeepSeek Harness.exe'
    ds.touch()
    menu('2',str(ca),str(ds))
    app.require_closed.assert_called_with('DeepSeek Harness.exe')


def test_legacy_team_preserves_pairing(cli):
    app,target,base,menu=cli
    app.connect.save(base/'dsh-mcp/package.json',{})
    app.connect.save(base/'pair.json',{'room':'old-room'})
    app.connect.save(target/'.codeartsdoer/mcp/mcp_settings.json',{'mcpServers':{'other':{}}})
    assert app.connect.project_mode(base)=='team'
    menu('1','','y')
    old=(target/'.codeartsdoer/mcp/mcp_settings.json').read_bytes()
    menu('1','1','','y')
    assert (target/'.codeartsdoer/mcp/mcp_settings.json').read_bytes()==old
    assert app.connect.read(base/'pair.json')['room']=='old-room'
    menu('4')
