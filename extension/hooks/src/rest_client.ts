/**
 * AgentGuard REST 客户端（CodeArts Hook 侧）。
 *
 * 用于「有状态动作」：会话绑定 / 追加授权 / 授权确认，统一注入 `X-AgentGuard-Token`。
 * 与 `hub_client.ts`（WS，观测 + 许可）互补：WS 负责无损暂停点，REST 负责状态写入。
 *
 * 对应服务端端点（server/app/main.py）：
 *  - POST /sessions/{id}/bind
 *  - POST /tasks/{tid}/authorize
 *  - POST /tasks/{tid}/authorizations/{aid}/confirm
 */

export interface RestClientOptions {
  /** REST 基地址，形如 http://127.0.0.1:8080（不含尾斜杠） */
  baseUrl: string;
  token: string;
}

export interface AuthorizationRequest {
  path: string;
  sessionId?: string;
  operation?: string;
  source?: 'user' | 'agent_suggestion';
  reason?: string;
}

/** 由 AGENTGUARD_URL（http://…）派生 REST 基地址，与 WS 地址共用同一 Hub 基地址。 */
export function restBaseUrl(): string {
  const base = process.env.AGENTGUARD_URL ?? 'http://127.0.0.1:8080';
  return base.replace(/\/$/, '');
}

/** 由 AGENTGUARD_TOKEN 派生鉴权令牌，与服务端 settings.auth_token 对齐。 */
export function restToken(): string {
  return process.env.AGENTGUARD_TOKEN ?? 'dev-token-change-me';
}

export class RestClient {
  constructor(private opts: RestClientOptions) {}

  private get base(): string {
    return this.opts.baseUrl.replace(/\/$/, '');
  }

  private headers(): Record<string, string> {
    return {
      'Content-Type': 'application/json',
      'X-AgentGuard-Token': this.opts.token,
    };
  }

  /**
   * 绑定会话到任务。失败（401/404）不抛致命错误，返回 {ok:false} 并记录日志，
   * 会话保持未绑定（spec 5.1.3-1）。
   */
  async bindSession(sessionId: string, taskId: string): Promise<{ ok: boolean }> {
    try {
      const resp = await fetch(`${this.base}/sessions/${encodeURIComponent(sessionId)}/bind`, {
        method: 'POST',
        headers: this.headers(),
        body: JSON.stringify({ task_id: taskId }),
      });
      if (!resp.ok) {
        console.warn(`[AgentGuard] bindSession ${resp.status}（task_id=${taskId}）`);
        return { ok: false };
      }
      const body = (await resp.json()) as { ok?: boolean };
      return { ok: body.ok === true };
    } catch (e) {
      console.warn(`[AgentGuard] bindSession 异常（未绑定，不阻断）:`, e);
      return { ok: false };
    }
  }

  /**
   * 追加授权，返回服务端生成的 auth_id（依赖 authorize 路由返回 auth_id）。
   * `source` 固定 `agent_suggestion`（入库 confirmed=0，未确认不生效）。
   * 失败（404/422/401）向上抛错，供 ask 编排阻断原操作。
   */
  async createAuthorization(
    taskId: string,
    req: AuthorizationRequest,
  ): Promise<number> {
    const body: Record<string, unknown> = {
      path: req.path,
      source: req.source ?? 'agent_suggestion',
    };
    if (req.sessionId !== undefined) body.session_id = req.sessionId;
    if (req.operation !== undefined) body.operation = req.operation;
    if (req.reason !== undefined) body.reason = req.reason;

    const resp = await fetch(`${this.base}/tasks/${encodeURIComponent(taskId)}/authorize`, {
      method: 'POST',
      headers: this.headers(),
      body: JSON.stringify(body),
    });
    if (!resp.ok) {
      throw new Error(`[AgentGuard] createAuthorization ${resp.status}（task_id=${taskId}）`);
    }
    const out = (await resp.json()) as { auth_id?: number };
    if (typeof out.auth_id !== 'number') {
      throw new Error('[AgentGuard] createAuthorization 响应缺少 auth_id');
    }
    return out.auth_id;
  }

  /**
   * 人工确认/拒绝授权。`action === 'confirm'` 时 `confirmedBy` 必填非空；
   * `reject` 时可为空。失败（404/422/401）向上抛错。
   */
  async confirmAuthorization(
    taskId: string,
    authId: number,
    action: 'confirm' | 'reject',
    confirmedBy: string,
  ): Promise<{ ok: boolean }> {
    const body: Record<string, unknown> = { action };
    if (action === 'confirm') {
      if (!confirmedBy) {
        throw new Error('[AgentGuard] confirm 时 confirmedBy 必填');
      }
      body.confirmed_by = confirmedBy;
    }
    const resp = await fetch(
      `${this.base}/tasks/${encodeURIComponent(taskId)}/authorizations/${authId}/confirm`,
      { method: 'POST', headers: this.headers(), body: JSON.stringify(body) },
    );
    if (!resp.ok) {
      throw new Error(`[AgentGuard] confirmAuthorization ${resp.status}（auth_id=${authId}）`);
    }
    return (await resp.json()) as { ok: boolean };
  }
}