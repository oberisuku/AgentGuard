'use strict';
const vscode = require('vscode');
const { randomBytes } = require('node:crypto');

const escape = value => String(value ?? '').replace(/[&<>"']/g, char => (
  { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[char]
));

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

  async function selectPreset(id) {
    const preset = [...config.builtins, ...config.presets].find(item => item.id === id);
    const sessionId = selectedSession;
    if (!preset || !sessions.some(item => item.session_id === sessionId)) return;
    if (id === 'off') {
      const answer = await vscode.window.showWarningMessage('关闭当前会话的 AgentGuard 审核？', {
        modal: true, detail: '关闭后，此会话的操作直接通过，AgentGuard 停止保存其操作审计。',
      }, '关闭审核');
      if (answer !== '关闭审核') return;
    }
    await api('/review-presets/sessions/' + encodeURIComponent(sessionId), 'PUT', { preset: id });
  }

  function render(force = false) {
    if (!view) return;
    const state = JSON.stringify([approvals, denials, sessions, config, selectedSession, error]);
    if (!force && state === renderedState) return;
    renderedState = state;
    view.badge = { value: approvals.length, tooltip: '待审批' };
    const nonce = randomBytes(18).toString('base64');
    const current = sessions.find(item => item.session_id === selectedSession);
    const builtinIndex = config?.builtins.findIndex(item => item.id === current?.preset) ?? -1;
    const options = sessions.map(item => '<option value="' + escape(item.session_id) + '"'
      + (item === current ? ' selected' : '') + '>'
      + escape(item.conversation_title || item.session_id) + ' · ' + escape(item.task_id) + '</option>').join('');
    const levels = (config?.builtins ?? []).map(item => '<span>' + escape(item.label) + '</span>').join('');
    const custom = (config?.presets ?? []).map(item => '<option value="' + escape(item.id) + '"'
      + (current?.preset === item.id ? ' selected' : '') + '>' + escape(item.label) + '</option>').join('');
    const approvalRows = approvals.map(item => card(item, 'approval_id',
      '<button data-action="approve" data-id="' + escape(item.approval_id) + '">核对并审批</button>')).join('');
    const denialRows = denials.map(item => card(item, 'denied_id', ['release', 'ignore'].map((action, index) =>
      '<button data-action="' + action + '" data-id="' + escape(item.denied_id) + '">'
      + ['放行一次', '忽略'][index] + '</button>').join(''))).join('');
    const label = [...(config?.builtins ?? []), ...(config?.presets ?? [])].find(item => item.id === current?.preset)?.label;
    const range = current && config ? [
      '<label for="session">会话</label><select id="session">' + options + '</select>',
      '<label for="level">审核严格度 · ' + escape(label) + '</label>',
      '<input id="level" type="range" min="0" max="5" step="1" value="' + (builtinIndex < 0 ? 3 : builtinIndex)
        + '" aria-label="审核严格度" aria-valuetext="' + escape(label) + '">',
      '<div class="ticks">' + levels + '</div>',
      custom ? '<label for="custom">自定义预设</label><select id="custom"><option value="">请选择</option>' + custom + '</select>' : '',
    ].join('') : '<p>暂无已绑定会话。</p>';
    view.webview.html = '<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
      + '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'nonce-' + nonce + '\'; script-src \'nonce-' + nonce + '\'">'
      + '<style nonce="' + nonce + '">'
      + 'body{font:13px var(--vscode-font-family);padding:12px;color:var(--vscode-foreground)} '
      + 'button,select{font:inherit;margin:4px 4px 4px 0;padding:5px;color:var(--vscode-button-foreground);background:var(--vscode-button-background);border:0} '
      + 'input,select{width:100%} .ticks{display:flex;justify-content:space-between;gap:2px;font-size:10px} '
      + 'article{padding:10px 0;border-bottom:1px solid var(--vscode-panel-border);overflow-wrap:anywhere} label{display:block;margin-top:8px} .error{color:var(--vscode-errorForeground)}'
      + '</style><p class="error">' + escape(error) + '</p>'
      + '<button data-action="configure">配置连接</button><button data-action="refresh">刷新</button>'
      + '<button data-action="review-presets">打开 Web 配置</button><h3>会话审核</h3>' + range
      + '<h3>待审批 ' + approvals.length + '</h3>' + (approvalRows || '<p>暂无待审批操作。</p>')
      + '<h3>被拒操作</h3>' + (denialRows || '<p>暂无待处理记录。</p>')
      + '<button data-action="denials">在 Web 查看全部</button>'
      + '<script nonce="' + nonce + '">const vscode=acquireVsCodeApi();'
      + 'for(const b of document.querySelectorAll("[data-action]"))b.onclick=()=>vscode.postMessage({action:b.dataset.action,id:b.dataset.id});'
      + 'for(const id of ["session","level","custom"]){const el=document.getElementById(id);if(el)el.onchange=()=>vscode.postMessage({action:id,id:el.value});}'
      + '</script></html>';
  }

  function card(item, key, actions) {
    return '<article><strong>#' + escape(item[key]) + ' · ' + escape(item.tool || item.operation)
      + '</strong><p>' + escape(item.target) + '</p><small>' + escape(item.reason) + '</small><div>'
      + actions + '</div></article>';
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
      const [deniedPage, active, presets] = await Promise.all([
        api('/denied?status=pending&grouped=true&limit=10'), api('/review-presets/sessions'), api('/review-presets'),
      ]);
      denials = deniedPage.items;
      sessions = active;
      config = presets;
      if (!sessions.some(item => item.session_id === selectedSession)) selectedSession = sessions[0]?.session_id ?? '';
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
          const { action, id } = msg;
          if (action === 'configure') await configure();
          else if (action === 'refresh') await refresh();
          else if (['denials', 'review-presets'].includes(action)) await openConsole(action);
          else if (action === 'session' && sessions.some(item => item.session_id === id)) selectedSession = id;
          else if (action === 'level' || action === 'custom') {
            await selectPreset(action === 'level' ? config?.builtins[Number(id)]?.id : id);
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
