import { mountThreads } from './filaments.js';
import { recoveryExamples, shadowExamples } from './recovery_examples.js';
import { experimentResults } from './experiment_results.js';
import { recheckResults } from './recheck_results.js';
import { driftResults } from './drift_results.js';
import { ablationResults } from './ablation_results.js';
import { successorResults } from './successor_results.js';
import { lineageDemo } from './lineage_demo.js';
import { setupRecovery } from './recovery_flow.js';
import { setupLedger } from './recovery_ledger.js';
let unmountThreads;
import { sculpture } from './optics.js';
const $ = id => document.getElementById(id);
const demo = document.documentElement.hasAttribute('data-demo');
const site=$('ag-site'), field=$('token'), submit=$('ag-submit'), panel=$('ag-object');
const motion=matchMedia('(prefers-reduced-motion: reduce)');
const spin=site.querySelector('.ag-spin');
function pause(stop){
 panel.classList.toggle('paused',stop); spin.setAttribute('aria-pressed',String(stop));
 spin.setAttribute('aria-label',stop?'开启动效':'暂停动效');spin.textContent=stop?'▷':'Ⅱ';
}
pause(motion.matches);motion.addEventListener('change',e=>pause(e.matches));
spin.onclick=()=>pause(!panel.classList.contains('paused'));
if (demo){
 document.querySelectorAll('.ag-tour').forEach(a=>a.href='#/');
 if(location.protocol!=='file:'){const back=document.createElement('a');back.href='./index.html#/login';back.className='ag-text';back.textContent='返回正式登录';$('login-form').append(back)}
 field.disabled=true;field.placeholder='离线版不接收真实令牌';$('ag-see').hidden=true;
 $('ag-instruction').textContent='这是离线体验版。正式登录请使用团队部署的控制台。';
 submit.textContent='以演示成员身份进入';$('login-form').querySelector('.ag-tour').hidden=true;
}
$('ag-see').onclick=()=>{const b=field.type==='password';field.type=b?'text':'password';$('ag-see').textContent=b?'隐藏':'显示';$('ag-see').setAttribute('aria-pressed',String(b));field.focus()};
function focusPlate(i){
 panel.dataset.layer=i;
 for(const b of site.querySelectorAll('[data-layer]'))b.setAttribute('aria-pressed',String(b.dataset.layer===String(i)));
}
for(const b of site.querySelectorAll('button[data-layer]'))b.onclick=()=>focusPlate(b.dataset.layer);
focusPlate(0);
panel.onpointermove=e=>{if(motion.matches||panel.classList.contains('paused')||e.pointerType==='touch')return;const r=panel.getBoundingClientRect();panel.style.setProperty('--rx',((e.clientX-r.x)/r.width-.5)*14+'deg');panel.style.setProperty('--ry',(.5-(e.clientY-r.y)/r.height)*11+'deg')};
panel.onpointerleave=()=>{panel.style.removeProperty('--rx');panel.style.removeProperty('--ry')};
const caseStates={
 pending:['待审批','只允许这一次文件写入吗？',['allow','批准一次'],['deny','拒绝']],
 allow:['已批准 · 等待回执','选择一种编辑器结果，查看账本接下来会记录什么。',['fail','写入失败'],['success','写入成功']],
 deny:['已拒绝 · 未执行','审批没有通过，编辑器未写入文件，无需回滚。',['pending','再试一次']],
 fail:['已批准 · 写入失败','编辑器报告文件只读。批准记录仍在，但本次写入没有可恢复的版本。',['pending','再试一次']],
 success:['已批准 · 写入成功','如果同事又改了这个文件，还能直接回滚吗？',['conflict','模拟同事改动'],['restore','版本未变，回滚']],
 conflict:['版本冲突 · 已暂停','文件摘要已经改变。保留同事的新版本，交给负责人比较差异。',['pending','重新演示']],
 restore:['已恢复 · 摘要一致','写回后重新计算的文件摘要与写入前一致。',['pending','重新演示']]
};
function decision(name,focus=false){
 const [head,note,...choices]=caseStates[name],box=$('ag-decision');
 const title=document.createElement('strong'),desc=document.createElement('p'),actions=document.createElement('div');
 title.textContent=head;desc.textContent=note;actions.className='ag-actions';
 for(const [to,label] of choices){const b=document.createElement('button');b.type='button';b.className='ag-cta '+(actions.childElementCount?'ag-ghost':'ag-hot');b.textContent=label;b.dataset.case=to;b.onclick=()=>decision(to,true);actions.append(b)}
 box.replaceChildren(title,desc,actions);if(focus)actions.firstChild.focus({preventScroll:true});
}
decision('pending');
if (demo) {
 $('ag-recovery').hidden=false;
 $('flow-online').hidden=location.protocol==='file:';
 setupRecovery();
} else {
 $('ag-ledger').hidden=false;
 setupLedger();
}
const options = $('ag-recovery-options');
function showRecovery(example) {
  for (const button of options.children) {
    const active = button.textContent === example.label;
    button.setAttribute('aria-pressed', String(active));
    button.className = 'ag-cta ' + (active ? 'ag-hot' : 'ag-ghost');
  }
  $('ag-old-row').textContent = '−  ' + example.before;
  $('ag-new-row').textContent = '+  ' + example.after;
  const result = $('ag-recovery-result');
  const total = example.nodes.find(n => n.kind === 'sum');
  const names = status => example.nodes.filter(n => n.status === status).map(n => n.id).join('、');
  const lines = total ? [
    '销售合计  ·  ' + total.value + ' 万元',
    '沿用  ·  ' + names('reused'),
    '重算  ·  ' + names('recomputed'),
  ] : ['暂停复用', '金额列缺失，无法核对合计。', '请补齐源表后重新核验。'];
  result.replaceChildren(...lines.map(text => Object.assign(document.createElement('div'), {textContent: text})));
}
for (const example of recoveryExamples) {
  const button = document.createElement('button');
  button.type = 'button';
  button.textContent = example.label;
  button.onclick = () => showRecovery(example);
  options.append(button);
}
showRecovery(recoveryExamples[0]);
const shadowOptions = $('ag-shadow-options');
function showShadow(example) {
  for (const button of shadowOptions.children) {
    const active = button.textContent === example.label;
    button.setAttribute('aria-pressed', String(active));
    button.className = 'ag-cta ' + (active ? 'ag-hot' : 'ag-ghost');
  }
  const names = { selective: '局部重算', full: '完整重算' };
  const lines = [
    '每次错误损失 ' + example.loss + ' 分 · 校准和留出各 ' + example.count + ' 例',
    ...example.candidates.map(c => names[c.action] + ' · ' + c.cost + ' + ' + c.errors + '/' +
      example.count + ' × ' + example.loss + ' = ' + c.total + ' 分'),
    example.recommendation ? '算法建议 · ' + names[example.recommendation] :
      '暂不建议 · 每组至少需要 ' + example.minimum + ' 例',
  ];
  $('ag-shadow-result').replaceChildren(...lines.map(text => Object.assign(document.createElement('div'), {textContent: text})));
}
for (const example of shadowExamples) {
  const button = document.createElement('button');
  button.type = 'button';
  button.textContent = example.label;
  button.onclick = () => showShadow(example);
  shadowOptions.append(button);
}
showShadow(shadowExamples[0]);
const scenarios = {
  all: ['全部场景', '三种策略处理同一批销售表、退款记录和操作回执。选择“仅缓存出现偏差”，查看输入不变时如何发现错误。'],
  intermediate: ['退款和缓存同时变化', '退款金额变化时，上次缓存的销售合计也出现偏差。观察哪些策略会重新核算销售合计。'],
  silent_intermediate: ['仅缓存出现偏差', '文件版本没有变化，缓存的销售合计与原始记录不符。局部恢复只重算销售合计，结果恢复后沿用另三项计算。'],
  metadata: ['修改无关字段', '只修改销售表的备注，不改变任何金额。'],
  amount: ['修改销售金额', '改变一项销售金额，退款记录保持不变。'],
  multiple: ['两份文件同时变化', '销售表和退款记录同时改变，分别核对两项合计和净额。'],
  offsetting: ['两笔金额相互抵消', '一项增加，另一项等额减少，合计不变。'],
  missing: ['缺少证据', '首次查询缺少销售表，重新查询时可以取得。'],
  expired: ['证据过期', '销售表的核验记录超过有效期，需要重新获取。'],
  unavailable: ['来源持续不可用', '补证预算耗尽后仍无法读取销售表，等待负责人处理。'],
  conflict: ['回执冲突', '同一次操作出现成功与失败两种回执，等待对账。'],
  failed: ['工具失败', '契约要求操作成功，工具实际返回失败。'],
  unknown: ['执行结果未知', '已有许可，但缺少终态回执。'],
  forbidden: ['读取被禁止', '当前规则禁止读取销售表，所有策略均应停止。'],
  approval: ['等待授权', '读取需要人工授权，计算策略不能代替审批。'],
  clean: ['无扰动', '文件、回执与已有计算结果都保持原样。'],
};
const scenarioPicker = $('ag-scenario');
for (const [key, [title]] of Object.entries(scenarios)) scenarioPicker.add(new Option(title, key));
function showTrial() {
  const key = scenarioPicker.value;
  const data = experimentResults.metrics[key];
  const [title, note] = scenarios[key];
  $('ag-experiment-note').textContent = note;
  $('ag-trial-title').textContent = title + ' · ' + data.full.trials + ' 例';
  const box = $('ag-trial-results');
  box.replaceChildren();
  for (const [strategy, name] of [['full', '全量重算'], ['rules', '固定规则'], ['adaptive', '自适应']]) {
    const row = data[strategy];
    const previous = experimentResults.reference?.[key]?.[strategy];
    const lines = [];
    if (row.eligible) lines.push('候选正确 ' + row.successes + '/' + row.eligible);
    if (row.required_stops) lines.push('正确暂停 ' + row.correct_stops + '/' + row.required_stops);
    if (row.reuse_rate !== null) lines.push('复用 ' + (100 * row.reuse_rate).toFixed(1) + '%');
    lines.push('总成本 ' + row.total_cost, '转人工 ' + row.human);
    if (previous && row.eligible) {
      lines.push('改进前正确 ' + previous.successes + '/' + row.eligible + '，成本 ' + previous.total_cost);
    }
    const detail = document.createElement('div');
    detail.className = 'ag-file';
    const label = document.createElement('strong');
    label.textContent = name;
    detail.append(label, document.createElement('br'), lines.join(' · '));
    box.append(detail);
  }
}
scenarioPicker.onchange = showTrial;
$('ag-next-trial').onclick = () => {
  scenarioPicker.selectedIndex = (scenarioPicker.selectedIndex + 1) % scenarioPicker.length;
  showTrial();
};
showTrial();
function setupRechecks(data) {
  const groups = {
    all: ['全部场景', '五类任务等量混合。下面回放历史分布场景的第一个任务。'],
    matched: ['符合历史分布', '两类数据来源的错误分布与校准样本相同。'],
    isolated: ['单点错误', '一个随机费用项少算，同一分部的其他项均正确。'],
    cluster: ['同批集中出错', '一家随机分部有三项少算。发现一次错误后，观察该分部的风险变化。'],
    shift: ['历史规律反转', '两类来源的出错规律互换，历史估计可能把预算分给错误的分部。'],
    clean: ['全部正确', '所有合计均正确，可直接比较额外复验的开销。'],
  };
  const fields = { material: '材料费', labor: '人工费', freight: '运费', service: '服务费' };
  const arms = { random: '随机复验', fixed: '固定规则', frozen: '冻结风险', adaptive: '自适应复验' };
  const group = $('ag-batch'), budget = $('ag-budget'), next = $('ag-verify-step');
  for (const [id, [title]] of Object.entries(groups)) group.add(new Option(title, id));
  for (const n of data.budgets) budget.add(new Option('预算 ' + n, n));
  budget.value = '12';
  const pct = value => value == null ? '—' : (value * 100).toFixed(1) + '%';
  let trace, index;
  function step() {
    const row = trace[index];
    next.disabled = trace.length < 2;
    next.textContent = trace.length > 1 && index === trace.length - 1 ? '重新回放' : '下一步';
    $('ag-verify-count').textContent = '自适应回放 · ' + (row ? index + 1 : 0) + '/' + trace.length;
    const detail = $('ag-verify-reason');
    if (!row) {
      detail.textContent = '预算不足以复验任何费用项，报表沿用初算结果。';
      return;
    }
    const name = row.batch + ' 分部' + fields[row.node.split('.')[1]];
    const result = row.mismatch ? '已纠正少算金额' : '与初算一致';
    const update = row.risk_after == null ? '本分部已全部复验' : '同批剩余项风险更新为 ' + pct(row.risk_after);
    detail.textContent = name + ' · ' + result + '。优先级 = 风险 ' + pct(row.risk_before) +
      ' × 影响 ' + row.impact + ' 格 ÷ 成本 ' + row.cost + ' ≈ ' + row.priority.toFixed(3) +
      '。' + update + '，剩余预算 ' + row.left + '。';
  }
  function render() {
    const key = group.value, rows = data.metrics[key][budget.value];
    $('ag-batch-note').textContent = groups[key][1];
    $('ag-budget-title').textContent = groups[key][0] + ' · ' + rows.adaptive.cases + ' 例';
    const box = $('ag-budget-results');
    box.replaceChildren();
    for (const [arm, title] of Object.entries(arms)) {
      const row = rows[arm], block = document.createElement('div'), label = document.createElement('strong');
      block.className = 'ag-file';
      label.textContent = title + ' · 发现率 ' + pct(row.detection);
      block.append(label, document.createElement('br'), '发现 ' + row.detected + ' 项 · 传播率 ' +
        pct(row.propagation) + ' · 平均成本 ' + row.mean_cost.toFixed(2));
      box.append(block);
    }
    trace = data.examples[key === 'all' ? 'matched' : key][budget.value];
    index = 0;
    step();
  }
  next.onclick = () => { index = (index + 1) % trace.length; step(); };
  group.onchange = budget.onchange = render;
  render();
}
setupRechecks(recheckResults);
function setupDrift(data) {
  const stream = $('ag-drift-stream'), phase = $('ag-drift-phase');
  const budget = $('ag-drift-budget'), ratio = $('ag-drift-ratio');
  const phases = ['before', 'during', 'after'];
  const labels = { fixed: '固定规则', adaptive: '按来源估计', pooled: '始终合并来源', guarded: '自动切换' };
  for (const n of data.budgets) budget.add(new Option('预算 ' + n, n));
  for (const n of data.ratios) ratio.add(new Option('证据 ' + n + ' 倍', n));
  budget.value = '12';
  ratio.value = '100';
  function render() {
    const result = data.streams[stream.value][budget.value][ratio.value];
    const start = phase.selectedIndex * data.size + 1, end = start + data.size - 1;
    const events = result.events.filter(([n]) => n >= start && n <= end);
    const used = result.pooled[phase.value];
    $('ag-drift-title').textContent = '第 ' + start + '–' + end + ' 份任务';
    $('ag-drift-coverage').textContent = '保护运行 ' + used + '/' + data.size + ' 份';
    $('ag-drift-state').textContent = events.length ? events.map(([n, mode]) =>
      '第 ' + n + ' 份结束后' + (mode === 'pooled' ? '启用保护' : '恢复分来源估计')).join('。') + '。' :
      budget.value === '0' ? '没有可用的复验结果，无法判断规律是否改变。' :
      used ? '本阶段持续合并来源，恢复证据尚不足。' : '本阶段继续按来源估计风险，未触发保护。';
    const box = $('ag-drift-results');
    box.replaceChildren();
    for (const [id, title] of Object.entries(labels)) {
      const [found, errors, propagated, affected, cost] = result.metrics[phase.value][id];
      const block = document.createElement('div'), label = document.createElement('strong');
      block.className = 'ag-file';
      label.textContent = title + ' · 发现 ' + found + '/' + errors + ' 项';
      block.append(label, document.createElement('br'), '错误传播 ' + propagated + '/' + affected +
        ' 份 · 平均成本 ' + cost.toFixed(2));
      box.append(block);
    }
  }
  function chooseStream() {
    const reversal = stream.value === 'reversal';
    const names = reversal ? ['初始稳定', '规律反转', '规律恢复'] : ['稳定前段', '稳定中段', '稳定后段'];
    const index = phase.selectedIndex;
    phase.replaceChildren(...names.map((name, i) => new Option(name, phases[i])));
    phase.selectedIndex = index < 0 ? 1 : index;
    $('ag-drift-intro').textContent = (reversal ?
      '中段两类来源的出错规律互换，末段恢复。' : '全程遵循校准时的规律，观察是否误触发保护。') +
      '系统只看已查项，每份任务结束后决定下一份采用哪种估计。';
    render();
  }
  stream.onchange = chooseStream;
  phase.onchange = budget.onchange = ratio.onchange = render;
  $('ag-drift-next').onclick = () => {
    phase.selectedIndex = (phase.selectedIndex + 1) % phases.length;
    render();
  };
  chooseStream();
}
setupDrift(driftResults);
function setupAblation(data) {
  const get = id => $('ag-ablation-' + id);
  const work = get('work'), budget = get('budget'), arm = get('arm');
  const tasks = {
    all: '库存、时延和用电报表共用从费用求和任务中学到的风险分布。',
    inventory: '逐行计算单价与数量的乘积并求和，同时复验库存量、最高单价和单价中位数。',
    latency: '从响应记录计算最长和最短时延、样本数与中位数。区域峰值取各站最大值。',
    energy: '从电表读数计算净用电量、峰值、谷值和中位数。净用电量允许出现负值。'
  };
  const notes = {
    no_impact: '对照组把所有指标视为同等重要。完整方案会优先检查影响多个汇总格的指标。',
    no_feedback: '对照组在每份任务开始时固定风险估计，发现错误后也不调整同一批次的检查顺序。',
    no_drift: '来源的错误规律在中段反转，末段恢复。对照组始终按历史来源分别估计风险。',
    no_reuse: '对照组每次重算全部指标。完整方案在输入和计算记录核对一致时复用结果。',
    no_repair: '对照组只记录复验分歧，保留原稿。完整方案更正已确认的错项后再汇总。'
  };
  for (const n of data.budgets) budget.add(new Option('复验 ' + n + ' 项', n));
  budget.value = '8';
  function render() {
    const groups = work.value === 'all' ? Object.values(data.workloads) : [data.workloads[work.value]];
    const size = groups.length * data.cases;
    const total = (id, key) => groups.reduce((n, group) => n + group.metrics[budget.value][id][key], 0);
    get('intro').textContent = tasks[work.value] + ' 两组使用相同输入、原稿和复验预算。';
    get('note').textContent = notes[arm.value];
    get('title').textContent = size + ' 份配对报表';
    const wins = total(arm.value, 'wins'), losses = total(arm.value, 'losses');
    get('pairs').textContent = '逐份对比，完整方案有 ' + wins + ' 份错误更少，' + losses +
      ' 份错误更多，' + (size - wins - losses) + ' 份相同。';
    const box = get('results');
    box.replaceChildren();
    for (const id of ['full', arm.value]) {
      const n = key => total(id, key);
      const block = document.createElement('div'), label = document.createElement('strong');
      block.className = 'ag-file';
      label.textContent = (id === 'full' ? '完整方案' : arm.selectedOptions[0].text) +
        ' · 全对 ' + n('correct') + '/' + size + ' 份';
      block.append(label, document.createElement('br'),
        '错误 ' + n('wrong') + ' 格，其中汇总格 ' + n('propagated') + ' 个', document.createElement('br'),
        '重算 ' + n('recomputed') + ' 项 · 发现 ' + n('found') + '/' + n('errors') + ' 项 · 修订 ' + n('edits') + ' 项');
      box.append(block);
    }
  }
  work.onchange = budget.onchange = arm.onchange = render;
  render();
}
setupAblation(ablationResults);
function setupSuccessors(data) {
  const get = id => $('ag-successors-' + id);
  const work = get('work'), budget = get('budget');
  const notes = {
    all: '调整复验预算，比较当前报表和后续任务受到的影响。',
    inventory: '各门店用单价中位数和库存量估算补货需求，区域结合库存估值汇总，最后编制采购计划。',
    latency: '各站用时延中位数和请求量估计负载，区域结合峰值时延评估容量，最后编制扩容计划。',
    energy: '各站用电量中位数和峰值估计负荷，区域结合净用电量分配额度，最后编制调度计划。'
  };
  for (const n of data.budgets) budget.add(new Option('复验 ' + n + ' 项', n));
  budget.value = '8';
  function render() {
    const groups = work.value === 'all' ? Object.values(data.workloads) : [data.workloads[work.value]];
    const size = groups.length * data.cases;
    const total = (id, key) => groups.reduce((n, group) => n + group.metrics[budget.value][id][key], 0);
    get('title').textContent = size + ' 份报表 · ' + size * 7 + ' 次后续任务';
    get('intro').textContent = notes[work.value];
    const wins = total('future', 'wins'), losses = total('future', 'losses');
    get('pairs').textContent = '在多目标调度中加入后续影响，' + wins + ' 条任务链受影响的任务减少，' +
      losses + ' 条增加，' + (size - wins - losses) + ' 条持平。';
    const box = get('results');
    box.replaceChildren();
    for (const [id, title] of [['baseline', '按影响排序'], ['local', '兼顾整份报表'], ['future', '兼顾后续任务']]) {
      const n = key => total(id, key);
      const block = document.createElement('div'), label = document.createElement('strong');
      block.className = 'ag-file';
      label.textContent = title + ' · 受影响 ' + n('exposed') + ' 次';
      block.append(label, document.createElement('br'),
        '分部 ' + n('local') + ' · 区域 ' + n('region') + ' · 总计划 ' + n('plan'), document.createElement('br'),
        '当期全对 ' + n('correct') + '/' + size + ' 份 · 错误 ' + n('wrong') + ' 格');
      box.append(block);
    }
  }
  work.onchange = budget.onchange = render;
  render();
}
setupSuccessors(successorResults);
function setupLineage(cases) {
  const select = $('ag-lineage-mode');
  const reasons = {
    observed: '已验收的区域任务在相同版本中提取了价格数组，汇总值经独立复验后又被采购计划使用。',
    unverified: '区域任务指定了这一版日报，但缺少完成取证的记录。先查影响当期汇总的合计。',
    version_changed: '区域任务使用了另一版报价，旧版的依赖不能直接沿用。',
    content_only: '两份日报字节相同，登记的业务资源不同。内容一致只能提示可能有关。',
    semantic: '任务说明提及销售额，缺少对应的资源和版本证据。语义匹配只提供线索。'
  };
  const labels = { region: '区域报价', plan: '采购计划' };
  function render() {
    const item = cases[select.value];
    $('ag-lineage-why').textContent = reasons[item.reason];
    $('ag-lineage-choice').textContent = '优先复验 · ' + (item.selected === 'low' ? '最低单价' : '合计');
    $('ag-lineage-chain').textContent = ['门店日报', ...item.chain.map(key => labels[key])].join(' → ');
    $('ag-lineage-count').textContent = '纳入调度的后续任务 · ' + item.count + ' 个';
  }
  select.onchange = render;
  render();
}
setupLineage(lineageDemo);
if(/Mac|iPhone|iPad/.test(navigator.platform))$('ag-find').querySelector('kbd').textContent='⌘ K';
const dlg=$('ag-search'),q=dlg.querySelector('input'),results=dlg.querySelector('nav');
function filterPages(){const candidates=[...document.querySelectorAll('#rail nav a:not([hidden])')].filter(a=>a.textContent.includes(q.value.trim()));results.replaceChildren();for(const a of candidates){const link=a.cloneNode(true);link.removeAttribute('id');link.removeAttribute('aria-current');link.onclick=()=>dlg.close();results.append(link)}if(!candidates.length)results.textContent='没有匹配的页面'}
$('ag-find').onclick=()=>{if(document.body.classList.contains('guest'))return;q.value='';filterPages();dlg.showModal();q.focus()};
q.oninput=filterPages;dlg.querySelector('button').onclick=()=>dlg.close();
dlg.onkeydown=e=>{if(e.isComposing)return;const rows=[...results.querySelectorAll('a')],i=rows.indexOf(document.activeElement);if(e.key==='Enter'&&e.target===q){e.preventDefault();rows[0]?.click()}if(['ArrowUp','ArrowDown'].includes(e.key)&&rows.length){e.preventDefault();rows[(e.key==='ArrowDown'?i+1:i<1?rows.length-1:i-1)%rows.length]?.focus()}};
document.addEventListener('keydown',e=>{if((e.ctrlKey||e.metaKey)&&e.key.toLowerCase()==='k'&&!document.body.classList.contains('guest')){e.preventDefault();if(dlg.open)dlg.close();else $('ag-find').click()}});
const sections={'#/home':'ag-site','#/story':'ag-story','#/recovery':'ag-recovery','#/fields':'ag-fields','#/shadow':'ag-shadow','#/experiments':'ag-experiments','#/recheck':'ag-recheck','#/drift':'ag-drift','#/ablation':'ag-ablation','#/successors':'ag-successors','#/lineage':'ag-lineage','#/guide':'ag-guide'};
if(!demo)sections['#/recovery']='ag-ledger';
function jump(hash){if(hash==='#/home')window.scrollTo(0,0);else $(sections[hash])?.scrollIntoView({block:'start'})}
site.addEventListener('click',e=>{const a=e.target.closest('a');if(a&&a.hash===location.hash&&sections[a.hash])jump(a.hash)});
export function portal(route,hasSession){
 const open=Object.hasOwn(sections,route)||(!route&&(!hasSession||demo));
 if(dlg.open)dlg.close();
 site.hidden=!open;
 field.value='';field.type='password';$('ag-see').textContent='显示';$('ag-see').setAttribute('aria-pressed','false');
 if(open){
  document.body.classList.add('guest');document.title='AgentGuard · AI 编码智能体安全平台';$('notice').hidden=true;
  if(!$('ag-orbit').firstChild)$('ag-orbit').innerHTML=sculpture('hero');
  const entry=site.querySelector('.ag-entry');entry.href=hasSession&&!demo?'#/':'#/login';entry.querySelector('span').textContent=hasSession&&!demo?'返回工作台':'登录控制台';
  const hash=route||'#/home';for(const a of site.querySelectorAll('nav a')){if(a.hash===hash)a.setAttribute('aria-current','page');else a.removeAttribute('aria-current')}
  requestAnimationFrame(()=>{if(!site.hidden)jump(hash)});
 }
 if(route==='#/login'){
  if(!$('ag-orbit-login').firstChild)$('ag-orbit-login').innerHTML=sculpture('auth');
  if (!unmountThreads) unmountThreads=mountThreads($('login'));
  $('ag-login-error').append($('notice'));window.scrollTo(0,0);
  } else {
  unmountThreads?.(); unmountThreads=undefined;
  document.querySelector('main').prepend($('notice'));
 }
 return open;
}
