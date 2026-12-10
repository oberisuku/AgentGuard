'use strict';
const vscode = require('vscode');
const { randomBytes } = require('node:crypto');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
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
  let renderedState;
  let observedChat, manuallySelected = false;
  const viewedAt = new Map();
  const readHostSession = codeArtsSessionReader(vscode, context);
  let error = '请先配置 Hub 与管理凭证。';
  const prompted = new Map();
  const settings = () => vscode.workspace.getConfiguration('agentguard');
  const address = () => hubUrl(settings().get('hubUrl', 'http://127.0.0.1:8080'));

  async function api(path, method = 'GET', body) {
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
    if (!response.ok) throw new Error(String(data.detail?.code ?? data.detail ?? response.status));
    return data;
  }

  async function configure() {
    const url = await vscode.window.showInputBox({ title: 'AgentGuard Hub', value: address() });
    if (!url) return;
    const origin = hubUrl(url);
    const token = await vscode.window.showInputBox({ title: 'Hub 管理凭证', password: true, ignoreFocusOut: true });
    if (!token) return;
    await settings().update('hubUrl', origin, vscode.ConfigurationTarget.Global);
    await context.secrets.store('agentguard.adminToken', token);
    await context.secrets.store('agentguard.adminOrigin', origin);
    prompted.clear();
    await refresh();
  }

  function openConsole(section = 'approvals') {
    const target = ['approvals', 'denials', 'review-presets'].includes(section) ? section : 'approvals';
    return vscode.env.openExternal(vscode.Uri.parse(address() + '/ui/#/' + target));
  }

  async function decide(item) {
    if (popupBusy) return;
    popupBusy = true;
    try {
      const path = '/approvals/' + encodeURIComponent(item.approval_id);
      const current = await api(path + '/target');
      if (current.state !== 'Waiting' || !current.target) return;
      const action = await vscode.window.showWarningMessage(
        'AgentGuard 待审批 #' + current.approval_id,
        {
          modal: true,
          detail: ['操作：' + current.tool + ' · ' + current.operation, '目标：' + current.target,
            '任务：' + current.task_id, '会话：' + current.session_id, '原因：' + current.reason].join('\n'),
        },
        '批准一次', '拒绝',
      );
      if (!action) return;
      await api(path + '/decide', 'POST', { action: action === '批准一次' ? 'approve' : 'reject', scope: 'once' });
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
      const match = matches.length === 1 ? matches[0] : undefined;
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
    const state = JSON.stringify([approvals, denials, sessions, config, selectedSession, observedChat, manuallySelected, error]);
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
    const pending = observedChat ? '此聊天尚未绑定，请在右侧发送一条消息。' : '暂无已绑定会话。';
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
${button('配置连接', 'configure', '', 'secondary')}${button('刷新', 'refresh', '', 'quiet')}${button('Web 配置', 'review-presets', '', 'link')}
</nav>
<section class="scope" aria-labelledby="scope-title">
<h2 id="scope-title">会话审核</h2>
<label for="session">会话${follow ? ' · ' + follow : ''}</label>
<select id="session"${sessions.length ? '' : ' disabled'}>${options}</select>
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
    const label = item => (item.conversation_title || '会话 ' + item.session_id.slice(-6)) + ' · ' + item.task_id;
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

  async function refresh() {
    if (busy || disposed) return;
    busy = true;
    try {
      if (!await context.secrets.get('agentguard.adminToken')) return;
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
          if (action === 'configure') await configure();
          else if (action === 'refresh') await refresh();
          else if (['denials', 'review-presets'].includes(action)) await openConsole(action);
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
  const timer = setInterval(refresh, 1500);
  timer.unref?.();
  context.subscriptions.push({ dispose() { disposed = true; clearInterval(timer); } });
  void refresh();
}

module.exports = { activate, hubUrl };
