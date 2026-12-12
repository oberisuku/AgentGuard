/**
 * 安全加固上报侧自测（T15 / T16 / T21 / T22 / T23）——**不需要真 Hub**。
 *
 * 为什么要有它：
 *   `e2e_hub.mjs` 需要本机跑着服务端；本轮的验收点（序号语义、数据源声明、三段
 *   operation_id、写前快照、回滚写回）大量是"插件侧字段/文件行为"，可以在**离线**
 *   用假 Hub 与假 WebSocket 精确断言帧内容，回归更快、更可复现。
 *
 * 覆盖：
 *   [1] T15：`message_added.sequence` 只按消息 +1；非消息事件穿插不跳变；重复消息不重复计数；
 *            `source_seq` 仅追溯 + `sequence_semantics=message_append`。
 *   [2] T16：开/关两态 `report_body` 声明（hello + session_start + message_added），关态不发正文。
 *   [3] T21：观测/许可/执行结果三段同一 `operation_id`；`state=success/fail/not_executed`；
 *            拦截后偶发 `tools/result` **不得**被改写成 success（不伪造成功）。
 *   [4] T22：写前帧含 `write_intent/operation_id/path/content/content_digest`；
 *            回滚写回后哈希=操作前；摘要不符/冲突/无触发主体一律**不写**；无指令零改动。
 *   [5] HubClient 线上帧：hello 带 `data_source.report_body`、permit 帧带 `operation_id`、
 *            回滚指令的 `instruction_ack` 带逐项结果。
 *
 * 运行：`node test/security_hardening.mjs`（退出码 0 = 全绿）。
 */

import assert from 'node:assert/strict';
import { mkdtemp, mkdir, readFile, rm, writeFile } from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import process from 'node:process';

import { HubClient } from '../src/hub_client.js';
import { installObservability } from '../src/hooks/observability.js';
import { installIntercept } from '../src/hooks/intercept.js';
import { installRollback } from '../src/hooks/rollback.js';
import {
  captureFileSnapshot,
  restoreFileContent,
  textDigest,
} from '../src/hooks/write_snapshot.js';

const failures = [];
function check(label, fn) {
  try {
    fn();
    console.log(`  \u2714 ${label}`);
  } catch (err) {
    failures.push(`${label}: ${err.message}`);
    console.error(`  \u2718 ${label}: ${err.message}`);
  }
}
async function checkAsync(label, fn) {
  try {
    await fn();
    console.log(`  \u2714 ${label}`);
  } catch (err) {
    failures.push(`${label}: ${err.message}`);
    console.error(`  \u2718 ${label}: ${err.message}`);
  }
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

/** 最小 Cordis 上下文桩（与 e2e 同形状，但只保留本测试要用的）。 */
function makeFakeCtx() {
  /** @type {Map<string, Function[]>} */
  const listeners = new Map();
  const cleanups = [];
  const ctx = {
    logger: { info: () => {}, warn: () => {}, error: () => {} },
    on(name, fn) {
      const arr = listeners.get(name) ?? [];
      arr.push(fn);
      listeners.set(name, arr);
      return () => listeners.set(name, (listeners.get(name) ?? []).filter((f) => f !== fn));
    },
    effect(fn) {
      const dispose = fn();
      cleanups.push(dispose);
      return dispose;
    },
    get: () => undefined,
  };
  const emit = (name, ...args) => {
    for (const fn of [...(listeners.get(name) ?? [])]) fn(...args);
  };
  const waterfall = async (name, fallback, ...args) => {
    const fns = [...(listeners.get(name) ?? [])];
    let i = 0;
    const next = async () => {
      const fn = fns[i++];
      if (!fn) return fallback;
      return fn(...args, next);
    };
    return next();
  };
  return { ctx, emit, waterfall };
}

/** 假 HubClient：只做"记录帧 + 返回可配置许可结论"。 */
function makeFakeHub(decision = 'allow') {
  const events = [];
  const permits = [];
  return {
    events,
    permits,
    decision,
    connected: true,
    sendEvent(ev) {
      events.push(ev);
      return true;
    },
    registerSession() {},
    unregisterSession() {},
    on() { return () => {}; },
    off() {},
    async requestLease() { return { granted: true, leaseId: 'fixture-lease' }; },
    holdsLease() { return true; },
    releaseLease() {},
    async releaseFileLease() {},
    async validateFileLease() {},
    async validateRollbackLease() {},
    completeFileLease() {},
    async requestPermit(req) {
      permits.push(req);
      return { decision: this.decision, reason: this.reason ?? '', errorCode: null };
    },
  };
}

/** 假 RestClient：授权行相关端点给最小可用返回（不触网）。 */
const fakeRest = {
  async createAuthorization() { return 1; },
  async confirmAuthorization() { return { ok: true, action: 'confirm' }; },
  async getAuthorizationState() { return { ok: true, found: true, confirmed: false }; },
  async getApproval() { return { ok: false, error_code: 'E_NOT_FOUND' }; },
  async listPendingApprovals() { return { ok: true, items: [] }; },
};

/** 事件按类型过滤（payload 断言用）。 */
const ofType = (events, type) => events.filter((e) => e.type === type);

// ---------------------------------------------------------------------------
// [1] T15：消息追加序号
// ---------------------------------------------------------------------------
async function sectionT15() {
  console.log('\n[1/6] T15 消息追加序号（仅消息 +1、非消息不跳变、重复不计数）');
  const fake = makeFakeCtx();
  const hub = makeFakeHub();
  const obs = installObservability(fake.ctx, hub, {
    baseSessionId: 'dsh-t15',
    reportEvents: true,
    reportMessages: true,
    reportBody: 'on',
    dataSourceSource: 'config',
    reportSnapshots: false,
    logger: () => {},
  });
  const agent = { id: 'a1', session: { id: 'a1' } };
  fake.emit('agent/created', { agent, source: 'fresh' });

  const msg = (content) => ({
    type: 'user/message',
    data: { content: [{ type: 'text', text: content }] },
  });
  // 宿主源事件序号 1/2 是消息；3/4 是非消息（工具/状态）；5 又是消息
  fake.emit('session/event', { id: 'a1' }, { ...msg('第一条'), seq: 1, time: Date.now() });
  fake.emit('session/event', { id: 'a1' }, { ...msg('第二条'), seq: 2, time: Date.now() });
  fake.emit('session/event', { id: 'a1' }, {
    type: 'tool/result', seq: 3, time: Date.now(), data: { content: [] },
  });
  fake.emit('session/event', { id: 'a1' }, {
    type: 'agent/status', seq: 4, time: Date.now(), data: { state: 'turn_start' },
  });
  fake.emit('session/event', { id: 'a1' }, { ...msg('第三条'), seq: 5, time: Date.now() });
  // 同一条消息重复派发（同 seq）→ 不得重复计数、不得重复上报
  fake.emit('session/event', { id: 'a1' }, { ...msg('第三条'), seq: 5, time: Date.now() });

  const rows = ofType(hub.events, 'message_added');
  check('连续 3 条消息各上报 1 次（重复派发被去重）', () => assert.equal(rows.length, 3));
  check('sequence 单调 +1（1,2,3）', () => {
    assert.deepEqual(rows.map((r) => r.payload.sequence), [1, 2, 3]);
  });
  check('非消息事件穿插不占用追加序号（seq 3/4 未使序号跳变）', () => {
    assert.deepEqual(rows.map((r) => r.payload.sequence), [1, 2, 3]);
  });
  check('source_seq 如实保留宿主源事件序号（仅追溯）', () => {
    assert.deepEqual(rows.map((r) => r.payload.source_seq), [1, 2, 5]);
  });
  check('sequence_semantics=message_append', () => {
    assert.ok(rows.every((r) => r.payload.sequence_semantics === 'message_append'));
  });
  check('sequence 与 message_id 一一对应', () => {
    const ids = rows.map((r) => r.payload.message_id);
    assert.equal(new Set(ids).size, ids.length);
    assert.ok(ids.every((x) => typeof x === 'string' && x.includes('a1')));
  });
  check('正文与角色如实上报（T23 语义判定输入）', () => {
    assert.deepEqual(
      rows.map((r) => r.payload.message.content),
      ['第一条', '第二条', '第三条'],
    );
    assert.ok(rows.every((r) => r.payload.message.role === 'user'));
  });
  check('message_added 带 report_body=on（与开关一致）', () => {
    assert.ok(rows.every((r) => r.payload.report_body === 'on'));
  });
  obs.dispose();
}

// ---------------------------------------------------------------------------
// [2] T16：数据源声明开/关两态
// ---------------------------------------------------------------------------
async function sectionT16() {
  console.log('\n[2/6] T16 数据源声明（开/关两态，关态不发正文、诚实降级）');
  const agent = { id: 'a2', session: { id: 'a2' } };

  const onFake = makeFakeCtx();
  const onHub = makeFakeHub();
  const onObs = installObservability(onFake.ctx, onHub, {
    baseSessionId: 'dsh-t16-on',
    reportMessages: true,
    reportBody: 'on',
    dataSourceSource: 'config',
    reportSnapshots: false,
  });
  onFake.emit('agent/created', { agent, source: 'fresh' });
  onFake.emit('session/event', { id: 'a2' }, {
    type: 'user/message', seq: 1, time: Date.now(), data: { content: 'hello' },
  });
  const onStart = ofType(onHub.events, 'session_start')[0];
  check('开态：session_start 声明 data_source.report_body=on', () => {
    assert.equal(onStart.payload.report_body, 'on');
    assert.equal(onStart.payload.data_source.report_body, 'on');
    assert.equal(onStart.payload.data_source.source, 'config');
  });
  check('开态：确实上报了消息正文', () => {
    assert.equal(ofType(onHub.events, 'message_added').length, 1);
  });
  onObs.dispose();

  const offFake = makeFakeCtx();
  const offHub = makeFakeHub();
  const offObs = installObservability(offFake.ctx, offHub, {
    baseSessionId: 'dsh-t16-off',
    reportMessages: false,
    reportBody: 'off',
    dataSourceSource: 'config',
    reportSnapshots: false,
  });
  offFake.emit('agent/created', { agent, source: 'fresh' });
  offFake.emit('session/event', { id: 'a2' }, {
    type: 'user/message', seq: 1, time: Date.now(), data: { content: 'hello' },
  });
  const offStart = ofType(offHub.events, 'session_start')[0];
  check('关态：session_start 声明 data_source.report_body=off', () => {
    assert.equal(offStart.payload.report_body, 'off');
    assert.equal(offStart.payload.data_source.report_body, 'off');
  });
  check('关态：不上报 message_added（不假装有数据）', () => {
    assert.equal(ofType(offHub.events, 'message_added').length, 0);
  });
  offObs.dispose();
}

// ---------------------------------------------------------------------------
// [3] T21：三段 operation_id + state
// ---------------------------------------------------------------------------
async function sectionT21(workRoot) {
  console.log('\n[3/6] T21 三段 operation_id + 执行结果 state（不伪造成功）');
  const fake = makeFakeCtx();
  const hub = makeFakeHub('allow');
  const obs = installObservability(fake.ctx, hub, {
    baseSessionId: 'dsh-t21',
    reportMessages: false,
    reportSnapshots: true,
    workspaceRoot: workRoot,
    logger: () => {},
  });
  const intercept = installIntercept(fake.ctx, hub, fakeRest, {
    logger: () => {},
    sessionIdOf: obs.sessionIdOf,
    ensureBoundOf: async () => 'task-t21',
    reportEvent: obs.report,
    runtimeId: 'rt-t21',
    guardCommands: () => false,
    timeoutMs: 2000,
    approvalWaitMs: 800,
    approvalPollMs: 100,
    hostApproval: false,
    notify: () => {},
  });
  const agent = { id: 'a3', session: { id: 'a3' } };
  fake.emit('agent/created', { agent, source: 'fresh' });

  // --- 成功场景：read（有 callId）---
  const readExec = { name: 'read', arguments: { path: path.join(workRoot, 'r.txt') }, agent, callId: 'c-ok' };
  await fake.waterfall('tools/pre-execute', { kind: 'allow' }, readExec);
  fake.emit('tools/result', readExec, { content: [{ type: 'text', text: 'ok' }], isError: false });

  check('成功：观测段带 operation_id=c-ok', () => {
    const row = ofType(hub.events, 'tool_pre_execute').find((e) => e.payload.tool === 'read');
    assert.equal(row.payload.operation_id, 'c-ok');
  });
  check('成功：许可段带同一 operation_id', () => {
    assert.equal(hub.permits.at(-1).operationId, 'c-ok');
  });
  check('成功：结果段 operation_id 一致 + state=success', () => {
    const row = ofType(hub.events, 'tool_result').at(-1);
    assert.equal(row.payload.operation_id, 'c-ok');
    assert.equal(row.payload.state, 'success');
    assert.equal(row.payload.ok, true);
  });

  // --- 失败场景：write 报错（isError=true）---
  const failExec = {
    name: 'write', arguments: { path: path.join(workRoot, 'f.txt'), content: 'x' }, agent, callId: 'c-fail',
  };
  await fake.waterfall('tools/pre-execute', { kind: 'allow' }, failExec);
  fake.emit('tools/result', failExec, { content: [], isError: true });
  check('失败：结果段 state=fail（不报成功）', () => {
    const row = ofType(hub.events, 'tool_result').at(-1);
    assert.equal(row.payload.operation_id, 'c-fail');
    assert.equal(row.payload.state, 'fail');
    assert.equal(row.payload.ok, false);
  });

  // --- 未执行场景：Hub deny ---
  hub.decision = 'deny';
  hub.reason = '测试：路径越界';
  const denyExec = {
    name: 'write', arguments: { path: path.join(workRoot, 'd.txt'), content: 'x' }, agent, callId: 'c-deny',
  };
  await checkAsync('被 deny 时工具被拦（抛错）', async () => {
    await assert.rejects(
      () => fake.waterfall('tools/pre-execute', { kind: 'allow' }, denyExec),
      /熔断|拒绝/,
    );
  });
  check('未执行：结果段 state=not_executed + 原因/错误码', () => {
    const row = ofType(hub.events, 'tool_result').at(-1);
    assert.equal(row.payload.operation_id, 'c-deny');
    assert.equal(row.payload.state, 'not_executed');
    assert.equal(row.payload.ok, false);
    assert.equal(row.payload.by, 'hub');
    assert.ok(String(row.payload.reason ?? '').length > 0);
  });
  check('未执行：三段 operation_id 一致（观测/许可/结果）', () => {
    const pre = ofType(hub.events, 'tool_pre_execute').filter((e) => e.payload.operation_id === 'c-deny');
    const permit = hub.permits.at(-1);
    const result = ofType(hub.events, 'tool_result').filter((e) => e.payload.operation_id === 'c-deny');
    assert.ok(pre.length >= 1);
    assert.equal(permit.operationId, 'c-deny');
    assert.equal(result.length, 1);
  });
  // 宿主之后即便派发 tools/result，也不能把 not_executed 改写成 success
  fake.emit('tools/result', denyExec, { content: [], isError: false });
  check('被拦工具后到的 tools/result 不会伪造 success（结果段仍只有一条）', () => {
    const rows = ofType(hub.events, 'tool_result').filter((e) => e.payload.operation_id === 'c-deny');
    assert.equal(rows.length, 1);
    assert.equal(rows[0].payload.state, 'not_executed');
  });

  // --- 无 callId：三段仍用同一个生成标识 ---
  hub.decision = 'allow';
  const noCallExec = { name: 'write', arguments: { path: path.join(workRoot, 'n.txt'), content: 'y' }, agent };
  await fake.waterfall('tools/pre-execute', { kind: 'allow' }, noCallExec);
  fake.emit('tools/result', noCallExec, { content: [], isError: false });
  check('无 callId：观测/许可/结果仍共用同一 operation_id', () => {
    const pre = ofType(hub.events, 'tool_pre_execute').at(-1);
    const permit = hub.permits.at(-1);
    const result = ofType(hub.events, 'tool_result').at(-1);
    const id = pre.payload.operation_id;
    assert.match(String(id), /^op-/);
    assert.equal(permit.operationId, id);
    assert.equal(result.payload.operation_id, id);
    assert.equal(result.payload.state, 'success');
  });

  // --- 本地 fail-closed：requireBinding=true 且未绑定 ---
  const localInterceptFake = makeFakeCtx();
  const localHub = makeFakeHub('allow');
  const localObs = installObservability(localInterceptFake.ctx, localHub, {
    baseSessionId: 'dsh-t21-local', reportMessages: false, reportSnapshots: false, logger: () => {},
  });
  installIntercept(localInterceptFake.ctx, localHub, fakeRest, {
    logger: () => {},
    sessionIdOf: localObs.sessionIdOf,
    ensureBoundOf: async () => '',
    requireBinding: true,
    runtimeId: 'rt-local',
    guardCommands: () => false,
    reportEvent: localObs.report,
    hostApproval: false,
    notify: () => {},
  });
  localInterceptFake.emit('agent/created', { agent, source: 'fresh' });
  const unboundExec = {
    name: 'write', arguments: { path: path.join(workRoot, 'u.txt'), content: 'x' }, agent, callId: 'c-unbound',
  };
  await checkAsync('未绑定任务时本地 fail-closed 拒绝', async () => {
    await assert.rejects(
      () => localInterceptFake.waterfall('tools/pre-execute', { kind: 'allow' }, unboundExec),
      /未绑定/,
    );
  });
  check('本地 fail-closed 也如实上报 not_executed', () => {
    const row = ofType(localHub.events, 'tool_result').at(-1);
    assert.equal(row.payload.operation_id, 'c-unbound');
    assert.equal(row.payload.state, 'not_executed');
    assert.equal(row.payload.error_code, 'E_UNBOUND_SESSION');
  });

  intercept.dispose();
  obs.dispose();
}

// ---------------------------------------------------------------------------
// [4] T22：写前快照 + 回滚写回（含零自动改动）
// ---------------------------------------------------------------------------
async function sectionT22(workRoot) {
  console.log('\n[4/6] T22 写前快照上传 + 回滚内容写回（哈希=操作前、无触发零改动）');
  const target = path.join(workRoot, 'snap.txt');
  const original = '第一版内容\nline2\n';
  await writeFile(target, original, 'utf8');
  const originalDigest = textDigest(original);

  const fake = makeFakeCtx();
  const hub = makeFakeHub('allow');
  const obs = installObservability(fake.ctx, hub, {
    baseSessionId: 'dsh-t22',
    reportMessages: false,
    reportSnapshots: true,
    workspaceRoot: workRoot,
    logger: () => {},
  });
  const rollback = installRollback(fake.ctx, hub, {
    logger: () => {},
    workspaceRoot: workRoot,
    reportEvent: obs.report,
    reportToSession: obs.reportToSession,
  });
  const agent = { id: 'a4', session: { id: 'a4' } };
  fake.emit('agent/created', { agent, source: 'fresh' });

  // 写前观测（写类工具）
  const writeExec = {
    name: 'write', arguments: { path: target, content: '第二版\n' }, agent, callId: 'c-t22',
  };
  await fake.waterfall('tools/pre-execute', { kind: 'allow' }, writeExec);
  const intent = ofType(hub.events, 'fs_write_intent').at(-1);
  check('写前帧含 write_intent/operation_id/path/content/content_digest', () => {
    assert.equal(intent.payload.write_intent, true);
    assert.equal(intent.payload.operation_id, 'c-t22');
    assert.equal(intent.payload.path, target);
    assert.equal(intent.payload.content, original);
    assert.equal(intent.payload.content_digest, originalDigest);
    assert.equal(intent.payload.snapshot_state, 'captured');
    assert.equal(intent.payload.file_existed, true);
  });
  check('工具名级观测段（tool_pre_execute）也带 operation_id 与写意图指针', () => {
    const pre = ofType(hub.events, 'tool_pre_execute').at(-1);
    assert.equal(pre.payload.operation_id, 'c-t22');
    assert.equal(pre.payload.write_intent, true);
    assert.equal(pre.payload.path, target);
    // 内容只在 fs_write_intent 帧里上传一次（不重复上传）
    assert.equal(pre.payload.content, undefined);
  });

  // 模拟工具真的写入了新内容
  await writeFile(target, '第二版\n', 'utf8');
  const afterWrite = textDigest(await readFile(target, 'utf8'));
  check('写后内容与操作前不同（场景成立）', () => assert.notEqual(afterWrite, originalDigest));

  // 关键红线：没有服务端指令时，插件不得改动文件
  await sleep(50);
  await checkAsync('无回滚下发时插件零改动（文件仍是写后内容）', async () => {
    assert.equal(textDigest(await readFile(target, 'utf8')), afterWrite);
  });

  // 下发缺 triggered_by → 拒绝（零改动）
  const noTrigger = await rollback.handle({
    type: 'instruction',
    instruction_id: 'i-no-trigger',
    action: 'rollback_restore',
    args: { operation_id: 'c-t22', path: target, content: original, content_digest: originalDigest },
  });
  await checkAsync('缺用户触发主体 → E_ROLLBACK_NO_TRIGGER 且不写回', async () => {
    assert.equal(noTrigger.ok, false);
    assert.equal(noTrigger.error_code, 'E_ROLLBACK_NO_TRIGGER');
    assert.equal(textDigest(await readFile(target, 'utf8')), afterWrite);
  });

  // 内容与摘要不符 → 拒绝（不写坏文件）
  const badDigest = await rollback.handle({
    action: 'rollback_restore',
    args: {
      operation_id: 'c-t22',
      triggered_by: 'admin',
      path: target,
      content: '被篡改的内容\n',
      content_digest: originalDigest,
    },
  });
  await checkAsync('恢复内容与 content_digest 不符 → 拒绝写入', async () => {
    assert.equal(badDigest.ok, false);
    assert.equal(badDigest.error_code, 'E_ROLLBACK_DIGEST_MISMATCH');
    assert.equal(textDigest(await readFile(target, 'utf8')), afterWrite);
  });

  // 前置摘要不符（服务端冲突检测）→ 拒绝（文件保持原样）
  const conflict = await rollback.handle({
    action: 'rollback_restore',
    args: {
      operation_id: 'c-t22',
      triggered_by: 'admin',
      path: target,
      content: original,
      content_digest: originalDigest,
      expect_current_digest: originalDigest, // 期望"当前=操作前"，但实际已是写后
    },
  });
  await checkAsync('冲突（当前内容≠下发前置摘要）→ result=conflict 且文件原样', async () => {
    assert.equal(conflict.ok, false);
    assert.equal(conflict.result, 'conflict');
    assert.equal(textDigest(await readFile(target, 'utf8')), afterWrite);
  });

  // 正常下发 → 写回，哈希=操作前
  const ok = await rollback.handle({
    type: 'instruction',
    instruction_id: 'i-ok',
    action: 'rollback_restore',
    args: {
      operation_id: 'c-t22',
      triggered_by: 'admin',
      session_id: 'dsh-t22:a4',
      mode: 'file_chain',
      path: target,
      content: original,
      content_digest: originalDigest,
    },
  });
  await checkAsync('回滚写回成功且哈希=操作前', async () => {
    assert.equal(ok.ok, true);
    assert.equal(ok.result, 'success');
    assert.equal(await readFile(target, 'utf8'), original);
    assert.equal(textDigest(await readFile(target, 'utf8')), originalDigest);
    assert.equal(ok.content_digest, originalDigest);
  });
  check('写回结果进入审计事件（file_edited + rollback=true）', () => {
    const row = ofType(hub.events, 'file_edited').at(-1);
    assert.equal(row.payload.rollback, true);
    assert.equal(row.payload.operation_id, 'c-t22');
    assert.equal(row.payload.result, 'success');
    assert.equal(row.payload.triggered_by, 'admin');
    assert.equal(row.payload.content_digest, originalDigest);
    assert.equal(row.session_id, 'dsh-t22:a4');
  });

  // 幂等：重复回滚不报错、不改动
  const again = await rollback.handle({
    action: 'rollback_restore',
    args: {
      operation_id: 'c-t22', triggered_by: 'admin', path: target,
      content: original, content_digest: originalDigest,
    },
  });
  check('重复回滚幂等（noop=true，不必再写）', () => {
    assert.equal(again.ok, true);
    assert.equal(again.noop, true);
  });

  // 非回滚类指令：不认领（交回默认回执，绝不当成执行成功）
  const other = await rollback.handle({ action: 'pause', scope: 'turn', args: {} });
  check('非 rollback* 指令不认领（返回 undefined）', () => assert.equal(other, undefined));

  // 新建文件的回滚（操作前不存在 → 显式 remove）
  const created = path.join(workRoot, 'created.txt');
  await writeFile(created, 'new file\n', 'utf8');
  const removeConflict = await rollback.handle({
    action: 'rollback_restore',
    args: { operation_id: 'c-created', triggered_by: 'admin', path: created, remove: true,
      expect_current_digest: originalDigest },
  });
  await checkAsync('删除回滚也核对前置摘要，冲突时保留文件', async () => {
    assert.equal(removeConflict.result, 'conflict');
    assert.equal(await readFile(created, 'utf8'), 'new file\n');
  });
  const removed = await rollback.handle({
    action: 'rollback_restore',
    args: { operation_id: 'c-created', triggered_by: 'admin', path: created, remove: true },
  });
  await checkAsync('操作前不存在的文件：显式 remove 才删除', async () => {
    assert.equal(removed.ok, true);
    assert.equal(removed.removed, true);
    await assert.rejects(() => readFile(created, 'utf8'), /ENOENT/);
  });

  // 采集侧：超上限 / 二进制 / 目录 / 不存在 / 关闭 都要如实标状态
  const bigPath = path.join(workRoot, 'big.txt');
  await writeFile(bigPath, 'x'.repeat(2048), 'utf8');
  const big = captureFileSnapshot(bigPath, { maxBytes: 1024 });
  check('超上限：snapshot_state=too_large 且不带内容', () => {
    assert.equal(big.snapshot_state, 'too_large');
    assert.equal(big.content, undefined);
    assert.equal(big.error_code, 'E_SNAPSHOT_TOO_LARGE');
  });
  const binPath = path.join(workRoot, 'bin.dat');
  await writeFile(binPath, Buffer.from([0x00, 0x01, 0x02, 0x00]));
  const bin = captureFileSnapshot(binPath, {});
  check('二进制：snapshot_state=binary（不以文本上传）', () => {
    assert.equal(bin.snapshot_state, 'binary');
    assert.equal(bin.content, undefined);
  });
  const dirPath = path.join(workRoot, 'dir-target');
  await mkdir(dirPath, { recursive: true });
  check('目录：snapshot_state=directory（无文件内容可采）', () => {
    assert.equal(captureFileSnapshot(dirPath, {}).snapshot_state, 'directory');
  });
  check('不存在的文件：missing + file_existed=false（新建类写入的正常事实）', () => {
    const snap = captureFileSnapshot(path.join(workRoot, 'nope.txt'), {});
    assert.equal(snap.snapshot_state, 'missing');
    assert.equal(snap.file_existed, false);
  });
  check('关闭快照采集：disabled（诚实降级，不假装 captured）', () => {
    const snap = captureFileSnapshot(target, { enabled: false });
    assert.equal(snap.snapshot_state, 'disabled');
  });

  // restoreFileContent 直测：写回失败路径（父路径是文件而不是目录）
  const blocked = path.join(workRoot, 'blocked-file');
  await writeFile(blocked, 'x', 'utf8');
  const bad = restoreFileContent({
    path: path.join(blocked, 'child.txt'),
    content: 'y',
    contentDigest: textDigest('y'),
    workspaceRoot: workRoot,
  });
  check('写回失败（父路径不是目录）如实报 failed', () => {
    assert.equal(bad.ok, false);
    assert.equal(bad.result, 'failed');
    assert.ok(String(bad.error_code).length > 0);
  });

  rollback.dispose();
  obs.dispose();
}

// ---------------------------------------------------------------------------
// [5] HubClient 线上帧（假 WebSocket）
// ---------------------------------------------------------------------------
class FakeWebSocket {
  static instances = [];
  constructor(url) {
    this.url = url;
    this.readyState = 0;
    this.sent = [];
    this.listeners = Object.create(null);
    FakeWebSocket.instances.push(this);
  }

  addEventListener(ev, fn) {
    (this.listeners[ev] ??= []).push(fn);
  }

  send(data) {
    this.sent.push(JSON.parse(String(data)));
  }

  close() {
    this.readyState = 3;
    for (const fn of [...(this.listeners.close ?? [])]) fn({ code: 1000 });
  }

  _fire(ev, payload) {
    for (const fn of [...(this.listeners[ev] ?? [])]) fn(payload);
  }

  open() {
    this.readyState = 1;
    this._fire('open', {});
  }

  deliver(obj) {
    this._fire('message', { data: JSON.stringify(obj) });
  }
}

async function sectionFrames(workRoot) {
  console.log('\n[5/6] HubClient 线上帧（hello 声明 / permit operation_id / 回滚 ack 明细）');
  const originalCtor = globalThis.WebSocket;
  globalThis.WebSocket = FakeWebSocket;
  const rollbackWrites = [];
  try {
    FakeWebSocket.instances.length = 0;
    const hub = new HubClient({
      hubUrl: 'ws://127.0.0.1:1/ws/agent',
      token: 't',
      agentName: 'dsh-frames',
      pluginVersion: '0.4.0',
      clientOs: 'windows',
      workspaceRoot: workRoot,
      host: 'test-host',
      reportBody: 'on',
      reportBodySource: 'config',
      logger: () => {},
      onInstruction: async (instr) => {
        if (!/^rollback/i.test(String(instr?.action))) return undefined;
        rollbackWrites.push(instr);
        return {
          ok: true,
          result: 'success',
          operation_id: instr.args.operation_id,
          path: instr.args.path,
          content_digest: instr.args.content_digest,
        };
      },
    });
    hub.start();
    const ws = FakeWebSocket.instances.at(-1);
    ws.open();
    const hello = ws.sent.find((m) => m.type === 'hello');
    check('hello 声明 data_source.report_body=on（T16）', () => {
      assert.equal(hello.report_body, 'on');
      assert.equal(hello.data_source.report_body, 'on');
      assert.equal(hello.data_source.source, 'config');
    });
    check('hello 声明回滚/快照能力（T22，供服务端门控）', () => {
      assert.equal(hello.capabilities.rollback, true);
      assert.equal(hello.capabilities.write_snapshot, true);
    });

    ws.deliver({ type: 'hello_ack', ok: true, hub_version: 'test', policy: 'fail-closed' });
    check('握手完成', () => assert.equal(hub.connected, true));

    // permit 帧带 operation_id
    const permitP = hub.requestPermit({
      sessionId: 's1',
      tool: 'write',
      path: path.join(workRoot, 'p.txt'),
      operation: 'write',
      args: { path: 'p.txt' },
      callId: 'c-frame-1',
      operationId: 'c-frame-1',
      timeoutMs: 1000,
    });
    const permitFrame = ws.sent.find((m) => m.type === 'permit_request');
    check('permit_request 带 operation_id（= call_id，T21）', () => {
      assert.equal(permitFrame.operation_id, 'c-frame-1');
      assert.equal(permitFrame.call_id, 'c-frame-1');
    });
    ws.deliver({
      type: 'permit_response', request_id: permitFrame.request_id, decision: 'allow', reason: '',
    });
    await permitP;

    // 回滚下发 → 处理器执行 → ack 带逐项结果
    ws.deliver({
      type: 'instruction',
      instruction_id: 'ins-1',
      action: 'rollback_restore',
      scope: 'operation',
      args: {
        operation_id: 'c-frame-1',
        path: path.join(workRoot, 'p.txt'),
        content: 'restore\n',
        content_digest: textDigest('restore\n'),
        triggered_by: 'admin',
      },
    });
    await sleep(30);
    const ack = ws.sent.find((m) => m.type === 'instruction_ack');
    check('回滚指令被认领并回执 ok + 逐项结果（T22）', () => {
      assert.equal(ack.ok, true);
      assert.equal(ack.result, 'success');
      assert.equal(ack.operation_id, 'c-frame-1');
      assert.equal(ack.content_digest, textDigest('restore\n'));
      assert.equal(ack.instruction_id, 'ins-1');
    });
    check('回滚处理器确实收到下发内容（不是空转成功）', () => {
      assert.equal(rollbackWrites.length, 1);
      assert.equal(rollbackWrites[0].args.content, 'restore\n');
    });

    // 非回滚指令（pause）→ 不认领 → 如实 ack ok:false + E_CAPABILITY_UNSUPPORTED
    ws.deliver({ type: 'instruction', instruction_id: 'ins-2', action: 'pause', scope: 'turn', args: {} });
    await sleep(30);
    const ack2 = ws.sent.filter((m) => m.type === 'instruction_ack').at(-1);
    check('未实现指令（pause）如实 ack ok:false + 能力不支持', () => {
      assert.equal(ack2.ok, false);
      assert.equal(ack2.error_code, 'E_CAPABILITY_UNSUPPORTED');
      assert.match(String(ack2.reason), /不由本插件处理/);
    });

    hub.stop();
  } finally {
    globalThis.WebSocket = originalCtor;
  }
}

async function main() {
  const workRoot = await mkdtemp(path.join(os.tmpdir(), 'agentguard-sh-'));
  try {
    await sectionT15();
    await sectionT16();
    await sectionT21(workRoot);
    await sectionT22(workRoot);
    await sectionFrames(workRoot);
  } finally {
    await rm(workRoot, { recursive: true, force: true });
  }

  console.log('\n================ 结果 ================');
  if (failures.length === 0) {
    console.log('全部通过 ✔');
    return 0;
  }
  console.error(`失败 ${failures.length} 项：`);
  for (const f of failures) console.error(` - ${f}`);
  return 1;
}

main()
  .then((code) => process.exit(code))
  .catch((err) => {
    console.error('\n未捕获异常：', err);
    process.exit(1);
  });
