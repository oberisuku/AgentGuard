# AgentGuard IDE 审批入口

此扩展在兼容 VS Code Extension API 1.85+ 的 CodeArts IDE 中添加 AgentGuard 活动栏。CodeArts 执行 Hook 仍通过项目原有的 `.codeartsdoer/plugin/` 加载。运行演示时，Hub、执行 Hook 和活动栏扩展需要使用同一版代码。

## 安装与连接

可以用扩展开发宿主打开本目录，或在本目录执行 `npx @vscode/vsce package` 后，通过 IDE 的「从 VSIX 安装」加载生成包。构建执行 Hook 使用 `npm --prefix extension/hooks run build`。

在 IDE 执行「AgentGuard: 配置 Hub 与管理凭证」。管理凭证保存在 IDE SecretStorage，并绑定到填写的 Hub 地址。分离凭证模式下，Hook 使用执行凭证，侧边栏和 Web 使用管理凭证。

## 侧边栏与 Web

- 新申请自动打开原生确认框。点击「批准一次」或「拒绝」后，侧边栏通过 Hub 的审批状态机提交，等待中的 Hook 读取结果并重试该操作。
- 被拒记录可核对实际目标、放行一次或忽略。放行后需重试原操作，一次性放行在 120 秒内有效。
- 先选绑定会话，再拖动审核严格度滑杆或选择自定义预设。新版本 Hook 绑定的会话默认适中。「关闭」停止该会话的操作审核和审计记录，切换档位的管理操作仍有留痕。
- 「打开 Web 配置」进入 `/ui/#/review-presets`，可编辑工具名单、命令特征名单及自定义预设。权限台、历史、批量调整和更多放行范围由 Web 提供。

切换聊天不会撤销原聊天的会话授权。Agent 进程更换后首次绑定时，Hub 在处理下一次许可前使旧会话授权和待消费的会话审批失效。正常退出能否即时收权取决于宿主是否送达进程结束事件。最严档只允许可识别的文件读取，Shell 命令的只读属性无法仅凭风险特征保证。会话档位由 Hub 裁决，离线继续使用 Hook 的本地兜底。

运行 `node extension/ide/test.cjs` 可验证原生对话框、点击后的请求、真实目标复查、档位选择与凭证隔离。CodeArts 真机验收需另外检查扩展加载、宿主会话标识和结束事件。
