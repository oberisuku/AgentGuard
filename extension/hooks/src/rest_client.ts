interface PathContext {
  client_os: 'windows' | 'posix';
  workspace_root: string;
  host: string;
}

/** 审批记录（B05）在客户端的只读视图（契约见 design §2.2.2 ②）。 */
export interface ApprovalView {
  approval_id: string | number;
  session_id?: string;
  task_id?: string;
  agent?: string;
  tool?: string;
  operation?: 'read' | 'write' | string;
  target?: string;
  reason?: string;
  state?: string; // Waiting | Approved | Rejected | Cancelled | Expired
  created_at?: number;
  expires_at?: number;
  scope?: string;
}

export class RestClient {
  constructor(private opts: { baseUrl: string; token: string }) {}

  private async post(path: string, body: object): Promise<Record<string, unknown>> {
    const response = await fetch(this.opts.baseUrl + path, {
      method: 'POST',
      redirect: 'error',
      headers: { 'Content-Type': 'application/json', 'X-AgentGuard-Token': this.opts.token },
      body: JSON.stringify(body),
      signal: AbortSignal.timeout(8000),
    });
    if (!response.ok) throw new Error(`AgentGuard ${path} 返回 HTTP ${response.status}`);
    return await response.json() as Record<string, unknown>;
  }

  async getCommandVocabulary() {
    return await this.getJson('/policy/command-guard');
  }

  async bindSession(sessionId: string, taskId: string, context: PathContext): Promise<void> {
    const result = await this.post(`/sessions/${encodeURIComponent(sessionId)}/bind`, {
      task_id: taskId, ...context,
    });
    if (result.ok !== true) throw new Error(`AgentGuard 会话绑定失败（task=${taskId}）`);
  }

  async registerWorkspace(sessionId: string, context: PathContext & { runtime_id: string }): Promise<string> {
    const result = await this.post('/space/workspaces/register', { session_id: sessionId, ...context });
    if (result.state === 'ready' && typeof result.task_id === 'string') return result.task_id;
    throw new Error('AgentGuard 工作区等待确认，请到网页控制台的「待处理」批准工作区。');
  }

  async createAuthorization(taskId: string, req: PathContext & {
    path: string; sessionId: string; operation: 'read' | 'write'; reason: string;
  }): Promise<number> {
    const { sessionId, ...fields } = req;
    const result = await this.post(`/tasks/${encodeURIComponent(taskId)}/authorize`, {
      ...fields, session_id: sessionId, source: 'agent_suggestion',
    });
    if (typeof result.auth_id !== 'number') throw new Error('AgentGuard 授权响应缺少 auth_id');
    return result.auth_id;
  }

  /** 通用 GET（带 token，8s 超时）。B08/B09 只读查询用。 */
  private async getJson(path: string, query?: Record<string, string>): Promise<Record<string, unknown>> {
    let url = this.opts.baseUrl + path;
    if (query && Object.keys(query).length > 0) {
      const qs = new URLSearchParams(query).toString();
      url += (url.includes('?') ? '&' : '?') + qs;
    }
    const response = await fetch(url, {
      method: 'GET',
      redirect: 'error',
      headers: { 'X-AgentGuard-Token': this.opts.token },
      signal: AbortSignal.timeout(8000),
    });
    if (!response.ok) {
      const err = new Error(`AgentGuard ${path} 返回 HTTP ${response.status}`) as Error & { status?: number };
      err.status = response.status;
      throw err;
    }
    return await response.json() as Record<string, unknown>;
  }

  /** B08：读取单个审批记录（GET /approvals/{id}）。 */
  async getApproval(approvalId: string): Promise<Record<string, unknown>> {
    return await this.getJson(`/approvals/${encodeURIComponent(approvalId)}`);
  }

  /** B08：列出未处理审批（GET /approvals/pending），用于无 approval_id 时兜底匹配。 */
  async listPendingApprovals(params: { sessionId?: string } = {}): Promise<{ items: ApprovalView[] }> {
    const query: Record<string, string> = {};
    if (params.sessionId) query.session_id = params.sessionId;
    const body = await this.getJson('/approvals/pending', query);
    const items = Array.isArray(body.items) ? body.items as ApprovalView[] : [];
    return { items };
  }

  async countPending(path: '/approvals/pending' | '/denied', sessionId: string): Promise<number> {
    const query: Record<string, string> = { session_id: sessionId, limit: '100' };
    if (path === '/denied') query.status = 'pending';
    let total = 0;
    for (;;) {
      const page = await this.getJson(path, query);
      if (!Array.isArray(page.items)) throw new Error('AgentGuard 查询响应缺少 items');
      total += page.items.length;
      if (page.next_cursor == null) return total;
      const next = String(page.next_cursor);
      if (query.cursor && Number(next) >= Number(query.cursor)) throw new Error('AgentGuard 分页游标无效');
      query.cursor = next;
    }
  }

  /** B09：健康探测（GET /health），判断 Web/Hub 是否已启动。 */
  async health(): Promise<boolean> {
    try {
      const body = await this.getJson('/health');
      return body.ok === true || body.status === 'ok';
    } catch {
      return false;
    }
  }

  /** T22：写前上传文件内容快照（服务端在 ECS、宿主在本机，跨机必须由插件上传）。 */
  async uploadWriteSnapshot(sessionId: string, snapshot: Record<string, unknown>): Promise<void> {
    await this.post(`/sessions/${encodeURIComponent(sessionId)}/write-snapshot`, snapshot);
  }

  /** T15：从 /verify 读取当前会话已接纳的消息序号，供插件重启后 best-effort 续接序号。 */
  async getMessageSeq(sessionId: string): Promise<number | undefined> {
    try {
      const body = await this.getJson(`/verify/${encodeURIComponent(sessionId)}`);
      return typeof body.message_seq === 'number' ? body.message_seq : undefined;
    } catch {
      return undefined;
    }
  }

  /** T23：统计未处置的语义告警数量（侧边栏角标用）。 */
  async countSemanticAlerts(): Promise<number> {
    const body = await this.getJson('/alerts', { status: 'unhandled', limit: '100' });
    return Array.isArray(body.items) ? body.items.length : 0;
  }

  /** T22：统计当前会话可回滚候选数量（侧边栏角标用）。 */
  async countRollbackCandidates(sessionId: string): Promise<number> {
    const body = await this.getJson(`/sessions/${encodeURIComponent(sessionId)}/rollback-candidates`);
    const items = Array.isArray(body.items) ? body.items as Array<Record<string, unknown>> : [];
    return items.filter(item => item && item.rollbackable === true).length;
  }
}
