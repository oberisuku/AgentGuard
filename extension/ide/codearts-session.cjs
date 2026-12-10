'use strict';
const { createHash } = require('node:crypto');
const path = require('node:path');

function workspaceKey(value) {
  const normalized = path.normalize(value);
  return process.platform === 'win32' ? normalized.toLowerCase() : normalized;
}

function codeArtsSessionReader(vscode, context) {
  const storage = context.globalStorageUri?.fsPath;
  if (!storage || !/codearts/i.test(vscode.env.appName ?? '')) return () => undefined;
  let DatabaseSync;
  try { ({ DatabaseSync } = require('node:sqlite')); }
  catch { return () => undefined; }

  const stateFile = path.join(path.dirname(storage), 'state.vscdb');
  return () => {
    const document = vscode.window.activeTextEditor?.document;
    const folder = (document && vscode.workspace.getWorkspaceFolder(document.uri))
      ?? vscode.workspace.workspaceFolders?.[0];
    if (!folder) return undefined;
    const key = workspaceKey(folder.uri.fsPath);
    let db;
    try {
      // CodeArts saves the viewed chat in its per-workspace extension state.
      db = new DatabaseSync(stateFile, { readOnly: true });
      const row = db.prepare('SELECT value FROM ItemTable WHERE key = ?').get('huaweicloud.codearts-snap');
      if (!row) return undefined;
      const state = JSON.parse(typeof row.value === 'string' ? row.value : Buffer.from(row.value).toString('utf8'));
      const current = Object.entries(state.LATEST_SESSION_ID ?? {}).find(([folderPath]) => workspaceKey(folderPath) === key)?.[1];
      const claw = Object.entries(state.CLAW_LATEST_SESSION_ID ?? {}).find(([folderPath]) => workspaceKey(folderPath) === key)?.[1];
      const active = state['hc-ot-plugin-sessionid-key'];
      const sessionId = active && (active === current || active === claw) ? active : current ?? claw;
      if (sessionId === '') return null;
      return typeof sessionId === 'string'
        ? createHash('sha256').update(sessionId).digest('hex').slice(0, 24)
        : undefined;
    } catch {
      return undefined;
    } finally {
      db?.close();
    }
  };
}

module.exports = { codeArtsSessionReader };
