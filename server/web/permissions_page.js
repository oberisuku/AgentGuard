import { askUser } from './dialog.js';
import { apiClient } from './api.js';

const labels = { read: '允许读取', write: '允许写入', deny: '禁止' };
const sourceLabels = { preset: '预设规则', suggestion_confirmed: '已确认的建议', user_release: '用户放行' };
const scopeLabels = { task: '当前任务', session: '当前会话', once: '一次许可', long: '随任务有效' };
const narrowing = { write: ['read', 'deny'], read: ['deny'], deny: [] };

function element(tag, value = '') {
  const node = document.createElement(tag);
  node.textContent = value;
  return node;
}

function option(value, label) {
  const node = element('option', label);
  node.value = value;
  return node;
}

function timestamp(value) {
  return value ? new Date(value * 1000).toLocaleString() : '时间未记录';
}

export function permissionsPage(root, onError) {
  const find = (id) => root.querySelector(`#${id}`);
  const input = find('permissions-session');
  const sessions = find('permissions-sessions');
  const lookup = find('permissions-lookup');
  const details = find('permissions-details');
  const task = find('permissions-task');
  const latest = find('permissions-latest');
  const delta = find('permissions-delta');
  const list = find('permissions-rules');
  const editor = find('permissions-editor');
  const editorColumn = find('permissions-edit-column');
  const path = find('permissions-new-path');
  const level = find('permissions-new-level');
  const status = find('permissions-status');
  const save = find('permissions-save');
  let generation = 0;
  let canEdit = false;
  let view = null;
  let choices = [];

  function clear() {
    view = null;
    choices = [];
    details.hidden = true;
    editor.hidden = true;
    list.replaceChildren();
    editor.reset();
    status.textContent = '';
  }

  async function load(session, current = ++generation) {
    clear();
    onError('');
    const result = await apiClient.get(`/sessions/${encodeURIComponent(session)}/permission-view`);
    if (current !== generation) return false;
    if (!result.ok) {
      onError(result.error.message);
      return false;
    }
    view = result.data;
    input.value = view.session_id;
    task.textContent = `${view.task_goal ? `${view.task_goal} · ` : ''}任务 ${view.task_id}`;
    const changed = view.latest_change;
    latest.textContent = changed ? `最近变动 ${timestamp(changed.at)} · ${changed.by ?? '操作者未记录'}` : '暂无权限变更记录';
    delta.replaceChildren(...(changed?.changes ?? []).map(({ before, after }) => {
      if (!before) return element('li', `新增 ${after.path} · ${labels[after.level]}`);
      if (!after) return element('li', `移除 ${before.path} · ${labels[before.level]}`);
      return element('li', `${before.path} · ${labels[before.level]} → ${labels[after.level]}`);
    }));
    delta.hidden = !delta.childElementCount;
    details.hidden = false;
    editor.hidden = !canEdit;
    editorColumn.hidden = !canEdit;
    for (const source of view.sources) {
      const row = element('tr');
      for (const value of [source.path, labels[source.operation] ?? source.operation,
        sourceLabels[source.type], scopeLabels[source.scope] ?? source.scope,
        `${source.by ?? '手动配置'} · ${timestamp(source.last_changed_at)}`]) {
        row.append(element('td', value));
      }
      if (canEdit) {
        const cell = element('td');
        if (source.type === 'preset') {
          const select = element('select');
          select.setAttribute('aria-label', `调整 ${source.path}`);
          select.append(option('', '保留'), ...(narrowing[source.operation] ?? []).map(value =>
            option(value, `收窄为${labels[value]}`)), option('remove', '移除此规则'));
          choices.push({ source, select });
          select.setAttribute('form', editor.id);
          cell.append(select);
        } else {
          cell.textContent = '已生效授权';
        }
        row.append(cell);
      }
      list.append(row);
    }
    if (!view.sources.length) status.textContent = '当前任务没有生效的规则或授权。';
    return true;
  }

  lookup.addEventListener('submit', (event) => {
    event.preventDefault();
    const session = input.value.trim();
    if (session) void load(session);
  });

  editor.addEventListener('submit', async (event) => {
    event.preventDefault();
    if (!canEdit || !view || save.disabled) return;
    const changes = choices.filter(({ select }) => select.value).map(({ source, select }) => ({
      action: select.value === 'remove' ? 'remove' : 'narrow',
      permission_id: source.permission_id, path: source.path, expected_level: source.operation,
      ...(select.value === 'remove' ? {} : { level: select.value }),
    }));
    if (path.value.trim()) changes.push({ action: 'add', path: path.value.trim(), level: level.value });
    if (!changes.length) {
      status.textContent = '请先选择要调整的规则，或填写一条新规则。';
      return;
    }
    if (!await askUser(`确认提交 ${changes.length} 项调整？预设规则的改动适用于任务 ${view.task_id}。`)) return;
    const current = generation;
    const { task_id, session_id } = view;
    save.disabled = true;
    try {
      const result = await apiClient.post(`/tasks/${encodeURIComponent(task_id)}/permissions/batch`, { changes });
      if (current !== generation) return;
      if (!result.ok) {
        onError(result.error.message);
        return;
      }
      if (await load(session_id)) status.textContent = '权限已更新，变更已记录。';
    } finally {
      save.disabled = false;
    }
  });

  return {
    reset() { generation++; clear(); sessions.replaceChildren(); },
    async open(admin) {
      canEdit = admin;
      const current = ++generation;
      const result = await apiClient.get('/sessions/permission-views');
      if (current !== generation) return;
      if (!result.ok) { onError(result.error.message); return; }
      sessions.replaceChildren(...result.data.items.map(item => option(item.session_id, item.task_id)));
      const session = input.value.trim() || result.data.items[0]?.session_id;
      if (session) await load(session, current);
      else status.textContent = '没有可查看的会话。绑定任务后可在这里查看权限。';
    },
  };
}
