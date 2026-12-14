'use strict';
const assert = require('node:assert/strict');
const Module = require('node:module');
const { createHash } = require('node:crypto');
const path = require('node:path');

let provider, choose, onMessage, detailFailure = false, approvalWaiting = true;
const writes = [], errors = [], opened = [], copied = [], commands = new Map();
const information = [], reminderLines = [], stored = new Map();
let preferenceRows = [], commandRows = [], reminderFailure = false;
const origin = 'http://127.0.0.1:8080';
const secrets = new Map([['agentguard.adminToken', 'fixture-secret'], ['agentguard.adminOrigin', origin]]);
const folder = path.resolve('fixture-workspace');
const context = {
  subscriptions: [], secrets: { get: async key => secrets.get(key) },
  globalStorageUri: { fsPath: path.resolve('fixture-global-storage', 'agentguard.agentguard-console') },
  globalState: { get: (key, fallback) => stored.get(key) ?? fallback, update: async (key, value) => stored.set(key, value) },
};
let activeChat = 'chat-a';
const sessionFor = id => 'codearts-' + createHash('sha256').update(id).digest('hex').slice(0, 24);
const firstSession = sessionFor('chat-a');
const secondSession = sessionFor('chat-b');
const database = { DatabaseSync: class {
  constructor(file, opts) {
    assert.equal(file, path.resolve('fixture-global-storage', 'state.vscdb'));
    assert.equal(opts.readOnly, true);
  }
  prepare(query) {
    assert.match(query, /SELECT value FROM ItemTable/);
    return { get: (key) => {
      assert.equal(key, 'huaweicloud.codearts-snap');
      return { value: JSON.stringify({ LATEST_SESSION_ID: { [folder]: activeChat } }) };
    } };
  }
  close() {}
} };
const disposable = () => ({ dispose() {} });
const ide = {
  Uri: { parse: value => value },
  env: {
    appName: 'CodeArts Agent', openExternal: async url => opened.push(url),
    clipboard: { writeText: async text => copied.push(text) },
  },
  workspace: { workspaceFolders: [{ uri: { fsPath: folder } }], getConfiguration: () => ({ get: () => origin }) },
  commands: { registerCommand(name, callback) { commands.set(name, callback); return disposable(); } },
  window: {
    registerWebviewViewProvider(_id, value) { provider = value; return disposable(); },
    showWarningMessage(title, options) {
      assert.equal(options.modal, true);
      return new Promise(resolve => { choose = resolve; });
    },
    showErrorMessage: async error => errors.push(error),
    showInformationMessage: async (message, action) => { information.push({ message, action }); },
    createOutputChannel: () => ({ appendLine: line => reminderLines.push(line), clear: () => { reminderLines.length = 0; }, show() {}, dispose() {} }),
  },
};
const load = Module._load;
Module._load = function (name, ...args) {
  if (name === 'vscode') return ide;
  if (name === 'node:sqlite') return database;
  return load.call(this, name, ...args);
};
const { activate, hubUrl } = require('./extension.cjs');

const approval = { approval_id: '1', task_id: 'task', session_id: 'chat', tool: '<img>',
  operation: 'write', target: '目标 #11', state: 'Waiting', expires_at: Date.now() / 1000 + 120 };
const denied = { denied_id: 7, session_id: 'chat', task_id: 'task', tool: 'edit',
  operation: 'write', target: '目标 #22', status: 'pending', occurred_at: 1796896800 };
const response = data => ({ ok: true, json: async () => data });
global.fetch = async (url, options) => {
  assert.equal(options.headers['X-AgentGuard-Token'], 'fixture-secret');
  assert.equal(options.redirect, 'error');
  const path = new URL(url).pathname;
  if (options.method !== 'GET') {
    writes.push([path, JSON.parse(options.body)]);
    if (path.endsWith('/decide')) approvalWaiting = false;
    return response({});
  }
  if (path === '/approvals/pending') return response({ items: approvalWaiting ? [approval] : [] });
  if (path === '/notifications') {
    if (reminderFailure) return { ok: false, status: 503, json: async () => ({}) };
    const params = new URL(url).searchParams;
    const rows = params.get('type') === 'preference' ? preferenceRows : commandRows.filter(row =>
      !params.has('after_id') || row.notification_id > Number(params.get('after_id')));
    return response({ items: rows });
  }
  if (path === '/policy/command-guard') return response({ guardCommands: true, commandGuardList: ['bash'],
    reminder_frequency: 'high_risk_only', deny_tokens: ['rm'], ask_tokens: ['mv'] });
  if (path === '/approvals/1/target') return response({ ...approval, target: '/repo/a.txt' });
  if (path === '/denied') return response({ items: [denied] });
  if (path === '/denied/7/target') {
    return detailFailure ? { ok: false, status: 403, json: async () => ({ detail: 'E_POLICY_RESTRICTED' }) }
      : response({ ...denied, target: '/repo/b.txt' });
  }
  if (path === '/review-presets/sessions') {
    return response([
      { session_id: firstSession, task_id: 'task', conversation_title: 'Example', preset: 'moderate', last_used_at: 1796896800 },
      { session_id: secondSession, task_id: 'task', conversation_title: 'Example', preset: 'moderate', last_used_at: 1796820000 },
    ]);
  }
  if (path === '/review-presets') {
    return response({ builtins: ['off', 'minimal', 'relaxed', 'moderate', 'strict', 'readonly']
      .map((id, index) => ({ id, label: id, risk: index < 3 ? 'allow' : 'ask', blacklist: index === 2 ? 'ask' : 'deny', readonly: id === 'readonly' })),
      presets: [{ id: 'custom', label: 'Custom' }] });
  }
  throw new Error('Unexpected request: ' + path);
};

const settle = () => new Promise(resolve => setImmediate(resolve));
(async () => {
  try {
    assert.equal(hubUrl(origin), origin);
    assert.throws(() => hubUrl('http://user:password@localhost'));
    assert.throws(() => hubUrl('http://example.com'));
    activate(context);
    Module._load = load;
    const view = {
      onDidDispose() {},
      webview: { html: '', onDidReceiveMessage(cb) { onMessage = cb; return disposable(); } },
    };
    provider.resolveWebviewView(view);
    await settle();
    assert.equal(view.badge.value, 1);
    assert.match(view.webview.html, /&lt;img&gt;/);
    assert.match(view.webview.html, /class="levels"/);
    assert.match(view.webview.html, /放行风险操作、询问黑名单操作/);
    assert.match(view.webview.html, /class="card pending"/);
    assert.match(view.webview.html, /class="card denied"/);
    assert.match(view.webview.html, /<time datetime="2026-12-10T[^"]+">[^<]+<\/time>/);
    assert.ok(view.webview.html.includes('Example · task · ' + firstSession.slice(-6) + ' · '));
    assert.ok(view.webview.html.includes('Example · task · ' + secondSession.slice(-6) + ' · '));
    assert.ok(view.webview.html.includes('value="' + firstSession + '" selected'));
    assert.doesNotMatch(view.webview.html, /fixture-secret|\/repo\//);
    assert.equal(commands.has('agentguard.approve'), false);
    assert.equal(writes.length, 0);
    choose('批准一次');
    await settle();
    assert.deepEqual(writes.shift(), ['/approvals/1/decide', { action: 'approve', scope: 'once' }]);
    await onMessage({ action: 'refresh' });
    await onMessage({ action: 'approve', id: '1' });
    assert.equal(writes.length, 0);

    detailFailure = true;
    await onMessage({ action: 'release', id: '7' });
    assert.equal(writes.length, 0);
    assert.match(errors.pop(), /E_POLICY_RESTRICTED/);
    detailFailure = false;
    const release = onMessage({ action: 'release', id: '7' });
    await settle();
    assert.equal(writes.length, 0);
    choose('确认放行');
    await release;
    assert.deepEqual(writes.shift(), ['/denied/7/release', { scope: 'once' }]);

    activeChat = 'chat-b';
    await onMessage({ action: 'refresh' });
    assert.ok(view.webview.html.includes('value="' + secondSession + '" selected'));
    await onMessage({ action: 'copy-session', id: firstSession });
    await onMessage({ action: 'copy-session', id: secondSession });
    assert.deepEqual(copied, [secondSession]);
    await onMessage({ action: 'level', id: 'strict', session: firstSession });
    assert.equal(writes.length, 0, 'an action from the old chat cannot change the new chat');
    await onMessage({ action: 'level', id: 'strict', session: secondSession });
    assert.deepEqual(writes.shift(), ['/review-presets/sessions/' + secondSession, { preset: 'strict' }]);
    const off = onMessage({ action: 'level', id: 'off', session: secondSession });
    await settle();
    assert.equal(writes.length, 0);
    choose('关闭审核');
    await off;
    assert.deepEqual(writes.shift(), ['/review-presets/sessions/' + secondSession, { preset: 'off' }]);
    activeChat = 'not-bound';
    await onMessage({ action: 'refresh' });
    assert.match(view.webview.html, /此聊天尚未绑定/);
    await onMessage({ action: 'review-presets' });
    assert.deepEqual(opened, [origin + '/ui/#/review-presets']);
    // SB-23：语义告警 / 可疑操作回滚 区块与入口（T23/T22）
    assert.match(view.webview.html, /语义告警/);
    assert.match(view.webview.html, /可疑操作 \/ 回滚/);
    assert.match(view.webview.html, /id="alerts-title"/);
    assert.match(view.webview.html, /id="rollback-title"/);
    await onMessage({ action: 'alerts' });
    activeChat = 'chat-b';
    await onMessage({ action: 'refresh' });
    await onMessage({ action: 'rollback' });
    assert.deepEqual(opened, [origin + '/ui/#/review-presets', origin + '/ui/#/alerts',
      origin + '/ui/#/rollbacks?session_id=' + secondSession]);
    preferenceRows = [{ rule_ref: 71, session_id: secondSession, agent: 'codearts', default_behavior: 'allow', target: '目标 #abc', operation: 'read' }];
    commandRows = [{ notification_id: 81, session_id: secondSession, task_id: 'task', agent: 'codearts', tool: 'bash',
      command_guard: 'on', in_guard_list: true, decision: 'allow', risk_tokens: [], policy_version: 1, occurred_at: Date.now() / 1000 + 1 }];
    await onMessage({ action: 'refresh' }); await settle();
    assert.match(view.webview.html, /执行后偏好提醒/);
    assert.match(view.webview.html, /命令纳管=开/);
    assert(information.some(row => row.message.includes('执行后偏好提醒') && row.action === '打开偏好设置'));
    assert(information.some(row => row.message.includes('命令 bash') && row.message.includes('放行')));
    const count = information.length;
    await onMessage({ action: 'refresh' }); await settle();
    assert.equal(information.length, count, 'refresh must not repeat reminders');
    await onMessage({ action: 'reminder-history' });
    assert(reminderLines.some(line => line.includes('当前会话命令历史')));
    await onMessage({ action: 'preferences' });
    await onMessage({ action: 'operations' });
    assert.equal(opened.at(-2), origin + '/ui/#/preferences');
    assert.equal(opened.at(-1), origin + '/ui/#/operations?session_id=' + secondSession);
    reminderFailure = true;
    await onMessage({ action: 'refresh' });
    assert.match(view.webview.html, /提醒暂不可用/);
    assert.equal(writes.length, 0, 'reminders must never mutate permissions');
    assert.doesNotMatch(view.webview.html + reminderLines.join('\n') + information.map(row => row.message).join('\n'), /fixture-secret|\/repo\//);
    console.log('IDE_T19_SIDEBAR_PASS');
    console.log('IDE_T01_T09_REMINDERS_PASS');
  } finally {
    context.subscriptions.forEach(item => item.dispose());
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
