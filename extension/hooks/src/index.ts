/**
 * AgentGuard Hook 插件（CodeArts / OpenCode Plugin 格式）。
 *
 * 官方 Hook 要点：导出 `async ({...}) => ({ "事件名": async (input, output) => {...} })`；
 * 加载于 `./.codeartsdoer/plugin`，依赖 `./.codeartsdoer/package.json`；不支持热加载，改后重启 IDE。
 *
 * 2026-12-04 修正（接通 CodeArts 真实执行链路）：
 *  - 受支持的文件读/写操作（read/write）纳入执行前拦截，await permit 带 operation。
 *  - 命令类工具继续走 L4 危险检测路径（无 operation）；glob/list 等仅观测不拦截。
 *  - 首个文件操作前通过 REST 绑定任务；ask 创建待审批申请，由操作者确认后重试。
 *  - permit 超时兜底 fail-closed（Hub 不可达/超时默认阻断）。
 */
import { createHash } from 'node:crypto';
import { HubClient, type HubEvent } from './hub_client.js';
import { RestClient } from './rest_client.js';
import { loadBuildVersion, loadRuntimeConfig } from './runtime_config.js';
import {
  E_EMPTY_PATH,
  extractFilePath,
  isCommandTool,
  shouldRequestPermit,
  resolveOperation,
} from './path_args.js';
import { MessageDeduper, identityOf } from './message_identity.js';
import { authorizeFileCall, finishFileCall } from './tool_call_once.js';
import { HttpPollingApprovalPort, type ApprovalRequest } from './approval.js';
import { collectQuickSummary } from './sidebar.js';
import { analyzeCommandRisk, RISK_TOKENS_VERSION } from './command_risk.js';
import { showDesktopNotice } from './desktop_notice.js';

// 命令风险词表已抽到 ./command_risk.js（与服务端 spec 10.4.1 三类词表口径对齐，B17g）。

// F-007：客户端消息去重（有界 LRU）。chat.message 与 transform 共用，
// 避免 transform 每轮把整段历史重复上报。
const messageDeduper = new MessageDeduper(1024);
const BUILD_VERSION = loadBuildVersion();

/** 从工具参数里尽力取"文件路径"（统一委托给纯函数，保证各钩子口径一致）。 */
function extractPath(args: any): string {
  return extractFilePath(args);
}

/** 只在命令类工具上、按“命令位”分词判风险，并给出 parsed / soft / 本地三态结论（三端统一口径）。 */
function detectRisk(tool: string, args: any): {
  destructive: boolean; riskTokens: string[]; softRiskTokens: string[]; parsed: boolean;
  localDecision: 'allow' | 'ask' | 'deny'; basis: string;
} {
  if (!isCommandTool(tool)) {
    return { destructive: false, riskTokens: [], softRiskTokens: [], parsed: false, localDecision: 'allow', basis: '' };
  }
  return analyzeCommandRisk(args);
}


export const AgentGuardPlugin = async (ctx: { worktree?: string; directory?: string } = {}) => {
  const config = loadRuntimeConfig(ctx);
  const { sessionId, taskId } = config;
  const permitScope = createHash('sha256').update(JSON.stringify([
    config.baseUrl, config.wsUrl, config.workspaceRoot, sessionId, taskId,
  ])).digest('hex');
  const context = { client_os: config.clientOs, workspace_root: config.workspaceRoot, host: config.host };
  const bindingContext = { ...context, ...(config.conversationTitle ? { conversation_title: config.conversationTitle } : {}) };
  const h = new HubClient({ url: config.wsUrl, agent: 'codearts', sessionId,
    pluginVersion: BUILD_VERSION, context });
  const rest = new RestClient({ baseUrl: config.baseUrl, token: config.token });
  h.connect();

  function mkEvent(type: HubEvent['type'], payload: Record<string, unknown>): HubEvent {
    return { session_id: sessionId, agent: 'codearts', type, timestamp: Date.now() / 1000, payload };
  }

  let binding: Promise<void> | undefined;
  let summaryShown = false;
  function ensureBound(): Promise<void> {
    if (!taskId) throw new Error('AgentGuard 未配置任务，请设置 taskId 或 AGENTGUARD_TASK');
    binding ??= rest.bindSession(sessionId, taskId, bindingContext).then(() => undefined).catch((error) => {
      binding = undefined;
      throw error;
    });
    return binding;
  }

  // B04b：绑定自愈——Hub 后启动或断线重连后，hello_ack 会再次触发 ready。
  // 此时清空本地绑定缓存并重新 POST /bind，避免会话“永久未绑定”。
  // 未配置 taskId 时只打印引导，不影响其它 hooks 正常工作。
  h.onReady(() => {
    binding = undefined;
    if (!taskId) {
      console.info('[AgentGuard] 已连接 Hub，但未配置 taskId，跳过自动绑定；请设置 AGENTGUARD_TASK 或 .agentguard.json 的 taskId。');
      return;
    }
    void ensureBound().then(async () => {
      if (summaryShown) return;
      summaryShown = true;
      const url = webConsoleUrl();
      const summary = await collectQuickSummary({
        health: () => rest.health(),
        countPendingApprovals: () => rest.countPending('/approvals/pending', sessionId),
        countDenied: () => rest.countPending('/denied', sessionId),
      });
      showDesktopNotice('AgentGuard 控制台', summary, `${url}#/approvals`, 60000);
    }).catch((error) => {
      console.warn('[AgentGuard] 无法初始化快捷入口：', String(error));
    });
  });

  /** Web 控制台地址（B08 引导跳转 / B09 打开 Web 共用）。 */
  function webConsoleUrl(): string {
    return `${config.baseUrl}/ui/`;
  }

  /** 计算审批等待上限：优先用后端给的 expires_at（秒/毫秒时间戳），否则默认 120s，并封顶 120s。 */
  function approvalWaitMs(expiresAt?: number): number {
    const cap = 120000;
    if (!expiresAt) return cap;
    const remain = expiresAt > 1e12 ? expiresAt - Date.now() : expiresAt * 1000 - Date.now();
    return Math.max(1, Math.min(cap, Math.floor(remain)));
  }

  /**
   * B08：ask 时等待审批结论（不再“立即抛错”）。
   *  - 只等待/读取结论，绝不自行 decide（exec 身份不可自批，批准必须由 admin 在 Web/弹窗完成）。
   *  - confirm → 返回，由调用方重放 permit；reject/cancel/timeout → 抛可读错误（超时默认不放行）。
   *  - 无 approval_id 时，兜底从 GET /approvals/pending 匹配本会话的 Waiting 记录。
   */
  async function awaitApproval(req: ApprovalRequest, expiresAt?: number): Promise<void> {
    let approvalId = req.approvalId;
    if (!approvalId) {
      try {
        const pending = await rest.listPendingApprovals({ sessionId });
        const match = pending.items.find((it) => {
          const state = String(it.state ?? '').toLowerCase();
          return state.includes('wait') && (!req.tool || it.tool === req.tool);
        });
        if (match) approvalId = String(match.approval_id);
      } catch (error) {
        console.warn('[AgentGuard] 查询待审批列表失败：', String(error));
      }
    }
    // 兜底（向后兼容）：Hub 未提供审批状态机记录（无 approval_id 且 pending 无匹配）时，
    // 回退旧闭环——生成授权记录并提示“去管理终端审批后重试”，保证 B05 未就绪时仍可用。
    if (!approvalId) {
      if (!req.path || !req.operation) {
        throw new Error(`AgentGuard 需人工确认：${req.reason}`);
      }
      const authId = await rest.createAuthorization(taskId, {
        path: req.path, sessionId, operation: req.operation, reason: req.reason, ...context,
      });
      throw new Error(`AgentGuard 等待用户审批。任务 ${taskId}，会话 ${sessionId}，申请 #${authId}。请在管理终端审批后重试。`);
    }
    const timeoutMs = approvalWaitMs(expiresAt);
    const url = `${webConsoleUrl()}#/approvals/${encodeURIComponent(approvalId)}`;
    const operation = req.operation === 'write' ? '写入' : req.operation === 'read' ? '读取' : '执行';
    const closeNotice = showDesktopNotice(`AgentGuard 待审批 #${approvalId}`,
      `会话 ID：${sessionId}\n操作：${operation}（${req.tool}）\n目标：${req.path ?? '见审批详情'}\n\n` +
      `请在 Web 控制台处理。剩余约 ${Math.ceil(timeoutMs / 1000)} 秒。`, url, timeoutMs);
    const port = new HttpPollingApprovalPort(rest, {
      intervalMs: 1500,
      timeoutMs,
      log: (m) => console.warn('[AgentGuard]', m),
    });
    const decision = await port.request({ ...req, approvalId, sessionID: sessionId }).finally(closeNotice);
    if (decision === 'confirm') return;
    if (decision === 'reject') throw new Error(`AgentGuard 审批被拒绝：${req.reason || '管理员拒绝'}`);
    if (decision === 'cancel') throw new Error('AgentGuard 审批已被取消');
    throw new Error('AgentGuard 审批超时未获批准（E_APPROVAL_TIMEOUT，默认不放行）');
  }

  /**
   * AC11：命令类「离线兜底」（Hub 不可达时）。用本地三态决策，绝不在可疑时静默放行：
   *  - 只读安全命令（allow）→ 放行；
   *  - 高危命令（deny）→ 拒绝；
   *  - 可疑 / 未知（ask）→ CodeArts 离线无审批通道，**保守拒绝**（fail-closed）。
   * 文件类不走此逻辑，仍按 Hub 拒绝 fail-closed。事件带 offline_fallback 标识。
   */
  function handleOfflineCommand(tool: string, risk: { localDecision: 'allow' | 'ask' | 'deny'; basis: string }, input: any): void {
    try {
      h.event(mkEvent('approval_decided', {
        tool, ...context,
        ...(typeof input?.callID === 'string' ? { call_id: input.callID } : {}),
        by: 'offline_fallback', offline_fallback: true,
        offline_decision: risk.localDecision, offline_basis: risk.basis,
      }));
    } catch { /* 离线时事件可能发不出，忽略 */ }
    if (risk.localDecision === 'allow') return; // 放行只读安全命令
    if (risk.localDecision === 'deny') {
      throw new Error(`AgentGuard 离线兜底：命令命中高危规则已拒绝（offline_fallback: ${risk.basis}）`);
    }
    throw new Error(`AgentGuard 离线兜底：可疑命令需人工确认，当前离线无审批通道已保守拒绝（offline_fallback: ${risk.basis}）`);
  }

  console.info(`[AgentGuard] build=${BUILD_VERSION} session=${sessionId} task=${taskId || '(未配置)'}`);
  return {
    'tool.execute.before': async (input: any, output: any) => {
      const rawTool = input?.tool;
      const tool: string = typeof rawTool === 'string'
        ? rawTool
        : (rawTool?.name ?? rawTool?.id ?? 'unknown');
      const args = output?.args ?? input?.args;
      const path = extractPath(args);
      const risk = detectRisk(tool, args);

      const op = resolveOperation(tool);

      // 受支持的读/写文件操作：await permit 带 operation（无损暂停点）
      if (op !== null) {
        // F-018：受支持文件工具缺路径 → 上报 path_missing 并拒绝，不发送空路径 permit。
        if (!shouldRequestPermit(tool, path)) {
          h.event(mkEvent('tool_pre_execute',
            { tool, path: '', path_missing: true, operation: op }));
          throw new Error(`AgentGuard 熔断：${E_EMPTY_PATH}，无法确定文件路径`);
        }
        return authorizeFileCall(permitScope, input, tool, args, async () => {
          await ensureBound();
          // Hub audits this permit; a separate pre-execution event would repeat the denial.
          const callId = typeof input?.callID === 'string' ? input.callID : undefined;
          const perm = await h.permit({ tool, path, callId, operation: op, timeoutMs: 8000 });
          if (perm.decision === 'ask') {
            // B08：等待 Web/弹窗审批；批准后重放 permit 继续执行。
            await awaitApproval({ tool, path, operation: op, reason: perm.reason,
              approvalId: perm.approvalId }, perm.expiresAt);
            const retry = await h.permit({ tool, path, callId, operation: op, timeoutMs: 8000 });
            if (retry.decision !== 'allow') throw new Error(`AgentGuard 熔断：${retry.reason}`);
            return;
          }
          if (perm.decision !== 'allow') throw new Error(`AgentGuard 熔断：${perm.reason}`);
        });
      }

      h.event(mkEvent('tool_pre_execute',
        { tool, path, destructive: risk.destructive, risk_tokens: risk.riskTokens,
          parsed: risk.parsed, risk_tokens_version: RISK_TOKENS_VERSION }));
      // 命令类工具：三态裁决（deny/ask/allow）。B17g 契约桩：补齐上报字段（只报特征、不报原文）。
      if (isCommandTool(tool)) {
        const callId = typeof input?.callID === 'string' ? input.callID : undefined;
        const cmdReq = {
          tool, path, destructive: risk.destructive, riskTokens: risk.riskTokens,
          softRiskTokens: risk.softRiskTokens,
          commandGuard: true, inGuardList: true, riskTokensVersion: RISK_TOKENS_VERSION,
          parsed: risk.parsed, callId, timeoutMs: 8000,
        };
        const perm = await h.permit(cmdReq);
        if (perm.offline) {
          // AC11：Hub 不可达 → 命令类本地三态兜底（文件类不走此分支，仍 fail-closed）。
          handleOfflineCommand(tool, risk, input);
          return;
        }
        if (perm.decision === 'ask') {
          // B17g/B08：命令类 ask 等待审批（桌面通知/Web），批准后带 call_id 重放。
          await awaitApproval({ tool, reason: perm.reason, approvalId: perm.approvalId }, perm.expiresAt);
          const retry = await h.permit(cmdReq);
          if (retry.decision !== 'allow') throw new Error(`AgentGuard 熔断：${retry.reason}`);
          return;
        }
        if (perm.decision !== 'allow') {
          throw new Error(`AgentGuard 熔断：${perm.reason}`);
        }
      }
      // 其余（glob/list 等观测类工具）：仅观测，不拦截
    },

    'permission.ask': async (input: any, output: any) => {
      const rawTool = input?.tool;
      const tool: string = typeof rawTool === 'string' ? rawTool : (rawTool?.name ?? 'permission');
      // 文件许可统一在 tool.execute.before 裁决，避免宿主两个钩子各消费一次授权。
      if (!isCommandTool(tool)) return;
      const perm = await h.permit({ tool, timeoutMs: 8000 });
      output.status = perm.decision === 'allow' ? 'allow' : perm.decision === 'ask' ? 'ask' : 'deny';
    },

    'tool.execute.after': async (input: any, output: any) => {
      const rawTool = input?.tool;
      const tool = typeof rawTool === 'string' ? rawTool : (rawTool?.name ?? rawTool?.id ?? 'unknown');
      finishFileCall(permitScope, input, tool);
      h.event(mkEvent('tool_result', { tool, ok: true,
        ...(typeof input?.callID === 'string' ? { call_id: input.callID } : {}) }));
    },

    'chat.message': async (input: any, output: any) => {
      const m = output?.message ?? {};
      const parts: any[] = m?.parts ?? [];
      const content = typeof m.content === 'string'
        ? m.content
        : parts.map((p) => (p?.text ?? '')).join('');
      if (!content) return;
      const timestamp = typeof m.timestamp === 'number'
        ? m.timestamp
        : Date.now() / 1000;
      const id = identityOf(
        { id: m.id, role: m.role, content, timestamp }, timestamp);
      if (!messageDeduper.shouldSend(id)) return;
      h.event(mkEvent('message_added', {
        message: { role: m.role ?? 'user', content, timestamp },
        message_id: id,
      }));
    },

    'experimental.chat.messages.transform': async (input: any, output: any) => {
      const msgs: any[] = output?.messages ?? [];
      for (const item of msgs) {
        const info = item?.info ?? {};
        const parts: any[] = item?.parts ?? [];
        const content = parts.map((p) => (p?.text ?? '')).join('');
        if (!content) continue;
        const timestamp = typeof info?.timestamp === 'number'
          ? info.timestamp
          : (typeof item?.timestamp === 'number'
            ? item.timestamp
            : Date.now() / 1000);
        const id = identityOf({
          id: info?.id ?? item?.id,
          role: info?.role,
          content,
          timestamp,
        }, timestamp);
        // 只发没见过的消息；已发过的历史不重复追加。
        if (!messageDeduper.shouldSend(id)) continue;
        h.event(mkEvent('message_added', {
          message: { role: info?.role ?? 'assistant', content, timestamp },
          message_id: id,
        }));
      }
    },
  };
};
