/**
 * 联调脚本：模拟一个插件连 Hub，跑通 hello / event / permit / lease。
 *
 * 依赖：Node >= 21（内置全局 WebSocket 客户端），**无需 npm install**。
 * 前提：服务端已在本机运行（uvicorn，默认 127.0.0.1:8080）。
 *
 * 运行：
 *   node tools/smoke_ws.mjs
 *   # 或指定地址：
 *   AGENTGUARD_WS="ws://127.0.0.1:8081/ws/agent?token=dev-token-change-me" node tools/smoke_ws.mjs
 *
 * 期望输出：
 *   permit(read_file) = allow
 *   permit(rm)        = deny      （rm 在 extension/rules/agentguard.yaml 的 blocked_tools）
 *   lease             = true
 *
 * 鉴权失败（关闭码 4401/4400）、未收到 hello_ack（10s 超时）、或断言未完成即断开，
 * 均以非零退出码结束（修复⑤）。
 */
const URL = process.env.AGENTGUARD_WS ?? 'ws://127.0.0.1:8080/ws/agent?token=dev-token-change-me';
const SESSION = 'smoke-ws';

const ws = new WebSocket(URL);
const waiters = new Map(); // request_id / lease_id -> resolver
let seq = 0;
let completed = false; // 断言流程是否已结束（防止 close 提前 exit(0)）

const uid = (p) => `${p}-${Date.now()}-${seq++}`;
const log = (...a) => console.log(...a);
const fail = (msg) => { log('SMOKE FAILED：', msg); process.exit(1); };

// hello_ack 等待：在 message 监听里识别并 resolve
let helloResolve;
const helloPromise = new Promise((resolve) => { helloResolve = resolve; });

ws.addEventListener('message', (ev) => {
  let m;
  try { m = JSON.parse(ev.data); } catch { return; }
  if (m.type === 'hello_ack') { helloResolve(m); return; }
  const key = m.request_id ?? m.lease_id;
  if (key && waiters.has(key)) { waiters.get(key)(m); waiters.delete(key); }
});

function rpc(payload) {
  // 发一条请求并等待同 id 的响应（permit_response / lease_result）
  const key = payload.request_id ?? payload.lease_id;
  return new Promise((resolve) => { waiters.set(key, resolve); ws.send(JSON.stringify(payload)); });
}

ws.addEventListener('open', async () => {
  log('WS open');
  ws.send(JSON.stringify({
    type: 'hello', agent: 'codearts', plugin_version: 'smoke',
    capabilities: { observability: true, intercept: true, control: true }, leases_supported: true,
  }));

  // 等待 hello_ack（10s 超时判失败），移除盲发 sleep
  let hello;
  try {
    hello = await Promise.race([
      helloPromise,
      new Promise((_, reject) => setTimeout(() => reject(new Error('hello_ack 超时（10s）')), 10_000)),
    ]);
  } catch (err) {
    fail(err.message);
  }
  if (hello.ok !== true) {
    fail(`hello_ack 未确认成功：${JSON.stringify(hello)}`);
  }
  if (hello.policy !== 'fail-closed') {
    fail(`hello_ack.policy 期望 fail-closed，实际 ${hello.policy}`);
  }
  log('hello_ack ok, policy =', hello.policy);

  // A 档：上报一条 message_added 事件
  ws.send(JSON.stringify({
    type: 'event',
    event: {
      session_id: SESSION, agent: 'codearts', type: 'message_added',
      timestamp: Date.now() / 1000,
      payload: { message: { role: 'user', content: 'hello from smoke', timestamp: Date.now() / 1000 } },
    },
  }));

  const checks = [];

  // B 档：许可（安全工具 -> allow）
  let r = await rpc({ type: 'permit_request', request_id: uid('permit'), session_id: SESSION, tool: 'read_file', path: 'README.md', operation: 'read', timeout_ms: 0 });
  checks.push({ label: 'permit(read_file)', actual: r.decision, expected: 'allow' });
  log('permit(read_file) =', r.decision);

  // B 档：许可（被拦截工具 -> deny）
  r = await rpc({ type: 'permit_request', request_id: uid('permit'), session_id: SESSION, tool: 'rm', path: 'README.md', timeout_ms: 0 });
  checks.push({ label: 'permit(rm)', actual: r.decision, expected: 'deny' });
  log('permit(rm) =', r.decision);

  // 租约：申请写锁
  r = await rpc({ type: 'lease_request', lease_id: uid('lease'), session_id: SESSION, path: 'README.md', mode: 'write', ttl_ms: 30000 });
  checks.push({ label: 'lease', actual: r.granted, expected: true });
  log('lease =', r.granted, 'expires_at =', r.expires_at);

  completed = true;
  const failed = checks.filter((c) => c.actual !== c.expected);
  if (failed.length > 0) {
    log('\nSMOKE FAILED：');
    for (const f of failed) log(`  ${f.label}: 期望=${f.expected} 实际=${f.actual}`);
    process.exit(1);
  }
  log('\nSMOKE PASSED ✔');
  process.exit(0);
});

ws.addEventListener('error', () => { if (!completed) fail('WebSocket error'); });
ws.addEventListener('close', (ev) => {
  if (!completed) {
    if (ev.code === 4401 || ev.code === 4400) fail(`鉴权/握手失败，关闭码 ${ev.code}`);
    else fail(`连接在断言完成前关闭（code=${ev.code}）`);
  }
  log('WS closed');
});