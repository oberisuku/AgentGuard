from pathlib import Path
import importlib.util
import httpx
import pytest

spec = importlib.util.spec_from_file_location('connect',Path(__file__).resolve().parents[2]/'tools/connect.py')
helper = importlib.util.module_from_spec(spec)
spec.loader.exec_module(helper)


def test_install_and_pair(tmp_path,monkeypatch):
    target,base=tmp_path/'demo',tmp_path/'profile'
    config=target/'.codeartsdoer'
    mcp=config/'mcp/mcp_settings.json'
    helper.save(mcp,{'mcpServers':{'other':{}}})
    helper.save(config/'node_modules/ws/package.json',{})
    dist=tmp_path/'extension/hooks/dist'
    for path in ('index.js','build-info.json','../../skills/agentguard-collaboration/SKILL.md'):
        helper.save(dist/path,b'fixture')
    monkeypatch.setattr(helper,'PROJECT',tmp_path)
    def api(req):
        if req.url.path=='/space':
            return httpx.Response(200,json=dict(space_id='s',member_id='m',credential_kind='exec'))
        assert req.url.path=='/collaboration/'+'a'*24+'/sync'
        return httpx.Response(200,json={'actor':req.headers['X-Collaboration-Key']})
    monkeypatch.setattr(helper,'client',lambda *a:httpx.Client(base_url='http://localhost',transport=httpx.MockTransport(api)))
    monkeypatch.setattr('builtins.input',lambda prompt:'y')
    helper.install(target,base,'http://localhost','fixture-exec')
    assert 'other' in helper.read(mcp)['mcpServers']
    assert 'fixture-exec' not in mcp.read_text()
    assert helper.read(next(base.glob('backup-*/workspace/.codeartsdoer/mcp/mcp_settings.json')))=={'mcpServers':{'other':{}}}
    assert (base/'dsh-mcp/cordis.patch.yml').is_file()
    args=helper.read(base/'dsh-mcp/cordis.patch.yml')[0]['insert'][0]['config']['args']
    assert '--workspace' not in args and 'DSH' in args
    with helper.client() as client:
        pair=dict(room='a'*24,keys={r:r for r in helper.ROLES})
        helper.validate_pair(client,pair)
        pair['keys']['DSH']='CodeArts'
        with pytest.raises(ValueError):
            helper.validate_pair(client,pair)


def test_dsh_switch(tmp_path,monkeypatch):
    monkeypatch.setattr(helper,'folder',lambda target: tmp_path/'profiles'/target.name)
    monkeypatch.delenv('AGENTGUARD_DSH_PROFILE',raising=False)
    with pytest.raises(ValueError):
        helper.dsh_workspace()
    for name in ('first','second'):
        project=tmp_path/name
        project.mkdir()
        monkeypatch.setenv('AGENTGUARD_WORKSPACE',str(project))
        if name=='second':
            with pytest.raises(ValueError):
                helper.dsh_workspace()
        profile=helper.folder(project)/'profile.json'
        helper.save(profile,{})
        monkeypatch.setenv('AGENTGUARD_DSH_PROFILE',str(profile))
        assert helper.dsh_workspace()==project
