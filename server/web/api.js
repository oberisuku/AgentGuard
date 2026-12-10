const tokenKey = 'agentguard.token';
const messages = {
  E_AUTH_FORBIDDEN: '当前凭证无权执行此操作。',
  E_SESSION_SCOPE: '当前凭证无权访问此会话。',
  E_POLICY_RESTRICTED: '这项调整超出任务范围，或会扩大现有权限。',
  E_PERMISSION_CHANGED: '规则已变更，请重新打开会话权限后重试。',
  E_PERMISSION_EXISTS: '此路径已有预设规则，可在表格中调整。',
  E_UNBOUND_SESSION: '此会话尚未绑定任务。',
  E_CONFIRMED_BY_MISMATCH: '确认人与当前凭证不匹配。',
  E_ALREADY_RESOLVED: '此请求已处理。',
  E_AUTHORIZATION_STATE: '授权状态不允许此操作。',
  E_APPROVAL_EXPIRED: '审批已过期。',
  E_PREFERENCE_CONFLICT: '此偏好与更高优先级的规则冲突。',
  E_SUGGESTION_OUT_OF_SCOPE: '目标超出任务工作区、会话未绑定到此任务，或任务规则明确禁止该操作。',
  E_PREFERENCE_SCOPE: '请选择当前会话、当前任务、长期或仅本次例外。',
  E_TASK_NOT_FOUND: '找不到任务。请先创建任务，再绑定会话。',
  E_BIND_PLACEHOLDER: '请输入实际的任务和会话 ID。',
  'task already exists': '此任务已存在。可继续配置规则或检查会话。',
  'task not found': '找不到此任务。请检查任务 ID。',
  E_APPROVAL_TIMEOUT: '等待审批超时。',
  E_APPROVAL_UI_UNAVAILABLE: '即时审批入口不可用。',
};

export const sessionToken = {
  get: () => sessionStorage.getItem(tokenKey),
  set: (token) => sessionStorage.setItem(tokenKey, token),
  clear: () => sessionStorage.removeItem(tokenKey),
};

function failed(status, code, message) {
  return { ok: false, error: { status, code, message } };
}

async function request(method, path, { query, body } = {}) {
  const url = new URL(path, location.origin);
  if (url.origin !== location.origin) throw new TypeError('API 请求必须同源。');
  for (const [key, value] of Object.entries(query ?? {})) url.searchParams.set(key, value);

  const headers = new Headers({ Accept: 'application/json' });
  const token = sessionToken.get();
  if (token) headers.set('X-AgentGuard-Token', token);
  if (body !== undefined) headers.set('Content-Type', 'application/json');

  let response;
  try {
    response = await fetch(url, { method, headers, body: JSON.stringify(body), redirect: 'error' });
  } catch {
    return failed(0, 'NETWORK_ERROR', '无法连接 Hub，请稍后重试。');
  }
  const data = await response.json().catch(() => null);
  if (response.ok) return { ok: true, data };

  const detail = data?.code ?? data?.detail?.code ?? data?.detail;
  const code = typeof detail === 'string' ? detail : `HTTP_${response.status}`;
  if (response.status === 401) {
    if (sessionToken.get() === token) {
      sessionToken.clear();
      location.hash = '/login';
    }
    return failed(401, code, '访问令牌无效或已失效，请重新登录。');
  }
  const message = Object.hasOwn(messages, code) ? messages[code] : null;
  return failed(response.status, code, message ?? (
    response.status === 403 ? '当前凭证无权执行此操作。' : '请求失败，请稍后重试。'
  ));
}

export const apiClient = {
  setToken: (token) => token === null ? sessionToken.clear() : sessionToken.set(token),
  get: (path, query) => request('GET', path, { query }),
  post: (path, body) => request('POST', path, { body }),
  put: (path, body) => request('PUT', path, { body }),
  delete: (path) => request('DELETE', path),
};
