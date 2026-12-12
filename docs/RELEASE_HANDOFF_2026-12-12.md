# AgentGuard 空间模式交付与验收 · 2026-12-12

本轮安全加固清单 A1–F2 已收口。ECS 已切换到空间模式，私人空间首次工作区登记和读取已验证。C3 在 CodeArts IDE 与 ECS 间通过复验，D8 在隔离 ECS Hub 与 Windows 编译版 CodeArts Hook 之间通过 WSS 验收。

| 验收项 | 结果与证据范围 |
| --- | --- |
| A1–A3 / B1 | 已核对空数据、仅摘要和可重放三种完整性等级。CodeArts 和 DSH 配置不同时，网页提示双端策略不一致。真实会话 7 条消息间有 6 条工具记录，序号缺口为 0。 |
| B2 | 对 ECS 发送三条旧格式接口样本，均未被误报熔断。证据来自合成旧客户端请求。 |
| C1–C5 | 核对了批准后成功、拒绝后未执行、宿主失败和缺回执时未知。网页记录审批来源与重试次数，接口回归核对观测与执行指向不同目标时返回 `mismatch`。C3 真机复验中，许可为 `allow`，执行为 `fail`，许可、观测、结果审计分别为 30、31、32。 |
| D1–D7 | 已验证写前快照、跨机写回、仅查看时文件不变、勾选范围、冲突拒写、重复请求幂等和管理凭证的整会话二次确认。恢复后的文件 SHA-256 与操作前一致。 |
| D8 | ECS 隔离 Hub 的异常指令收到 `E_ROLLBACK_DIGEST_MISMATCH`，样本 SHA-256 和修改时间保持一致。测试通过后撤除临时入口并复查正式服务健康。 |
| E1–E5 | 已验证华为云在线判定、降级来源标注、告警前后的许可对照和已阅、忽略、关联操作留痕。 |
| F1–F2 | 已核对 CodeArts 与 DSH 的三段账本和两端正文声明。 |
| 空间模式 | 本机覆盖成员凭证隔离、组织内管理权限、停用执行令牌后断开连接、IDE 换空间及工作区复用。ECS 真机覆盖私人空间登记、确认及 CodeArts 读取、写入审批与失败回执。 |

跨机写回范围为原先存在且成功采集快照的普通 UTF-8 文本文件。原先不存在文件的端到端删除、CodeArts Checkpoint 接入，以及新版组织空间在生产环境中的跨成员演练仍属后续范围。

## 三端对接

- **Hub 与 Web**。生产空间模式入口为 `app.spaces:app`。空间登记库通过 `AGENTGUARD_SPACES_DIR` 指定，每个成员使用独立 SQLite 数据库和 Hub 运行状态。初始化使用单独的 `AGENTGUARD_BOOTSTRAP_TOKEN`，成员执行令牌和网页令牌分别发放。启动后从本机验证 `/health`，并核对未认证的 `/space` 返回 HTTP 401。
- **CodeArts**。执行 Hook 构建经验证为 `0.1.0+442cb136749a`，侧栏为 `0.3.0`。完全退出 IDE，更新工作区的 Hook 后重开。侧栏「切换空间」需要同空间、同成员的一对令牌。发送新会话的第一条消息触发登记，网页确认工作区后默认读取放行、写入需审批。C3 的终态可能早于审批，Hook 从许可申请时开始关联调用，待放行后上报已收到的失败结果。
- **DSH**。插件版本 `0.4.0`。空间模式设置 `workspaceRegistration: true`，或者启动时设 `AGENTGUARD_DSH_MODE=spaces`，传入执行令牌。成功写入时上传实际写后摘要，Hub 用它和写前快照建立候选。组织设置关闭正文时，两端遵循 Hub 的正文策略。
- **回滚与告警**。账本带会话标题、操作时间、审批出处和回滚入口。回滚计划从选定版本起检查后续写入是否连续，写回交由原宿主校验当前摘要。告警上的关联操作用于导航和留痕，执行回滚仍走回滚入口。

## 部署与交接

旧 Hub 的配置和数据库留在原位，新空间从独立目录起步。升级时先校验发布包，在独立回环端口以服务账户启动新版并检查接口，再通过 systemd 的独立 drop-in 切换入口。服务保持单 worker。出现启动问题时，移走本次 drop-in，重新加载 systemd 并启动原服务。生产和测试使用各自的凭证及数据库。

重复验证可从 `server/` 运行 `python -m pytest tests -q`，构建 CodeArts Hook 后运行 `node server/tests/codearts_security_e2e.mjs` 和 `node extension/ide/test.cjs`。DSH 脚本参见 [DSH README](../extension-dsh/README.md)。D8 的隔离测试程序位于 `server/tests/d8_probe_hub.py`、`server/tests/d8_probe_ecs.sh` 与 `extension/hooks/test/d8_probe.mjs`。ECS 辅助脚本接收 `AGENTGUARD_D8_SITE`（专用站点主机名）和 `AGENTGUARD_D8_RELEASE`（所用服务端目录）。测试前为隔离 Hub 生成专用令牌，测试结束后以相同站点参数执行辅助脚本的 `stop`。

原始终端输出、凭证、线上地址、数据库和本机发布包保存在各自环境。详细过程记录沿用本地 `docs/handoff/`。
