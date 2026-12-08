import { createHash } from 'node:crypto';
import { readFileSync, readdirSync, writeFileSync } from 'node:fs';

const dist = new URL('../dist/', import.meta.url);
const { version } = JSON.parse(readFileSync(new URL('../package.json', import.meta.url), 'utf8'));
const hash = createHash('sha256');
for (const name of readdirSync(dist).filter(name => name.endsWith('.js')).sort()) {
  hash.update(name + '\0').update(readFileSync(new URL(name, dist))).update('\0');
}
const distSha256 = hash.digest('hex');
const build = `${version}+${distSha256.slice(0, 12)}`;
writeFileSync(new URL('build-info.json', dist), JSON.stringify({ version, build, distSha256 }, null, 2) + '\n');
console.log(`AgentGuard build ${build}`);
