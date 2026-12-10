/**
 * 命令分级策略（CommandPolicy）的**取用与缓存**（B17f）。
 *
 * 为什么单独成模块：
 *   - `command_risk.js` 是**纯函数**（分词 + 三态归类），不应掺杂 HTTP 与定时器；
 *   - 策略来源要满足 `spec.md` 10.2.1-1 的三层优先级：
 *       ① 服务端策略（`GET /policy/command-guard`，权威）
 *       ② 插件本地 config（同名同义字段，`spec.md` 10.4.2）
 *       ③ 内置默认（`command_risk.js` 的 DEFAULT_*）
 *     本模块负责"①→②→③ 解析 + 在线拉取/缓存/热更新"。
 *
 * 重要边界（服务端策略端点未就绪时的行为）：
 *   - codex 的 B17a 已交付 `GET/PUT /policy/command-guard`（`server/app/policy.py`），
 *     本模块在握手（含重连）与轮询时拉取并原子替换缓存；拉取成功即"在线以服务端为准"。
 *   - 若端点不可用（尚未部署 / 404 / 403 / 网络失败）：本模块**不报错、不中断插件**，
 *     保持本地/内置词表，并只在首次/错误码变化时记一条日志（这是设计内的降级路径）。
 *
 * 2026-12-09 裁决（决定 2-C）：**服务端只能"更严"，不能"更松"**。
 *   - 词表与四个动作：服务端下发即采纳（可增可减，属策略内容）；
 *   - 但 `guardCommands` / `commandGuardList` 这两个**"管不管/管哪些"的开关**采用
 *     **单调合并**：
 *       `guardCommands = 本地 || 服务端`（远端可以收紧，但不能把本机拦截静默关掉）；
 *       `commandGuardList = 本地 ∪ 服务端`（远端可以加工具，但不能把本机名单缩小）。
 *   - 理由：安全插件不应被远端配置"静默降级"；这也避免一次误配置让所有机器失去防护。
 *   - 与 spec 10.2.1-1"服务端优先"的偏差已记录在 COLLAB_LOG（2026-12-09 裁决）。
 */

import { normalizeCommandPolicy } from './command_risk.js';

/** 服务端命令策略端点（`spec.md` 10.2.1-2：沿用 `/policy/command-guard`，不新增端点）。 */
export const COMMAND_POLICY_PATH = '/policy/command-guard';

/** 内置默认刷新间隔（5 分钟）：用于发现服务端策略热更新（AC8）。 */
export const DEFAULT_POLICY_REFRESH_MS = 300_000;

/**
 * 命令策略存储：持有"当前生效策略"的不可变快照，并对服务端做尽力拉取。
 */
export class CommandPolicyStore {
  /**
   * @param {object} opts
   * @param {Record<string, any>} [opts.local]        插件本地 config（snake_case，可缺省）
   * @param {import('../rest_client.js').RestClient|null} [opts.rest] REST 客户端（可为 null：纯本地）
   * @param {(level: string, msg: string) => void} [opts.logger]
   * @param {number} [opts.refreshMs] 轮询间隔（0/负数 = 不轮询；仍会在 ready 时拉一次）
   * @param {boolean} [opts.fetchEnabled] 是否允许向服务端拉取（默认 true）
   * @param {boolean} [opts.localGuardCommands] 本地命令纳管开关（远端不覆盖，仅用于差异提示）
   * @param {readonly string[]} [opts.localGuardList] 本地命令名单（同上）
   */
  constructor(opts = {}) {
    this.logger = opts.logger ?? (() => {});
    this.rest = opts.rest ?? null;
    this.fetchEnabled = opts.fetchEnabled !== false;
    this.refreshMs = Number(opts.refreshMs ?? DEFAULT_POLICY_REFRESH_MS);
    this.localGuardCommands = opts.localGuardCommands !== false;
    this.localGuardList = Array.isArray(opts.localGuardList) ? [...opts.localGuardList] : null;

    // ② 本地 config / ③ 内置默认：normalizeCommandPolicy 内部对缺省字段回退内置默认
    const localPolicy = normalizeCommandPolicy({ ...(opts.local ?? {}), source: 'local' });
    this.localPolicy = localPolicy;
    this.cached = localPolicy;
    this.serverAvailable = false;
    /** @type {string|null} */
    this.lastError = null;
    /** @type {Promise<any>|null} */
    this.inflight = null;
    /** @type {ReturnType<typeof setInterval>|null} */
    this.timer = null;
    /** 日志去重：同一个错误码只记一次 */
    this.lastNotedError = null;
    this.lastNotedVersion = localPolicy.version;
  }

  /**
   * 当前生效策略（同步、无 IO）：调用方每次判定前取一次即可（快照是原子替换的）。
   * @returns {ReturnType<typeof normalizeCommandPolicy>}
   */
  current() {
    return this.cached;
  }

  /**
   * 生效的"命令纳管总开关"（决定 2-C：**单调合并**，服务端只能更严）。
   *
   * `本地 || 服务端`：远端可以把拦截收紧（false→true），但不能把本机拦截静默关掉。
   * @returns {boolean}
   */
  effectiveGuardCommands() {
    if (this.localGuardCommands) return true;
    return this.cached?.guardCommands === true;
  }

  /**
   * 生效的命令工具名单（决定 2-C：**取并集**，服务端只能加、不能减）。
   *
   * @returns {string[]|null} 空/未配置时返回 null，调用方回退内置默认名单
   */
  effectiveCommandGuardList() {
    const local = Array.isArray(this.localGuardList) ? this.localGuardList : [];
    const remote = Array.isArray(this.cached?.commandGuardList) ? this.cached.commandGuardList : [];
    const merged = [...new Set([...local, ...remote].map((x) => String(x).trim()).filter(Boolean))];
    return merged.length > 0 ? merged : null;
  }

  /**
   * 尽力向服务端拉取策略并原子替换缓存。
   *
   * 失败（404/403/网络/超时）**不抛错**：保持现有缓存，记录错误码，按本地兜底继续。
   *
   * @returns {Promise<{ok: boolean, error_code?: string, policy?: object}>}
   */
  async refresh() {
    if (!this.fetchEnabled || !this.rest) {
      return { ok: false, error_code: 'E_DISABLED' };
    }
    if (this.inflight) return this.inflight;
    this.inflight = (async () => {
      const res = await this.rest.getCommandPolicy();
      if (!res.ok) {
        this.serverAvailable = false;
        this.lastError = res.error_code ?? 'E_UNKNOWN';
        if (this.lastNotedError !== this.lastError) {
          this.lastNotedError = this.lastError;
          this.logger('info', `[command_policy] 未取得服务端命令策略（${this.lastError}），`
            + `按本地/内置词表兜底（version=${this.localPolicy.version}）`);
        }
        return { ok: false, error_code: this.lastError };
      }
      const policy = normalizeCommandPolicy({ ...res.policy, source: 'server' });
      this.cached = policy;
      this.serverAvailable = true;
      this.lastError = null;
      this.lastNotedError = null;

      if (this.lastNotedVersion !== policy.version) {
        this.lastNotedVersion = policy.version;
        this.logger('info', `[command_policy] 已加载服务端命令策略 version=${policy.version}`
          + ` policy_version=${policy.policyVersion}（deny=${policy.denyTokens.length}`
          + ` ask=${policy.askTokens.length} allow=${policy.allowTokens.length}）`);
      }
      this._noteMonotonicMerge(policy);
      return { ok: true, policy };
    })().catch((err) => {
      // 理论上 rest_client 已结构化吞掉异常；这里再兜一层，绝不因为策略拉取打断工具调用
      this.serverAvailable = false;
      this.lastError = 'E_POLICY_FETCH_FAILED';
      if (this.lastNotedError !== this.lastError) {
        this.lastNotedError = this.lastError;
        this.logger('warn', `[command_policy] 拉取命令策略异常（按本地兜底）：${String(err)}`);
      }
      return { ok: false, error_code: this.lastError };
    }).finally(() => {
      this.inflight = null;
    });
    return this.inflight;
  }

  /**
   * 决定 2-C：记录"单调合并"时的行为（远端想放松 → 忽略并告警；想收紧 → 采纳并告知）。
   * @param {ReturnType<typeof normalizeCommandPolicy>} policy
   */
  _noteMonotonicMerge(policy) {
    const remoteGuard = policy?.guardCommands;
    if (typeof remoteGuard === 'boolean') {
      if (remoteGuard === false && this.localGuardCommands) {
        this.logger('warn', '[command_policy] 服务端 guardCommands=false 被忽略：'
          + '本机已开启命令纳管（决定 2-C：服务端不能放松本机拦截）');
      } else if (remoteGuard === true && !this.localGuardCommands) {
        this.logger('warn', '[command_policy] 服务端 guardCommands=true 已生效：'
          + '本机原本关闭，现按"服务端只能更严"收紧（决定 2-C）');
      }
    }
    const remoteList = policy?.commandGuardList;
    if (Array.isArray(remoteList)) {
      const local = this.localGuardList ?? [];
      const added = remoteList.filter((x) => !local.includes(x));
      const ignored = local.length > 0 && remoteList.length > 0
        && remoteList.every((x) => local.includes(x)) === false;
      if (added.length > 0) {
        this.logger('info', `[command_policy] 服务端命令名单新增 ${added.length} 项：${added.join(',')}`);
      }
      if (ignored) {
        // 本地有、远端没有的工具不会被移除（并集），只在日志里点明
        this.logger('info', '[command_policy] 远端名单未包含本机部分工具，按并集保留（决定 2-C）');
      }
    }
  }

  /** 启动轮询（首次立即拉一次；`refreshMs<=0` 时只拉一次）。 */
  start() {
    void this.refresh();
    if (!(this.refreshMs > 0) || this.timer) return;
    this.timer = setInterval(() => {
      void this.refresh();
    }, this.refreshMs);
    // 不要把宿主进程钉住（Node 定时器语义；浏览器/宿主环境没有 unref 时忽略）
    this.timer?.unref?.();
  }

  /** 停止轮询（插件卸载时调用）。 */
  stop() {
    if (this.timer) {
      clearInterval(this.timer);
      this.timer = null;
    }
  }
}

/**
 * 便捷构造：`createCommandPolicyStore({ local, rest, logger, ... })`。
 * @param {ConstructorParameters<typeof CommandPolicyStore>[0]} opts
 * @returns {CommandPolicyStore}
 */
export function createCommandPolicyStore(opts) {
  return new CommandPolicyStore(opts);
}
