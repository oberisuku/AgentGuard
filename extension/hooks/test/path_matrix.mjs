/**
 * F-018 路径提取矩阵（用编译产物直接断言，不引入 npm 依赖）。
 * 失败时抛 assert，Node 以非 0 退出码结束。
 */
import assert from 'node:assert';

import {
  extractFilePath,
  isCommandTool,
  shouldRequestPermit,
} from '../dist/path_args.js';

// 1. 提取顺序：file_path 优先于 filePath / path
assert.equal(extractFilePath({ file_path: 'a.ts' }), 'a.ts');
assert.equal(extractFilePath({ filePath: 'b.ts' }), 'b.ts');
assert.equal(extractFilePath({ path: 'c.ts' }), 'c.ts');
assert.equal(
  extractFilePath({ path: 'fallback.ts', file_path: 'primary.ts' }),
  'primary.ts',
);

// 2. 空参数 / 空路径统一返回 ''，不产生空串以外的东西
assert.equal(extractFilePath({}), '');
assert.equal(extractFilePath(null), '');
assert.equal(extractFilePath({ path: '' }), '');

// 3. 命令工具不要求 path；文件工具空路径不发送 permit
assert.equal(isCommandTool('pwsh'), true);
assert.equal(isCommandTool('read_file'), false);
assert.equal(shouldRequestPermit('read_file', ''), false);
assert.equal(shouldRequestPermit('read_file', 'a.ts'), true);
assert.equal(shouldRequestPermit('pwsh', ''), true);

console.log('PATH_MATRIX_PASS');