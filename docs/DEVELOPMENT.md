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