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
        ...(extra.clientOs ? { client_os: extra.clientOs } : {}),
        ...(extra.workspaceRoot ? { workspace_root: extra.workspaceRoot } : {}),
        ...(extra.host ? { host: extra.host } : {}),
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
