# AgentGuard IDE 审批入口

此目录是独立的 VS Code Extension API 扩展，供兼容该 API 的 CodeArts IDE 加载。它不放入 `.codeartsdoer/plugin/`；后者仍加载 `extension/hooks/dist/` 的执行 Hook。JetBrains 或其他宿主需要另做适配，不能把此扩展宣称为已在所有 CodeArts 版本运行。

在扩展开发宿主中把本目录作为 extension development path 加载，或使用环境已有的 VSCE 工具打包 VSIX 后手动安装；项目不自动安装或发布。需要兼容 VS Code 1.85+ 的扩展宿主与内置 `fetch` 的 Node 运行时。本目录无需安装第三方运行依赖。

执行命令“AgentGuard: 配置 Hub 与审批凭证”，设置本地 Hub 地址。管理凭证和独立审批凭证仅保存到 IDE SecretStorage，不写入工作区、设置文件或 Webview，不传给 Agent Hook。Hook 只使用执行凭证和任务绑定密钥。

新 ask 会触发 IDE 原生模态确认，展示目标、任务、会话和原因；只有人点击批准/拒绝才提交可信管理请求。原生点击与 Web/CLI 复用同一授权状态机，晚到决策由服务器拒绝。没有任何可供 Agent 调用的“批准”命令。

侧边栏提供待审批计数、核对并审批、被拒清单/放行入口、会话权限摘要、配置连接及打开 Web。批量配置和历史回看留给 Web，快捷审批不依赖 Web 页面运行。命令高风险提醒可在 IDE 通知看到，完整记录在 Web 回看。

离线检查：`node extension/ide/test.cjs`。该测试验证原生 UI 调用边界、点击前不提交、点击后只提交一次、凭证不进入 Webview与动态内容转义；它使用 API 替身，不等于已在真实 CodeArts IDE 安装和验收。下一阶段须核对宿主兼容性、实际弹窗、侧边栏计数、原生/Web 并发审批及断线恢复。
