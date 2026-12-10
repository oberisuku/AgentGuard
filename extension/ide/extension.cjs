'use strict';
const vscode = require('vscode');
const { randomBytes } = require('node:crypto');

const REDACTED_TARGET = '<目标已脱敏>';

const escape = value => String(value ?? '').replace(/[&<>"']/g, char => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
function hubUrl(value) {
  const url = new URL(value);
  if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password || url.search || url.hash || url.pathname !== '/') {
    throw new Error('请输入不带凭证和路径的 HTTP(S) Hub 地址');
  }
  if (url.protocol==='http:' && !['127.0.0.1','localhost','[::1]'].includes(url.hostname)) throw new Error('远程 Hub 请使用 HTTPS');
  return url.origin;
}

function activate(context) {
  let view, busy=false, disposed=false, popupBusy=false;
  const prompted = new Set(), commandNotices = new Set(), firstTools = new Set();
  let approvals=[], denied=[], permissions=[], error='先配置 Hub 与管理凭证。';
  const address = () => hubUrl(vscode.workspace.getConfiguration('agentguard').get('hubUrl', 'http://127.0.0.1:8080'));
  async function api(path, method='GET', body, approval=false) {
    const admin = await context.secrets.get('agentguard.adminToken');
    const approver = await context.secrets.get('agentguard.approvalToken');
    if (!admin) throw new Error('请先配置管理凭证。');
    // 凭证绑定到用户确认过的 Hub origin；地址变更后不自动携带（P1）。
    const boundOrigin = await context.secrets.get('agentguard.adminOrigin');
    if (boundOrigin !== address()) {
      throw new Error('Hub 地址已变更，请重新配置凭证后再操作。');
    }
    const headers={'Content-Type':'application/json','X-AgentGuard-Token':admin};
    if (approval && approver) headers['X-AgentGuard-Approval']=approver;
    const response=await fetch(address()+path,{method,headers,body:body===undefined?undefined:JSON.stringify(body),signal:AbortSignal.timeout(5000)});
    const data=await response.json().catch(()=>({}));
    if (!response.ok) throw new Error(`${response.status}: ${data.detail ?? '请求失败'}`);
    return data;
  }
  async function configure() {
    const url = await vscode.window.showInputBox({title:'AgentGuard Hub',value:address(),ignoreFocusOut:true});
    if (!url) return;
    const validated=hubUrl(url);
    const admin = await vscode.window.showInputBox({title:'管理凭证（仅保存在 IDE SecretStorage）',password:true,ignoreFocusOut:true});
    if (!admin) return;
    const approval = await vscode.window.showInputBox({title:'独立审批凭证（未设置可留空）',password:true,ignoreFocusOut:true});
    if (approval === undefined) return;
    await vscode.workspace.getConfiguration('agentguard').update('hubUrl',validated,vscode.ConfigurationTarget.Global);
    await context.secrets.store('agentguard.adminToken',admin);
    await context.secrets.store('agentguard.adminOrigin',validated);
    if (approval) await context.secrets.store('agentguard.approvalToken',approval);
    else await context.secrets.delete('agentguard.approvalToken');
    prompted.clear();
    await refresh();
  }
  async function openConsole(section='approvals') {
    try {
      const response=await fetch(address()+'/console',{signal:AbortSignal.timeout(3000)});
      await response.body?.cancel();
      if(!response.ok) throw new Error('控制台不可用');
      const target=['approvals','denied','permissions'].includes(section)?section:'approvals';
      await vscode.env.openExternal(vscode.Uri.parse(address()+'/console#'+target));
    } catch { await vscode.window.showWarningMessage('Web 控制台未就绪。请按 RUNBOOK 启动或更新 Hub；侧边栏审批接口可用时仍可继续使用。'); }
  }
  async function decide(item, requestedAction) {
    const full = await api('/approvals?status=pending&include_targets=true','GET',undefined,true);
    const current = full.find(row=>row.id===item.id && row.status==='pending');
    if (!current) return;
    const action=await vscode.window.showWarningMessage(
      `AgentGuard：${current.operation === 'read' ? '读取' : '写入'}申请 #${current.id}`,
      {modal:true,detail:`任务：${current.task_id}\n会话：${current.session_id}\n目标：${current.path}\n原因：${current.reason}`},
      ...(requestedAction === 'reject' ? ['拒绝并说明','稍后'] : ['批准一次','拒绝并说明','稍后']));
    if (!action || action === '稍后') return;
    let reason='';
    if (action==='拒绝并说明') {
      reason=await vscode.window.showInputBox({title:'拒绝说明（可留空）',ignoreFocusOut:true});
      if (reason === undefined) return;
    }
    const independent=Boolean(await context.secrets.get('agentguard.approvalToken'));
    const result=await api(`/tasks/${encodeURIComponent(current.task_id)}/authorizations/${current.id}/confirm`,'POST',
      {action:action==='批准一次'?'confirm':'reject',one_time:action==='批准一次',reason,
       confirmed_by:independent?'operator':'admin'},true);
    if(result.warning) await vscode.window.showWarningMessage(result.warning);
    await refresh();
  }
  async function resolveDenied(item, action) {
    // 复用同一 /denied + /denied/{id}/resolve；先复读状态防重复放行（与 Web 同源幂等）。
    // 按 id 精确复读，避免记录落在分页/条数窗口外时被误判为已处理（P2）。
    const fresh=await api(`/denied?id=${item.id}`,'GET');
    const current=fresh.find(x=>x.id===item.id && x.state==='pending');
    if(!current) return;
    if(action==='release') {
      // 点击后经权限允许的详情接口获取实际目标（列表仍默认脱敏）；该读取留审计。
      // P2：详情失败/未返回/仍是脱敏占位时必须中止，禁止用脱敏数据提交放行。
      let detail=null;
      try {
        const full=await api(`/denied?id=${current.id}&include_targets=true`,'GET',undefined,true);
        detail=full.find(x=>x.id===current.id);
      } catch(e) { detail=null; }
      if(!detail || !detail.target || detail.target===REDACTED_TARGET) {
        await vscode.window.showErrorMessage('AgentGuard：无法读取真实目标（可能无管理权限或记录已变化），已中止放行，请重试。');
        return;
      }
      const ok=await vscode.window.showWarningMessage(
        `AgentGuard：放行被拒操作 #${detail.id}`,
        {modal:true,detail:`目标：${detail.target||''}\n操作：${detail.operation||''}\n任务：${detail.task_id||'—'}\n会话：${detail.session_id||'—'}\n作用域：仅本次（120 秒内）`},
        '确认放行','取消');
      if(ok!=='确认放行') return;
    }
    await api(`/denied/${encodeURIComponent(item.id)}/resolve`,'POST',
      {action: action==='release'?'allow':'ignore', scope:'once'});
    await refresh();
  }
  function render() {
    if (!view) return;
    const pending=approvals.filter(item=>item.status==='pending');
    view.badge={value:pending.length,tooltip:'待审批'};
    const nonce=randomBytes(18).toString('base64');
    const deniedPending=denied.filter(item=>item.state==='pending');
    const deniedRows=deniedPending.slice(0,10).map(item=>`<article><strong>#${escape(item.id)} · ${escape(item.tool||item.type||'操作')}</strong><p>${escape(item.operation||'')} ${escape(item.target||'')}</p><small>${escape(item.reason||'')}</small><div><button data-action="release" data-id="${escape(item.id)}">放行一次</button><button data-action="ignore" data-id="${escape(item.id)}">忽略</button></div></article>`).join('');
    const rows=pending.map(item=>`<article><strong>#${escape(item.id)} · ${escape(item.operation==='read'?'读取':'写入')}</strong><p>${escape(item.task_id)}<br>${escape(item.session_id)}</p><button data-action="approve" data-id="${escape(item.id)}">核对并审批</button></article>`).join('');
    view.webview.html=`<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'nonce-${nonce}'; script-src 'nonce-${nonce}';"><style nonce="${nonce}">body{font:13px var(--vscode-font-family);color:var(--vscode-foreground);padding:12px}button{background:var(--vscode-button-background);color:var(--vscode-button-foreground);border:0;padding:7px 10px;margin:4px 4px 4px 0;cursor:pointer}article{border-bottom:1px solid var(--vscode-panel-border);padding:12px 0}p{line-height:1.6;overflow-wrap:anywhere}.error{color:var(--vscode-errorForeground)}small{opacity:.75}</style></head><body><h3>审批与权限</h3><p class="error">${escape(error)}</p><button data-action="configure">配置连接</button><button data-action="refresh">刷新</button><button data-action="open">打开 Web 控制台</button><h4>待审批 ${pending.length}</h4>${rows||'<p>暂无待审批操作。</p>'}<h4>被拒操作 ${deniedPending.length}</h4>${deniedRows||'<p>暂无被拒操作。</p>'}<button data-action="denied">打开 Web 批量处理/历史</button><h4>会话权限</h4>${permissions.map(item=>`<p>${escape(item.session_id)}<br><small>任务：${escape(item.task_id)} · ${item.permissions.length} 条规则</small></p>`).join('')||'<p>暂无绑定会话。</p>'}<button data-action="permissions">在 Web 配置权限</button><p><small>侧边栏提供快捷入口，批量配置与历史记录请打开 Web。Web 不可用时仍可在此审批。</small></p><script nonce="${nonce}">const vscode=acquireVsCodeApi();document.querySelectorAll('[data-action]').forEach(button=>button.addEventListener('click',()=>vscode.postMessage({action:button.dataset.action,id:Number(button.dataset.id)})));</script></body></html>`;
  }
  async function refresh() {
    if (busy || disposed) return;
    busy=true;
    try {
      if (!await context.secrets.get('agentguard.adminToken')) { render(); return; }
      [approvals,denied,permissions]=await Promise.all([api('/approvals?status=pending','GET',undefined,true),api('/denied?state=pending&limit=500'),api('/session-permissions')]);
      error='';
      render();
      const fresh=approvals.find(item=>item.status==='pending' && !prompted.has(item.id));
      if (fresh && !popupBusy) {
        prompted.add(fresh.id); popupBusy=true;
        void decide(fresh).catch(err=>vscode.window.showErrorMessage(`AgentGuard：${err.message}`)).finally(()=>{popupBusy=false;});
      }
      const commands=await api('/command-records?limit=30');
      for(const item of commands.reverse()) {
        if(commandNotices.has(item.id)) continue;
        commandNotices.add(item.id);
        const key=`${item.session_id}:${item.tool}:${item.decision}`;
        const first=!firstTools.has(key), high=(item.risk_tokens ?? []).length>0;
        firstTools.add(key);
        const policy=item.notice_policy || 'high-first';
        if(policy==='always' || (policy==='first'&&first) || (policy==='high'&&high) || (policy==='high-first'&&(first||high))) {
          void vscode.window.showWarningMessage(`AgentGuard：${item.tool} → ${item.decision}；风险特征 ${(item.risk_tokens ?? []).join(', ') || '未命中'}`);
        }
      }
      if(commandNotices.size>1000)commandNotices.clear();
    } catch(err) { error=`${err.message}。请确认 Hub 已启动，或检查管理/审批凭证。`; render(); }
    finally { busy=false; }
  }
  context.subscriptions.push(vscode.commands.registerCommand('agentguard.configure',()=>configure().catch(err=>vscode.window.showErrorMessage(err.message))));
  context.subscriptions.push(vscode.commands.registerCommand('agentguard.openConsole',openConsole));
  context.subscriptions.push(vscode.window.registerWebviewViewProvider('agentguard.sidebar',{
    resolveWebviewView(selected) {
      view=selected;
      selected.webview.options={enableScripts:true,localResourceRoots:[]};
      selected.webview.onDidReceiveMessage(async msg=>{
        try {
          if(msg.action==='configure')await configure();
          else if(msg.action==='refresh')await refresh();
          else if(['open','denied','permissions'].includes(msg.action))await openConsole(msg.action);
          else if(msg.action==='approve') {
            const item=approvals.find(x=>x.id===msg.id);
            if(item && !popupBusy) {popupBusy=true;try{await decide(item);}finally{popupBusy=false;}}
          }
          else if(msg.action==='release'||msg.action==='ignore') {
            const item=denied.find(x=>x.id===msg.id);
            if(item) await resolveDenied(item, msg.action);
          }
        } catch(err) {await vscode.window.showErrorMessage(`AgentGuard：${err.message}`);}
      },undefined,context.subscriptions);
      render(); void refresh();
    }
  }));
  const timer=setInterval(refresh,1500); timer.unref?.();
  context.subscriptions.push({dispose(){disposed=true;clearInterval(timer);}});
  void refresh();
}

module.exports={activate,hubUrl};
