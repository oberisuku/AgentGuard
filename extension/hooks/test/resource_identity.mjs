import assert from 'node:assert/strict';
import { mkdtemp, writeFile, readFile, rm, symlink, mkdir } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { ResourceIdentity, linuxMounts, verifyRollbackPath, readVerificationFile } from '../dist/resource_identity.js';

const root = await mkdtemp(join(tmpdir(), 'agentguard-resource-'));
process.env.AGENTGUARD_DEVICE_FILE = join(root, 'device-key');
try {
  const file = join(root, 'report.txt');
  await writeFile(file, 'v7');
  const versions = new ResourceIdentity();
  versions.prepare(file, root, 'chat', 'read').complete();
  await writeFile(file, 'v8');
  assert.throws(() => versions.prepare(file, root, 'chat', 'write').check(), /VERSION_CONFLICT/);
  versions.prepare(file, root, 'chat', 'read').complete();
  versions.prepare(file, root, 'chat', 'write').check();
  const pending = versions.prepare(file, root, 'other-chat', 'write');
  await writeFile(file, 'v9');
  assert.throws(() => pending.check(), /VERSION_CONFLICT/);
  const mounts = linuxMounts(
    '34 1 0:31 / /mnt/team\\040docs rw - cifs //filesrv/team rw\n' +
    '35 1 0:32 /sub /mnt/sub rw - nfs server:/exports/team rw');
  assert.deepEqual(mounts[0], { root: '/mnt/team docs', source: '//filesrv/team', kind: 'smb' });
  assert.deepEqual(mounts[1], { root: '/mnt/sub', source: 'server:/exports/team/sub', kind: 'nfs' });
  assert.equal(linuxMounts('1 0 0:1 / /mnt/share rw - lustre server:/shared rw')[0].kind, 'unsupported');
  assert.equal(linuxMounts('1 0 0:1 / / rw - ext4 /dev/sda rw')[0].kind, 'local');
  const workspace = join(root, 'workspace'), outside = join(root, 'outside');
  await mkdir(workspace); await mkdir(outside);
  await symlink(outside, join(workspace, 'linked'), process.platform === 'win32' ? 'junction' : 'dir');
  assert.throws(() => verifyRollbackPath(join(workspace, 'linked', 'target.txt'), workspace), /BAD_PATH/);
  verifyRollbackPath(join(workspace, 'new.txt'), workspace);
  assert.throws(() => readVerificationFile(join(workspace, 'linked', 'target.txt'), workspace), /BAD_PATH/);
  assert.deepEqual(readVerificationFile(join(workspace, 'new.txt'), workspace), { exists: false, sha256: null, bytes: 0 });
  const source = join(workspace, 'source.txt');
  await writeFile(source, 'Revenue 12.5');
  assert.equal(readVerificationFile(source, workspace, true).text, 'Revenue 12.5');
  assert.equal(readVerificationFile(source, workspace).text, undefined);
  await writeFile(source, Buffer.alloc(1024 * 1024 + 1));
  assert.throws(() => readVerificationFile(source, workspace, true), /FILE_UNSUPPORTED/);
  const { linuxMounts: dshMounts } = await import('../../../extension-dsh/src/resource_identity.js');
  assert.equal((await readFile(new URL('../../../extension-dsh/src/resource_identity.js', import.meta.url), 'utf8')).replaceAll('\r\n', '\n'),
    '// Generated from extension/hooks/src/resource_identity.ts. Keep both adapters aligned.\n' +
    (await readFile(new URL('../dist/resource_identity.js', import.meta.url), 'utf8')).replaceAll('\r\n', '\n'));
  assert.deepEqual(dshMounts('1 0 0:1 / /share rw - cifs //server/share rw'),
    linuxMounts('1 0 0:1 / /share rw - cifs //server/share rw'));
  console.log('RESOURCE_IDENTITY_PASS');
} finally {
  await rm(root, { recursive: true, force: true });
}
