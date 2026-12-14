import { apiClient } from './api.js';
import { auditContexts, auditOperation, auditReason, auditTime, auditTitle } from './audit_context.js';

export function approvalPage({ list, status, heading, onError }) {
  let generation = 0;

  const states = {
    Waiting: '待审批', Approved: '已批准', Rejected: '已拒绝',
    Cancelled: '已取消', Expired: '已过期',
  };

  function make(tag, text, className) {
    const element = document.createElement(tag);
    element.textContent = text;
    if (className) element.className = className;
    return element;
  }

  function card(item, context, canDecide, focus, currentGeneration) {
    const id = encodeURIComponent(item.approval_id);
    const element = make('article', '', 'panel approval-card');
    const badge = make('span',states[item.state] ?? item.state,'chip');
    element.append(badge,make('h2', auditTitle(item, context)),
      make('p', auditOperation(item, context),'target-path'),
      make('p', `${states[item.state] ?? item.state} · 发起于 ${auditTime(item.created_at)}`, 'approval-meta'),
      make('p', `审批原因 · ${auditReason(item)}`));
    const meta=make('details','');
    meta.append(make('summary','技术详情'),
      make('p', `任务 ${item.task_id} · 会话 ID ${item.session_id} · 审批 #${item.approval_id}`, 'approval-meta'));
    element.append(meta);
    if (item.state === 'Approved' && item.scope) {
      const scopes = { once: '仅本次', session: '当前会话', task: '当前任务', long: '长期' };
      element.append(make('p', `批准范围 · ${scopes[item.scope] ?? item.scope}`, 'approval-meta'));
    }
    if (item.decided_by && item.decided_at) {
      element.append(make('p', `处理人 ${item.decided_by} · ${auditTime(item.decided_at)}`, 'approval-meta'));
    }
    if (!focus) {
      const link = make('a', '查看审批详情');
      link.href = `#/approvals/${id}`;
      element.append(link);
    }
    if (item.state !== 'Waiting') return element;

    element.append(make('p', `截止 ${new Date(item.expires_at * 1000).toLocaleString()}`, 'approval-meta'));
    if (!canDecide) return element;

    const actions = make('div', '', 'approval-actions');
    const approve = make('button', '批准一次');
    const reject = make('button', '拒绝', 'secondary');
    const note = make('span','仅授权当前操作，不会改变后续权限。','approval-meta');
    const repeat=make('button','本会话允许重复写入此文件','secondary');
    actions.append(approve, reject);
    if(item.target_type==='file' && item.operation==='write') {
      repeat.onclick=()=>void decide('approve','session');
      actions.append(repeat);
      note.textContent='会话授权只适用于此文件的同类写入。';
    }
    actions.append(note);
    element.append(actions);
    const decide = async (action,scope="once") => {
      repeat.disabled = approve.disabled = reject.disabled = true;
      const result = await apiClient.post(`/approvals/${id}/decide`, { action, scope });
      if (generation !== currentGeneration) return;
      if (!result.ok) {
        onError(result.error.message);
        if (result.error.status !== 409 && result.error.status !== 410) {
          repeat.disabled = approve.disabled = reject.disabled = false;
          return;
        }
      }
      await load(focus, canDecide, result.ok ?
        `审批 #${item.approval_id} ${states[result.data.state] ?? result.data.state}。` : '');
    };
    approve.addEventListener('click', () => void decide('approve'));
    reject.addEventListener('click', () => void decide('reject'));
    return element;
  }

  async function load(focus, canDecide, resultMessage = '') {
    const current = ++generation;
    heading.textContent = focus ? `审批 #${focus}` : '待审批';
    list.replaceChildren();
    status.textContent = '正在加载审批…';
    const result = await apiClient.get(focus ? `/approvals/${encodeURIComponent(focus)}` : '/approvals/pending');
    if (generation !== current) return;
    if (!result.ok) {
      onError(result.error.message);
      status.textContent = '';
      return;
    }
    const items = focus ? [result.data] : result.data.items;
    const contexts = await auditContexts('approval', items.map(item => item.approval_id));
    if (generation !== current) return;
    for (const item of items) list.append(card(item, contexts[item.approval_id], canDecide, focus, current));
    status.textContent = resultMessage || (items.length ? '' : '当前没有待审批请求。');
  }

  return { load, reset: () => { generation++; list.replaceChildren(); } };
}
