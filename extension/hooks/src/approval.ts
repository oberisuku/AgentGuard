/**
 * 审批端口接口（F-014 / T-214）。
 *
 * CodeArts 当前由 Hub 保存申请，操作者通过独立 CLI 处理。
 * 此接口保留给 D-2 后续决定的宿主原生审批适配：
 * - 接口把「询问」与「等待」解耦，后续可接 IDE 弹窗、HTTP answerer 或 TTY；
 * - 审计字段来源固定为：approval_asked / approval_decided / operator / approval_reason。
 */

export type ApprovalDecision = 'confirm' | 'reject' | 'cancel' | 'timeout';

export interface ApprovalRequest {
  tool: string;
  path?: string;
  operation?: 'read' | 'write';
  reason: string;
  sessionID?: string;
  /** B08：Hub 返回的审批记录 id；有它才能轮询 GET /approvals/{id}。 */
  approvalId?: string;
}

export interface ApprovalPort {
  /** 端口类型标识（tty / gui / http），用于审计与能力协商。 */
  readonly kind: string;
  /** 发起一次审批请求；实现方负责超时/取消语义。 */
  request(req: ApprovalRequest): Promise<ApprovalDecision>;
}
/** 轮询审批端口依赖的最小只读接口（由 RestClient 提供 GET /approvals/{id}）。 */
export interface ApprovalReader {
  getApproval(approvalId: string): Promise<Record<string, unknown>>;
}

export interface PollingOptions {
  /** 轮询间隔（默认 1500ms）。 */
  intervalMs?: number;
  /** 等待上限（默认 120000ms）。 */
  timeoutMs?: number;
  /** 日志回调（默认静默）。 */
  log?: (msg: string) => void;
}

const sleep = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));

/**
 * B08：基于 HTTP 轮询的审批端口（CodeArts 载体无原生弹窗时使用）。
 *
 * 职责边界（与 tasks.md B08 安全约束一致）：
 *  - 插件只**等待/读取**审批结论，绝不自行 decide；批准必须由 admin 在 Web/弹窗完成（exec 身份无法自批）。
 *  - 把 Hub 的审批五态映射为本地决策：Approved→confirm、Rejected→reject、Cancelled→cancel、Expired/timeout→timeout。
 *  - 无 approval_id 或无终态时按超时收口（不放行），由上层抛 E_APPROVAL_TIMEOUT，不静默当拒绝以外的放行。
 */
export class HttpPollingApprovalPort implements ApprovalPort {
  readonly kind = 'http-polling';

  constructor(private reader: ApprovalReader, private opts: PollingOptions = {}) {}

  async request(req: ApprovalRequest): Promise<ApprovalDecision> {
    if (!req.approvalId) return 'timeout'; // 无审批记录可轮询 → 交给上层按超时收口
    const interval = this.opts.intervalMs ?? 1500;
    const timeout = this.opts.timeoutMs ?? 120000;
    const start = Date.now();
    while (Date.now() - start < timeout) {
      await sleep(interval);
      try {
        const view = await this.reader.getApproval(req.approvalId);
        const state = String(view.state ?? '').toLowerCase();
        if (state.includes('approve') || state === 'confirmed') return 'confirm';
        if (state.includes('reject')) return 'reject';
        if (state.includes('cancel')) return 'cancel';
        if (state.includes('expire') || state.includes('timeout')) return 'timeout';
        // Waiting / 其他中间态：继续轮询
      } catch (error) {
        const status = (error as { status?: number }).status;
        if (status === 410) return 'timeout'; // 审批已过期收口
        this.opts.log?.(`轮询审批失败，稍后重试：${String(error)}`);
      }
    }
    return 'timeout';
  }
}
