import { createHash } from 'node:crypto';

const registryKey = Symbol.for('agentguard.codearts.file-permits.v1');
export interface FileLease {
  valid(): boolean;
  release(): Promise<void>;
  complete(): void;
}
type Entry = { digest: string; result: Promise<FileLease> };
const processRegistry = globalThis as typeof globalThis & { [registryKey]?: Map<string, Entry> };
const requests = processRegistry[registryKey] ??= new Map();
const keepSettledMs = 30_000;

interface ToolInput {
  callID?: unknown;
  sessionID?: unknown;
}

function keyOf(scope: string, input: ToolInput, tool: string): string | undefined {
  if (typeof input.callID !== 'string' || !input.callID.trim()
      || typeof input.sessionID !== 'string' || !input.sessionID.trim()) return;
  return JSON.stringify([scope, input.sessionID, input.callID, tool]);
}

/** Share one decision between copies of this hook for an identical host file-tool call. */
export function authorizeFileCall(scope: string, input: ToolInput, tool: string,
                                  args: unknown, authorize: () => Promise<FileLease>): Promise<FileLease> {
  const key = keyOf(scope, input, tool);
  if (!key) return authorize();
  let digest: string;
  try {
    digest = createHash('sha256').update(JSON.stringify(args)).digest('hex');
  } catch {
    return authorize();
  }
  const active = requests.get(key);
  if (active) {
    if (active.digest === digest) return active.result;
    return Promise.reject(new Error('AgentGuard 同一工具调用的参数已变化，请重新发起操作'));
  }

  const entry = { digest, result: Promise.resolve().then(authorize) };
  requests.set(key, entry);
  const scheduleCleanup = () => setTimeout(() => {
    if (requests.get(key) === entry) requests.delete(key);
  }, keepSettledMs).unref();
  void entry.result.then(lease => {
    // Retain deduplication while the host operation owns the lease, even for a long-running tool.
    const prune = () => {
      if (requests.get(key) !== entry) return;
      if (!lease.valid()) requests.delete(key);
      else setTimeout(prune, keepSettledMs).unref();
    };
    setTimeout(prune, keepSettledMs).unref();
  }, scheduleCleanup);
  return entry.result;
}

export function finishFileCall(scope: string, input: ToolInput, tool: string): void {
  const key = keyOf(scope, input, tool);
  if (key) requests.delete(key);
}
