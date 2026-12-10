/**
 * CodeArts 侧命令风险特征分析（B17g，**与 DSH/服务端三端统一口径**）。
 *
 * 移植自 `extension-dsh/src/command_risk.js`，遵循 `spec.md` 10.4.1 / `design.md` 6.3.1：
 *   - 三态词表 deny/ask/allow（含 Windows 常用只读 cmdlet，决定 4-A）；
 *   - 分词：空白 + `; | & ( ) < >` 切分、引号成对剥离、取末段路径名、去 Windows 可执行后缀、小写；
 *     `; | & ( ) < >` 另起**命令段**，每段第一个"非环境赋值"token 才是命令位（修链式/管道漏报）；
 *   - 误报修复：只有**命令位**命中 deny 才算 `destructive`；参数位/引号字面量记 `soft_risk_tokens`，
 *     不进 `risk_tokens`、不置 destructive（否则服务端按 deny 集求交会误熔断）；
 *   - `parsed=false`：空串或引号未闭合（服务端按 `unparsable_action` 保守处理）。
 *
 * 隐私边界：只在本地分词比对，向上只报布尔/特征词（工具名级 + 风险特征级），**绝不上报命令原文**。
 */
export const RISK_TOKENS_VERSION = 'dsh-risk-2026-12';

export const DEFAULT_DENY_TOKENS: readonly string[] = Object.freeze([
  'rm', 'rmdir', 'rd', 'del', 'erase', 'format', 'mkfs', 'dd', 'shred',
  'shutdown', 'reboot', 'halt', 'poweroff', 'sudo', 'su', 'runas', 'taskkill', 'kill', 'pkill',
  'iptables', 'netsh', 'reg', 'regedit', 'remove-item', 'invoke-expression', 'iex',
]);

export const DEFAULT_ASK_TOKENS: readonly string[] = Object.freeze([
  'mv', 'cp', 'chmod', 'chown', 'chgrp', 'curl', 'wget', 'scp', 'sftp', 'ssh', 'nc', 'ncat', 'netcat', 'telnet',
  'install', 'pip', 'pip3', 'npm', 'pnpm', 'yarn', 'apt', 'apt-get', 'yum', 'dnf',
  'invoke-webrequest', 'iwr', 'start-process', 'set-item', 'new-item',
  'copy-item', 'move-item', 'rename-item', 'icacls', 'takeown',
]);

export const DEFAULT_ALLOW_TOKENS: readonly string[] = Object.freeze([
  'ls', 'dir', 'cat', 'type', 'pwd', 'echo', 'head', 'tail', 'grep', 'find', 'git status', 'git diff', 'git log',
  // PowerShell 常用只读 cmdlet（决定 4-A）
  'get-childitem', 'get-content', 'get-location', 'get-item', 'get-itemproperty',
  'get-command', 'get-help', 'get-member', 'get-module', 'get-variable', 'get-alias',
  'get-history', 'get-date', 'get-process', 'get-service',
  'select-string', 'select-object', 'measure-object', 'test-path', 'resolve-path',
  'write-output', 'write-host', 'out-string', 'format-table', 'format-list',
  'sort-object', 'convertto-json', 'convertfrom-json',
]);

const COMMAND_KEYS = ['command', 'cmd', 'script', 'commandLine', 'command_line', 'input', 'shell', 'text'];
const SEPARATORS = new Set([' ', '\t', '\r', '\n', ';', '|', '&', '(', ')', '<', '>']);
const SEGMENT_SEPARATORS = new Set([';', '|', '&', '(', ')', '<', '>']);
const EXEC_SUFFIX_RE = /\.(exe|cmd|bat|com|ps1|sh)$/i;
const ASSIGNMENT_RE = /^[A-Za-z_][A-Za-z0-9_]*=/;

interface Token { raw: string; text: string; quoted: boolean; segment: number; }

/** 从工具参数里取命令串（数组参数拼成串再分词）；仅本地分析，不上报原文。 */
export function extractCommand(args: any): string {
  if (typeof args === 'string') return args;
  if (!args || typeof args !== 'object') return '';
  for (const key of COMMAND_KEYS) {
    const v = args[key];
    if (typeof v === 'string' && v.trim()) return v;
    if (Array.isArray(v) && v.length > 0 && v.every((x) => typeof x === 'string')) {
      const joined = v.join(' ').trim();
      if (joined) return joined;
    }
  }
  return '';
}

// 外层 shell 包装：`bash -c "…"`、`pwsh -Command "…"`、`cmd /c …`。取内层脚本再做风险分析，
// 否则命令位只是外层 shell 名，会漏掉内层真实命令（真机 TC-C3：CodeArts 以 bash 工具执行 Write-Output）。
const SHELL_WRAP_RE = /^\s*(?:bash|sh|zsh|dash|pwsh|powershell|cmd)(?:\.exe)?\s+(?:-{1,2}(?:c|command)|(?:\/c))\s+([\s\S]+)$/i;

/** 剥掉一层 shell 包装，返回内层脚本（去外层引号）；无法识别时原样返回。 */
export function unwrapShellCommand(text: string): string {
  const m = SHELL_WRAP_RE.exec(String(text ?? '').trim());
  if (!m) return text;
  let inner = m[1].trim();
  const first = inner[0];
  const last = inner[inner.length - 1];
  if ((first === '"' || first === "'") && last === first) inner = inner.slice(1, -1);
  return inner || text;
}

/** 归一化单个 token：去引号 → 取末段路径名 → 去可执行后缀 → 小写。 */
export function normalizeWord(raw: any): string {
  let word = String(raw ?? '').trim();
  if (!word) return '';
  word = word.replace(/^["']+|["']+$/g, '');
  const last = word.split(/[\\/]/).pop() ?? '';
  word = last || word;
  word = word.replace(EXEC_SUFFIX_RE, '');
  return word.toLowerCase();
}

/** 分词：空白与 shell 分隔符切分，`; | & ( ) < >` 另起命令段；引号内不切；`#` 边界注释。 */
export function tokenizeCommand(text: string): { parsed: boolean; tokens: Token[]; reason: string | null } {
  const src = String(text ?? '');
  if (!src.trim()) return { parsed: false, tokens: [], reason: 'empty' };
  const tokens: Token[] = [];
  let buf = '';
  let quoted = false;
  let quote: string | null = null;
  let segment = 0;
  const push = () => {
    if (buf) tokens.push({ raw: buf, text: normalizeWord(buf), quoted, segment });
    buf = '';
    quoted = false;
  };
  for (let i = 0; i < src.length; i += 1) {
    const ch = src[i];
    if (quote) {
      if (ch === quote) { quote = null; quoted = true; continue; }
      if (ch === '\\' && quote === '"' && i + 1 < src.length) { buf += src[i + 1]; i += 1; quoted = true; continue; }
      quoted = true;
      buf += ch;
      continue;
    }
    if (ch === '"' || ch === "'") { quote = ch; quoted = true; continue; }
    if (SEPARATORS.has(ch)) {
      push();
      if (SEGMENT_SEPARATORS.has(ch)) segment += 1;
      continue;
    }
    if (ch === '\\' && i + 1 < src.length) { buf += ch; continue; }
    if (ch === '#' && buf === '') { while (i < src.length && src[i] !== '\n') i += 1; segment += 1; continue; }
    buf += ch;
  }
  if (quote) return { parsed: false, tokens, reason: 'unbalanced-quote' };
  push();
  if (tokens.length === 0) return { parsed: false, tokens, reason: 'empty' };
  return { parsed: true, tokens, reason: null };
}

interface WordIndex { words: Set<string>; phrases: Set<string>; }
function buildIndex(list: readonly string[]): WordIndex {
  const words = new Set<string>();
  const phrases = new Set<string>();
  for (const entry of list) (/\s/.test(entry) ? phrases : words).add(entry);
  return { words, phrases };
}
const DENY = buildIndex(DEFAULT_DENY_TOKENS);
const ASK = buildIndex(DEFAULT_ASK_TOKENS);
const ALLOW = buildIndex(DEFAULT_ALLOW_TOKENS);

function matchWord(word: string, indexes: readonly WordIndex[]): 'deny' | 'ask' | 'allow' | null {
  const [DENY, ASK, ALLOW] = indexes;
  if (DENY.words.has(word)) return 'deny';
  if (ASK.words.has(word)) return 'ask';
  if (ALLOW.words.has(word)) return 'allow';
  return null;
}
function matchPhrase(phrase: string, indexes: readonly WordIndex[]): 'deny' | 'ask' | 'allow' | null {
  const [DENY, ASK, ALLOW] = indexes;
  if (DENY.phrases.has(phrase)) return 'deny';
  if (ASK.phrases.has(phrase)) return 'ask';
  if (ALLOW.phrases.has(phrase)) return 'allow';
  return null;
}
function groupBySegment(tokens: Token[]): Token[][] {
  const map = new Map<number, Token[]>();
  for (const tok of tokens) {
    const arr = map.get(tok.segment) ?? [];
    arr.push(tok);
    map.set(tok.segment, arr);
  }
  return [...map.values()];
}
function commandIndexOf(toks: Token[]): number {
  for (let i = 0; i < toks.length; i += 1) {
    if (!toks[i].quoted && ASSIGNMENT_RE.test(String(toks[i].raw ?? ''))) continue;
    return i;
  }
  return -1;
}
const unique = (list: string[]): string[] => [...new Set(list.filter(Boolean))];

export interface CommandRisk {
  destructive: boolean;
  riskTokens: string[];
  softRiskTokens: string[];
  parsed: boolean;
  riskTokensVersion: string;
  localDecision: 'allow' | 'ask' | 'deny';
  basis: string;
  hits: { deny: string[]; ask: string[]; allow: string[] };
}

/** 分析命令：返回三态特征 + 本地兜底结论（与服务端 command_decision 顺序一致）。 */
export interface CommandVocabulary {
  deny_tokens: string[];
  ask_tokens: string[];
  allow_tokens: string[];
  risk_tokens_version: string;
}

export function analyzeCommandRisk(args: any, vocabulary?: CommandVocabulary): CommandRisk {
  const indexes = vocabulary
    ? [buildIndex(vocabulary.deny_tokens), buildIndex(vocabulary.ask_tokens), buildIndex(vocabulary.allow_tokens)]
    : [DENY, ASK, ALLOW];
  const text = unwrapShellCommand(extractCommand(args));
  const tokenized = tokenizeCommand(text);
  const commandHits = { deny: [] as string[], ask: [] as string[], allow: [] as string[] };
  const softHits = { deny: [] as string[], ask: [] as string[], allow: [] as string[] };
  const argHits = { deny: [] as string[], ask: [] as string[], allow: [] as string[] };

  for (const segmentTokens of groupBySegment(tokenized.tokens)) {
    const cmdIndex = commandIndexOf(segmentTokens);
    for (let i = 0; i < segmentTokens.length; i += 1) {
      const tok = segmentTokens[i];
      if (!tok.text) continue;
      const isCommand = i === cmdIndex;
      let matched = matchWord(tok.text, indexes);
      let matchedWord = tok.text;
      if (!matched && isCommand) {
        const next = segmentTokens[i + 1];
        if (next?.text) {
          const phrase = `${tok.text} ${next.text}`;
          const phraseHit = matchPhrase(phrase, indexes);
          if (phraseHit) { matched = phraseHit; matchedWord = phrase; }
        }
      }
      if (!matched) continue;
      if (isCommand) commandHits[matched].push(matchedWord);
      else if (tok.quoted) softHits[matched].push(matchedWord);
      else if (matched === 'deny') softHits.deny.push(matchedWord);
      else argHits[matched].push(matchedWord);
    }
  }

  const destructive = commandHits.deny.length > 0;
  const riskTokens = unique([
    ...commandHits.deny, ...commandHits.ask, ...commandHits.allow, ...argHits.ask, ...argHits.allow,
  ]);
  const softRiskTokens = unique([...softHits.deny, ...softHits.ask, ...softHits.allow]);

  let localDecision: 'allow' | 'ask' | 'deny';
  let basis: string;
  if (destructive) { localDecision = 'deny'; basis = `deny_tokens:${commandHits.deny[0]}`; }
  else if (!tokenized.parsed) { localDecision = 'ask'; basis = `unparsable:${tokenized.reason ?? 'unknown'}`; }
  else if (commandHits.ask.length > 0) { localDecision = 'ask'; basis = `ask_tokens:${commandHits.ask[0]}`; }
  else if (commandHits.allow.length > 0) { localDecision = 'allow'; basis = `allow_tokens:${commandHits.allow[0]}`; }
  else if (softRiskTokens.length > 0) { localDecision = 'ask'; basis = `arg_position_risk:${softRiskTokens.join(',')}`; }
  else { localDecision = 'ask'; basis = 'in_guard_list_unknown'; }

  return {
    destructive, riskTokens, softRiskTokens, parsed: tokenized.parsed,
    riskTokensVersion: vocabulary?.risk_tokens_version ?? RISK_TOKENS_VERSION, localDecision, basis,
    hits: { deny: unique(commandHits.deny), ask: unique(commandHits.ask), allow: unique(commandHits.allow) },
  };
}