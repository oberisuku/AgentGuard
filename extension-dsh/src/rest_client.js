/**
 * AgentGuard REST 客户端（DSH 插件侧）。
 *
 * 用于「有状态动作」：会话绑定 / 追加授权 / 授权确认，统一注入 `X-AgentGuard-Token`。
 * 与 `hub_client.js`（WS，观测 + 许可）互补：WS 负责无损暂停点，REST 负责状态写入。
 *
 * 对应服务端端点（server/app/main.py）：
 *  - POST /sessions/{id}/bind
 *  - POST /tasks/{tid}/authorize
 *  - POST /tasks/{tid}/authorizations/{aid}/confirm
 *  - GET  /approvals/{id}、GET /approvals/pending（B05）
 *  - GET  /policy/command-guard（B17a/B17f：命令分级策略，未交付时 404 → 本地兜底）
 *
 * D-13 修复（真机 e2e 发现）：
 *   1. REST 基地址统一 `http://127.0.0.1:8080`，**禁止 localhost**
 *      （Windows 上 localhost 可能先解析到 `::1`，而 uvicorn 只监听 `127.0.0.1` → fetch failed）；
 *   2. 确认失败（网络/超时/非 2xx）**不再向上抛裸异常**，而是返回结构化
 *      `{ok:false, error_code:'E_CONFIRM_FAILED', reason}`，交由拦截层按"拒绝"处理。
 */

/** 默认 REST 基地址（D-13：统一 127.0.0.1，不用 localhost）。 */
export const DEFAULT_REST_BASE = 'http://127.0.0.1:8080';

/** 确认失败的标准错误码（D-13）。 */
export const E_CONFIRM_FAILED = 'E_CONFIRM_FAILED';

/**
 * 归一化 REST 基地址：`localhost` → `127.0.0.1`、去掉尾部 `/` 与默认端口。
 *
 * @param {string} raw
 * @returns {string} 形如 `http://127.0.0.1:8080`
 */
export function normalizeRestBase(raw) {
  const text = String(raw ?? '').trim();
  if (!text) return DEFAULT_REST_BASE;
  try {
    const parsed = new URL(text);
    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return DEFAULT_REST_BASE;
    const hostname = parsed.hostname === 'localhost' ? '127.0.0.1' : parsed.hostname;
    const defaultPort = parsed.protocol === 'https:' ? '443' : '80';
    const port = parsed.port && parsed.port !== defaultPort ? `:${parsed.port}` : '';
    return `${parsed.protocol}//${hostname}${port}`;
  } catch {
    // 非法 URL：退回默认地址，避免把错地址传下去
    return DEFAULT_REST_BASE;
  }
}

/**
 * 由 WS 地址派生 REST 基地址（`ws://host:port/ws/agent` → `http://host:port`）。
 * @param {string} hubUrl
 * @returns {string}
 */
export function restBaseUrlFromWs(hubUrl) {
  const u = String(hubUrl ?? '').replace(/^ws/i, 'http');
  return normalizeRestBase(u);
}

export class RestClient {
  /**
   * @param {object} opts
   * @param {string} opts.baseUrl  REST 基地址，形如 http://127.0.0.1:8080
   * @param {string} opts.token    鉴权令牌
   */
  constructor(opts) {
    this.baseUrl = normalizeRestBase(opts?.baseUrl);
    this.token = String(opts?.token ?? '');
  }

  _headers() {
    return {
      'Content-Type': 'application/json',
      'X-AgentGuard-Token': this.token,
    };
  }

  async collaborationMarker(sessionId, runtimeId) {
    const response = await fetch(this.baseUrl + '/collaboration/checkpoint', {
      method: 'POST', headers: this._headers(), redirect: 'error',
      signal: AbortSignal.timeout(1800),
      body: JSON.stringify({ session_id: sessionId, runtime_id: runtimeId }),
    });
    return response.ok ? (await response.json()).marker : null;
  }

  /**
   * 绑定会话到任务。失败（401/404）不抛致命错误，返回 {ok:false} 并记录日志，
   * 会话保持未绑定（spec 5.1.3-1）。
   *
   * D-01：绑定请求同时携带 `client_os` / `workspace_root` / `host`——服务端据此
   * 为**该会话**解析路径上下文（绑定优先级高于任务），后续 permit 才能正确裁决。
   *
   * @param {string} sessionId
   * @param {string} taskId
   * @param {{clientOs?: string, workspaceRoot?: string, host?: string}} [extra]
   */
  async bindSession(sessionId, taskId, extra = {}) {
    try {
      const body = {
        task_id: taskId,
        ...(extra.runtimeId ? { runtime_id: extra.runtimeId } : {}),
        ...(extra.clientOs ? { client_os: extra.clientOs } : {}),
        ...(extra.workspaceRoot ? { workspace_root: extra.workspaceRoot } : {}),
        ...(extra.host ? { host: extra.host } : {}),
        ...(extra.conversationTitle ? { conversation_title: extra.conversationTitle } : {}),
      };
      const resp = await fetch(
        `${this.baseUrl}/sessions/${encodeURIComponent(sessionId)}/bind`,
        { method: 'POST', headers: this._headers(), body: JSON.stringify(body) },
      );
      if (!resp.ok) {
        console.warn(`[AgentGuard] bindSession ${resp.status}（task_id=${taskId}）`);
        return { ok: false, status: resp.status };
      }
      const out = await resp.json();
      return { ok: out?.ok === true };
    } catch (err) {
      console.warn('[AgentGuard] bindSession 异常（未绑定，不阻断）:', err);
      return { ok: false, error: String(err) };
    }
  }

  async registerWorkspace(sessionId, extra) {
    const response = await fetch(`${this.baseUrl}/space/workspaces/register`, {
      method: 'POST', headers: this._headers(), signal: AbortSignal.timeout(8000),
      body: JSON.stringify({
        session_id: sessionId, runtime_id: extra.runtimeId, client_os: extra.clientOs,
        workspace_root: extra.workspaceRoot, host: extra.host, conversation_title: extra.conversationTitle,
      }),
    });
    if (!response.ok) return { ok: false, status: response.status };
    const data = await response.json();
    return { ok: data.state === 'ready', taskId: data.task_id };
  }

  /**
   * 追加授权，返回服务端生成的 auth_id。
   * `source` 固定 `agent_suggestion`（入库 confirmed=0，未确认不生效）。
   * 失败（404/422/401）向上抛错，供 ask 编排阻断原操作。
   */
  async createAuthorization(taskId, { path, sessionId, operation, source, reason }) {
    const body = {
      path,
      source: source ?? 'agent_suggestion',
      ...(sessionId !== undefined ? { session_id: sessionId } : {}),
      ...(operation !== undefined ? { operation } : {}),
      ...(reason !== undefined ? { reason } : {}),
    };
    const resp = await fetch(
      `${this.baseUrl}/tasks/${encodeURIComponent(taskId)}/authorize`,
      { method: 'POST', headers: this._headers(), body: JSON.stringify(body) },
    );
    if (!resp.ok) {
      throw new Error(`[AgentGuard] createAuthorization ${resp.status}（task_id=${taskId}）`);
    }
    const out = await resp.json();
    if (typeof out?.auth_id !== 'number') {
      throw new Error('[AgentGuard] createAuthorization 响应缺少 auth_id');
    }
    return out.auth_id;
  }

  /**
   * 读取一条授权行的状态（B07 的"远程轮询"来源之一，**不依赖 B05**）。
   *
   * 为什么用授权行而不是审批行：插件在 `ask` 时会先 `POST /authorize` 拿到精确的
   * `auth_id`，按 id 轮询不存在"同会话多个待审批串配"的风险；而管理端（CLI 或 Web
   * `#/approvals`）确认后都会把 `task_authorizations.confirmed` 置 1，语义一致。
   *
   * 该端点是 admin 角色（`main.py` 的 `get_authorization`）：
   *   - single 模式：同一 token 兼具 admin+exec，可用；
   *   - split 模式：exec token 会 403 → 返回 `{ok:false,error_code:'E_AUTH_FORBIDDEN'}`，
   *     由调用方放弃这条来源（改由宿主审批/B05 审批轮询）。
   *
   * @param {string} taskId
   * @param {number|string} authId
   * @returns {Promise<{ok:true, found:boolean, confirmed?:boolean, consumed?:boolean, auth?:object}
   *   | {ok:false, error_code:string, reason?:string, status?:number}>}
   */
  async getAuthorizationState(taskId, authId) {
    try {
      const resp = await fetch(
        `${this.baseUrl}/tasks/${encodeURIComponent(taskId)}/authorizations/${encodeURIComponent(String(authId))}`,
        { method: 'GET', headers: this._headers() },
      );
      if (resp.status === 404) return { ok: true, found: false };
      if (!resp.ok) {
        return {
          ok: false,
          error_code: resp.status === 401 || resp.status === 403 ? 'E_AUTH_FORBIDDEN' : `E_HTTP_${resp.status}`,
          reason: `getAuthorizationState 返回 ${resp.status}`,
          status: resp.status,
        };
      }
      const out = await resp.json().catch(() => ({}));
      return {
        ok: true,
        found: true,
        confirmed: Boolean(out?.confirmed),
        consumed: Boolean(out?.consumed_at),
        auth: out,
      };
    } catch (err) {
      return { ok: false, error_code: 'E_NETWORK', reason: String(err?.message ?? err) };
    }
  }

  /**
   * 读取 B05 审批请求（契约：`GET /approvals/{id}`，见 design.md §2.2②）。
   * B05 未交付时服务端 404 → `{ok:false,error_code:'E_NOT_FOUND'}`，调用方据此
   * 退回既有授权行轮询，不报错、不假装成功。
   *
   * @param {string} approvalId
   * @returns {Promise<{ok:true, state:string, item:object}
   *   | {ok:false, error_code:string, reason?:string, status?:number}>}
   */
  async getApproval(approvalId) {
    try {
      const resp = await fetch(
        `${this.baseUrl}/approvals/${encodeURIComponent(String(approvalId))}`,
        { method: 'GET', headers: this._headers() },
      );
      if (resp.status === 404) {
        return { ok: false, error_code: 'E_NOT_FOUND', reason: 'approval not found', status: 404 };
      }
      if (!resp.ok) {
        return {
          ok: false,
          error_code: resp.status === 401 || resp.status === 403 ? 'E_AUTH_FORBIDDEN' : `E_HTTP_${resp.status}`,
          reason: `getApproval 返回 ${resp.status}`,
          status: resp.status,
        };
      }
      const out = await resp.json().catch(() => ({}));
      const item = out?.item ?? out ?? {};
      return { ok: true, state: String(item?.state ?? ''), item };
    } catch (err) {
      return { ok: false, error_code: 'E_NETWORK', reason: String(err?.message ?? err) };
    }
  }

  /**
   * 待审批列表（契约：`GET /approvals/pending`，B05）。B07 只读、不 decide。
   *
   * @param {{sessionId?: string, taskId?: string, limit?: number}} [q]
   */
  async listPendingApprovals(q = {}) {
    const params = new URLSearchParams();
    if (q.sessionId) params.set('session_id', String(q.sessionId));
    if (q.taskId) params.set('task_id', String(q.taskId));
    params.set('limit', String(q.limit ?? 50));
    try {
      const resp = await fetch(`${this.baseUrl}/approvals/pending?${params.toString()}`,
        { method: 'GET', headers: this._headers() });
      if (resp.status === 404) {
        return { ok: false, error_code: 'E_NOT_FOUND', items: [] };
      }
      if (!resp.ok) {
        return {
          ok: false,
          error_code: resp.status === 401 || resp.status === 403 ? 'E_AUTH_FORBIDDEN' : `E_HTTP_${resp.status}`,
          items: [],
        };
      }
      const out = await resp.json().catch(() => ({}));
      return { ok: true, items: Array.isArray(out?.items) ? out.items : [] };
    } catch (err) {
      return { ok: false, error_code: 'E_NETWORK', items: [], reason: String(err?.message ?? err) };
    }
  }

  /**
   * 读取服务端命令分级策略（B17f；契约 = `spec.md` 10.4.1 + `design.md` 6.2.2：
   * `GET /policy/command-guard`，admin/reader 鉴权，返回 `CommandPolicy` 全字段）。
   *
   * B17a 已交付（`server/app/policy.py`）。若部署里没有该端点（404）→ 返回
   * `{ok:false,error_code:'E_NOT_FOUND'}`，调用方（command_policy.js）据此保持
   * **本地/内置词表兜底**：不报错、不中断工具调用。
   *
   * @returns {Promise<{ok:true, policy:object}
   *   | {ok:false, error_code:string, reason?:string, status?:number}>}
   */
  async getCommandPolicy() {
    try {
      const resp = await fetch(`${this.baseUrl}/policy/command-guard`, {
        method: 'GET',
        headers: this._headers(),
      });
      if (resp.status === 404) {
        return {
          ok: false,
          error_code: 'E_NOT_FOUND',
          reason: '服务端未实现 /policy/command-guard（B17a 未交付）',
          status: 404,
        };
      }
      if (!resp.ok) {
        return {
          ok: false,
          error_code: resp.status === 401 || resp.status === 403
            ? 'E_AUTH_FORBIDDEN'
            : `E_HTTP_${resp.status}`,
          reason: `getCommandPolicy 返回 ${resp.status}`,
          status: resp.status,
        };
      }
      const out = await resp.json().catch(() => ({}));
      // 兼容两种响应形态：`{policy:{...}}` 与裸 `CommandPolicy`
      const policy = out?.policy ?? out;
      if (!policy || typeof policy !== 'object' || Array.isArray(policy)) {
        return { ok: false, error_code: 'E_POLICY_INVALID', reason: '策略响应不是对象' };
      }
      return { ok: true, policy };
    } catch (err) {
      return { ok: false, error_code: 'E_NETWORK', reason: String(err?.message ?? err) };
    }
  }

  /**
   * 人工确认/拒绝授权。`action === 'confirm'` 时 `confirmedBy` 必填非空；
   * `reject` 时可为空。
   *
   * D-13：**任何失败都返回结构化结果**，不向上抛裸异常：
   *   `{ok:false, error_code:'E_CONFIRM_FAILED', reason, status?}`
   * 这样拦截层可以据此**保持拒绝**（工具不执行），而不是把 `fetch failed` 当成业务错误。
   *
   * @returns {Promise<{ok: true, action: string} | {ok: false, error_code: string, reason: string, status?: number}>}
   */
  async confirmAuthorization(taskId, authId, action, confirmedBy) {
    const body = { action };
    if (action === 'confirm') {
      if (!confirmedBy) {
        return {
          ok: false,
          error_code: E_CONFIRM_FAILED,
          reason: 'confirm 时 confirmed_by 必填',
        };
      }
      body.confirmed_by = confirmedBy;
    }
    try {
      const resp = await fetch(
        `${this.baseUrl}/tasks/${encodeURIComponent(taskId)}/authorizations/${authId}/confirm`,
        { method: 'POST', headers: this._headers(), body: JSON.stringify(body) },
      );
      if (!resp.ok) {
        return {
          ok: false,
          error_code: E_CONFIRM_FAILED,
          reason: `confirm 返回 ${resp.status}`,
          status: resp.status,
        };
      }
      const out = await resp.json().catch(() => ({}));
      return { ok: true, action: out?.action ?? action };
    } catch (err) {
      // 网络失败（含 localhost→::1）在这里被结构化，不再以裸异常冒泡
      return {
        ok: false,
        error_code: E_CONFIRM_FAILED,
        reason: String(err?.message ?? err),
      };
    }
  }
}
