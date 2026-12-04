/**
 * 端到端联调脚本（阶段 1 验收）：不依赖 DSH 宿主，直接驱动本插件的真实代码。
 *
 * 为什么要有它：
 *   插件的安装动作在 `plugin_manager` 里（本会话没有该工具），所以在「装进 DSH」
 *   之前，需要一个能验证**传输层与事件映射**的手段。本脚本用最小 `ctx` 桩模拟
 *   Cordis 上下文，加载真实的 `src/index.js`、`src/hub_client.js`、
 *   `src/hooks/observability.js`，连**真实的 Hub**（或 mock Hub）跑一遍：
 *
 *     hello 握手 → agent/created → tools/pre-execute → tools/result
 *                → agent_status → permit(rm)/permit(read_file) → agent/disposed
 *
 *   然后回查服务端 `/audit/{session}` 与 `/verify/{session}`，断言事件真的落库。
 *
 * 前提：Hub 已在本机运行（默认 http://127.0.0.1:8080）。
 * 运行：`node test/e2e_hub.mjs`
 *      可用 `AGENTGUARD_WS` 覆盖 WS 地址，`AGENTGUARD_HTTP` 覆盖 HTTP 地址。
 *
 * 退出码：0 = 全部断言通过；1 = 有断言失败（会打印明细）。
 */

import assert from 'node:assert/strict';
import process from 'node:process';

import { apply } from '../src/index.js';

const WS_URL = process.env.AGENTGUARD_WS ?? 'ws://127.0.0.1:8080/ws/agent';
const HTTP_BASE = (process.env.AGENTGUARD_HTTP ?? 'http://127.0.0.1:8080').replace(/\/$/, '');
const AGENT_ID = 'e2e-agent';

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

/**
 * 最小 Cordis 上下文桩。
 *
 * 只实现本插件用到的三件事：
 *   ctx.on(name, fn)   注册监听并返回清理函数
 *   ctx.effect(fn)     执行装配函数并返回其清理函数
 *   ctx.logger         日志
 * 另外提供 emit()/waterfall() 模拟 DSH 的事件分发与瀑布式决策链。
 */
function makeFakeCtx() {
  /** @type {Map<string, Function[]>} */
  const listeners = new Map();
  const cleanups = [];
  const ctx = {
    logger: {
      info: (m) => console.log(`  · ${m}`),
      warn: (m) => console.warn(`  ! ${m}`),
      error: (m) => console.error(`  × ${m}`),
    },
    /** 注册监听（返回清理函数，和 Cordis 一致） */
    on(name, fn) {
      const arr = listeners.get(name) ?? [];
      arr.push(fn);
      listeners.set(name, arr);
      return () => {
        const cur = listeners.get(name) ?? [];
        listeners.set(name, cur.filter((f) => f !== fn));
      };
    },
    /** 装配式 effect：立即执行，并记住它返回的清理函数 */
    effect(fn) {
      const dispose = fn();
      cleanups.push(dispose);
      return () => cleanups.splice(cleanups.indexOf(dispose) >>> 0, 1)?.();
    },
    get: () => undefined,
  };

  /** 模拟 emit 型事件：同步广播，忽略返回值 */
  const emit = (name, ...args) => {
    for (const fn of [...(listeners.get(name) ?? [])]) fn(...args);
  };

  /** 模拟 waterfall 型事件：监听器拿 (…args, next)，最后一个 next 返回 fallback */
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

  return {
    ctx,
    emit,
    waterfall,
    disposeAll: () => {
      for (const d of cleanups.splice(0)) {
        try {
          d?.();
        } catch {
          /* 忽略 */
        }
      }
    },
    hasListener: (name) => (listeners.get(name)?.length ?? 0) > 0,
  };
}

/** 断言失败的收集器：跑完所有检查再统一报告，便于一次看到全部问题。 */
const failures = [];
function check(label, fn) {
  try {
    fn();
    console.log(`  ✔ ${label}`);
  } catch (err) {
    failures.push(`${label}: ${err.message}`);
    console.error(`  ✘ ${label}: ${err.message}`);
  }
}

/**
 * 定位「预期拦截记录」：主动注入 rm 产生的 block 审计记录（拦截生效证据）。
 *
 * /audit 返回的 payload 是 JSON 字符串（服务端 audit.py 序列化后原样返回），
 * 解析失败时退化为按 reason 含工具名匹配。
 */
function findExpectedBlock(rows) {
  for (const r of rows) {
    if (r.type !== 'tool_pre_execute' || r.verdict !== 'block') continue;
    let payload = {};
    try {
      payload = JSON.parse(r.payload ?? '{}');
    } catch {
      payload = {};
    }
    if (payload.tool === 'rm') return r;
    if (!payload.tool && typeof r.reason === 'string' && r.reason.includes('rm')) return r;
  }
  return undefined;
}

async function main() {
  console.log(`\n[1/5] 装配插件（hub=${WS_URL}）`);
  const fake = makeFakeCtx();
  const { hub, baseSessionId } = apply(fake.ctx, {
    hubUrl: WS_URL,
    token: process.env.AGENTGUARD_TOKEN ?? 'dev-token-change-me',
    agentName: 'dsh',
    // 联调时把心跳调快，验证它不会打断连接
    heartbeatMs: 2000,
    reportEvents: true,
    // 会话要绑定的任务标识；为空则不绑定（实机验证绑定需先 POST /tasks 创建该任务）
    taskId: process.env.AGENTGUARD_TASK ?? '',
  });

  console.log(`  会话前缀 = ${baseSessionId}`);
  check('A 档注册了 agent/created 监听', () => assert.ok(fake.hasListener('agent/created')));
  check('A 档注册了 tools/pre-execute 监听', () => assert.ok(fake.hasListener('tools/pre-execute')));

  console.log('\n[2/5] 等待 hello 握手');
  let handshakeFailed = false;
  const offClose = hub.on('close', ({ code }) => {
    if (code === 4401 || code === 4400) {
      console.error(`  × 握手失败：连接被关闭（code=${code}），请检查 token/服务端`);
      handshakeFailed = true;
    }
  });
  for (let i = 0; i < 50 && !hub.connected && !handshakeFailed; i += 1) await sleep(100);
  offClose();
  check('已连接并完成握手', () => assert.equal(hub.connected, true));
  check('拿到 Hub 兜底策略（fail-closed）', () => assert.equal(hub.policy, 'fail-closed'));
  if (handshakeFailed) process.exit(1);
  if (!hub.connected) throw new Error('Hub 未连接：请先启动服务端（uvicorn app.main:app --port 8080）');

  console.log('\n[3/5] 制造一轮 agent 活动');
  const agent = { id: AGENT_ID, session: { id: AGENT_ID } };
  const sessionId = `${baseSessionId}:${AGENT_ID}`;

  fake.emit('agent/created', { agent, source: 'fresh' });

  // 普通工具（读）：应只报 tool_pre_execute + tool_result
  const readExec = { name: 'read', arguments: { path: 'README.md' }, agent, callId: 'c-1' };
  const readDecision = await fake.waterfall('tools/pre-execute', { kind: 'allow' }, readExec);
  check('pre-execute 观测不改决策（返回 allow）', () => assert.deepEqual(readDecision, { kind: 'allow' }));
  fake.emit('tools/result', readExec, { content: [{ type: 'text', text: 'hello' }], isError: false });

  // 写工具：应额外报 fs_write_intent
  const writeExec = { name: 'write', arguments: { path: 'src/demo.txt', content: 'x' }, agent, callId: 'c-2' };
  await fake.waterfall('tools/pre-execute', { kind: 'allow' }, writeExec);
  fake.emit('tools/result', writeExec, { content: [{ type: 'text', text: 'ok' }], isError: false });

  fake.emit('agent/status', { agent, status: 'running' });
  fake.emit('agent/status', { agent, status: 'idle' });

  console.log('\n[4/5] 校验 B 档传输通道（许可请求/响应配对）');
  const safe = await hub.requestPermit({ sessionId, tool: 'read_file', operation: 'read', args: { path: 'README.md' } });
  check('安全工具许可 = allow（operation=read 透传）', () => assert.equal(safe.decision, 'allow'));
  const danger = await hub.requestPermit({ sessionId, tool: 'rm', args: { path: 'README.md' } });
  check('黑名单工具许可 = deny（Hub 规则引擎 L4）', () => assert.equal(danger.decision, 'deny'));
  check('deny 带原因', () => assert.ok(String(danger.reason).length > 0));

  // 让缓冲里的事件全发出去（服务端是异步落库）
  await sleep(500);
  fake.emit('agent/disposed', { agent });
  await sleep(800);

  console.log('\n[5/5] 回查服务端审计');
  const auditResp = await fetch(`${HTTP_BASE}/audit/${encodeURIComponent(sessionId)}?limit=100`);
  const rows = await auditResp.json();
  const types = new Set(rows.map((r) => r.type));
  console.log(`  /audit 命中 ${rows.length} 条：${[...types].join(', ')}`);
  check('session_start 已落库', () => assert.ok(types.has('session_start')));
  check('tool_pre_execute 已落库', () => assert.ok(types.has('tool_pre_execute')));
  check('tool_result 已落库', () => assert.ok(types.has('tool_result')));
  check('fs_write_intent 已落库（写工具）', () => assert.ok(types.has('fs_write_intent')));
  check('agent_status 已落库', () => assert.ok(types.has('agent_status')));
  check('session_end 已落库', () => assert.ok(types.has('session_end')));
  const expectedBlock = findExpectedBlock(rows);
  check('预期拦截记录存在（rm 被 deny）', () => {
    assert.ok(expectedBlock, '缺失预期拦截记录（拦截能力回退）：未找到 tool_pre_execute/block/rm');
  });
  check('其余事件全部判定为 ok（没有误熔断）', () => {
    const bad = rows.filter((r) => r !== expectedBlock && r.verdict !== 'ok');
    assert.equal(bad.length, 0, `非 ok 记录：${JSON.stringify(bad.map((b) => [b.type, b.verdict, b.reason]))}`);
  });

  const verifyResp = await fetch(`${HTTP_BASE}/verify/${encodeURIComponent(sessionId)}`);
  const verify = await verifyResp.json();
  console.log(`  /verify = ${JSON.stringify(verify)}`);
  check('/verify 返回正常', () => assert.equal(verify.ok, true));

  fake.disposeAll();
  await sleep(300);

  console.log('\n[5.5/5] fail-closed 兜底（断线后 requestPermit 拒绝）');
  let offlineCode = null;
  try {
    await hub.requestPermit({ sessionId, tool: 'read', operation: 'read', timeoutMs: 1000 });
  } catch (err) {
    offlineCode = err?.code;
  }
  check('断线后 requestPermit 按 fail-closed 拒绝（HUB_OFFLINE）', () => assert.equal(offlineCode, 'HUB_OFFLINE'));

  // 说明：会话绑定（agent/created → POST /sessions/{id}/bind）与 ask 闭环
  // （createAuthorization → 用户确认 → confirm → 重放）依赖服务端预置任务/权限，
  // 且默认 escalate 走 stdin（非 TTY 拒绝），本脚本无法自动化断言；实机补跑时：
  //   1) 先 POST /tasks 创建任务并 POST /tasks/{tid}/permissions 设 read-only；
  //   2) 设 AGENTGUARD_TASK=<tid> 启动本脚本；
  //   3) 触发 write 工具即可观察 bind + ask 闭环。

  console.log('\n================ 结果 ================');

  if (failures.length === 0) {
    console.log('全部通过 ✔');
    return 0;
  }
  console.error(`失败 ${failures.length} 项：`);
  for (const f of failures) console.error(` - ${f}`);
  return 1;
}

const timer = setTimeout(() => {
  console.error('超时（30s）：联调脚本未在预期时间内完成');
  process.exit(1);
}, 30_000);
timer.unref?.();

main()
  .then((code) => process.exit(code))
  .catch((err) => {
    console.error('\n未捕获异常：', err);
    process.exit(1);
  });
