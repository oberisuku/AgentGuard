# AgentGuard 运行、演示与交付验收

适用于当前分支的 Hub、CodeArts Hook、IDE 侧栏和 DSH 插件。任务逐项状态见 [任务卡核对](TASK_ACCEPTANCE.md)，变更见 [DEVELOPMENT](DEVELOPMENT.md)。本手册使用独立数据，不覆盖现有服务或用户工作区。

## 1. 环境与启动

- Python 3.11；Node.js 22 或更高版本；Windows 使用 PowerShell。服务端支持 Python 3.10 及以上。
- 首次安装：`./tools/Start-Hub.ps1 -Install -CheckOnly`。该操作创建 `server/.venv` 并安装服务端及开发依赖。
- 安装 Hook 依赖：`npm.cmd ci --prefix extension/hooks`。随后运行 `./tools/Start-Hub.ps1 -BuildHooks -CheckOnly`。构建 ID 在 `extension/hooks/dist/build-info.json`。
- 启动本机空间模式：`./tools/Start-Hub.ps1`。默认监听 `127.0.0.1:8080`，数据存入 `server/data/local`，启动一次且仅使用一个 worker。
- 验证 split 兼容模式：`./tools/Start-Hub.ps1 -Mode split -Port 8081 -DataRoot ./server/data/split-acceptance`。两种模式使用不同端口和目录，不同时访问同一运行库。

启动脚本优先使用当前进程已配置的凭证；缺少凭证时为本机生成随机值，仅显示在当前终端，不写入仓库。请勿把含凭证的终端记录加入演示录像或提交。空间模式的 bootstrap 凭证用于创建空间，不能用于日常网页登录；网页登录使用创建空间返回的 `tokens.web`，插件使用同成员的 `tokens.exec`。

创建本机私人空间示例：

```powershell
$bootstrapCredential = Read-Host '输入启动终端中的 bootstrap 令牌'
$spaceResult = Invoke-RestMethod -Uri 'http://127.0.0.1:8080/space/bootstrap' -Method Post `
  -Headers @{ 'X-AgentGuard-Token' = $bootstrapCredential } -ContentType 'application/json' `
  -Body '{"name":"My workspace","kind":"private","manager_name":"Owner"}'
# 在本机查看 $spaceResult.tokens.web / $spaceResult.tokens.exec，分别配置网页和执行端。
```

打开 `/ui/`，完成工作区确认。CodeArts Hook 构建后按现有安装流程加载，并彻底重启 IDE；侧栏代码位于 `extension/ide`，本手册不自动重装 VSIX。DSH 按其 [README](../extension-dsh/README.md) 安装并重启。

## 2. 一键验证与证据

```powershell
node tools/verify-release.mjs --full --repeat
```

该命令构建 Hook，执行 12 项 Hook 回归、IDE/网页替身、提醒频率/隔离与导出脱敏检查，运行一次 Demo 自动导出，执行 DSH 回归及命令一致性矩阵，重复两轮 DSH 生命周期、CodeArts/DSH 真实适配器回环联调和空间资源版本联调，再执行组织空间 API 演练和服务端全量 pytest。所有需要 Hub 的检查均启动专用本机服务，不连接默认 8080 上的现有服务，不调用云模型。Windows 退出时清理所启动的进程树和临时目录。

结果写入 `server/data/acceptance/<运行编号>/manifest.json`，包含执行时间、commit、代码树 SHA-256、Hook 构建哈希、检查结果及未完成的人工验收项。代码树包括已跟踪及未忽略的新代码/测试/工具，排除本机配置、运行数据、`output/` 和说明文档。没有 commit 的修改也以实际文件内容参与哈希。该记录证明所列自动检查；人工 IDE、ECS 和真实共享盘验收另行记录，`delivery_ready` 不由自动测试设置为通过。

快速回归：省略 `--full`，服务端只运行 MCP、部署边界、T22-1 与命令提醒专项。`--repeat` 控制双端联调运行两轮。失败返回非零退出码，已完成的结果仍保留在 manifest；按失败检查对应的单项命令定位。

## 3. 可视化演示

```powershell
node tools/demo.mjs
```

先构建 Hook。脚本启动独立 loopback Hub，使用真实适配器和临时样本文件，自动生成许可、审批、租约竞争、文件回滚、补证和语义规则告警记录。出现 `DEMO_READY` 后，使用终端中的临时管理令牌登录所示 `/ui/`。这些凭证仅用于本次演示服务。

| 展示位置 | 观察内容 |
| --- | --- |
| 操作账本 | 已许可、待审批、失败回执与实际执行结果的区别。 |
| 审批历史/被拒清单 | 批准记录、一次授权、重复处理保护和明确禁止样本。 |
| 回滚历史 | 已有文件内容恢复、新建文件恢复为不存在、摘要冲突时保留原文件。 |
| 任务规划 | 实际源文件补证、成果版本变化使旧人工决定失效。 |
| 完整性/告警 | 正常会话对照 `demo-tamper-*` 隔离样本的不一致结果，无云模型时的规则降级。 |

进入 `DEMO_READY` 前自动导出一次审计摘要；按 Ctrl+C 正常退出前再次导出，随后关闭独立 Hub 并清理临时运行库。终端以 `DEMO_AUDIT_EXPORTED` 显示持久化目录，默认是 `server/data/demo-exports/demo-<时间>-<随机编号>/`，退出后仍保留且由 Git 忽略。两次导出分别保存，不覆盖旧文件。

只生成演示数据与审计包、不等待界面操作：

```powershell
node tools/demo.mjs --export-only
# 可指定导出父目录，默认不写 output/。
node tools/demo.mjs --export-only --export-dir ./server/data/my-demo-exports
```

每包包含 `audit.json`（会话、任务、事件、裁决与脱敏依据）和 `manifest.json`（记录数、会话数、审计文件 SHA-256）。不导出数据库、payload、文件正文或命令参数；清除本次临时令牌、工作区绝对根路径及常见凭证模式。只读取本次隔离 loopback Hub 的指定演示会话，拒绝重定向、非本机会话来源和超出每会话 10000 条的导出；失败返回非零，不写成功清单。运行 `node tools/audit-export.test.mjs` 可复核脱敏、校验和及异常边界。

演示适配器由脚本驱动，不能代替真实 CodeArts/DSH 界面验收。不要对生产数据库直接改值制造篡改，篡改检测的对照运行使用隔离样本库。

## 4. 受信操作员 MCP

普通 Agent 的 stdio MCP 默认只读，不注册批准/拒绝工具。设置 `AGENTGUARD_MCP_HUB_URL` 和 `AGENTGUARD_MCP_TOKEN` 后，审计、快照、报告和 `list_pending` 都通过 Hub 认证和成员作用域读取；未配置时保留原本机只读审计方式。

管理员需要审批时，在**独立受信操作员客户端**的进程环境中配置：

| 环境变量 | 含义 |
| --- | --- |
| `AGENTGUARD_MCP_HUB_URL` | Hub origin；远程必须 HTTPS，不带路径、账号或查询参数。 |
| `AGENTGUARD_MCP_TOKEN` | 查询凭证，空间模式使用本人凭证。 |
| `AGENTGUARD_MCP_ALLOW_APPROVALS=1` | 显式注册 `approve` 和 `deny`。 |
| `AGENTGUARD_MCP_ADMIN_TOKEN` | 有审批权限的独立管理/网页凭证。 |
| `AGENTGUARD_MCP_MEMBER_ID` | 组织管理员代审时指定成员；服务端仍验证可管理范围。 |

运行 `server/.venv/Scripts/python.exe -m app.mcp_server`（工作目录为 `server` 时使用 `.venv/Scripts/python.exe`）。不要将管理凭证或启用写权的 MCP 配置交给执行 Agent。工具只处理已有审批，复用 Web/CLI 状态机；先处理者生效，重复返回已处理。Hub URL 不跟随重定向，令牌不会进入工具参数和返回值。

## 5. ECS 与组织空间验收

ECS 的空间模式入口为 `app.spaces:app`，单 worker、单实例；SQLite 和协调锁文件放本机持久盘，禁止以共享 SQLite 加多个 Hub 进程实现负载均衡。`/health` 返回进程 ID 标识、SQLite/内存状态类型和部署边界；第二进程访问同一库或显式多 worker 配置会启动失败。客户端可携带 `/health` 的 `instance_id` 作为 `X-AgentGuard-Instance`，落到其他实例返回 `409 E_SESSION_NOT_LOCAL`，重新发现并补绑后再请求。

生产组织空间 API 演练使用以下脚本，默认不配置地址时启动隔离本机 Hub：

```powershell
node tools/space-acceptance.mjs
# 部署者在私有终端设置以下环境变量后，才执行线上演练。
$env:AGENTGUARD_ACCEPTANCE_URL = 'https://agentguard.gsr1.cn'
$env:AGENTGUARD_ACCEPTANCE_BOOTSTRAP_TOKEN = Read-Host '输入部署者提供的 bootstrap 凭证'
node tools/space-acceptance.mjs --create-test-space
```

线上模式会创建专用测试组织、两个成员和一个独立私人空间，保留审计；不会更改已有组织策略。脚本覆盖成员越权、管理员代审、本人审批受组策略限制、重复审批、执行凭证停用及现存连接关闭。它验证 API 行为，实际宿主共享盘操作按下一节执行。未经部署者提供凭证不能运行线上模式；不能使用普通成员令牌替代 bootstrap。

## 6. 真实宿主收尾清单

使用同一份构建，记录 manifest 代码哈希、Hook 构建 ID、IDE/DSH 版本、环境、操作者、时间、会话及脱敏审计编号。

| 卡 | 操作与通过条件 |
| --- | --- |
| M01 | 两端分别读取、写入并批准/拒绝；同 Hub 双端普通读写；停止并重启测试 Hub 后自动补绑；普通顺序和并行任务完成。 |
| M02 | 两端挂载同一实际共享存储并核实来源；一方持写锁时另一方被阻止，释放/TTL 后只执行一次；Windows 等价路径争用同一锁，独立工作区副本互不误锁。 |
| M03 | split 环境下执行令牌上报/许可成功，创建任务、确认审批均 403；管理端可以审批，不能伪造其他审批主体。 |
| M08 | Hub 后启动补绑；重复回调不重复审计；reminder 不被误拦；DSH 批准/拒绝闭环；CodeArts 重启后工具映射无 `E_OPERATION_REQUIRED`。 |
| T22-1 | CodeArts 和 DSH 各新建文件，再连续编辑；从 Web 明确确认回滚后文件不存在；先手动改动样本，回滚必须冲突且保留；重复请求不再次执行。 |
| T24-1 | 部署者运行组织 API 脚本，再在真实 CodeArts/DSH 用不同成员各自登录，核对本人数据、管理员代审、凭证停用和跨空间不可见。 |

T22-2 按用户确认暂缓，取得宿主 Checkpoint 读取/导出接口后接续。参考[华为云检查点文档](https://support.huaweicloud.com/usermanual-codeartsagent/codeartsagent_ug_0040.html)，不得直接用宿主的整会话回退按钮代替 AgentGuard 的文件级确认、摘要冲突与租约约束。

## 7. 升级、回滚与冻结

升级先停旧测试进程，在独立数据目录和端口校验新版；生产替换由部署者在维护窗口操作。备份数据库时使用 SQLite backup API，或停服务后一起备份数据库和 WAL 文件；不要仅复制正在写入的主文件。回滚恢复原代码/环境和配套备份，再核对 `/health`、未认证请求 401 与成员隔离。未完成 schema 兼容验证时，不让旧代码直接写新版库。

当前 Hook/IDE/DSH 版本从各自 `build-info.json`/`package.json` 读取，最终验证 manifest 保存其 Hook 哈希。M09 的 commit/tag 在全部必需验收达成并获明确提交授权后生成；排除 `output/`、凭证、数据库与运行配置。真实宿主证据必须绑定相同代码/构建版本，不能拿旧版本截图替代。
