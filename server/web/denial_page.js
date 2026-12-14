import { askUser } from './dialog.js';
import { apiClient } from './api.js';
import { auditContexts, auditOperation, auditTime, auditTitle } from './audit_context.js';

const states = { pending: '待处理', released: '已放行', ignored: '已忽略' };
const kinds = { permit: '许可裁决', observation: '观测记录' };

function element(tag, text = '', className) {
  const node = document.createElement(tag);
  node.textContent = text;
  if (className) node.className = className;
  return node;
}

function detailLink(id) {
  const link = element('a', '查看详情');
  link.href = `#/denials/${encodeURIComponent(id)}`;
  return link;
}

export function denialPage(root, onError) {
  const filters = root.querySelector('#denial-filters');
  const session = root.querySelector('#denial-session');
  const state = root.querySelector('#denial-state');
  const list = root.querySelector('#denial-list');
  const caption = root.querySelector('#denial-status');
  const heading = root.querySelector('#denial-heading');
  const more = root.querySelector('#denial-more');
  let generation = 0;
  let admin = false;
  let focus;
  let cursor;

  function card(item, context, current) {
    const node = element('article', '', 'panel approval-card');
    node.append(element('h2', auditTitle(item, context)),
      element('p', auditOperation(item, context)),
      element('p', `${states[item.status]} · ${kinds[item.record_type]} · ${auditTime(item.occurred_at)}`, 'approval-meta'),
      element('p', item.rule_id ? '命中任务的显式拒绝规则。'
        : item.permission_basis ?? '拒绝依据不完整，需复核。'),
      element('p', `任务 ${item.task_id ?? '未绑定'} · 会话 ID ${item.session_id}`, 'approval-meta'));
    if (!focus) { node.append(detailLink(item.denied_id)); return node; }
    if (item.rule_id) node.append(element('p', `对应的任务规则 #${item.rule_id}`));
    if (item.decided_by) node.append(element('p', `处理人 ${item.decided_by}${item.scope === 'session' ? ' · 当前会话' : ''}`));
    if (item.records.length > 1) {
      node.append(element('h3', '同一次尝试的记录'));
      const evidence = element('ul');
      for (const record of item.records) evidence.append(element('li', `${kinds[record.type]} #${record.id}`));
      node.append(evidence);
    }
    if (!admin || item.status !== 'pending') return node;

    const actions = element('div', '', 'approval-actions');
    const button = (label, action, body) => {
      const submit = element('button', label, action === 'ignore' ? 'secondary' : undefined);
      submit.type = 'button';
      submit.addEventListener('click', async () => {
        const query = action === 'release' ? '放行后，当前会话可重新尝试这项操作。确认放行？' : '忽略后，原拦截规则继续生效。确认忽略？';
        if (!await askUser(query)) return;
        for (const control of actions.querySelectorAll('button')) control.disabled = true;
        const result = await apiClient.post(`/denied/${item.denied_id}/${action}`, body);
        if (current !== generation) return;
        if (!result.ok) {
          onError(result.error.message);
          if (result.error.status !== 409) {
            for (const control of actions.querySelectorAll('button')) control.disabled = false;
            return;
          }
        }
        await load();
        if (result.ok && generation === current + 1) caption.textContent = '处理结果已保存并记入审计。';
      });
      return submit;
    };
    if (item.can_release) actions.append(button('放行当前会话', 'release', { scope: 'session' }));
    actions.append(button('忽略', 'ignore', {}));
    node.append(actions);
    return node;
  }

  async function load(append = false) {
    const current = ++generation;
    if (!append) { list.replaceChildren(); cursor = null; }
    more.hidden = true;
    caption.textContent = '正在加载…';
    const query = { grouped: 'true' };
    if (session.value.trim()) query.session_id = session.value.trim();
    if (state.value) query.status = state.value;
    if (cursor != null) query.cursor = cursor;
    const result = focus ? await apiClient.get(`/denied/${encodeURIComponent(focus)}`)
      : await apiClient.get('/denied', query);
    if (current !== generation) return;
    if (!result.ok) {
      caption.textContent = '';
      onError(result.error.message);
      return;
    }
    const items = focus ? [result.data] : result.data.items;
    const contexts = await auditContexts('denial', items.map(item => item.denied_id));
    if (current !== generation) return;
    list.append(...items.map(item => card(item, contexts[item.denied_id], current)));
    caption.textContent = list.childElementCount ? '' : '没有符合条件的被拒操作。';
    cursor = focus ? null : result.data.next_cursor;
    more.hidden = cursor == null;
  }

  filters.addEventListener('submit', event => {
    event.preventDefault();
    onError('');
    void load();
  });
  more.addEventListener('click', () => void load(true));

  return {
    reset() { generation++; list.replaceChildren(); caption.textContent = ''; },
    async open(id, canDecide) {
      focus = id;
      admin = canDecide;
      heading.textContent = focus ? `被拒详情 #${focus}` : '被拒操作';
      filters.hidden = Boolean(focus);
      await load();
    },
  };
}
