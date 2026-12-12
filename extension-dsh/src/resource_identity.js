// Generated from extension/hooks/src/resource_identity.ts. Keep both adapters aligned.
import { createHash, randomBytes } from 'node:crypto';
import { execFileSync } from 'node:child_process';
import { closeSync, existsSync, fstatSync, mkdirSync, openSync, readSync, readFileSync, readdirSync, realpathSync, statSync, writeFileSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, isAbsolute, join, relative, resolve, sep } from 'node:path';
function deviceKey() {
    const location = process.env.AGENTGUARD_DEVICE_FILE || join(homedir(), '.agentguard', 'device-key');
    mkdirSync(dirname(location), { recursive: true, mode: 0o700 });
    try {
        writeFileSync(location, randomBytes(32).toString('hex'), { flag: 'wx', mode: 0o600 });
    }
    catch (error) {
        if (error.code !== 'EEXIST')
            throw error;
    }
    const key = readFileSync(location, 'utf8').trim();
    if (!/^[0-9a-f]{64}$/.test(key))
        throw new Error('E_RESOURCE_DEVICE：设备登记文件无效');
    return key;
}
function actualPath(path) {
    if (existsSync(path))
        return realpathSync.native(path);
    const parent = dirname(path);
    if (parent === path)
        throw new Error('E_RESOURCE_PATH：无法解析文件路径');
    return join(actualPath(parent), relative(parent, path));
}
function version(path) {
    try {
        if (statSync(path).isDirectory()) {
            return 'directory:' + createHash('sha256').update(JSON.stringify(readdirSync(path).sort())).digest('hex');
        }
        return createHash('sha256').update(readFileSync(path)).digest('hex');
    }
    catch (error) {
        if (error.code === 'ENOENT')
            return 'missing';
        throw new Error('E_RESOURCE_VERSION：无法核对目标文件版本');
    }
}
function inside(path, root) {
    const part = relative(root, path);
    return !isAbsolute(part) && part !== '..' && !part.startsWith('..' + sep);
}
function samePath(left, right) {
    return process.platform === 'win32' ? left.toLowerCase() === right.toLowerCase() : left === right;
}
const unescapeMount = (value) => value.replace(/\\([0-7]{3})/g, (_, code) => String.fromCharCode(parseInt(code, 8)));
/** Parse the kernel mount table, including bind-mount roots within an export. */
export function linuxMounts(text) {
    return text.trim().split('\n').filter(Boolean).map(line => {
        const [left, right] = line.split(' - ');
        const fields = left.split(' ');
        const [type, rawSource] = (right || '').split(' ');
        const exportRoot = unescapeMount(fields[3] || '/');
        const source = unescapeMount(rawSource || '');
        const root = unescapeMount(fields[4] || '');
        const kind = type === 'cifs' || type === 'smb3' ? 'smb'
            : type === 'nfs' || type === 'nfs4' ? 'nfs'
                : /^(ext[234]|xfs|btrfs|tmpfs|ramfs|overlay|zfs|vfat|exfat|ntfs3?|squashfs|iso9660)$/.test(type)
                    ? 'local' : 'unsupported';
        return { root, source: source + (exportRoot === '/' ? '' : exportRoot), kind };
    });
}
function mountedAt(path) {
    if (process.platform === 'linux') {
        const mounts = linuxMounts(readFileSync('/proc/self/mountinfo', 'utf8'));
        const mount = mounts.filter(m => inside(path, m.root)).sort((a, b) => b.root.length - a.root.length)[0];
        if (!mount)
            throw new Error('E_RESOURCE_MOUNT：无法读取实际挂载来源');
        return mount.kind === 'local' ? null : mount;
    }
    if (process.platform === 'win32') {
        const raw = execFileSync('powershell.exe', ['-NoProfile', '-NonInteractive', '-Command',
            'Get-CimInstance Win32_LogicalDisk | Select-Object DeviceID,DriveType,ProviderName | ConvertTo-Json -Compress'], { encoding: 'utf8', windowsHide: true, timeout: 5000 });
        const data = JSON.parse(raw || '[]');
        const drives = (Array.isArray(data) ? data : [data]);
        if (path.startsWith('\\\\')) {
            const parts = path.slice(2).split('\\');
            return { root: '\\\\' + parts.slice(0, 2).join('\\') + '\\',
                source: '//' + parts.slice(0, 2).join('/').toLowerCase(), kind: 'smb' };
        }
        const disk = drives.find(d => path.toLowerCase().startsWith(d.DeviceID.toLowerCase() + '\\'));
        if (!disk)
            throw new Error('E_RESOURCE_MOUNT：无法核对盘符来源');
        if (disk.DriveType === 4) {
            if (!disk.ProviderName)
                throw new Error('E_RESOURCE_MOUNT：共享盘缺少来源');
            return { root: disk.DeviceID + '\\', source: disk.ProviderName.replace(/\\/g, '/').toLowerCase(), kind: 'smb' };
        }
        return null;
    }
    throw new Error('E_RESOURCE_MOUNT_UNSUPPORTED：当前平台尚无挂载来源采集器');
}
/** Resolve the real parent chain again before a rollback writes or removes anything. */
export function verifyRollbackPath(path, workspace) {
    if (!isAbsolute(path) || !workspace)
        throw new Error('E_ROLLBACK_BAD_PATH');
    const root = realpathSync.native(resolve(workspace));
    const actual = actualPath(path);
    if (!inside(resolve(path), resolve(workspace)) || !inside(actual, root)
        || samePath(actual, root))
        throw new Error('E_ROLLBACK_BAD_PATH');
}
/** Fixed read-only evidence protocol, bounded bytes and no arbitrary commands/URLs. */
export function readVerificationFile(path, workspace, includeText = false) {
    verifyRollbackPath(path, workspace);
    if (!existsSync(path))
        return { exists: false, sha256: null, bytes: 0 };
    const actual = realpathSync.native(path);
    const fd = openSync(path, 'r');
    try {
        const before = fstatSync(fd);
        if (!before.isFile() || before.size > 1024 * 1024)
            throw new Error('E_EVIDENCE_FILE_UNSUPPORTED');
        const observed = statSync(actual);
        if (before.dev !== observed.dev || before.ino !== observed.ino)
            throw new Error('E_RESOURCE_VERSION_CONFLICT');
        const buffer = Buffer.alloc(1024 * 1024 + 1);
        let length = 0, count;
        while (length < buffer.length && (count = readSync(fd, buffer, length, buffer.length - length, null)) > 0)
            length += count;
        if (length > 1024 * 1024)
            throw new Error('E_EVIDENCE_FILE_UNSUPPORTED');
        const bytes = buffer.subarray(0, length);
        const after = fstatSync(fd);
        verifyRollbackPath(path, workspace);
        const current = statSync(path);
        if (current.dev !== after.dev || current.ino !== after.ino
            || !samePath(actual, realpathSync.native(path)) || before.size !== after.size
            || before.mtimeMs !== after.mtimeMs || bytes.length !== after.size)
            throw new Error('E_RESOURCE_VERSION_CONFLICT');
        const result = {
            exists: true, sha256: createHash('sha256').update(bytes).digest('hex'), bytes: bytes.length,
        };
        if (includeText) {
            const text = bytes.toString('utf8');
            if (bytes.length <= 8192 && Buffer.from(text, 'utf8').equals(bytes) && !text.includes('\0'))
                result.text = text;
            else
                result.text_unavailable = true;
        }
        return result;
    }
    finally {
        closeSync(fd);
    }
}
/** One instance per Hub credential. Versions are retained separately for each conversation. */
export class ResourceIdentity {
    versions = new Map();
    prepare(path, workspace, session, mode, observeVersion = true) {
        const absolute = resolve(workspace, path);
        const actual = actualPath(absolute);
        const mount = mountedAt(absolute);
        if (!samePath(actual, absolute)) {
            const resolvedMount = mountedAt(actual);
            const sameExport = mount && resolvedMount && mount.kind === resolvedMount.kind
                && mount.source === resolvedMount.source
                && samePath(relative(mount.root, absolute), relative(resolvedMount.root, actual));
            if (!sameExport)
                throw new Error('E_RESOURCE_PATH_CHANGED：请使用解析后的真实文件路径');
        }
        const key = JSON.stringify([session, process.platform === 'win32' ? actual.toLowerCase() : actual]);
        const initial = observeVersion ? version(actual) : 'unobserved';
        const expected = this.versions.get(key) ?? initial;
        const evidence = { device_key: deviceKey(), resolved_path: absolute, mount };
        const check = () => {
            if (mode === 'write' && version(actual) !== expected)
                throw new Error('E_RESOURCE_VERSION_CONFLICT：文件已变化，请重新读取并生成修改');
            if (JSON.stringify(mountedAt(absolute)) !== JSON.stringify(evidence.mount) || !samePath(actualPath(absolute), actual))
                throw new Error('E_RESOURCE_MOUNT_CHANGED：挂载或目标已变化，请重新登记');
        };
        return { evidence, check, complete: () => {
                this.versions.set(key, version(actual));
            } };
    }
}
