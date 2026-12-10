# AgentGuard 统一开发文档

> 本文件是**全体成员共同维护的唯一开发文档**，取代原 `docs/briefs/*.md` 个人简报机制。
>
> 规则（2026-12-08 起）：
> 1. **开头是基准**：描述项目当前完成情况与各功能架构。基准由 codearts 在 2026-12-08 写定，**以后不再修改**。
> 2. **基准之后是更新日志**：每次提交仓库都必须追加一条，包含提交时间、提交人员、修改文件列表、修改/增加的功能。
> 3. **只能增加内容**：提交后不得删改基准或历史日志；需要更正时追加新日志说明，不覆盖旧记录。
> 4. 原个人简报 `docs/briefs/*.md` 仅作历史存档，不再更新；新成员直接读本文件。

---

# 第一部分 · 基准（2026-12-08 写定，不再修改）

## 1. 项目一句话

**AgentGuard**：给 AI Agent 加一层“上下文完整性保护 + 篡改熔断 + 任务级动态授权 + 操作溯源”的安全监护系统。参赛：华为 ICT 创新赛。

## 2. 当前完成情况（截至 2026-12-08）

### 2.1 总体判断

- **首轮修复（R-1）已完成并经 codex 收尾复核**：基础真机流程可演示；
- **不是全部 finding 关闭**：20 条中 7 条完全修复 + 1 条按范围接受，12 条部分修复；
- **H 项真机**：H-1/H-2/H-4/H-8 部分通过；H-3/H-5/H-6/H-7/H-9 未整项；
- 当前构建：CodeArts `0.1.0+7a718e7f2072`（dist SHA-256 与 `.codeartsdoer/plugin` 一致）；DSH 声明 `0.1.0`。

### 2.2 已通过的真机能力

- CodeArts 加载、握手、绑定、普通读写；
- CodeArts 人工拒绝 + 批准一次（独立 CLI，非 stdin）；
- DSH 握手、绑定、普通读写、非空 `/verify`；
- **同一 Hub 双端普通读写与审计**；
- **停机重连、会话复用原绑定**；
- **普通顺序与双端并行负载**。

### 2.3 未完成（不能宣称）

- 跨 Agent **同一文件写互斥**（CodeArts 文件 Hook 未接租约，F-012 未收口）；
- `split` 凭证隔离真机（当前 `single`）；
- DSH 消息序号一致性（6 条 `E_SEQ_GAP` 告警）；
- 宿主审批闭环（D-2 未决；DSH 默认仍 stdin）；
- 主动暂停/恢复（D-5 已决本期不做）；
- `/verify` 鉴权（F-006 部分修复）；
- CodeArts `reminder` 角色采集、重复结果回调收口。

### 2.4 自动化与证据

- 服务端全量：**138 passed**（最近本机 74.27s；codex 记录 69.09s）；
- CodeArts：`tsc --noEmit` 0；`tool_call_once`、`path_matrix`、`message_dedup`、`runtime_config` 全 PASS；
- DSH：6 个源文件 + e2e 脚本语法通过；e2e 隔离 Hub 两次退出 0；
- `git diff --check` 退出 0；
- 真机证据：`server/data/host-validation-20261208/EVIDENCE.md`（本机目录，不随仓库分发）。

## 3. 功能架构

### 3.1 组件与数据流

```text
CodeArts 宿主 ── extension/hooks（Hook 插件，加载于 .codeartsdoer/plugin）──┐
DSH 宿主 ────── extension-dsh（Cordis 插件）──────────────────────────────┤
codex 等 ────── collectors（进程旁路 /events）───────────────────────────┘
                                                                          │ WebSocket / REST
                                                                          ▼
                              Hub（FastAPI: main.py / hub.py）
                                 ├─ L1 结构校验 → L2 哈希链 → L4 行为 → L5 任务权限
                                 ├─ SQLite：events / audit_log / session_heads / tasks /
                                 │          task_permissions / task_authorizations /
                                 │          session_bindings / instructions / admin_audit
                                 └─ REST：/tasks /permissions /bind /authorize /confirm
                                          /control /audit /snapshots /verify /rollback /agents
```

### 3.2 模块职责

| 模块 | 职责 |
|---|---|
| `server/app/main.py` | FastAPI 入口：事件接收、处理、审计、`/verify`、回滚、管理端点、`/agents` |
| `server/app/hub.py` | WebSocket `/ws/agent`：hello、事件、许可、租约、指令、回执；连接诊断 |
| `server/app/pathutil.py` | 统一路径身份：OS/工作区上下文、盘符/大小写/根边界、规则模式 |
| `server/app/permission.py` | 裁决：授权、规则、越界、只读写 ask、未绑定 deny |
| `server/app/audit.py` | SQLite 存储、单事务写入、完整性头、管理审计、指令/租约账本 |
| `server/app/integrity.py` | 重启核对、篡改单调、`/verify` 版本化 |
| `server/app/auth.py` | 单/双钥匙、admin/exec/reader 角色 |
| `server/app/lease.py` | 租约：资源身份、lease_id、request_id、TTL、按编号释放 |
| `server/app/control.py` | 指令下发：能力门控、状态机、ACK、超时 |
| `server/app/tx.py` | 每会话锁、一致性读视图 |
| `server/app/collectors/process_sidecar.py` | 进程旁路采集：跨线程投递、队列满审计、停止排空 |
| `server/app/operator_cli.py` | 本地管理 CLI：建工作区、看连接、批准一次/拒绝、清理占位绑定 |
| `extension/hooks` | CodeArts Hook：许可、观测、消息去重、运行配置、构建信息 |
| `extension-dsh` | DSH 插件：事件、许可、租约、指令回执、可配置命令名单 |
| `extension/rules/agentguard.yaml` | 行为规则样例 |

### 3.3 关键机制

- **任务级授权**：任务 = 目标 + 工作目录 + 权限规则；会话绑定任务后，文件操作按“操作类型 + 路径身份 + 规则/授权”裁决。
- **失败策略**：默认 fail-closed；未绑定一律拒绝；D-1 为“首次拒绝并提示，再次运行放行并提示离开监管”（与实现对齐仍需第二轮）。
- **确认**：ask → 创建一次性授权 → 用户用 CLI `approve-once`/`reject` → 重放；一次性授权在许可事务内消耗。
- **完整性**：Merkle 根 + `session_heads`（head_stage/head_version/message_seq/algo_version）+ 审计根；重启先核对，篡改状态单调。
- **指令**：accepted → sent → executed/failed/timeout；只有 hello 声明 `capabilities.control=true` 才发送；CodeArts 如实声明 false。
- **租约**：服务端与 DSH 已接编号/请求配对；CodeArts 文件 Hook 尚未自动申请租约。
- **脱敏**：读取端点默认脱敏；本地 MCP 读取共用同一脱敏函数。

### 3.4 运行与集成

- Hub：`server/.venv` + `uvicorn app.main:app --host 127.0.0.1 --port 8080`；
- CodeArts：构建 `extension/hooks` → 同步到项目 `.codeartsdoer/plugin/` → **重启 IDE**（不支持热加载）；
- 运行配置：项目根 `.agentguard.json`（workspaceRoot/taskId/hubUrl）或环境变量；
- DSH：`link:` 安装 `extension-dsh` → 改配置/代码后**重启 DSH**；
- 数据库：真机使用独立 SQLite，避免与演示/单测共用。

### 3.5 能力边界（答辩必须如实）

- 不宣称“跨 Agent 写锁已交付”（CodeArts 未接租约）；
- 不宣称“无损暂停”（D-5 本期不做）；
- 不宣称“命令内容级/系统调用级拦截”（只工具名级、默认关闭、可配置）；
- 不宣称“完整防篡改”（无外部独立可信根，只能发现单边篡改）；
- 不宣称“宿主审批闭环”（D-2 未决，当前用 CLI；DSH 默认 stdin）；
- 解释器内删除、bash 重定向等已知逃逸不在当前能力范围。

## 4. R-2 待办（基准记录，后续由更新日志标记进展）

| 阶段 | 任务 | 依赖 | 验收 |
|---|---|---|---|
| G1 一致性/自愈 | DSH 序号语义；B-19 首次绑定失败自动补绑；reminder/重复结果回调 | 无 | 无 `E_SEQ_GAP`；断线自愈；回调不重复 |
| G2 跨 Agent 互斥 | CodeArts 文件 Hook 接租约；同 Hub 同文件写互斥 + TTL | G1 | 一方持锁另一方等待；释放后只执行一次 |
| G3 身份/安全 | split 真机；WS 会话身份；`/verify` 鉴权与单快照读；auto freeze 门控；F-015/F-016 | G1/G2 | exec 403；跨会话 403；未授权 verify 401 |
| G4 审批/文档 | DSH 宿主审批（D-2 后）；H-5 两阶段对齐；F-020 文档收口；demo runbook | D-2/D-1 | 无 TTY 两阶段语义；文档版本一致 |

里程碑：M1 单端基础、M2 同 Hub 普通读写、M3 重连、M4 普通并行已过；M5 跨 Agent 互斥、M6 split、M7 序号一致、M8 宿主审批未过。

## 5. 关键文件索引

- 路线图/阶段表：`docs/handoff/ROADMAP.md`
- 阻塞清单：`docs/handoff/BLOCKERS_AND_ARCHITECTURE.md`
- 审查记录：`docs/handoff/CODEARTS_CODEX_LOG.md`
- 双端协作日志：`docs/handoff/COLLAB_LOG.md`
- DSH 契约：`docs/handoff/DSH_PLUGIN_HANDOFF.md`
- 真机清单/手册：`docs/handoff/REGRESSION_PLAN.md`、`REAL_MACHINE_RUNBOOK.md`
- 历史个人简报：`docs/briefs/`（已停止维护）

---

# 第二部分 · 更新日志（只追加，不改历史）

## [2026-12-08] 基准建立

- 提交时间：2026-12-08（本地，未推送）
- 提交人员：oberisuku（负责人）/ codearts（撰写）
- 修改文件列表：
  - 新增 `docs/DEVELOPMENT.md`（本文件，统一开发文档基准 + 更新日志）
  - 修改 `README.md`（团队协作规范：取消个人简报，改为统一开发文档；待办与文档索引同步）
  - 追加 `docs/handoff/ROADMAP.md`（当前状态 2026-12-08 + R-2 阶段表）
  - 追加 `docs/handoff/BLOCKERS_AND_ARCHITECTURE.md`（现状更新；新增 B-20/B-21）
  - 标记 `docs/briefs/oberisuku.md` 为历史存档（个人简报机制废止）
- 修改/增加的功能：
  - 建立“基准 + 更新日志”的统一开发文档机制；
  - 取消个人简报机制，`docs/briefs/*` 转为历史存档；
  - 确立“每次提交必须追加日志、提交后不得删改”的协作规则；
  - 记录当前完成度：首轮 R-1 收尾、138 passed、构建 7a718e7f2072、
    基础真机四步通过、12 项部分修复、R-2 G1–G4 待办。
## [2026-12-08] 交接上下文固化

- 提交时间：2026-12-08（本地，未推送）
- 提交人员：oberisuku（负责人）/ codearts
- 修改文件列表：
  - 新增 `docs/handoff/HANDOFF.md`（新对话交接包）
  - 修改 `README.md`（新对话必读入口）
  - 追加 `docs/handoff/COLLAB_LOG.md`（交接包建立记录）
- 修改/增加的功能：
  - 固化当前 AgentGuard 禁用状态与恢复命令；
  - 固化构建 `0.1.0+7a718e7f2072`、138 passed、真机四步与 R-2 待办；
  - 新对话无需旧对话记录即可恢复上下文。
## [2026-12-08] R-1 修复与真机验证成果推送

- 提交时间：2026-12-08
- 提交人员：oberisuku（负责人）/ codearts
- 修改文件列表：
  - 服务端核心 `server/app/`：新增 `auth.py`、`integrity.py`、`tx.py`、`operator_cli.py`；修改 `audit.py`、`config.py`、`control.py`、`hub.py`、`lease.py`、`main.py`、`mcp_server.py`、`models.py`、`pathutil.py`、`permission.py`、`rules/l1_structure.py`、`rules/l5_task_permission.py`、`collectors/process_sidecar.py`
  - 服务端测试 `server/tests/`：新增 19 个用例文件（admin_audit、audit_redaction、authorization_replay、blocker_operator、concurrency、credentials、event_validation、hub_protocol、instruction_state、lease_identity、message_identity、migration_v2、operator_cli_confirmation、path_identity、read_scope、request_validation_audit、restore_integrity、sidecar_threadsafe、unbound_policy）；修改 `test_audit_migration.py`、`test_permission.py`
  - CodeArts 扩展 `extension/hooks/`：新增 `src/approval.ts`、`message_identity.ts`、`path_args.ts`、`runtime_config.ts`、`tool_call_once.ts` 及 `scripts/`、`test/`；修改 `src/hub_client.ts`、`index.ts`、`rest_client.ts`、`package.json`
  - DSH 扩展 `extension-dsh/`：新增 `test/launch_config.mjs`；修改 `src/hooks/intercept.js`、`observability.js`、`src/hub_client.js`、`index.js`、`protocol.js`、`rest_client.js`、`test/e2e_hub.mjs`、`cordis.patch.yml`、`README.md`
  - 文档：`README.md`、`docs/briefs/oberisuku.md`（标记历史存档）、`docs/DEVELOPMENT.md`（本文件）
  - 本地文件排除：`.gitignore` 增加 `.agentguard.json`、`.tmp_probe_*.txt`
- 修改/增加的功能：
  - R-1 审查修复收尾：凭证分离与主体身份（auth/角色）、许可事务与审计、路径身份与读取范围、租约身份、消息身份、迁移 v2、未绑定策略等；
  - 真机验证成果固化：单端读写 + 人工审批、同 Hub 双端读写、停机重连、普通并行；
  - 建立 `docs/DEVELOPMENT.md` 统一开发文档机制；
  - 排除本地运行配置与测试探针，避免上传绝对路径与残留数据。
## [2026-12-08] 合并 fix/codearts-hook-readsync 分支

- 提交时间：2026-12-08
- 提交人员：oberisuku（负责人）/ codearts
- 修改文件列表：
  - 合并 `origin/fix/codearts-hook-readsync`（提交 `8f5392e`，作者 anreacska18-dotcom）：仅涉及 `extension/hooks/src/index.ts`
  - 冲突处理：`extension/hooks/src/index.ts` 保留 main 版本
- 修改/增加的功能：
  - 该分支原意修复 `promptLine` 中 `readSync` 缺参导致的 TS2575 编译错误；
  - 但 R-1 重构（`9e87a58`）已删除 `promptLine`/stdin 读取逻辑，改为 `requestApproval()` 抛错交由管理终端审批，`readSync` 已不存在；
  - 故合并无代码净变化，冲突按“保留 main 重构版”解决；
  - 目的：将分支正式并入 main 历史，便于后续删除该分支。
## [2026-12-08] 新增权限交互体验需求规格与三人分工任务清单

- 提交时间：2026-12-08（本地，未推送）
- 提交人员：oberisuku（负责人）/ codearts（撰写）
- 修改文件列表：
  - 新增 `.codeartsdoer/specs/permission_ux/spec.md`（权限交互与交付验收需求规格，含第 9 章决策落定表）
  - 新增 `.codeartsdoer/specs/permission_ux/tasks-backlog.md`（28 项任务索引 + 依赖分组 + 深度分档）
  - 新增 `.codeartsdoer/specs/permission_ux/tasks-detailed.md`（T01–T19、M01–M09 共 28 张自解释任务卡）
  - 新增 `.codeartsdoer/specs/permission_ux/ROADMAP_ALIGNMENT.md`（原规划路线↔任务映射）
  - 新增 `.codeartsdoer/specs/permission_ux/CONTRIBUTION_GUIDE.md`（认领/分支/更新日志/验收自检规范）
- 修改/增加的功能：
  - 明确“即时审批=弹窗优先、Web 页面=总体配置”两条链路；新增 CodeArts 左侧边栏快捷入口（T19，兼本地 Web 启动入口）；
  - 命令工具默认纳管 + 危险 token 风险特征 + 命中提醒（B1）；
  - 固化全部任务取值，供三人分工认领；约定“架构仅为建议，须在更新日志记录采用的架构与成果”；
  - 本次仅新增规划文档，未改动任何业务代码。
## [2026-12-09] 前端演示批次 A（B01、B02、B03）

- 时间：2026-12-09（本地工作区）
- 人员：codex
- 本次采用的架构：FastAPI 静态托管原生 HTML、JavaScript 和 CSS，使用 hash 路由及 `sessionStorage`。新增受保护的 `GET /ui/auth` 验证凭证，因为 `/health` 无需鉴权。`/verify` 复用角色与会话检查，非管理员访问旧的无归属绑定时返回 `E_SESSION_SCOPE`。
- 修改文件列表：`server/web/{index.html,app.js,api.js,styles.css}`、`server/app/{main.py,audit.py,models.py,permission.py}`、`server/app/rules/{l1_structure.py,l2_hash.py}`、`server/tests/{test_concurrency.py,test_restore_integrity.py,test_frontend_foundation.py}`。
- 修改/增加的功能：登录、总览和统一 API 错误处理；`/verify` 认证、会话范围与访问审计；按会话、来源、类型和调用标识去重观测事件，写意图同时区分目标路径，许可重试仍重新裁决；`reminder` 留存原角色供授权审计查看，且跳过消息链；审计记录包含 `default_hit` 和权限依据。
- 验收结果：服务端 pytest 140 项通过。HTTP 回归覆盖静态挂载、鉴权与会话范围。JavaScript 语法及客户端令牌注入、401 清理与跳转、403 错误映射检查通过。浏览器交互及双宿主联调待验收。

## [2026-12-09] 前端演示批次 B/C（DSH 侧 B07、B15(dsh)）

- 时间：2026-12-09（本地工作区）
- 人员：dsh
- 本次采用的架构：
  - **B07 ask 停等**：不改 DSH 的 waterfall 形态，在 `tools/pre-execute` 内 await 结论，三条来源
    **先到者为准**——① 宿主审批 seam `ctx.get('approval').request()`（D-2/D-13b 官方路径）；
    ② answerer（默认 stdin，仅 TTY；e2e/无头注入桩）；③ Hub 轮询（既有授权行
    `GET /tasks/{tid}/authorizations/{aid}` 精确关联；B05 就绪后优先 `GET /approvals/{id}`）；
    用 `AbortSignal.any([exec.signal, 超时控制器])` 给宿主 seam 补 `approvalWaitMs` 上限，
    超时按 `E_APPROVAL_TIMEOUT` 收口（不 confirm、不重放、不放行）。插件**只等结论、不 decide**。
  - **B15 命令纳管**：`guardCommands` 默认开（显式 false 才关闭），本地风险特征
    `destructive/risk_tokens` 随 permit 上报，A 档 `tool_pre_execute` 同时带
    `command_guard/in_guard_list/risk_tokens_version`，命中/放行都给宿主提示（工具名级 + 风险特征级口径）。
- 修改文件列表：
  - 新增 `extension-dsh/src/command_risk.js`（风险特征库，`intercept`/`observability` 共用，避免循环 import）
  - 新增 `extension-dsh/src/hooks/approval_wait.js`（停等结论来源、超时/取消收口、宿主提示文案）
  - 修改 `extension-dsh/src/hooks/intercept.js`（ask 停等重写、命令纳管默认开、提醒、保留 `escalate` 兼容）
  - 修改 `extension-dsh/src/hooks/observability.js`（`tool_pre_execute` 补风险特征与纳管状态）
  - 修改 `extension-dsh/src/{index.js,rest_client.js,hub_client.js}`（新配置项、宿主提示通道、
    `getAuthorizationState/getApproval/listPendingApprovals`、`permit_response.approval_id` 透传）
  - 修改 `extension-dsh/cordis.patch.yml`（`guardCommands: true` + 审批停等配置）
  - 新增 `extension-dsh/test/approval_flow.mjs`；修改 `extension-dsh/test/e2e_hub.mjs`（B07 三链路 + B15 断言）
  - 修改 `extension-dsh/README.md`（能力/配置/事件/边界/结果）
- 修改/增加的功能：`ask` 由"立即拒绝/非 TTY fail-closed"改为动作边界停等（批准继续、拒绝终止、
  超时 `E_APPROVAL_TIMEOUT` 不放行、不永久挂起）；命令工具默认纳管并按风险特征裁决 + 宿主提示。
- 验收结果：`node test/approval_flow.mjs` 全绿（39 项）；隔离 Hub（`I:\ict26\.tmp_e2e\e2e.sqlite`）
  下 `node test/e2e_hub.mjs` **连续两次退出 0**（最终代码：run=`mxfk4rrq8eq8`、`mxfk4x74zrp8`；
  前一版另有 `mxfk1mrcr0es`、`mxfk1st0er55` 亦为 0），
  审计含 `command_guard=on / destructive / risk_tokens=['rm']` 与 `approval_asked(waiting) /
  approval_decided(by=host|hub|timeout)`；服务端日志可见停等轮询与 confirm 200。
  **未验证**：真实 DSH 宿主审批弹窗、真实 Web `#/approvals`（B05 未交付）、宿主通知通道可见性。
  未提交、未推送。
## [2026-12-09] 前端演示批次 C（CodeArts 侧 B04b、B08、B09）

- 时间：2026-12-09（本地工作区）
- 人员：codearts
- 本次采用的架构：
  - **B04b 绑定自愈**：`HubClient` 新增 `onReady()` 订阅（`hello_ack` 成功后触发，重连会再次触发）；`index.ts` 在其回调里清空绑定缓存并重新 `POST /bind`，实现 Hub 后启动/断线重连后自动补绑，不永久未绑定。
  - **B08 即时审批（轮询）**：`permit()` 回传 `approvalId/expiresAt`；`ask` 不再“立即抛错”，改为输出面板/IDE 呈现审批摘要 + `HttpPollingApprovalPort` 轮询 `GET /approvals/{id}`（1.5s、上限 120s），读到 Approved 后重放 permit 继续；Rejected/Cancelled 终止；超时按 `E_APPROVAL_TIMEOUT` 不放行。**插件只等待、不 decide**（exec 身份不可自批）。无 `approval_id` 且 `GET /approvals/pending` 无匹配时，回退旧闭环（`createAuthorization` + 提示审批后重试），保证 B05 未就绪时仍可用。
  - **B09 降级快捷入口**：CodeArts 为 OpenCode Hook 形态，无 `contributes.views`/命令/状态栏 API，故按 D1 选项C 降级为“启动/输出面板打印 Web 控制台入口 + 系统浏览器打开 + 待审批摘要”；`openWebConsole` 提供跨平台打开能力。**未做原生 Webview**（后续增强）。
- 修改文件列表：
  - `extension/hooks/src/hub_client.ts`（新增 `onReady()`；`permit()` 回传 `approvalId/expiresAt`）
  - `extension/hooks/src/index.ts`（B04b 补绑；B08 ask 等待+重放+旧闭环回退；B09 启动横幅与摘要）
  - `extension/hooks/src/rest_client.ts`（新增 `getApproval`/`listPendingApprovals`/`health`）
  - `extension/hooks/src/approval.ts`（新增 `HttpPollingApprovalPort`）
  - `extension/hooks/src/sidebar.ts`（新增：`openWebConsole` + `collectQuickSummary`）
- 验收结果：构建 `0.1.0+32b4a92e2e27`；`tsc --noEmit` 0 报错；回归 `runtime_config`/`tool_call_once`/`path_matrix` 全 PASS（未改动既有测试断言，靠实现兜底兼容旧闭环）。
  **未验证**：真机补绑、CodeArts 弹窗/Web 联调（依赖 codex B05 审批端点与 `#/approvals` 页面）；B12-CodeArts/B15-CodeArts 待后端就绪。未提交、未推送。

## [2026-12-09] 前端演示批次 B 后端（B04a、B05、B06）

- 时间为 2026-12-09，本地工作区。开发人 Codex。
- 采用 SQLite `approvals` 持久化五态，直接从 `audit_log` 分页查询被拒项，通过 `denied_resolutions` 记录处理状态。新放行与遗留确认共用授权确认写入逻辑。状态迁移、授权生效及管理审计在同一事务提交。
- 会话按 `session_id` 独立绑定。同一工作区可使用不同对话 ID，缺任务或漏绑时返回补救提示。执行凭证不能覆盖其他主体的绑定；WS 许可使用原连接的凭证和路径上下文。
- 宿主文件许可进入 `ask` 时带回字符串 `approval_id` 和以秒计的 Unix `expires_at`。待批、详情、决定接口已就绪。审批窗口默认 120 秒，改绑或删任务取消待批；并发决定返回成功或 `409 E_ALREADY_RESOLVED`，过期 `410 E_APPROVAL_EXPIRED`。
- 被拒清单提供脱敏权限依据和目标标识。管理员可放行适用的文件权限拒绝或忽略。授权按确切路径和操作生效，`once` 消耗一次许可，`session` 限当前会话，`task` 和 `long` 限同一任务。当前任务模型中 `long` 随任务存在，跨任务持久授权未启用。
- 涉及 `server/app/{audit,hub,main,models,permission,permission_reviews}.py` 及 `server/tests/test_permission_reviews.py`。
- 服务端全量回归 143 项通过；会话归属检查前移后，批次 B 定向回归 3 项通过。覆盖真实 FastAPI WebSocket 帧、五态、并发决定、一次授权、被拒分页、脱敏和放行审计。双宿主和浏览器按联调计划验收。

## [2026-12-09] 修复 CodeArts 真机审批入口与重复拒绝记录

- 开发人 Codex。本地工作区交付。
- Windows CodeArts Hook 改用独立桌面提示显示控制台入口、会话待审和被拒数量。审批提示携带编号与目标，并可打开对应的 Web 审批详情。通知进程按限时收口，操作者仍在 Web 中以管理员身份决定。此实现参照 CodeArts IDE 的 Hook 弹窗文档。
- FastAPI 同源静态 Web 增加待审批列表和按 ID 的详情。登录后恢复审批链接。管理凭证可批准一次或拒绝，执行凭证只有自身范围的读取能力。
- CodeArts 对受监管文件操作仅发送许可请求，Hub 按 `call_id` 留存审计，避免一次拒绝在被拒清单形成观测和许可两条。旧审计记录保留。
- 涉及 `extension/hooks/src/{desktop_notice,index,hub_client,rest_client}.ts`、`extension/hooks/test/tool_call_once.mjs`、`server/app/hub.py`、`server/web/{index.html,app.js,approvals_page.js,styles.css}`。
- 服务端全量 143 项通过，CodeArts 四项 Node 回归通过。隔离 Hub 与无头 Edge 验证按编号打开审批、登录后回跳、批准一次并写回。构建 `0.1.0+33842fec8736` 已同步到隔离测试副本，桌面弹窗 TC8 待重启 CodeArts 真机复验。DSH 风险词误报继续由 DSH 侧处理。

## [2026-12-09] CodeArts 桌面提示改用可见顶层窗口

- Codex 修改 `extension/hooks/src/{desktop_notice,index}.ts`，使用 Windows 顶层原生消息框并将启动提示保留 60 秒。实际构建的模块已在交互桌面检测到窗口，CodeArts 四项回归通过。构建 `0.1.0+bffc85107257` 已同步到隔离副本，待宿主重启复验。

## [2026-12-09] CodeArts 审批与控制台弹窗视觉调整

- Codex 更新 `extension/hooks/src/{desktop_notice,index,sidebar}.ts`。Windows 独立顶层弹窗改为与 Web 控制台一致的 WPF 蓝白样式，整理摘要及审批编号、操作、目标和剩余等待时间，按钮为「关闭」与「打开 Web 控制台」。保留超时、关闭时不提交决定、浏览器登录后处理以及 WPF 不可用时的原生弹窗回退。
- 实际布局已离屏渲染并检查长路径和按钮，四项插件回归通过。隔离工作区已同步构建 `0.1.0+42991e15403b`，新版外观需重启 CodeArts 后加载。

## [2026-12-09] B17a/B17b 命令策略存储与配置审计

- 开发人 Codex，本地工作区。
- 新增 `server/app/policy.py` 和 `server/tests/test_command_policy.py`，修改 `server/app/audit.py`、`server/app/main.py`。
- 使用 SQLite 单行版本策略、乐观并发、不可变进程快照以及同事务的配置差量和管理审计。PUT 要求完整策略，避免省略字段隐式复位。新增策略和历史端点，执行凭证没有修改权限。
- 自动化覆盖默认策略、旧版本冲突、同版本无变更、非法字段、凭证隔离、变更前后值、审计失败事务回滚，以及初始化保留现有版本。L4/L5 命令三态和无路径审批将在 B17c–e 接入。

- 服务端全量回归 `144 passed`。

## [2026-12-09] B17f（DSH 侧）命令三态词表对齐 + permit 帧上报补齐 + 引号误报修复

- 开发人 dsh，本地工作区。任务来源：`tasks.md` B17f（`spec.md` 第 10 章 / `design.md` 6.3.1、6.6.2、6.6.4）。
- 词表三态化：`extension-dsh/src/command_risk.js` 把原 `RISK_TOKENS`（一锅危险词）拆为
  `deny_tokens` / `ask_tokens` / `allow_tokens`，并新增四个默认动作
  （`unknown/out_of_list/readonly_task/unparsable_action`）；词表来源按
  **服务端 CommandPolicy > 插件本地 config > 内置默认** 三层解析。
- 新增 `extension-dsh/src/command_policy.js`（`CommandPolicyStore`）：握手（含重连）拉一次 +
  按 `commandPolicyRefreshMs`（默认 5 分钟）轮询热更新，原子替换快照；端点不可用时**不报错**、
  保持本地兜底并只记一条日志。服务端策略只采纳词表/动作/版本，`guardCommands`/`commandGuardList`
  仍以本地为准（避免远端静默关闭拦截，待 codearts 裁决）。
- 分词与三端统一（design 6.3.1）：空白 + `; | & ( ) < >` 切分、引号成对剥离、取末段路径名、
  去 Windows 可执行后缀、小写；`FOO=1 rm` 跳过环境赋值；`#` 按注释处理；
  `allow_tokens` 短语（`git status`/`git diff`/`git log`）按连续 token 二元组匹配；返回 `parsed`。
- **误报修复**：区分**命令位/参数位**——只有命令位命中 `deny_tokens` 才 `destructive=true`；
  参数位未加引号的危险词（`find -exec rm`）与引号字面量（`echo "rm"`、`Write-Output 'remove-item'`、
  `grep 'del' f`）只记 `soft_risk_tokens`，**不进 `risk_tokens`**（否则服务端按 deny 集求交会误熔断）。
- 上报补齐：`hub_client.requestPermit` 帧新增
  `command_guard / in_guard_list / risk_tokens_version / parsed / call_id / soft_risk_tokens`；
  `intercept.askPermit` 透传；`observability` 审计同步补 `parsed`、`command_basis`、`command_policy_source`。
  配置新增（`cordis.patch.yml` 注释）`deny_tokens/ask_tokens/allow_tokens/四个动作/risk_tokens_version/
  commandPolicyRefreshMs/commandPolicyFetch`；插件版本 `0.2.0 → 0.3.0`。
- 验收（可复现）：
  - `node --check` 六个源文件 + 两个测试脚本全部通过；
  - `cd extension-dsh && node test/approval_flow.mjs` 全绿（新增 B17f 14 项：`echo "rm"`/`grep 'del'`/
    `Write-Output 'remove-item'` 不误判、命令位 `rm`/`sudo`/Windows 路径仍 deny、短语 `git status`、
    `parsed=false`、本地词表可配置、permit 帧三态字段且不含命令原文）；
  - 隔离 Hub（`AGENTGUARD_DB=I:\ict26\.tmp_e2e\e2e.sqlite`，B17a 已就绪）下 `node test/e2e_hub.mjs`
    **连续两次退出 0**（最终代码：run=`mxg4sughpyqg`、`mxg4t04cp5xj`；此前同一版本另有
    `mxg4ro63bqpr`、`mxg4pogwddeo`、`mxg4p1sdjb4c`、`mxg4pg9plf2u` 亦为 0）；
    新增断言覆盖：命令位/参数位误报回归、permit 帧三态字段、B17a 策略端点联调（来源=server、
    版本 `dsh-risk-2026-12`）、审计 `parsed/command_policy_source/soft_risk_tokens` 口径。
  - **顺带修复 e2e 与 B05 的漂移**：codex B05 落地后 `permit_response` 带回 `approval_id`，
    旧脚本"插件自建授权行 + confirm"路径已不适用。改为 B05 真实端点：管理员
    `POST /approvals/{id}/decide`（`scope=once`）→ 插件轮询 `GET /approvals/{id}` → 重放；
    并断言"插件不自批"（拒绝后审批仍 `Waiting`）与 `by=host`/`by=hub` 两种审计口径。
    一次性授权在插件重放时即被消费，故不再用"再重放 permit"二次验证（改为断言审批单状态）。
- **未验证 / 不宣称**：真实 DSH 宿主的审批弹窗与命令提醒可见性；服务端三态 `B17c/B17d`
  **尚未交付**（L4 无三态、L5 命令仍 `return OK`），`soft_risk_tokens` 服务端尚未消费；
  远端 `guardCommands/commandGuardList` 覆盖待 codearts 裁决。未提交、未推送。

## [2026-12-09] 四项裁决落地（1-A/2-C/3-A/4-A）与 B17c/B17d 联调

- 开发人 dsh（承接上一条 B17f 的 4 个待决项，项目负责人 2026-12-09 裁决）。
- **1-A**：`soft_risk_tokens` 不参与裁决、只审计（维持 B17f 口径）。核对 `server/app/command_decision.py`
  只读 `risk_tokens`/`destructive`，**与裁决一致，服务端无需改动**。
- **2-C**：`guardCommands` 生效值 = `本地 || 服务端`，`commandGuardList` = `本地 ∪ 服务端`
  （远端只能更严，不能静默放松）；词表/动作仍以服务端为准。实现于
  `extension-dsh/src/command_policy.js`（`effectiveGuardCommands()` / `effectiveCommandGuardList()`），
  `index.js`/`hooks/{intercept,observability}.js` 改为传函数取生效值；新增 6 项单测。
  与 `spec.md` 10.2.1-1"服务端优先"的偏差以本裁决为准（安全优先），需 CodeArts 侧同口径。
- **3-A**：解析失败一律按 `unparsable_action`（默认 ask），但 **deny 优先**；
  dsh 本地兜底顺序调整为与服务端 `command_decision.py` 一致
  （`deny → unparsable → ask → allow → unknown`），新增单测：`rm "unbalanced`→deny、
  `echo "unbalanced`→ask、`echo hi; mv a b`→ask。差异记录：`spec.md` 10.1.1-6 写 allow 优先，
  服务端实现 ask 优先（更保守），待 codearts 表态。
- **4-A**：`allow_tokens` 内置默认补入 Windows/PowerShell 常用**只读** cmdlet
  （`Get-ChildItem/Get-Content/Get-Location/Select-String/Test-Path/Write-Output` 等 28 个），
  明确排除 `ForEach-Object/Where-Object` 与 `Set-/New-/Remove-/Start-/Invoke-` 系列。
  **服务端 `policy.py` 默认词表待 codex 同步补齐**（e2e 目前以管理员 `PUT /policy/command-guard` 预置）。
- 验收：`node --check` 全 OK；`node test/approval_flow.mjs` 全绿；
  隔离 Hub 下 `node test/e2e_hub.mjs` **连续两次退出 0**（run=`mxga0azt4be6`、`mxga0gv8s44x`），
  新增 `[1.5/8]` 策略预置与 `[6.6/8]` 策略联调断言。
- 联调实测：12 条命令（allow/ask/deny 各场景 + 误报用例 + 已知漏检）逐一发 `permit_request`，
  插件本地兜底结论与服务端裁决 **12/12 一致（差异 0）**，矩阵见 `extension-dsh/README.md` §6.2。
- **未验证 / 不宣称**：服务端默认词表未含 cmdlet（真机演示前须 handoff `PUT` 或等 codex 补）；
  `spec.md` 与服务端 ask/allow 顺序差异未定稿；`find -exec rm` 等参数位危险词仍不 deny；
  真机审批弹窗可见性未验。未提交、未推送。

## [2026-12-09] B17c–e 命令策略裁决和无路径审批

- Codex 修改 `server/app/{audit,command_decision,hub,main,permission,permission_reviews,policy}.py`、`rules/{l4_behavior,l5_task_permission}.py`、`server/web/approvals_page.js` 与 `server/tests/test_command_approval.py`（`rules/` 位于 `server/app/`）。
- 共用 L4/L5 裁决信息，按优先级及只读任务权限生成审计。复用审批表和 API 处理工具级授权，按调用 ID 或稳定摘要重放，同时校验会话、工具和策略版本。SQLite 原子消费一次性批准并写许可审计。执行凭证开放策略 GET，Web 审批将命令正确显示为执行。
- 自动化用真实 FastAPI WebSocket 和 REST 覆盖允许、拒绝、审批、过期、热更新、不同调用/摘要隔离和一次性消费。迁移旧真机数据库的只读快照保留 16 条历史审批，SQLite 完整性检查通过。真实宿主接入待联调。

- 服务端全量回归 145 项通过；补齐直接拒绝的审计字段后，命令与文件审批定向回归 4 项通过。

## [2026-12-09] 三端一致性矩阵工具 + 交接快照（dsh）

- 新增 `extension-dsh/test/consistency_matrix.mjs`（`npm run test:consistency`）：同一批 12 条命令，
  分别用 DSH（`extension-dsh/src/command_risk.js`）与 CodeArts（`extension/hooks/dist/command_risk.js`）
  的分词/词表生成特征，发到真实 Hub 比较服务端最终裁决；退出码 0=全一致、1=有差异、2=前置缺失。
  只读引用 CodeArts 编译产物，不改 `extension/hooks`；会以管理员身份预置 Windows 只读 cmdlet（决定 4-A）。
- **实测结论（2026-12-09，服务端 B17c/B17d 已就绪）**：12 条命令中 **6 条不一致**：
  - **安全问题**：`ls; rm -rf ./tmp`、`echo hi | rm -rf ./tmp` → CodeArts 上报 `allow`（只取首个 token 当命令位，
    链式/管道后的危险命令漏报），DSH 上报 `deny`；
  - `C:\Windows\System32\del.exe x`、`FOO=1 rm -rf x` → CodeArts 报 `ask`（未做路径/后缀/环境变量归一）；
  - `Get-ChildItem .`、`Write-Output 'remove-item'` → CodeArts 报 `ask`（词表缺只读 cmdlet，决定 4-A 未同步）。
  - 根因定位：`extension/hooks/src/command_risk.ts` 的分词只取首 token、未分段、词表未含 cmdlet。
- 交接文档：`docs/handoff/COLLAB_LOG.md` 追加「交接快照 · 供下一轮工作规划」，含三端状态、
  待办（按 owner/依赖/优先级）、待裁决、答辩口径、建议排期与"不要重复做的事"。
- **未验证 / 不宣称**：三端一致**未达成**（6/12），修复归 codearts（B17g）；服务端默认词表待 codex 补；
  全部改动仍未提交。

## [2026-12-09] B17g 复核通过：三端一致 12/12（dsh 独立复跑）

- codearts 按派单修复 `extension/hooks/src/command_risk.ts`（分段命令位、引号/路径/后缀归一、三态词表含 cmdlet、
  `parsed` 与 `soft_risk_tokens`），构建 `0.1.0+3339901943e0`。dsh **独立复跑**确认：
  - `cd extension-dsh && node test/consistency_matrix.mjs` → **12/12 差异 0，退出码 0**（修复前 6/12）；
  - 另 22 条边界用例（`Remove-Item -Recurse`、`Get-ChildItem | Remove-Item`、`rm.exe`、`RM -RF`、多环境赋值、
    `bash -c "rm -rf /"`、引号未闭合、空串、`ls && rm -rf`、`sudo -- rm`、引号包裹路径等）
    做字段级对拍（destructive/risk_tokens/soft_risk_tokens/parsed）→ **0 差异**；
  - DSH 回归：`e2e_hub.mjs` 两次退出 0（run=`mxgaqvtdq09o`、`mxgar1nzmje6`）；`approval_flow.mjs` 全绿；
  - CodeArts 回归 5 项 EXIT=0；`runtime_config.mjs` 在 dsh 沙箱内因 `spawnSync EPERM`（子进程管道被禁止）无法运行，
    属环境限制，需 codearts 本机补跑。
- **仍缺**：服务端 `policy.py` 默认词表未含 Windows 只读 cmdlet（全新 DB 实测：`Get-ChildItem`/`Write-Output`
  两端均 ask；矩阵/e2e 靠管理员预置策略才得 allow）→ 请 codex 补；AC8 热更新 / AC11 离线 fail-closed（B17h）未验；
  批次 C 真机未执行；提交按裁决等批次 B 主门槛达成后统一做。
- 未提交、未推送。

## [2026-12-09] 4-A 服务端补齐只读 PowerShell 默认词表

- Codex 修改 `server/app/policy.py`、`server/tests/test_command_policy.py` 和 `server/tests/test_command_approval.py`。默认允许集与 DSH 一致，新增 28 项只读 cmdlet。
- 新库使用新默认，旧 v1 原样默认策略自动升级并记录双审计。管理员定制与已修订策略保留。真实许可回归覆盖正常只读 cmdlet、混合拒绝词优先、脚本类 cmdlet 仍需审批。
- 三端矩阵使用隔离 Hub 的默认策略，12/12 一致，未产生策略更新记录。

- 服务端完整回归 146 项通过。

## [2026-12-09] AC11 命令离线兜底（dsh 侧）+ 4-A 默认词表复核

- 负责人裁决：AC11 按 spec 实现；提交等真机（批次 C）通过后再做。
- `extension-dsh/src/command_risk.js`：新增 `OFFLINE_ERROR_CODES`（`HUB_OFFLINE`/`HUB_DISCONNECTED`/`TIMEOUT`）
  与 `isOfflineError()`；`ABORTED`（用户取消）与业务错误**不算**离线。
- `extension-dsh/src/hooks/intercept.js`：`askPermit` 保留 `err.code`；命令类 permit 失败且属离线错误时走
  `handleOfflineCommand()`——本地 `deny`→拒绝、本地 `allow`→放行、其余→**本地人工审批**（宿主 seam / 终端），
  并上报 `approval_decided{by:'offline_fallback', offline_fallback:true, offline_decision, offline_basis}`、
  `approval_asked{offline_fallback:true}`；**文件类离线仍 fail-closed**。
- 新增配置 `offlineFallback`（默认 `true`；`false` 恢复一律 fail-closed），`src/index.js` 透传；
  `cordis.patch.yml`/`README`（§1/§3/§4.2/§5/§9）同步。
- 测试：`consistency_matrix.mjs` 与 `e2e_hub.mjs` 的"预置策略"改为**缺才预置**（避免污染策略审计）；
  新增 `e2e [6.7/8]`（真实 `apply()` + 指向不可达端口的 `HubClient`：只读放行、`rm -rf` 拒绝）。
- **复核 4-A 服务端默认词表（codex 已补齐 28 项）**：全新 DB 下 `GET /policy/command-guard` 默认
  `allow_tokens` 已含 `get-childitem/write-output/get-location/...`，矩阵**无需预置**即 12/12。
- 验收：`approval_flow.mjs` 全绿（AC11 10 项）；`e2e_hub.mjs` **连续两次退出 0**
  （run=`mxgaybe9jq3h`、`mxgayh98v5s6`）；`consistency_matrix.mjs` 12/12（退出码 0，且未产生策略更新记录）。
- **未验证 / 不宣称**：真实宿主的断网/杀 Hub 场景未真机验；非 TTY 宿主离线人工审批按 `approvalWaitMs`
  超时收口；离线结论不等于在线裁决。未提交、未推送。

## [2026-12-09] AC8 策略热更新自动化验证（dsh）

- 在 `extension-dsh/test/e2e_hub.mjs` 新增 `[6.65/8]`：真实端点验证"改策略即时生效"——
  `GET` 基线 → `PUT` 把 `echo` 从 `allow` 挪到 `deny`（版本 +1）→ 同一命令下一次 `permit` **立即 deny**
  → 还原 → 下一次 `permit` **立即 allow** → `GET /policy/command-guard/history` 能查到
  `deny_tokens/allow_tokens` 的 before/after。
- 证据：`e2e_hub.mjs` **连续两次退出 0**（run=`mxgb081cvno9`、`mxgb0hm5cl9x`，AC8 6 项断言全绿）；
  `consistency_matrix.mjs` 12/12；`approval_flow.mjs` 全绿。
- **边界**：验证用隔离 DB（任务清理 + 策略还原），不影响 `server/data`；生产策略改动仍限 admin
  （exec 凭证 403 由服务端测试覆盖）。真机"改策略即时生效"仍待批次 C 复验。
- 未提交、未推送。

## [2026-12-10] Windows 受限环境的 TestClient 事件循环测试修正

- Codex 修改 `server/tests/test_command_approval.py` 与 `server/tests/test_permission_reviews.py`。Starlette `TestClient` 的 AnyIO 后台线程显式复用仓库的 `SandboxLoop`，解决 Windows 无法建立 asyncio 自唤醒 socket 的测试初始化故障。继续覆盖原 HTTP/WS 断言。
- 固定注入 Winsock 10051 后，修复前两个指定用例失败，修复后两份文件合跑 4 项通过。

- 完整回归：标准 Windows 运行 146 passed；模拟 socketpair 返回 10051 的完整运行同样 146 passed。

## [2026-12-10] 命令级 ask e2e（AC2/AC10）+ 真机观察清单（dsh）

- 回应 codearts 2026-12-10 派单：补"命令 ask → `tool:<工具名>` 审批单 → 管理员 decide → 重放执行"闭环。
- `extension-dsh/test/e2e_hub.mjs` 新增 `[6.8/8]`（真插件装配 + 真 Hub，命令 `git push origin main`）：
  ask 回传 `approval_id` → 审批单为工具级目标（`tool=pwsh`、`operation=execute`、无 path、`Waiting`）→
  管理员 `decide{approve,scope=once}` → 插件轮询 `Approved` → **重放 permit（同 `call_id`）** → 放行执行；
  拒绝 → 抛"审批被拒绝"且不执行；短等待实例 → `E_APPROVAL_TIMEOUT` + 提示 `#/approvals`；
  审计可见 `approval_asked{tool_level:true}` 与 `approval_decided{allow, by:'hub'}`。
- `extension-dsh/src/hooks/intercept.js`：命令 ask 在 `decision.by==='hub'` 时**重放 permit**，
  让服务端 `command_replay` 消费一次性审批并落 `command_approval` 的 allow 审计；
  宿主/终端人工批准（Hub 单仍 `Waiting`，exec 凭证不能 decide）保持本地放行并记 warn（如实说明未在 Hub 落地）。
- 证据：`e2e_hub.mjs` **连续两次退出 0**（run=`mxgcg67ntgkt`、`mxgcggm3avxk`，`[6.8/8]` 12 项全绿）；
  `consistency_matrix.mjs` 12/12；`approval_flow.mjs` 全绿。
- 交接文档：`COLLAB_LOG.md` 追加"命令级 ask e2e 完成 + 真机观察清单"（插件侧观察项，批次 C 用）。
- 未验证 / 不宣称：真机审批弹窗可见性、真机命令 ask 闭环仍待批次 C；未提交、未推送。

## [2026-12-10] B10 会话权限控制台

- Codex 新增 `server/app/session_view.py`、`server/web/permissions_page.js`、`server/tests/test_session_view.py`，更新 `server/app/{audit,main}.py` 和 `server/web/{app,api,index.html,styles.css}`（前两项 Web 文件为 `.js`）。
- SQLite 只读快照聚合绑定、预设、有效授权与最近变更。为旧规则增量添加修改时间和操作者列，历史缺失字段在页面照实呈现。新增规则存绝对路径模式，现有规则可以按记录 ID 调整；管理员批量事务保留前后值与操作者，同一批失败全部回滚。
- FastAPI 回归验证鉴权、权限来源、越界回滚、过期修改冲突以及审计。无头 Edge 和独立 Hub 走查权限页、取消与确认、变更展示及执行凭证只读行为。

- 服务端全量回归 147 项通过，B10 定向回归 3 项通过。

- 隔离事故记录：12 月 10 日约 00:37 一次浏览器预览重试在设置临时数据库前加载配置，导致短时启动触及仓库默认 `server/data/agentguard.db`。该库出现新增权限元数据列及近期会话核对写入；没有创建浏览器样本任务，近期未见管理审计写入。缺少触发前快照，无法区分已存在或本次改变的历史完整性状态。本轮未恢复该数据库。后续复测首先断言 `settings.db_path` 等于临时路径，成功证据来自该独立数据库；原 18086 验收 Hub 本次未重启。


## [2026-12-10] B13 被拒清单与详情

- 扩展 `server/app/permission_reviews.py` 的分组查询及受会话范围限制的详情接口。原始清单兼容现有调用方。分组依据相邻审计记录和共同操作证据，页面按许可裁决呈现处理状态。
- 新增 `server/web/denial_page.js`，支持按会话与状态筛选、查看规则与审计来源、管理员会话放行或忽略。重复处理返回 409，页面重新加载详情。
- `server/tests/test_denials_view.py` 验证事件分组、不同调用分离、作用域、分页和审计。服务端全量回归 148 项通过，隔离 Hub 和无头 Edge 走查通过。历史 TC6/TC7 分组已在旧隔离库只读验证。
- 默认库备份保存为 `server/data/backups/agentguard-before-phase-c-20261210.sqlite` 并通过 SQLite `quick_check`。保留后续批次 C 使用独立新库的安排。

## [2026-12-10] B14 配置引导、B11 权限建议、B12 默认规则偏好

- 新增三个 API 模块和对应控制台页面。引导复用边界校验与议定的权限规则写法。权限建议复用 `task_authorizations`，自动确认只作用于显式边界内目标；撤销和人工决定留痕。
- 默认命中提醒来自审计。偏好记录保存主体、决定、作用域和消费时间；仅对同一目标、操作与默认规则生效，已确认的较高优先级授权和显式拒绝优先。
- 全量服务端回归 152 项通过。使用临时库在 Edge 完成登录回跳、引导新增规则及绑定、建议确认与边界撤销、偏好取消/保存与历史及只读凭证走查。
- 默认库备份副本的 `/verify` 汇总：2,496 个会话中，1,637 个返回正常（其中 22 个重算根为空），853 个状态为 tampered，6 个为 unknown。该校验未区分状态成因。批次 C 独立新库的启动与逐步验收说明在交接清单。

## [2026-12-10] TC-C2/C5 修复：批准后注入"已审批 + 编号"（dsh）

- 真机问题：DSH 命令经 Web 批准并重放消费（审计 #84/#85/#86 正确）后，agent 最终回复误称"无需审批"。
  根因是拦截层无法改写模型回复文本，缺少让模型看到审批事实的步骤。
- 修复（只改 `extension-dsh`）：在 **Hub 审批单 Approved（`by=hub`）→ 重放放行成功后**，
  用 DSH 官方推荐钩子 `agent.inject()` 注入一条 per-agent 上下文（`source.kind='agentguard'`），
  内容为工具名 + 审批编号 `#<id>` + 来源，并要求"回复中如实说明已获人工审批、保留原始输出、
  不要声称无需审批"；**不含命令原文**。命令类与文件类都生效；宿主不支持 `inject()` 时只降级为
  warn + 原有 notify，不影响执行；审计 `approval_decided` 增 `context_injected`。
- 验证：`approval_flow.mjs` 全绿（新增 6 项：注入内容/编号、不含原文、工具仍执行、审计字段、拒绝不注入）；
  `e2e_hub.mjs [6.8/8]` 新增注入与审计断言，**连续两次退出 0**（run=`mxhgqdefo27b`、`mxhgqmrce220`）；
  `consistency_matrix.mjs` 12/12。
- **未验证 / 不宣称**：真机 TC-C2/C5 未复验（需重启 DSH 后看回复是否出现"已审批（编号 #X）"、
  原始输出是否保留、宿主 UI 如何展示该上下文）；注入是引导模型如实说明，不保证逐字复述。
  未提交、未推送。

## [2026-12-10] TC-C2/C5 按负责人裁决暂缓（dsh 侧记录）

- 负责人裁决：Demo 阶段暂缓处理"DSH 批准后代理回复误称无需审批"，以已有在线审批重放与消费
  证据（审计 #84/#85/#86）为准；该项**不作为 Demo 验收项**。
- dsh 侧：呈现层修复已实现并自测通过（`agent.inject()` 注入审批事实 + 编号；单测 6 项、
  `e2e [6.8/8]` 断言；插件版本 `0.3.0 → 0.3.1`，版本变更后 `e2e` 两次 0：
  run=`mxhgsf8mxm4g`、`mxhgso6qek82`）。代码保留在工作区、**未提交**；如需恢复，真机重启 DSH
  后按 TC-C2/C5 复跑即可，验收标准不变。

## [2026-12-10] 批次C 真机收尾 + 任务完成总账（codearts 汇总，提交 origin/main）

- **时间**：2026-12-10。**人员**：codearts（规划/联调/CodeArts 插件）、codex（server + Web）、dsh（DSH 插件）、oberisuku（真机/裁决）。
- **验收（可复现）**：server `pytest` **153 passed**；CodeArts 插件 `tsc`/`build` OK + **8 项 Node 回归全 0**；dsh `approval_flow` 全绿；真机批次C **TC-C1~C9 通过**（TC-C2/C5「代理最终回复呈现」按负责人裁决 **Demo 暂缓、以审计为准**）；codex 复验 CodeArts 构建 **0.1.0+fb8278563c39** 的 TC-C3/C4/C9 通过。

- **已完成任务卡 → 实现路径（供队友判断冲突/重复）**：
  - **T01 偏好提醒**：`server/app`（notifications/preferences 模块）+ `server/web` 偏好页；CodeArts 侧提醒走插件通知。
  - **T02 被拒清单/放行**：`server/app/permission_reviews.py`（`GET /denied`）+ `server/web/denial_page.js`。
  - **T03 ask 停等**：`extension-dsh/src/hooks/{intercept.js,approval_wait.js}`。
  - **T04 审批入口（主体）**：`permission_reviews.py` 五态 + `extension/hooks` 审批轮询（B08）+ `server/web/approvals_page.js`；宿主最终回复呈现按裁决暂缓。
  - **T05 建议**：`task_authorizations` 建议/决策/自动化边界 + `#/suggestions`。
  - **T06 权限控制台**：`server/app/session_view.py` + `server/web/permissions_page.js`。
  - **T07 完整性接口鉴权**：`server/app/main.py` `/verify` 鉴权 + 会话作用域。
  - **T09 命令纳管**：`server/app/policy.py`、`rules/l4_behavior.py`、`rules/l5_task_permission.py`、`command_decision.py`；`extension-dsh/src/command_risk.js`；`extension/hooks/src/command_risk.ts`。
  - **T10 会话身份与补绑**：`server/app/models.py` 绑定 + `extension/hooks/src/index.ts` `onReady` 补绑。
  - **T11 拒绝原因视图**：`permission_reviews.py` 分组/详情 + `denial_page.js`。
  - **T14 幂等/角色**：`apply_event` 幂等键 + L1 角色映射。
  - **T18 引导**：`server/web/setup_pages.js`（onboarding）等。
  - **T19 快捷入口（降级形态）**：`extension/hooks/src/sidebar.ts`（输出面板提示 + 打开 Web）。
  - **命令三态 B17（tasks.md §9）**：server `policy.py`/`command_decision.py` + L4/L5 + `permission_reviews.py`（`tool:<工具名>` 无 path 审批）；插件 `command_risk.js/.ts`（含 **shell 包装剥离** `bash -c`/`pwsh -Command`/`cmd /c`）、`index.ts`（命令 ask + **离线兜底**）。

- **已知限制 / 未完成（勿重复实现，避免冲突）**：
  - TC-C2/C5「代理最终回复呈现」**Demo 暂缓**，以审计为准；dsh 已实现 `agent.inject()` 注入但未列验收项。
  - **跨 Agent 文件租约（T08）两端尚未接线**；MCP 审批写工具（T12）、split 真机（T13）、序号语义（T15）、消息正文策略（T16）、多机部署（T17）未完成；M01–M09 交付类部分完成。
  - 命令拦截仅「工具名级 + 风险特征级」，**不做内容级/syscall 级**，答辩口径须如实。
  - 真机须用**全新/隔离 DB**（默认库曾被误写，已备份 `server/data/backups/agentguard-before-phase-c-20261210.sqlite`，`quick_check=ok`）。
- **文件概览**：`server/app` + `server/web` + `server/tests`；`extension/hooks/src|test`；`extension-dsh/src|test`；规格 `.codeartsdoer/specs/permission_ux/`。
- 未提交、未推送。
