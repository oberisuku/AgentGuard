# 项目简报 · n-od1fk

更新日期：2026-12-03。

## 1. 项目定位

**使智能体在不可信上下文、状态异常、多智能体协同冲突等复杂环境下，仍然能够安全、稳定、可靠地完成任务。**

## 2. 赛题与三个创新点

参赛方向：华为 ICT 创新赛赛题一「基于华为云产品打造 AI 创新应用」。

1. **可信状态溯源与动态授权**：记录任务、上下文来源、状态版本与用户授权，根据任务确定文件和操作权限，在执行前校验，防止不可信信息诱导越权。
2. **异构智能体可信状态迁移与一致性协同**：在 CodeArts、DSH 等智能体之间交接任务、权限、文件版本和测试证据，通过资源协调与版本校验处理共享状态和文件修改冲突。
3. **基于行为轨迹的鲁棒性评估与自适应增强**：分析执行轨迹，定位异常原因与关键失效步骤，进行分级验证和受控恢复，通过对照实验评估安全任务完成率、恢复效果及运行开销，并据此改进策略。

## 3. 核心功能

1. **可信状态与授权**：关联用户任务、权限上限、上下文来源、文件版本、行为事件和验证证据；先建立用户配置与确定性规则基线，再研究模型辅助的文件级权限建议。
2. **受支持动作的执行前校验**：在宿主开放的动作边界检查权限，拒绝越权操作或申请用户确认，保留审计依据。
3. **异构 Agent 协同**：统一事件记录与任务状态，通过租约、资源预约和版本校验减少共享文件冲突，交接任务、权限、来源、版本及测试证据。
4. **可信快照与受控恢复**：确认恢复目标、保护其他参与者的有效修改，恢复后重新验证任务与权限再续行；自动恢复属于后续研究。
5. **评估与展示**：同步准备可复现任务集、标注和基线，再完善异常归因、云端部署与 Web 展示。

## 4. 架构 / 我的主张

- **目标架构**：CodeArts 扩展 / DSH 原生插件 → 本地安全控制组件 → AgentGuard Hub；MCP 暴露已授权服务，Web 平台展示状态、权限、审计与评估结果。现有仓库尚未完整实现这一架构。
- 本地负责敏感操作执行与必要的安全兜底；Hub 统一协调策略、身份、任务、资源和审计，先本地联调，再部署华为云 ECS，按需引入 RDS / Redis。
- 目标数据边界：敏感源代码、凭据及完整会话默认留在本地，云端仅接收必要状态、完整性证明及脱敏审计。该目标还需与现有消息上报实现核对。
- **权限边界**：用户确定权限上限，授权 Agent 只生成建议，确定性策略引擎审核后形成有效权限；项目文档、工具反馈和执行 Agent 的自由文本不能直接成为新增权限依据。
- **完整性边界**：Merkle 树证明可观察状态的一致性，不能单独判断语义污染、信息可信性或修改意图；合法更新应生成新版本。
- **接入边界**：A 观测、B 执行前校验、C 协作式暂停与恢复分别验收；MCP 不等于获得宿主监控或拦截能力，文件旁路观测不承诺严格互斥。
- 文中的“授权 Agent / 执行 Agent”是产品运行时角色；下文“CodeArts 开发 / Codex 审查”是研发工具分工，两者分别设计。

## 5. 当前进度

当前判断：**核心原型可运行，CodeArts 已有部分执行前拦截，DSH 已完成 A 档观测；任务绑定权限（创新点一）最小闭环已单测通过，完整授权、协同与恢复闭环仍待建设。**

| 模块 | 当前依据与状态 |
|---|---|
| Hub | 已有事件接收、规则评估、SQLite 审计、快照、`/verify`、许可、控制发送与基础租约；WS 冒烟脚本已就绪且语法通过，实机联调待补 |
| CodeArts | 已实现部分命令 / 写操作许可与消息上报；负责人简报记载真机拦截通过，本轮未重做宿主真机验收；尚未接入写操作租约 |
| DSH | A 档观测已有真机通过记录；本轮模拟宿主联调完成握手并落库 11 条事件；B 档审批链、C 档暂停恢复尚未接入 |
| 上下文完整性 | 有 Merkle 与重放校验；DSH 缺 `message_added`，CodeArts 尚未上报 `expected_prev_root`，不能认定完整链路已验收 |
| 恢复与协同 | `/rollback` 当前仅标记可信快照，文件恢复依赖 CodeArts Checkpoint；两端租约协同、可信状态交接尚未闭环 |
| 任务绑定权限 | 新增 tasks/权限/授权/绑定四表 + `PermissionService` + L5 裁决层 + 5 个 REST，最小闭环（创建任务→配权限→绑会话→越权 deny→追加授权放行）已单测通过；WS 实机联调待补 |
| 扩展目标 | 双智能体动态授权、完整状态溯源图、异常归因、自适应验证、系统评估和 Web 平台尚待实现与验证 |

本轮审查待交开发侧处理：

- ~~DSH 联调脚本仍断言所有审计记录为 `ok`，与主动测试 `rm` 被拒后产生的 `block` 记录冲突，导致脚本退出码为 1。~~ ✅ 已修复（2026-12-03）
- ~~租约仅保存单个 owner，已复现多个读者情况下过早允许写入的问题。~~ ✅ 已修复（2026-12-03）
- ~~Hook 上报的小写 PowerShell 风险 token 与规则中的大小写不一致，存在漏拦情况。~~ ✅ 已修复（2026-12-03）
- DSH 本轮 `/verify=true` 比较的是空根，不能作为消息完整性已接通的证据。**（仍未闭环，待办）**

### 基线修复记录（2026-12-03）

完成 AgentGuard 基线修复，修改文件：

- `server/app/lease.py`：租约存储由 `dict[str, Lease]` 升级为 `dict[str, dict[owner, Lease]]`，实现多读者独立持有、按 owner 粒度释放/续约/过期、写锁独占（仍有读者时拒绝写锁）；拒绝路径返回 `(False, 0.0)`。
- `server/app/rules/l4_behavior.py`：工具名/风险令牌双侧 `lower()` 归一（加载侧与比对侧），拦截原因保留原始命中内容；规则文件 `agentguard.yaml` 内容未改动。
- `extension-dsh/test/e2e_hub.mjs`：审计断言改为「预期 block 记录存在 + 其余全 ok」两段式，新增 `findExpectedBlock`；`checkKnown` 转正为 `check`，移除 knownIssues 逻辑。
- `tools/smoke_ws.mjs`：收集 `permit(read_file)` / `permit(rm)` / `lease` 三项结果与期望显式比对，不符退出码 1。
- `server/tests/test_lease.py`（9 用例）、`server/tests/test_l4_case.py`（6 用例）：新增回归套件。

验证结果（本机沙箱环境）：

- `python -m py_compile app/lease.py app/rules/l4_behavior.py`：通过。
- `python -m pytest tests/ -v`：15 用例全部通过（租约 9 + 大小写 6）。
- `node --check tools/smoke_ws.mjs`、`node --check extension-dsh/test/e2e_hub.mjs`：语法通过。
- **Hub 冒烟与 DSH 联调未能在本沙箱环境执行**：沙箱禁止 localhost socket 连接，uvicorn 启动时 asyncio 事件循环创建 self-pipe（`socket.socketpair`）失败（`WinError 10051`），Hub 无法启动。需在无网络沙箱限制的环境（本地实机）补跑 `node tools/smoke_ws.mjs` 与 `node extension-dsh/test/e2e_hub.mjs`。

环境备注：本机沙箱禁止 localhost socket，Windows 的 ProactorEventLoop 在构造时即用 `socket.socketpair()` 创建 self-pipe（`WinError 10051`），因此 `asyncio.run()` 在沙箱同样不可用（此前「asyncio.run + aiosqlite 可用」的结论有误）；uvicorn 也因此无法启动。异步用例改用 `tests/_sandbox_loop.py` 提供的去 self-pipe 事件循环驱动（置空 `_make_self_pipe`/`_close_self_pipe`/`_loop_self_reading` + 周期 keepalive 定时器唤醒 aiosqlite 后台线程经 `call_soon_threadsafe` 投递的跨线程回调）；pytest 采用 7.4.0 + pytest-asyncio 0.23.0。

### 第二轮：5 项审查修复 + 创新点一闭环（2026-12-03）

**（一）5 项审查修复**

| # | 问题 | 修复 |
|---|---|---|
| ① | 多读者下读锁升级写锁绕过互斥 | `lease.py` 续约分支拆分：仅当新 mode 为 read 或路径只剩自己一个持有者时更新 mode，否则拒绝且不改原记录 |
| ② | 被拒绝消息仍写入 Merkle 树 | `l2_hash.py` 退化为纯链式校验（不写树）；`main.process_event` 改为最终判定非 BLOCK 才追加叶子并 `mark_admitted`；`events` 表新增 `admitted` 列 |
| ③ | 旧连接断开删除新连接 | `hub.py` 新增 `_unregister`，仅当 `conns.get(agent) is websocket` 时才清理 |
| ④ | 服务重启后正常操作误报篡改 | `main.ensure_ctx` 在 `insert_event` 前按 `admitted=1` 重放历史重建树；`/verify` 只重放 `admitted=1` 消息 |
| ⑤ | 冒烟脚本鉴权失败仍返回成功 | `smoke_ws.mjs` 增加 `hello_ack` 等待 + 关闭码 4401/4400 判定 + error 判定 + 10s 超时；`e2e_hub.mjs` 补 4401 快速失败 |

**（二）创新点一：任务绑定权限最小闭环**

- 数据模型：`models.py` 新增 `PermissionLevel` 枚举与 `Task`/`TaskPermission`/`Authorization`/`SessionBinding`；`AuditRecord` 扩展 `task_id`/`permission_basis`/`authorization_source`。
- 存储：`audit.py` 新增 `tasks`/`task_permissions`/`task_authorizations`/`session_bindings` 四表及增查方法，兼容迁移（`ALTER TABLE ADD COLUMN`）。
- 裁决：`permission.py` 新增 `PermissionService.check -> Decision(allow/deny/ask)`，最长前缀 + `fnmatch` 匹配，授权覆盖优先于 deny，未绑定默认放行、已绑定无匹配默认 deny。
- 规则层：`l5_task_permission.py` 新增 `L5TaskPermission`，将 deny→BLOCK、ask→SUSPICIOUS、allow→OK，挂载在 L4 之后。
- 接口：`main.py` 新增 `POST /tasks`、`GET /tasks/{id}`、`POST /tasks/{id}/permissions`、`POST /sessions/{id}/bind`、`POST /tasks/{id}/authorize`（复用 `_check_auth`）。
- 审计溯源：文件类事件裁决落库时携带 `task_id`/`permission_basis`/`authorization_source`。

**（三）修改文件**

- `server/app/audit.py`、`server/app/models.py`、`server/app/lease.py`、`server/app/hub.py`
- `server/app/rules/l2_hash.py`、`server/app/rules/l5_task_permission.py`（新增）、`server/app/rules/__init__.py`
- `server/app/permission.py`（新增）、`server/app/main.py`
- `tools/smoke_ws.mjs`、`extension-dsh/test/e2e_hub.mjs`
- 测试：`server/tests/test_lease.py`（+3）、`test_merkle_sideeffect.py`、`test_restore.py`、`test_conn.py`、`test_permission.py`（新增 4 个文件）；`tests/_sandbox_loop.py`（新增沙箱去 self-pipe 事件循环辅助）

**（四）验证结果**

- `python -m py_compile app/lease.py app/rules/l2_hash.py app/rules/l5_task_permission.py app/permission.py app/main.py app/audit.py app/models.py app/hub.py`：通过。
- `python -m pytest tests/ -v`：35 用例全部通过（既有 15 + 本轮新增 20；异步用例经 `tests/_sandbox_loop.py` 去 self-pipe 循环驱动）。
- `node --check tools/smoke_ws.mjs`、`node --check extension-dsh/test/e2e_hub.mjs`：语法通过。
- **WS 冒烟与 DSH 联调未能在本沙箱执行**（禁 localhost socket），需本地实机补跑：`node tools/smoke_ws.mjs`（含错误 token 场景，验证 4401 非零退出）、`node extension-dsh/test/e2e_hub.mjs`、及验收场景（创建任务→配权限→绑会话→改后端认证 deny→追加授权→重试 allow→回查 `/audit` 确认字段落库）。

开发方案 §10.1 是较早的状态描述，其中“Hub 尚未实机运行、DSH 尚未实现”等内容已落后于本次代码与验证结果，不作为当前进度依据。

## 6. 环境与约束

- 本地工作区：`E:\华为ict\ict26`，Windows / PowerShell。
- 本轮此前核对：默认 `python` 为 Anaconda Python 3.11.4，`py` 启动器列出 Python 3.10，Node 为 24.14.1；不要直接假定 `py -3.11` 可用。
- 项目要求 Python ≥ 3.10，建议使用独立虚拟环境；当前全局 `mcp` 无法导入项目所需的 `FastMCP`，应按 `server/pyproject.toml` 安装兼容依赖。
- `server/.venv` 已就绪（Python 3.11 + pytest 7.4.0 + pytest-asyncio 0.23.0；在 `server/` 下用 `.venv\Scripts\python.exe -m pytest` 运行测试）；Hook 依赖、构建产物及真实 CodeArts / DSH 的插件安装状态、模型配置、网络代理和云端资源后续补充，不推测填写。
- `docs/handoff/` 未随仓库分发，本机不存在；涉及接口或验收变更前需获取相关契约内容。

## 7. 我的协作偏好

- **主要开发：CodeArts。** 由其承担主要实现、调试、测试及开发文档维护；具体任务与现有模块维护者协调。
- **审查：Codex。** 负责阅读方案和代码、核对需求与实现、检查接口与安全边界、复核测试证据并报告问题；默认不直接修改功能代码。
- **人工决策**：项目范围、方案取舍、权限上限和验收结论由人确认；模型生成的建议不能自动视为已批准决策。
- 协作过程：明确任务与验收点 → CodeArts 实现并提供验证依据 → Codex 审查 → CodeArts 修复 → 复核相关问题。
- 交接时写清改动范围、涉及接口、执行的检查、结果和剩余问题；区分“方案目标、已有代码、模拟联调、宿主真机验收”。
- 每次重要决策或阶段结果同步更新本简报；具体个人开发职责后续认领。

## 8. 与队友的差异点

- **共同点**：认可 CodeArts 主导开发、Codex 负责审查；沿用 Hub + 原生插件的接入方向。此次仅补充我的视角，不变更 `oberisuku` 的负责人角色或 `dsh` 的现有插件维护职责。
- **定位扩展**：负责人当前简报聚焦“上下文完整性保护 + 篡改熔断 + 操作溯源”；我的开发方案进一步提出动态授权、可信状态交接、异常归因及鲁棒性评估。这些是后续建设目标，尚不能写成团队已实现能力。
- **故障策略待对齐**：方案目标是“服务异常时不扩大权限”，现有 Hub / Hook 有 `fail-open` 行为。两者存在策略差异，需进一步明确既有授权、本地兜底与断线行为，再确定验收标准；本简报不直接修改现有策略。
- **隐私边界待对齐**：方案要求完整会话默认不上传，但 CodeArts Hook 目前会发送消息内容。需结合本地 / 云端部署明确存储位置、脱敏与授权范围，不能直接宣称目标已满足。
- 涉及共享接口、模块职责或验收标准的调整，按 README 协作规范提交负责人裁决，并同步相关维护者。
