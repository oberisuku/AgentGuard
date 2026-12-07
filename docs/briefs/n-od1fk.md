# 项目简报 · n-od1fk（团队信息基准）

> 本文件是 **n-od1fk** 的个人简报，同时也是给队友的当前信息基准。
> 内部 agent 协作文档（交接/协作日志/路线图/审查记录）不随仓库分发；队友以本文件为准。
> 若与其他成员简报冲突，按 README「团队协作规范」报告处理。

更新日期：2026-12-07。

## 1. 项目一句话

**AgentGuard**：给 AI Agent 加一层「上下文完整性保护 + 篡改熔断 + 操作溯源 + 任务绑定动态授权」的安全监护系统。参赛：华为 ICT 创新赛。

## 2. 当前状态（2026-12-04）

- ✅ **Hub**（Python + FastAPI + WebSocket）：事件接入、规则引擎（L1/L2/L4/L5）、SQLite 审计、快照、`/verify` 重放校验、`/control` 下发、文件租约（读写互斥）、任务绑定权限四表 + REST。
- ✅ **CodeArts Hook**（OpenCode Plugin 格式）：会话绑定 + `tool.execute.before` 读写执行前拦截（operation 保真 + fail-closed）+ ask 追加授权闭环。**真机拦截/审批待实机验收**。
- ✅ **DSH 插件**：A 档观测已真机验收；B 档拦截（`tools/pre-execute` await permit + deny 阻断 + ask 闭环）+ REST 会话绑定（绑定前置 + fail-closed）；C 档暂停恢复未接入。
- ✅ **创新点一（任务绑定权限）**：最小闭环已单测通过（四表 + `PermissionService` + L5 + REST）。
- ⬜ 人工审批接宿主界面（缺陷 6）：待实机确认宿主审批 API 后单独立项。
- ⬜ 写操作租约接入插件（Hook 目前只做许可，尚未申请租约）。
- ⬜ DSH `/verify=true` 空根问题、C 档暂停恢复、跨端租约协同。
- 测试基线：`server\.venv\Scripts\python.exe -m pytest tests/ -v` 当前 **66 用例全部通过**。

## 3. 架构（简）

```
CodeArts Hook / DSH 插件 ──WS 出站（/ws/agent?token=…）──▶ Hub（规则引擎 → 审计 → 熔断 / 租约）
                          ──REST（bind / authorize / confirm）──▶
旁路采集器 / codex ──POST /events─────────────────────────────┘
```

- Hub 作 WebSocket server；插件**出站**连接（不用 DSH 无鉴权的 19387 入站），由 Hub 校验 token。
- 规则引擎分层：L1 结构校验 → L2 链式（Merkle）校验（无副作用）→ L4 行为黑名单（大小写归一）→ L5 任务绑定权限（任务 + 会话 + 操作三重约束）。
- 核心数据结构：Merkle 树（上下文指纹）+ 链式根校验 + `/verify` 重放；`tasks` / `task_permissions` / `task_authorizations` / `session_bindings` 四表。
- 服务端模块（`server/app/`）：`main.py`（REST + `process_event` 编排）、`hub.py`（WS 协议）、`audit.py`（SQLite 存储 + 迁移）、`permission.py`（`PermissionService` 裁决）、`pathutil.py`（路径归一化 + 越界检测）、`lease.py`（租约）、`models.py`（数据结构）、`rules/`（L1/L2/L4/L5 + `engine`）。
- 插件侧：CodeArts `extension/hooks/src/`（`index.ts` 入口 + `hub_client.ts` WS + `rest_client.ts` REST）；DSH `extension-dsh/src/`（`index.js` 入口 + `hub_client.js` WS + `rest_client.js` REST + `hooks/intercept.js` B 档拦截 + `hooks/observability.js` A 档观测）。

## 4. 接口与使用方法

### 4.1 服务端 REST 接口（需 `X-AgentGuard-Token` 头，与 `settings.auth_token` 一致）

| 方法 | 路径 | 用途 | 关键字段 / 返回 |
|---|---|---|---|
| GET | `/health` | 健康检查 | `{status:"ok"}` |
| POST | `/events` | 事件接收（旁路采集器 / 调试） | Event 体 |
| GET | `/audit/{session_id}` | 查审计 | `limit` 默认 100 |
| GET | `/snapshots/{session_id}` | 列快照 | |
| GET | `/verify/{session_id}` | 重放审计重算 Merkle 根，检测篡改 | `{ok, recomputed_root, recorded_root, verdict}` |
| POST | `/rollback` | 标记可信快照（文件恢复用 CodeArts Checkpoint） | `{ok, trusted_snapshot_id}` |
| POST | `/control` | 向指定 Agent 下发控制指令 | |
| POST | `/tasks` | 创建任务 | 重复 → 409 |
| GET | `/tasks/{task_id}` | 查询任务 | 不存在 → 404 |
| POST | `/tasks/{task_id}/permissions` | 配置路径权限 | body `{path, level}` |
| POST | `/sessions/{session_id}/bind` | 会话绑定任务（upsert） | body `{task_id}` |
| POST | `/tasks/{task_id}/authorize` | 追加授权 | body `{path, session_id?, operation?, source, reason?}` → `{auth_id}` |
| POST | `/tasks/{task_id}/authorizations/{auth_id}/confirm` | 人工确认 / 拒绝授权 | body `{action:"confirm"/"reject", confirmed_by?}` |

### 4.2 WebSocket 协议（`/ws/agent?token=…`，插件出站）

- 握手：query token 校验（失败 close 4401）→ 首帧 `hello`（失败 close 4400）→ 回 `hello_ack`。
- 上行（插件 → Hub）：`hello` / `event` / `permit_request` / `lease_request` / `lease_release` / `heartbeat` / `instruction_ack`
- 下行（Hub → 插件）：`hello_ack`（含 `policy:"fail-closed"`）/ `permit_response` / `lease_result` / `instruction`
- `permit_request` 关键字段：`request_id, session_id, tool, path, operation("read"/"write"), destructive, risk_tokens, timeout_ms`
- `permit_response`：`decision = deny(block) / ask(suspicious) / allow(ok)` + `reason`；**任何异常都回 `deny`（fail-closed），不挂起插件**。
- `lease_request`：`lease_id, session_id, path, mode, ttl_ms`；`lease_result`：`granted, mode, expires_at`
- `instruction`：`action(pause/resume/…)`, `scope(turn/session)`, `args`

### 4.3 插件侧封装接口

- **CodeArts Hook**（`extension/hooks/src/`，基地址 `AGENTGUARD_URL`、令牌 `AGENTGUARD_TOKEN`）：
  - `rest_client.ts`：`RestClient.bindSession(sessionId, taskId) → {ok}`；`createAuthorization(taskId, {path, sessionId?, operation?, source?, reason?}) → auth_id`；`confirmAuthorization(taskId, authId, action, confirmedBy) → {ok}`
  - `hub_client.ts`：`HubClient.permit({tool, path?, operation?, timeoutMs?, …}) → {decision, reason}`（超时 fail-closed）；`lease() / releaseLease()`
  - `index.ts`：`ensureBound(sessionID)`（`bindSession` 失败抛错 fail-closed）、`resolveOperation`、`READ_TOOLS`
- **DSH**（`extension-dsh/src/`）：
  - `rest_client.js`：`RestClient.bindSession / createAuthorization / confirmAuthorization`（同 REST 三方法）
  - `hub_client.js`：`requestPermit(req) → {decision, reason}`（8s 超时 fail-closed）、`requestLease() / releaseLease()`
  - `index.js`：`ensureBound(sessionId)`（Promise 缓存 + 幂等）；`hooks/intercept.js`：`ensureBoundOf(sessionId)`（permit 前 await，空值 fail-closed 阻断）

## 5. 前两轮实现的功能

### 5.1 第一轮：已实现内容（已提交 commit 75d34cf）

**Hub 服务端**
- 事件接收、规则引擎（L1/L2/L4/L5）、SQLite 审计、快照、`/verify` 校验、许可、控制下发。
- 文件租约：多读者独立持有、按 owner 粒度释放/续约/过期、写锁独占、读锁升级写锁互斥。
- 规则层：L1 结构校验、L2 链式校验（无副作用）、L4 行为黑名单（大小写归一）、L5 任务绑定权限。

**创新点一 · 任务绑定权限（最小闭环）**
- 数据模型 + `tasks` / `task_permissions` / `task_authorizations` / `session_bindings` 四表。
- `PermissionService` 最长前缀 + `fnmatch` 裁决（allow/deny/ask），授权覆盖优先于 deny。
- 5 个 REST 端点（创建任务 / 配权限 / 绑会话 / 追加授权 / 查询任务）+ 审计溯源字段（`task_id`/`permission_basis`/`authorization_source`）落库。

**5 项审查修复**
- ① 读锁升级写锁绕过互斥；② 被拒消息写入 Merkle 树；③ 旧连接断开删除新连接；④ 服务重启后误报篡改；⑤ 冒烟脚本鉴权失败仍返回成功。

### 5.2 第二轮：已实现内容（已提交 commit 38f5ca3）

**2.1 授权边界加固**（依据 `.codeartsdoer/specs/authz_boundary/`）

| # | 能力 | 实现 |
|---|---|---|
| 1 | 授权三重约束（任务+会话+操作） | `permission.resolve` 授权命中升级为「session_id + operation + 确认门控 + 路径」；存量缺字段记录安全默认不命中 |
| 2 | 模型建议人工确认门控 | `task_authorizations` 新增 `confirmed/confirmed_by/confirmed_at`；`source=agent_suggestion` 入库 `confirmed=0` 未确认不生效；新增确认 REST |
| 3 | 统一路径解析 + 越界检测 | 新增 `pathutil.normalize_path / is_escape`；先归一化再以任务 `work_dir` 为根做越界检测 |
| 4 | 租约键归一化 | `lease.acquire/release` 以归一化路径为键 |
| 5 | WS 操作类型透传 | `hub.permit_request` 补 `operation` 透传 |
| 6 | 审计依据隔离 | `l5` 非文件事件清空 `permission_decision`；`process_event` 仅对文件事件读取溯源字段 |

**2.2 接通 CodeArts 真实执行链路**（依据 `.codeartsdoer/specs/codearts_execution_link/`）

| # | 能力 | 实现 |
|---|---|---|
| 1 | 会话绑定任务 | 两侧 `rest_client` 实现 `bindSession`；`AGENTGUARD_TASK`/`taskId` 配置发起 |
| 2 | 读写执行前拦截 | CodeArts `READ_TOOLS`/`resolveOperation`，read/write 均 await permit；DSH `intercept.js` B 档 |
| 3 | operation 保真 | `permit()`/`requestPermit()` 补 `operation` 透传 |
| 4 | fail-closed | 服务端 `hello_ack.policy` 改 fail-closed；两侧超时/断线兜底 deny |
| 5 | ask 追加授权闭环 | `createAuthorization → EscalationPrompt → confirmAuthorization → 重放 permit` |
| 6 | 审计溯源对齐 | `authorize` 返回 `auth_id`；确认闭环落库 |

**2.3 缺陷修复第一轮**（依据 `.codeartsdoer/specs/defect_fix_round1/`，缺陷 6 跳过待立项）

| # | 缺陷 | 修复 |
|---|---|---|
| 1 | 任务绑定不可靠（最高） | CodeArts 首次 permit 前补 `await ensureBound`、失败抛错；DSH `ensureBound` 等待 + 空值 fail-closed |
| 2 | 服务端出错仍放行（最高） | `hub.py` except 由 `allow` 改 `deny`（fail-closed） |
| 3a | 命令类工具误判为文件写入（高） | `l5` 对「TOOL_PRE_EXECUTE 且无 operation」跳过 L5 交 L4 |
| 3b | 相对路径误判越界（高） | `permission.py` 相对路径先 `join(work_dir)` 再越界/匹配 |
| 4 | 旧库迁移不完整（中） | `audit.py` 迁移段补 `tasks.created_at`、`session_bindings.bound_at` |
| 5 | 审计串用上次授权依据（中） | `main.py` 每次 evaluate 前重置 `permission_decision` |

## 6. 环境与约束

- 本地工作区：`E:\华为ict\ict26`，Windows / PowerShell；Node 24.14.1；默认 `python` 为 Anaconda 3.11.4（不要假定 `py -3.11` 可用）。
- 项目要求 Python ≥ 3.10；`server/.venv` 已就绪（Python 3.11 + pytest 7.4.0 + pytest-asyncio 0.23.0），在 `server/` 下用 `.venv\Scripts\python.exe -m pytest` 跑测试。
- **沙箱限制**：禁 localhost socket，`asyncio.run()`/uvicorn 不可用；异步用例用 `server/tests/_sandbox_loop.py`（去 self-pipe 事件循环）驱动。TS 无 tsc 无法 build；WS 冒烟 / DSH e2e 无法实连——均需本地实机补跑，不虚标通过。
- 服务端启动：`cd server && uvicorn app.main:app --host 127.0.0.1 --port 8080`；健康检查 `GET /health`。
- `docs/handoff/` 未随仓库分发，涉及接口/验收变更前需获取契约内容。
