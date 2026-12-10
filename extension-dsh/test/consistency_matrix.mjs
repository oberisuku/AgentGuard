/**
 * **三端一致性矩阵**（AC5 的可执行版本）：同一批命令，分别用
 *   - DSH 侧分词/词表（`extension-dsh/src/command_risk.js`）
 *   - CodeArts 侧分词/词表（`extension/hooks/dist/command_risk.js`，需先 `npm run build`）
 * 生成 permit 特征，发到**真实 Hub**，比较服务端最终裁决是否一致。
 *
 * 为什么放在 dsh 的 test 目录：
 *   - 它只读引用 CodeArts 的**编译产物**，不改 `extension/hooks`（该目录归 codearts）；
 *   - B17h（三端一致收口）需要一个可复跑的"差异=0"门槛，这个脚本就是那个门槛；
 *   - 服务端是唯一裁决方，所以"两端上报差异 → 服务端裁决差异"正是 AC5 要防的。
 *
 * 运行：`node test/consistency_matrix.mjs`
 *   - 前置：Hub 已启动（默认 http://127.0.0.1:8080）+ CodeArts 已构建 `dist/`；
 *   - 退出码：0 = 全部一致；1 = 存在不一致（打印明细，供 B17g 修）；2 = 前置缺失（跳过）。
 *
 * 注意：本脚本会临时建任务/会话，结束后 `DELETE /tasks/{id}` 清理；会**以管理员身份**
 * `GET/PUT /policy/command-guard` 预置 Windows 只读 cmdlet（决定 4-A），以便验证"正确配置后"的行为。
 */
import assert from 'node:assert/strict';
import { mkdtemp, rm } from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';

import { HubClient } from '../src/hub_client.js';
import { RestClient } from '../src/rest_client.js';
import { analyzeCommand } from '../src/command_risk.js';
import { detectClientOs, DEFAULT_COMMAND_TOOLS } from '../src/protocol.js';

const WS = process.env.AGENTGUARD_WS ?? 'ws://127.0.0.1:8080/ws/agent';
const HTTP = (process.env.AGENTGUARD_HTTP ?? 'http://127.0.0.1:8080').replace(/\/$/, '');
const TOKEN = process.env.AGENTGUARD_TOKEN ?? 'dev-token-change-me';
const RUN = `${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`;
const TASK = `consistency-${RUN}`;
const AGENT = `consistency-agent-${RUN}`;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

/** 覆盖"三态 + 误报 + 归一化"的最小用例集（B17g/B17h 修完应全部一致）。 */
export const CASES = Object.freeze([
  'rm -rf ./tmp',
  'ls; rm -rf ./tmp',
  'echo hi | rm -rf ./tmp',
  'C:\\Windows\\System32\\del.exe C:\\tmp\\x',
  'FOO=1 rm -rf ./tmp',
  'sudo rm -rf /',
  'Get-ChildItem .',
  'Write-Output \'remove-item\'',
  'echo "rm"',
  'grep \'del\' f.txt',
  'rm "unbalanced',
  'git status',
]);

async function api(method, p, body) {
  const resp = await fetch(`${HTTP}${p}`, {
    method,
    headers: { 'Content-Type': 'application/json', 'X-AgentGuard-Token': TOKEN },
    ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
  });
  const text = await resp.text();
  let parsed = null;
  try { parsed = text ? JSON.parse(text) : null; } catch { parsed = text; }
  return { status: resp.status, body: parsed };
}

async function loadCodeArtsRisk() {
  try {
    const mod = await import('../../extension/hooks/dist/command_risk.js');
    if (typeof mod.analyzeCommandRisk !== 'function') return null;
    return { analyze: mod.analyzeCommandRisk, version: mod.RISK_TOKENS_VERSION };
  } catch {
    return null;
  }
}

async function main() {
  const codeArts = await loadCodeArtsRisk();
  if (!codeArts) {
    console.log('[consistency] 跳过：找不到 extension/hooks/dist/command_risk.js（请先在 extension/hooks 里构建）');
    return 2;
  }

  const workRoot = await mkdtemp(path.join(os.tmpdir(), 'agentguard-consistency-'));
  const clientOs = detectClientOs();
  try {
    const created = await api('POST', '/tasks', {
      task_id: TASK, goal: 'AC5 三端一致性矩阵', work_dir: workRoot,
      client_os: clientOs, workspace_root: workRoot,
    });
    if (created.status !== 200) throw new Error(`创建任务失败：${created.status}`);

    const session = `dsh-consistency-${RUN}:${AGENT}`;
    await api('POST', `/sessions/${encodeURIComponent(session)}/bind`, {
      task_id: TASK, client_os: clientOs, workspace_root: workRoot, host: 'consistency',
    });

    // 决定 4-A：确认服务端默认词表含 Windows 只读 cmdlet；**缺才预置**（避免污染策略审计）
    const CMDLET_ALLOW = [
      'get-childitem', 'get-content', 'get-location', 'get-item', 'get-itemproperty',
      'get-command', 'get-help', 'get-member', 'get-module', 'get-variable', 'get-alias',
      'get-history', 'get-date', 'get-process', 'get-service',
      'select-string', 'select-object', 'measure-object', 'test-path', 'resolve-path',
      'write-output', 'write-host', 'out-string', 'format-table', 'format-list',
      'sort-object', 'convertto-json', 'convertfrom-json',
    ];
    const got = await api('GET', '/policy/command-guard');
    if (got.status === 200) {
      const cur = got.body?.policy ?? got.body;
      const current = cur?.allow_tokens ?? [];
      const allow = [...new Set([...current, ...CMDLET_ALLOW])];
      if (allow.length !== current.length) {
        console.log('[consistency] 服务端默认词表缺只读 cmdlet，先预置（决定 4-A）');
        await api('PUT', '/policy/command-guard', {
          policy: { ...cur, allow_tokens: allow }, updated_by: 'consistency-admin',
        });
      } else {
        console.log('[consistency] 服务端默认词表已含只读 cmdlet（决定 4-A），无需预置');
      }
    } else {
      console.log(`[consistency] 警告：读不到命令策略（${got.status}），按服务端现有默认词表继续`);
    }

    const hub = new HubClient({
      hubUrl: WS, token: TOKEN, agentName: `consistency-${RUN}`, heartbeatMs: 2000,
      clientOs, workspaceRoot: workRoot, host: 'consistency', permitTimeoutMs: 4000, logger: () => {},
    });
    hub.start();
    let connected = false;
    for (let i = 0; i < 60 && !connected; i += 1) {
      if (hub.connected) connected = true;
      else await sleep(100);
    }
    if (!connected) throw new Error('Hub 未连接：请先启动服务端（uvicorn app.main:app --port 8080）');

    console.log('命令'.padEnd(38), 'DSH→服务端'.padEnd(14), 'CodeArts→服务端'.padEnd(18), '一致?');
    const diffs = [];
    for (const command of CASES) {
      const dsh = analyzeCommand({ command });
      const ca = codeArts.analyze({ command });
      const dshRes = await hub.requestPermit({
        sessionId: session, tool: DEFAULT_COMMAND_TOOLS[0], args: { command },
        callId: `dsh-${Math.random().toString(36).slice(2, 8)}`,
        destructive: dsh.destructive,
        riskTokens: dsh.riskTokens,
        softRiskTokens: dsh.softRiskTokens,
        commandGuard: 'on', inGuardList: true,
        riskTokensVersion: dsh.riskTokensVersion, parsed: dsh.parsed,
      });
      const caRes = await hub.requestPermit({
        sessionId: session, tool: DEFAULT_COMMAND_TOOLS[0], args: { command },
        callId: `ca-${Math.random().toString(36).slice(2, 8)}`,
        destructive: ca.destructive,
        riskTokens: ca.riskTokens,
        commandGuard: 'on', inGuardList: true,
        riskTokensVersion: codeArts.version, parsed: ca.parsed,
      });
      const same = dshRes.decision === caRes.decision;
      if (!same) {
        diffs.push({ command, dsh: dshRes.decision, codearts: caRes.decision });
      }
      console.log(
        String(command).padEnd(38),
        String(dshRes.decision).padEnd(14),
        String(caRes.decision).padEnd(18),
        same ? '✔' : '✘',
      );
    }
    hub.stop();

    console.log(`\n不一致 ${diffs.length} 项 / 共 ${CASES.length} 项`);
    if (diffs.length > 0) {
      console.log('明细（供 B17g 修复：分词/词表对齐）：');
      for (const d of diffs) console.log(` - ${d.command}：DSH=${d.dsh} / CodeArts=${d.codearts}`);
      return 1;
    }
    assert.equal(diffs.length, 0);
    return 0;
  } finally {
    await api('DELETE', `/tasks/${TASK}`);
    await rm(workRoot, { recursive: true, force: true });
  }
}

main().then((code) => process.exit(code)).catch((err) => {
  console.error('\n未捕获异常：', err);
  process.exit(1);
});
