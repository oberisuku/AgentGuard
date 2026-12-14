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
## [2026-12-10] 74ebe0c 以来的全部开发与真机验收（一条汇总）

- 提交时间：2026-12-10（对应功能提交 `d2fa8dc` 及日志收尾 `d04d404`；本提交为日志合并）。
- 人员：codearts（规划/联调/CodeArts 插件）、codex（server + 本地 Web + 审计修 bug）、dsh（DSH 插件）、oberisuku（真机/构建/提交裁决）。
- 范围：`git diff 74ebe0c..HEAD` 共 **67 个文件、+11762/−428（40 个新增）**。以下按“功能/模块/责任”汇总，便于队友判断冲突或重复。

### 一、命令安全三态（核心新增，三端统一）
- 规则：命令类工具按 `deny/ask/allow` 三态——高危→拒绝、可疑或“只读任务跑命令”→人工审批、名单外/安全只读→放行；**分级可由用户在服务端配置**；`guardCommands` 默认开；命令级审批以 `tool:<工具名>`（无路径）建单；离线兜底。
- 服务端（codex）：`server/app/policy.py`（CommandPolicy 持久化、`GET/PUT /policy/command-guard`、乐观锁、`command_policy_audit`）、`command_decision.py`（三态判定）、`rules/l4_behavior.py`（命令分支出 BLOCK/SUSPICIOUS/OK）、`rules/l5_task_permission.py`（命令并入任务权限、只读任务写类→ask）、`permission_reviews.py`（`tool:<工具名>` 无路径审批、decide→重放、409/410）、`hub.py`（permit 结果透传 `approval_id/expires_at`）、`audit.py`（命令审计/软风险）。
- DSH 插件（dsh）：`src/command_risk.js`（分段命令位、引号/路径/后缀/归一、三态词表含 cmdlet、`parsed`、`soft_risk_tokens`）、`src/hooks/intercept.js` + `approval_wait.js`（ASK 停等、重放、离线兜底 `offlineFallback`）。
- CodeArts 插件（codearts）：`src/command_risk.ts`（与 DSH 对齐；**shell 包装剥离** `bash -c`/`pwsh -Command`/`cmd /c`）、`src/index.ts`（命令 ask、离线兜底：只读放行/高危拒绝/可疑保守拒绝）、`src/hub_client.ts`（`offline` 标记、permit 帧 `command_guard/in_guard_list/risk_tokens_version/parsed/soft_risk_tokens/call_id`）、`src/approval.ts`（审批轮询端口）。
- 一致性：`extension-dsh/test/consistency_matrix.mjs` **12/12 差异 0**（在线）；CodeArts 构建 `0.1.0+fb8278563c39`。

### 二、审批与授权交互（CodeArts + DSH + Web）
- 审批五态 `Waiting/Approved/Rejected/Cancelled/Expired` 与 `GET /approvals/pending`、`GET/POST /approvals/{id}/decide`：`server/app/permission_reviews.py`；契约 `permit_response.approval_id`。
- CodeArts：`src/index.ts` + `src/approval.ts`（ask→轮询→批准重放；桌面提示 `src/desktop_notice.ts`）；`src/sidebar.ts`（快捷入口降级：输出提示 + 打开 Web）。
- DSH：`src/hooks/approval_wait.js`、`intercept.js`（命令级 ask 重放、审批事实注入 `agent.inject()`；按裁决 Demo 暂缓呈现）。
- Web 审批页：`server/web/approvals_page.js`。

### 三、Web 控制台页面（codex）
- 基础：`server/web/{index.html,app.js,api.js,styles.css}`（`/ui` 登录、总览、路由）。
- 功能页：审批 `approvals_page.js`；被拒清单/详情 `denial_page.js`（复用 `GET /denied` + release/ignore，区分观测/许可记录）；权限台 `permissions_page.js`（`GET /sessions/{sid}/permission-view` + 批量收窄）；引导/建议/偏好 `setup_pages.js`（`/onboarding/check`、`/suggestions/*`、`/preferences`）；审计展示 `audit_context.js` + `audit_presentation.py`。

### 四、会话身份、完整性、审计
- `models.py`（会话身份/绑定）、`main.py`（`/verify` 鉴权 + 作用域）、`audit.py`（幂等、软风险、会话头）、`audit_presentation.py`（审计可读化）、`rules/l1_structure.py`/`l2_hash.py`（角色/完整性小改）。
- CodeArts `src/index.ts` `onReady` 重连补绑（B04b）；`runtime_config.ts` 支持对话名透传。

### 五、已完成任务卡（tasks-detailed.md）
T01 偏好、T02 被拒清单、T03 审批停等、T04 审批入口（主体；宿主回复呈现按裁决暂缓）、T05 建议、T06 权限控制台、T07 完整性鉴权、T09 命令纳管、T10 会话身份与补绑、T11 拒绝原因视图、T14 幂等/角色、T18 引导、T19 快捷入口（降级）；命令三态 B17（`tasks.md §9`）AC1–AC12 基本达成。

### 六、验收（可复现）
- server `pytest` **153 passed**；CodeArts `tsc/build` OK + **8 项 Node 回归全 0**；dsh `approval_flow` 全绿；真机批次C **TC-C1~C9 通过**（TC-C2/C5 呈现按裁决暂缓、以审计为准）；codex 复验 TC-C3/C4/C9 通过。

### 七、已知限制 / 未完成（勿重复实现，避免冲突）
- TC-C2/C5“代理最终回复呈现”Demo 暂缓，以审计为准（dsh 已实现注入、未列验收）。
- T08 文件租约两端仍未接线；T12 MCP 审批写工具、T13 split 真机、T15 序号语义、T16 消息正文策略、T17 多机部署未完成；M01–M09 交付类部分完成。
- 命令拦截仅“工具名级 + 风险特征级”，不做内容级/系统调用级（答辩如实）。
- 真机须用**全新/隔离 DB**（默认库曾误写，已备份 `server/data/backups/agentguard-before-phase-c-20261210.sqlite`，`quick_check` ok）。

### 八、责任边界（防重复/冲突）
- `server/` 与 `server/web/`：codex；`extension/hooks/`：codearts；`extension-dsh/`：dsh。跨端契约改动先在对应对接文档对齐后再改代码。
- 本地 agent 过程/交接细节不入库（`docs/handoff/`，已 gitignore）；本文件仅保留本条汇总。

## [2026-12-10] 合并 nod1fk 的 T19/T02 与会话审核预设

- 采用 `main` 的 `/ui`、审批状态机、拒绝聚合与权限裁决。保留 `nod1fk` 的独立 IDE 活动栏和原生询问，接入同一组审批及被拒 REST 接口。
- 侧边栏负责即时审批、被拒后一次放行或忽略，以及会话预设切换。Web 负责规则、名单、自定义预设和历史处理。
- 内置关闭、最松、较松、适中、较严、最严六档。新版 Hook 绑定的会话默认适中；旧版客户端沿用原行为，管理员也可明确为旧会话设档。「关闭」停记该会话的操作审计，管理操作仍记录。
- 一次性被拒放行增加 120 秒有效期。换聊天保留各自的会话授权；进程标识变更或收到可信的进程结束事件时收回会话授权，重复绑定同一进程不收权。队友旧库的被拒处理历史在启动时原地迁移到 `main` 表结构。
- 详情、侧边栏安装方式和真机核验点见 `extension/ide/README.md`。


## [2026-12-10] CodeArts 真机体验、侧边栏交互与 Web 凭证交接

- 提交时间为 2026-12-10（北京时间），提交人 Codex。
- 修改文件包括 `README.md`、`docs/DEVELOPMENT.md`、`extension/ide/`、`extension/hooks/src/index.ts`、`extension/hooks/src/desktop_notice.ts`（移除）、`extension/hooks/test/approval_timeout.mjs`、`extension/hooks/test/conversation_title.mjs`、`server/app/review_presets.py` 和 `server/tests/test_review_presets.py`。
- CodeArts Hook 继续等待 Hub 审批并重放许可，取消重复的系统弹窗。活动栏承担原生审批入口。Hook 同步宿主聊天标题，以绑定时的稳定会话 ID 保留已有预设。
- 侧边栏增加待审批和被拒卡片、被拒时间标签、会话最近使用时间、六档选择与悬停说明。当前 CodeArts 可随右侧已绑定聊天切换；其他宿主可手动选择会话。Hub 提供最近使用时间，并支持返回右侧重新打开的历史会话。
- 真机隔离环境中确认原生审批后一次性授权被消费并成功写入样本。后续在 CodeArts 中切换两条历史聊天，左侧标题和严格度随之变化。一次执行凭证不匹配造成的绑定 401 已通过同步测试执行凭证并重载实例恢复。
- 「最松」继续执行任务级规则。隔离样本的工作区为只读，所以文件写入仍需审批；验证被拒后放行时，使用有显式拒绝规则的目标。
- 发布和验收使用同一版 Hub、执行 Hook 与 IDE 侧边栏。侧边栏包版本为 0.2.2，本地构建产物不入库。Web 测试令牌取自当轮本机连接文件，生产使用部署配置注入的管理令牌，详见 [Web 控制台访问令牌](../README.md#4-web-控制台访问令牌)。

## [2026-12-11] DSH 插件安全加固上报侧（T15/T16/T21/T22/T23）

- 提交时间：2026-12-11（本地，未提交；本轮只改 `extension-dsh/`）。
- 人员：dsh（插件上报侧）；依赖 codex（`SX-15/SX-16/SX-21/SX-22`）与 codearts（`CA-*`）按同一契约联调。
- 修改文件列表：
  - 新增 `extension-dsh/src/operation.js`：三段共用的 `operation_id`（`call_id` 或按 `exec` 生成的稳定 id）+ 执行结果段"只报一次"的记账（`WeakSet`）。
  - 新增 `extension-dsh/src/hooks/write_snapshot.js`：写前文件快照采集（只读、超限/二进制/目录/不可读如实标状态）与回滚写回（摘要自洽校验、冲突校验、读回复验、原子替换、幂等 noop、显式 remove）。
  - 新增 `extension-dsh/src/hooks/rollback.js`：接收服务端 `rollback*` 指令并写回的唯一入口（要求 `triggered_by`；无指令零改动），回执带逐项结果，另发 `file_edited{rollback:true}` 审计事件。
  - 修改 `src/hooks/observability.js`：`message_added` 改为上报**消息追加序号**（`sequence`，仅消息 +1）+ `source_seq` + `sequence_semantics`；`report_body` 声明进 `session_start`；观测段补 `operation_id/target/write_intent`；`fs_write_intent` 携带写前内容与 `content_digest`；`tool_result` 补 `operation_id/state/target`；新增 `reportToSession`。
  - 修改 `src/hooks/intercept.js`：许可段/审批事件带同一 `operation_id`；所有"工具未执行"分支（Hub deny、拒绝、超时、取消、重放未放行、确认失败、离线兜底拒绝、未绑定、path 缺失）**如实补报** `tool_result{state:'not_executed'}`，且不伪造成功。
  - 修改 `src/hub_client.js`：`hello` 增 `report_body` + `data_source{report_body,source}` 与 `capabilities.rollback/write_snapshot`；`permit_request` 增 `operation_id`；`instruction_ack` 支持逐项结果明细（`result/operation_id/path/content_digest/noop/removed`），未认领指令如实回能力不支持。
  - 修改 `src/index.js`：新增配置 `reportSnapshots/snapshotMaxBytes/rollbackRestore/rollbackRequireTrigger` 与 `reportBodySource`；装配 `installRollback`（下行指令委派）；启动日志打印数据源/快照/回滚声明；`apply()` 返回值增 `runtimeId`（排障/测试用，非契约）；版本 `0.4.0`。
  - 修改 `src/protocol.js`：新增 `REPORT_BODY` / `SEQUENCE_SEMANTICS` / `DATA_SOURCE_SOURCE` 常量。
  - 新增 `extension-dsh/test/security_hardening.mjs`：离线自测（假 Hub + 假 WebSocket + 真文件）覆盖 T15/T16/T21/T22 全部字段与"零自动改动"红线。
  - 修改 `extension-dsh/test/e2e_hub.mjs`：新增 `[7.8/8]` 安全加固字段断言；按服务端现行 `E_SESSION_RUNTIME` 门控与"所有工具都经许可、名单外不按命令纳管"对齐存量断言；兼容审批路径改用旧式会话验证。
  - 修改 `extension-dsh/{README.md,cordis.patch.yml,package.json}`：字段口径/配置/测试命令/已知限制与版本号同步。
  - 追加 `docs/handoff/COLLAB_LOG.md`（给 codex 的下发帧与落库口径、给 codearts 的字段对齐、回归证据与待办）。
- 修改/增加的功能（本次采用的架构与成果）：
  1. **序号语义（T15）**：把 `message_added.sequence` 从"宿主源事件序号"改为**消息追加序号**（每会话从 1 单调 +1，非消息事件不计数、重复消息不重复计数），源事件序号降级为 `source_seq`（仅追溯）。成果：e2e 在"3 条消息 + 工具/状态事件穿插"下 `sequence=1/2/3`、**未触发服务端 `E_SEQ_GAP`**。
  2. **数据源策略（T16）**：`reportMessages` 开关与声明**同源**——`report_body=on/off` 同时出现在 `hello` 与 `session_start`，`message_added` 上再带一次；关态不发正文（不假装有数据），由服务端判"无数据不可验证"。
  3. **操作账本（T21）**：以"同一次工具调用 = 同一 `operation_id`"为唯一线索，三段（观测/许可/结果）由插件侧统一；执行结果用 `state∈{success,fail,not_executed}`，**被拦也要如实报"未执行"**（宿主不会为被拦工具派发结果事件），并用 `WeakSet` 保证结果段只报一次、不被后续 `tools/result` 改写成成功。
  4. **回滚（T22，跨机）**：写前在观测层**只读**采集目标文件内容并随 `fs_write_intent` 上传（服务端为快照主来源）；回滚写回抽成独立模块，**只认服务端 `rollback*` 下发**（无指令零改动），校验链为"内容↔摘要自洽 → 冲突前置摘要 → 写回 → 读回复验"，超限/二进制/冲突/缺触发主体一律不写；幂等 noop；新建文件只在显式 `remove:true` 时删除。
  5. **语义判定输入（T23）**：消息流即判定输入，正文由 T16 开关决定；插件不新增判定逻辑。
  6. **测试可复现**：新增离线自测（无 Hub 依赖）+ e2e 新增字段断言段；`node test/e2e_hub.mjs` 连续两次退出 0（隔离 DB + 本机 Hub），`approval_flow` / `consistency_matrix` 全绿。
- 未验证 / 不宣称：
  - **跨机回滚闭环未联调**（服务端 `SX-22` 候选/编排/下发未交付）：插件侧只验证了"上传快照 + 收到下发后写回并校验哈希"，不得宣称回滚链路已闭环。
  - `report_body=off` 时服务端"降级不假通过"属 `SX-16`；插件只负责如实声明。
  - 真机未复验（需重启 DSH 安装 0.4.0 后按批次 C 复跑）。
  - 发现一个既有设计问题（**未改行为，记 COLLAB_LOG 待裁决**）：带 `runtime_id` 的会话在存在 Hub 审批单时 `hubRequired` 会跳过宿主审批 seam/终端 answerer，生产配置下人工在宿主点"批准"会被忽略直到 Hub 结论或超时。

## [2026-12-11] Codex · Hub 与网页安全加固（T15、T16、T21、T22、T23）

- **完整性**：Hub 在事件事务内保存消息序号对账和数据源声明。带 `sequence_semantics=message_append` 的报告按每个会话的上报端区分乱序与缺失，旧客户端标注序号语义降级。`/verify` 延续原有 Merkle 重放和鉴权，空根与仅摘要数据均返回降级且未通过。控制台展示等级、原因和双端策略不一致提示。
- **操作账本**：观测、许可和执行结果分别入账，并引用原审计记录。许可关联现有审批单。查询依据这三段证据推导四态，缺少执行结果时保留未知，明确拒绝或取消时可判未执行。控制台支持展开证据与分页。
- **文件回滚**：Hub 接收插件快照并按摘要校验，正文单独存储。回滚下发针对原上报 WebSocket，要求宿主声明写回能力并提供与同一文件关联的写后 SHA-256。控制台提供整串、勾选和管理员折叠的整会话双确认。回执须验证操作标识和恢复摘要，超时或重启记为未确认。勾选项和后续改动冲突时保留文件原样。通用 `/control` 拒绝回滚动作。
- **回滚联调边界**：DSH 的样本工具结果仍需补报目标文件写后摘要。CodeArts 已有 HTTP 上传入口，安全写回仍需绑定到原宿主连接并对齐 `rollback_restore`、前置摘要校验和写后回执。原本不存在的文件需宿主提供带前置校验的删除能力。CodeArts Checkpoint 补充来源待宿主对接。真实 ECS 到宿主的回滚联调待上述证据齐备后验收。
- **语义告警**：新入账消息由后台队列判定。网页支持查看来源、降级、筛选、已阅、忽略及关联操作。告警存储固定脱敏摘要，处置留存主体和历史。华为云适配器调用 MaaS 的 OpenAI 兼容接口，默认最长 2 秒，失败进入内置规则。可将 `AGENTGUARD_SEMANTIC_ALERTS=0` 注入 Hub 进程以停用新增判定。
- **华为云接入**：在 MaaS 控制台开通模型并获取该模型的 OpenAI 兼容完整调用 URL、模型 ID 和 API Key。在 ECS 上向 Hub 服务注入 `AGENTGUARD_MAAS_ENDPOINT`、`AGENTGUARD_MAAS_MODEL` 和 `AGENTGUARD_MAAS_API_KEY` 并重启。启用后会向所配置的服务发送有限长度、经过敏感模式过滤的上下文片段。模型列表和区域以部署控制台为准。可用无敏感数据的样本验证告警来源为华为云 AI。当前仅有本地降级链路与模拟判定器验证，实际 MaaS 验收需要部署凭证。[华为云 MaaS OpenAI 兼容接口](https://support.huaweicloud.com/model-call-maas/model-call-021.html)

### 同日补充 · CodeArts 构建 cc3c22e927d4 联调

- CodeArts 已改用同一 WebSocket 上报快照与写后摘要，并实现 `rollback_restore` 和回执。Hub 接受会话开始事件中的嵌套数据源声明。未带路径的写后摘要仅在同一连接、会话和操作的快照可唯一定位文件时关联。匹配原指令的宿主补充回滚事件按 `rollback_result` 入账。
- 构建 Hook 后运行 `node server/tests/codearts_security_e2e.mjs`，测试用真实 loopback Hub、独立 SQLite 和临时样本文件验证三段对账、冲突保留原样、写回原 SHA-256、空会话降级和内置规则告警。`0.1.0+cc3c22e927d4` 通过。实际 CodeArts IDE 至 ECS、在线 MaaS、删除与 Checkpoint 仍待验收。

## [2026-12-12] Codex · 空间模式上线与安全加固验收

- 提交时间为 2026-12-12（北京时间），提交人 Codex。涉及 `server/app/`、`server/web/`、`server/tests/`、`server/pyproject.toml`、`extension/hooks/`、`extension/ide/`、`extension-dsh/`、`README.md`、`docs/DEVELOPMENT.md` 及新增的 `docs/RELEASE_HANDOFF_2026-12-12.md`。
- 服务端增加空间模式入口、成员凭证与工作区登记。成员数据与连接分别隔离，组织管理员可按组内成员审查、签发与停用凭证。网页登录后进入待处理清单，按工作区确认、审批和告警组织。
- Hub、CodeArts 和 DSH 接入消息序号、正文策略、操作三段账本与写回回执。账本的许可关联实际使用的审批，回滚候选与执行共用版本检查。DSH 写成功时采集实际写后摘要，CodeArts 等待许可期间暂存已关联的失败终态。
- ECS 完成新空间切换和私人空间首次登记。A–F 验收已收口，含华为云在线与降级对照、C3 实际 IDE 至 ECS 失败回执、D8 隔离 WSS 异常摘要拒写。D8 测试入口已移除，正式服务健康检查通过。
- 提交前服务端全量 161 项通过，并单独复验账本目标不一致用例。CodeArts Hook 11 项回归、IDE 侧栏和 C3 本机隔离 Hub 联调通过。DSH 审批、安全加固、启动配置和 12 个双端命令一致性样本通过。
- [公开交接文档](RELEASE_HANDOFF_2026-12-12.md) 记录三端对接、升级与回滚、证据范围和后续覆盖项。

## [2026-12-12] Codex · 补登队伍任务卡与认领范围

- 提交时间为 2026-12-12（北京时间），提交人 Codex。新增 `docs/TASK_CARDS.md`，更新 `README.md`、`docs/DEVELOPMENT.md`、`docs/RELEASE_HANDOFF_2026-12-12.md`、`.codeartsdoer/specs/permission_ux/CONTRIBUTION_GUIDE.md` 和 `.codeartsdoer/specs/permission_ux/tasks-backlog.md`。
- 对应代码提交 `04e6df0`。已验收存量卡 T15、T16 和安全加固新增卡 T21、T23，INT-00 按 A–F 范围收口。T22 已验证已存在的 UTF-8 文件跨机恢复，整卡为部分完成。各分端卡和证据在[队伍任务卡交接](TASK_CARDS.md)登记。
- 补登已交付的空间模式新卡 T24（空间与凭证隔离）、T25（工作区登记与待处理首页）、T26（CodeArts 切换空间与会话识别）。新增待办子卡 T22-1（新建文件的跨机回滚）、T22-2（CodeArts Checkpoint 补充快照）、T24-1（生产组织空间跨成员演练）。
- 仓库入口串联任务卡交接、贡献指南和基线任务索引。开工前核对认领记录，部分完成的功能按待办子卡接续。本次提交更新协作文档，验收证据沿用已发布交付记录。


## [2026-12-12] Codex · T08 共享资源、任务契约与分级证据核验

- 记录时间为 2026-12-12（北京时间），实施人员 Codex；本次提交日期为 2026-12-13（北京时间），分支 `nod1fk`。开发比较基线为本轮开始时本地最新提交及当时已拉取的 origin/main 提交 `4a9cf36`。采用单 worker Hub、组织或私人空间内共用的内存 LeaseStore、SQLite 资源登记，以及成员各自的权限和审计库。
- 两端文件操作先申请独立调用租约再请求许可，审批等待释放，批准后重新申请并重放。操作结果及失败路径释放并等待回执；重复 Hook 注册共享同次许可和租约。沿用冲突直接拒绝、30 秒 TTL，心跳仅续约当前连接持有的调用。DSH 写前快照在租约与许可通过后采集。
- 新增共享存储及挂载登记。可信适配器读取 Windows 盘符/UNC 来源或 Linux 内核挂载信息，首次观测的 SMB/NFS 挂载进入待核验，管理员确认共享存储、大小写语义和导出子目录后生效。共享键包含空间、存储和存储内相对路径，本地键包含空间、设备安装标识和规范路径。设备随机密钥保存在用户目录的 `.agentguard/device-key`，Hub 仅保存其摘要。成员凭证认证与设备安装标识共同参与接入；挂载确认依赖可信适配器与管理员核对。
- 共享租约申请前复用当前成员的任务权限进行只读核验，正式许可仍由原审批与一次授权状态机处理。执行前重新验证租约归属、绑定状态、挂载来源与版本。客户端按会话保留已读取/写入的摘要，旧版本写入被阻止，重新读取后可继续。普通文件以内容摘要、目录列表以名称清单摘要核对，首次未读取的目标以本次调用前状态作比较。
- 修改文件包括 `server/app/hub.py`、`lease.py`、`spaces.py`、新增的 `shared_resources.py`，`server/web/api.js`、`work_queue.js`；`extension/hooks/src/hub_client.ts`、`index.ts`、`tool_call_once.ts`、新增的 `resource_identity.ts`；`extension-dsh/src/hub_client.js`、`index.js`、`hooks/intercept.js`、`hooks/observability.js` 及由 TypeScript 生成的 `resource_identity.js`。调整两端审批、安全加固、重复调用与空间切换测试，新增资源身份测试及 `server/tests/test_shared_resources.py`、`shared_resources_e2e.mjs`，扩充 `codearts_security_e2e.mjs`、`test_hub_protocol.py`、`test_lease_identity.py`。同步 README、DSH README、任务卡和本记录。
- 服务端冻结代码后的最终全量回归为 215 passed、1 项 Starlette 依赖弃用警告，耗时 462.21 秒。新增核验专项覆盖事实缺失/冲突、空白与伪引用、校准样本、责任主体、语义与业务双要求、模型并发预算、旧回复失效、组织正文限制、一次授权隔离和旧任务回执排除。Hook 12 项回归、IDE 侧栏替身、DSH 审批及安全加固测试、网页流程替身通过。隔离 Hub 输出 `LIVE_EVIDENCE_VERIFICATION_PASS`、`CROSS_HOST_FILE_LEASE_PASS`、`CODEARTS_SECURITY_E2E_PASS`；前序空间资源联调输出 `SPACE_RESOURCE_VERSION_E2E_PASS`。覆盖源/目标分别审批、锁冲突及释放、受锁保护的回滚与实际文件补证。模型 HTTP 协议和分级判定使用替身测试，未调用真实云模型测量语义效果。
- 验证范围包括真实本机客户端/文件/回环 Hub、合成的跨系统网络挂载声明和 Linux 挂载表样本。实际 CodeArts IDE 与 DSH 的共享盘跨机演练仍对应 M02/T24-1。当前共享身份以存储内路径表示，稳定文件 ID、改名追踪、跨存储别名、多 worker 共享协调和存储端原子条件写入需后续适配。具体证据有效期、复核预算、成果依赖及保留标准由团队确认。
- 追加任务契约与权限成本规划模块，沿用本条相同的本地提交和远端比较基线，不另建个人简报。采用不可变版本契约、显式权限资源单元/覆盖范围、有效授权时间并集、Pareto 筛选和类别/操作权重。比较先核对输入版本、交付要求及授权上限，经人工复核工具链可行性后评分，提供逐项成本、单因素权重及预计持有时间敏感性结果。没有默认业务权重、人工质量通过分数或最长授权期限，均由责任人显式确认。
- 新增 `server/app/planning.py`、`planning_api.py`，修改 `main.py` 挂载路由和 `audit.py` 的任务删除级联。沿用成员运行时隔离和原执行鉴权。执行主体仅能为本人已绑定的任务读取规划上下文、估算成本、提交候选和执行证据，不能自批可行性或验收。权重及契约以新 ID 保存，人工方案对按案例固定校准/留出分组，禁止留出标签参与权重校准，排序一致率按案例平均；实际验收率的分母保留失败及待复核尝试。
- 实际结果验证检查上传输入的 SHA-256、交付物格式及 JSON 精确值/数值容差，开放质量按固定量表人工复核。常规规划保留摘要、检查结果、来源核实和复核主体；显式启用下述证据核验时另保存所选成果/事实片段及引用，原文件由团队保管。初始状态、宿主确实执行该路径及实际授权区间仍由验收人核实；实际区间以 `reported_manifest` 与预计成本分开记录。仅两条路径在同一契约下分别执行并通过验收时，才列出契约内等价候选。规划选择不会创建执行权限。
- 新增 `server/web/planning_page.js`，修改 `app.js`、`api.js`、`index.html`、`styles.css`，控制台新增 `/ui/#/planning` 入口。支持契约/候选导入、空白权重表、人工复核、方案对标注、比较、执行证据上传及验收。新增 `server/examples/planning/` 的输入、初始状态清单、契约与窄/宽路径示例，新增 `server/tests/test_planning.py`、`planning_page.mjs`；README 和任务卡同步记录使用方式与交接范围。
- 同轮修复全项目审计的 9 项问题。服务端正式文件许可校验租约的连接、会话、规范目标、读写模式和调用 ID，裁决后再次核验；共享根拒绝空挂载证据，停用绑定可恢复且已批准绑定不能更换锁键。回滚管理权限与执行凭证分离，并沿用组织回滚策略；回滚加入共享写锁竞争，两端宿主写回前核验真实路径、父目录和服务端预留租约。DSH 移动/重命名对全部目标取得租约并预检权限，分别完成审批后执行，失败路径释放已取得的租约。Linux 未识别文件系统按不支持处理。Hook 的环境凭证绑定到空间配置或 `AGENTGUARD_URL` 所确定的可信地址，远程要求 HTTPS/WSS、REST 拒绝重定向。
- 审计修复另修改 `server/app/file_rollbacks.py`、`extension-dsh/src/hooks/rollback.js`、`extension/hooks/src/runtime_config.ts`、`rest_client.ts`，新增 `server/tests/test_security_boundaries.py`，更新 `test_permission_reviews.py`、`test_review_presets.py`、`test_command_approval.py`、`test_security_hardening.py`、`test_spaces.py` 和两端测试夹具，使原业务用例按当前协议申请租约及人工发起回滚。资源身份采集 JS 与 TypeScript 编译产物保持一致，Hook 本地构建为 `0.1.0+05c23327db75`。修改文件空白检查和脚本语法检查通过。具体场景权重、质量量表和初始状态核实交由团队，未部署云端、未打 VSIX；本次提交排除 `output/`，该目录仅保留本地。
- 同条增补分级证据核验。契约可显式声明必需事实、有效期、影响场景、固定语义问题、生成模型身份、复核预算及责任主体。新增 `server/app/verification.py`、`verification_api.py`，修改 `planning.py`、`planning_api.py`、`config.py`、`main.py`、`audit.py`；建立核验案例、动作历史、不可变校准版本和固定案例分组。缺失或过期事实向宿主文件、授权账本、操作账本或经责任人核实的原始来源补证；未知/冲突结果暂停验收，不自动重放实际操作。旧任务的回执不作为重绑会话的新任务证据。
- Hook 和 DSH 增加 `evidence_read` 能力及固定 `verify_file` 只读指令。补证经过持续读权限、规范资源身份、工作区与真实父目录检查及共享读租约，校验宿主回执的摘要和字节边界；不借用或消费原工具的一次性授权。文件读取限 1 MiB、正文限 8 KiB；读前后检查文件身份、大小及修改时间。语义片段取自实际上传产物，支持 JSON 字段与 UTF-8 文本/Markdown，超限不截断后放行。内容访问受组织策略约束。
- 独立验证器使用另行配置的 `AGENTGUARD_VERIFIER_ENDPOINT/MODEL/API_KEY`，要求 HTTPS、任务级内容处理许可和不同的生成/验证模型身份。固定问题与来源作为隔离请求，常见凭证模式脱敏；引用逐字核实，空白、伪引用或未解决分歧不能自动通过。补证与模型次数在事务中预留，相同事实不重复询问模型，超时/中断转责任人；事实指纹变化使旧人工结论和模型回复失效，验收提交前再次核对。业务口径与语义要求同时存在时分别满足。人工核验仅处理当前成果，不能扩大执行权限或覆盖明确禁止项。
- 校准按场景和独立模型版本分组，计算错误放行率、人工升级率与单侧 95% Wilson 上界，校准/留出组均达到责任人设置的样本量和错误上限后，才允许引用该版本自动通过语义检查。未配置有效版本时由指定责任人决定。具体数值、责任分工、证据保留、模型内容许可和真实标注样本由团队提供，不代定业务阈值。
- 新增 `server/web/verification_panel.js`，扩展任务规划页、API 错误提示和 `server/examples/planning/verification-policy.json`。网页在执行结果内显示补证/冲突/模型/人工原因、预算、来源、引用及历史，支持责任人选择和原始证据登记。新增 `server/tests/test_verification.py`，扩充 `test_hub_protocol.py`、`planning_page.mjs`、两端资源身份测试和 `codearts_security_e2e.mjs`。最终构建真实双端联调输出 `LIVE_EVIDENCE_VERIFICATION_PASS`，覆盖实际源文件证据、人工等待期间版本变化后的验收阻断及复查。

## [2026-12-13] Codex · 终态验收、T22-1 与全任务卡开发收尾

- 记录时间为 2026-12-13（北京时间），实施人员 Codex，分支 `nod1fk`；本轮比较基线为本地最新提交 `e3c93aa`。本次工作未拉取远端，沿用本地已记录的远端状态，不宣称远端实时差异。采用现有不可变任务契约、成员/空间授权、原宿主 WebSocket 写回和空间共享租约架构。
- 修改文件：`server/app/verification.py`、`planning_api.py`、`file_rollbacks.py`、`audit.py`、`hub.py`；`server/web/verification_panel.js`、`security_pages.js`、`api.js`；`server/tests/test_verification.py`、`codearts_security_e2e.mjs`、`planning_page.mjs`，新增 `server/tests/test_t22_new_files.py`；同步 `README.md`、`docs/TASK_CARDS.md` 及本记录。
- 操作核验新增显式 `expected_states`，只接受非空、无重复的 `success/fail/not_executed` 列表。新契约缺少该字段返回 `422 E_VERIFY_EXPECTED_STATES`；旧契约仍可读取，但进入等待负责人配置状态，须创建新契约版本。终态不符返回修订，未知或矛盾结果返回对账，人工与模型结论不能覆盖。事实充分性与任务成果是否满足分别判断，不代替任务负责人选择可接受终态。
- T22-1 快照分为 `present/missing/unavailable`。只有工作区内明确报告不存在且无矛盾内容/摘要的快照可恢复为不存在；旧库迁移保留已校验空文件为存在，空缺数据保持不可用。同一操作同一资源的有效快照矛盾时禁止回滚。候选返回恢复动作和状态，整会话确认返回预计移除文件数，网页明确提示删除新建文件，处置权限与服务端管理角色一致。
- 恢复不存在时，Hub 向原宿主发送 `remove:true` 和当前摘要约束，复用管理员触发、组织回滚策略、文件版本连续性、共享写租约和幂等记录。只有匹配原指令/操作/连接、明确 `removed:true` 且无内容摘要的成功回执才完成；未确认不写完成标记并保留租约至 TTL。原文件内容回滚链路继续复用。
- 本机隔离 Hub、真实 CodeArts Hook 与 DSH 适配器输出 `T22_NEW_FILE_BOTH_HOSTS_PASS`、`LIVE_EVIDENCE_VERIFICATION_PASS`、`CROSS_HOST_FILE_LEASE_PASS`、`CODEARTS_SECURITY_E2E_PASS`。新建文件确实移除，当前摘要冲突时保留文件，重复请求不再次执行。网页流程替身输出 `PLANNING_PAGE_WORKFLOW_PASS`，DSH 安全加固回归通过；服务端专项覆盖旧契约、错误终态阻止实际验收、空文件、迁移、连续编辑、权限、快照矛盾、租约竞争、宿主离线及不完整回执。最终服务端全量回归为 `239 passed, 1 warning`，耗时 497.51 秒，警告为既有 Starlette TestClient/httpx 依赖弃用提示；使用独立临时数据库，关闭云模型调用。修改脚本语法检查及 `git diff --check` 通过。
- 人工决策保留：由任务负责人声明各项可接受终态，旧任务是否迁移到新契约由负责人决定；业务权重、成果标准、风险阈值、复核预算及组织回滚授权保持原配置。本轮未部署、未打 VSIX；开发提交按本条末尾授权收尾。T22-1 服务端已接通，本机双端联调不替代受控 ECS 至真实宿主跨机验收；T22-2 Checkpoint 按用户确认暂缓，待宿主接口资料。`output/` 保持本地原样。
- 用户要求继续完成全部任务卡后，核对 T01–T20、B01–B17、M01–M09 和安全加固/空间子卡。新增 `docs/TASK_ACCEPTANCE.md`、`docs/DELIVERY_RUNBOOK.md`，更新 `docs/TASK_CARDS.md`、`README.md` 和 `.codeartsdoer/specs/permission_ux/ROADMAP_ALIGNMENT.md`；保留旧规划事实坐标，当前完成范围与终版验收条件单独标明。
- T12 采用受信操作员 MCP 到既有 Hub REST 的桥接架构。新增 `server/app/mcp_approvals.py`，修改 `mcp_server.py`，新增 `test_mcp_approvals.py`。提供待审批列表，显式管理开关和独立凭证才注册批准/拒绝；每次写操作先确认服务端管理角色，变更复用原审批状态机，Web/MCP 并发先到者生效。配置 Hub 凭证时，原审计/快照/报告读取也经过同一成员作用域；无凭证保留本机只读兼容。远程要求 HTTPS，拒绝地址内凭证/路径与重定向，工具参数不接受令牌，拒绝写入留本机管理审计。
- T17 新增 `server/app/deployment.py`，修改 `main.py`、`spaces.py`，新增 `test_deployment.py`。启动时用操作系统文件锁保护独立数据库/空间登记库，拒绝同库第二进程及明确多 worker 配置；退出由系统释放锁，保留锁文件以避免删锁竞争。`/health` 返回单进程模式、SQLite/内存状态类型、实例标识及无分布式协调声明。携带期望实例标识的 HTTP/WS 请求落到其他实例时拒绝，不修改运行态。此守卫用于本机持久盘，不作为分布式锁。
- 修复 `extension-dsh/src/index.js` 的实际装配遗漏：写前快照回调原来误传给回滚模块，现传入 `installIntercept`，在租约及许可均通过后、实际写入前采集。`extension-dsh/test/e2e_hub.mjs` 验证完整插件装配的快照、摘要、候选和真实回滚；超时重试用例补上当前协议要求的独立调用租约，不放宽服务端许可约束。
- M04/M05/M06/M07/M08/M09 的工程交付增加 `tools/Start-Hub.ps1`、`verify-release.mjs`、`demo.mjs`、`space-acceptance.mjs`、`with-test-hub.mjs`、`stop-child.mjs`。提供本机空间/split 启动与依赖检查、隔离 Web 演示、逐项构建与回归、实际适配器双轮联调及代码/构建哈希 manifest。既有 DSH 联调脚本由专用临时 Hub 托管，不连接默认端口上的现有服务；修正 Windows Python 启动器子进程退出与锁文件清理，两个服务端联调脚本同步使用受控子进程树停止。
- T24-1 API 脚本默认启动独立空间 Hub，覆盖同组成员隔离、跨空间拒绝、管理员代审、本人操作受组策略限制、幂等与撤销凭证关闭现存连接。线上模式须由部署者显式提供地址、bootstrap 凭证并确认创建专用测试空间，不改已有组织。当前本机输出 `LOCAL_ORGANIZATION_API_PASS`；尚未运行生产模式。真实 CodeArts/DSH 界面、实际共享盘、ECS 升级和最终版本冻结按运行手册接续，不由本机自动化虚报整卡验收。
- 全任务卡收尾后的完整验证 `node tools/verify-release.mjs --full --repeat` 输出 `ENGINEERING_CHECKS_PASS`，服务端最终 `253 passed, 1 warning`，耗时 529.65 秒（既有 Starlette 依赖弃用提示）。Hook 构建仍为 `0.1.0+05c23327db75`。12 项 Hook 回归、IDE/网页替身、DSH 回归、12 项双端命令矩阵、两轮 DSH 完整装配/CodeArts-DSH 联调/空间资源版本联调及组织 API 演练通过。记录位于本地 `server/data/acceptance/2026-12-12T21-07-46.090Z-d22aa657/manifest.json`，不纳入版本库。随后仅增加 Demo 对照样本及 IPC 退出处理并单独复验，输出 `DEMO_DENIED_TAMPER_AND_CLEANUP_PASS`；未改变服务端或插件运行逻辑。运行脚本的两种模式分别输出 `START_SCRIPT_SPLIT_PASS`、`START_SCRIPT_SPACES_PASS`，核对本机服务启动、健康与鉴权。本次按用户授权提交并推送当前开发变更至 `origin/nod1fk`，提交比较基线为 `e3c93aa`，提交时间为 2026-12-13（北京时间），提交人员 Codex；不创建终版发布 tag，真实环境验收与最终冻结保持待执行。排除 `output/`、运行数据及本机配置，`output/` 未改动。

### 2026-12-13 协同中心初赛设计（Codex，文档）

新增[产品与实现设计](COLLABORATION.md)和[任务卡及验收脚本](COLLABORATION_TASKS.md)。拟复用单 Hub、SQLite、会话与工作区，将协同划分为任务、请求、成果及关系分析四个模块。COL-01 先验证双端会话绑定和实际消息处理。本次只登记方案，未实现或验收运行功能。
补充第六轮决策 29–32。新增 COL-11 至 COL-14 及 S7 至 S10，覆盖用户选择 CodeArts 主导、接收方确认委托、公共规范与独立协作 Skill。仅更新设计与验收计划。

### 2026-12-13 协同中心本机开发版（Codex，COL-01 至 COL-14 部分）

单 Hub 内按两会话配对，SQLite 保存任务组、消息和版本。新增独立 stdio MCP、CodeArts 协作 Skill、DSH 可选通知、Web 总览及隔离演示。已接通委托、请求、交付、直接采用与待复核、字段差异、规则提醒及确认后模型建议。见[运行及边界](COLLABORATION_LOCAL.md)。

服务端全套 255 passed（539.88s，运行期间继续开发）；后续最新协同专项 3 passed，含双 stdio 子进程回环、演示种子与模拟模型。Node 页面替身、DSH 提醒、审批、安全回归通过。一致性首次未启动 Hub，改用 tools/with-test-hub.mjs consistency_matrix 后 12 项一致。未做真实 IDE、浏览器视觉、线上模型或 ECS 验收，未提交及部署。

### 2026-12-13 初赛双端模拟生产候选版（Codex）

增加同主体同目录的宿主候选发现、任务阶段及可下钻依赖、inputs 多级复核和专项回归。node tools/verify-release.mjs --full --repeat 完成 30 组工程检查，服务端 257 passed，证据目录 server/data/acceptance/2026-12-13T11-18-36.823Z-5fd0ec43。代码树 f091e0a1ad7c9cefba6585c6e46a8732afcb1e46a4b151bdc8c02a480afdb61a。该目录内 ecs.zip、clients.zip 均已独立解压并检查加载，摘要见 SHA256SUMS.txt。按用户安排由用户部署，未连接 ECS，未提交。工程回归通过不代表真实宿主或生产验收；按[模拟生产清单](COLLABORATION_ECS.md)集中复测后统一修订。
