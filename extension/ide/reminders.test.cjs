'use strict';
const assert = require('node:assert/strict');
const { createReminders } = require('./reminders.cjs');

async function scenario(frequency) {
  const memory = new Map(), notices = [], lines = [], opened = [];
  let rows = [], preferences = [], valid = true;
  const policy = { guardCommands: true, commandGuardList: ['bash'], reminder_frequency: frequency,
    deny_tokens: ['rm'], ask_tokens: ['mv'] };
  const storage = { get: key => memory.get(key), update: async (key, value) => memory.set(key, value) };
  const api = async path => {
    if (path === '/policy/command-guard') return policy;
    const query = new URL('http://test' + path).searchParams;
    if (query.get('type') === 'preference') return { items: preferences };
    return { items: rows.filter(row => !query.has('after_id') || row.notification_id > Number(query.get('after_id'))) };
  };
  const factory = () => createReminders({ api, storage, notify: async (message, action) => {
    notices.push(message); return action;
  }, open: section => opened.push(section), output: line => lines.push(line) });
  let reminder = factory();
  const poll = () => reminder.poll({ scope: 'secret-scope', sessionId: 'chat', current: () => valid });
  await poll(); // Prime empty history; new notices do not depend on synchronized host clocks.
  const row = id => ({ notification_id: id, agent: 'codearts', session_id: 'chat', task_id: 'task',
    tool: 'bash', decision: 'allow', risk_tokens: [], policy_version: 1, command_guard: 'on',
    in_guard_list: true, occurred_at: 1 });
  rows = [row(1)]; preferences = [{ rule_ref: 1, agent: 'codearts', target: '目标 #1', operation: 'read', default_behavior: 'allow' }];
  await poll(); await Promise.resolve();
  assert.equal(notices.length, 2);
  assert(opened.includes('preferences') && opened.includes('operations'));
  await poll(); assert.equal(notices.length, 2);
  rows.push(row(2)); await poll();
  assert.equal(notices.length, frequency === 'every' ? 3 : 2);
  rows.push({ ...row(3), decision: 'deny', risk_tokens: ['rm'], destructive: true });
  await poll(); assert(notices.at(-1).includes('拦截'));
  const before = notices.length;
  rows.push({ ...row(4), decision: 'deny', risk_tokens: ['rm'], destructive: true });
  await poll(); assert.equal(notices.length, frequency === 'first' ? before : before + 1);
  reminder = factory(); await poll(); assert.equal(notices.length, frequency === 'first' ? before : before + 1);
  assert(!JSON.stringify([...memory]).includes('secret-scope'));
  valid = false; rows.push(row(5));
  const lineCount = lines.length;
  assert.equal(await poll(), null); assert.equal(lines.length, lineCount);
}
async function contextIsolation() {
  const memory = new Map(), notices = [], opened = [], requests = [];
  let resolveNotice, resolveApi, active = true, blockApi = false, rows = [];
  const preference = { rule_ref: 1, agent: 'codearts', target: '目标 #1', operation: 'read', default_behavior: 'allow' };
  const storage = { get: key => memory.get(key), update: async (key, value) => memory.set(key, value) };
  const reminder = createReminders({ storage, api: async path => {
    requests.push(path);
    if (blockApi && path.includes('type=preference')) await new Promise(resolve => { resolveApi = resolve; });
    if (path === '/policy/command-guard') return { reminder_frequency: 'every' };
    return { items: path.includes('type=preference') ? [preference] : rows };
  }, output: () => {}, open: section => opened.push(section), notify: (message, action) => {
    notices.push(message); return new Promise(resolve => { resolveNotice = () => resolve(action); });
  } });
  const poll = (scope, sessionId) => reminder.poll({ scope, sessionId, current: () => active });
  await poll('origin-a:credential-a', 'chat-a');
  active = false; resolveNotice(); await Promise.resolve();
  assert.equal(opened.length, 0, 'a stale toast must not navigate the new context');
  active = true; await poll('origin-a:credential-a', 'chat-a'); assert.equal(notices.length, 1);
  await poll('origin-a:credential-b', 'chat-a'); assert.equal(notices.length, 2);
  await poll('origin-a:credential-b', 'chat-b'); assert.equal(notices.length, 3);
  assert.equal(memory.size, 3, 'credentials and chats keep separate dedup state');
  blockApi = true;
  const pending = poll('origin-b:credential-c', 'chat-c');
  await Promise.resolve(); active = false; resolveApi();
  assert.equal(await pending, null); assert.equal(notices.length, 3);
  active = true; blockApi = false;
  // An empty first poll must establish a zero cursor rather than reread only the last page.
  await poll('origin-a:credential-a', 'chat-a');
  assert(requests.some(path => path.includes('type=command') && path.includes('session_id=chat-a&after_id=0')));
}
async function pagination() {
  const lines = [], memory = new Map();
  let preferences = [], commands = [];
  const reminder = createReminders({ storage: { get: key => memory.get(key), update: async (key, value) => memory.set(key, value) },
    api: async path => {
      if (path === '/policy/command-guard') return { reminder_frequency: 'first' };
      const query = new URL('http://test' + path).searchParams;
      if (query.get('type') === 'preference') {
        const pending = preferences.filter(item => !query.has('cursor') || item.rule_ref < Number(query.get('cursor')))
          .sort((a, b) => b.rule_ref - a.rule_ref);
        return { items: pending.slice(0, 100), next_cursor: pending.length > 100 ? pending[99].rule_ref : null };
      }
      const pending = commands.filter(item => !query.has('after_id') || item.notification_id > Number(query.get('after_id')));
      return { items: pending.slice(0, 100) };
    }, output: line => lines.push(line), open() {}, notify: async () => {} });
  const poll = () => reminder.poll({ scope: 'pagination', sessionId: 'chat', current: () => true });
  await poll();
  preferences = Array.from({ length: 650 }, (_, i) => ({ rule_ref: i + 1, agent: 'codearts', target: '目标 #' + i, default_behavior: 'allow' }));
  commands = Array.from({ length: 205 }, (_, i) => ({ notification_id: i + 1, agent: 'codearts', task_id: 'task',
    tool: 'bash', decision: 'allow', risk_tokens: [], policy_version: 1 }));
  await poll(); await poll(); await poll();
  assert.equal(lines.filter(line => line.includes('执行后偏好提醒')).length, 650, 'all pending pages must be visited once');
  assert.equal(lines.filter(line => line.startsWith('命令 ')).length, 205, 'incremental command batches must not skip rows');
  const count = lines.length;
  await poll(); assert.equal(lines.length, count, 'revisiting pending pages must not repeat old reminders');
}
(async () => {
  for (const frequency of ['every', 'first', 'high_risk_only']) await scenario(frequency);
  await contextIsolation();
  await pagination();
  console.log('IDE_REMINDER_POLICY_AND_SCOPE_PASS');
})().catch(error => { console.error(error); process.exitCode = 1; });
