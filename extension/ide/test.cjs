'use strict';
const assert = require('node:assert/strict');
const Module = require('node:module');

let provider, choose, onMessage, detailFailure = false, approvalWaiting = true;
const writes = [], errors = [], opened = [], commands = new Map();
const origin = 'http://127.0.0.1:8080';
const secrets = new Map([['agentguard.adminToken', 'fixture-secret'], ['agentguard.adminOrigin', origin]]);
const context = { subscriptions: [], secrets: { get: async key => secrets.get(key) } };
const disposable = () => ({ dispose() {} });
const ide = {
  Uri: { parse: value => value },
  env: { openExternal: async url => opened.push(url) },
  workspace: { getConfiguration: () => ({ get: () => origin }) },
  commands: { registerCommand(name, callback) { commands.set(name, callback); return disposable(); } },
  window: {
    registerWebviewViewProvider(_id, value) { provider = value; return disposable(); },
    showWarningMessage(title, options) {
      assert.equal(options.modal, true);
      return new Promise(resolve => { choose = resolve; });
    },
    showErrorMessage: async error => errors.push(error),
  },
};
const load = Module._load;
Module._load = function (name, ...args) { return name === 'vscode' ? ide : load.call(this, name, ...args); };
const { activate, hubUrl } = require('./extension.cjs');
Module._load = load;

const approval = { approval_id: '1', task_id: 'task', session_id: 'chat', tool: '<img>',
  operation: 'write', target: '目标 #11', state: 'Waiting', expires_at: Date.now() / 1000 + 120 };
const denied = { denied_id: 7, session_id: 'chat', task_id: 'task', tool: 'edit',
  operation: 'write', target: '目标 #22', status: 'pending' };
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
  if (path === '/approvals/1/target') return response({ ...approval, target: '/repo/a.txt' });
  if (path === '/denied') return response({ items: [denied] });
  if (path === '/denied/7/target') {
    return detailFailure ? { ok: false, status: 403, json: async () => ({ detail: 'E_POLICY_RESTRICTED' }) }
      : response({ ...denied, target: '/repo/b.txt' });
  }
  if (path === '/review-presets/sessions') {
    return response([{ session_id: 'chat', task_id: 'task', conversation_title: 'Example', preset: 'moderate' }]);
  }
  if (path === '/review-presets') {
    return response({ builtins: ['off', 'minimal', 'relaxed', 'moderate', 'strict', 'readonly'].map(id => ({ id, label: id })),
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
    const view = {
      onDidDispose() {},
      webview: { html: '', onDidReceiveMessage(cb) { onMessage = cb; return disposable(); } },
    };
    provider.resolveWebviewView(view);
    await settle();
    assert.equal(view.badge.value, 1);
    assert.match(view.webview.html, /&lt;img&gt;/);
    assert.match(view.webview.html, /type="range"/);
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

    await onMessage({ action: 'level', id: '4' });
    assert.deepEqual(writes.shift(), ['/review-presets/sessions/chat', { preset: 'strict' }]);
    const off = onMessage({ action: 'level', id: '0' });
    await settle();
    assert.equal(writes.length, 0);
    choose('关闭审核');
    await off;
    assert.deepEqual(writes.shift(), ['/review-presets/sessions/chat', { preset: 'off' }]);
    await onMessage({ action: 'review-presets' });
    assert.deepEqual(opened, [origin + '/ui/#/review-presets']);
    console.log('IDE_T19_SIDEBAR_PASS');
  } finally {
    context.subscriptions.forEach(item => item.dispose());
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
