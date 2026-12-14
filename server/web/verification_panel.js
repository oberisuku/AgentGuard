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

function renderRecovery(root, snapshot) {
  const recovery = snapshot?.recovery;
  if (!recovery) return;
  const panel = el('details');
  panel.className = 'panel';
  const changed = snapshot.gaps.some(g => g.reason === 'changed');
  const checks = { verified: '结果与原始记录一致', input_changed: '依赖已变化',
    cache_missing: '缓存缺失', value_mismatch: '缓存值与摘要不符',
    reference_missing: '缺少原始核验记录', reference_mismatch: '与原始核验记录不符' };
  panel.open = changed || recovery.nodes.some(n => n.integrity &&
    !['verified', 'input_changed'].includes(n.integrity));
  const names = { changed: '输入已变化', unchanged: '输入一致', reused: '沿用原结果', recomputed: '已重算' };
  const reasons = {
    baseline_unavailable: '原始输入无法建立可信基线，请核对格式、字段和契约版本。',
    incomplete_evidence: '缺少完整字段或无法计算，已退回整份文件核验。',
    source_disagreement: '同一输入的多个来源版本不一致，请先核对来源。',
    verification_required: '请先核实缺失、过期或冲突的证据及权限。',
    legacy_snapshot: '历史结果缺少缓存核验记录，下次补证或验收时将从源文件重算。',
    not_collected: '请先向事实来源补证。',
  };
  if (recovery.mode === 'strict') {
    panel.append(el('summary', '依赖核验 · 暂停复用'), el('p', reasons[recovery.reason] || '请核对完整输入。'));
  } else {
    const count = status => recovery.nodes.filter(n => n.status === status).length;
    panel.append(el('summary', `依赖核验 · 沿用 ${count('reused')} 项，重算 ${count('recomputed')} 项`));
    for (const node of recovery.nodes) {
      const from = node.evidence_id || node.depends_on.join('、');
      const value = node.value == null ? '' : ' · ' + node.value;
      const check = checks[node.integrity] ? ' · ' + checks[node.integrity] : '';
      panel.append(el('p', `${from} → ${node.id}${check} · ${names[node.status]}${value}`));
    }
    if (changed) panel.append(el('p', '输入版本已改变。中间结果可用于修订，最终验收仍需匹配契约中的原始版本，或按新契约重新提交。'));
  }
  root.append(panel);
}

function renderShadow(root, shadow) {
  if (!shadow || shadow.reason === 'fixed_rule') return;
  const names = { collect: '机器补证', source_owner: '请来源负责人补证', model: '独立模型复核',
    human: '人工复核', selective: '局部重算', full: '完整重算' };
  const reasons = { no_profile: '契约未绑定对照版本', no_samples: '缺少同类样本',
    profile_mismatch: '版本或影响等级不匹配', model_mismatch: '验证器与样本不匹配',
    insufficient_samples: '有效样本量不足', risk_limit: '候选动作的风险上界均超限',
    holdout_failed: '校准首选未通过留出检验', tie: '不同动作的预期损失相同' };
  const panel = el('details');
  panel.className = 'panel';
  panel.open = shadow.agrees === false;
  const choice = names[shadow.recommendation];
  panel.append(el('summary', choice ? '后台对照 · 建议' + choice : '后台对照 · 暂无建议'),
    el('p', (names[shadow.reference] ? '当前规则采用' + names[shadow.reference] + '。' : '') +
      '对照计算不触发操作，也不改变验收结论。'));
  if (shadow.reason) panel.append(el('p', reasons[shadow.reason] || '暂无可用数据'));
  if (shadow.candidates) {
    const percent = value => (100 * value).toFixed(2) + '%';
    const fmt = value => Number(value.toPrecision(6));
    panel.append(el('p', `成本单位为${shadow.cost_unit}，每次错误损失 ${shadow.loss_per_error}，风险上限 ${percent(shadow.maximum_residual_risk)}，每组至少 ${shadow.minimum_cases} 例。`));
    for (const item of shadow.candidates) {
      const { calibration: c, holdout: h } = item;
      panel.append(el('strong', `${names[item.action]} · 预期损失 ${fmt(item.expected_loss)}`),
        el('p', `核验 ${item.verification} + 恢复 ${item.recovery} + 剩余风险损失 ${fmt(item.residual_loss)}`),
        el('p', `校准错误 ${c.errors}/${c.cases}，风险上界 ${percent(c.upper_95)}。留出错误 ${h.errors}/${h.cases}，风险上界 ${percent(h.upper_95)}。`));
    }
  }
  root.append(panel);
}

function renderRecheck(root, snapshot, caseId) {
  const { feedback, recheck } = snapshot ?? {};
  if (!feedback) return;
  const messages = {
    no_budget: '契约未分配独立复验预算。',
    invalid_report_field: '请核对契约指定的 JSON 成果字段，字段应为数值。',
    wait_for_evidence: '等待完整、有效且版本一致的源文件证据。',
    unavailable: '本次独立核算无法完成，请检查数据格式和校准配置。',
    revise_artifact: '成果与源文件核算不符，请核对下列节点并提交修订结果。',
    review_calculation: 'Hub 计算结果与独立核算不符，请复核计算过程。',
    partial_match: '预算内已查项一致，仍有未查项。',
    checked_match: '所有指定数值均与源文件核算一致。',
  };
  const modes = { fixed: '固定规则', adaptive: '分来源估计', pooled: '合并来源保护' };
  const panel = el('details');
  panel.className = 'panel';
  panel.open = ['invalid_report_field', 'revise_artifact', 'review_calculation', 'unavailable'].includes(feedback.advice);
  panel.append(el('summary', '独立复验 · ' + messages[feedback.advice]));
  if (recheck) {
    panel.append(el('p', `${modes[recheck.mode]} · 已核对 ${recheck.spent}/${recheck.total} 项 · 预算 ${recheck.budget}`));
    for (const item of recheck.trace) {
      const findings = [];
      if (item.artifact_mismatch) findings.push('成果不符');
      if (item.hub_mismatch) findings.push('Hub 计算不符');
      const scope = item.future_tasks == null ? '' : ' · 关联后续任务 ' + item.future_tasks + ' 个';
      panel.append(el('p', item.node + ' · ' + (findings.join('、') || '一致') + scope));
    }
    const next = recheck.successors;
    if (recheck.discovery) {
      const info = recheck.discovery;
      panel.append(el('p', info.revised ? '修订产生新版本，原版自动发现的关系不再沿用。' :
        info.truncated ? '依赖图超过分析上限，本轮仅使用原契约。' :
        '本轮调度自动纳入 ' + info.count + ' 个后续任务。'));
    }
    if (next?.total) {
      panel.append(el('p', '契约声明后续任务 ' + next.total + ' 个，按依赖关系追踪。'));
      if (next.divergent.length) panel.append(el('p', '依赖错项的后续任务 · ' + next.divergent.join('、')));
      if (next.unchecked.length) panel.append(el('p', '仍有输入未复验的后续任务 · ' + next.unchecked.join('、')));
      if (!next.divergent.length && !next.unchecked.length) panel.append(el('p', '关联的复验指标均已核对一致。'));
    }
    if (recheck.transition) panel.append(el('p', '本次观测后的策略为' + modes[recheck.transition.next_mode] + '。'));
  }
  panel.append(el('p', '复验只提供建议，审批与验收仍由原流程处理。'),
    el('p', 'MCP 工具 verification_feedback · 核验 ID ' + caseId));
  root.append(panel);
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
  renderRecovery(root, result.data.trusted_state);
  renderRecheck(root, result.data.trusted_state, caseId);
  if (state.repair) {
    const repair = state.repair;
    const reasons = { attempt_limit: '重试次数已用完', cost_limit: '修订预算不足',
      evidence_changed: '版本、权限或证据状态已变化', review_calculation: 'Hub 与独立核算不一致',
      partial_match: '只完成了部分核验', revision_failed: '修订结果未通过契约检查',
      invalid_report_field: '成果字段缺失或格式错误', plan_changed: '候选路径审批状态变化',
      review_started: '已有人工或模型决定', unavailable: '无法取得独立核算结果' };
    const message = repair.status === 'revised' ? '新版本 ' + repair.run_id.slice(0, 8) + ' 等待独立验收' :
      repair.status === 'unchanged' ? '已核对，无需修改' : '转人工核对 · ' + (reasons[repair.reason] || '需核实任务条件');
    root.append(el('p', `局部修订 · ${message} · 尝试 ${repair.attempts} 轮，成本 ${repair.spent}`));
  }
  renderShadow(root, result.data.shadow);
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
  if (state.supplements < policy.max_supplements && !['model_pending', 'collect_pending', 'configure'].includes(decision.action)
      && (decision.action !== 'revise' || (policy.recheck && result.data.trusted_state?.feedback?.advice === 'wait_for_evidence'))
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
