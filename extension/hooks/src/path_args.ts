/**
 * 路径参数提取与工具分类（F-018）。
 *
 * 为什么单独成纯函数文件：
 * - 不同宿主/工具把文件路径放在不同字段名里（file_path / filePath / path …）；
 * - 提取顺序必须唯一，否则同一次调用在不同钩子里会算出不同 path；
 * - 纯函数无 IO，便于用编译产物直接断言（test/path_matrix.mjs）。
 */

// 提取顺序：先显式文件路径，再兼容旧命名，最后才退到通用 path。
export const FILE_PATH_KEYS = [
  'file_path',
  'filePath',
  'filepath',
  'path',
  'file',
  'target',
  'filename',
] as const;

const COMMAND_TOOLS = new Set([
  'bash', 'shell', 'command', 'terminal', 'pwsh', 'powershell',
  'exec', 'run', 'execute', 'sh', 'zsh',
]);

const READ_TOOLS = new Set([
  'read', 'readfile', 'read_file', 'get_file', 'getfile', 'open', 'cat', 'view', 'preview',
]);
const WRITE_TOOLS = new Set([
  'write', 'edit', 'editfile', 'writefile', 'createfile', 'patch', 'applypatch',
  'edit_file', 'write_file', 'create_file', 'apply_patch',
  'multiedit', 'notebookedit', 'deletefile', 'delete', 'delete_file', 'removefile', 'remove_file',
]);

export function resolveOperation(tool: string): 'read' | 'write' | null {
  const name = tool.toLowerCase();
  if (READ_TOOLS.has(name)) return 'read';
  if (WRITE_TOOLS.has(name)) return 'write';
  return null;
}

/** 可预测错误码：受支持文件工具缺路径。 */
export const E_EMPTY_PATH = 'E_EMPTY_PATH';

/** 从工具参数里提取文件路径；缺失或空串统一返回 ''。 */
export function extractFilePath(args: any): string {
  if (!args || typeof args !== 'object') return '';
  for (const key of FILE_PATH_KEYS) {
    const value = (args as Record<string, unknown>)[key];
    if (typeof value === 'string' && value.length > 0) return value;
  }
  return '';
}

/** 是否命令类工具：命令不需要 path，也不进入文件裁决。 */
export function isCommandTool(tool: string): boolean {
  return COMMAND_TOOLS.has(String(tool || '').toLowerCase());
}

/**
 * 是否需要发送带路径的许可请求：
 * - 命令工具：需要许可，但不要求 path；
 * - 受支持文件工具：必须有 path，空路径不发送 permit（fail-closed）。
 */
export function shouldRequestPermit(tool: string, path: string): boolean {
  if (isCommandTool(tool)) return true;
  return path.length > 0;
}
