/**
 * B09：CodeArts 快捷入口（降级载体实现）。
 *
 * 背景（对应 tasks.md §0.6 / D1 结论）：CodeArts 当前以 OpenCode Hook 形态加载，
 * 载体未提供 `contributes.views` / 命令面板 / 状态栏注册 API，**无法注册原生侧边栏或命令面板**。
 * 故按 D1 选项C 的降级形态实现：
 *  - `openWebConsole`：用系统默认浏览器打开本地 Web 控制台（真正的“打开 Web 入口”）；
 *  - `collectQuickSummary`：尽力拉取待审批/被拒摘要，供输出面板/通知展示。
 * 真正的 Webview 侧边栏需将插件改造为标准 CodeArts/VSCode 扩展，属后续增强（成本高）。
 */
import { spawn } from 'node:child_process';

/**
 * 用系统默认浏览器打开 URL（跨平台、detached、不阻塞）。
 * 返回是否已发起（不代表浏览器一定打开成功）。
 */
export function openWebConsole(url: string): boolean {
  try {
    const platform = process.platform;
    if (platform === 'win32') {
      // Windows：cmd /c start "" <url>，第一个空串作为窗口标题占位，避免把 URL 当成标题。
      spawn('cmd', ['/c', 'start', '', url], { detached: true, stdio: 'ignore' }).unref();
    } else if (platform === 'darwin') {
      spawn('open', [url], { detached: true, stdio: 'ignore' }).unref();
    } else {
      spawn('xdg-open', [url], { detached: true, stdio: 'ignore' }).unref();
    }
    return true;
  } catch {
    return false;
  }
}

/** 快捷摘要所需的最小依赖（由 index.ts 注入，便于单测替换）。 */
export interface QuickSummaryDeps {
  health: () => Promise<boolean>;
  countPendingApprovals: () => Promise<number>;
  countDenied: () => Promise<number>;
}

/**
 * 尽力汇总当前快捷信息：任一项失败则以“-”占位，绝不抛出，保证不打断 Agent 主流程。
 */
export async function collectQuickSummary(deps: QuickSummaryDeps): Promise<string> {
  const [health, pending, denied] = await Promise.all([
    deps.health().catch(() => false),
    deps.countPendingApprovals().catch(() => -1),
    deps.countDenied().catch(() => -1),
  ]);
  if (!health) {
    return 'Hub 暂时无法连接，请检查服务是否已启动。';
  }
  const pendingText = pending >= 0 ? String(pending) : '-';
  const deniedText = denied >= 0 ? String(denied) : '-';
  return `待审批 ${pendingText} 项  ·  待处理的拒绝记录 ${deniedText} 项`;
}