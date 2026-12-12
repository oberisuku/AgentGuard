import { createHash } from 'node:crypto';
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join } from 'node:path';

export interface SpaceProfile {
  origin: string;
  token: string;
  spaceId: string;
  memberId: string;
}

export const profilePath = process.env.AGENTGUARD_CODEARTS_PROFILE
  || join(homedir(), '.agentguard', 'codearts-space.json');

export function readSpaceProfile(): SpaceProfile | null {
  try {
    const profile = JSON.parse(readFileSync(profilePath, 'utf8')) as SpaceProfile;
    const url = new URL(profile.origin);
    const local = url.protocol === 'http:' && ['localhost', '127.0.0.1', '[::1]'].includes(url.hostname);
    if ((url.protocol !== 'https:' && !local) || url.origin !== profile.origin
        || !/^[a-f0-9]{32}$/.test(profile.spaceId) || !/^[a-f0-9]{32}$/.test(profile.memberId)
        || typeof profile.token !== 'string' || !profile.token) {
      throw new Error('AgentGuard 空间配置无效');
    }
    return profile;
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') return null;
    throw error;
  }
}

export function ownsChat(profile: SpaceProfile, nativeId: unknown, create = false): boolean {
  if (typeof nativeId !== 'string' || !nativeId) return false;
  const directory = join(dirname(profilePath), 'codearts-chats');
  const path = join(directory, createHash('sha256').update(nativeId).digest('hex'));
  const owner = profile.spaceId + ':' + profile.memberId;
  if (create) {
    mkdirSync(directory, { recursive: true, mode: 0o700 });
    try {
      writeFileSync(path, owner, { flag: 'wx', mode: 0o600 });
      return true;
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== 'EEXIST') throw error;
    }
  }
  try {
    return readFileSync(path, 'utf8') === owner;
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') return false;
    throw error;
  }
}
