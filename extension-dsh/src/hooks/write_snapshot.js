/**
 * T22 写前快照（采集/校验）与回滚写回（恢复内容落盘）。
 *
 * 部署形态：Hub 在华为云 ECS、宿主在用户本机（跨网络不同机）。因此
 *   - **写前**：插件读目标文件当前内容 → 算摘要 → 随 `fs_write_intent` 上报 Hub 存储；
 *   - **回滚**：Hub 下发恢复内容 → 插件写回目标文件 → 回报结果与写回后的摘要。
 *
 * 硬约束（本文件遵守，调用方也要遵守）：
 *   1. **采集只读**：绝不在采集阶段改动文件；
 *   2. **写回只在收到下发指令时发生**：本文件不订阅任何事件，只被 rollback.js 调用；
 *   3. **如实**：读不到/太大/二进制/不可写都如实返回状态与错误码，不假装成功
 *      （服务端据此标 `rollbackable=false` 或 `result=failed`）；
 *   4. **可核对**：恢复内容与 `content_digest` 必须自洽；写回后再读回校验一次摘要，
 *      哈希对不上宁可报失败，也不报成功。
 *
 * 摘要口径（与 Hub 交换）：`sha256:<hex>`，对**文件字节**求 SHA-256（文本文件即
 * UTF-8 编码后的字节）。这样服务端拿到 `content` 也能自行复算校验。
 */

import { createHash } from 'node:crypto';
import {
  existsSync,
  mkdirSync,
  readFileSync,
  renameSync,
  statSync,
  unlinkSync,
  writeFileSync,
} from 'node:fs';
import { dirname, isAbsolute, resolve } from 'node:path';

/** 快照采集状态词表（如实上报，服务端据此判 `rollbackable`）。 */
export const SNAPSHOT_STATE = Object.freeze({
  CAPTURED: 'captured',       // 读到了内容，可回滚
  MISSING: 'missing',         // 文件不存在（新建类写入：操作前无内容）
  TOO_LARGE: 'too_large',     // 超过采集上限（未上传内容，不可回滚）
  BINARY: 'binary',           // 二进制/非文本（不以文本形式上传，不可按文本回滚）
  DIRECTORY: 'directory',     // 目标是目录（如 mkdir），无文件内容可采
  UNREADABLE: 'unreadable',   // 无权限/IO 错误
  DISABLED: 'disabled',       // 插件配置关闭了快照采集（诚实降级）
});

/** 默认单文件快照上限：1 MiB（超过则如实标 too_large，不静默截断）。 */
export const DEFAULT_SNAPSHOT_MAX_BYTES = 1_048_576;

/** 二进制探测窗口：只看前 8 KiB 里有没有 NUL。 */
const BINARY_PROBE_BYTES = 8_192;

/** 快照错误码（上报用，便于服务端标"不可回滚"原因）。 */
export const E_SNAPSHOT_TOO_LARGE = 'E_SNAPSHOT_TOO_LARGE';
export const E_SNAPSHOT_BINARY = 'E_SNAPSHOT_BINARY';
export const E_SNAPSHOT_UNREADABLE = 'E_SNAPSHOT_UNREADABLE';
export const E_ROLLBACK_DIGEST_MISMATCH = 'E_ROLLBACK_DIGEST_MISMATCH';
export const E_ROLLBACK_CONFLICT = 'E_ROLLBACK_CONFLICT';
export const E_ROLLBACK_VERIFY_FAILED = 'E_ROLLBACK_VERIFY_FAILED';
export const E_ROLLBACK_WRITE_FAILED = 'E_ROLLBACK_WRITE_FAILED';
export const E_ROLLBACK_IS_DIRECTORY = 'E_ROLLBACK_IS_DIRECTORY';
export const E_ROLLBACK_NO_CONTENT = 'E_ROLLBACK_NO_CONTENT';

/**
 * 对文本按 UTF-8 字节算 `sha256:<hex>`。
 * @param {string} text
 * @returns {string}
 */
export function textDigest(text) {
  return `sha256:${createHash('sha256').update(String(text), 'utf8').digest('hex')}`;
}

/**
 * 对 Buffer 算 `sha256:<hex>`（与 textDigest 同口径：都是字节）。
 * @param {Buffer} buf
 * @returns {string}
 */
export function bufferDigest(buf) {
  return `sha256:${createHash('sha256').update(buf).digest('hex')}`;
}

/**
 * 把宿主给的路径解析成可读写的绝对路径。
 *
 * 相对路径按 `workspaceRoot` 解析（缺省退回进程 cwd）——与 DSH 工具参数的惯例一致；
 * 解析失败/空串返回 `null`，调用方不得用空路径去读文件（否则会读到 cwd 目录）。
 *
 * @param {unknown} rawPath
 * @param {string} [workspaceRoot]
 * @returns {string|null}
 */
export function resolveTargetPath(rawPath, workspaceRoot) {
  const raw = typeof rawPath === 'string' ? rawPath.trim() : '';
  if (!raw) return null;
  if (isAbsolute(raw)) return resolve(raw);
  const root = typeof workspaceRoot === 'string' && workspaceRoot.trim()
    ? workspaceRoot.trim()
    : process.cwd();
  return resolve(root, raw);
}

/** 是否为"文本"内容（前 8 KiB 无 NUL 视为文本；与 common tools 的启发式一致）。 */
function looksBinary(buf) {
  const end = Math.min(buf.length, BINARY_PROBE_BYTES);
  for (let i = 0; i < end; i += 1) {
    if (buf[i] === 0) return true;
  }
  return false;
}

/**
 * 采集写前快照（**只读**）。
 *
 * @param {unknown} rawPath       宿主给的路径（相对/绝对都接受）
 * @param {object} [opts]
 * @param {string} [opts.workspaceRoot] 相对路径的解析根
 * @param {boolean} [opts.enabled]      采集开关（false → 返回 `disabled`，不读文件）
 * @param {number} [opts.maxBytes]      单文件上限（默认 1 MiB）
 * @returns {{
 *   path: string|null, path_raw: string|null, snapshot_state: string,
 *   file_existed: boolean, content?: string, content_digest?: string|null,
 *   content_bytes?: number, error_code?: string, error?: string
 * }}
 */
export function captureFileSnapshot(rawPath, opts = {}) {
  const workspaceRoot = opts.workspaceRoot;
  const raw = typeof rawPath === 'string' ? rawPath : null;
  const target = resolveTargetPath(raw, workspaceRoot);
  const base = {
    path: target,
    path_raw: raw,
    snapshot_state: SNAPSHOT_STATE.UNREADABLE,
    file_existed: false,
    content_digest: null,
  };
  if (target === null) {
    return { ...base, snapshot_state: SNAPSHOT_STATE.MISSING, error_code: 'E_SNAPSHOT_NO_PATH' };
  }
  if (opts.enabled === false) {
    // 诚实降级：配置关闭了采集 → 明确标 disabled，服务端据此判"不可回滚"
    return { ...base, snapshot_state: SNAPSHOT_STATE.DISABLED };
  }
  const maxBytes = Number.isFinite(opts.maxBytes) && opts.maxBytes > 0
    ? Number(opts.maxBytes)
    : DEFAULT_SNAPSHOT_MAX_BYTES;

  let stat;
  try {
    stat = statSync(target);
  } catch (err) {
    if (err?.code === 'ENOENT') {
      // 新建类写入：操作前文件不存在是**正常事实**，不是错误
      return { ...base, snapshot_state: SNAPSHOT_STATE.MISSING, file_existed: false };
    }
    return {
      ...base,
      snapshot_state: SNAPSHOT_STATE.UNREADABLE,
      error_code: E_SNAPSHOT_UNREADABLE,
      error: String(err?.code ?? err),
    };
  }
  if (stat.isDirectory()) {
    return { ...base, snapshot_state: SNAPSHOT_STATE.DIRECTORY, file_existed: true };
  }
  if (!stat.isFile()) {
    return {
      ...base,
      snapshot_state: SNAPSHOT_STATE.UNREADABLE,
      file_existed: true,
      error_code: E_SNAPSHOT_UNREADABLE,
      error: 'not_a_regular_file',
    };
  }
  if (stat.size > maxBytes) {
    // 不静默截断：截断后的内容写回去会毁文件
    return {
      ...base,
      snapshot_state: SNAPSHOT_STATE.TOO_LARGE,
      file_existed: true,
      content_bytes: stat.size,
      error_code: E_SNAPSHOT_TOO_LARGE,
    };
  }

  let buf;
  try {
    buf = readFileSync(target);
  } catch (err) {
    return {
      ...base,
      snapshot_state: SNAPSHOT_STATE.UNREADABLE,
      file_existed: true,
      error_code: E_SNAPSHOT_UNREADABLE,
      error: String(err?.code ?? err),
    };
  }
  if (looksBinary(buf)) {
    return {
      ...base,
      snapshot_state: SNAPSHOT_STATE.BINARY,
      file_existed: true,
      content_bytes: buf.length,
      error_code: E_SNAPSHOT_BINARY,
    };
  }
  const content = buf.toString('utf8');
  return {
    ...base,
    snapshot_state: SNAPSHOT_STATE.CAPTURED,
    file_existed: true,
    content,
    content_digest: bufferDigest(buf),
    content_bytes: buf.length,
  };
}

/** 读取文件当前摘要；不存在返回 `null`。 */
function currentDigest(target) {
  try {
    if (!existsSync(target)) return null;
    const st = statSync(target);
    if (!st.isFile()) return `not-a-file:${st.isDirectory() ? 'dir' : 'other'}`;
    return bufferDigest(readFileSync(target));
  } catch {
    return 'unreadable';
  }
}

/**
 * 按服务端下发的恢复内容写回目标文件（**只在收到下发指令时调用**）。
 *
 * 语义（逐项如实）：
 *   - `content_digest` 与 `content` 不自洽 → `failed` + `E_ROLLBACK_DIGEST_MISMATCH`，**不写**；
 *   - 给了 `expect_current_digest` 且与当前文件不符 → `conflict` + `E_ROLLBACK_CONFLICT`，**不写**；
 *   - 当前内容已等于目标内容 → `success` + `noop=true`（幂等：重复回滚不报错）；
 *   - `remove=true` → 删除目标文件（仅当下发方显式要求；用于"操作前不存在"的新建文件）；
 *   - 写回后**读回复验摘要**，不符则报 `failed`（不谎报成功）。
 *
 * @param {object} p
 * @param {unknown} p.path                 目标路径（服务端下发，相对路径按 workspaceRoot 解析）
 * @param {string|null} [p.content]        恢复内容（文本）
 * @param {string|null} [p.contentDigest]  服务端声明的恢复内容摘要
 * @param {string|null} [p.expectCurrentDigest] 服务端冲突检测用的"当前应有内容"摘要
 * @param {boolean} [p.remove]             是否执行删除（服务端显式要求）
 * @param {string} [p.workspaceRoot]
 * @param {number} [p.maxBytes]            写回内容上限（防超限误写）
 * @returns {{
 *   ok: boolean, result: 'success'|'failed'|'conflict',
 *   reason: string, error_code?: string, path: string|null,
 *   content_digest?: string|null, noop?: boolean, removed?: boolean, created_parent?: boolean
 * }}
 */
export function restoreFileContent(p = {}) {
  const target = resolveTargetPath(p.path, p.workspaceRoot);
  const fail = (result, errorCode, reason, extra = {}) => ({
    ok: false, result, reason, error_code: errorCode, path: target, ...extra,
  });
  if (target === null) {
    return fail('failed', 'E_ROLLBACK_NO_PATH', '恢复下发缺少目标路径（path 为空）');
  }
  const maxBytes = Number.isFinite(p.maxBytes) && p.maxBytes > 0
    ? Number(p.maxBytes)
    : DEFAULT_SNAPSHOT_MAX_BYTES;
  const before = currentDigest(target);
  const expect = typeof p.expectCurrentDigest === 'string' && p.expectCurrentDigest.trim()
    ? p.expectCurrentDigest.trim()
    : null;
  if (expect && before !== expect) {
    return fail('conflict', E_ROLLBACK_CONFLICT,
      '宿主当前文件与预期摘要不一致。');
  }

  // ---- 删除语义（仅显式要求时）-------------------------------------------
  if (p.remove === true) {
    try {
      if (!existsSync(target)) {
        return {
          ok: true, result: 'success', reason: '目标文件已不存在（幂等）',
          path: target, noop: true, removed: false, content_digest: null,
        };
      }
      const st = statSync(target);
      if (st.isDirectory()) {
        return fail('failed', E_ROLLBACK_IS_DIRECTORY, '目标是目录，拒绝删除（回滚只处理文件）');
      }
      unlinkSync(target);
      return {
        ok: true, result: 'success', reason: '已删除目标文件（恢复到"操作前不存在"）',
        path: target, removed: true, content_digest: null,
      };
    } catch (err) {
      return fail('failed', E_ROLLBACK_WRITE_FAILED, `删除失败：${String(err?.code ?? err)}`);
    }
  }

  // ---- 内容写回 ----------------------------------------------------------
  if (typeof p.content !== 'string') {
    return fail('failed', E_ROLLBACK_NO_CONTENT, '恢复下发缺少 content（或 content 非文本）');
  }
  if (Buffer.byteLength(p.content, 'utf8') > maxBytes) {
    return fail('failed', E_SNAPSHOT_TOO_LARGE,
      `恢复内容超过写回上限 ${maxBytes} 字节，拒绝写入`);
  }
  const declared = typeof p.contentDigest === 'string' && p.contentDigest.trim()
    ? p.contentDigest.trim()
    : null;
  const actual = textDigest(p.content);
  if (declared && declared !== actual) {
    // 内容与摘要不自洽 = 传输损坏或被篡改：宁可不写
    return fail('failed', E_ROLLBACK_DIGEST_MISMATCH,
      `恢复内容与 content_digest 不符（声明 ${declared}，实算 ${actual}）`, { content_digest: actual });
  }

  if (before === actual) {
    return {
      ok: true, result: 'success', reason: '目标文件内容已等于恢复内容（幂等，无需写入）',
      path: target, noop: true, content_digest: actual,
    };
  }

  let createdParent = false;
  try {
    const dir = dirname(target);
    if (!existsSync(dir)) {
      mkdirSync(dir, { recursive: true });
      createdParent = true;
    }
  } catch (err) {
    return fail('failed', E_ROLLBACK_WRITE_FAILED, `创建目录失败：${String(err?.code ?? err)}`);
  }

  const tmp = `${target}.agentguard-rollback-${process.pid}-${Date.now().toString(36)}.tmp`;
  try {
    writeFileSync(tmp, p.content, 'utf8');
    renameSync(tmp, target);
  } catch (err) {
    try {
      if (existsSync(tmp)) unlinkSync(tmp);
    } catch {
      /* 临时文件清理失败不影响写回结论。 */
    }
    return fail('failed', E_ROLLBACK_WRITE_FAILED, `原子替换失败：${String(err?.code ?? err)}`);
  }

  // 读回复验：写回后哈希必须等于恢复内容摘要，否则如实报失败
  const after = currentDigest(target);
  if (after !== actual) {
    return fail('failed', E_ROLLBACK_VERIFY_FAILED,
      `写回后校验失败（期望 ${actual}，实际 ${after ?? 'missing'}）`, { content_digest: after });
  }
  return {
    ok: true,
    result: 'success',
    reason: '已写回恢复内容并校验通过',
    path: target,
    content_digest: actual,
    noop: false,
    ...(createdParent ? { created_parent: true } : {}),
  };
}
