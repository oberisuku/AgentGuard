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
 */
const URL = process.env.AGENTGUARD_WS ?? 'ws://127.0.0.1:8080/ws/agent?token=dev-token-change-me';
const SESSION = 'smoke-ws';

const ws = new WebSocket(URL);
const waiters = new Map(); // request_id / lease_id -> resolver
let seq = 0;

const uid = (p) => `${p}-${Date.now()}-${seq++}`;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const log = (...a) => console.log(...a);

ws.addEventListener('message', (ev) => {
  let m;
  try { m = JSON.parse(ev.data); } catch { return; }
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
  await sleep(300);

  // A 档：上报一条 message_added 事件
  ws.send(JSON.stringify({
    type: 'event',
    event: {
      session_id: SESSION, agent: 'codearts', type: 'message_added',
      timestamp: Date.now() / 1000,
      payload: { message: { role: 'user', content: 'hello from smoke', timestamp: Date.now() / 1000 } },
    },
  }));
  await sleep(300);

  // B 档：许可（安全工具 -> allow）
  let r = await rpc({ type: 'permit_request', request_id: uid('permit'), session_id: SESSION, tool: 'read_file', path: 'README.md', timeout_ms: 0 });
  log('permit(read_file) =', r.decision);

  // B 档：许可（被拦截工具 -> deny）
  r = await rpc({ type: 'permit_request', request_id: uid('permit'), session_id: SESSION, tool: 'rm', path: 'README.md', timeout_ms: 0 });
  log('permit(rm) =', r.decision);

  // 租约：申请写锁
  r = await rpc({ type: 'lease_request', lease_id: uid('lease'), session_id: SESSION, path: 'README.md', mode: 'write', ttl_ms: 30000 });
  log('lease =', r.granted, 'expires_at =', r.expires_at);

  ws.close();
});

ws.addEventListener('error', (e) => { log('WS error:', e.message ?? e); });
ws.addEventListener('close', () => { log('WS closed'); process.exit(0); });