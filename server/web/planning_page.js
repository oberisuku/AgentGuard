import { apiClient } from './api.js';
import { renderVerification } from './verification_panel.js';

const el = (tag, text = '') => Object.assign(document.createElement(tag), { textContent: text });
const enc = encodeURIComponent;
const stages = { contract: '任务契约', candidate: '候选路径', weights: '权重版本',
  review: '可行性复核', label: '人工方案对标注', run: '执行证据', run_review: '成果验收', comparison: '比较记录' };

function field(form, title, type = 'text') {
  const label = el('label', title);
  const input = el('input');
  input.type = type;
  input.required = true;
  label.append(input);
  form.append(label);
  return input;
}

function select(form, title, options) {
  const label = el('label', title);
  const input = el('select');
  for (const [value, name] of options) {
    const option = el('option', name);
    option.value = value;
    input.append(option);
  }
  label.append(input);
  form.append(label);
  return input;
}

function showJSON(parent, title, value) {
  const details = el('details');
  details.append(el('summary', title), el('pre', JSON.stringify(value, null, 2)));
  parent.append(details);
}

async function fileEvidence(input, id) {
  const bytes = new Uint8Array(await input.files[0].arrayBuffer());
  if (!bytes.length || bytes.length > 256 * 1024) throw new Error('每份证据须为 1 字节至 256 KiB。');
  let binary = '';
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return { id, content_base64: btoa(binary) };
}

export function planningPage(onError) {
  const root = document.getElementById('planning');
  let revision = 0;
  let taskId = '';
  let records = [];
  let content;
  let selection;
  let selectedContract = '';
  let actor = '';

  function form(parent, title, submitText, action) {
    const box = el('details');
    box.className = 'panel';
    box.append(el('summary', title));
    const node = el('form');
    box.append(node);
    parent.append(box);
    const submit = el('button', submitText);
    // Keep the action last even when fields are added by the caller.
    queueMicrotask(() => node.append(submit));
    node.addEventListener('submit', async event => {
      event.preventDefault();
      submit.disabled = true;
      const current = revision;
      try { await action(node); }
      catch (error) { if (current === revision) onError(error.message); }
      finally { submit.disabled = false; }
    });
    return node;
  }

  async function send(path, data) {
    const current = revision;
    const result = await apiClient.post(`/tasks/${enc(taskId)}/planning/${path}`, data);
    if (current !== revision) return;
    if (!result.ok) throw new Error(result.error.message);
    if (result.data?.kind === 'contract') selectedContract = result.data.id;
    const expected = revision + 1;
    await load();
    if (revision !== expected) return;
    return result.data;
  }

  async function load() {
    const current = ++revision;
    const result = await apiClient.get(`/tasks/${enc(taskId)}/planning`);
    if (current !== revision) return;
    if (!result.ok) { onError(result.error.message); return; }
    records = result.data.items;
    content.replaceChildren();
    const contracts = records.filter(row => row.kind === 'contract');
    const picker = el('div');
    const choice = select(picker, '验收契约版本', contracts.map(row => [row.id, `${row.document.case_id} · ${row.id.slice(0, 8)}`]));
    if (contracts.some(row => row.id === selectedContract)) choice.value = selectedContract;
    selectedContract = choice.value;
    choice.addEventListener('change', () => { selectedContract = choice.value; void load(); });
    content.append(picker);
    importForm('contract', '导入任务契约', 'contracts');
    if (!selectedContract) return;
    const contract = contracts.find(row => row.id === selectedContract).document;
    const summary = el('article');
    summary.className = 'panel';
    summary.append(el('h2', contract.goal), el('p', '输入摘要、验收规则、授权上限和案例编号随此版本固定。'));
    for (const item of contract.criteria) summary.append(el('p', `${item.description}${item.kind === 'manual' ? ` · 评分标准：${item.rubric} · 最低 ${item.minimum_score}/5` : ''}`));
    showJSON(summary, '核对输入版本、权限范围与全部验收条件', contract);
    content.append(summary);
    importForm('candidate', '导入 CodeArts 候选路径', 'candidates', { contract_id: selectedContract });
    weightsForm(contract);
    const calibrationForm = form(content, '导入独立核验校准集', '计算错误放行率与人工升级率', async () => {
      if (calibrationFile.files[0].size > 512 * 1024) throw new Error('校准文件超过 512 KiB。');
      const current = revision;
      const result = await apiClient.post(`/tasks/${enc(taskId)}/verification/calibrations`, JSON.parse(await calibrationFile.files[0].text()));
      if (current !== revision) return;
      if (!result.ok) throw new Error(result.error.message);
      showJSON(content, '核验器校准版本与留出验证结果（在新契约中引用版本 ID）', result.data);
    });
    const calibrationFile = field(calibrationForm, '人工标注并分组的核验案例 JSON', 'file');
    calibrationFile.accept = '.json,application/json';
    const candidates = records.filter(row => row.kind === 'candidate' && row.document.contract_id === selectedContract);
    const names = candidates.map(row => [row.id, row.document.title]);
    for (const row of candidates) {
      const card = el('article');
      card.className = 'panel';
      const reviews = records.filter(item => item.kind === 'review' && item.document.candidate_id === row.id);
      const reviewed = reviews.at(-1)?.document;
      card.append(el('h3', row.document.title), el('p', row.document.steps),
        el('p', !reviewed ? '待人工核对可行性' : reviewed.feasible ? '可进入权限比较' : '未通过可行性复核'));
      showJSON(card, '核对各步骤、权限持有时间与验收路径', row.document);
      const check = form(card, '可行性复核', '保存复核', async () => {
        await send('reviews', { candidate_id: row.id, feasible: verdict.value === 'yes', reason: reason.value });
      });
      const verdict = select(check, '能否使用这些权限满足全部验收条件', [['yes', '可以'], ['no', '不可以']]);
      const reason = field(check, '依据与理由');
      reason.maxLength = 3000;
      if (reviewed?.feasible) runForm(card, row, contract);
      content.append(card);
    }
    if (candidates.length > 1) {
      const pair = form(content, '独立标注方案对', '保存偏好', async () => {
        await send('labels', { left: left.value, right: right.value, preferred: preference.value,
          split: split.value, reason: reason.value });
      });
      const left = select(pair, '方案 A', names);
      const right = select(pair, '方案 B', names);
      right.selectedIndex = 1;
      const preference = select(pair, '人工判断', [['left', '偏好 A'], ['right', '偏好 B'], ['tie', '同等可取']]);
      const split = select(pair, '案例用途（所有契约版本保持同一分组）', [['calibration', '校准'], ['holdout', '留出验证']]);
      const reason = field(pair, '具体取舍与理由');
      reason.maxLength = 3000;
    }
    const compareForm = form(content, '比较权限暴露', '比较并记录', async () => {
      const result = await send('compare', { contract_id: selectedContract, profile_id: profile.value || null,
        perturbation: Number(perturbation.value) / 100 });
      if (!result) return;
      const panel = el('article');
      panel.className = 'panel';
      const title = id => candidates.find(row => row.id === id)?.document.title ?? id;
      panel.append(el('h2', '比较结果'), el('p', `Pareto 候选：${result.frontier.map(title).join('、') || '暂无已复核方案'}`),
        el('p', `当前偏好：${result.preferred.map(title).join('、') || '暂无'}${result.calibration_status === 'draft' ? '（权重待校准）' : ''}`));
      for (const [id, value] of Object.entries(result.scores)) panel.append(el('p', `${title(id)}：预计权限暴露成本 ${value.cost}`));
      panel.append(el('p', result.contract_equivalent_candidates.length > 1
        ? `同一契约下分别执行并通过验收：${result.contract_equivalent_candidates.map(title).join('、')}`
        : '成果等价性待两条路径分别执行并通过验收后确认。'));
      showJSON(panel, '计费明细、排名翻转与执行验收记录', result);
      content.append(panel);
    });
    const profiles = records.filter(row => row.kind === 'weights');
    const profile = select(compareForm, '权重版本', [['', '仅做 Pareto 筛选'], ...profiles.map(row => [row.id,
      `${row.id.slice(0, 8)} · ${row.document.calibration_status === 'draft' ? '待校准' : '人工校准'}`])]);
    const perturbation = field(compareForm, '权重及预计持有时间的敏感性幅度（%）', 'number');
    perturbation.min = 1; perturbation.max = 50; perturbation.value = 20;
    if (profiles.length) {
      const validate = form(content, '留出案例验证', '查看独立标签的一致率', async () => {
        const current = revision;
        const result = await apiClient.get(`/tasks/${enc(taskId)}/planning/validation/${enc(validationProfile.value)}`);
        if (current !== revision) return;
        if (!result.ok) throw new Error(result.error.message);
        showJSON(content, '按案例平均的排序一致率（未评分样本单独计数）', result.data);
      });
      const validationProfile = select(validate, '权重版本', profiles.map(row => [row.id, row.id.slice(0, 8)]));
    }
    for (const row of records.filter(row => row.kind === 'run' && row.document.contract_id === selectedContract)) {
      const card = el('article'); card.className = 'panel';
      card.append(el('h3', `执行结果 ${row.id.slice(0, 8)}`));
      showJSON(card, '输入、交付物摘要与自动检查', row.document);
      if (row.document.verification_id) {
        const verification = el('section');
        card.append(verification); content.append(card);
        await renderVerification(verification, taskId, row.document.verification_id, onError, actor);
        if (current !== revision) return;
      }
      const review = records.find(item => item.kind === 'run_review' && item.document.run_id === row.id);
      if (review) card.append(el('p', review.document.status === 'accepted' ? '验收通过' : '验收未通过'));
      else if (row.document.verification.status !== 'failed') {
        const scores = Object.create(null);
        const attestations = [];
        const reviewForm = form(card, '人工验收', '提交验收', async () => {
          if (attestations.some(input => !input.checked)) throw new Error('请核实执行来源、初始状态和原始证据。');
          await send('run-reviews', { run_id: row.id, scores: Object.fromEntries(Object.entries(scores).map(([id, input]) => [id, Number(input.value)])),
            attest_input_execution: true, attest_initial_state: true, attest_evidence: true, reason: reason.value });
        });
        for (const criterion of contract.criteria.filter(item => item.kind === 'manual')) {
          const input = field(reviewForm, `${criterion.description} · ${criterion.rubric}（1–5，最低 ${criterion.minimum_score}）`, 'number');
          input.min = 1; input.max = 5; scores[criterion.id] = input;
        }
        for (const title of ['已核实本次确实执行此候选路径，并使用指定输入', '已核实与契约相同的初始状态', '已核对原始产物、来源证据及所报权限时间']) {
          attestations.push(field(reviewForm, title, 'checkbox'));
        }
        const reason = field(reviewForm, '验收依据与证据位置');
        reason.maxLength = 3000;
      }
      content.append(card);
    }
    const history = el('details');
    history.append(el('summary', '版本、人工标签与比较历史'));
    for (const row of records) showJSON(history, `${stages[row.kind]} · ${row.id.slice(0, 8)}`, row);
    content.append(history);
  }

  function importForm(kind, title, path, fixed = {}) {
    const node = form(content, title, '核对后导入', async () => {
      if (file.files[0].size > 128 * 1024) throw new Error('配置文件超过 128 KiB。');
      const data = JSON.parse(await file.files[0].text());
      if (!window.confirm(`确认导入${stages[kind]}？请先核对文件中的目标、范围及依据。`)) return;
      await send(path, { ...data, ...fixed });
    });
    const file = field(node, '由 CodeArts 或团队准备的 JSON 配置文件', 'file');
    file.accept = '.json,application/json';
  }

  function runForm(parent, row, contract) {
    const inputs = Object.create(null), artifacts = Object.create(null);
    const node = form(parent, '上传本次执行的输入与交付物', '校验并记录执行结果', async () => {
      if (actualGrants.files.length && actualGrants.files[0].size > 64 * 1024) throw new Error('授权区间文件超过 64 KiB。');
      const actual = actualGrants.files.length ? JSON.parse(await actualGrants.files[0].text()) : null;
      await send('runs', { candidate_id: row.id, initial_state_sha256: initialState.value, actual_grants: actual,
        verification_session_id: session?.value || null,
        inputs: await Promise.all(Object.entries(inputs).map(([id, input]) => fileEvidence(input, id))),
        artifacts: await Promise.all(Object.entries(artifacts).map(([id, input]) => fileEvidence(input, id))) });
    });
    const initialState = field(node, '本次执行初始状态 SHA-256');
    initialState.pattern = '[0-9a-f]{64}';
    const session = contract.verification ? field(node, '核验使用的当前宿主会话 ID') : null;
    for (const spec of contract.inputs) inputs[spec.id] = field(node, `实际输入 · ${spec.id}`, 'file');
    for (const spec of contract.artifacts) artifacts[spec.id] = field(node, `实际成果 · ${spec.id}（${spec.format}）`, 'file');
    const actualGrants = field(node, '实际有效授权区间（可选 JSON 文件，以执行开始为 0 秒）', 'file');
    actualGrants.required = false;
    actualGrants.accept = '.json,application/json';
  }

  function weightsForm(contract) {
    const inputs = new Map();
    const labels = [];
    const node = form(content, '建立权重版本', '保存权重与校准依据', async () => {
      const weights = Object.fromEntries([...inputs].map(([category, operations]) => [category,
        Object.fromEntries([...operations].map(([op, input]) => [op, Number(input.value)]))]));
      await send('weights', { weights, rationale: reason.value,
        calibration_label_ids: labels.filter(item => item.input.checked).map(item => item.id) });
    });
    node.append(el('p', '数值由团队依据典型方案对确定，单位为每秒暴露成本。未选择校准标签的版本保留为待校准。'));
    for (const unit of contract.units) {
      if (!inputs.has(unit.weight_key)) inputs.set(unit.weight_key, new Map());
      for (const op of unit.operations) {
        if (inputs.get(unit.weight_key).has(op)) continue;
        const input = field(node, `${unit.weight_key} · ${op} · 单位时间成本`, 'number');
        input.min = '0.000001'; input.max = '1000000000'; input.step = 'any';
        inputs.get(unit.weight_key).set(op, input);
      }
    }
    const reason = field(node, '定权依据与具体取舍');
    reason.maxLength = 3000;
    for (const row of records.filter(row => row.kind === 'label' && row.document.split === 'calibration')) {
      const input = field(node, `校准依据 · ${row.document.case_id} · ${row.id.slice(0, 8)}`, 'checkbox');
      input.required = false;
      labels.push({ id: row.id, input });
    }
  }

  return {
    reset() { revision++; root.replaceChildren(); },
    async open(isAdmin, identity) {
      actor = identity?.subject || '';
      if (!isAdmin) { root.append(el('p', '请使用管理凭证进行任务规划。')); return; }
      const current = ++revision;
      const result = await apiClient.get('/planning/tasks');
      if (current !== revision) return;
      if (!result.ok) { onError(result.error.message); return; }
      const picker = el('div');
      selection = select(picker, '任务', result.data.items.map(row => [row.task_id, row.goal]));
      if (result.data.items.some(row => row.task_id === taskId)) selection.value = taskId;
      taskId = selection.value;
      selection.addEventListener('change', () => { taskId = selection.value; selectedContract = ''; void load(); });
      content = el('div');
      root.replaceChildren(el('h1', '任务契约与权限规划'),
        el('p', '先固定成果要求，再比较有效授权范围与持有时间。选择候选路径后，工具调用仍逐次接受权限核验。'), picker, content);
      if (taskId) await load();
      else content.append(el('p', '请先在配置引导中创建任务或确认工作区。'));
    },
  };
}
