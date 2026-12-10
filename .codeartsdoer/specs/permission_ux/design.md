# 一、需求与存量功能关系分析

> 本文是 **permission_ux** 特性在“**前端演示优先 + 必需后端地基**”这一批次范围内的**实现方案设计（HOW）**，来源是 `spec.md` 第 5/7/9 章的“要构建什么（WHAT）”。本设计**只描述架构、契约与落点，不写业务代码、不改业务文件**。
>
> 本批次范围（用户已定）：
> - **新增 T20 Web 前端基础设施**（技术栈方案 A：纯 HTML + 原生 JS + 轻量 CSS，FastAPI `StaticFiles` 托管，零构建）；
> - **页面类**：T02 被拒清单页、T04 审批（即时弹窗 + Web 集中审批页）、T05 待确认建议 UI、T06 会话权限控制台、T19 CodeArts 侧边栏 + Web 启动入口、T01 执行后偏好提醒 UI、T11 拒绝原因视图、T18 引导/配置校验；
> - **必需后端地基**：T07 `/verify` 鉴权、T10 会话身份+绑定自愈、T14 幂等+角色（提供“默认命中”审计字段）、T04 批① 审批状态机 + `GET /approvals/pending`、T02 `GET /denied`、T03 ask 停等（插件侧）。

## 1.1 需求功能与存量功能对比

### 1.1.1 已实现功能

> 判定口径：匹配度四档 100%/75%/50%/25%。100%＝需求与存量行为一致；75%＝入口/数据具备但缺展示或交互；50%＝数据具备但缺可用载体；25%＝仅有底层能力雏形。所有引用精确到文件（复杂处带行号）。

| 需求功能 | 存量功能 | 代码位置 | 匹配度 |
|---|---|---|---|
| 事件接收与多级裁决（结构/哈希/行为/任务权限） | `POST /events` + `RuleEngine(L1→L2→L4→L5)` 已实现并落审计 | `server/app/main.py:298`、`server/app/main.py:157-258`、`server/app/rules/*` | 100% |
| 任务/权限/授权确认 REST 闭环 | `/tasks`、`/tasks/{id}/permissions`、`/authorize`、`/confirm` 已实现 | `server/app/main.py:438-611` | 100% |
| 凭证与主体（single/split 双钥匙、admin/exec/reader 角色） | `resolve_principal` + `_check_auth` 已实现，`X-AgentGuard-Token` 头 | `server/app/auth.py:41-86`、`server/app/main.py:120-132` | 75%（缺前端 token 交互与本地登录载体） |
| 会话作用域校验（admin 全量 / exec·reader 自身会话） | `_check_session_scope` 已实现，越界 403 `E_SESSION_SCOPE` | `server/app/main.py:140-150` | 100% |
| WS 许可链路（permit_request → permit_response，allow/deny/ask/cancel） | `HubManager._dispatch` 已实现 permit 分支 | `server/app/hub.py:161-208` | 75%（`ask` 不真正停等，见 1.1.2） |
| 文件租约服务端（资源身份/lease_id/TTL/按编号释放） | `LeaseStore` + `lease_request/lease_release` 已实现 | `server/app/lease.py`、`server/app/hub.py:210-269` | 100%（服务端；插件接线另属 T08） |
| 审计脱敏（读取默认脱敏，只回摘要与字段名） | `redact_payload` 已实现，FastAPI 与 MCP 共用 | `server/app/audit.py:198-203` | 100% |
| 审计溯源字段（`task_id`/`permission_basis`/`authorization_source`） | `AuditRecord` 已含字段，`process_event` 落库 | `server/app/models.py:170-173`、`server/app/main.py:217-235` | 100% |
| 拒绝（deny）记录的产生与存储 | `audit_log` 已存 `verdict/block/reason/permission_basis` | `server/app/audit.py:56-78`、`server/app/main.py:227-235` | 50%（**有数据、无聚合清单/无视图**） |
| 消息事件幂等（同 `message_id` 只追加一次） | `apply_event` 按 `message_id` 去重 | `server/app/audit.py:416-446` | 100%（仅 `message_added`，非消息事件见 1.1.2） |
| DSH 绑定自愈（Hub 后启动/重连自动补绑） | `rebindAll` + `hub.on('ready')` | `extension-dsh/src/index.js:209-232` | 100%（DSH 侧）；CodeArts 侧无（见 1.1.2） |
| 双插件事件上报（A 档观测） | CodeArts `tool.execute.before/after`、DSH `observability.js` | `extension/hooks/src/index.ts:99-207`、`extension-dsh/src/hooks/observability.js` | 100% |

### 1.1.2 需要扩展的功能

> 差异说明含“输入输出 / 业务逻辑 / 边界条件”；扩展方向含“修改范围 / 新增依赖 / 兼容性”。

| 需求功能 | 存量功能 | 差异说明 | 扩展方向 |
|---|---|---|---|
| **T03 ask 真正暂停等待**（即时弹窗审批） | CodeArts ask 直接抛错“请在管理终端审批后重试”；DSH ask 走 stdin `promptLine`（非 TTY 直接拒绝） | 逻辑差异：ask 时不等待结论、无“等待→批准/拒绝/超时”闭环；边界差异：断线/超时无收口 | DSH：`intercept.js:211-275` 改为 answerer/宿主弹窗无限期 await；CodeArts：`index.ts:122-124` 改为等待审批结果；Hub 侧由 T04 批① 审批状态机承载；兼容：保持 `control=false`，不做真实 pause/resume |
| **T04 审批集中入口 + Web 集中管理** | 仅 `operator_cli` CLI 审批；无待审批聚合端点、无前端页 | 输入输出差异：无 `GET /approvals/pending`；业务差异：无“一处集中可见全部未处理审批” | server 新增审批状态机 + 聚合端点（批①）；Web 端新增集中审批页（非即时，用于批量/历史）；CodeArts 侧即时弹窗/通知（批②） |
| **T02 被拒操作清单聚合 + 放行** | deny 仅散落 `audit_log`，无 `GET /denied`，无前端清单 | 输出差异：无按会话/任务聚合、无 `permission_basis` 整理、无放行作用域入口 | 新增 `GET /denied`（鉴权+作用域+脱敏+分页）；放行复用 `/authorize`+`/confirm` 并记作用域；Web 清单页 |
| **T07 `/verify` 鉴权与会话作用域** | `verify()` 无任何鉴权/作用域（`main.py:363-413`） | 边界差异：任何人可查任意会话完整性 | `verify()` 前接入 `_check_auth` + `_check_session_scope`；admin 跨会话、exec/reader 限自身；落 `admin_audit` |
| **T10 会话身份粒度 + 绑定自愈** | CodeArts 会话=工作区派生（`runtime_config.ts:37`）；改会话需重启；CodeArts 无 `hub.on('ready')` 补绑 | 输入差异：会话 ID 无法区分同工作区多对话；边界差异：断线不自动补绑 | CodeArts 侧对齐 DSH `rebindAll`（`index.js:209-232`）；会话 ID 可显式配置；配置变更提示或热生效；未配置给引导 |
| **T09 命令工具纳管（默认开）+ 用户提醒** | `guardCommands` 默认 false（`index.js:85`、`intercept.js:166`）；L5 命令工具直接 OK（`l5_task_permission.py` `COMMAND_TOOLS` 分支） | 业务差异：默认放行、无风险提醒通道；输出差异：审计无“纳管状态/风险特征”标注 | 显式化 `guardCommands` 默认开+名单；A 档补 `destructive/risk_tokens`；统一审计标注；新增提醒通道（CodeArts 通知/侧边栏、DSH 宿主提示） |
| **T14 非消息事件幂等 + `reminder` 角色兼容** | 幂等仅 `message_added`（`audit.py:416`）；L1 角色白名单无 `reminder`（`l1_structure.py`） | 边界差异：`tool_result/fs_write_intent` 重复上报重复计效；`reminder` 被 BLOCK | `audit.py` 为非消息事件定义稳定去重键；`l1_structure.py` 角色映射（映射 `system`/单列 `reminder`，B11 已决） |
| **T11 拒绝原因可读与可回看** | deny `reason` 已有，但无面向用户的聚合/定位视图 | 输出差异：无可回看、无规则定位、无可读依据展示 | 复用 T02 的 `GET /denied`（带 `permission_basis`）；前端“拒绝记录”视图（脱敏+依据+定位） |
| **T01 执行后偏好确认** | 裁决在 `permission.py`，审计在 `audit.py`，无偏好表/API/UI | 输入差异：无法区分“默认规则命中”；输出差异：无偏好记录与提醒 | 复用 T14 的“默认命中”审计标记；新增 `/preferences` 记录与提醒；前端提醒 UI |
| **T05 智能体权限建议流程 / T06 会话权限控制台** | 有 `agent_suggestion`+`/confirm`；权限/绑定/授权读 API 分散 | 差异：无“待确认建议”UI、无自动化边界、无会话权限来源总览 | 新增 `/suggestions`、自动化边界、`/sessions/{sid}/permission-view`；Web 权限台 + 侧边栏快捷视图 |

### 1.1.3 需要新增的功能或接口

> 按业务模块分组；每项标注输入/输出/核心逻辑与依赖关系。这些在存量代码中**完全没有对应实现**（或仅有数据、无可用载体/契约）。

**A. Web 前端基础设施（T20，全新）**
- 静态资源目录与 `StaticFiles` 挂载：输入=浏览器请求；输出=HTML/CSS/JS 静态资源；核心=FastAPI `app.mount` 托管，零构建；依赖=无（Starlette 自带）。
- 统一 `apiClient`（fetch 封装）：输入=URL/方法/体/token；输出=类型化响应或标准错误；核心=注入 `X-AgentGuard-Token`、统一错误码映射、401 跳登录、脱敏展示约定；依赖=T07 鉴权契约。
- 通用布局与页面路由（SPA + hash 路由）、登录/鉴权栏、全局错误提示与脱敏展示组件；依赖=apiClient。

**B. 前端页面（全新，宿主于 A）**
- T02 被拒清单页、T04 Web 集中审批页、T05 待确认建议页、T06 会话权限控制台、T01 偏好提醒 UI、T11 拒绝记录视图、T18 引导/配置校验页；依赖=对应的后端聚合接口。

**C. 后端聚合/状态机接口（全新）**
- `GET /approvals/pending`、`POST /approvals/{id}/decide`（T04 批①）；`GET /denied`、`POST /denied/{id}/release`（T02）；`GET/POST /preferences`（T01）；`GET /suggestions`、`POST /suggestions/{id}/decide`、自动化边界（T05）；`GET /sessions/{sid}/permission-view`、批量/移除权限（T06）；`GET /policy/summary`、`GET/PUT /policy/command-guard`（T09）；`GET /onboarding/check`（T18）。依赖=现有鉴权/审计/授权底座。

**D. CodeArts 侧边栏 + Web 启动入口（T19，全新且受载体约束）**
- 侧边栏快捷入口（待审批/被拒/当前会话权限/发起放行/打开 Web）+ 角标计数 + “打开 Web 控制台”按钮；依赖=T04/T02/T06 的服务端 API。**载体约束**：当前 CodeArts 插件为 OpenCode hook 形态（`@opencode-ai/plugin`，无 `contributes.views`），无声明式 Webview 能力——详见第 5 章待拍板项 D1。

**E. 插件停等与审批对接（改造 T03 dsh / T04 codearts）**
- DSH `intercept.js` ask 分支改为宿主 answerer/弹窗等待；CodeArts `index.ts` ask 分支改为等待审批结果（轮询/订阅）；依赖=T04 批① 审批状态机。

## 1.2 存量功能详细分析

> 只分析与本批次直接相关的存量能力，聚焦“接口契约 / 业务规则 / 扩展点 / 约束”，**不逐行解读、不复制注释**。

**（1）鉴权与主体（`auth.py` + `main.py:_check_auth/_check_session_scope`）**
- 接口契约：入参 `X-AgentGuard-Token` 头；`resolve_principal` 返回 `Principal(subject, roles, auth_mode, allowed_sessions)`；`_check_auth(roles)` 缺证 401、角色不符 403 `E_AUTH_FORBIDDEN`。WS 用 `?token=` query（`hub.py:58-65`）。
- 业务规则：`single` 模式旧 token 同时具备 admin+exec（`auth.py:57-64`）；`split` 模式 exec 仅 exec、admin 全角色（`auth.py:66-79`）。
- 扩展点：端点声明所需 `roles`；`_check_session_scope` 已支持 admin 全量/owner 校验。
- 约束：**前端 Web 必须复用该头鉴权，不能引入绕过路径**；`single` 下审批可信度弱（T13 话题），本批次仅在 UI 标注、不改变语义。

**（2）WS 许可链路（`hub.py:_dispatch` permit 分支）**
- 接口契约：上行 `permit_request{session_id,tool,path,operation,destructive,risk_tokens,request_id,timeout_ms}`；下行 `permit_response{request_id,decision∈allow/deny/ask/cancel,reason}`（`hub.py:161-208`）。
- 业务规则：permit 被转为 `TOOL_PRE_EXECUTE` 事件过规则引擎；`block→deny`、`suspicious→ask`、`ok→allow`（`hub.py:197-199`）。
- 扩展点：`ask` 是审批的天然接入点；可在 ask 时创建审批请求并保持连接。
- 约束：异常必须回 `permit_response`，否则插件永久 await（`hub.py:163-164`）；插件侧 `permit` 默认超时 8000ms（`hub_client.ts:175`）。

**（3）授权与确认（`/authorize`、`/confirm`）**
- 接口契约：`/authorize` 拒绝 `source=user`（403 `E_SOURCE_FORBIDDEN`，`main.py:527-530`）；`/confirm` 需 admin（`main.py:562`），`single` 取请求体 `confirmed_by` 标 `legacy_body`、`split` 用凭证主体（`main.py:570-585`）。
- 业务规则：只有 `confirmed=1` 的授权才生效（`permission.py:118-129`）；`one_time` 需 scope（`main.py:567-569`）。
- 扩展点：审批决策可复用 `confirm_authorization/reject_authorization`；**可在其上叠加审批状态机**。
- 约束：`task_authorizations` 仅 `confirmed 0/1` + 删除式拒绝（`audit.py:98-116`、`902`），**缺“等待中/已取消/已超时”状态** → T04 批① 需补状态表达（见 2.3/第 5 章 D2）。

**（4）审计存储（`audit.py` schema + `apply_event/list_audit/redact_payload`）**
- 接口契约：`audit_log` 含 `verdict/reason/payload/task_id/permission_basis/authorization_source/error_code/principal/request_id` 等（`audit.py:56-78`）；`apply_event(ev,verdict,admitted,audit_rec,tree_json)` 返回 `(event_id,deduped)`（`audit.py:391-398`）。
- 业务规则：payload 默认脱敏（`redact_payload`，`audit.py:198`）；仅 `message_added` 按 `message_id` 去重（`audit.py:416-446`）。
- 扩展点：`GET /denied` 可从 `audit_log` 聚合 `verdict=block` 且带 `permission_basis` 的行；`GET /approvals/pending` 可从审批表/授权表聚合。
- 约束：**新增聚合必须复用脱敏函数**；分页/限流，避免一次拉全表。

**（5）插件载体（CodeArts=OpenCode hook；DSH=Cordis bundle）**
- 契约：CodeArts 插件导出 hooks 对象（`tool.execute.before/after`、`chat.message`、`permission.ask`，`index.ts:98-208`），构建产物同步 `.codeartsdoer/plugin` 并**重启 IDE**（不支持热加载）；DSH 为纯 ESM bundle，`link:` 安装后**重启**。
- 约束：**CodeArts 当前载体无 UI/Webview 扩展能力**（`.codeartsdoer/package.json` 仅依赖 `@opencode-ai/plugin`，无 `contributes`）——这是 T19 侧边栏的关键载体约束（第 5 章 D1）。

**（6）会话绑定（`session_bindings` + `/bind` + DSH `rebindAll`）**
- 契约：`/bind` upsert，占位符拒绝（422 `E_BIND_PLACEHOLDER`，`main.py:491-492`）；`get_binding` 返回 `task_id/principal/client_os/workspace_root/host`（`audit.py:949`）。
- 约束：DSH 已有断线补绑（`index.js:209-232`），CodeArts 无 → T10 CodeArts 侧需补；会话身份派生见 `runtime_config.ts:37`。

# 二、增量设计方案

> 组织原则：先整体后局部；接口契约优先于数据模型；每个关键决策附选择理由。**只给架构与契约，不写业务代码。**

## 2.1 实现模型

### 2.1.1 上下文视图

> 展示本特性引入/涉及的组件与外部交互。节点只显示接口名，不显示内部结构；标注通信协议。

```plantuml
@startuml
skinparam componentStyle rectangle
actor "用户（审批人/操作者）" as U

node "本地 Web 浏览器\n(方案A: HTML+原生JS, 零构建)" as WEB
node "CodeArts IDE\n(hook 宿主)" as IDE
node "DSH 宿主" as DSHHOST

package "AgentGuard Hub (FastAPI, 127.0.0.1:8080)" as HUB {
  [REST 路由层] as REST
  [WS /ws/agent] as WSH
  [StaticFiles /ui] as STATIC
  [规则引擎 L1-L5] as RULE
  [AuditStore / 各 Service] as STORE
}

package "CodeArts 插件 (extension/hooks)" as CA {
  [hooks + 侧边栏外壳\n+ 通知/弹窗适配] as CAP
}
package "DSH 插件 (extension-dsh)" as DSH {
  [intercept / observability\n+ answerer] as DSHP
}

U --> WEB : 打开 /ui（HTTP）
U --> IDE : 操作/审批
U --> DSHHOST : 交互

WEB ..> STATIC : GET /ui/*（HTTP 同源）
WEB ..> REST : /approvals /denied /permissions ...\n(HTTP + X-AgentGuard-Token)
IDE --> CAP : 加载
DSHHOST --> DSHP : 加载
CAP ..> WSH : permit/event/approval (WebSocket)
CAP ..> REST : bind/authorize/confirm (HTTP)
DSHP ..> WSH : permit/event (WebSocket)
DSHP ..> REST : bind/authorize/confirm (HTTP)
REST --> RULE
WSH --> RULE
RULE --> STORE
@enduml
```

### 2.1.2 服务/组件总体架构

> 组件只显示接口/职责，不显示属性；依赖标注调用语义。**Web 端与侧边栏复用同一 server API**。

```plantuml
@startuml
skinparam componentStyle rectangle

package "Web 前端 (server/web, 静态托管)" as WEBDIR {
  [apiClient\n(fetch 封装/token 注入/错误映射)] as API
  [路由与布局\n(SPA + hash)] as ROUTER
  [页面: 审批/被拒/权限/建议/偏好/拒绝记录/引导] as PAGES
  [组件: 登录栏/角标/脱敏展示/错误提示] as COMP
}

package "Hub server/app" as SERVER {
  [AuthService\n(_check_auth/_check_session_scope)] as AUTH
  [ApprovalService\n(状态机 + 聚合)] as APPR
  [DeniedAggregator\n(audit_log→被拒清单)] as DENIED
  [PreferenceService] as PREF
  [SuggestionService\n(建议 + 自动化边界)] as SUGG
  [SessionPermissionViewService] as SPV
  [PolicyService\n(命令纳管/部署模式/策略总览)] as POLICY
  [AuditStore / LeaseStore / PermissionService\n(既有底座)] as STORE
  [StaticFiles /ui] as STATIC
}

package "CodeArts 插件 extension/hooks" as CA {
  [hook 入口 + 审批适配\n(即时弹窗/通知)] as CAHOOK
  [侧边栏外壳 (T19)\n快捷入口 + 打开 Web] as CASIDE
  [HubClient / RestClient] as CACLIENT
}

package "DSH 插件 extension-dsh" as DSH {
  [intercept (ask 停等/answerer)] as DSHP
  [observability (A 档)] as DSHO
  [HubClient / RestClient] as DSHC
}

API --> AUTH : 每请求鉴权(高频)
ROUTER --> API
PAGES --> API
COMP --> API
STATIC --> WEBDIR : 托管
CAHOOK --> CACLIENT
CASIDE --> CACLIENT
CACLIENT --> APPR : 查/决审批(中频)
CACLIENT --> DENIED : 查被拒(低)
CACLIENT --> SPV : 查会话权限(低)
DSHP --> DSHC
DSHP --> APPR : ask 停等对接(中频)
APPR --> STORE
DENIED --> STORE
PREF --> STORE
SUGG --> STORE
SPV --> STORE
POLICY --> STORE
POLICY --> RULE : 读命令名单/危险token
@enduml
```

**模块与文件落点（本批次）**

| 归属 | 目录/文件 | 作用 | 说明 |
|---|---|---|---|
| server 后端 | `server/app/main.py` | 新增聚合/状态机路由挂载（或拆 `routers/` 子模块） | 现有 REST 主入口 |
| server 后端 | `server/app/approvals.py`（新增） | 审批状态机 + `GET /approvals/pending` 等 | T04 批① |
| server 后端 | `server/app/denied.py`（新增，或并入 audit 聚合查询） | `GET /denied` 聚合 | T02/T11 |
| server 后端 | `server/app/preferences.py`、`suggestions.py`、`session_view.py`、`policy.py`（新增） | T01/T05/T06/T09/T18 服务 | 可合并为 `routers/` 包 |
| server 后端 | `server/app/audit.py` | 扩展非消息幂等、审批/偏好/建议表 | T14 及新表 DDL（增量） |
| server 后端 | `server/app/rules/l1_structure.py` | 增加 `reminder` 角色映射 | T14 |
| server 静态 | `server/web/`（新增） | Web 前端资源（index.html、app.js、api.js、styles.css、components/、pages/） | 零构建；`StaticFiles` 托管 |
| DSH 插件 | `extension-dsh/src/hooks/intercept.js`、`index.js` | ask 停等、命令纳管默认开、提醒上报 | T03/T09 |
| DSH 插件 | `extension-dsh/src/hooks/observability.js` | 补 `destructive/risk_tokens`、默认命中标记 | T09/T14 |
| CodeArts 插件 | `extension/hooks/src/index.ts` | ask 改为等待审批、命令提醒呈现 | T03/T04/T09 |
| CodeArts 插件 | `extension/hooks/src/sidebar.*`（新增） | 侧边栏快捷入口 + 打开 Web（载体见第 5 章 D1） | T19 |
| CodeArts 插件 | `extension/hooks/src/approval.ts`（扩展） | 审批适配（轮询/订阅审批结果） | T04 |
| 文档 | `docs/DEVELOPMENT.md` | 追加更新日志（含“本次采用的架构”） | 硬规范 |

> 选择理由：新增后端能力尽量以**独立模块/`routers` 包**落地，避免 `main.py` 继续膨胀；前端放 `server/web/` 与 `app` 包解耦，`StaticFiles` 用绝对路径定位，`pip install -e .` 无需打包静态资源。

### 2.1.3 实现设计文档

**（a）审批请求状态机（T04 批①）**

```plantuml
@startuml
[*] --> Waiting : ask 产生\n(插件上报/ hub 生成审批请求)
Waiting --> Approved : 用户批准\n(POST /approvals/{id}/decide action=approve)\n+ 绑定可信主体
Waiting --> Rejected : 用户拒绝(action=reject)
Waiting --> Cancelled : 用户取消/会话结束
Waiting --> Expired : 超时(策略: 默认不放行)
Approved --> [*] : 回写授权(confirmed=1) + 审计
Rejected --> [*] : 回写拒绝 + 审计
Cancelled --> [*] : 审计
Expired --> [*] : 审计 + 通知(E_APPROVAL_TIMEOUT)
note right of Waiting
  **先到者为准**：弹窗与 Web 并发处理同一请求，
  以先到者迁移状态，后者返回 409 E_ALREADY_RESOLVED。
  弹窗载体缺失 → 转待审批入口或超时兜底，不默认拒绝。
end note
@enduml
```

**（b）ask 停等 + 双链路审批（T03 + T04）时序**

```plantuml
@startuml
participant "Agent(工具调用)" as A
participant "插件(CodeArts/DSH)" as P
participant "Hub(规则+审批)" as H
participant "即时弹窗载体" as POP
participant "Web 集中审批页" as WEB
actor 用户 as U

A -> P : tools/pre-execute
P -> H : permit_request
H -> H : 裁决=ask → 创建审批请求(Waiting)
H --> P : permit_response(decision=ask, approval_id)
P -> POP : 弹出即时审批(CodeArts 通知/模态; DSH answerer)
P -> P : 在动作边界**等待**审批结论(超时上限)
U -> POP : 批准/拒绝/本次拒绝并说明
POP -> H : POST /approvals/{id}/decide (可信主体)
H -> H : 状态迁移 Approved/Rejected + 回写授权 + 审计
H --> P : 审批结果(轮询/订阅)
alt 批准
  P -> H : 重放 permit_request
  H --> P : allow
  P -> A : next() 继续执行
else 拒绝/超时/取消
  P -> A : 终止该操作并给可读原因
end
WEB -> H : GET /approvals/pending (另一链路)
WEB -> H : decide(批量/历史)
@enduml
```

**（c）被拒清单 → 放行（T02 + T11）活动图**

```plantuml
@startuml
start
:HUB 审计产生 deny 记录(verdict=block, permission_basis, task_id);
:GET /denied 聚合(鉴权+作用域+脱敏+分页);
:Web 被拒清单页 / 侧边栏"被拒"快捷入口;
if (用户选择?) then (放行)
  :选择作用域(仅本次/本会话/本任务/长期);
  :POST /denied/{id}/release → 复用 /authorize + /confirm;
  :写授权 + 审计(operator/scope/time);
elseif (忽略)
  :标记"已忽略"，停止提示，记录保留;
else (不处理)
  :保持被拒状态不变(禁止自动放行);
endif
stop
@enduml
```

**（d）会话权限视图数据流（T06 + T19）**

```plantuml
@startuml
start
:用户打开 Web 权限台 / 侧边栏"当前会话权限";
:GET /sessions/{sid}/permission-view (鉴权+作用域);
:聚合 session_bindings + task_permissions + task_authorizations(confirmed);
:标注来源(预设/智能体建议已确认/用户放行)+作用域+最近变动;
:业务语言展示(允许读取/允许写入/禁止);
if (调整?)
  :新增/收窄/移除 + 确认;
  :POST /tasks/{tid}/permissions(含批量) → 审计;
  :受更高策略限制 → 403 E_POLICY_RESTRICTED;
endif
stop
@enduml
```

**（e）Web 前端请求路径与静态托管**

- 浏览器访问 `http://127.0.0.1:8080/ui/` → `StaticFiles(directory=server/web, html=True)` 直接返回 `index.html`；SPA 使用 **hash 路由**（`#/approvals`、`#/denials`…），hash 不经服务端，无需后端 rewrites，零构建。
- 所有数据请求走**同源**相对路径（`/approvals/pending` 等），由 `apiClient` 统一注入 `X-AgentGuard-Token`。
- 静态挂载路径选 `/ui`（而非根 `/`）以避免与现有 REST 路由冲突（`/events`、`/tasks`…）。

## 2.2 接口设计

> 设计原则：参数类型安全（避免字符串 Map）；粒度适中；所有管理端接口统一 `X-AgentGuard-Token` 鉴权 + 作用域；变更向后兼容（只增不删）。WS 契约不变，审批复用既有 `permit_request/permit_response`。

### 2.2.1 总体设计

**接口分类与稳定性**

| 分类 | 接口 | 稳定性 | 鉴权/作用域 | 批次 |
|---|---|---|---|---|
| 静态 | `GET /ui/*`（StaticFiles） | 稳定 | 本地静态资源，无敏感数据 | T20 |
| 完整性（改造） | `GET /verify/{session_id}` | 稳定 | admin 跨会话；exec/reader 自身会话 | T07 |
| 审批 | `GET /approvals/pending`、`GET /approvals/{id}`、`POST /approvals/{id}/decide` | 实验 | admin（集中）；exec 限自身会话 | T04 |
| 被拒 | `GET /denied`、`POST /denied/{id}/release`、`POST /denied/{id}/ignore` | 实验 | admin / 自身会话；放行写需 admin | T02/T11 |
| 偏好 | `GET /preferences/pending`、`POST /preferences` | 实验 | admin / 自身 | T01 |
| 建议 | `GET /suggestions`、`POST /suggestions/{id}/decide`、`GET/PUT /tasks/{tid}/automation-boundary` | 实验 | admin / 自身 | T05 |
| 会话权限 | `GET /sessions/{sid}/permission-view`、`POST /tasks/{tid}/permissions/batch`、`DELETE /tasks/{tid}/permissions/{pid}` | 实验 | admin / 自身会话；写需 admin | T06 |
| 策略/引导 | `GET /policy/summary`、`GET/PUT /policy/command-guard`、`GET /onboarding/check`、`GET /notifications` | 实验 | admin（读可放宽） | T09/T17/T18 |
| WS（不变） | `permit_request→permit_response`；新增下行 `approval_update`（可选） | 稳定 | `?token=` query | T03/T04 |

**接口变更策略**：审批/被拒/偏好/建议均**只增端点**，不改既有 `/authorize`、`/confirm` 语义；放行/批准内部**复用** `/confirm` 的授权回写，避免两套生效逻辑。**版本**：路径不加 `v2`，通过“只增字段、只增端点”保证向后兼容。

**统一错误码**

| 错误码 | HTTP | 含义 |
|---|---|---|
| `unauthorized` | 401 | 无/错 token |
| `E_AUTH_FORBIDDEN` | 403 | 角色不足（exec 调管理端点等） |
| `E_SESSION_SCOPE` | 403 | 越权访问非自身会话 |
| `E_POLICY_RESTRICTED` | 403 | 调整触及更高优先级策略 |
| `E_CONFIRMED_BY_MISMATCH` | 400 | split 下请求体自称与凭证主体不符 |
| `E_ALREADY_RESOLVED` | 409 | 审批/放行已被处理（幂等） |
| `E_AUTHORIZATION_STATE` | 409 | 授权状态非法 |
| `E_APPROVAL_EXPIRED` | 410 | 审批已超时收口 |
| `E_PREFERENCE_CONFLICT` | 409 | 偏好与更高规则冲突 |
| `E_SUGGESTION_OUT_OF_SCOPE` | 422 | 建议越界 |
| `E_APPROVAL_TIMEOUT` | 200/业务 | 审批超时（默认不放行） |
| `E_APPROVAL_UI_UNAVAILABLE` | 业务 | 弹窗载体不可用（转兜底） |

### 2.2.2 接口清单

> 每个接口给：签名/业务说明/前置条件/后置条件/异常映射。字段为**契约级**（类型标注，非实现）。

**① 完整性（改造 T07）`GET /verify/{session_id}`**
- 签名：`GET /verify/{session_id}`，头 `X-AgentGuard-Token`。
- 业务：重放 admitted 消息重算 Merkle 根，比对 `session_heads`。
- 前置：admin 可校验任意会话；exec/reader 仅自身绑定会话。后置：写 `admin_audit(action=verify)`。
- 异常：401 无 token；403 `E_SESSION_SCOPE`（越界）；响应沿用现有字段（`ok/degraded/state/...`）只增不删。

**② 审批（T04 批①）**
- `GET /approvals/pending?session_id=&task_id=&limit=&cursor=`：返回未处理审批列表。
  - 响应：`items[] { approval_id, session_id, task_id, agent, tool, operation, target(脱敏), reason, state(Waiting), created_at, expires_at, scope }`、`next_cursor`。
- `GET /approvals/{id}`：单个详情（同上单项 + 决策历史）。
- `POST /approvals/{id}/decide`
  - 请求体：`{ action: "approve"|"reject"|"reject_with_reason", scope?: "once"|"session"|"task"|"long", reason?: string, confirmed_by?: string }`。
  - 业务：迁移状态；`approve` 内部复用 `/confirm` 回写授权（`confirmed=1`）+ 审计；`split` 用凭证主体、`single` 用 `confirmed_by` 并标 `legacy`（与既有 `main.py:570-585` 一致）。
  - 前置：admin（集中审批）。后置：写 `admin_audit`，落审批决策。
  - 异常：409 `E_ALREADY_RESOLVED`（先到者为准）；410 `E_APPROVAL_EXPIRED`；400 `E_CONFIRMED_BY_MISMATCH`。

**③ 被拒（T02 / T11）**
- `GET /denied?session_id=&task_id=&status=&limit=&cursor=`：聚合 `audit_log` 中 `verdict=block` 的记录。
  - 响应：`items[] { denied_id, session_id, task_id, agent, tool, target(脱敏), reason, permission_basis, authorization_source, status("pending"|"released"|"ignored"), occurred_at }`、`next_cursor`。`permission_basis` 即 T11 的“为什么拒/定位规则”。
- `POST /denied/{id}/release`：`{ scope, reason? }`；复用 `/authorize`+`/confirm`，记作用域与审计。
  - 异常：409 `E_ALREADY_RESOLVED`；403 `E_POLICY_RESTRICTED`。
- `POST /denied/{id}/ignore`：标记“已忽略”，停止提示、保留记录。

**④ 偏好（T01）**
- `GET /preferences/pending`：列出“默认规则首次命中”待处理提醒（来源=T14 审计“默认命中”标记）。
- `POST /preferences`：`{ rule_ref, default_behavior:"allow"|"deny", choice:"keep"|"to_allow"|"to_deny"|"once", scope?:"once"|"session"|"task"|"long" }` → 写 `PreferenceDecision`（未确认不改默认）。
  - 异常：409 `E_PREFERENCE_CONFLICT`。

**⑤ 建议（T05）**
- `GET /suggestions?status=`：待确认建议（复用 `task_authorizations` 中 `source=agent_suggestion && confirmed=0`）。
- `POST /suggestions/{id}/decide`：`{ action:"confirm"|"reject"|"set_automation_boundary", boundary? }`。异常：422 `E_SUGGESTION_OUT_OF_SCOPE`。
- `GET/PUT /tasks/{tid}/automation-boundary`：自动化边界（显式、可撤销）。

**⑥ 会话权限（T06）**
- `GET /sessions/{sid}/permission-view`：`{ session_id, task_id, sources[] { type:"preset"|"suggestion_confirmed"|"user_release", path, operation, scope, by, last_changed_at }, latest_change }`；业务语言由前端映射。
- `POST /tasks/{tid}/permissions/batch`：`{ changes[] { path, level, action:"add"|"narrow"|"remove" } }`（批量调整）。
- `DELETE /tasks/{tid}/permissions/{pid}`：移除单条。

**⑦ 策略/引导（T09/T17/T18）**
- `GET /policy/summary`：`{ deploy_mode, state_store_type, auth_mode, command_guard:{enabled, list, risky_token_version}, reminder_frequency }`（含 T17 部署模式暴露）。
- `GET/PUT /policy/command-guard`：读/改命令纳管策略（默认开+名单+提醒频率，B1）。
- `GET /onboarding/check`：`{ ok, missing[], hints[] }`（缺 task/绑定/`/**` 权限写法等引导）。
- `GET /notifications?type=command|preference`：提醒回看（9.2.4 可回看）。

**⑧ WS 消息（契约不变 + 可选增量）**
- 保持上行 `hello/event/permit_request/lease_request/lease_release/heartbeat/instruction_ack`；下行 `hello_ack/permit_response/lease_result/lease_release_ack/event_ack/instruction`（见 `protocol.js`、`hub.py`）。
- 可选新增下行 `approval_update{approval_id, state}`：供插件在 ask 停等时订阅审批结论（若采用订阅而非轮询）。**不改既有消息字段**。

### 2.2.3 页面清单与路由 / Web 与侧边栏职责分工

**页面清单（SPA + hash 路由，静态托管于 `/ui`）**

| 路由 | 页面 | 主要接口 | 需求 |
|---|---|---|---|
| `#/login` | 输入 token 登录（存 sessionStorage） | 无（本地校验后调用 `GET /policy/summary` 验证） | T20 |
| `#/` | 总览（健康/部署模式/策略/角标） | `GET /policy/summary` | T20/T17 |
| `#/approvals` | 集中审批（列表 + 批量/历史） | `GET /approvals/pending`、`POST /approvals/{id}/decide` | T04 |
| `#/denials` | 被拒清单（放行/忽略/作用域） | `GET /denied`、`POST /denied/{id}/release` | T02 |
| `#/denials/{id}` | 拒绝详情（拒了什么+为什么+定位规则） | `GET /denied` | T11 |
| `#/permissions` | 会话权限控制台（来源/最近变动/批量调整） | `GET /sessions/{sid}/permission-view`、批量 | T06 |
| `#/suggestions` | 待确认建议 + 自动化边界 | `GET /suggestions`、decide | T05 |
| `#/preferences` | 执行后偏好提醒 | `GET /preferences/pending`、`POST /preferences` | T01 |
| `#/onboarding` | 引导/配置校验 | `GET /onboarding/check` | T18 |

**Web 与侧边栏职责分工（C1/B6 已决）**

| 维度 | 侧边栏（T19，CodeArts） | Web 控制台（T20） |
|---|---|---|
| 定位 | **快捷入口**：快速查看 + 即时操作 | **总体配置 / 集中管理 / 批量调整 / 历史回看** |
| 内容 | 待审批角标、被拒数、当前会话权限摘要、发起放行、打开 Web | 全部页面（审批/被拒/权限/建议/偏好/引导） |
| 数据 | 复用同一 server API | 复用同一 server API |
| 关系 | 点“打开 Web 控制台”进入 Web（内嵌/浏览器） | 与侧边栏状态一致、幂等不重复生效 |
| 禁止 | 不做全量配置界面（复杂配置引导跳 Web） | — |

### 2.2.4 前端 apiClient 设计（类型契约，不含实现）

```ts
// 契约层类型（供前端与后端对齐；实现由 codex 编写）
interface ApiError { status: number; code: string; message: string }
interface ApiResult<T> { ok: boolean; data?: T; error?: ApiError }

interface ApiClient {
  setToken(token: string | null): void;              // 存内存/sessionStorage，不落 cookie
  get<T>(path: string, query?: Record<string, string | number>): Promise<ApiResult<T>>;
  post<T>(path: string, body?: unknown): Promise<ApiResult<T>>;
  delete<T>(path: string): Promise<ApiResult<T>>;
}
```

- **token 传递**：`apiClient` 每次请求注入头 `X-AgentGuard-Token`（与后端 `_check_auth` 对齐）；token 仅存 `sessionStorage`/内存，**不写 cookie**。
- **拦截**：`401` → 清 token、跳 `#/login`；`403` → 展示“无权限/越权会话”；其余按 `ApiError.code` 映射中文提示。
- **XSS/脱敏**：动态文本一律 `textContent`/模板转义，**禁止 `innerHTML` 拼接**；敏感字段（路径/正文）由后端脱敏后再展示，前端不再二次还原。

## 2.3 数据模型

### 2.3.1 设计目标

- **业务场景**：支撑“审批双链路、被拒清单/放行、偏好确认、智能体建议、会话权限来源总览”五类前端页面，字段与 `spec.md` 第 6 章术语一致。
- **性能/容量**：单机 demo，聚合查询需分页（默认 50 条、游标翻页）；被拒清单从 `audit_log` 聚合，建 `(session_id, verdict)` 复合索引；审批/偏好/建议表按会话/任务过滤。
- **兼容策略**：**只增表/只增列**，不破坏既有 `events/audit_log/task_*` 结构与 `allow/deny/ask` 语义；新增表通过 `CREATE TABLE IF NOT EXISTS` 增量建立；不要求破坏性迁移。

### 2.3.2 模型实现

```plantuml
@startuml
skinparam classAttributeIconSize 0
class ApprovalRequest {
  sessionId : string
  taskId : string
  agent : string
  tool : string
  operation : string
  targetMasked : string
  reason : string
  state : ApprovalState
  scope : Scope
  expiresAt : number
  + decide(action, operator, scope) : ApprovalDecision
  + isExpired(now) : boolean
}

class ApprovalDecision {
  action : "approve"|"reject"|"reject_with_reason"
  scope : Scope
  operator : string
  trusted : boolean
  reason : string
}

class DeniedOperationItem {
  targetMasked : string
  reason : string
  permissionBasis : string
  authorizationSource : string
  status : "pending"|"released"|"ignored"
  occurredAt : number
  sessionId : string
  taskId : string
}

class PreferenceDecision {
  ruleRef : string
  defaultBehavior : "allow"|"deny"
  choice : "keep"|"to_allow"|"to_deny"|"once"
  scope : Scope
  state : "pending"|"handled"|"expired"
}

class AiSuggestion {
  targetRange : string
  changeContent : string
  reasonText : string
  boundaryRef : string
  status : "pending"|"confirmed"|"rejected"|"revoked"
}

class SessionPermissionView {
  sessionId : string
  taskId : string
  latestChangedAt : number
}

class PermissionSource {
  type : "preset"|"suggestion_confirmed"|"user_release"
  path : string
  operation : string
  scope : Scope
  changedBy : string
  lastChangedAt : number
}

enum ApprovalState {
  Waiting
  Approved
  Rejected
  Cancelled
  Expired
}
enum Scope {
  once
  session
  task
  long
}

ApprovalRequest "1" --> "0..1" ApprovalDecision : 结论
SessionPermissionView "1" *-- "0..*" PermissionSource : 组成
DeniedOperationItem "1" --> "0..1" PreferenceDecision : 可选偏好
AiSuggestion "1" --> "0..1" PermissionSource : 确认后生成
@enduml
```

**持久化策略（不含表结构细节）**

| 领域对象 | 落地方式 | 说明 |
|---|---|---|
| `ApprovalRequest`/`ApprovalDecision` | 新增 `approvals` 表（推荐，五态齐全）或扩展 `task_authorizations`（增加 `state/expires_at`） | 见第 5 章 D2；`approve` 时回写 `task_authorizations.confirmed=1` 复用既有生效逻辑 |
| `DeniedOperationItem` | **不新建表**，由 `GET /denied` 从 `audit_log`（`verdict=block`）聚合；`released/ignored` 状态记入轻量状态表或审计 | 避免重复存储；`permission_basis` 直接取审计列 |
| `PreferenceDecision` | 新增 `preferences` 表 | 记录用户、规则、结论、作用域、状态（第 6.1 节） |
| `AiSuggestion` | 复用 `task_authorizations`（`source=agent_suggestion`）+ 新增自动化边界配置存储 | 与既有 `/confirm` 闭环一致 |
| `SessionPermissionView`/`PermissionSource` | **计算视图**：聚合 `session_bindings`+`task_permissions`+`task_authorizations` | 不落库，实时组装并标注来源 |
| 生命周期/脱敏 | 审批/被拒目标一律后端脱敏；偏好/建议保留可追溯但不存正文 | 与 `redact_payload` 同口径 |

> 选择理由：能复用的（`task_authorizations`、`audit_log`）不另起炉灶，减少迁移风险；审批因需“等待/取消/超时”五态而建议独立表；会话权限视图是聚合读模型，无需物化。

## 2.4 技术栈 A 的具体落地

- **静态目录**：`server/web/`（顶层，与 `app` 包解耦）；结构建议 `index.html`、`app.js`（路由/启动）、`api.js`（apiClient）、`styles.css`、`pages/`（各页面 ES module）、`components/`（登录栏/角标/脱敏展示/错误提示）。
- **FastAPI 挂载**：`app.mount("/ui", StaticFiles(directory=<server/web 绝对路径>, html=True), name="ui")`；用 `Path(__file__).resolve().parent.parent / "web"` 定位（与启动 CWD 无关）；**在既有 REST 路由注册之后**挂载，避免抢占；不挂载 `data/`（数据库）。`/ui`（无尾斜杠）由 Starlette 自动 307 到 `/ui/`。
- **零构建**：浏览器直接加载 `<script type="module">`，无 npm/打包步骤；CSS 手写轻量样式。
- **apiClient**：见 2.2.4；同源相对路径调用，统一注入 `X-AgentGuard-Token`，统一错误码映射；登录后 token 存 `sessionStorage`。
- **XSS/脱敏**：模板渲染使用 `textContent` 或 `document.createElement`，**严禁 `innerHTML` 拼接用户/服务端数据**；敏感路径/正文由后端 `redact_payload` 脱敏后再返回，前端按脱敏内容展示。
- **降级**：Web 未启动时侧边栏给启动指引；Web 内接口 401 跳登录、403 显式提示。

## 2.5 安全设计

| 维度 | 方案 | 依据/约束 |
|---|---|---|
| 鉴权 | 所有管理端 REST 统一 `X-AgentGuard-Token` + `_check_auth(roles)`；WS 沿用 `?token=` query | 复用 `auth.py`/`main.py:120-132`，不新增绕过路径 |
| 作用域 | 读：admin 全量、exec/reader 仅自身绑定会话（`_check_session_scope`）；写（decide/release/batch/命令名单/权限）需 admin | `main.py:140-150`；跨会话查看/调整返回 403 |
| 脱敏 | 后端 `redact_payload` 统一脱敏；被拒/审批目标字段脱敏；前端不再还原正文 | `audit.py:198`；隐私优先（C3） |
| 防冒充（审批） | 审批决策必须 admin 凭证；`split` 下 exec 不能对自己申请 confirm；`single` 下请求体自报记 `legacy` 并告警 | `main.py:570-585`；T13 加固 |
| CSRF | **不使用 Cookie 会话**，改用自定义头 `X-AgentGuard-Token`；跨站请求无法自动附带自定义头，天然缓解 CSRF；同源 `127.0.0.1` 绑定 | 方案 A 本地 token |
| 本地 token 存储 | 仅 `sessionStorage`/内存，不写 Cookie、不放 URL；XSS 面由“禁 innerHTML”约束 | 降低泄露面 |
| 边界如实 | `single` 审批可信度弱、无外部可信根、命令仅工具名/风险特征级——UI/文档一致披露 | `spec.md` 8.6 |

# 三、本批次任务拆分（候选）

> 供用户据此编写给 codex / dsh 的交流文档。owner 缩写：**codearts**=总体规划+联调评审+CodeArts 插件编码；**dsh**=DSH 插件编码；**codex**=server 后端+本地 Web 前端+审计修 bug；**oberisuku**=真机/构建/提交裁决。验收列均对应 `spec.md` 相应验收条件。

| 编号 | 任务 | owner | 依赖 | 关键落点 | 验收（可复现） |
|---|---|---|---|---|---|
| B01 | T20 Web 前端基础设施 | codex | 无 | `server/web/` + `StaticFiles /ui` + `api.js` | 打开 `/ui` 可登录；apiClient 注入 token；401 跳登录；错误提示/脱敏展示生效 |
| B02 | T07 `/verify` 鉴权+作用域 | codex | 无 | `main.py:verify` | 无 token→401；exec/reader 越界→403 `E_SESSION_SCOPE`；admin 正常；`admin_audit` 有记录 |
| B03 | T14 非消息幂等 + `reminder` 兼容（含“默认命中”审计字段） | codex | 无 | `audit.py`、`rules/l1_structure.py` | 重复 `tool_result` 仅记一次/标 deduped；`reminder` 不 BLOCK；默认命中可审计 |
| B04a | T10 会话身份口径（后端） | codex | B02 | 会话派生/`/bind` 口径 | 同工作区多对话可区分（或明确提示）；缺配置给引导 |
| B04b | T10 CodeArts 绑定自愈 | codearts | B04a | `hooks/src/index.ts` 对齐 `rebindAll` | Hub 后启动/重连后 CodeArts 自动补绑成功；不永久未绑定 |
| B05 | T04 批① 审批状态机 + `GET /approvals/pending` | codex | B02 | `approvals.py` | 五态流转；聚合列表含脱敏目标/原因/来源；decide 复用 confirm 幂等 |
| B06 | T02 `GET /denied` 聚合 + 放行/忽略 | codex | B02 | `denied.py` | deny 后清单可见且带 `permission_basis`；放行带作用域+审计；重复放行 `E_ALREADY_RESOLVED`；空态友好 |
| B07 | T03 ask 停等（DSH） | dsh | B05 | `extension-dsh/.../intercept.js` | 动作边界停等；宿主弹窗/answerer；批准继续/拒绝终止；超时收口不放行 `E_APPROVAL_TIMEOUT` |
| B08 | T04 批② CodeArts 即时弹窗/通知 + 审批对接 | codearts | B05,B07 | `hooks/src/index.ts`、`approval.ts` | CodeArts ask 弹窗/通知、等待结论；批准继续/拒绝终止；载体缺失转兜底 |
| B09 | T19 侧边栏 + Web 启动入口 | codearts | B05,B06,B10 | `hooks/src/sidebar.*` | 快捷入口（待审批/被拒/当前会话权限/放行/打开 Web）+ 角标；打开 Web；无权限拒绝（载体见 D1） |
| B10 | T06 会话权限视图（后端）+ Web 权限台 | codex | B02,B04a | `session_view.py` + Web 页 | 展示绑定任务/来源/最近变动；批量调整确认后生效+审计；无权限 403 |
| B11 | T05 建议 UI（后端+Web） | codex | B05 | `suggestions.py` + Web 页 | 建议含范围/内容/理由；确认才生效；自动化边界可设可撤；越界 `E_SUGGESTION_OUT_OF_SCOPE` |
| B12 | T01 偏好提醒（后端+Web + CodeArts 呈现） | codex；codearts | B03 | `preferences.py` + Web 页；CodeArts 提醒 | 默认规则执行后必提醒；确认才生效；可追溯；未响应不改默认 |
| B13 | T11 拒绝原因视图 | codex | B06 | 复用 `/denied` + Web 页 | “拒了什么+为什么拒+定位规则”；脱敏但依据可读；依据缺失标“需复核” |
| B14 | T18 引导/配置校验 | codex | B04a | `onboarding.py` | 初始化引导可用；`/**` 覆盖校验提示；缺配置给补救步骤 |
| B15 | T09 命令纳管默认开 + 提醒（策略/dsh/CodeArts） | codex；dsh；codearts | B03 | `policy.py`、`intercept.js`、`hooks` | 默认开+名单+风险特征；统一审计标注；CodeArts 通知/侧边栏+Web 可回看；口径工具名级 |
| B16 | 联调评审 + 更新日志 | codearts（主导）+ 全员 | 全部 | 联调 + `docs/DEVELOPMENT.md` | 端到端贯通；`pytest` 全绿、`tsc --noEmit` 0、DSH e2e 两次 0；追加更新日志（含“采用的架构”） |

**依赖顺序（拓扑）与并行建议**

1. **起步（无前置，可并行）**：B01（T20）、B02（T07）、B03（T14）。
2. **第二层**（依赖 B02）：B04a、B05、B06。
3. **第三层**：B07（dsh 停等）与 B08（CodeArts 弹窗）**必须同批联调**（依赖 B05）。
4. **第四层**：B09（侧边栏）、B10（权限台）、B11（建议）、B13（拒绝视图）。
5. **第五层**：B12（偏好）、B14（引导）、B15（命令纳管）。
6. **收尾**：B16 联调评审 + 更新日志。

**联调点（按 agent 协同）**

- **审批双链路**：B05（server）↔ B07（dsh 停等）↔ B08（CodeArts 弹窗）——三端同批，先到者为准、幂等不重复生效。
- **被拒放行**：B06（`/denied`）↔ B09（侧边栏“被拒”）↔ Web 清单页（B01+B06）。
- **会话权限**：B10（`permission-view`）↔ Web 权限台 ↔ B09 侧边栏快捷视图——同一数据源、状态一致。
- **命令提醒**：B15（dsh 判定）→ Hub 审计 → B08/B09（CodeArts 通知/侧边栏）+ Web 回看——口径一致。
- **鉴权/作用域**：全部页面与侧边栏共用 B02 的 `_check_auth/_check_session_scope`。

# 四、最小可演示路径（MVP demo 顺序）

> 目标：以最少步骤现场演示“**弹窗审批 + 被拒清单 + 会话权限控制台 + CodeArts 侧边栏**”。前提：Hub 已启动、CodeArts 与 DSH 插件已加载最新构建（CodeArts 需同步 `.codeartsdoer/plugin` 并重启）。

1. **启动与登录**：浏览器打开 `http://127.0.0.1:8080/ui/`，输入 admin token 登录 → `#/` 总览显示健康/部署模式/命令纳管状态（验证 B01/B15 策略读）。
2. **弹窗审批（即时链路）**：在 CodeArts 触发一次会命中 `ask` 的文件写 → CodeArts 弹出/通知审批（B08）→ 点“批准（本会话）” → 操作继续执行；同一步也可在 Web `#/approvals` 看到该请求并处理（验证 B05/B08 双链路先到者为准）。
3. **被拒清单 + 放行**：触发一次 `deny`（如越界路径）→ 打开 Web `#/denials`（B06）看到该条含“拒了什么+为什么拒”，点“放行（本会话）” → 审计记录作用域（验证 B06/B13）。
4. **会话权限控制台**：Web `#/permissions`（B10）查看当前会话绑定任务、权限来源（预设/用户放行）、最近变动；批量收窄一条权限并确认（验证 B10）。
5. **CodeArts 侧边栏**：打开 CodeArts 左侧边栏（B09）→ 看到“待审批/被拒”角标计数 → 点“当前会话权限”快捷查看 → 点“打开 Web 控制台”跳到 Web（验证 B09 与 Web 同源一致）。
6. **（可选）命令纳管提醒**：执行一条命令工具 → CodeArts 通知/侧边栏与 Web“命令与拒绝记录”出现提醒，标注工具名/风险特征/结论（验证 B15）。

> 最少子集 = 步骤 1→2→3→4→5；步骤 6 为加分项。全程不依赖真实无损暂停（D-5 仍不做）、不宣称 syscall 级拦截。

# 五、仍需用户拍板的设计点

> 逐条给出“现象→原因→结论性判断→推荐值”，供确认；不确认项按“推荐值”推进。

**D1（重点）CodeArts 侧边栏载体如何落地**
- 现象：仓库内 CodeArts 插件是 **OpenCode hook 形态**（`.codeartsdoer/package.json` 仅依赖 `@opencode-ai/plugin`，`extension/hooks` 只导出 hooks 对象，无 `contributes.views`）。
- 原因（结论性）：这**不是配置错误，而是载体能力缺口**——当前 hook 载体没有声明式 Webview/侧边栏 API，无法直接做出 `spec.md` 9.3 的“左侧边栏 Webview”。
- 方案：(A) 新增一个真正的 IDE 扩展外壳工程（含 `contributes.views` + Webview，工作量大、依赖 CodeArts 扩展 SDK）；(B) 退化为“通知 / 状态栏 / 命令面板快捷入口 + 一键用系统浏览器打开 Web 控制台”（零构建、低风险、最快出演示，仍满足“快捷入口 + Web 启动”的业务价值）；(C) 先 B 后 A。
- **推荐：MVP 采用 (B)**，把“侧边栏 Webview”作为后续增强。请裁决。

**D2 审批请求的存储方式**
- 方案：复用 `task_authorizations` 扩展状态字段 vs 新建 `approvals` 表。
- **推荐：新建轻量 `approvals` 表**（支持“等待/批准/拒绝/取消/超时”五态），决策时回写 `task_authorizations.confirmed=1` 复用既有生效逻辑。请确认。

**D3 Web 端鉴权与 token 存储**
- 方案：`X-AgentGuard-Token` 头 + `sessionStorage`（无 Cookie）vs 后端下发本地会话 Cookie。
- **推荐：token 头 + sessionStorage**（天然缓解 CSRF、复用现有 `_check_auth`）。请确认。

**D4 静态资源目录与挂载路径**
- 方案：`server/web/` 挂载到 `/ui`（推荐）vs `server/app/static` 挂根。
- **推荐：`server/web/` + `/ui`**（与 `app` 包解耦、不与 REST 路由冲突）。请确认。

**D5 前端形态**
- 方案：单页 SPA + hash 路由（推荐、零构建、单入口）vs 多页 MPA。
- **推荐：SPA + hash 路由**。请确认。
# 六、命令类工具三态裁决与分级可配置 · 实现方案

> 本章为 `spec.md` 第 10 章（命令 ask 三态 + 分级可配置，AC1–AC12）的**实现方案（HOW）**，追加于既有设计之上，不覆盖前五章。**只描述架构、契约、落点，不写业务代码**。术语与 `spec.md` 10.4 一致（`CommandPolicy` 字段名保持原样）。

## 6.0 与存量代码的关系分析（结论性）

> 判定口径与前章一致：100%＝需求与存量一致；75%＝入口/数据在、缺三态或展示；50%＝有数据无载体；25%＝仅有雏形。所有引用精确到文件:行号。

**已实现 / 部分实现 / 缺失**

| 需求能力 | 存量情况 | 代码位置 | 结论 |
|---|---|---|---|
| 许可三态映射（block→deny / suspicious→ask / ok→allow） | 已有映射，但命令永远拿不到 suspicious | `server/app/hub.py:207-208` | **75%**：链路在、输入缺 ask |
| L4 命令高危拦截（destructive / risk_tokens → BLOCK） | 仅产出 OK/BLOCK，无 SUSPICIOUS | `server/app/rules/l4_behavior.py:71-79` | **50%**：只有 deny/allow 两态 |
| L5 命令工具裁决 | 命令工具**直接 `return Verdict.OK`** 跳过 | `server/app/rules/l5_task_permission.py:52-54` | **25%**：命令未纳入任务权限 |
| 命令裁决触发审批（ask→审批→重放） | 仅文件类 `perm.decision=="ask"` 触发；命令 `permission_decision=None` | `server/app/main.py:271-278`、`l5_task_permission.py:53` | **50%**：触发点在、命令走不到 |
| 审批单建单（`approvals`） | 表要求 `path/path_canonical/client_os NOT NULL`，`file_target` 强依赖 path | `server/app/permission_reviews.py:18-38、101-117、132-158` | **50%**：文件闭环在，命令无 path 建单失败（403 `E_POLICY_RESTRICTED`） |
| 审批决策 decide→重放 | decide 走 `file_target`+`grant` 写文件授权 | `permission_reviews.py:287-316、172-187` | **50%**：命令无文件授权路径 |
| `/policy/command-guard` 读写端点 | **不存在任何 `/policy/*` 路由**（`main.py` 仅到 `/health`、`/ui/auth`） | `server/app/main.py:647-665`、全仓无 `policy.py` | **0%（缺失）** |
| 命令词表/上报（DSH） | `RISK_TOKENS` 仅危险词；permit 帧仅带 `destructive/risk_tokens`，未带 `command_guard/in_guard_list/risk_tokens_version` | `extension-dsh/src/command_risk.js:26-34、87-97`、`hub_client.js:507-531` | **75%**：分类能力在、口径需对齐 |
| 命令 ask 分支（CodeArts） | `awaitApproval`+重放已就绪；命令分支未上报纳管三元组 | `extension/hooks/src/index.ts:137-178、218-238` | **75%**：停等在、补上报与验收 |
| 管理审计载体 | `admin_audit` 表在，可写 principal/action/target/digest | `server/app/audit.py:161-177、827-840` | **100%**（复用） |

**根因（结论性复述）**：命令 ask 从不触发，是**服务端裁决缺口（设计缺口）**，非配置错误——L4 对命令只产 OK/BLOCK、L5 对命令直接 OK，`hub.py` 映射后不可能出现 `ask`。因此本轮核心是“服务端补三态裁决 + 可配置分级 + 命令级审批数据 + 三端对齐”，插件停等逻辑（已就绪）只补上报与验收。

## 6.1 实现模型

### 6.1.1 上下文视图

> 节点只显示接口名；标注协议与频率。服务端为唯一裁决方，插件只上报特征、不改写裁决。

```plantuml
@startuml
skinparam componentStyle rectangle
actor "管理员" as A
node "CodeArts 插件\n(extension/hooks)" as CA
node "DSH 插件\n(extension-dsh)" as DSH
node "Web 控制台\n(/ui, 静态)" as WEB

package "AgentGuard Hub (FastAPI 127.0.0.1:8080)" as HUB {
  [WS /ws/agent\npermit_request→permit_response] as WS
  [PolicyService\nGET/PUT /policy/command-guard] as POL
  [rule engine L4→L5\n命令三态判定] as RULE
  [ApprovalService\n/approvals/* decide] as APR
  [admin_audit / command_policy] as DB
}

A --> WEB : 配置/审批(HTTP, 低)
WEB ..> POL : GET/PUT 策略\n(X-AgentGuard-Token, 低)
WEB ..> APR : GET pending / decide(低)
CA --> WS : permit_request\n(destructive/risk_tokens/command_guard/\nin_guard_list/risk_tokens_version, 高频)
DSH --> WS : permit_request(同上, 高频)
WS --> RULE : TOOL_PRE_EXECUTE 过 L4→L5
RULE --> POL : 读 CommandPolicy 内存快照(热更新, 高频)
RULE --> APR : ask→建审批单(中频)
POL --> DB : policy_version 乐观锁+审计
APR --> DB : ApprovalRequest 五态+决定审计
@enduml
```

### 6.1.2 服务/组件总体架构

> 组件只显示职责；依赖标注调用语义。**命令裁决链路** = 插件上报特征 → L4 词表三态 → L5 任务维度 → hub 映射 → 审批/重放。

```plantuml
@startuml
skinparam componentStyle rectangle
package "server/app" as S {
  [PolicyService (新增 policy.py)\n模型/校验/乐观锁/审计] as POL
  [L4Behavior (改造)\n命令词表三态 deny/ask/allow] as L4
  [L5TaskPermission (改造)\n命令并入任务权限+只读任务约束] as L5
  [main.process_event (改造)\n命令 ask 触发审批] as PE
  [permission_reviews (改造)\napprovals 支持 tool:<工具名>] as APR
  [AuditStore (改造)\n新增 command_policy/command_policy_audit 表] as DB
}
package "插件" as P {
  [CodeArts index.ts\n上报补齐/命令 ask 验收] as CA
  [DSH command_risk.js/hub_client.js/intercept.js\n词表对齐/上报补齐] as DSH
}
POL --> DB : 读写策略(低)
L4 --> POL : get_policy()(高频只读)
L5 --> DB : 判定只读任务(中频)
PE --> APR : request_approval(中频)
APR --> DB : 建单/decide(中频)
CA --> PE : permit_request(高频)
DSH --> PE : permit_request(高频)
@enduml
```

**模块与文件落点（本轮增量）**

| 归属 | 目录/文件 | 改造内容 |
|---|---|---|
| server | `server/app/policy.py`（**新增**） | `CommandPolicy` 数据模型、默认值、存储读写、`GET/PUT /policy/command-guard` 路由、校验与审计 |
| server | `server/app/rules/l4_behavior.py`（改造 `__call__` `71-79`） | 命令工具按 `deny_tokens/ask_tokens/allow_tokens/unknown/out_of_list/unparsable` 产三态；注入 `policy_provider` |
| server | `server/app/rules/l5_task_permission.py`（改造 `52-54`） | 命令分支不再直接 OK，叠加“只读任务对写类命令”的 `readonly_task_command_action`；`allow_tokens` 仍放行 |
| server | `server/app/main.py`（改造 `89-94`、`271-278`、路由挂载） | 构造 L4 注入 policy provider；`process_event` 命令 ask 触发审批并带 tool 目标；`include_router(policy_router)` |
| server | `server/app/permission_reviews.py`（改造 `18-38、101-158、287-316`） | `approvals` 支持 `target_type='tool'`、`tool:<工具名>` 目标；decide→一次性放行凭证；409/410 语义不变 |
| server | `server/app/audit.py`（改造 `init` `306-316`） | 增量建 `command_policy`、`command_policy_audit` 表；`approvals` 增量列（`target_type/request_digest/call_id/command_basis`） |
| dsh | `extension-dsh/src/command_risk.js`、`hub_client.js`、`hooks/intercept.js` | `risk_tokens` 对齐“deny∪ask∪allow”词表并集；permit 帧补 `command_guard/in_guard_list/risk_tokens_version` |
| codearts | `extension/hooks/src/index.ts` | 命令 permit 帧补 `command_guard/in_guard_list/risk_tokens_version`；命令 ask 走 `awaitApproval` 验收 |

> 选择理由：策略以独立 `policy.py` 承载，避免 `main.py` 继续膨胀；L4 只做“词表三态”（无 path、纯特征），L5 做“任务维度”（需查库判只读），职责单一、可单测；审批数据在既有 `permission_reviews.py` 内做“tool 目标”扩展，复用现有五态机与 409/410 语义，最小改动。

### 6.1.3 实现设计文档

**（a）命令三态裁决活动图（服务端 L4→L5→hub）**

```plantuml
@startuml
start
:permit_request(tool + 特征) 到达 hub;
:process_event → TOOL_PRE_EXECUTE;
if (tool 命中 commandGuardList 且 command_guard=on ?) then (是)
  :L4: 取命中词 vs 策略 deny/ask/allow 词集;
  if (destructive=true 或 命中 deny_tokens ?) then (是)
    :deny → Verdict.BLOCK; 记 basis;
    stop
  elseif (命中 allow_tokens ?) then (是)
    :allow → Verdict.OK;（只读任务下亦 allow）;
    stop
  elseif (命中 ask_tokens ?) then (是)
    :ask 候选（SUSPICIOUS）;
  elseif (名单内未知) then (是)
    :按 unknown_action;
  else (unparsable)
    :按 unparsable_action;
  endif
  :L5: 若会话为只读任务 且 命令为写类(非 allow_tokens);
  if (readonly_task_command_action=deny ?) then (是)
    :升级 BLOCK(deny);
  else
    :保持/置 SUSPICIOUS(ask);
  endif
else (名单外)
  :按 out_of_list_action（默认 allow）;
endif
:返回综合 verdict;
:hub 映射 block→deny / suspicious→ask / ok→allow;
if (decision=ask ?) then (是)
  :request_approval 建 tool:<工具名> 审批单(Waiting);
  :permit_response(decision=ask, approval_id);
else
  :permit_response(decision=deny/allow);
endif
stop
@enduml
```

**（b）命令级审批状态机（复用五态，目标为 `tool:<工具名>`）**

```plantuml
@startuml
[*] --> Waiting : ask 建单 (target_type=tool,\ntarget=tool:<工具名>, request_digest/call_id)
Waiting --> Approved : admin decide approve\n(生成一次性放行凭证)
Waiting --> Rejected : decide reject
Waiting --> Cancelled : cancel/会话结束
Waiting --> Expired : 超时(默认不放行 E_APPROVAL_TIMEOUT)
Approved --> [*] : 重放 permit→命中已批准→allow(消费)\n+ 审计
Rejected --> [*] : 不执行 + 审计
Cancelled --> [*] : 审计
Expired --> [*] : 审计 + E_APPROVAL_TIMEOUT
note right of Waiting
  同一 (session,tool,call_id/request_digest) 的 Waiting 去重复用；
  decide 先到者为准，后到 409 E_ALREADY_RESOLVED，超时 410 E_APPROVAL_TIMEOUT 归 410 E_APPROVAL_EXPIRED。
end note
@enduml

## 6.2 策略存储与 `/policy/command-guard` 端点

### 6.2.1 存储位置与格式

- **推荐落地：复用现有 SQLite（`settings.db_path`，与 `AuditStore` 同库），新增单行表 `command_policy`**。理由：与 `admin_audit`、`approvals` 同库，事务天然支持乐观锁与审计原子性；WAL 已开启（`audit.py:311`），无需额外文件锁；比“数据目录 JSON + 文件锁”更少并发陷阱。
- **表结构（逻辑约束，非最终列类型）**：`command_policy(id INTEGER PK CHECK(id=1), payload TEXT NOT NULL /* CommandPolicy 全字段 JSON */, policy_version INTEGER NOT NULL, updated_by TEXT, updated_at REAL)`。单行 `id=1` upsert；`payload` 存 10.4.1 全部字段（`payload` 内也冗余存 `policy_version/updated_by/updated_at` 以便直接返回）。
- **初始化**：在 `AuditStore.init()`（`audit.py:306-316`，当前 `executescript(_SCHEMA + review_schema)`）追加 `policy_schema`，`CREATE TABLE IF NOT EXISTS`；并在无记录时以“内置默认”插入 `policy_version=1`。默认值严格按 `spec.md` 10.4.1（`guardCommands=true`、`commandGuardList` 含 `pwsh/bash/shell/exec/run/command/terminal`、`deny_tokens` 高危集、`ask_tokens` 灰名单、`allow_tokens` 含 `ls/dir/cat/type/pwd/echo/head/tail/grep/find/git status/git diff/git log`、`unknown_action=ask`、`out_of_list_action=allow`、`readonly_task_command_action=ask`、`unparsable_action=ask`、`reminder_frequency=high_risk_only`、`risk_tokens_version=dsh-risk-2026-12`）。
- **热更新**：`PolicyService` 持一份**进程内不可变快照**（启动加载；PUT 成功后原子替换）。L4 通过 `policy_provider()` 读快照，实现“改策略即时生效、无需重启”（AC8）。**约束**：demo 以单 worker 运行（`uvicorn --workers 1`）；若多 worker，需每请求查库或版本比对，本章不展开（列入边界）。

### 6.2.2 端点契约

**类型契约（Python/Pydantic，仅供对齐；实现由 codex 编写）**

```python
Action = Literal["allow", "ask", "deny"]
ReadonlyAction = Literal["ask", "deny"]
ReminderFreq = Literal["every", "first", "high_risk_only"]

class CommandPolicy(BaseModel):
    guardCommands: bool = True
    commandGuardList: list[str]              # 非空
    deny_tokens: list[str]                   # 非空
    ask_tokens: list[str]
    allow_tokens: list[str]                  # 非空
    unknown_action: Action = "ask"
    out_of_list_action: Action = "allow"
    readonly_task_command_action: ReadonlyAction = "ask"
    unparsable_action: ReadonlyAction = "ask"
    reminder_frequency: ReminderFreq = "high_risk_only"
    risk_tokens_version: str
    policy_version: int = 1
    updated_by: str | None = None
    updated_at: float | None = None

class CommandPolicyUpdate(BaseModel):        # PUT 请求体
    policy: CommandPolicy                    # 携带客户端所见旧 policy_version
    updated_by: str                          # admin 主体（split 用凭证主体覆盖校验）
```

**`GET /policy/command-guard`**
- 鉴权：`admin`（读可放宽到 `reader`，按 `_check_auth`，`main.py:123-135`）。前置：无。后置：无副作用。
- 响应：`CommandPolicy` 全字段（含 `policy_version/updated_by/updated_at`）。异常：401 无 token；403 `E_AUTH_FORBIDDEN`。

**`PUT /policy/command-guard`**
- 鉴权：`admin`（禁止执行凭证写全局策略，`spec.md` 10.2.1-8）。前置：请求体携带的 `policy_version` 必须等于库中当前版本。
- 校验（任一失败即整体拒绝、不部分生效）：① `guardCommands` 布尔；② `commandGuardList/deny_tokens/allow_tokens` 非空且元素为去重小写字符串（`ask_tokens` 允许空）；③ 三个 action 枚举合法（`unknown/out_of_list∈allow|ask|deny`，`readonly/unparsable∈ask|deny`）；④ `reminder_frequency` 合法；⑤ 词表元素不得含空白（短语 `git status` 以内部单空格分隔，允许）。
- 后置：`policy_version+1`、写 `updated_by/updated_at`、持久化、写配置审计（见 6.5）、原子刷新内存快照。
- 异常映射：401 无 token；403 `E_AUTH_FORBIDDEN`；**409 `E_POLICY_VERSION_CONFLICT`**（乐观锁失败，客户端需刷新重试）；**422 `E_POLICY_INVALID`**（字段非法，响应体带 `field` 说明）。
- **乐观锁实现**：`UPDATE command_policy SET payload=?, policy_version=policy_version+1, updated_by=?, updated_at=? WHERE id=1 AND policy_version=?`；`rowcount==0` → 409。同版本重复提交（幂等）：若 `policy_version` 与库一致且内容相同，返回当前策略（幂等成功，不报错）。

## 6.3 L4/L5 改造落点与 verdict 传播链路

### 6.3.1 三端词表口径（前置契约，必须先定）

> 服务端拿不到命令原文（隐私约束：只上报特征、不上报原文），因此“分词”发生在插件侧，服务端做“归类→动作”。为保证三端一致，**必须统一分词算法与词表**：
- **分词算法（三端同一）**：按空白与 shell 分隔符 `; | & ( ) < >`（含 Windows `&`、`|`）切分 → 去首尾引号 → 取末段路径名（去 `/`、`\` 前缀）→ 小写 → 精确保留。`allow_tokens` 里的短语（如 `git status`）按**连续 token 二元组**匹配。
- **上报口径**：插件上报 `risk_tokens` = **命中 `deny_tokens ∪ ask_tokens ∪ allow_tokens` 的全部词（并集、去重）**，而非仅危险词（这是当前 DSH `RISK_TOKENS` 只含危险词必须修正的点）；同时上报 `destructive`（命中 deny 集，或危险组合）、`command_guard`、`in_guard_list`、`risk_tokens_version`。
- **服务端归类**：用策略对 `risk_tokens` 求交得到命中集合 → 命中 deny 集→deny；否则命中 allow 集→allow；否则命中 ask 集→ask；否则名单内→`unknown_action`；名单外→`out_of_list_action`；`parsed=false`→`unparsable_action`。

### 6.3.2 L4 改造（`server/app/rules/l4_behavior.py`）

- **注入扩展点**：`L4Behavior.__init__` 增加可选 `policy_provider: Callable[[], CommandPolicy | None]`（`main.py:89-94` 构造时传入 `policy_service.current`）。`None` 时回退到旧 YAML `dangerous_tokens`（保持既有 66 项基线不破坏）。
- **落点**：`__call__` 第 `71-79` 行“命令高危特征”分支改造为“命令三态判定”：
  1. `tool` 命中 `commandGuardList` 且 `command_guard=='on'` 时进入；
  2. `destructive is True` 或 `risk_tokens ∩ deny_tokens` 非空 → `LayerResult(Verdict.BLOCK, basis)`（命中词写入 reason）；
  3. 否则 `risk_tokens ∩ allow_tokens` 非空 → `LayerResult(Verdict.OK)`；
  4. 否则 `risk_tokens ∩ ask_tokens` 非空 → `LayerResult(Verdict.SUSPICIOUS)`；
  5. 否则若 `parsed is False` → 按 `unparsable_action`（ask→SUSPICIOUS / deny→BLOCK）；
  6. 否则名单内未知 → 按 `unknown_action`；名单外 → 按 `out_of_list_action`。
  - 结果同时写入 `ctx.extra["command_decision"] = {decision, basis, hits, category}`，供 L5 与审计读取。**L4 不判只读任务**（无任务上下文），只做词表级三态。
- **兼容**：旧 `/events` 通道或未带 `command_guard` 的命令事件沿用 `dangerous_tokens` 旧语义（仅 deny/allow），不影响既有用例。

### 6.3.3 L5 改造（`server/app/rules/l5_task_permission.py`）

- **落点**：第 `52-54` 行命令分支不再 `return Verdict.OK`，改为：
  1. 读 `ctx.extra.get("command_decision")`（L4 已算）；
  2. 若为空（未触发 L4 判定，例如名单外）→ 保持原 OK；
  3. 判定“只读任务”：新增 `permission_service.is_readonly_task(session_id)`（基于 `store.list_permissions(task_id)` 无任何 `write` 级规则 + `list_authorizations` 无 `confirmed=1 && operation=write` 有效授权；结论与依据写入 `ctx.extra` 供审计，AC6）；
  4. 若只读任务 **且** 命令为“写类/非只读”（L4 判定为 ask/unknown/unparsable，**且未命中 allow_tokens**）→ 按 `readonly_task_command_action`：`deny`→`Verdict.BLOCK`；`ask`→保持 `SUSPICIOUS`；
  5. **命中 `allow_tokens` 的纯只读命令仍 `OK`**（优先于只读任务动作，AC6/10.1.1-4）；
  6. 将合并后的 `{decision,basis}` 写回 `ctx.extra["permission_decision"]`（构造 `Decision(decision=..., basis=...)` 以便 `process_event` 复用 `request_approval`）。
- **约束**：命令工具的 `Decision` 无 `path`；`request_approval` 需按 6.4 的 tool 目标分支处理，不再要求 path。

### 6.3.4 verdict 传播与 hub 映射完整链路

```
插件 permit_request{tool, destructive, risk_tokens, command_guard, in_guard_list, risk_tokens_version, call_id, client_os, ...}
  → hub._dispatch permit 分支 (hub.py:166-221) 组 TOOL_PRE_EXECUTE event，payload 透传上述字段
  → process_event → engine.evaluate (L1→L2→L4→L5)
      L4: 命令词表三态 → BLOCK(deny)/SUSPICIOUS(ask)/OK(allow)，写 ctx.extra["command_decision"]
      L5: 叠加只读任务约束，合并结论写 ctx.extra["permission_decision"]（Decision 无 path）
  → process_event: verdict==SUSPICIOUS 且 perm.decision=="ask" → request_approval(tool 目标)
  → result={"verdict": verdict.value} (main.py:270)
  → hub 映射 {block:deny, suspicious:ask}.get(verdict, allow) (hub.py:208)
  → permit_response{decision, reason, approval_id/expires_at}
```

- **关键点**：`hub.py:208` 映射**无需改动**（继续 `block→deny / suspicious→ask / ok→allow`）；只要 L4/L5 能产出 `SUSPICIOUS`，命令即得 `ask`。这印证“最小改动补 ask”。
- **`process_event` 改造**（`main.py:271-278`）：当前 `if ev._permit_request and perm:` 命令无 path 时 `perm.decision` 可读、`request_approval` 需支持 tool 目标。保持“仅 `ask` 建单”，`deny` 不建单直接阻断。

## 6.4 命令级（无 path）审批数据与 decide→重放

> 目标：让 AC2/AC10 的“ask→审批→重放”在**命令无 path** 时真正闭环。核心是把“文件路径目标”抽象为“工具名目标”，并让批准后的“放行”成为**一次性命令凭证**，而不是写入文件授权。

### 6.4.1 数据模型（`approvals` 扩展 + 类图）

**`approvals` 表增量列**（在 `permission_reviews.py:18-38` 的 `SCHEMA` 上 `ALTER`/`_ensure_columns` 增量补，不重建）：

| 列 | 语义 |
|---|---|
| `target_type` TEXT NOT NULL DEFAULT 'file' | `file` \| `tool` |
| `tool` TEXT（已有） | 命令工具名，如 `pwsh` |
| `request_digest` TEXT | 命令特征摘要（`tool+destructive+risk_tokens` 的哈希，不含原文），用于去重与重放匹配 |
| `call_id` TEXT | 插件的工具调用唯一 id（若上报），重放精确匹配首选键 |
| `command_basis` TEXT | 命令裁决依据（命中词集/名单外/只读任务等），供审批展示 |

**`path/path_canonical/client_os` 放宽**：命令目标时 `path='tool:<工具名>'`、`path_canonical='tool:<工具名>'`、`client_os` 可存 `'any'`；`operation` 命令存 `'execute'`（DB 列 `operation TEXT` 无枚举 CHECK，兼容）。唯一索引：文件沿用原四元组；命令另建 `UNIQUE(session_id,task_id,agent,tool,request_digest) WHERE state='Waiting' AND target_type='tool'`。旧库通过 `_ensure_columns` 幂等补列（`audit.py` `_ensure_columns` 机制，`permission_reviews.py` 与 `audit.py:314` 联动）。

```plantuml
@startuml
skinparam classAttributeIconSize 0
class ApprovalRequest {
  targetType : "file"|"tool"
  tool : string
  operation : string          // 文件 read/write；命令 execute
  targetMasked : string       // 文件=脱敏路径；命令=tool:<工具名>
  requestDigest : string
  callId : string
  commandBasis : string
  state : ApprovalState
  scope : Scope
  expiresAt : number
  + decide(action, operator, scope) : ApprovalDecision
}
class CommandReplayGrant {
  approvalId : number
  sessionId : string
  tool : string
  callId : string
  requestDigest : string
  consumedAt : number|null  // 一次性消费
}
class ApprovalDecision {
  action : "approve"|"reject"|"cancel"
  scope : Scope
  operator : string
  trusted : boolean
}
enum ApprovalState { Waiting Approved Rejected Cancelled Expired }
enum Scope { once session task long }
ApprovalRequest "1" --> "0..1" ApprovalDecision : 结论
ApprovalRequest "1" --> "0..1" CommandReplayGrant : 批准后生成
@enduml
```

> `CommandReplayGrant` 可**不单独建表**：直接复用 `approvals` 行的 `state='Approved'` + `decided_at` + 新列 `consumed_at`（增量补）表示“已批准未消费/已消费”。推荐后者（少一张表），类图仅表达概念。

### 6.4.2 建单（ask 触发）改造 `request_approval`（`permission_reviews.py:132-158`）

- 现有逻辑强依赖 `file_target(...)`（`101-117`）→ 命令无 path 时抛 403。改造为**按 `target_type` 分支**：
  - `target_type='file'`：维持现状（canonicalize + `is_within` 校验）。
  - `target_type='tool'`：跳过路径校验，`path=path_canonical="tool:"+tool`、`client_os='any'`、`operation='execute'`，`request_digest=sha256(tool|destructive|sorted(risk_tokens))`。
- **判定 target_type 的依据**：`event.payload` 无有效 `path` 且 `tool ∈ COMMAND_TOOLS`（或 `command_guard=='on'`）→ tool 目标。
- **去重**：同 `(session,task,agent,tool,request_digest)` 的 Waiting 直接复用（返回既有 `approval_id/expires_at`），不重复建单。
- **返回**：`{approval_id, expires_at}` 透传到 `permit_response` 的 metadata（`hub.py:209-211` 已透传 `approval_id/expires_at`）。

### 6.4.3 decide→重放（`permission_reviews.py:287-316`）

- **decide=approve（命令目标）**：不调用 `file_target`/`grant`（那是文件授权），仅置 `state=Approved`、记录 `decided_by/decided_at`、`consumed_at=NULL`；即“审批单本身成为一次性放行凭证”。文件目标仍走 `grant` 写授权（不变）。
- **decide 幂等/超时**：状态非 Waiting 且为 Expired→`410 E_APPROVAL_EXPIRED`；其余终态→`409 E_ALREADY_RESOLVED`（语义与文件一致，`299-303`）。`reject_with_reason` 缺 reason→422（不变）。
- **重放匹配**：插件批准后重放 `permit_request`（CodeArts `index.ts:229-231`、DSH 对应分支）。服务端在**命令裁决“判定为 ask 之后、返回 ask 之前”**做一次查询：`target_type='tool' AND state='Approved' AND consumed_at IS NULL AND session_id=? AND tool=? AND (call_id=? OR request_digest=?)`；命中则**改判 allow 并置 `consumed_at=now`**（一次性）。
- **不可豁免 deny**：上述匹配**仅在基础裁决为 ask 时生效**；若命中 `deny_tokens`/`destructive`→仍 deny，审批不能放行高危（符合 10.1.1-6 优先级 `deny > ... > ask`）。
- **scope 语义**：`once` 只消费一次；`session`/`task`/`long` 在有效期内可对同一 `(session,tool)` 命中（仍受 deny 优先），实现上按 scope 放宽 `request_digest` 匹配。
- **call_id 优先**：若重放帧带 `call_id` 则精确匹配单次调用；否则退 `request_digest`；再无可匹配则维持 ask（不误放行）。

### 6.4.4 复用点与兼容

- 复用既有审批五态机、聚合端点 `GET /approvals/pending`（`permission_reviews.py:259-272`）、`public_approval` 序列化（`161-169`）——命令项 `target` 展示为 `tool:<工具名>` + `command_basis`（如“命中 ask_tokens: mv”）。
- 文件审批**零回归**：`target_type` 默认 `'file'`，旧行自动归文件，`file_target/grant` 路径不变；既有 `test_permission_reviews.py` 应全绿。

## 6.5 配置审计（每次 PUT 留痕）

- **写入点**：`PUT /policy/command-guard` 成功提交后，在同一 SQLite 事务内写两处：
  1. `admin_audit`（`audit.py:827-840`，复用 `insert_admin_audit`）：`principal=admin 主体`、`action='policy_update'`、`target='command-guard'`、`request_digest=JSON{changed_keys:[...]}`、`result='ok'`、`at=now`。
  2. **新增 `command_policy_audit` 表**（增量建）：`id, principal, at, changed_keys TEXT, before_json TEXT, after_json TEXT, new_version INTEGER`——存 **before/after 全量差量**，便于“谁/何时/改了哪条/前后值/新版本”完整回看（对应 10.2.1-6、AC4）。
- **差量计算**：对比旧快照与新策略，列出变更键集合（如 `["deny_tokens","unknown_action"]`）；before/after 仅存变更键的旧/新值（减小体积，避免整包）。
- **查询**：`GET /policy/command-guard/history?limit=&cursor=`（admin，实验级）返回审计列表；或复用管理端审计查询按 `action='policy_update'` 过滤。
- **强制**：无审计不生效——审计写入失败则整体回滚、返回 5xx，绝不出现“策略已改但无审计”。
- **约束**：执行凭证调用 PUT→`403 E_AUTH_FORBIDDEN` 并记一条 `admin_audit(action='policy_update',result='denied')`（10.2.1-8）。

## 6.6 三端对接（server 裁决方 / dsh 上报 / codearts 停等 / 离线兜底）

### 6.6.1 服务端（AUTHORITATIVE · 唯一裁决方）

- 命令三态**只由服务端产出**（`hub.py:208` 映射 + L4/L5 三态）。插件不得改写服务端 decision；插件本地策略仅在“服务端不可达”时兜底。
- 对外契约：`permit_response{decision∈allow|ask|deny, reason, approval_id?, expires_at?}` 不变（只增 metadata）。

### 6.6.2 DSH 上报对齐（`extension-dsh`）

> 现状：`commandRiskPayload` 已能产 `command_guard/in_guard_list/risk_tokens_version`（`command_risk.js:87-97`），但 `hub_client.requestPermit` 帧**只带 `destructive/risk_tokens`**（`hub_client.js:526-527`），三元组未上报；且 `risk_tokens` 仅来自危险词 `RISK_TOKENS`（`command_risk.js:26-34`）。

- **对齐项**：
  1. `RISK_TOKENS` 拆为 `deny_tokens/ask_tokens/allow_tokens` 三类，**来源改为服务端下发的 `CommandPolicy` 词表**（在线启动/策略版本变更时拉取并缓存；离线用本地 config 兜底，字段同名同义，见 10.4.2）。
  2. `risk_tokens` 上报 = 命中三类并集（去重）；`analyzeCommand` 的分词与 6.3.1 统一（含 `git status` 等短语二元组）。
  3. `requestPermit` 帧补 `command_guard/in_guard_list/risk_tokens_version`（`hub_client.js:513-529`）；`intercept.js:177-185` 的 `askPermit` 透传这些字段。
  4. 命令块 ask 停等已就绪（`intercept.js:186-199` `applyDecision`），确保能消费服务端返回的 `approval_id`。
- **上报字段（最终契约）**：`destructive:boolean`、`risk_tokens:string[]`（三类并集，不含原文）、`command_guard:"on"|"off"`、`in_guard_list:boolean`、`risk_tokens_version:string`、`call_id:string?`、`client_os`、`workspace_root`。

### 6.6.3 CodeArts 命令 ask 分支（`extension/hooks/src/index.ts`）

> 现状：命令块已 `h.permit` 并在 `decision==='ask'` 调 `awaitApproval` + 重放（`index.ts:226-234`）；但命令 permit 帧未带 `command_guard/in_guard_list/risk_tokens_version`，且 `DANGER_TOKENS`（`31-34`）与词表口径不一致。

- **对齐项**：
  1. 命令 permit 帧（`221-225`）补 `command_guard/in_guard_list/risk_tokens_version`（`risk_tokens` 同样改为三类并集、`detectRisk` 词表对齐服务端策略）。
  2. 命令 ask 停等：`awaitApproval` 在“有 `approval_id`”时走轮询（`137-173`）；命令无 path/operation 时**必须依赖服务端返回的 `approval_id`**（本方案保证返回），避免落 `153-160` 的“需人工确认”兜底抛错。
  3. **补验收**（不改停等逻辑）：按 6.7 的验收用例跑 deny/ask/allow 三场景。
- **口径如实**：提醒文案限定“工具名/风险特征级”，禁止宣称内容级/syscall 级（AC9）。

### 6.6.4 离线兜底（插件本地 `PluginCommandConfig`）

- 服务端不可达（`HUB_OFFLINE/TIMEOUT/HUB_DISCONNECTED`）时，插件按**本地 config 同名同义字段**（10.4.2）兜底：高危（命中 deny 词/`destructive`）→ **fail-closed deny**；其余按本地 `unknown/out_of_list/readonly/unparsable` 动作；结论标“离线兜底”并置 `offline_fallback=true`（AC11）。
- 离线兜底**不得冒充在线最终裁决**；恢复在线后以服务端为准。

## 6.7 任务拆分（候选，供生成 tasks.md）

> 编号 **B17 · 命令三态裁决与分级可配置**（是既有 B15“命令纳管”的三态升级 + 可配置化，含 AC1–AC12）。owner：**codex**=server 策略/L4/L5/审批数据；**dsh**=词表与上报对齐/误报修复；**codearts**=CodeArts 命令 ask 验收与提示。依赖沿用批次 D。

| 编号 | 任务 | owner | 依赖 | 关键落点 | 验收命令（可复现） |
|---|---|---|---|---|---|
| B17a | `CommandPolicy` 存储 + `GET/PUT /policy/command-guard`（含校验/乐观锁/默认值） | codex | 无 | `policy.py`(新)、`audit.py:init`、`main.py` 挂路由 | `cd server && pytest tests/test_command_policy.py`；`GET` 返回全字段；并发 PUT 旧版本→`409 E_POLICY_VERSION_CONFLICT`；非法枚举→`422 E_POLICY_INVALID` |
| B17b | 配置审计（`command_policy_audit` + `admin_audit`） | codex | B17a | `policy.py`、`audit.py` | `pytest tests/test_command_policy_audit.py`；PUT 后能在 `admin_audit`/history 查到 principal/时间/变更键/before-after/新版本 |
| B17c | L4 命令三态判定（deny/ask/allow/unknown/unparsable） | codex | B17a | `l4_behavior.py:71-79`、`main.py:89-94` | `pytest tests/test_l4_command_tristate.py`；命中 deny→BLOCK、ask→SUSPICIOUS、allow→OK；旧 `test_l4_case.py` 全绿 |
| B17d | L5 命令并入任务权限（只读任务写类动作、allow_tokens 仍放行） | codex | B17c | `l5_task_permission.py:52-54`、`permission.py` 新增 `is_readonly_task` | `pytest tests/test_l5_command_readonly.py`；只读任务 `ls/cat/pwd`→OK；只读任务 `mv`→ask/deny；含写任务按规则 |
| B17e | 命令级（无 path）审批建单 + decide→重放凭证（409/410 不变） | codex | B17d | `permission_reviews.py:18-38、101-158、287-316`、`main.py:271-278` | `pytest tests/test_command_approval.py`；ask→建 `tool:<工具名>` 单→approve→重放 allow；reject→不执行；重复 decide→409；超时→410 |
| B17f | DSH 词表对齐 + permit 帧上报补齐 + 误报修复 | dsh | B17a（需策略契约） | `command_risk.js:26-97`、`hub_client.js:507-531`、`intercept.js:167-200` | `cd extension-dsh && node --check src/command_risk.js src/hub_client.js src/hooks/intercept.js`；`node test/e2e_hub.mjs` 两次 0；构造 `echo "rm"` 不误判 |
| B17g | CodeArts 命令 ask 上报补齐 + 三态验收/提示 | codearts | B17c、B17e、B17f | `extension/hooks/src/index.ts:218-238`、`rest_client.ts` | `cd extension/hooks && npx tsc --noEmit && npm run build`；真机：deny/ask/allow 三场景各 1 条，与 DSH/服务端直判一致；命令 ask→Web `#/approvals` 批准→重放执行 |
| B17h | 三端一致性 + 配置热更新回归（AC4/AC5/AC6/AC8/AC11/AC12） | codearts（联调）+全员 | B17a–B17g | 联调脚本 + `docs/DEVELOPMENT.md` | 同一命令三端 decision 差异=0；改策略后下一次裁决即时变化；模拟离线高危→deny(`offline_fallback=true`)；确认无 `/policy/command-policy` |

**依赖顺序**：B17a → B17b/B17c → B17d → B17e →（B17f 并行于 B17a 后）→ B17g → B17h 收口。
**联调点**：B17e（server 建单/重放）↔ B17f（dsh 上报）↔ B17g（codearts ask）——审批双链路先到者为准、一次性消费不重复生效。

## 6.8 风险与边界

1. **三端一致如何保证**：靠“**同一分词算法 + 同一词表版本**”；服务端是唯一裁决方，插件只上报命中并集，服务端求交归类。验收用同一命令 × 三端 × 三场景，要求差异 0（AC5）。风险：插件词表缓存过期→审计带 `risk_tokens_version` + `policy_version` 可追溯“换版后为何判不同”（10.3.1-6）。
2. **词表热更新一致性**：服务端 PUT 即时生效（内存快照原子替换）；插件在连接/版本变更时拉取新词表并缓存，离线期间沿用旧版本并在审计标注版本差异。风险：多 worker 部署下内存快照不共享 → demo 强制单 worker（列入边界），多 worker 需每请求查库（本轮不做）。
3. **命令无 path 的审批展示**：目标展示为 `tool:<工具名>` + `command_basis`（命中词集/名单外/只读任务），**不展示命令原文**（隐私）；审批页文案限定“工具名/风险特征级”。
4. **误报（引号字面量）**：如 `echo "rm"`、`grep 'del' file` 命中字面量。缓解：分词后**区分命令位与参数位**——仅“命令位”（首 token 及 `;|&` 后的首 token）命中 `deny` 才 deny；参数位命中降级为 ask/记录，不直接 deny。此为已知边界，需在 dsh/codearts 分词实现中统一，并列入一致性用例（B17f 验收含 `echo "rm"`）。
5. **授权不豁免 deny**：命令审批放行是“一次性凭证”，仅把 ask 降 allow；命中 `deny_tokens`/`destructive` 一律 deny，审批不能放行高危（10.1.1-6）。
6. **离线兜底一致性**：两端各自本地 config 兜底，结论标“离线兜底”，不作为三端一致通过样本；恢复在线重验（10.3.3-2）。
7. **口径如实（禁止夸大）**：明确为“工具名级 + 风险特征级”，禁止宣称命令内容级/系统调用级（AC9/10.1.1-7）。

## 6.9 待用户拍板的设计点（附推荐，未确认按推荐推进）

> 按“现象→原因→结论性判断→推荐值”给出；除下列点外，其余严格按 `spec.md` 10.4 已定案执行。

- **P1 上报是否新增“解析状态”字段以区分 unknown 与 unparsable**
  - 现象：现有字段只有 `destructive/risk_tokens/...`，无法区分“名单内未知”与“命令不可解析”。
  - 结论性判断：这是**契约缺口**（非配置错误）；仅靠 `risk_tokens` 并集，服务端无法判定 `unparsable_action`。
  - **推荐**：上报新增 `parsed:boolean`（最小增量，不新增命令原文）；`parsed=false` 走 `unparsable_action`。若用户不愿扩字段，则退化为“空 `risk_tokens` 且 `in_guard_list=true` 视为 unknown”，`unparsable` 与 `unknown` 合并按 `unknown_action`。请裁决。

- **P2 重放匹配键：`call_id` 优先 vs 仅 `request_digest`**
  - 现象：命令无 path，重放需唯一匹配审批单，否则可能误放行同工具的其他命令。
  - **推荐**：插件重放帧带 `call_id`（工具调用唯一 id），服务端 `call_id` 优先、`request_digest` 次选；两者都无则维持 ask（不误放行）。需 codearts/dsh 在重放帧补 `call_id`（小改动）。请裁决。

- **P3 策略审计存储：单建 `command_policy_audit` 存 before/after vs 仅 `admin_audit` 摘要**
  - **推荐**：单建 `command_policy_audit`（存 changed_keys + before/after + new_version），同时写一条 `admin_audit` 便于统一查询；满足 AC4 的“前后值+新版本”可回看。请裁决。

- **P4 只读任务判定口径**
  - 现象：需明确“只读任务”定义以驱动 `readonly_task_command_action`。
  - **推荐**：会话绑定任务的权限规则中**无任何 `write` 级规则**，且无 `confirmed=1 && operation=write` 的有效授权 → 判只读任务（结论与依据入审计）。请确认。
```