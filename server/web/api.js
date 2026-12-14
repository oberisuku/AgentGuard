const tokenKey = 'agentguard.token';
const memberKey = 'agentguard.member';
const messages = {
  E_DELIVERY_CHANGED: '文件或交付记录已变化，请重新核对后再验收。',
  E_DELIVERY_EVIDENCE: '无法读取交付文件，请核对 CodeArts 连接、文件大小及编码。',
  E_DELIVERY_READ: '当前会话没有读取交付文件的权限。',
  E_DELIVERY_CONTRACT: '已有新的契约版本，请重新选择。',
  E_DELIVERY_HOST_REQUIRED: '本次任务需要 CodeArts 从指定会话提交成果。',
  E_SHADOW_PROFILE: '找不到此任务的对照版本，或影响等级与契约不一致。',
  E_VERIFY_REQUIRED: '当前成果仍有待核实事实或责任人决定，请先完成证据核验。',
  E_REPAIR_REQUIRED: '当前版本的独立复验未通过，请核对差异或选择已生成的修订版。',
  E_VERIFY_SESSION: '请提供属于此任务的有效宿主会话。',
  E_VERIFY_BUDGET: '本次补证预算已用尽，请交由责任人核实或修订契约。',
  E_VERIFY_CHANGED: '证据在处理期间发生变化，请刷新后重新核对。',
  E_VERIFY_NOT_MODEL: '当前问题应先补证或交由责任人处理，无需重复调用模型。',
  E_VERIFY_NOT_FOUND: '找不到当前任务中的核验记录。',
  E_VERIFY_DECISION: '请先核对当前事实和成果，再记录责任人的决定。',
  E_VERIFY_OWNER: '当前凭证不属于此项核验指定的责任人。',
  E_LEASE_CONFLICT: '文件正由其他操作占用，请稍后重试。',
  E_RESOURCE_MOUNT_REQUIRED: '此路径属于已登记的共享挂载，须提供真实挂载来源。',
  E_PLAN_INFEASIBLE: '候选路径与输入版本、交付要求或授权上限不符。',
  E_PLAN_ENVELOPE: '权限范围、操作或持有期限超出任务契约。',
  E_PLAN_WEIGHT_MISSING: '此权重版本未覆盖候选路径的全部资源类别与操作。',
  E_PLAN_NOT_FOUND: '找不到当前任务中的规划版本或执行记录。',
  E_PLAN_SPLIT: '同一案例及其契约版本必须保持在同一个校准或留出分组。',
  E_PLAN_PAIR: '请选择同一契约下的两条不同路径。',
  E_PLAN_HOLDOUT_LEAK: '留出案例标签不能参与权重校准。',
  E_PLAN_LABEL_EXISTS: '你已标注过这一对方案。',
  E_PLAN_REVIEW_REQUIRED: '候选路径须先通过人工可行性复核。',
  E_PLAN_RUBRIC: '请按契约为全部人工验收项填写 1 至 5 分。',
  E_PLAN_ALREADY_REVIEWED: '这次执行已经验收。',
  E_PLAN_EVIDENCE: '执行证据格式错误、重复或超过大小限制。',
  E_PLAN_RECORD_LIMIT: '当前任务已达到规划记录数量上限。',
  E_PLAN_CANDIDATE_LIMIT: '同一契约最多保留 16 条候选路径。',
  E_PLAN_INVALID: '请检查规划字段与证据格式。',
  E_VERIFY_EXPECTED_STATES: '请为每项操作核验明确声明可接受终态。',
  E_RESOURCE_MAPPING_PENDING: '共享目录待核验，请由管理员确认挂载来源。',
  E_RESOURCE_MAPPING_REVOKED: '此共享挂载已停用，请联系管理员。',
  E_RESOURCE_MAPPING_STATE: '该绑定的状态已变化，请刷新后核对。',
  E_RESOURCE_NOT_FOUND: '找不到当前空间中的共享存储或挂载。',
  E_RESOURCE_PREFIX: '请输入共享存储内的相对子目录，根目录留空。',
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

async function request(method, path, { query, body, idempotencyKey, signal } = {}) {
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
    response = await fetch(url, { method, headers, body: JSON.stringify(body), redirect: 'error', signal });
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
  if (code === 'E_RECOVERY_REVIEW' && typeof data?.detail?.message === 'string') {
    return failed(response.status, code, data.detail.message);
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
  get: (path, query, signal) => request('GET', path, { query, signal }),
  post: (path, body, idempotencyKey) => request('POST', path, { body, idempotencyKey }),
  put: (path, body) => request('PUT', path, { body }),
  delete: (path) => request('DELETE', path),
};
