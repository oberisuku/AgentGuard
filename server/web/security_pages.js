import { askUser } from './dialog.js';
import { apiClient } from './api.js';

const labels = {
  full: '可完整重放', digest_only: '仅有摘要', none: '无可验证数据',
  ok: '存证头一致', tampered: '存疑', unknown: '未知',
  consistent: '一致', inconsistent: '不一致', undeclared: '未声明', mismatch: '目标不一致',
  on: '上报正文', off: '关闭正文上报', body_on: '上报正文', body_off: '关闭正文上报',
  reorder: '乱序（已接收）', missing: '缺失（待核对）',
  message_append: '消息追加序号', source_event_legacy: '旧格式，序号校验已降级',
  applied: '已生效', not_executed: '未执行', failed: '失败', fail: '失败',
  allow: '放行', ask: '待审批', deny: '拒绝', success: '成功', conflict: '冲突',
  unconfirmed: '等待人工核对', judged_ai: '华为云 AI 判定',
  judged_builtin_degraded: '内置规则判定（AI 降级）', undetermined: '未判定', unparsable: '未判定',
  unhandled: '待处置', read: '已阅', ignored: '已忽略', linked_rollback: '已记录相关操作',
  Waiting: '待审批', Approved: '已批准', Rejected: '已拒绝', Expired: '已过期', Cancelled: '已取消',
  low: '低', medium: '中', high: '高', prompt_injection: '提示词注入',
  credential_exfiltration: '凭证外传', malicious_instruction: '恶意指令', other: '其他',
  file_chain: '本文件连续改动', selected: '勾选的操作', session_all: '整会话全部',
};
const label = value => labels[value] ?? value ?? '无';
const enc = encodeURIComponent;
const sessionPath = sid => `/sessions/${enc(sid)}`;
const time = value => new Date(value * 1000).toLocaleString();

function rollbackLink(sessionId, operationId) {
  const link = el('a', '查看该操作的回滚候选');
  link.href = '#/rollbacks?' + new URLSearchParams({ session_id: sessionId, operation_id: operationId });
  return link;
}

function el(tag, content = '', className) {
  const node = document.createElement(tag);
  node.textContent = content;
  if (className) node.className = className;
  return node;
}

function facts(parent, entries) {
  const list = el('dl');
  for (const [name, value] of entries) list.append(el('dt', name), el('dd', String(value ?? '无')));
  parent.append(list);
}

function details(parent, title) {
  const section = el('details', '', 'panel');
  section.append(el('summary', title));
  parent.append(section);
  return section;
}

function button(title, action) {
  const node = el('button', title, 'secondary');
  node.type = 'button';
  node.addEventListener('click', async () => {
    node.disabled = true;
    try { await action(node); } finally { node.disabled = false; }
  });
  return node;
}

function field(name, required = false) {
  const wrapper = el('label', name);
  const input = el('input');
  input.required = required;
  input.autocomplete = 'off';
  wrapper.append(input);
  return [wrapper, input];
}

function showPolicy(parent, policy) {
  const entries = ['codearts', 'dsh'].map(agent => [agent === 'dsh' ? 'DSH' : 'CodeArts',
    label(policy[agent].report_body)]);
  facts(parent, entries);
  parent.append(el('p', policy.note, policy.dual_end_consistency === 'inconsistent' ? 'notice' : undefined));
}

async function showIntegrity(parent, sid, request) {
  const [status, policy] = await Promise.all([
    request(apiClient.get(`/verify/${enc(sid)}`)),
    request(apiClient.get('/integrity/policy', { session_id: sid })),
  ]);
  if (!status || !policy) return;
  const card = el('article', '', 'panel');
  card.append(el('h2', status.degraded || !status.ok ? status.reason : '完整性校验通过'));
  facts(card, [['校验结果', status.ok ? '根比对通过' : '未通过'],
    ['降级', status.degraded ? '是' : '否'], ['存证头状态', label(status.state)],
    ['可验证性等级', label(status.verifiability_level)],
    ['双端一致性', label(status.dual_end_consistency)]]);
  showPolicy(card, policy);
  const seq = status.seq_alignment;
  if (seq) {
    const sequence = details(card, '消息序号对账');
    facts(sequence, [['消息 ID', seq.message_id], ['期望序号', seq.expected],
      ['收到的序号', seq.actual], ['缺口', seq.gap_type === 'none' ? '无' : label(seq.gap_type)],
      ['序号语义', label(seq.semantics_source)]]);
  }
  parent.append(card);
}

function showOperation(parent, item) {
  const target = item.observation.events.find(event => event.target)?.target;
  const title = [label(item.reconciliation.conclusion), target, item.at ? time(item.at) : null]
    .filter(Boolean).join(' · ');
  const card = details(parent, title);
  card.classList.add('evidence');
  const strip = el('div','','steps');
  for (const [title, result] of [['观测',item.observation.present?'已记录':'缺失'],['许可',item.permission.present?label(item.permission.decision):'未记录'],['执行结果',label(item.execution.state??'unknown')]]) {
    const step = el('div');
    step.append(el('span', title), el('strong',result));
    if (['失败','冲突','拒绝','目标不一致'].includes(result)) step.className='bad';
    else if (['成功','放行','已记录'].includes(result)) step.className='good';
    strip.append(step);
  }
  card.prepend(strip);
  card.prepend(card.querySelector('summary'));
  facts(card, [['会话标题', item.conversation_title], ['会话 ID', item.session_id],
    ['操作 ID', item.operation_id], ['目标一致性', label(item.target_consistency)],
    ['许可重试次数', item.retry_count]]);
  if (item.observation.events.some(event => event.type === 'fs_write_intent')) {
    card.append(rollbackLink(item.session_id, item.operation_id));
  }
  for (const line of item.reconciliation.basis) card.append(el('p', line));
  for (const [key, heading] of [['observation', '观测'], ['permission', '许可'], ['execution', '执行结果']]) {
    const piece = details(card, heading);
    const data = item[key];
    if (key === 'observation' && data.present) {
      for (const event of data.events) {
        piece.append(el('p', `${event.type} · ${event.target ?? '无目标'} · 审计 #${event.audit_id}`));
      }
    } else if (key === 'permission' && data.present) {
      facts(piece, [['裁决', label(data.decision)], ['依据', data.basis], ['本次审批', label(data.approval_state)],
        ['许可来源', data.approver_source], ['审计记录', data.audit_id]]);
      for (const review of data.approval_history ?? []) {
        const when = review.decided_at ? ' · ' + time(review.decided_at) : '';
        piece.append(el('p', `审批 #${review.approval_id} · ${label(review.state)}${when}`));
      }
    } else if (key === 'execution') {
      facts(piece, [['状态', label(data.state)], ['结果摘要', data.digest], ['审计记录', data.audit_id]]);
    } else {
      piece.append(el('p', '没有上报记录。'));
    }
  }
}

async function showOperations(parent, sid, request, cursor) {
  const query = { ...(sid ? { session_id: sid } : {}), ...(cursor ? { cursor } : {}) };
  const page = await request(apiClient.get('/operations', query));
  if (!page) return;
  if (!page.items.length) parent.append(el('p', '没有操作记录。'));
  for (const item of page.items) showOperation(parent, item);
  if (page.next_cursor) parent.append(button('加载更多', async control => {
    await showOperations(parent, sid, request, page.next_cursor);
    control.remove();
  }));
}

async function showRollbackHistory(parent, sid, request) {
  const history = await request(apiClient.get(`${sessionPath(sid)}/rollbacks`));
  if (!history) return;
  parent.replaceChildren(el('h2', '回滚历史'));
  if (!history.items.length) parent.append(el('p', '没有回滚记录。'));
  for (const row of history.items) {
    const card = details(parent, `${time(row.at)} · ${label(row.mode)}`);
    facts(card, [['触发人', row.triggered_by], ['二次确认', row.double_confirmed ? '已确认' : '无'],
      ['操作', row.plan.flat().join('、')]]);
    if (!row.response || row.response.pending) card.append(el('p', '尚有写回结果未确认。'));
    for (const item of row.response?.results ?? []) {
      card.append(el('p', `${item.file} · ${label(item.result)} ${item.removed ? '已恢复为不存在。' : ''} ${item.reason ?? ''}`));
    }
  }
}

async function showRollbacks(parent, sid, request, isAdmin, auth, focusOperation, previousStatus = '') {
  const path = sessionPath(sid);
  const canWrite = isAdmin;
  const card = el('section', '', 'panel');
  const history = el('section');
  const status = el('p', previousStatus);
  status.setAttribute('role', 'status');
  const result = await request(apiClient.get(`${path}/rollback-candidates`));
  if (!result) return;
  async function run(body) {
    status.textContent = '等待宿主写回结果…';
    const key = Array.from(crypto.getRandomValues(new Uint32Array(4))).join('-');
    const output = await request(apiClient.post(`${path}/rollback`, { ...body, triggered_by: auth.subject }, key));
    if (!output) {
      status.textContent = '';
      await showRollbackHistory(history, sid, request);
      return;
    }
    status.textContent = output.pending ? '尚有写回结果未确认。' : output.replayed ? '已处理，未再次下发。' :
      `成功 ${output.summary.success} 项，失败 ${output.summary.failed} 项，冲突 ${output.summary.conflict} 项，未确认 ${output.summary.unconfirmed} 项。`;
    await showRollbacks(parent, sid, request, isAdmin, auth, focusOperation, status.textContent);
  }
  card.append(el('h2', '回滚候选'));
  if (!result.items.length) card.append(el('p', '没有回滚候选。'));
  if (focusOperation && !result.items.some(item => item.operation_id === focusOperation)) {
    card.append(el('p', '该操作在此会话没有回滚候选。'));
  }
  const options = [];
  let focusedRow;
  for (const item of result.items) {
    const row = el('p');
    const name = [item.affected_file, item.at ? time(item.at) : null].filter(Boolean).join(' · ');
    if (item.operation_id === focusOperation) {
      row.tabIndex = -1;
      row.append(el('strong', '所选操作 '));
      focusedRow = row;
    }
    if (canWrite && item.rollbackable) {
      const checkbox = el('input');
      checkbox.type = 'checkbox';
      const option = el('label');
      option.append(checkbox, document.createTextNode(name));
      options.push([checkbox, item.operation_id]);
      row.append(option, button(item.restore_action === 'remove' ? '移除本次新建文件' : '恢复到本次写入前', async () => {
        const action = item.restore_action === 'remove' ? '恢复为不存在，将删除本次新建的文件' : '恢复到本次写入前';
        if (await askUser(`将 ${item.affected_file} ${action}？会撤销 ${item.operation_count} 次连续写入。`)) {
          return run({ mode: 'file_chain', operation_id: item.operation_id });
        }
      }));
    } else {
      row.append(document.createTextNode(name));
    }
    const audit = details(card, `${name} · 操作详情`);
    facts(audit, [['操作 ID', item.operation_id], ['阻断版本', item.blocking_operation_id]]);
    card.insertBefore(row, audit);
    const note = item.not_rollbackable_reason ?? `将撤销 ${item.operation_count} 次连续写入，提交时由宿主核对当前文件。`;
    card.insertBefore(el('p', note, 'approval-meta'), audit);
  }
  if (canWrite && options.length) card.append(button('回滚勾选的操作', async () => {
    const operation_ids = [...new Set(options.filter(([box]) => box.checked).map(([, id]) => id))];
    if (!operation_ids.length) { status.textContent = '请先勾选操作。'; return; }
    const removes = result.items.some(item => operation_ids.includes(item.operation_id) && item.restore_action === 'remove');
    if (await askUser(`回滚勾选的 ${operation_ids.length} 项操作？${removes ? '包含将新建文件删除、恢复为不存在。' : ''}`)) {
      return run({ mode: 'selected', operation_ids });
    }
  }));
  if (isAdmin) {
    const advanced = details(card, '整会话全部回滚（危险操作）');
    advanced.append(button('请求确认', async () => {
      const challenge = await request(apiClient.post(`${path}/rollback-confirmation`));
      if (challenge && await askUser(`确认回滚本会话的全部文件改动？本次计划包含 ${challenge.operation_count} 条写入记录，其中 ${challenge.remove_file_count ?? 0} 个新建文件将删除并恢复为不存在。`)) {
        await run({ mode: 'session_all', confirm_token: challenge.confirm_token });
      }
    }));
  }
  parent.replaceChildren(card, status, history);
  focusedRow?.focus();
  await showRollbackHistory(history, sid, request);
}

// The API stores "other" as a placeholder for incomplete assessments.
export function assessment(item) {
  switch (item.judge_status) {
    case 'undetermined': return '未能完成语义判定';
    case 'unparsable': return '消息无法解析';
    case 'judged_ai':
    case 'judged_builtin_degraded': return '';
    default: return '待核对判定状态';
  }
}

async function showAlerts(parent, sid, request, range, cursor, focusAlert) {
  const query = { ...range, ...(sid ? { session_id: sid } : {}), ...(cursor ? { cursor } : {}) };
  const page = await request(apiClient.get('/alerts', query));
  if (!page) return;
  if (!page.items.length) parent.append(el('p', '没有语义告警。'));
  for (const item of page.items) {
    const card = details(parent, `${label(item.judge_status)} · ${assessment(item) || label(item.risk_type)} · ${label(item.disposition)}`);
    card.classList.add('alert-detail');
    const body = el('div');
    const path = `/alerts/${item.alert_id}`;
    async function load() {
      const alert = await request(apiClient.get(path));
      if (!alert) return;
      body.replaceChildren(el('p', alert.snippet_summary));
      facts(body, [['会话', alert.session_id], ['时间', time(alert.at)], ['严重度', assessment(alert) ? '未评估' : label(alert.severity)],
        ['判定状态', label(alert.judge_status)], ['处置', label(alert.disposition)],
        ['消息 ID', alert.related_message_id], ['关联操作', alert.related_operation_id]]);
      for (const row of alert.history) body.append(el('p', `${time(row.at)} · ${row.actor} · ${label(row.disposition)}`));
      async function disposition(action, operation_id) {
        if (await request(apiClient.post(`${path}/disposition`, { action, operation_id }))) await load();
      }
      if (alert.related_operation_id) body.append(rollbackLink(alert.session_id, alert.related_operation_id));
      const [operationField, operation] = field('相关操作 ID');
      body.append(button('标为已阅', () => disposition('read')), button('忽略', () => disposition('ignore')),
        operationField, button('记录相关操作', () => {
          if (operation.value.trim()) return disposition('link_rollback', operation.value.trim());
          operation.focus();
        }));
      card.querySelector('summary').textContent =
        `${label(alert.judge_status)} · ${assessment(alert) || label(alert.risk_type)} · ${label(alert.disposition)}`;
    }
    card.append(body);
    card.addEventListener('toggle', () => { if (card.open && !body.hasChildNodes()) void load(); });
    if (String(item.alert_id) === focusAlert) card.open = true;
  }
  if (page.next_cursor) parent.append(button('加载更多', async control => {
    await showAlerts(parent, sid, request, range, page.next_cursor);
    control.remove();
  }));
}

const pages = { integrity: showIntegrity, operations: showOperations, rollbacks: showRollbacks, alerts: showAlerts };

export function securityPage(name, onError) {
  const root = document.querySelector(`#${name} > div`);
  let revision = 0;
  return {
    reset() { revision++; root.replaceChildren(); },
    async open(isAdmin, auth, route = new URLSearchParams()) {
      const required = name === 'integrity' || name === 'rollbacks';
      const query = el('form', '', 'panel permission-lookup');
      const [sessionField, input] = field(required ? '会话 ID' : '会话 ID（可选）', required);
      input.value = route.get('session_id') ?? '';
      const focusOperation = route.get('operation_id');
      const focusAlert = route.get('alert_id');
      const submit = el('button', name === 'integrity' ? '校验' : '查询');
      const output = el('div');
      input.placeholder = required ? '输入会话 ID' : '留空查询所有可见会话';
      query.append(sessionField);
      if (name === 'operations') root.append(el('p','展开记录，分别核对观测、许可和执行回执。批准一次不代表宿主已执行成功。','helper'));
      if (name === 'rollbacks') root.append(el('p','查询候选不会写入文件。请先核对受影响的文件及连续改动范围。','helper'));
      const rangeFields = {};
      if (name === 'alerts') {
        root.append(el('p', '语义检测仅生成告警，许可裁决与执行流程照常运行。'));
        for (const [key, text] of [['from_at', '开始时间'], ['to_at', '结束时间']]) {
          const [wrapper, control] = field(text);
          control.type = 'datetime-local';
          rangeFields[key] = control;
          query.append(wrapper);
        }
      }
      query.append(submit);
      root.append(query, output);
      async function load() {
        const current = ++revision;
        const sid = input.value.trim();
        const panel = el('div');
        output.replaceChildren(panel);
        onError();
        const request = async pending => {
          const result = await pending;
          if (current !== revision) return null;
          if (!result.ok) { onError(result.error.message); return null; }
          return result.data;
        };
        if (required && !sid) { input.focus(); return; }
        if (name === 'rollbacks') await showRollbacks(panel, sid, request, isAdmin, auth,
          sid === route.get('session_id') ? focusOperation : null);
        else if (name === 'alerts') {
          const range = {};
          for (const [key, control] of Object.entries(rangeFields)) {
            if (control.value) range[key] = new Date(control.value).getTime() / 1000;
          }
          await showAlerts(panel, sid, request, range, undefined, focusAlert);
        }
        else await pages[name](panel, sid, request);
      }
      query.addEventListener('submit', event => { event.preventDefault(); void load(); });
      if (!required || input.value) await load();
    },
  };
}
