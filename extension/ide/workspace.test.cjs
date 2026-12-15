const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),os=require('node:os'),{pathToFileURL}=require('node:url');
const bundle=path.resolve(process.argv[2]);
const ws=require(path.join(bundle,'workspace.cjs'));
const temp=fs.mkdtempSync(path.join(os.tmpdir(),'ag-test-'));
(async()=>{
try{
 const projects=['甲 目录','甲 目录/子项目','乙项目'].map(name=>{
   const root=path.join(temp,name);fs.mkdirSync(root,{recursive:true});return ws.project(root);
 });
 for(const p of projects){
   assert.equal(ws.state(p),'missing');
   console.log('install');ws.install(p,path.join(bundle,'guard'));
   console.log('installed');assert.equal(ws.state(p),'profile');
   assert.throws(()=>ws.install(p,path.join(bundle,'guard')));
   process.env.AGENTGUARD_WORKSPACE_ROOT=projects[0].root;
   process.env.AGENTGUARD_CODEARTS_PROFILE=projects[0].profile;
   const load=name=>import(pathToFileURL(name).href);
   console.log('import');assert.equal(typeof (await load(p.entry)).AgentGuardPlugin,'function');
   const runtime=await load(path.join(p.runtime,'runtime_config.js'));
   const cfg=runtime.loadRuntimeConfig({directory:projects[0].root,worktree:temp},{origin:'https://example.org',token:'fixture'});
   assert.equal(cfg.workspaceRoot,p.root);
   assert.equal(cfg.sessionId,p.prefix);
   assert.equal((await load(path.join(p.runtime,'space_profile.js'))).profilePath,p.profile);
 }
 assert.equal(new Set(projects.map(p=>p.prefix)).size,3);
 console.log('WORKSPACE_SWITCH_PASS');
}finally{fs.rmSync(temp,{recursive:true,force:true});}
})().catch(e=>{console.error(e);process.exitCode=1});
