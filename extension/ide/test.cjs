'use strict';
/* T19 侧边栏 + 本地 Web 入口的 IDE API 替身测试（非真实宿主验收）。 */
const assert=require('node:assert/strict');
const Module=require('node:module');

let provider, humanChoice=null, approvalPost=0, deniedPost=0;
let approvalStatus='pending', deniedState='pending', deniedDetailFail=false;
const warnings=[], errors=[];
const commands=new Map();
const secretValues=new Map([['agentguard.adminToken','fixture-secret'],['agentguard.approvalToken','fixture-approval'],['agentguard.adminOrigin','http://127.0.0.1:8080']]);
const context={
  subscriptions:[],
  secrets:{get:async k=>secretValues.get(k),store:async(k,v)=>secretValues.set(k,v),delete:async k=>secretValues.delete(k)},
};
const dispose=()=>({dispose(){}});
const ui={
  ConfigurationTarget:{Global:1},
  Uri:{parse:v=>v},
  env:{openExternal:async()=>true},
  workspace:{getConfiguration:()=>({get:()=> 'http://127.0.0.1:8080',update:async()=>{}})},
  commands:{registerCommand:(name,fn)=>{commands.set(name,fn);return dispose();}},
  window:{
    registerWebviewViewProvider:(_id,value)=>{provider=value;return dispose();},
    showWarningMessage:(title,options)=>{
      if(options?.modal){return new Promise(resolve=>{humanChoice=resolve;});}
      warnings.push(title); return Promise.resolve();
    },
    showErrorMessage:async v=>{errors.push(String(v));},
    showInputBox:async()=>undefined,
  },
};
const load=Module._load;
Module._load=function(name,...args){return name==='vscode'?ui:load.call(this,name,...args);};
global.fetch=async(url,options={})=>{
  assert.equal(options.headers?.['X-AgentGuard-Token'],'fixture-secret');
  const method=options.method||'GET';
  if(method==='POST'){
    if(url.includes('/denied/')&&url.includes('/resolve')){
      deniedPost++; deniedState='allow'; return {ok:true,json:async()=>({ok:true})};
    }
    if(url.includes('/confirm')){
      approvalPost++; const body=JSON.parse(options.body);
      assert.equal(body.action,'confirm'); assert.equal(body.one_time,true);
      approvalStatus='confirmed'; return {ok:true,json:async()=>({ok:true})};
    }
    return {ok:true,json:async()=>({ok:true})};
  }
  if(url.includes('/approvals')) return {ok:true,json:async()=>[{
    id:1,task_id:'task <img>',session_id:'session',operation:'write',
    path:'a.txt',reason:'fixture',status:approvalStatus}]};
  if(url.includes('/denied')){
    if(deniedDetailFail && url.includes('include_targets=true')) {
      return {ok:false,status:403,json:async()=>({detail:'E_PAYLOAD_FORBIDDEN'})};
    }
    const target=url.includes('include_targets=true')?'/repo/a.py':'<目标已脱敏>';
    return {ok:true,json:async()=>[{
      id:7,session_id:'session',task_id:'task',tool:'bash',operation:'write',
      target,reason:'当前路径规则禁止此操作',state:deniedState}]};
  }
  if(url.includes('/session-permissions')) return {ok:true,json:async()=>[
    {session_id:'session',task_id:'task',permissions:[{path:'<已脱敏>',level:'read'}]}]};
  if(url.includes('/command-records')) return {ok:true,json:async()=>[]};
  if(url.includes('/console')) return {ok:true,body:{cancel(){}},json:async()=>({})};
  return {ok:true,json:async()=>[]};
};
const next=()=>new Promise(resolve=>setImmediate(resolve));
const settle=async()=>{for(let i=0;i<10;i++)await next();};
(async()=>{
  const extension=require('./extension.cjs');
  assert.equal(extension.hubUrl('http://127.0.0.1:8080'),'http://127.0.0.1:8080');
  assert.throws(()=>extension.hubUrl('http://user:password@localhost'));
  assert.throws(()=>extension.hubUrl('http://example.com'));
  extension.activate(context);
  let onMsg=()=>dispose();
  const view={webview:{html:'',options:{},onDidReceiveMessage:cb=>{onMsg=cb;return dispose();}}};
  provider.resolveWebviewView(view);
  await settle();

  // T19：入口齐全 + 计数 + 凭证不外泄 + 转义
  assert.equal(view.badge.value,1,'待审批计数角标');
  for(const label of ['待审批','被拒操作','会话权限','配置连接','打开 Web 控制台']){
    assert.ok(view.webview.html.includes(label),'侧边栏入口: '+label);
  }
  assert.ok(!view.webview.html.includes('fixture-secret'),'凭证不进入 webview');
  assert.ok(view.webview.html.includes('task &lt;img&gt;'),'服务端字符串被转义');
  assert.ok(!commands.has('agentguard.approve'),'无 Agent 可调用的批准命令');
  assert.equal(approvalPost,0,'未点击前不提交审批');
  assert.ok(humanChoice,'存在原生模态审批');

  // 原生批准一次；再次批准不应重复提交
  humanChoice('批准一次');
  await settle();
  assert.equal(approvalPost,1,'批准只提交一次');
  await onMsg({action:'approve',id:1});
  await settle();
  assert.equal(approvalPost,1,'已完成项不再重复提交');

  // P2：详情读取失败必须中止，不得用脱敏数据提交放行
  deniedState='pending'; deniedDetailFail=true;
  await onMsg({action:'release',id:7});
  await settle();
  assert.equal(deniedPost,0,'详情失败不提交放行');
  assert.ok(errors.some(v=>v.includes('无法读取真实目标')),'详情失败给出重试提示');
  deniedDetailFail=false;

  // 侧边栏放行被拒：先确认再提交（复用 /denied/{id}/resolve，仅本次）
  const releaseP=onMsg({action:'release',id:7});
  await settle();
  assert.ok(humanChoice,'放行需确认');
  humanChoice('确认放行');
  await releaseP;
  await settle();
  assert.equal(deniedPost,1,'侧边栏放行被拒记录一次');
  assert.ok(view.webview.html.includes('被拒操作 0'),'放行后侧边栏计数归零（同源刷新）');

  // Web 不可用：提示仍可用（核心操作不依赖 Web）
  const realFetch=global.fetch;
  global.fetch=async()=>({ok:false,status:503,body:{cancel(){}},json:async()=>({})});
  await onMsg({action:'open'});
  await settle();
  global.fetch=realFetch;
  assert.ok(warnings.some(w=>w.includes('Web 控制台未就绪')),'Web 未启动给出指引');

  // P1：Hub 地址变更后不自动携带凭证（需重新确认）
  secretValues.set('agentguard.adminOrigin','http://127.0.0.1:9999');
  await onMsg({action:'refresh'});
  await settle();
  assert.ok(view.webview.html.includes('Hub 地址已变更'),'地址变更需重新确认凭证');
  secretValues.set('agentguard.adminOrigin','http://127.0.0.1:8080');

  for(const s of context.subscriptions)s.dispose();
  console.log('IDE_T19_SIDEBAR_PASS');
})().catch(error=>{for(const s of context.subscriptions)s.dispose();console.error(error);process.exitCode=1;});
