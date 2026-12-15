'use strict';
const vscode = require('vscode');
const { randomBytes } = require('node:crypto');
const { mkdirSync, readFileSync, renameSync, rmSync, writeFileSync } = require('node:fs');
const { homedir } = require('node:os');
const { dirname, join } = require('node:path');
const { codeArtsSessionReader } = require('./codearts-session.cjs');

const stylesheet = readFileSync(join(__dirname, 'sidebar.css'), 'utf8');
const actionLabels = { allow: '放行', ask: '询问', deny: '拦截' };

const escape = value => String(value ?? '').replace(/[&<>"']/g, char => (
  { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[char]
));

const recordTime = new Intl.DateTimeFormat('zh-CN', {
  year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit',
  hourCycle: 'h23',
});

const sessionTime = new Intl.DateTimeFormat('zh-CN', {
  month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
});

function timeTag(seconds) {
  if (!Number.isFinite(seconds)) return '';
  const occurred = new Date(seconds * 1000);
  if (!Number.isFinite(occurred.getTime())) return '';
  return '<time datetime="' + occurred.toISOString() + '">' + escape(recordTime.format(occurred)) + '</time>';
}

function presetHint(preset) {
  if (preset.id === 'off') return '停止此会话的审核和操作审计';
  if (preset.readonly) return '仅允许可识别的文件读取，拦截风险操作和黑名单操作';
  const actions = actionLabels[preset.risk] + '风险操作、' + actionLabels[preset.blacklist] + '黑名单操作';
  return preset.id === 'minimal' ? actions + '；仍执行任务权限规则并记录审计' : actions;
}

function hubUrl(value) {
  const url = new URL(value);
  if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password
      || url.search || url.hash || url.pathname !== '/') {
    throw new Error('请输入不带凭证和路径的 HTTP(S) Hub 地址');
  }
  if (url.protocol === 'http:' && !['127.0.0.1', 'localhost', '[::1]'].includes(url.hostname)) {
    throw new Error('远程 Hub 请使用 HTTPS');
  }
  return url.origin;
}

function activate(context) {
  let view, busy = false, disposed = false, popupBusy = false;
  let approvals = [], denials = [], sessions = [], config, selectedSession = '';
  let alertCount = 0, candidateCount = 0;
  let renderedState;
  let observedChat, manuallySelected = false;
  const viewedAt = new Map();
  const readHostSession = codeArtsSessionReader(vscode, context);
  let error = '请先配置 Hub 与管理凭证。';
  const prompted = new Map();
  let activeSpace = context.globalState?.get('agentguard.activeSpace');
  let credentialVersion = 0;
  const settings = () => vscode.workspace.getConfiguration('agentguard');
  const address = () => hubUrl(settings().get('hubUrl', 'http://127.0.0.1:8080'));

  async function api(path, method = 'GET', body) {
    const version = credentialVersion;
    const origin = address();
    const [token, boundOrigin] = await Promise.all([
      context.secrets.get('agentguard.adminToken'),
      context.secrets.get('agentguard.adminOrigin'),
    ]);
    if (!token || origin !== boundOrigin) throw new Error('请为当前 Hub 配置管理凭证。');
    const response = await fetch(origin + path, {
      method, headers: { 'Content-Type': 'application/json', 'X-AgentGuard-Token': token },
      body: JSON.stringify(body), signal: AbortSignal.timeout(5000), redirect: 'error',
    });
    const data = await response.json().catch(() => ({}));
    if (version !== credentialVersion) throw new Error('AgentGuard 空间已切换。');
    if (!response.ok) throw new Error(String(data.detail?.code ?? data.detail ?? response.status));
    return data;
  }

  async function configure() {
    const url = await vscode.window.showInputBox({ title: 'AgentGuard Hub', value: address() });
    if (!url) return;
    const origin = hubUrl(url);
    const token = await vscode.window.showInputBox({ title: 'Hub 管理凭证', password: true, ignoreFocusOut: true });
    if (!token) return;
    if (activeSpace) throw new Error('请通过「切换空间」管理空间凭证。');
    await settings().update('hubUrl', origin, vscode.ConfigurationTarget.Global);
    await context.secrets.store('agentguard.adminToken', token);
    await context.secrets.store('agentguard.adminOrigin', origin);
    prompted.clear();
    await refresh();
  }

  const workspace=require('./workspace.cjs');
  function currentProject(){
    const folders=vscode.workspace.workspaceFolders || [];
    if (process.platform!=='win32'||vscode.env.remoteName||folders.length!==1||!context.extensionPath)return;
    try{return workspace.project(folders[0].uri.fsPath);}catch{return;}
  }
  function status(p){
    try{return p?workspace.state(p):'';}catch{return 'broken';}
  }
  async function onboard(){
    const p=currentProject();
    if(!p || !vscode.workspace.isTrusted)throw Error('请打开一个受信任的本地项目目录。');
    if(!activeSpace){await switchSpace();return;}
    const selected=activeSpace;
    const answer=await vscode.window.showWarningMessage('接入当前目录？',{
      modal:true,detail:p.root+'\n空间：'+selected.name+'\n将在此目录安装操作守卫。新会话的操作和消息按策略上报所选空间。协作配对仍单独管理。'
    },'确认接入');
    if(answer!=='确认接入'||currentProject()?.root!==p.root||selected!==activeSpace)return;
    if(status(p)==='missing')workspace.install(p,join(context.extensionPath,'guard'));
    await switchSpace(selected);
    if(await vscode.window.showInformationMessage('守卫已配置。保存工作后重新加载窗口，并新建聊天。','重新加载窗口')==='重新加载窗口')
      await vscode.commands.executeCommand('workbench.action.reloadWindow');
  }
  async function switchSpace(preselected) {
    if (popupBusy) throw new Error('请先关闭当前审批窗口。');
    if (process.env.AGENTGUARD_EXEC_TOKEN || process.env.AGENTGUARD_TOKEN) {
      throw new Error('CodeArts 由固定执行令牌启动。请从桌面直接打开 CodeArts 再切换空间。');
    }
    const profiles = context.globalState.get('agentguard.spaces', []);
    const add = { label: '添加空间', description: '输入网页令牌和 IDE 执行令牌' };
    const choice = preselected ? {profile:preselected} : await vscode.window.showQuickPick([
      ...profiles.map(profile => ({ label: profile.name, description: profile.origin, profile })), add,
    ], { title: 'AgentGuard 空间' });
    if (!choice) return;
    let profile = choice.profile;
    let webToken, execToken;
    if (profile) {
      webToken = await context.secrets.get('agentguard.space.web.' + profile.id);
      execToken = await context.secrets.get('agentguard.space.exec.' + profile.id);
    } else {
      const value = await vscode.window.showInputBox({ title: 'AgentGuard Hub', value: address() });
      if (!value) return;
      profile = { origin: hubUrl(value) };
      webToken = await vscode.window.showInputBox({ title: '网页管理令牌', password: true, ignoreFocusOut: true });
      if (!webToken) return;
      execToken = await vscode.window.showInputBox({ title: 'IDE 执行令牌', password: true, ignoreFocusOut: true });
    }
    if (!webToken || !execToken) throw new Error('空间凭证缺失，请重新添加。');
    async function inspect(token) {
      const response = await fetch(profile.origin + '/space', {
        headers: { 'X-AgentGuard-Token': token }, redirect: 'error', signal: AbortSignal.timeout(5000),
      });
      if (!response.ok) throw new Error('Hub 拒绝了空间令牌。');
      return response.json();
    }
    const [web, exec] = await Promise.all([inspect(webToken), inspect(execToken)]);
    const validId = value => typeof value === 'string' && /^[a-f0-9]{32}$/.test(value);
    if (web.credential_kind !== 'web' || exec.credential_kind !== 'exec'
        || !validId(web.space_id) || !validId(web.member_id)
        || web.space_id !== exec.space_id || web.member_id !== exec.member_id) {
      throw new Error('网页令牌和 IDE 令牌必须属于同一空间的同一成员。');
    }
    profile = { ...profile, id: web.member_id, name: web.space_name };
    const project=currentProject();
    const path = project && ['ready','profile','missing'].includes(status(project)) ? project.profile : process.env.AGENTGUARD_CODEARTS_PROFILE || join(homedir(), '.agentguard', 'codearts-space.json');
    mkdirSync(dirname(path), { recursive: true, mode: 0o700 });
    const temporary = path + '.' + randomBytes(16).toString('hex');
    try {
      writeFileSync(temporary, JSON.stringify({
        origin: profile.origin, token: execToken, spaceId: web.space_id, memberId: web.member_id,
      }), { flag: 'wx', mode: 0o600 });
      renameSync(temporary, path);
    } finally {
      rmSync(temporary, { force: true });
    }
    credentialVersion++;
    await settings().update('hubUrl', profile.origin, vscode.ConfigurationTarget.Global);
    await context.secrets.store('agentguard.adminToken', webToken);
    await context.secrets.store('agentguard.adminOrigin', profile.origin);
    await context.secrets.store('agentguard.space.web.' + profile.id, webToken);
    await context.secrets.store('agentguard.space.exec.' + profile.id, execToken);
    await context.globalState.update('agentguard.spaces', [
      ...profiles.filter(item => item.id !== profile.id), profile,
    ]);
    await context.globalState.update('agentguard.activeSpace', profile);
    activeSpace = profile;
    prompted.clear();
    approvals = []; denials = []; sessions = []; selectedSession = '';
    config = undefined;
    render(true);
    void vscode.window.showInformationMessage(`已切换到 ${profile.name}。请打开新会话继续。`);
    await refresh();
  }

  async function openAssistant() {
    if (process.platform !== 'win32' || vscode.env.remoteName) {
      throw new Error('请在 Windows 本机打开 AgentGuard.cmd。');
    }
    const {existsSync} = require('node:fs');
    const {basename, isAbsolute} = require('node:path');
    const valid = dir => dir && isAbsolute(dir) && existsSync(join(dir,'AgentGuard.cmd'))
      && existsSync(join(dir,'tools','assistant_cli.py'));
    let dir = process.env.AGENTGUARD_ASSISTANT_DIR;
    if (!valid(dir)) dir = context.globalState.get('agentguard.assistantDirectory');
    if (!valid(dir)) {
      const files = await vscode.window.showOpenDialog({
        title:'选择已解压的 AgentGuard.cmd', openLabel:'启动助手', canSelectMany:false,
        filters:{'Windows 启动助手':['cmd']},
      });
      if (!files?.length) return;
      const file = files[0].fsPath;
      dir = dirname(file);
      if (basename(file).toLowerCase() !== 'agentguard.cmd' || !valid(dir))
        throw new Error('请选择客户端根目录中的 AgentGuard.cmd。');
      await context.globalState.update('agentguard.assistantDirectory',dir);
    }
    const root = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
    const terminal = vscode.window.createTerminal({
      name:'AgentGuard 本机助手',cwd:dir,
      shellPath:join(process.env.SystemRoot,'System32','cmd.exe'),
      shellArgs:['/d','/c','.\\AgentGuard.cmd'],
      env:{AGENTGUARD_ASSISTANT_TARGET:root && root !== dir ? root : null},
    });
    terminal.show();
  }

  function openConsole(section = 'approvals') {
    const target = ['approvals', 'denials', 'review-presets', 'alerts', 'rollback', 'collaboration'].includes(section) ? section : 'approvals';
    const query = selectedSession
      ? '?' + new URLSearchParams({ session_id: selectedSession }) : '';
    const destination = target === 'rollback' ? 'rollbacks' + query : target;
    return vscode.env.openExternal(vscode.Uri.parse(address() + '/ui/#/' + destination));
  }

  async function decide(item) {
    if (popupBusy) return;
    popupBusy = true;
    const version = credentialVersion;
    try {
      const path = '/approvals/' + encodeURIComponent(item.approval_id);
      const current = await api(path + '/target');
      if (current.state !== 'Waiting' || !current.target || version !== credentialVersion) return;
      const sessionChoice = '本会话允许重复写入此文件';
      const fileWrite = current.target_type === 'file' && current.operation === 'write'
        && Boolean(current.session_id);
      const source = /^dsh-/.test(current.session_id) ? 'DSH' : /^codearts-/.test(current.session_id) ? 'CodeArts' : '当前会话';
      const shell=current.operation==='execute' && ['pwsh','powershell','bash','shell','cmd'].includes(current.tool);
      const summary = shell ? [source+' 请求运行终端命令（'+current.tool+'）',
        current.reason.split(' · 提示：')[1] || '无法确认具体用途，请先在发起方核对完整命令。',
        '当前审核策略要求逐次确认。请核对执行目录和命令，批准仅对本次有效。'].join('\n') : [source + (fileWrite ? ' 请求写入文件' : ' 请求执行操作'),
        '操作：' + current.tool + ' · ' + current.operation,
        '目标：' + current.target, '原因：' + current.reason].join('\n');
      let action = await vscode.window.showWarningMessage(
        'AgentGuard 待审批 · ' + source,
        {modal:true, detail:summary},
        '批准一次', ...(fileWrite ? [sessionChoice] : []), '拒绝', '技术详情',
      );
      if (action === '技术详情' && version === credentialVersion) action = await vscode.window.showWarningMessage(
        'AgentGuard 待审批 #' + current.approval_id,
        {
          modal: true,
          detail: ['操作：' + current.tool + ' · ' + current.operation, '目标：' + current.target,
            '任务：' + current.task_id, '会话：' + current.session_id, '原因：' + current.reason].join('\n'),
        },
        '批准一次', ...(fileWrite ? [sessionChoice] : []), '拒绝',
      );
      if (!action || version !== credentialVersion) return;
      const repeat = fileWrite && action === sessionChoice;
      if (!repeat && action !== '批准一次' && action !== '拒绝') return;
      await api(path + '/decide', 'POST', {
        action: action === '拒绝' ? 'reject' : 'approve', scope: repeat ? 'session' : 'once',
      });
    } finally {
      popupBusy = false;
    }
  }

  async function resolveDenied(item, action) {
    const path = '/denied/' + encodeURIComponent(item.denied_id);
    if (action === 'release') {
      const detail = await api(path + '/target');
      if (detail.status !== 'pending' || !detail.target) return;
      const answer = await vscode.window.showWarningMessage('放行被拒操作 #' + detail.denied_id, {
        modal: true,
        detail: ['目标：' + detail.target, '操作：' + detail.operation, '任务：' + detail.task_id,
          '会话：' + detail.session_id, '120 秒内可重试一次'].join('\n'),
      }, '确认放行');
      if (answer !== '确认放行') return;
    }
    await api(path + '/' + action, 'POST', action === 'release' ? { scope: 'once' } : {});
  }

  async function selectPreset(id, sessionId) {
    syncSessionSelection();
    if (!config || sessionId !== selectedSession) return;
    const preset = [...config.builtins, ...config.presets].find(item => item.id === id);
    if (!preset || !sessions.some(item => item.session_id === sessionId)) return;
    if (id === 'off') {
      const answer = await vscode.window.showWarningMessage('关闭当前会话的 AgentGuard 审核？', {
        modal: true, detail: '关闭后，此会话的操作直接通过，AgentGuard 停止保存其操作审计。',
      }, '关闭审核');
      if (answer !== '关闭审核') return;
    }
    await api('/review-presets/sessions/' + encodeURIComponent(sessionId), 'PUT', { preset: id });
  }

  function syncSessionSelection() {
    const hostSession = readHostSession();
    const switched = hostSession !== undefined && hostSession !== observedChat;
    if (switched) {
      observedChat = hostSession;
      manuallySelected = false;
    }
    if (observedChat !== undefined && !manuallySelected) {
      const matches = observedChat
        ? sessions.filter(item => item.session_id.endsWith('-' + observedChat)) : [];
      const project=currentProject();
      const match = project && ['ready','profile','missing'].includes(status(project))
        ? matches.find(item=>item.session_id===project.prefix+'-'+observedChat)
        : matches.length===1 ? matches[0] : undefined;
      const id = match?.session_id ?? '';
      if (id && (switched || id !== selectedSession)) viewedAt.set(id, Date.now() / 1000);
      selectedSession = id;
    } else if (!sessions.some(item => item.session_id === selectedSession)) {
      manuallySelected = false;
      selectedSession = sessions[0]?.session_id ?? '';
    }
  }

  function render(force = false) {
    if (!view) return;
    const p=currentProject(), guard=status(p);
    const needsSetup=guard==='missing'||guard==='profile';
    const setupText={missing:'此目录尚未安装操作守卫，发送消息无法绑定。',profile:'请关联当前目录的空间，再重新加载窗口。',conflict:'检测到其他插件入口，未覆盖。请检查项目插件配置。',broken:'守卫文件不完整，请检查项目配置。'}[guard];
    const state = JSON.stringify([guard,p?.root,approvals, denials, sessions, config, selectedSession,
      observedChat, manuallySelected, error, alertCount, candidateCount, activeSpace]);
    if (!force && state === renderedState) return;
    renderedState = state;
    view.badge = { value: approvals.length, tooltip: '待审批' };
    const nonce = randomBytes(18).toString('base64');
    const current = sessions.find(item => item.session_id === selectedSession);
    const options = sessionOptions(current);
    const levels = current && config ? controls(current) : '';
    const used = current ? lastUsed(current) : 0;
    const recent = used ? '<p class="follow">最近使用 ' + timeTag(used) + '</p>' : '';
    const follow = manuallySelected ? '手动选择' : observedChat === undefined ? '' : '跟随右侧聊天';
    const pending = setupText || (observedChat ? '等待聊天登记。若已发消息，请确认当前空间、工作区审批和守卫加载状态，再新建聊天。' : '暂无已绑定会话。');
    const approvalRows = approvals.map(item => card(item, true,
      button('核对并审批', 'approve', item.approval_id))).join('');
    const denialRows = denials.map(item => card(item, false,
      button('放行一次', 'release', item.denied_id, 'secondary') +
      button('忽略', 'ignore', item.denied_id, 'quiet'))).join('');
    view.webview.html = `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'nonce-${nonce}'; script-src 'nonce-${nonce}'">
<style nonce="${nonce}">${stylesheet}</style></head><body>
<p class="error" role="status">${escape(error)}</p>
<nav class="toolbar" aria-label="AgentGuard 操作">
${button('启动本机助手', 'assistant')}
${button('配置连接', 'configure', '', 'secondary')}${button('切换空间', 'switch-space', '', 'secondary')}${button('刷新', 'refresh', '', 'quiet')}
</nav>
${activeSpace ? '<p class="follow">当前空间 · ' + escape(activeSpace.name) + '</p>' : ''}
<section class="scope" aria-labelledby="scope-title">
<h2 id="scope-title">会话审核</h2>
${p ? '<p class="follow">'+escape(p.root)+'</p>' : ''}
${needsSetup ? button(activeSpace?'接入当前目录':'选择空间','onboard') : ''}
<label for="session">会话${follow ? ' · ' + follow : ''}</label>
<select id="session"${sessions.length ? '' : ' disabled'}>${options}</select>
${current ? button('复制会话 ID', 'copy-session', current.session_id, 'quiet') : ''}
${recent}
${levels || '<p class="empty">' + pending + '</p>'}
</section>
<section class="group" aria-labelledby="approvals-title">
<div class="group-title"><h2 id="approvals-title">待审批</h2><span class="count">${approvals.length} 项</span></div>
<div class="cards">${approvalRows || '<p class="empty">暂无待审批操作。</p>'}</div>
</section>
<section class="group" aria-labelledby="denials-title">
<div class="group-title"><h2 id="denials-title">被拒操作</h2>${button('在 Web 查看全部', 'denials', '', 'link')}</div>
<div class="cards">${denialRows || '<p class="empty">暂无待处理记录。</p>'}</div>
</section>
<section class="group" aria-labelledby="alerts-title">
<div class="group-title"><h2 id="alerts-title">语义告警</h2><span class="count">${alertCount >= 0 ? alertCount + ' 项未处置' : '未知'}</span></div>
<div class="cards">${button('在 Web 查看并处置', 'alerts', '', 'link')}</div>
</section>
<section class="group" aria-labelledby="rollback-title">
<div class="group-title"><h2 id="rollback-title">可疑操作 / 回滚</h2><span class="count">${candidateCount >= 0 ? candidateCount + ' 项可回滚' : '未知'}</span></div>
<div class="cards">${button('在 Web 查看并回滚', 'rollback', '', 'link')}</div>
</section>
<script nonce="${nonce}">
const vscode = acquireVsCodeApi();
for (const button of document.querySelectorAll('[data-action]')) {
  button.onclick = () => vscode.postMessage({ action: button.dataset.action, id: button.dataset.id, session: button.dataset.session });
}
for (const id of ['session', 'custom']) {
  const select = document.getElementById(id);
  if (select) select.onchange = () => vscode.postMessage({ action: id, id: select.value, session: select.dataset.session });
}
</script>
</body></html>`;
  }

  function lastUsed(item) {
    return Math.max(item.last_used_at ?? 0, viewedAt.get(item.session_id) ?? 0);
  }

  function sessionOptions(current) {
    const label = item => (item.conversation_title || (/^dsh-/.test(item.session_id) ? 'DSH' : '会话'))
      + (/^workspace-/.test(item.task_id) ? '' : ' · ' + item.task_id);
    const counts = new Map();
    for (const item of sessions) counts.set(label(item), (counts.get(label(item)) ?? 0) + 1);
    const options = sessions.map(item => {
      const name = label(item);
      const suffix = counts.get(name) > 1 ? ' · ' + item.session_id.slice(-6) : '';
      const used = lastUsed(item);
      const time = used ? ' · ' + sessionTime.format(used * 1000) : '';
      return `<option value="${escape(item.session_id)}"${item === current ? ' selected' : ''}>${escape(name + suffix + time)}</option>`;
    });
    if (!current) options.unshift('<option value="" selected disabled>选择会话</option>');
    return options.join('');
  }

  function controls(current) {
    const { builtins, presets } = config;
    const selected = [...builtins, ...presets].find(preset => preset.id === current.preset);
    const session = escape(current.session_id);
    const levels = builtins.map((preset, index) => `<button type="button" class="level" data-action="level"
      data-id="${escape(preset.id)}" data-session="${session}" aria-pressed="${preset === selected}"
      aria-describedby="level-tip-${index}">${escape(preset.label)}<span class="tooltip" id="level-tip-${index}" role="tooltip">${escape(presetHint(preset))}</span></button>`).join('');
    const options = presets.map(preset => `<option value="${escape(preset.id)}"${preset === selected ? ' selected' : ''}>${escape(preset.label)}</option>`).join('');
    return `<div class="level-title"><strong id="level-label">审核严格度</strong><span>${escape(selected?.label)}</span></div>
      <div class="levels" role="group" aria-labelledby="level-label">${levels}</div>
      ${options ? `<label for="custom">自定义预设</label><select id="custom" data-session="${session}"><option value="">请选择</option>${options}</select>` : ''}`;
  }

  function button(label, action, id, style = '') {
    return `<button type="button" class="button ${style}" data-action="${action}" data-id="${escape(id)}">${label}</button>`;
  }

  function card(item, approval, actions) {
    const id = approval ? item.approval_id : item.denied_id;
    const operation = { read: '读取', write: '写入', execute: '执行' }[item.operation] ?? '工具调用';
    const title = operation + (item.tool ? ' · ' + item.tool : '');
    return `<article class="card ${approval ? 'pending' : 'denied'}">
      <header class="card-top"><strong>${escape(title)}</strong><small>#${escape(id)}</small></header>
      ${timeTag(approval ? item.created_at : item.occurred_at)}
      ${item.target ? `<p class="target">${escape(item.target)}</p>` : ''}
      ${item.reason ? `<p class="reason">${escape(item.reason)}</p>` : ''}
      <div class="actions">${actions}</div>
    </article>`;
  }

  const notices=new Map();
  let noticeBusy=false, nextNotice=0;
  async function checkNotices(){
    if(noticeBusy||Date.now()<nextNotice)return;
    noticeBusy=true;
    const version=credentialVersion;
    try{
      const data=await api('/collaboration/notices');
      if(disposed||version!==credentialVersion)return;
      const labels={ask:'请求成果',delegate:'委托任务',review:'请求复核',confirm:'请求确认',reply:'回复请求',publish:'发布成果',correct:'更正交付',decline:'拒绝委托'};
      const lines=[];
      for(const e of data.items){
        const key=version+'/'+e.room;
        if(notices.get(key)===e.event)continue;
        notices.set(key,e.event);
        if(data.now-e.at>90||!Object.hasOwn(labels,e.action))continue;
        lines.push(e.actor+' '+labels[e.action]+' · '+(e.actor==='CodeArts'?'DSH':'CodeArts')+' 可查看');
      }
      if(lines.length){
        const answer=await vscode.window.showInformationMessage('AgentGuard 协作更新 · '+lines.join('，'),'打开协同中心');
        if(answer==='打开协同中心'&&version===credentialVersion)await openConsole('collaboration');
      }
    }catch{/* Older Hubs can still serve approvals. */}
    finally{noticeBusy=false;nextNotice=Date.now()+4500;}
  }

  async function refresh() {
    if (busy || disposed) return;
    busy = true;
    try {
      if (!await context.secrets.get('agentguard.adminToken')) return;
      void checkNotices();
      const pending = await api('/approvals/pending');
      approvals = pending.items;
      const now = Date.now() / 1000;
      for (const [id, expires] of prompted) if (expires < now) prompted.delete(id);
      const fresh = approvals.find(item => !prompted.has(item.approval_id));
      if (fresh && !popupBusy) {
        prompted.set(fresh.approval_id, fresh.expires_at);
        void decide(fresh).catch(report).finally(render);
      }
      const focused = readHostSession();
      const sessionsRoute = '/review-presets/sessions'
        + (focused ? '?focused_chat=' + encodeURIComponent(focused) : '');
      const [deniedPage, active, presets] = await Promise.all([
        api('/denied?status=pending&grouped=true&limit=10'), api(sessionsRoute), api('/review-presets'),
      ]);
      denials = deniedPage.items;
      sessions = active;
      config = presets;
      syncSessionSelection();
      try {
        const alertBody = await api('/alerts?status=unhandled&limit=100');
        alertCount = Array.isArray(alertBody.items) ? alertBody.items.length : 0;
      } catch { alertCount = -1; }
      if (!selectedSession) {
        candidateCount = 0;
      } else {
        try {
          const candBody = await api('/sessions/' + encodeURIComponent(selectedSession) + '/rollback-candidates');
          candidateCount = (Array.isArray(candBody.items) ? candBody.items : [])
            .filter(item => item && item.rollbackable === true).length;
        } catch { candidateCount = -1; }
      }
      error = '';
    } catch (err) {
      error = err.message;
    } finally {
      busy = false;
      render();
    }
  }

  const report = err => vscode.window.showErrorMessage('AgentGuard：' + err.message);
  context.subscriptions.push(vscode.commands.registerCommand('agentguard.configure', () => configure().catch(report)));
  context.subscriptions.push(vscode.commands.registerCommand('agentguard.openConsole', () => openConsole()));
  context.subscriptions.push(vscode.window.registerWebviewViewProvider('agentguard.sidebar', {
    resolveWebviewView(selected) {
      view = selected;
      selected.webview.options = { enableScripts: true, localResourceRoots: [] };
      const listener = selected.webview.onDidReceiveMessage(async msg => {
        try {
          const { action, id, session } = msg;
          if (action === 'onboard') await onboard();
          else if (action === 'assistant') await openAssistant();
          else if (action === 'configure') await configure();
          else if (action === 'switch-space') await switchSpace();
          else if (action === 'refresh') await refresh();
          else if (action === 'copy-session' && id && id === selectedSession) {
            await vscode.env.clipboard.writeText(id);
            void vscode.window.showInformationMessage('已复制 AgentGuard 会话 ID');
            return;
          }
          else if (['denials', 'review-presets', 'alerts', 'rollback'].includes(action)) await openConsole(action);
          else if (action === 'session' && sessions.some(item => item.session_id === id)) {
            selectedSession = id;
            manuallySelected = true;
          }
          else if (action === 'level' || action === 'custom') {
            await selectPreset(id, session);
          } else if (action === 'approve') {
            const item = approvals.find(row => row.approval_id === id);
            if (item) await decide(item);
          } else if (action === 'release' || action === 'ignore') {
            const item = denials.find(row => String(row.denied_id) === id);
            if (item) await resolveDenied(item, action);
          }
          await refresh();
        } catch (err) { await report(err); }
        finally { render(true); }
      });
      selected.onDidDispose(() => {
        listener.dispose();
        if (view === selected) view = undefined;
      });
      render(true);
      void refresh();
    },
  }));
  if(status(currentProject())==='missing' && activeSpace)
    void vscode.window.showInformationMessage('AgentGuard · 当前目录尚未接入，操作未受守卫审核。','接入当前目录').then(choice=>{
      if(choice==='接入当前目录')void onboard().catch(report);
    });
  const timer = setInterval(refresh, 1500);
  timer.unref?.();
  context.subscriptions.push({ dispose() { disposed = true; clearInterval(timer); } });
  void refresh();
}

module.exports = { activate, hubUrl };
