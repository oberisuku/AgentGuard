/**
 * 命令类工具的**本地风险特征**分析（B15 / T09 → **B17f 三态词表对齐**）。
 *
 * 为什么单独成模块：
 *   - 它是「拦截层」（intercept.js 发 permit 时带 destructive/risk_tokens）与
 *     「观测层」（observability.js 的 tool_pre_execute 审计标注）共用的纯函数；
 *   - 放在 intercept.js 里会造成 observability.js ↔ intercept.js 的循环 import
 *     （intercept 已经 import observability 的 extractPath/resolveOperation）。
 *
 * B17f 相对 B15 的三处变化（对应 `spec.md` 第 10 章 / `design.md` 6.3.1 / 6.6.2）：
 *   1. **词表从"一锅危险词"拆成三态**：`deny_tokens` / `ask_tokens` / `allow_tokens`，
 *      外加四个默认动作（`unknown/out_of_list/readonly_task/unparsable_action`）；
 *      在线以服务端 `CommandPolicy`（`GET /policy/command-guard`）为准，
 *      离线用插件本地 config 同名同义字段兜底，最后才是内置默认（优先级 ①②③）。
 *   2. **分词算法与三端统一**：空白 + shell 分隔符 `; | & ( ) < >` 切分 → 引号成对剥离 →
 *      取末段路径名 → 去 Windows 可执行后缀 → 小写；`allow_tokens` 里的短语
 *      （`git status` / `git diff` / `git log`）按**连续 token 二元组**匹配。
 *   3. **误报修复（本轮重点）**：区分「命令位」与「参数位」——
 *      只有**命令位**命中 `deny_tokens` 才算 `destructive`；
 *      参数位未加引号的危险词（`find -exec rm`）与**引号字面量**（`echo "rm"`、
 *      `Write-Output 'remove-item'`、`grep 'del' f`）只记为 `soft_risk_tokens`，
 *      既不进 `risk_tokens`（否则服务端按 deny 集求交会误熔断），也不置 `destructive`，
 *      而是**降级为"可疑/记录"**（本地兜底判 `ask`）。
 *
 * 隐私边界（§4）：**只在本地分词比对**，向上只报布尔/特征词（工具名级 + 风险特征级），
 * 绝不上报命令原文；也不宣称"命令内容级/系统调用级"拦截。
 *
 * 2026-12-09 用户裁决（写入 COLLAB_LOG / 本文件同步）：
 *   - **决定 1-A**：`soft_risk_tokens`（参数位/引号字面量命中）**不再进 `risk_tokens`**，
 *     服务端不据此裁决，只留审计——这就是上面的"误报修复"口径，保持；
 *   - **决定 3-A**：命令"解析不了"时按 `unparsable_action`（默认 ask）保守处理，
 *     **不得因解析失败而放行**；但**命令位已命中 deny 词时仍优先 deny**（deny 永远优先）；
 *   - **决定 4-A**：`allow_tokens` 补入 Windows/PowerShell 常用只读 cmdlet，避免读文件也弹审批。
 *
 * 与服务端 `extension/rules/agentguard.yaml` 的 `dangerous_tokens` 保持同源语义：
 * 服务端拿 `risk_tokens` 与自己加载的特征库比对后裁决（命中即 BLOCK）。
 */

/**
 * 风险特征库版本：审计里带着它，便于"策略/特征库换版后为什么判不同"可追溯
 * （`spec.md` 10.3.1-6 / AC5）。服务端下发 `CommandPolicy.risk_tokens_version` 时
 * **以服务端的为准**（见 command_policy.js），本常量只是内置默认/离线兜底值。
 */
export const RISK_TOKENS_VERSION = 'dsh-risk-2026-12';

/**
 * `deny_tokens` 内置默认（`spec.md` 10.4.1-3，逐项对齐）。
 * 命中即 deny（只在**命令位**命中才 deny，见文件头第 3 点）。
 */
export const DEFAULT_DENY_TOKENS = Object.freeze([
  'rm', 'rmdir', 'rd', 'del', 'erase', 'format', 'mkfs', 'dd', 'shred',
  'shutdown', 'reboot', 'halt', 'poweroff',
  'sudo', 'su', 'runas', 'taskkill', 'kill', 'pkill',
  'iptables', 'netsh', 'reg', 'regedit',
  // PowerShell 常见等价物（Windows 宿主实测工具名是 pwsh）
  'remove-item', 'invoke-expression', 'iex',
]);

/**
 * `ask_tokens` 内置默认（`spec.md` 10.4.1-4：写/网络/安装/权限相关词，未归 deny 者）。
 * 命中即 ask。
 */
export const DEFAULT_ASK_TOKENS = Object.freeze([
  'mv', 'cp', 'chmod', 'chown', 'chgrp',
  'curl', 'wget', 'scp', 'sftp', 'ssh', 'nc', 'ncat', 'netcat', 'telnet',
  'install', 'pip', 'pip3', 'npm', 'pnpm', 'yarn', 'apt', 'apt-get', 'yum', 'dnf',
  // PowerShell 等价物（dsh 本地补充；服务端策略到达后以服务端为准）
  'invoke-webrequest', 'iwr', 'start-process', 'set-item', 'new-item',
  'copy-item', 'move-item', 'rename-item', 'icacls', 'takeown',
]);

/**
 * `allow_tokens` 内置默认（`spec.md` 10.4.1-5：安全只读子命令集，含 `dir`/`type`）。
 * 命中即 allow；带空格的条目（`git status` 等）按连续 token 二元组匹配。
 *
 * 2026-12-09 裁决（决定 4-A）：真实 DSH 宿主是 **Windows + pwsh**，补入常用**只读** cmdlet，
 * 否则服务端三态上线后"读个文件也要弹审批"。只收"只读取值、无副作用"的：
 *   - 放：`Get-ChildItem/Get-Content/Get-Location/…`、`Select-String`、`Test-Path`、`Write-Output` 等；
 *   - 不放：`ForEach-Object`/`Where-Object`（可执行脚本块）、`Set-`/`New-`/`Remove-`/`Start-`/`Invoke-`
 *     开头的写/删/网络/执行类（那些按 deny/ask 处理，别用 allow 掩盖风险）。
 * ⚠️ 服务端 `CommandPolicy.allow_tokens` 也会走同一规则；服务端下发时以服务端为准（两边需保持一致）。
 */
export const DEFAULT_ALLOW_TOKENS = Object.freeze([
  'ls', 'dir', 'cat', 'type', 'pwd', 'echo', 'head', 'tail', 'grep', 'find',
  'git status', 'git diff', 'git log',
  // ---- PowerShell 常用只读 cmdlet（决定 4-A）----
  'get-childitem', 'get-content', 'get-location', 'get-item', 'get-itemproperty',
  'get-command', 'get-help', 'get-member', 'get-module', 'get-variable', 'get-alias',
  'get-history', 'get-date', 'get-process', 'get-service',
  'select-string', 'select-object', 'measure-object', 'test-path', 'resolve-path',
  'write-output', 'write-host', 'out-string', 'format-table', 'format-list',
  'sort-object', 'convertto-json', 'convertfrom-json',
]);

/** 四个默认动作（`spec.md` 10.4.1-6/7/8/9）：只影响**插件本地兜底**与提示，不改写服务端裁决。 */
export const DEFAULT_COMMAND_ACTIONS = Object.freeze({
  unknown_action: 'ask',
  out_of_list_action: 'allow',
  readonly_task_command_action: 'ask',
  unparsable_action: 'ask',
});

/**
 * @deprecated 兼容旧导出（B15 时代只有"危险词"一份表）。
 * 等价于 {@link DEFAULT_DENY_TOKENS}；新代码请用 `analyzeCommand` / `classifyCommand`
 * 或 `normalizeCommandPolicy`，不要再用单一词表做判定。
 */
export const RISK_TOKENS = DEFAULT_DENY_TOKENS;

/** 命令串可能出现的参数键（不同工具有不同命名）。 */
const COMMAND_KEYS = ['command', 'cmd', 'script', 'commandLine', 'command_line', 'input'];

/** 分词分隔符（`design.md` 6.3.1：空白 + `; | & ( ) < >`）。 */
const SEPARATORS = new Set([' ', '\t', '\r', '\n', ';', '|', '&', '(', ')', '<', '>']);

/** 会切出"新命令段"的分隔符（`|`、`;`、`&&`、子 shell 等）。 */
const SEGMENT_SEPARATORS = new Set([';', '|', '&', '(', ')', '<', '>']);

/** Windows 可执行后缀：`rm.exe` 归一为 `rm`（否则 Windows 宿主上永远不命中）。 */
const EXEC_SUFFIX_RE = /\.(exe|cmd|bat|com|ps1|sh)$/i;

/** POSIX 风格的前置环境变量赋值：`FOO=bar rm x` → 命令位是 `rm`。 */
const ASSIGNMENT_RE = /^[A-Za-z_][A-Za-z0-9_]*=/;

const VALID_ACTIONS = Object.freeze(['allow', 'ask', 'deny']);
const VALID_READONLY_ACTIONS = Object.freeze(['ask', 'deny']);

/**
 * 从命令类工具的参数里取命令串（仅本地分析，绝不上报原文）。
 *
 * @param {Record<string, unknown> | undefined} args
 * @returns {string}
 */
export function extractCommand(args) {
  if (!args || typeof args !== 'object') return '';
  for (const key of COMMAND_KEYS) {
    const v = /** @type {any} */ (args)[key];
    if (typeof v === 'string' && v.trim()) return v;
    // 少数工具用数组传 argv（`['rm', '-rf', './tmp']`）：拼成串再分词
    if (Array.isArray(v) && v.every((x) => typeof x === 'string') && v.length > 0) {
      const joined = v.join(' ').trim();
      if (joined) return joined;
    }
  }
  return '';
}

/**
 * 归一化单个 token 到"可比对形态"：去首尾引号 → 取末段路径名 → 去可执行后缀 → 小写。
 *
 * @param {string} raw
 * @returns {string}
 */
export function normalizeWord(raw) {
  let word = String(raw ?? '').trim();
  if (!word) return '';
  word = word.replace(/^["']+|["']+$/g, '');
  const lastPath = word.split(/[\\/]/).pop() ?? '';
  word = lastPath || word;
  word = word.replace(EXEC_SUFFIX_RE, '');
  return word.toLowerCase();
}

/**
 * 把命令串切成 token（带"是否引号字面量"与"命令位/参数位"所需的分段信息）。
 *
 * 规则（三端统一口径）：
 *   - 空白与 `; | & ( ) < >` 切分；`;`/`|`/`&`/括号/重定向**另起命令段**；
 *   - `'…'` / `"…"` 成对剥离，引号内的分隔符不切分；token 只要含引号内容就标 `quoted=true`；
 *   - `#` 在 token 边界时按注释处理（到行尾），避免注释里的词被误判；
 *   - 引号未闭合 / 空串 → `parsed=false`（按 `unparsable_action` 保守处理）。
 *
 * @param {string} text
 * @returns {{parsed: boolean, tokens: Array<{raw: string, text: string, quoted: boolean, segment: number, index: number}>, reason: string|null}}
 */
export function tokenizeCommand(text) {
  const src = String(text ?? '');
  if (!src.trim()) return { parsed: false, tokens: [], reason: 'empty' };

  /** @type {Array<{raw: string, text: string, quoted: boolean, segment: number, index: number}>} */
  const tokens = [];
  let buf = '';
  let quoted = false;
  /** @type {string|null} */
  let quote = null;
  let segment = 0;
  let index = 0;

  const push = () => {
    if (buf) {
      tokens.push({ raw: buf, text: normalizeWord(buf), quoted, segment, index });
      index += 1;
    }
    buf = '';
    quoted = false;
  };

  for (let i = 0; i < src.length; i += 1) {
    const ch = src[i];
    if (quote) {
      if (ch === quote) {
        quote = null;
        quoted = true;
        continue;
      }
      // 双引号内允许 \ 转义（`"a\"b"`）；单引号在 POSIX 里是纯字面量，不转义
      if (ch === '\\' && quote === '"' && i + 1 < src.length) {
        buf += src[i + 1];
        i += 1;
        quoted = true;
        continue;
      }
      quoted = true;
      buf += ch;
      continue;
    }
    if (ch === '"' || ch === "'") {
      quote = ch;
      quoted = true;
      continue;
    }
    if (SEPARATORS.has(ch)) {
      push();
      if (SEGMENT_SEPARATORS.has(ch)) {
        segment += 1;
        index = 0;
      }
      continue;
    }
    if (ch === '\\' && i + 1 < src.length) {
      // 引号外**不把 `\` 当转义**：Windows 宿主上 `\` 是路径分隔符
      // （`C:\Windows\System32\del.exe` 必须能取到末段 `del.exe`），
      // 只有双引号内才按 `\"` 转义处理（见上面的 quote 分支）。
      buf += ch;
      continue;
    }
    if (ch === '#' && buf === '') {
      while (i < src.length && src[i] !== '\n') i += 1;
      segment += 1;
      index = 0;
      continue;
    }
    buf += ch;
  }

  if (quote) return { parsed: false, tokens, reason: 'unbalanced-quote' };
  push();
  if (tokens.length === 0) return { parsed: false, tokens, reason: 'empty' };
  return { parsed: true, tokens, reason: null };
}

/**
 * 归一化词表：去空、去重、小写（短语保留内部单空格）。
 * @param {unknown} raw
 * @param {readonly string[]} fallback
 * @returns {string[]}
 */
function normalizeTokenList(raw, fallback) {
  const src = Array.isArray(raw) ? raw : null;
  const list = (src && src.length > 0 ? src : fallback)
    .map((x) => String(x ?? '').trim().toLowerCase())
    .filter(Boolean);
  return [...new Set(list)];
}

/**
 * @param {unknown} raw
 * @param {string} fallback
 * @param {readonly string[]} allowed
 * @returns {string}
 */
function normalizeAction(raw, fallback, allowed) {
  const v = String(raw ?? '').trim().toLowerCase();
  return allowed.includes(v) ? v : fallback;
}

/**
 * 归一化一份命令策略（`spec.md` 10.4.1 的字段名 snake_case；同时容忍 camelCase）。
 *
 * 来源优先级由调用方（command_policy.js）决定：服务端 `CommandPolicy` > 插件本地 config > 内置默认。
 * 这里只做"字段名/取值域"的规整，**不做 IO**。
 *
 * @param {Record<string, any>} [overrides]
 * @returns {{version: string, denyTokens: string[], askTokens: string[], allowTokens: string[], actions: Record<string,string>, source: string, policyVersion: number}}
 */
export function normalizeCommandPolicy(overrides = {}) {
  const o = overrides ?? {};
  return {
    version: String(
      o.risk_tokens_version ?? o.riskTokensVersion ?? RISK_TOKENS_VERSION,
    ),
    denyTokens: normalizeTokenList(o.deny_tokens ?? o.denyTokens, DEFAULT_DENY_TOKENS),
    askTokens: normalizeTokenList(o.ask_tokens ?? o.askTokens, DEFAULT_ASK_TOKENS),
    allowTokens: normalizeTokenList(o.allow_tokens ?? o.allowTokens, DEFAULT_ALLOW_TOKENS),
    actions: {
      unknown_action: normalizeAction(
        o.unknown_action ?? o.unknownAction,
        DEFAULT_COMMAND_ACTIONS.unknown_action,
        VALID_ACTIONS,
      ),
      out_of_list_action: normalizeAction(
        o.out_of_list_action ?? o.outOfListAction,
        DEFAULT_COMMAND_ACTIONS.out_of_list_action,
        VALID_ACTIONS,
      ),
      readonly_task_command_action: normalizeAction(
        o.readonly_task_command_action ?? o.readonlyTaskCommandAction,
        DEFAULT_COMMAND_ACTIONS.readonly_task_command_action,
        VALID_READONLY_ACTIONS,
      ),
      unparsable_action: normalizeAction(
        o.unparsable_action ?? o.unparsableAction,
        DEFAULT_COMMAND_ACTIONS.unparsable_action,
        VALID_READONLY_ACTIONS,
      ),
    },
    source: String(o.source ?? 'builtin'),
    policyVersion: Number(o.policy_version ?? o.policyVersion ?? 0) || 0,
    // 以下两项**仅用于"远端与本地不一致"提示**：命令纳管开关/名单仍以插件本地 config 为准
    // （避免服务端策略静默关闭本地拦截；是否改为远端覆盖待 codearts 裁决）。
    ...(typeof o.guardCommands === 'boolean' ? { guardCommands: o.guardCommands } : {}),
    ...(Array.isArray(o.commandGuardList)
      ? { commandGuardList: o.commandGuardList.map((x) => String(x)) }
      : {}),
  };
}

/** @param {unknown} policy */
function ensurePolicy(policy) {
  return policy && Array.isArray(policy.denyTokens) && policy.actions
    ? policy
    : normalizeCommandPolicy();
}

/**
 * 词表索引：单字集合 + 短语集合（短语按二元组匹配）。
 * @param {ReturnType<typeof normalizeCommandPolicy>} policy
 */
function buildIndex(policy) {
  const split = (list) => {
    const words = new Set();
    const phrases = new Set();
    for (const entry of list) (/\s/.test(entry) ? phrases : words).add(entry);
    return { words, phrases };
  };
  return {
    deny: split(policy.denyTokens),
    ask: split(policy.askTokens),
    allow: split(policy.allowTokens),
  };
}

/**
 * 单字匹配：返回命中的词集名（deny/ask/allow）或 null。
 * @param {string} word
 * @param {ReturnType<typeof buildIndex>} idx
 * @returns {'deny'|'ask'|'allow'|null}
 */
function matchWord(word, idx) {
  if (idx.deny.words.has(word)) return 'deny';
  if (idx.ask.words.has(word)) return 'ask';
  if (idx.allow.words.has(word)) return 'allow';
  return null;
}

/**
 * 短语匹配（连续 token 二元组，如 `git status`）。
 * @param {string} phrase
 * @param {ReturnType<typeof buildIndex>} idx
 * @returns {'deny'|'ask'|'allow'|null}
 */
function matchPhrase(phrase, idx) {
  if (idx.deny.phrases.has(phrase)) return 'deny';
  if (idx.ask.phrases.has(phrase)) return 'ask';
  if (idx.allow.phrases.has(phrase)) return 'allow';
  return null;
}

/** 按 segment 分组（保持原顺序）。 */
function groupBySegment(tokens) {
  /** @type {Map<number, typeof tokens>} */
  const map = new Map();
  for (const tok of tokens) {
    const arr = map.get(tok.segment) ?? [];
    arr.push(tok);
    map.set(tok.segment, arr);
  }
  return [...map.values()];
}

/**
 * 命令位下标：段内第一个**非环境赋值**的 token（`FOO=1 rm -rf` → `rm`）。
 * @param {Array<{raw: string, quoted: boolean}>} toks
 * @returns {number} 无可用命令位时返回 -1
 */
function commandIndexOf(toks) {
  for (let i = 0; i < toks.length; i += 1) {
    const tok = toks[i];
    if (!tok.quoted && ASSIGNMENT_RE.test(String(tok.raw ?? ''))) continue;
    return i;
  }
  return -1;
}

/**
 * 什么算"Hub 不可达"（决定：AC11 离线兜底只覆盖连接类失败）。
 *
 * - `HUB_OFFLINE` / `HUB_DISCONNECTED`：WS 没连上 / 中途断线；
 * - `TIMEOUT`：许可请求超过 `permitTimeoutMs` 仍无结论（design 6.6.4 把 TIMEOUT 也列为服务端不可达）。
 *
 * **不包含** `ABORTED`（用户主动 stop / 回合取消）——那不是离线，必须 fail-closed；
 * 也不包含业务错误（如 `E_OPERATION_*`），那些是服务端明确拒绝，不能拿本地策略推翻。
 */
export const OFFLINE_ERROR_CODES = Object.freeze(['HUB_OFFLINE', 'HUB_DISCONNECTED', 'TIMEOUT']);

/**
 * @param {unknown} err
 * @returns {boolean}
 */
export function isOfflineError(err) {
  const code = String(/** @type {any} */ (err)?.code ?? '').toUpperCase();
  return OFFLINE_ERROR_CODES.includes(code);
}

const unique = (list) => [...new Set(list.filter(Boolean))];

/**
 * 三态分类（纯函数，无 IO）：把一条命令串归到本地词表证据 + 本地兜底动作。
 *
 * @param {Record<string, unknown> | undefined} args 工具参数（只取命令串，原文不出本机）
 * @param {ReturnType<typeof normalizeCommandPolicy>} [policyInput]
 * @param {{inGuardList?: boolean}} [opts]
 * @returns {{
 *   parsed: boolean,
 *   parseReason: string|null,
 *   destructive: boolean,
 *   riskTokens: string[],
 *   softRiskTokens: string[],
 *   riskTokensVersion: string,
 *   localDecision: 'allow'|'ask'|'deny',
 *   basis: string,
 *   hits: {deny: string[], ask: string[], allow: string[]},
 * }}
 */
export function classifyCommand(args, policyInput, opts = {}) {
  const policy = ensurePolicy(policyInput);
  const idx = buildIndex(policy);
  const inGuardList = opts.inGuardList !== false;
  const text = extractCommand(args);
  const tokenized = tokenizeCommand(text);

  /** @type {{deny: string[], ask: string[], allow: string[]}} 命令位命中 */
  const commandHits = { deny: [], ask: [], allow: [] };
  /** @type {{deny: string[], ask: string[], allow: string[]}} 参数位/引号字面量命中（降级，只记录） */
  const softHits = { deny: [], ask: [], allow: [] };
  /** @type {{deny: string[], ask: string[], allow: string[]}} 参数位命中的 ask/allow（可并入上报并集） */
  const argHits = { deny: [], ask: [], allow: [] };

  for (const segmentTokens of groupBySegment(tokenized.tokens)) {
    const cmdIndex = commandIndexOf(segmentTokens);
    for (let i = 0; i < segmentTokens.length; i += 1) {
      const tok = segmentTokens[i];
      if (!tok.text) continue;
      const isCommand = i === cmdIndex;

      let matched = matchWord(tok.text, idx);
      let matchedWord = tok.text;
      // 短语只按"命令位二元组"匹配：`git status` 的整体才是词表条目
      if (!matched && isCommand) {
        const next = segmentTokens[i + 1];
        if (next?.text) {
          const phrase = `${tok.text} ${next.text}`;
          const phraseHit = matchPhrase(phrase, idx);
          if (phraseHit) {
            matched = phraseHit;
            matchedWord = phrase;
          }
        }
      }
      if (!matched) continue;

      if (isCommand) {
        // 命令位：真正决定 deny 的位置（引号包住命令名也照样执行，所以不受 quoted 影响）
        commandHits[matched].push(matchedWord);
      } else if (tok.quoted) {
        // 引号字面量（`echo "rm"` / `Write-Output 'remove-item'`）：纯字符串，绝不当命令
        softHits[matched].push(matchedWord);
      } else if (matched === 'deny') {
        // 参数位未加引号的危险词（`find . -exec rm`）：降级为"可疑/记录"，不直接 deny
        softHits.deny.push(matchedWord);
      } else {
        // 参数位的 ask/allow 词（`xargs curl`）可并入上报并集：服务端先看 allow 再看 ask，不会误 deny
        argHits[matched].push(matchedWord);
      }
    }
  }

  const destructive = commandHits.deny.length > 0;
  const riskTokens = unique([
    ...commandHits.deny,
    ...commandHits.ask,
    ...commandHits.allow,
    ...argHits.ask,
    ...argHits.allow,
  ]);
  // 降级证据：只进审计/提示，**不进 risk_tokens**（否则服务端按 deny 集求交会误熔断）
  const softRiskTokens = unique([
    ...softHits.deny,
    ...softHits.ask,
    ...softHits.allow,
  ]);

  /** @type {'allow'|'ask'|'deny'} */
  let localDecision;
  let basis;
  if (!inGuardList) {
    // 名单外：交给 out_of_list_action（默认 allow），但仍保留以上证据供审计
    localDecision = policy.actions.out_of_list_action;
    basis = 'out_of_list';
  } else if (destructive) {
    // 决定 3-A 的顺序：**deny 永远优先**。命令位已经明确命中高危词时，
    // 即使整串"不可解析"（如 `rm "x` 少个引号），也不能因为解析失败而降级成 ask。
    localDecision = 'deny';
    basis = `deny_tokens:${commandHits.deny[0]}`;
  } else if (!tokenized.parsed) {
    // spec 10.1.1-3.iv / 10.1.3-2：解析不了就别猜，按 unparsable_action 保守处理（不得静默放行）
    localDecision = policy.actions.unparsable_action;
    basis = `unparsable:${tokenized.reason ?? 'unknown'}`;
  } else if (commandHits.ask.length > 0) {
    // 与服务端 B17c 实现顺序对齐（`command_decision.py`：deny → unparsable → ask → allow → unknown）。
    // 注意：这比 `spec.md` 10.1.1-6 的"allow 优先于 ask"更保守（同一条命令同时命中 ask/allow 时问人），
    // 已在 COLLAB_LOG 记差异；离线兜底与在线裁决保持一致，避免"离线放行、在线要审批"。
    localDecision = 'ask';
    basis = `ask_tokens:${commandHits.ask[0]}`;
  } else if (commandHits.allow.length > 0) {
    // 优先级（spec 10.1.1-6 / 服务端 B17c）：deny > unparsable > ask > allow > unknown
    localDecision = 'allow';
    basis = `allow_tokens:${commandHits.allow[0]}`;
  } else if (softRiskTokens.length > 0) {
    localDecision = 'ask';
    basis = `arg_position_risk:${softRiskTokens.join(',')}`;
  } else {
    localDecision = policy.actions.unknown_action;
    basis = 'in_guard_list_unknown';
  }

  return {
    parsed: tokenized.parsed,
    parseReason: tokenized.reason,
    destructive,
    riskTokens,
    softRiskTokens,
    riskTokensVersion: policy.version,
    localDecision,
    basis,
    hits: {
      deny: unique(commandHits.deny),
      ask: unique(commandHits.ask),
      allow: unique(commandHits.allow),
    },
  };
}

/**
 * 兼容旧调用方（B15 起的 e2e / 脚本）的分析入口。
 *
 * 返回字段沿用 `destructive` / `riskTokens` / `riskTokensVersion`，
 * 并新增 `parsed` / `softRiskTokens` / `localDecision` / `basis` / `hits`（B17f）。
 *
 * @param {Record<string, unknown> | undefined} args
 * @param {ReturnType<typeof normalizeCommandPolicy>} [policy]
 * @returns {ReturnType<typeof classifyCommand>}
 */
export function analyzeCommand(args, policy) {
  return classifyCommand(args, policy);
}

/**
 * 归一化到 permit 帧/审计 payload 的字段名。
 *
 * 上报契约（`design.md` 6.6.2 最终字段）：
 *   `destructive / risk_tokens / command_guard / in_guard_list / risk_tokens_version / parsed`
 * 另加 `soft_risk_tokens`（B17f 新增，**增量字段**：参数位/引号字面量的降级证据，
 * 只记录、不参与裁决；服务端未识别时忽略即可）与 `command_basis`（本地归类依据，便于审计）。
 *
 * ⚠️ 服务端 l4_behavior 读的正是 `destructive` / `risk_tokens` 两个键，改名会静默失去拦截能力。
 *
 * @param {Record<string, unknown> | undefined} args
 * @param {{commandTool?: boolean, commandGuard?: boolean, inGuardList?: boolean}} state
 * @param {ReturnType<typeof normalizeCommandPolicy>} [policy]
 * @returns {{destructive: boolean, risk_tokens: string[], soft_risk_tokens: string[],
 *   command_guard: string, in_guard_list: boolean, risk_tokens_version: string,
 *   parsed: boolean, command_basis: string, command_policy_source: string}}
 */
export function commandRiskPayload(args, state = {}, policy) {
  const resolved = ensurePolicy(policy);
  const result = classifyCommand(args, resolved, { inGuardList: state.inGuardList !== false });
  return {
    destructive: result.destructive,
    risk_tokens: result.riskTokens,
    soft_risk_tokens: result.softRiskTokens,
    // 纳管状态（T09 验收：审计标注"已纳管（裁决）/未纳管（仅观测）"）
    command_guard: state.commandGuard === false ? 'off' : 'on',
    in_guard_list: state.inGuardList !== false,
    risk_tokens_version: result.riskTokensVersion,
    // B17f：命令串是否可解析（false 时服务端按 unparsable_action 保守处理）
    parsed: result.parsed,
    // 本地归类依据（只含词表词，不含命令原文）
    command_basis: result.basis,
    // 词表来源：server（服务端 CommandPolicy）| local（插件 config）| builtin（内置默认）
    command_policy_source: resolved.source,
  };
}
