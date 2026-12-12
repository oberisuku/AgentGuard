/**
 * B07 / B15 的**快检**（不依赖 Hub，秒级）：直接驱动拦截层与审批停等逻辑。
 *
 * 覆盖：
 *   - 停等结论来源：answerer / 宿主 `approval` seam / Hub 轮询（授权行）；
 *   - 收口语义：批准→继续、拒绝→终止、超时→`E_APPROVAL_TIMEOUT` 不放行、取消→终止；
 *   - 审批通道缺失 → 不默认拒绝，走超时兜底并提示"去 Web 控制台"；
 *   - B15：命令工具默认纳管（工具名级 + 风险特征）、显式关闭仅观测、宿主提醒文案。
 *
 * 运行：`node test/approval_flow.mjs`（退出码 0 = 全部通过）
 */

import assert from 'node:assert/strict';
import process from 'node:process';

import { installIntercept } from '../src/hooks/intercept.js';
import {
  APPROVAL_STATE,
  E_APPROVAL_TIMEOUT,
  answererSource,
  approvalPollSource,
  authorizationPollSource,
  hostApprovalSource,
  waitForDecision,
} from '../src/hooks/approval_wait.js';
import { analyzeCommand, normalizeCommandPolicy } from '../src/command_risk.js';
import { CommandPolicyStore } from '../src/command_policy.js';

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
async function checkThrows(label, fn, matcher) {
  try {
    await fn();
    failures.push(`${label}: 期望抛错但未抛`);
    console.error(`  ✘ ${label}: 期望抛错但未抛`);
  } catch (err) {
    const msg = String(err?.message ?? err);
    if (matcher && !matcher.test(msg)) {
      failures.push(`${label}: 抛错信息不匹配（${msg}）`);
      console.error(`  ✘ ${label}: 抛错信息不匹配（${msg}）`);
    } else {
      console.log(`  ✔ ${label}`);
    }
  }
}

/** 最小 ctx：只需要 on/get（拦截层用到）。 */
function makeCtx(extraGet = {}) {
  /** @type {Function[]} */
  const listeners = [];
  return {
    ctx: {
      logger: { info: () => {}, warn: () => {}, error: () => {} },
      on: (_name, fn) => {
        listeners.push(fn);
        return () => {
          const i = listeners.indexOf(fn);
          if (i >= 0) listeners.splice(i, 1);
        };
      },
      get: (name) => extraGet[name],
      effect: (fn) => fn(),
    },
    waterfall: async (exec, fallback = { kind: 'allow' }) => {
      let i = 0;
      const next = async () => fallback;
      return listeners[0](exec, next);
    },
    listenerCount: () => listeners.length,
  };
}

/** 假 Hub：permit 返回预设决策；记录收到的许可帧。 */
function makeHub(decisions) {
  const calls = [];
  const queue = [...decisions];
  return {
    calls,
    async requestLease() { return { granted: true, leaseId: 'fixture-lease' }; },
    holdsLease() { return true; },
    releaseLease() {},
    async releaseFileLease() {},
    async validateFileLease() {},
    completeFileLease() {},
    async requestPermit(req) {
      calls.push(req);
      const next = queue.length > 1 ? queue.shift() : queue[0];
      return { decision: next?.decision ?? 'allow', reason: next?.reason ?? '', errorCode: null, approvalId: next?.approvalId ?? null };
    },
  };
}

/** 假 REST：授权行轮询 / 确认 / 追加授权都可编排。 */
function makeRest({ confirmedAfterPolls = null, confirmOk = true } = {}) {
  const calls = { create: [], confirm: [], polls: 0 };
  return {
    calls,
    async createAuthorization(taskId, body) {
      calls.create.push({ taskId, body });
      return 7;
    },
    async confirmAuthorization(taskId, authId, action) {
      calls.confirm.push({ taskId, authId, action });
      return confirmOk ? { ok: true, action } : { ok: false, error_code: 'E_CONFIRM_FAILED', reason: 'injected' };
    },
    async getAuthorizationState() {
      calls.polls += 1;
      if (confirmedAfterPolls === null) return { ok: false, error_code: 'E_NOT_FOUND' };
      if (calls.polls >= confirmedAfterPolls) return { ok: true, found: true, confirmed: true };
      return { ok: true, found: true, confirmed: false };
    },
    async getApproval() {
      return { ok: false, error_code: 'E_NOT_FOUND' };
    },
  };
}

const agent = { id: 'a1', session: { id: 'a1' } };
const sessionId = 'dsh-test:a1';
const fileTool = (path) => ({ name: 'write', arguments: { path, content: 'x' }, agent, callId: 'c1' });

async function main() {
  console.log('\n[1/6] waitForDecision：超时收口');
  let r = await waitForDecision({ sources: [], timeoutMs: 40 });
  check('无任何通道 → 超时且带 E_APPROVAL_TIMEOUT', () => {
    assert.equal(r.state, APPROVAL_STATE.TIMEOUT);
    assert.equal(r.errorCode, E_APPROVAL_TIMEOUT);
  });

  console.log('\n[2/6] waitForDecision：answerer 的三种结论');
  r = await waitForDecision({
    sources: [answererSource(async () => 'confirm', {})], timeoutMs: 200,
  });
  check('answerer confirm → approved（by=answerer）', () => {
    assert.equal(r.state, APPROVAL_STATE.APPROVED);
    assert.equal(r.by, 'answerer');
  });
  r = await waitForDecision({
    sources: [answererSource(async () => 'reject', {})], timeoutMs: 200,
  });
  check('answerer reject → rejected', () => assert.equal(r.state, APPROVAL_STATE.REJECTED));
  r = await waitForDecision({
    sources: [answererSource(async () => 'unavailable', {})], timeoutMs: 40,
  });
  check('answerer unavailable → 不默认拒绝，走超时兜底（uiUnavailable）', () => {
    assert.equal(r.state, APPROVAL_STATE.TIMEOUT);
    assert.equal(r.uiUnavailable, true);
  });

  console.log('\n[3/6] waitForDecision：宿主 approval seam');
  const hostCtx = (outcome) => ({
    get: (name) => (name === 'approval' ? { request: async () => outcome } : undefined),
  });
  r = await waitForDecision({
    sources: [hostApprovalSource(hostCtx('allowed-once'), { agent, toolName: 'write' })], timeoutMs: 200,
  });
  check('宿主 allowed-once → approved（by=host）', () => {
    assert.equal(r.state, APPROVAL_STATE.APPROVED);
    assert.equal(r.by, 'host');
  });
  r = await waitForDecision({
    sources: [hostApprovalSource(hostCtx('rejected'), { agent, toolName: 'write' })], timeoutMs: 200,
  });
  check('宿主 rejected → rejected', () => assert.equal(r.state, APPROVAL_STATE.REJECTED));
  r = await waitForDecision({
    sources: [hostApprovalSource(hostCtx('unavailable'), { agent, toolName: 'write' })], timeoutMs: 40,
  });
  check('宿主 unavailable → 超时兜底（不默认拒绝）', () => {
    assert.equal(r.state, APPROVAL_STATE.TIMEOUT);
    assert.equal(r.uiUnavailable, true);
  });
  check('无 approval 服务时不产生宿主来源', () => {
    assert.equal(hostApprovalSource({ get: () => undefined }, { agent, toolName: 'w' }), null);
  });

  console.log('\n[4/6] 拦截层 ask：宿主批准 → 回写授权 → 重放 → 继续');
  {
    const fake = makeCtx();
    const hub = makeHub([{ decision: 'ask', reason: '任务权限需确认' }, { decision: 'allow' }]);
    const rest = makeRest({ confirmedAfterPolls: null });
    const events = [];
    const notices = [];
    const inst = installIntercept(fake.ctx, hub, rest, {
      sessionIdOf: () => sessionId,
      ensureBoundOf: async () => 'task-1',
      approvalWaitMs: 500,
      answerer: async () => 'confirm',
      hostApproval: false,
      notify: (m) => notices.push(m),
      reportEvent: (type, payload) => events.push({ type, payload }),
    });
    const out = await fake.waterfall(fileTool('I:/w/a.txt'));
    check('批准后工具继续执行（next() 返回 allow）', () => assert.deepEqual(out, { kind: 'allow' }));
    check('回写了授权行 confirm', () => {
      assert.deepEqual(rest.calls.confirm, [{ taskId: 'task-1', authId: 7, action: 'confirm' }]);
    });
    check('重放了一次 permit（共 2 次）', () => assert.equal(hub.calls.length, 2));
    check('上报 approval_asked（waiting=true）', () => {
      const asked = events.find((e) => e.type === 'approval_asked');
      assert.ok(asked?.payload.waiting);
      assert.equal(asked.payload.tool, 'write');
    });
    check('上报 approval_decided(allow)', () => {
      assert.ok(events.some((e) => e.type === 'approval_decided' && e.payload.decision === 'allow'));
    });
    check('宿主提示包含 Web 控制台入口', () => assert.ok(notices.some((m) => m.includes('#/approvals'))));
    inst.dispose();
  }

  console.log('\n[5/6] 拦截层 ask：拒绝 / 超时 / confirm 失败 / 取消');
  {
    const fake = makeCtx();
    const hub = makeHub([{ decision: 'ask', reason: '需确认' }]);
    const rest = makeRest();
    const events = [];
    installIntercept(fake.ctx, hub, rest, {
      sessionIdOf: () => sessionId,
      ensureBoundOf: async () => 'task-1',
      approvalWaitMs: 300,
      answerer: async () => 'reject',
      hostApproval: false,
      notify: () => {},
      reportEvent: (type, payload) => events.push({ type, payload }),
    });
    await checkThrows('拒绝 → 终止且不执行', () => fake.waterfall(fileTool('I:/w/b.txt')), /审批被拒绝/);
    check('拒绝时把授权行作废（confirm reject）', () => {
      assert.deepEqual(rest.calls.confirm, [{ taskId: 'task-1', authId: 7, action: 'reject' }]);
    });
    check('拒绝上报 approval_decided(decision=reject)', () => {
      assert.ok(events.some((e) => e.type === 'approval_decided' && e.payload.decision === 'reject'));
    });
  }
  {
    const fake = makeCtx();
    const hub = makeHub([{ decision: 'ask', reason: '需确认' }]);
    const rest = makeRest();
    const events = [];
    const notices = [];
    installIntercept(fake.ctx, hub, rest, {
      sessionIdOf: () => sessionId,
      ensureBoundOf: async () => 'task-1',
      approvalWaitMs: 50,
      approvalPollMs: 10,
      answerer: async () => 'unavailable',
      hostApproval: false,
      notify: (m) => notices.push(m),
      reportEvent: (type, payload) => events.push({ type, payload }),
    });
    await checkThrows('超时 → E_APPROVAL_TIMEOUT 不收口为放行', () => fake.waterfall(fileTool('I:/w/c.txt')), /E_APPROVAL_TIMEOUT/);
    check('超时不做 confirm（授权行留给 Web 处理）', () => assert.equal(rest.calls.confirm.length, 0));
    check('超时上报 approval_decided(decision=deny, by=timeout)', () => {
      const decided = events.find((e) => e.type === 'approval_decided');
      assert.equal(decided?.payload.decision, 'deny');
      assert.equal(decided.payload.by, 'timeout');
      assert.equal(decided.payload.error_code, E_APPROVAL_TIMEOUT);
    });
    check('超时给可感知提示', () => assert.ok(notices.some((m) => m.includes('E_APPROVAL_TIMEOUT'))));
  }
  {
    const fake = makeCtx();
    const hub = makeHub([{ decision: 'ask', reason: '需确认' }, { decision: 'allow' }]);
    const rest = makeRest({ confirmOk: false });
    installIntercept(fake.ctx, hub, rest, {
      sessionIdOf: () => sessionId,
      ensureBoundOf: async () => 'task-1',
      approvalWaitMs: 300,
      answerer: async () => 'confirm',
      hostApproval: false,
      notify: () => {},
      reportEvent: () => {},
    });
    await checkThrows('确认失败 → 保持拒绝（E_CONFIRM_FAILED）', () => fake.waterfall(fileTool('I:/w/d.txt')), /E_CONFIRM_FAILED/);
    check('确认失败不重放 permit', () => assert.equal(hub.calls.length, 1));
  }
  {
    const fake = makeCtx();
    const hub = makeHub([{ decision: 'ask', reason: '需确认' }]);
    const rest = makeRest();
    installIntercept(fake.ctx, hub, rest, {
      sessionIdOf: () => sessionId,
      ensureBoundOf: async () => 'task-1',
      approvalWaitMs: 500,
      hostApproval: false,
      answerer: async (req) => {
        // 模拟用户在等待期间 stop 工具调用：abort 后 answerer 只能返回"中止"
        return new Promise((resolve) => {
          req.signal?.addEventListener('abort', () => resolve('unavailable'), { once: true });
        });
      },
      notify: () => {},
      reportEvent: () => {},
    });
    const exec = fileTool('I:/w/e.txt');
    exec.signal = new AbortController().signal;
    const ctrl = new AbortController();
    exec.signal = ctrl.signal;
    setTimeout(() => ctrl.abort(), 30);
    await checkThrows('调用被取消 → 终止（E_APPROVAL_CANCELLED）', () => fake.waterfall(exec), /取消/);
  }

  console.log('\n[6/6] 拦截层 ask：Hub 轮询批准（Web 先到者为准）');
  {
    const fake = makeCtx();
    const hub = makeHub([{ decision: 'ask', reason: '需确认' }, { decision: 'allow' }]);
    const rest = makeRest({ confirmedAfterPolls: 2 });
    installIntercept(fake.ctx, hub, rest, {
      sessionIdOf: () => sessionId,
      ensureBoundOf: async () => 'task-1',
      approvalWaitMs: 800,
      approvalPollMs: 10,
      answerer: async () => 'unavailable',
      hostApproval: false,
      notify: () => {},
      reportEvent: () => {},
    });
    const out = await fake.waterfall(fileTool('I:/w/f.txt'));
    check('轮询到 confirmed=1 → 重放 allow → 继续', () => assert.deepEqual(out, { kind: 'allow' }));
    check('远程已批准时插件不自行 confirm（不重复生效）', () => assert.equal(rest.calls.confirm.length, 0));
    check('轮询确实发生了（≥2 次）', () => assert.ok(rest.calls.polls >= 2));
  }

  console.log('\n[7/7] B15 命令纳管：默认开 + 风险特征 + 提醒');
  {
    const fake = makeCtx();
    const hub = makeHub([{ decision: 'deny', reason: '命中危险命令特征' }]);
    const notices = [];
    installIntercept(fake.ctx, hub, {}, {
      sessionIdOf: () => sessionId,
      ensureBoundOf: async () => 'task-1',
      notify: (m) => notices.push(m),
      reportEvent: () => {},
      hostApproval: false,
    });
    await checkThrows('默认纳管：rm 命令被 Hub 拒绝', () => fake.waterfall({
      name: 'pwsh', arguments: { command: 'rm -rf ./tmp' }, agent, callId: 'c-cmd',
    }), /熔断/);
    check('permit 帧带 destructive/risk_tokens', () => {
      const req = hub.calls[0];
      assert.equal(req.destructive, true);
      assert.ok(req.riskTokens.includes('rm'));
    });
    check('风险特征不含命令原文（本地分词，只报结论）', () => {
      const a = analyzeCommand({ command: 'rm -rf ./tmp' });
      assert.ok(a.destructive && a.riskTokens.includes('rm'));
      assert.ok(!JSON.stringify(a).includes('rm -rf ./tmp'));
    });
    check('宿主提醒含工具名/风险特征/纳管状态/结论', () => {
      const text = notices.at(-1) ?? '';
      assert.ok(text.includes('pwsh'), text);
      assert.ok(text.includes('rm'), text);
      assert.ok(text.includes('已纳管'), text);
      assert.ok(text.includes('deny'), text);
    });
  }
  {
    const fake = makeCtx();
    const hub = makeHub([{ decision: 'allow' }]);
    const notices = [];
    installIntercept(fake.ctx, hub, {}, {
      sessionIdOf: () => sessionId,
      ensureBoundOf: async () => 'task-1',
      guardCommands: false,
      notify: (m) => notices.push(m),
      reportEvent: () => {},
      hostApproval: false,
    });
    const out = await fake.waterfall({ name: 'pwsh', arguments: { command: 'echo hi' }, agent, callId: 'c2' });
    check('显式 guardCommands=false：不发 permit 直接放行', () => {
      assert.deepEqual(out, { kind: 'allow' });
      assert.equal(hub.calls.length, 0);
    });
    check('未纳管提醒如实标注"仅观测"', () => assert.ok((notices.at(-1) ?? '').includes('未纳管')));
  }
  {
    const fake = makeCtx();
    const hub = makeHub([{ decision: 'ask', reason: '命令需确认' }]);
    const rest = makeRest();
    installIntercept(fake.ctx, hub, rest, {
      sessionIdOf: () => sessionId,
      ensureBoundOf: async () => 'task-1',
      approvalWaitMs: 300,
      answerer: async () => 'confirm',
      hostApproval: false,
      notify: () => {},
      reportEvent: () => {},
    });
    const out = await fake.waterfall({ name: 'pwsh', arguments: { command: 'dir' }, agent, callId: 'c3' });
    check('命令 ask + 人工批准 → 本次放行（不建文件授权行）', () => {
      assert.deepEqual(out, { kind: 'allow' });
      assert.equal(rest.calls.create.length, 0);
      assert.equal(hub.calls.length, 1);
    });
  }

  console.log('\n[8] B07 轮询容错：断线恢复 + B05 五态映射');
  {
    // 断线（E_NETWORK）不丢请求：重连后仍能拿到结论
    let polls = 0;
    const restFlaky = {
      async getAuthorizationState() {
        polls += 1;
        if (polls <= 2) return { ok: false, error_code: 'E_NETWORK' };
        return { ok: true, found: true, confirmed: true };
      },
    };
    const r1 = await waitForDecision({
      sources: [authorizationPollSource(restFlaky, { taskId: 't', authId: 1, pollMs: 5 })],
      timeoutMs: 600,
    });
    check('断线（E_NETWORK）保留请求，重连后拿到批准', () => {
      assert.equal(r1.state, APPROVAL_STATE.APPROVED);
      assert.ok(polls >= 3);
    });
  }
  {
    const waiting = { async getApproval() { return { ok: true, state: 'Waiting' }; } };
    const r2 = await waitForDecision({
      sources: [approvalPollSource(waiting, { approvalId: 'ap-1', pollMs: 5 })],
      timeoutMs: 60,
    });
    check('B05 Waiting 不误判（超时收口）', () => assert.equal(r2.state, APPROVAL_STATE.TIMEOUT));

    let n = 0;
    const approves = {
      async getApproval() {
        n += 1;
        return n < 2 ? { ok: true, state: 'Waiting' } : { ok: true, state: 'Approved' };
      },
    };
    const r3 = await waitForDecision({
      sources: [approvalPollSource(approves, { approvalId: 'ap-2', pollMs: 5 })],
      timeoutMs: 600,
    });
    check('B05 Waiting → Approved 映射为 approved', () => assert.equal(r3.state, APPROVAL_STATE.APPROVED));

    const gone = { async getApproval() { return { ok: false, error_code: 'E_NOT_FOUND' }; } };
    const r4 = await waitForDecision({
      sources: [approvalPollSource(gone, { approvalId: 'ap-3', pollMs: 5 })],
      timeoutMs: 200,
    });
    check('B05 404（已取消/清理）映射为拒绝', () => assert.equal(r4.state, APPROVAL_STATE.REJECTED));
  }

  console.log('\n[9] B17f：三态词表对齐 + 命令位/参数位误报修复 + 帧字段');
  {
    // 误报修复：引号字面量 / 参数位危险词只记录，不算 destructive、不进 risk_tokens
    const echoRm = analyzeCommand({ command: 'echo "rm"' });
    check('B17f echo "rm" 不误判为 deny（destructive=false、risk_tokens 不含 rm）', () => {
      assert.equal(echoRm.parsed, true);
      assert.equal(echoRm.destructive, false);
      assert.ok(!echoRm.riskTokens.includes('rm'));
      assert.ok(echoRm.riskTokens.includes('echo'));
      assert.ok(echoRm.softRiskTokens.includes('rm'));
      assert.equal(echoRm.localDecision, 'allow');
    });
    const grepDel = analyzeCommand({ command: "grep 'del' file.txt" });
    check("B17f grep 'del' file 不误判（del 只进 soft 证据）", () => {
      assert.equal(grepDel.destructive, false);
      assert.ok(!grepDel.riskTokens.includes('del'));
      assert.ok(grepDel.softRiskTokens.includes('del'));
      assert.equal(grepDel.localDecision, 'allow');
    });
    const writeOutput = analyzeCommand({ command: "Write-Output 'remove-item'" });
    check("B17f 真机回归：Write-Output 'remove-item' 不判 deny（allow + soft 记录）", () => {
      assert.equal(writeOutput.destructive, false);
      // 决定 4-A：write-output 已进 allow_tokens（只读 cmdlet），所以命令位命中 allow
      assert.ok(writeOutput.riskTokens.includes('write-output'));
      assert.ok(!writeOutput.riskTokens.includes('remove-item'));
      assert.ok(writeOutput.softRiskTokens.includes('remove-item'));
      assert.equal(writeOutput.localDecision, 'allow');
    });

    check('决定 3-A：解析失败但命令位命中 deny → 仍 deny（deny 优先于 unparsable）', () => {
      const r = analyzeCommand({ command: 'rm "unbalanced' });
      assert.equal(r.parsed, false);
      assert.equal(r.destructive, true);
      assert.equal(r.localDecision, 'deny');
    });
    check('决定 4-A：Windows 只读 cmdlet 进 allow_tokens（Get-ChildItem/Get-Content）', () => {
      assert.equal(analyzeCommand({ command: 'Get-ChildItem -Path .' }).localDecision, 'allow');
      assert.equal(analyzeCommand({ command: 'Get-Content .\\a.txt' }).localDecision, 'allow');
      // 管道后段仍按命令位判定：Remove-Item 必须 deny
      assert.equal(analyzeCommand({ command: 'Get-ChildItem | Remove-Item' }).destructive, true);
    });
    check('本地兜底顺序与服务端 B17c 对齐：同命中 ask/allow → ask（更保守）', () => {
      const mixed = analyzeCommand({ command: 'echo hi; mv ./a ./b' });
      assert.ok(mixed.riskTokens.includes('echo'));
      assert.ok(mixed.riskTokens.includes('mv'));
      assert.equal(mixed.localDecision, 'ask');
    });

    // 命令位仍要准确命中三态
    const rm = analyzeCommand({ command: 'rm -rf ./tmp' });
    check('B17f 命令位 rm → destructive=true 且 risk_tokens 含 rm', () => {
      assert.equal(rm.destructive, true);
      assert.ok(rm.riskTokens.includes('rm'));
      assert.equal(rm.localDecision, 'deny');
    });
    check('B17f sudo rm → 命令位 sudo 命中 deny', () => {
      const r = analyzeCommand({ command: 'sudo rm -rf /' });
      assert.equal(r.destructive, true);
      assert.ok(r.riskTokens.includes('sudo'));
    });
    check('B17f Windows 路径/后缀归一：C:\\Windows\\System32\\del.exe → del', () => {
      const r = analyzeCommand({ command: 'C:\\Windows\\System32\\del.exe C:\\tmp\\x' });
      assert.equal(r.destructive, true);
      assert.ok(r.riskTokens.includes('del'));
    });
    check('B17f 环境变量前缀跳过：FOO=1 rm -rf x → 命令位 rm', () => {
      const r = analyzeCommand({ command: 'FOO=1 rm -rf x' });
      assert.equal(r.destructive, true);
    });
    check('B17f 短语二元组：git status 命中 allow_tokens', () => {
      const r = analyzeCommand({ command: 'git status' });
      assert.ok(r.riskTokens.includes('git status'));
      assert.equal(r.localDecision, 'allow');
    });
    check('B17f 名单内未知：git push → unknown_action=ask', () => {
      const r = analyzeCommand({ command: 'git push origin main' });
      assert.equal(r.destructive, false);
      assert.equal(r.localDecision, 'ask');
    });
    check('B17f 可疑词：curl → ask（不再是 deny）', () => {
      const r = analyzeCommand({ command: 'curl https://example.com/x' });
      assert.equal(r.destructive, false);
      assert.ok(r.riskTokens.includes('curl'));
      assert.equal(r.localDecision, 'ask');
    });
    check('B17f 不可解析：空命令 → parsed=false、按 ask 保守处理', () => {
      const r = analyzeCommand({ command: '' });
      assert.equal(r.parsed, false);
      assert.equal(r.localDecision, 'ask');
    });
    check('B17f 本地词表可配置（deny_tokens 覆盖）', () => {
      const r = analyzeCommand({ command: 'frobnicate --all' }, normalizeCommandPolicy({
        deny_tokens: ['frobnicate'], source: 'local',
      }));
      assert.equal(r.destructive, true);
      assert.equal(r.localDecision, 'deny');
    });

    // permit 帧必须带三态字段 + call_id，且不含命令原文
    const fake = makeCtx();
    const hub = makeHub([{ decision: 'allow' }]);
    installIntercept(fake.ctx, hub, {}, {
      sessionIdOf: () => sessionId,
      ensureBoundOf: async () => 'task-1',
      notify: () => {},
      reportEvent: () => {},
      hostApproval: false,
    });
    const out = await fake.waterfall({
      name: 'pwsh', arguments: { command: 'echo "rm"' }, agent, callId: 'c-b17f-frame',
    });
    check('B17f 命令 permit 帧带 command_guard/in_guard_list/risk_tokens_version/parsed/callId', () => {
      assert.deepEqual(out, { kind: 'allow' });
      const req = hub.calls[0];
      assert.equal(req.commandGuard, 'on');
      assert.equal(req.inGuardList, true);
      assert.equal(req.riskTokensVersion, 'dsh-risk-2026-12');
      assert.equal(req.parsed, true);
      assert.equal(req.callId, 'c-b17f-frame');
      assert.deepEqual(req.riskTokens, ['echo']);
      assert.deepEqual(req.softRiskTokens, ['rm']);
      assert.equal(req.destructive, false);
    });
    check('B17f permit 帧不含命令原文', () => {
      assert.ok(!JSON.stringify(hub.calls[0]).includes('echo "rm"'));
    });
  }

  console.log('\n[10] 决定 2-C：服务端只能更严（guardCommands / 名单单调合并）');
  {
    const fakeRest = (policy) => ({
      async getCommandPolicy() {
        return { ok: true, policy };
      },
    });

    // 远端想放松：总开关 false + 名单更小 → 本机仍是 on、名单取并集
    const loose = new CommandPolicyStore({
      local: {},
      rest: fakeRest({
        guardCommands: false,
        commandGuardList: ['bash'],
        deny_tokens: ['rm'],
        risk_tokens_version: 'v-server-test',
      }),
      logger: () => {},
      refreshMs: 0,
      localGuardCommands: true,
      localGuardList: ['pwsh'],
    });
    await loose.refresh();
    check('远端关闭总开关被忽略（本机已开启 → 保持 on）', () => {
      assert.equal(loose.effectiveGuardCommands(), true);
    });
    check('远端缩小名单无效（本地 ∪ 远端）', () => {
      assert.deepEqual(loose.effectiveCommandGuardList().sort(), ['bash', 'pwsh']);
    });
    check('策略内容（词表/版本）仍以服务端为准', () => {
      assert.equal(loose.current().version, 'v-server-test');
      assert.ok(loose.current().denyTokens.includes('rm'));
    });

    // 远端收紧：本机关闭 → 服务端 true 生效；远端新增工具进入名单
    const tight = new CommandPolicyStore({
      local: {},
      rest: fakeRest({ guardCommands: true, commandGuardList: ['pwsh'] }),
      logger: () => {},
      refreshMs: 0,
      localGuardCommands: false,
      localGuardList: [],
    });
    await tight.refresh();
    check('远端开启总开关生效（本地关 + 服务端开 → on）', () => {
      assert.equal(tight.effectiveGuardCommands(), true);
    });
    check('远端新增工具进入生效名单', () => {
      assert.ok(tight.effectiveCommandGuardList().includes('pwsh'));
    });

    // 端点不可用：保持本地值，不抛错
    const offline = new CommandPolicyStore({
      local: {},
      rest: { async getCommandPolicy() { return { ok: false, error_code: 'E_NOT_FOUND' }; } },
      logger: () => {},
      refreshMs: 0,
      localGuardCommands: true,
      localGuardList: ['pwsh'],
    });
    const res = await offline.refresh();
    check('端点不可用时不抛错、按本地兜底', () => {
      assert.equal(res.ok, false);
      assert.equal(offline.effectiveGuardCommands(), true);
      assert.deepEqual(offline.effectiveCommandGuardList(), ['pwsh']);
    });
  }

  console.log('\n[11] AC11：Hub 不可达时的命令离线兜底（高危 deny / 只读 allow / 可疑本地审批）');
  {
    const offlineHub = (code = 'HUB_OFFLINE') => ({
      async requestPermit() {
        const err = new Error(`模拟 ${code}`);
        err.code = code;
        throw err;
      },
    });
    const makeOffline = (overrides = {}) => {
      const fake = makeCtx();
      const events = [];
      const notices = [];
      installIntercept(fake.ctx, offlineHub(overrides.hubCode), {}, {
        sessionIdOf: () => sessionId,
        ensureBoundOf: async () => '',
        hostApproval: false,
        answerer: overrides.answerer ?? (async () => 'unavailable'),
        notify: (m) => notices.push(m),
        reportEvent: (type, payload) => events.push({ type, payload }),
        ...(overrides.opts ?? {}),
      });
      return { fake, events, notices };
    };

    {
      const { fake, events, notices } = makeOffline();
      await checkThrows(
        'AC11 高危命令离线仍被拒（rm -rf）',
        () => fake.waterfall({ name: 'pwsh', arguments: { command: 'rm -rf ./tmp' }, agent, callId: 'c-ac11-deny' }),
        /离线兜底|熔断/,
      );
      check('AC11 deny 事件带 offline_fallback / by=offline_fallback', () => {
        const row = events.find((x) => x.type === 'approval_decided' && x.payload.decision === 'deny');
        assert.ok(row, '缺少 deny 事件');
        assert.equal(row.payload.by, 'offline_fallback');
        assert.equal(row.payload.offline_fallback, true);
        assert.equal(row.payload.offline_decision, 'deny');
        assert.ok(String(row.payload.offline_basis).includes('deny_tokens'));
      });
      check('AC11 deny 给可感知提示', () => assert.ok(notices.some((m) => m.includes('离线兜底'))));
    }

    {
      const { fake, events } = makeOffline();
      const out = await fake.waterfall({ name: 'pwsh', arguments: { command: 'echo hi' }, agent, callId: 'c-ac11-allow' });
      check('AC11 只读命令离线放行（echo hi）', () => assert.deepEqual(out, { kind: 'allow' }));
      check('AC11 allow 事件标 offline_fallback', () => {
        const row = events.find((x) => x.type === 'approval_decided' && x.payload.decision === 'allow');
        assert.ok(row, '缺少 allow 事件');
        assert.equal(row.payload.by, 'offline_fallback');
        assert.equal(row.payload.offline_fallback, true);
        assert.equal(row.payload.offline_decision, 'allow');
      });
    }

    {
      // 可疑命令：离线走**本地人工审批**（这里用 answerer 模拟人答 yes）
      const { fake, events } = makeOffline({ answerer: async () => 'confirm' });
      const out = await fake.waterfall({ name: 'pwsh', arguments: { command: 'mv a b' }, agent, callId: 'c-ac11-ask-y' });
      check('AC11 可疑命令离线：人工批准 → 放行', () => assert.deepEqual(out, { kind: 'allow' }));
      check('AC11 本地审批的 approval_asked/decided 都标 offline_fallback', () => {
        const asked = events.find((x) => x.type === 'approval_asked');
        const decided = events.find((x) => x.type === 'approval_decided' && x.payload.decision === 'allow');
        assert.ok(asked, '缺少 approval_asked');
        assert.equal(asked.payload.offline_fallback, true);
        assert.ok(decided, '缺少 approval_decided');
        assert.equal(decided.payload.offline_fallback, true);
      });
    }

    {
      const { fake } = makeOffline({ answerer: async () => 'reject' });
      await checkThrows(
        'AC11 可疑命令离线：人工拒绝 → 不执行',
        () => fake.waterfall({ name: 'pwsh', arguments: { command: 'mv a b' }, agent, callId: 'c-ac11-ask-n' }),
        /被拒绝/,
      );
    }

    {
      // 显式关闭兜底 → 恢复旧行为（一律 fail-closed）
      const { fake } = makeOffline({ opts: { offlineFallback: false } });
      await checkThrows(
        'AC11 offlineFallback=false：只读命令也 fail-closed',
        () => fake.waterfall({ name: 'pwsh', arguments: { command: 'echo hi' }, agent, callId: 'c-ac11-off' }),
        /fail-closed/,
      );
    }

    {
      // 用户主动取消（ABORTED）不是"离线"，必须 fail-closed
      const { fake } = makeOffline({ hubCode: 'ABORTED' });
      await checkThrows(
        'AC11 ABORTED（用户取消）不按离线兜底处理',
        () => fake.waterfall({ name: 'pwsh', arguments: { command: 'echo hi' }, agent, callId: 'c-ac11-abort' }),
        /fail-closed/,
      );
    }
  }

  console.log('\n[12] TC-C2/C5：批准后把"已审批 + 编号"注入 agent 上下文（agent.inject）');
  {
    const fake = makeCtx();
    const injected = [];
    const agentInject = { ...agent, inject: (m) => injected.push(m) };
    const hub = makeHub([
      { decision: 'ask', reason: '命令需确认', approvalId: '42' },
      { decision: 'allow', reason: '命令审批通过' },
    ]);
    const rest = makeRest();
    rest.getApproval = async () => ({ ok: true, state: 'Approved', item: { state: 'Approved' } });
    const events = [];
    installIntercept(fake.ctx, hub, rest, {
      sessionIdOf: () => sessionId,
      ensureBoundOf: async () => 'task-1',
      hostApproval: false,
      answerer: async () => 'unavailable',
      approvalWaitMs: 800,
      approvalPollMs: 10,
      notify: () => {},
      reportEvent: (type, payload) => events.push({ type, payload }),
    });
    const out = await fake.waterfall({
      name: 'pwsh', arguments: { command: 'git push origin main' }, agent: agentInject, callId: 'c-inject',
    });
    check('TC-C2/C5 批准后注入 1 条上下文', () => assert.equal(injected.length, 1));
    check('TC-C2/C5 注入内容含审批编号与"人工审批"、不含命令原文', () => {
      const text = (injected[0]?.content ?? []).map((b) => b.text ?? '').join('');
      assert.ok(text.includes('#42'), text);
      assert.ok(text.includes('人工审批'), text);
      assert.ok(!text.includes('git push origin main'), '注入内容不得包含命令原文');
    });
    check('TC-C2/C5 工具仍被执行（原始输出路径不变）', () => assert.deepEqual(out, { kind: 'allow' }));
    check('TC-C2/C5 审计标 context_injected=true 且带 approval_id', () => {
      const row = events.find((e) => e.type === 'approval_decided' && e.payload.decision === 'allow');
      assert.ok(row, '缺少 approval_decided(allow)');
      assert.equal(row.payload.approval_id, '42');
      assert.equal(row.payload.context_injected, true);
    });
  }
  {
    // 拒绝分支：绝不能注入"已审批"（否则又变成误称）
    const fake = makeCtx();
    const injected = [];
    const agentInject = { ...agent, inject: (m) => injected.push(m) };
    const hub = makeHub([{ decision: 'ask', reason: '需确认', approvalId: '43' }]);
    const rest = makeRest();
    rest.getApproval = async () => ({ ok: true, state: 'Rejected', item: { state: 'Rejected' } });
    installIntercept(fake.ctx, hub, rest, {
      sessionIdOf: () => sessionId,
      ensureBoundOf: async () => 'task-1',
      hostApproval: false,
      answerer: async () => 'unavailable',
      approvalWaitMs: 500,
      approvalPollMs: 10,
      notify: () => {},
      reportEvent: () => {},
    });
    await checkThrows(
      'TC-C2/C5 拒绝分支：工具不执行',
      () => fake.waterfall({
        name: 'pwsh', arguments: { command: 'git push origin main' }, agent: agentInject, callId: 'c-inject-no',
      }),
      /审批被拒绝/,
    );
    check('TC-C2/C5 拒绝分支不注入审批事实', () => assert.equal(injected.length, 0));
  }

  console.log('\n================ 结果 ================');
  if (failures.length === 0) {
    console.log('approval_flow 全部通过 ✔');
    return 0;
  }
  console.error(`失败 ${failures.length} 项：`);
  for (const f of failures) console.error(` - ${f}`);
  return 1;
}

const timer = setTimeout(() => {
  console.error('超时（30s）：approval_flow 未在预期时间内完成');
  process.exit(1);
}, 30_000);
timer.unref?.();

main().then((code) => process.exit(code)).catch((err) => {
  console.error('\n未捕获异常：', err);
  process.exit(1);
});
