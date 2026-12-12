const tokenKey = 'agentguard.token';
const memberKey = 'agentguard.member';
const messages = {
  E_AUTH_FORBIDDEN: '当前凭证无权执行此操作。',
  E_SESSION_SCOPE: '当前凭证无权访问此会话。',
  E_SPACE_MANAGER_REQUIRED: '这项操作需要组织管理员处理。',
  E_SPACE_BODY_DISABLED: '组织未开放会话正文访问。',
  E_SPACE_MEMBER: '当前凭证无法查看所选成员。',
  E_SPACE_MEMBER_EXISTS: '这个名称已用于本组织的成员。',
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
  E_NOT_ROLLBACKABLE: '所选操作缺少可安全使用的写回证据。',
  E_ROLLBACK_CONFLICT: '检测到回滚冲突，请核对文件和历史。',
  E_ROLLBACK_NEED_CONFIRM: '确认已过期或回滚计划已变化，请重新确认。',
  E_ROLLBACK_NO_TRIGGER: '回滚需要由当前登录主体发起。',
  E_OPERATION_NOT_FOUND: '找不到该操作。',
  E_ALERT_NOT_FOUND: '找不到该告警。',
};

export const sessionToken = {
  get: () => sessionStorage.getItem(tokenKey),
  set: (token) => sessionStorage.setItem(tokenKey, token),
  clear: () => { sessionStorage.removeItem(tokenKey); sessionStorage.removeItem(memberKey); },
};

function failed(status, code, message) {
  return { ok: false, error: { status, code, message } };
}

async function request(method, path, { query, body, idempotencyKey } = {}) {
  const url = new URL(path, location.origin);
  if (url.origin !== location.origin) throw new TypeError('API 请求必须同源。');
  for (const [key, value] of Object.entries(query ?? {})) url.searchParams.set(key, value);

  const headers = new Headers({ Accept: 'application/json' });
  const token = sessionToken.get();
  if (token) headers.set('X-AgentGuard-Token', token);
  const member = sessionStorage.getItem(memberKey);
  if (member) headers.set('X-AgentGuard-Member', member);
  if (body !== undefined) headers.set('Content-Type', 'application/json');
  if (idempotencyKey) headers.set('Idempotency-Key', idempotencyKey);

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
  setMember(member) {
    if (member) sessionStorage.setItem(memberKey, member);
    else sessionStorage.removeItem(memberKey);
  },
  setToken: (token) => token === null ? sessionToken.clear() : sessionToken.set(token),
  get: (path, query) => request('GET', path, { query }),
  post: (path, body, idempotencyKey) => request('POST', path, { body, idempotencyKey }),
  put: (path, body) => request('PUT', path, { body }),
  delete: (path) => request('DELETE', path),
};
