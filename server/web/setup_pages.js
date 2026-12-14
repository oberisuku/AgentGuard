import { askUser } from './dialog.js';
import { apiClient } from './api.js';
import { auditContexts, auditOperation, auditTime, auditTitle } from './audit_context.js';

const id = name => document.getElementById(name);
const enc = encodeURIComponent;
const operationLabel = { read: '读取', write: '写入' };
const behaviorLabel = { allow: '放行', deny: '拒绝' };
const scopeLabel = { once: '仅下次', session: '当前会话', task: '当前任务', long: '长期（任务存续期间）' };
const suggestionLabel = { pending: '待确认', confirmed: '已确认', rejected: '已拒绝', revoked: '已撤销' };
const preferenceLabel = { keep: '按默认继续', to_allow: '改为放行', to_deny: '改为拒绝', once: '仅本次例外' };

function element(tag, content = '', className) {
  const node = document.createElement(tag);
  node.textContent = content;
  if (className) node.className = className;
  return node;
}

function button(text, action, secondary = false) {
  const node = element('button', text, secondary ? 'secondary' : undefined);
  node.type = 'button';
  node.addEventListener('click', action);
  return node;
}

function card(title, lines) {
  const node = element('article', '', 'panel approval-card');
  node.append(element('h2', title), ...lines.map(line => element('p', line, 'approval-meta')));
  return node;
}

function requestState(onError) {
  let revision = 0;
  return {
    reset: () => { revision++; },
    async request(send) {
      const current = revision;
      const response = await send();
      if (revision !== current) return;
      if (!response.ok) {
        onError(response.error.message);
        return;
      }
      return response.data;
    },
  };
}

export function onboardingPage(onError) {
  const call = requestState(onError);
  const task = id('onboard-task');
  const session = id('onboard-session');
  const path = id('onboard-root');
  const os = id('onboard-os');
  const hints = id('onboard-hints');
  const status = id('onboard-status');
  const configStatus = id('onboard-config-result');
  let canBind = false;
  let canConfigure = false;

  async function check() {
    const query = {};
    if (task.value.trim()) query.task_id = task.value.trim();
    if (session.value.trim()) query.session_id = session.value.trim();
    status.textContent = '正在检查…';
    const data = await call.request(() => apiClient.get('/onboarding/check', query));
    if (!data) return;
    const completed = { task_id: '创建任务', permissions: '配置规则', session_id: '绑定会话', path_context: '校验工作目录' };
    hints.replaceChildren(...data.hints.map(hint => element('li', hint)));
    status.textContent = data.ok ? '任务、权限规则和会话绑定已就绪。'
      : `待完成：${data.missing.map(field => completed[field] ?? field).join('、')}`;
    canBind = data.can_bind;
    id('onboard-bind').hidden = !canBind;
  }

  id('onboard-check').addEventListener('submit', event => {
    event.preventDefault();
    call.reset();
    onError('');
    void check();
  });
  id('onboard-create').addEventListener('submit', async event => {
    event.preventDefault();
    const data = { task_id: task.value.trim(), work_dir: path.value.trim(),
      goal: id('onboard-goal').value.trim(), client_os: os.value, workspace_root: path.value.trim() };
    if (!data.task_id || !data.goal || !data.work_dir) {
      onError('请填写任务 ID、目标和绝对工作目录。');
      return;
    }
    if (await call.request(() => apiClient.post('/tasks', data))) await check();
  });
  id('onboard-rule').addEventListener('submit', async event => {
    event.preventDefault();
    if (!task.value.trim()) { onError('请先填写任务 ID。'); return; }
    const path = id('onboard-pattern').value.trim();
    if (!path) { onError('请填写规则路径。'); return; }
    if (await call.request(() => apiClient.post(`/onboarding/tasks/${enc(task.value.trim())}/permissions`,
      { path, level: id('onboard-level').value }))) await check();
  });
  id('onboard-bind').addEventListener('click', async () => {
    if (!canBind || !session.value.trim() || !task.value.trim()) {
      onError('请填写任务 ID 和宿主的实际会话 ID。');
      return;
    }
    const data = { task_id: task.value.trim() };
    if (await call.request(() => apiClient.post(`/sessions/${enc(session.value.trim())}/bind`, data))) await check();
  });
  id('onboard-config').addEventListener('change', async event => {
    const file = event.target.files[0];
    if (!file) return;
    const problems = [];
    let config;
    try {
      config = JSON.parse((await file.text()).replace(/^\uFEFF/, ''));
      if (!config || typeof config !== 'object' || Array.isArray(config)) throw new TypeError();
      if (typeof config.taskId !== 'string' || !config.taskId.trim()) problems.push('taskId 缺失或为空');
      if (config.workspaceRoot != null &&
          (typeof config.workspaceRoot !== 'string' || !/^(?:[A-Za-z]:[\\/]|\\\\|\/)/.test(config.workspaceRoot.trim()))) {
        problems.push('workspaceRoot 必须是 IDE 工作区的绝对路径');
      }
      if (config.hubUrl != null) {
        try {
          const url = new URL(config.hubUrl);
          if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password || url.search || url.hash) throw new TypeError();
          if (url.origin !== location.origin) problems.push('hubUrl 指向另一个 Hub，请确认你打开了正确的控制台');
        } catch { problems.push('hubUrl 必须是无内嵌凭证的 HTTP(S) 地址'); }
      }
      if (config.sessionId != null && (typeof config.sessionId !== 'string' || !config.sessionId.trim())) {
        problems.push('sessionId 必须是非空字符串');
      }
    } catch {
      problems.push('需要有效的 JSON 对象');
    }
    if (event.target.files[0] !== file) return;
    if (problems.length) {
      configStatus.textContent = `${file.name} · ${problems.join('、')}`;
      return;
    }
    if (!canConfigure) {
      configStatus.textContent = `${file.name} · 格式通过。请用管理员凭证创建任务和规则。`;
      return;
    }
    if (task.value.trim() !== config.taskId.trim()) {
      session.value = '';
      id('onboard-pattern').value = '';
      id('onboard-level').value = 'read';
    }
    task.value = config.taskId.trim();
    path.value = config.workspaceRoot?.trim() ?? '';
    if (path.value) os.value = path.value.startsWith('/') && !path.value.startsWith('//') ? 'posix' : 'windows';
    id('onboard-goal').value = `配置 ${task.value} 的宿主权限`;
    configStatus.textContent = path.value ? '任务字段已填写。请核对后点击「创建任务」。'
      : '任务 ID 已填写。请补填 IDE 工作区绝对路径后再创建任务。';
    call.reset();
    onError('');
    await check();
  });

  return {
    reset: call.reset,
    open(admin) {
      canConfigure = admin;
      id('onboard-create').hidden = id('onboard-rule').hidden = !admin;
      id('onboard-bind').hidden = true;
      return check();
    },
  };
}

export function suggestionsPage(onError) {
  const call = requestState(onError);
  const items = id('suggestion-list');
  const status = id('suggestion-status');
  const task = id('suggestion-task');
  const boundaryStatus = id('boundary-status');
  const more = id('suggestion-more');
  let admin = false;
  let cursor;

  async function load(append = false) {
    if (!append) { items.replaceChildren(); cursor = null; }
    more.hidden = true;
    status.textContent = '正在加载…';
    const query = { status: id('suggestion-filter').value };
    if (task.value.trim()) query.task_id = task.value.trim();
    if (cursor) query.cursor = cursor;
    const data = await call.request(() => apiClient.get('/suggestions', query));
    if (!data) { status.textContent = ''; return; }
    cursor = data.next_cursor;
    more.hidden = !cursor;
    for (const item of data.items) {
      const node = card(`${operationLabel[item.operation] ?? '操作'} · ${item.path}`, [
        `${suggestionLabel[item.status]} · 任务 ${item.task_id} · 会话 ${item.session_id ?? '未指定'}`,
        item.reason || '提交时未填写理由。',
        ...(item.decided_by ? [`处理人 ${item.decided_by}${item.provenance === 'automation_boundary' ? ' · 命中自动化边界' : ''}`] : []),
      ]);
      if (admin && item.status === 'pending') {
        const actions = element('div', '', 'approval-actions');
        for (const [label, action] of [['确认放行', 'confirm'], ['拒绝', 'reject']]) {
          actions.append(button(label, async () => {
            if (!await askUser(`确认${label === '拒绝' ? '拒绝' : '放行'}这条建议？`)) return;
            for (const control of actions.children) control.disabled = true;
            const result = await call.request(() => apiClient.post(`/suggestions/${item.suggestion_id}/decide`, { action }));
            if (result) await load();
            else for (const control of actions.children) control.disabled = false;
          }, action === 'reject'));
        }
        node.append(actions);
      }
      items.append(node);
    }
    status.textContent = items.childElementCount ? '' : '没有符合条件的建议。';
  }

  async function boundary(body) {
    if (!admin || !task.value.trim()) { onError('请填写任务 ID。'); return; }
    const endpoint = `/tasks/${enc(task.value.trim())}/automation-boundary`;
    const result = await call.request(() => body ? apiClient.put(endpoint, body) : apiClient.get(endpoint));
    if (!result) return;
    boundaryStatus.textContent = result.enabled ? `${operationLabel[result.operation]} · ${result.path}` : '未启用';
    id('boundary-path').value = result.path ?? '';
    id('boundary-operation').value = result.operation ?? 'read';
    id('boundary-revoke').disabled = !result.enabled;
  }

  id('suggestion-query').addEventListener('submit', event => {
    event.preventDefault();
    call.reset();
    onError('');
    void load();
  });
  more.addEventListener('click', () => void load(true));
  id('boundary-read').addEventListener('click', () => void boundary());
  id('boundary-revoke').addEventListener('click', async () => {
    if (await askUser('确认撤销自动化边界及由它产生的授权？')) void boundary({ enabled: false });
  });
  id('boundary-editor').addEventListener('submit', async event => {
    event.preventDefault();
    const path = id('boundary-path').value.trim();
    if (!path) { onError('请填写任务目录内的边界路径。'); return; }
    const operation = id('boundary-operation').value;
    if (await askUser(`允许该任务在 ${path} 内自动确认${operationLabel[operation]}建议？`)) {
      void boundary({ path, operation });
    }
  });
  task.addEventListener('input', () => {
    boundaryStatus.textContent = '';
    id('boundary-revoke').disabled = true;
  });

  return {
    reset: call.reset,
    open(canManage) {
      admin = canManage;
      id('boundary-editor').hidden = !admin;
      return load();
    },
  };
}

export function preferencesPage(onError) {
  const call = requestState(onError);
  const items = id('preference-list');
  const status = id('preference-status');
  const more = id('preference-more');
  const view = id('preference-view');
  let admin = false;
  let cursor;

  async function load(append = false) {
    if (!append) { items.replaceChildren(); cursor = null; }
    more.hidden = true;
    status.textContent = '正在加载…';
    const history = view.value === 'history';
    const data = await call.request(() => apiClient.get(history ? '/preferences' : '/preferences/pending',
      cursor ? { cursor } : undefined));
    if (!data) { status.textContent = ''; return; }
    cursor = data.next_cursor;
    more.hidden = !cursor;
    const contexts = await call.request(() => auditContexts('preference', data.items.map(item => item.rule_ref))
      .then(items => ({ ok: true, data: items })));
    if (!contexts) return;
    for (const item of data.items) {
      const context = contexts[item.rule_ref];
      const title = auditTitle(item, context);
      const lines = [
        `默认${behaviorLabel[item.default_behavior]} · ${auditOperation(item, context)}`,
        `发生于 ${auditTime(context?.occurred_at ?? item.occurred_at)} · 任务 ${item.task_id}`,
        `会话 ID ${item.session_id}`,
      ];
      if (history) {
        lines.push(`${preferenceLabel[item.choice]} · ${scopeLabel[item.scope]} · ${item.decided_by}${item.consumed_at ? ' · 已使用' : ''}`);
      } else {
        lines.push('未处理');
        if (!item.can_allow) lines.push('任务显式禁止此操作。可保留拒绝决定。');
      }
      const node = card(title, lines);
      if (admin && !history) {
        const form = element('form', '', 'preference-editor');
        const choice = document.createElement('select');
        choice.setAttribute('aria-label', '偏好选择');
        for (const [key, name] of Object.entries(preferenceLabel)) {
          const option = element('option', name);
          option.value = key;
          option.disabled = !item.can_allow && ['to_allow', 'once'].includes(key);
          choice.append(option);
        }
        const scope = document.createElement('select');
        scope.setAttribute('aria-label', '作用范围');
        for (const key of ['session', 'task', 'long']) {
          const option = element('option', scopeLabel[key]);
          option.value = key;
          scope.append(option);
        }
        choice.addEventListener('change', () => { scope.disabled = ['once', 'keep'].includes(choice.value); });
        scope.disabled = true;
        const submit = element('button', '确认偏好');
        submit.type = 'submit';
        form.append(choice, scope, submit);
        form.addEventListener('submit', async event => {
          event.preventDefault();
          if (!await askUser(`确认${preferenceLabel[choice.value]}？\n${auditOperation(item, context)}`)) return;
          submit.disabled = true;
          const saved = await call.request(() => apiClient.post('/preferences', {
            rule_ref: item.rule_ref, default_behavior: item.default_behavior, choice: choice.value,
            scope: choice.value === 'once' ? 'once' : choice.value === 'keep' ? undefined : scope.value,
          }));
          if (saved) await load();
          else submit.disabled = false;
        });
        node.append(form);
      }
      items.append(node);
    }
    status.textContent = items.childElementCount ? '' : history ? '暂无已处理偏好。' : '暂无待处理偏好。';
  }

  view.addEventListener('change', () => { call.reset(); void load(); });
  more.addEventListener('click', () => void load(true));
  return {
    reset: call.reset,
    open(canManage) { admin = canManage; return load(); },
  };
}
