import { askUser } from './dialog.js';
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
  let latestRevision;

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

  function dependencies(card, run, current) {
    const button = el('button', '查看后续任务依赖');
    const box = el('div');
    box.setAttribute('aria-live', 'polite');
    button.type = 'button';
    button.onclick = async () => {
      button.disabled = true;
      try {
        const reply = await apiClient.get(`/tasks/${enc(taskId)}/planning/runs/${enc(run.id)}/dependencies`);
        if (current !== revision) return;
        if (!reply.ok) throw new Error(reply.error.message);
        button.textContent = '重新查询后续依赖';
        const { edges, truncated } = reply.data;
        box.replaceChildren();
        if (truncated) {
          box.append(el('p', '当前任务或关系超过分析上限，未采用不完整的依赖图。'));
          return;
        }
        if (!edges.length) {
          box.append(el('p', '当前没有匹配的后续任务。'));
          return;
        }
        const grades = { observed: '版本与取证一致', version_changed: '同一资源的不同版本', ambiguous: '存在多个可能的来源',
          unverified: '缺少有效使用记录', content_only: '仅内容相同', semantic: '语义线索' };
        box.append(el('p', '按最新契约和验收记录查询。本次查询不会改变原复验顺序。'));
        for (const edge of edges) {
          const link = el('details');
          link.append(el('summary', grades[edge.reason] + ' · ' + edge.producer + ' → ' + edge.consumer),
            el('p', '成果 ' + edge.artifact + ' → 输入 ' + edge.input));
          if (edge.operation) link.append(el('p', '相同会话和目标有成功操作回执。'));
          if (edge.projections.length) link.append(el('p', '下游取值节点 · ' + edge.projections.join('、')));
          if (edge.calculations.length) link.append(el('p', '下游已复验成果 · ' + edge.calculations.join('、')));
          link.append(el('p', edge.checks.length ? '关联本次复验指标 · ' + edge.checks.join('、') :
            '未关联可调度的复验指标。'));
          box.append(link);
        }
      } catch (error) {
        if (current === revision) box.replaceChildren(el('p', error.message));
      } finally {
        button.disabled = false;
      }
    };
    card.append(button, box);
  }

  function recoveryForm(card, run, current) {
    const path = `/tasks/${enc(taskId)}/planning/runs/${enc(run.id)}/recovery`;
    const panel = el('details');
    const status = el('p');
    const files = el('form');
    const downloads = el('div');
    let attempt = 0;
    const reset = () => {
      attempt++;
      downloads.replaceChildren();
      status.textContent = '';
    };
    const download = (title, filename, content) => {
      const button = el('button', title);
      button.type = 'button';
      button.onclick = () => {
        const link = document.createElement('a');
        link.href = URL.createObjectURL(new Blob([content], { type: 'application/octet-stream' }));
        link.download = filename;
        link.click();
        setTimeout(() => URL.revokeObjectURL(link.href), 1000);
      };
      downloads.append(button);
    };
    panel.append(el('summary', '按新数据恢复关联任务'), files, status, downloads);
    card.append(panel);
    panel.ontoggle = async () => {
      reset();
      files.replaceChildren();
      files.onsubmit = null;
      if (!panel.open) return;
      const ticket = attempt;
      status.textContent = '正在核对依赖…';
      try {
        const response = await apiClient.get(path);
        if (ticket !== attempt || current !== revision) return;
        if (!response.ok) throw new Error(response.error.message);
        const { steps, snapshot } = response.data;
        files.append(el('p', '生成待验收的副本，保留原文件和原审批记录。'));
        const controls = steps.map((step, index) => {
          files.append(el('h3', step.task + ' · ' + step.run_id.slice(0, 8)));
          for (const [key, [source, artifact]] of Object.entries(step.links)) {
            files.append(el('p', key + ' ← ' + source + ' / ' + artifact));
          }
          const group = (title, ids) => ids.map(id => [id, field(files, title + ' · ' + id, 'file')]);
          return { run_id: step.run_id, inputs: group(index ? '未变的输入' : '最新输入', step.inputs),
            artifacts: group('已验收的原成果', step.artifacts) };
        });
        status.textContent = '';
        const submit = el('button', '生成并核对新版本');
        files.append(submit);
        files.onchange = reset;
        files.onsubmit = async event => {
          event.preventDefault();
          reset();
          const request = attempt;
          submit.disabled = true;
          try {
            const read = pairs => Promise.all(pairs.map(([id, input]) => fileEvidence(input, id)));
            const uploads = await Promise.all(controls.map(async c => ({
              run_id: c.run_id, inputs: await read(c.inputs), artifacts: await read(c.artifacts)
            })));
            if (request !== attempt || current !== revision) return;
            const result = await apiClient.post(path, { snapshot, uploads });
            if (request !== attempt || current !== revision) return;
            if (!result.ok) throw new Error(result.error.message);
            status.textContent = '请按任务顺序导入新契约和候选路径，重新提交成果验收。';
            for (const step of result.data.steps) {
              const prefix = step.run_id.slice(0, 8);
              downloads.append(el('h3', step.task), el('p', '重算 ' + (step.recomputed.join('、') || '无') +
                ' · 沿用 ' + (step.reused.join('、') || '无')));
              download('下载新契约', prefix + '-contract.json', JSON.stringify(step.contract, null, 2));
              download('下载候选路径', prefix + '-candidate.json', JSON.stringify(step.candidate, null, 2));
              for (const [i, item] of step.artifacts.entries()) {
                const type = step.contract.artifacts.find(a => a.id === item.id).format;
                download('下载 ' + item.id, prefix + '-' + (i + 1) + '.' + type,
                  Uint8Array.from(atob(item.content_base64), c => c.charCodeAt(0)));
              }
            }
          } catch (error) {
            if (request === attempt) status.textContent = error.message;
          } finally { submit.disabled = false; }
        };
      } catch (error) {
        if (ticket === attempt) status.textContent = error.message;
      }
    };
  }

  async function send(path, data) {
    const current = revision;
    const result = await apiClient.post(`/tasks/${enc(taskId)}/planning/${path}`, data);
    if (current !== revision) return;
    if (!result.ok) throw new Error(result.error.message);
    if (result.data?.kind === 'contract') selectedContract = result.data.id;
    if (path === 'runs') latestRevision = result.data.repair;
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
    if(contracts.length) content.append(picker);
    else content.append(el('p','当前任务还没有验收契约。请先在下方导入任务契约 JSON，导入后可选择版本进行核验。'));
    importForm('contract', '导入任务契约', 'contracts');
    const shadowForm = form(content, '导入核验对照样本', '计算风险与预期损失', async () => {
      const file = shadowFile.files[0];
      if (file.size > 2 * 1024 * 1024) throw new Error('对照样本文件不能超过 2 MiB。');
      const current = revision;
      const body = JSON.parse(await file.text());
      if (current !== revision) return;
      const result = await apiClient.post(`/tasks/${enc(taskId)}/verification/shadow-profiles`, body);
      if (current !== revision) return;
      if (!result.ok) throw new Error(result.error.message);
      shadowBox.replaceChildren(el('p', '新契约的 verification.shadow_profile_id 可填写以下版本号。'),
        el('code', result.data.id));
      showJSON(shadowBox, '核对各动作的校准和留出结果', result.data.estimates);
    });
    shadowForm.append(el('p', '仅用独立标注的成对样本做后台比较，原核验流程保持不变。'));
    const shadowFile = field(shadowForm, '对照样本和成本配置 JSON', 'file');
    shadowFile.accept = '.json,application/json';
    const shadowBox = el('div');
    content.append(shadowBox);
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
      if (reviewed?.feasible) {
        if (!contract.delivery) runForm(card, row, contract);
        else if (selectedContract === contracts.at(-1).id) handoff(card, row, contract);
        else card.append(el('p', '已有新版契约，请切换后再交给 CodeArts。'));
      }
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
      const delivery = row.document.delivery;
      if (delivery) {
        card.append(el('p', delivery.parent_run_id
          ? 'CodeArts 修订版 · 原稿 ' + delivery.parent_run_id.slice(0, 8) + ' · 更正 ' + delivery.changed.join('、')
          : 'CodeArts 原稿'));
        card.append(el('p', delivery.parent_run_id ? contract.delivery.revision_path : contract.delivery.draft_path));
      }
      const lineage = row.document.repair;
      if (lineage) {
        card.append(el('p', `修订自 ${lineage.parent_run_id.slice(0, 8)} · 已更正 ${lineage.changed.join('、')} · 沿用 ${lineage.reused.join('、') || '无'}`));
        if (latestRevision?.run_id === row.id) {
          card.append(el('p', '修订文件仅在本次提交后可下载。请在离开页面或再次提交前保存，并核对后再验收。'));
          for (const [index, item] of latestRevision.artifacts.entries()) {
            const button = el('button', '下载修订版 · ' + item.id);
            button.type = 'button';
            button.onclick = () => {
              const bytes = Uint8Array.from(atob(item.content_base64), c => c.charCodeAt(0));
              const link = document.createElement('a');
              link.href = URL.createObjectURL(new Blob([bytes], { type: 'application/json' }));
              link.download = `revision-${row.id.slice(0, 8)}-${index + 1}.json`;
              link.click();
              setTimeout(() => URL.revokeObjectURL(link.href), 1000);
            };
            card.append(button);
          }
        }
      }
      showJSON(card, '输入、交付物摘要与自动检查', row.document);
      dependencies(card, row, current);
      if (row.document.verification_id) {
        const verification = el('section');
        card.append(verification); content.append(card);
        await renderVerification(verification, taskId, row.document.verification_id, onError, actor);
        if (current !== revision) return;
      }
      const review = records.find(item => item.kind === 'run_review' && item.document.run_id === row.id);
      if (review?.document.status === 'accepted' && !delivery && contract.verification?.recheck &&
          contract.verification.impact !== 'publication') recoveryForm(card, row, current);
      if (review) card.append(el('p', review.document.status === 'accepted' ? '验收通过' : '验收未通过'));
      else if (row.document.verification.status !== 'failed' &&
               !records.some(item => item.kind === 'run' && (item.document.repair?.parent_run_id === row.id ||
                 item.document.delivery?.parent_run_id === row.id))) {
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
      if (!await askUser(`确认导入${stages[kind]}？请先核对文件中的目标、范围及依据。`)) return;
      await send(path, { ...data, ...fixed });
    });
    const file = field(node, '由 CodeArts 或团队准备的 JSON 配置文件', 'file');
    file.accept = '.json,application/json';
  }

  function handoff(card, row, contract) {
    const host = contract.delivery;
    const args = { task_id: taskId, candidate_id: row.id, session_id: host.session_id };
    const sources = contract.verification.requirements.filter(r => r.source === 'file').map(r => r.path);
    const last = records.filter(r => r.kind === 'run' && r.document.candidate_id === row.id).at(-1);
    const review = last && records.find(r => r.kind === 'run_review' && r.document.run_id === last.id);
    const refresh = el('button', '刷新交付进度');
    refresh.type = 'button';
    refresh.onclick = () => void load();
    const stage = review ? (review.document.status === 'accepted' ? '已验收' : '未通过验收') :
      !last ? '等待原稿' : last.document.delivery?.parent_run_id ? '已收到修订版' : '已收到原稿';
    card.append(el('h3', 'CodeArts 交付 · ' + stage));
    if (!review) {
      const box = el('details');
      const prompt = el('textarea');
      prompt.readOnly = true;
      prompt.rows = 10;
      prompt.setAttribute('aria-label', 'CodeArts 任务说明');
      prompt.value = [
        '在当前已绑定的 CodeArts 会话执行任务。' + contract.goal,
        '使用 AgentGuard MCP 工具，公共参数为 ' + JSON.stringify(args),
        '先调用 delivery_status。仅当阶段为 write_draft 时读取初始状态和输入，完成计算，另存 JSON 原稿后调用 submit_delivery。',
        '初始状态文件 ' + host.initial_path, '输入文件 ' + JSON.stringify(sources),
        '原稿 ' + host.draft_path, '修订版 ' + host.revision_path,
        '仅在 revise_fields 时重新核算 fields 列出的字段，在原稿副本中仅修改这些数值，保存修订版后再次调用 submit_delivery，增加 parent_run_id 为原稿 run_id。',
        '保留原件，不覆盖已有文件，读写遵守现有权限。遇到数据变化、缺证、拒绝或工具不可用就暂停并说明原因。待验收时报告 run_id 和文件位置，只有 accepted 表示已验收。'
      ].join('\n');
      const copy = el('button', '复制任务说明');
      copy.type = 'button';
      copy.onclick = async () => {
        try { await navigator.clipboard.writeText(prompt.value); copy.textContent = '已复制'; }
        catch { prompt.select(); copy.textContent = '已选中，请手动复制'; }
      };
      box.append(el('summary', '交给 CodeArts'), prompt, copy);
      card.append(box);
    }
    card.append(refresh);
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
    const limits = contract.verification?.recheck?.repair;
    if (limits) node.append(el('p', `已启用局部修订。最多 ${limits.max_attempts} 轮，成本上限 ${limits.max_cost}。仅生成新的 JSON 副本，保留原件。`));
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
    reset() { revision++; latestRevision = null; root.replaceChildren(); },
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
      selection.addEventListener('change', () => { taskId = selection.value; selectedContract = ''; latestRevision = null; void load(); });
      content = el('div');
      root.replaceChildren(el('h1', '任务契约与权限规划'),
        el('p', '先固定成果要求，再比较有效授权范围与持有时间。选择候选路径后，工具调用仍逐次接受权限核验。'), picker, content);
      if (taskId) await load();
      else content.append(el('p', '请先在配置引导中创建任务或确认工作区。'));
    },
  };
}
