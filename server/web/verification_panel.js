import { apiClient } from './api.js';

const el = (tag, text = '') => Object.assign(document.createElement(tag), { textContent: text });
const actions = { ready: '核验条件已满足', collect: '需要补充事实', reconcile: '证据冲突，暂停重试',
  configure: '等待任务负责人配置可接受终态',
  human: '等待责任人核验', human_authorization: '等待权限管理或审批', blocked: '当前动作被阻止',
  model: '需要独立语义复核', model_pending: '独立语义复核进行中', collect_pending: '事实补证进行中', revise: '需要修订成果' };

function field(form, title, type = 'text') {
  const label = el('label', title), input = el(type === 'textarea' ? 'textarea' : 'input');
  if (type !== 'textarea') input.type = type;
  input.required = true;
  label.append(input); form.append(label);
  return input;
}

export async function renderVerification(root, task, caseId, onError, actor) {
  const path = `/tasks/${encodeURIComponent(task)}/verification/cases/${encodeURIComponent(caseId)}`;
  const result = await apiClient.get(path);
  if (!root.isConnected) return;
  if (!result.ok) { onError(result.error.message); return; }
  const { policy, state, decision } = result.data;
  root.replaceChildren(el('h3', '证据核验'), el('p', actions[decision.action] || decision.action), el('p', decision.reason));
  root.append(el('p', `已补证 ${state.supplements}/${policy.max_supplements} 轮，模型调用 ${state.model_calls}/${policy.max_model_calls} 次。`));
  root.append(el('p', '此处的就绪状态用于成果验收，执行操作仍须通过原有权限、租约与审批检查。'));
  if (policy.semantic_question) root.append(el('p', '固定复核问题：' + policy.semantic_question));
  if (state.claim) {
    const claim = el('details');
    claim.append(el('summary', '本次实际成果的待核验片段'), el('pre', state.claim));
    if (state.claim_digest) claim.append(el('p', '片段 SHA-256：' + state.claim_digest));
    root.append(claim);
  }
  async function send(suffix, body) {
    const response = await apiClient.post(path + suffix, body);
    if (!root.isConnected) return;
    if (!response.ok) { onError(response.error.message); return; }
    await renderVerification(root, task, caseId, onError, actor);
  }
  function button(title, suffix) {
    const button = el('button', title);
    button.type = 'button';
    button.addEventListener('click', async () => {
      button.disabled = true;
      try { await send(suffix); }
      finally { button.disabled = false; }
    });
    root.append(button);
  }
  if (state.supplements < policy.max_supplements && !['model_pending', 'collect_pending', 'revise', 'configure'].includes(decision.action)
      && (decision.action !== 'blocked' || decision.forbidden?.length)) {
    button('向事实来源补证／重新核对', '/collect');
  }
  if (decision.action === 'model') button('调用独立语义验证器', '/model');
  if (decision.action === 'human_authorization') {
    const link = el('a', '打开现有审批入口'); link.href = '#/approvals'; root.append(link);
  }
  for (const spec of policy.requirements) {
    const fact = state.facts[spec.id];
    const block = el('details');
    block.append(el('summary', `${spec.question} · ${fact?.status || '尚未取得'}`));
    if (spec.source === 'operation') block.append(el('p', spec.expected_states?.length
      ? '可接受终态：' + spec.expected_states.join('、') : '请由任务负责人创建声明可接受终态的新契约版本。'));
    block.append(el('p', `来源：${spec.source}${spec.path ? ' · 目标：' + spec.path : ''}${spec.operation_id ? ' · 操作 ID：' + spec.operation_id : ''}`));
    if (fact) block.append(el('pre', JSON.stringify(fact, null, 2)));
    if (spec.source === 'review' && policy.escalation_owners.includes(actor)) {
      const form = el('form');
      const text = field(form, '已向原始来源核实的事实', 'textarea'); text.maxLength = 8192;
      const reference = field(form, '原始证据位置或外部请求 ID'); reference.maxLength = 1000;
      const attest = field(form, '我已核实原始来源', 'checkbox');
      const submit = el('button', '保存核实证据'); form.append(submit);
      form.addEventListener('submit', async event => {
        event.preventDefault(); submit.disabled = true;
        try { await send('/facts', { evidence_id: spec.id, text: text.value, reference: reference.value, attest_source: attest.checked }); }
        finally { submit.disabled = false; }
      });
      block.append(form);
    }
    root.append(block);
  }
  if (state.semantic) {
    const details = el('details');
    details.append(el('summary', '模型依据与未解决分歧'), el('pre', JSON.stringify(state.semantic, null, 2)));
    root.append(details);
  }
  const history = el('details');
  history.append(el('summary', '每次补证、模型调用和人工决定的依据'), el('pre', JSON.stringify(result.data.history || [], null, 2)));
  root.append(history);
  if (decision.action !== 'human' || decision.missing?.length) return;
  const questions = decision.questions?.length ? policy.human_questions.filter(question =>
    decision.questions?.includes(question.id)) : [{ id: '__review__', question: decision.reason,
      owners: policy.escalation_owners, options: [] }];
  for (const question of questions) {
    root.append(el('p', `${question.question} · 责任主体：${question.owners.join('、')}`));
    if (!question.owners.includes(actor)) continue;
    const form = el('form');
    let option;
    if (question.options.length) {
      const label = el('label', '选择业务口径或风险方案'); option = el('select');
      for (const value of question.options) { const choice = el('option', value); choice.value = value; option.append(choice); }
      label.append(option); form.append(label);
    }
    const outcomeLabel = el('label', '对当前成果的决定'), outcome = el('select');
    for (const [value, name] of [['approve', '确认当前成果'], ['revise', '要求修订后重新提交'], ['reject', '拒绝']]) {
      const choice = el('option', name); choice.value = value; outcome.append(choice);
    }
    outcomeLabel.append(outcome); form.append(outcomeLabel);
    const reason = field(form, '决定依据与原始证据位置', 'textarea'); reason.maxLength = 3000;
    const attest = field(form, '我已核对当前成果、事实和本次决定的影响', 'checkbox');
    const submit = el('button', '记录责任人决定'); form.append(submit);
    form.addEventListener('submit', async event => {
      event.preventDefault(); submit.disabled = true;
      try { await send('/decide', { question_id: question.id, option: option?.value || '', outcome: outcome.value,
        reason: reason.value, attest_current_artifact: attest.checked }); }
      finally { submit.disabled = false; }
    });
    root.append(form);
  }
}
