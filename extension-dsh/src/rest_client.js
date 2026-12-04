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
 */

/**
 * 由 WS 地址派生 REST 基地址（`ws://host:port/ws/agent` → `http://host:port`）。
 * @param {string} hubUrl
 * @returns {string}
 */
export function restBaseUrlFromWs(hubUrl) {
  const u = String(hubUrl ?? '').replace(/^ws/i, 'http');
  try {
    const parsed = new URL(u);
    return `${parsed.protocol}//${parsed.host}`;
  } catch {
    return 'http://127.0.0.1:8080';
  }
}

export class RestClient {
  /**
   * @param {object} opts
   * @param {string} opts.baseUrl  REST 基地址，形如 http://127.0.0.1:8080
   * @param {string} opts.token    鉴权令牌
   */
  constructor(opts) {
    this.baseUrl = String(opts?.baseUrl ?? 'http://127.0.0.1:8080').replace(/\/$/, '');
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
   */
  async bindSession(sessionId, taskId) {
    try {
      const resp = await fetch(
        `${this.baseUrl}/sessions/${encodeURIComponent(sessionId)}/bind`,
        { method: 'POST', headers: this._headers(), body: JSON.stringify({ task_id: taskId }) },
      );
      if (!resp.ok) {
        console.warn(`[AgentGuard] bindSession ${resp.status}（task_id=${taskId}）`);
        return { ok: false };
      }
      const body = await resp.json();
      return { ok: body?.ok === true };
    } catch (err) {
      console.warn('[AgentGuard] bindSession 异常（未绑定，不阻断）:', err);
      return { ok: false };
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
   * `reject` 时可为空。失败（404/422/401）向上抛错。
   */
  async confirmAuthorization(taskId, authId, action, confirmedBy) {
    const body = { action };
    if (action === 'confirm') {
      if (!confirmedBy) throw new Error('[AgentGuard] confirm 时 confirmedBy 必填');
      body.confirmed_by = confirmedBy;
    }
    const resp = await fetch(
      `${this.baseUrl}/tasks/${encodeURIComponent(taskId)}/authorizations/${authId}/confirm`,
      { method: 'POST', headers: this._headers(), body: JSON.stringify(body) },
    );
    if (!resp.ok) {
      throw new Error(`[AgentGuard] confirmAuthorization ${resp.status}（auth_id=${authId}）`);
    }
    return await resp.json();
  }
}