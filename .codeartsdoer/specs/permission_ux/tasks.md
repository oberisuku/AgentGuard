# permission_ux · 编码任务规划（tasks.md）

> **文档定位**：本文件把 `.codeartsdoer/specs/permission_ux/` 下的 `spec.md`（WHAT）与 `design.md`（HOW，第三章 B01–B16 分派）翻译为**可执行、可验收、带 owner 与依赖的编码任务清单**。属于「前端演示优先 + 必需后端地基」这一批次范围。
>
> **权威来源**：`spec.md` 第 5/7/8/9 章 + `design.md` 第 2/3 章 + `FRONTEND_PHASE_PLAN.md` 分工表。凡本文件与 `design.md` 冲突，以 `design.md` 的接口契约与 `spec.md` 的验收条件为准；owner 与批次以本文件为准。
>
> **硬规范（全员必读）**：任务卡中的“实现步骤/技术落点”仅为**建议**，实现者可采用其他方案；但**无论采用何种方案，都必须在 `docs/DEVELOPMENT.md` 更新日志中说明“本次采用的架构与成果”**（遵守“基准不可改、只追加、含时间/人员/文件清单/功能”）。
>
> **阶段边界**：本文件为**任务规划产物**，**不写任何业务代码、不改任何业务文件**；编码由各 owner 依据本文件执行。

---

## 0. 使用说明

### 0.1 任务编号与既有文档映射

| tasks.md 编号 | design.md 候选编号 | 对应需求（spec） | 说明 |
|---|---|---|---|
| B01 | B01 | T20 Web 前端基础设施 | 新增 T20 |
| B02 | B02 | T07 `/verify` 鉴权+作用域（7.3） | — |
| B03 | B03 | T14 非消息幂等 + `reminder` + “默认命中”审计字段（7.8） | — |
| B04a / B04b | B04a / B04b | T10 会话身份口径（后端）/ CodeArts 绑定自愈 | 一分为二：后端归 codex，插件归 codearts |
| B05 | B05 | T04 批① 审批状态机 + `GET /approvals/pending`（5.4） | — |
| B06 | B06 | T02 `GET /denied` 聚合 + 放行/忽略（5.2 / 7.5） | — |
| B07 | B07 | T03 ask 停等（DSH）（5.3） | — |
| B08 | B08 | T04 批② CodeArts 即时弹窗/通知 + 审批对接（5.4 / 9.4） | codearts 编码 |
| B09 | B09 | T19 侧边栏 + Web 启动入口（9.3，D1） | codearts 编码，载体见 §0.6 |
| B10 | B10 | T06 会话权限视图（后端）+ Web 权限台（5.6） | — |
| B11 | B11 | T05 建议 UI（后端+Web）（5.5） | — |
| B12 / B12-CodeArts | B12 | T01 偏好提醒（后端+Web + CodeArts 呈现）（5.1） | codex 主体 + codearts 侧提醒 |
| B13 | B13 | T11 拒绝原因视图（7.5） | — |
| B14 | B14 | T18 引导/配置校验（7.12） | — |
| B15 / B15-CodeArts | B15 | T09 命令纳管默认开 + 提醒（7.1 / 9.2） | codex(server)+dsh+codearts 三端 |
| B16 | B16 | 联调评审 + 更新日志 | codearts 主导 + 全员 |
| B17 | B17 | 第 10 章 / design 第六章：命令 ask 三态 + 分级可配置（AC1–AC12） | **B17 = 命令三态升级**（B17a–B17h 子卡，详见 §9） |

### 0.2 owner 图例与职责边界

- **codearts**：总体规划 + 联调评审 + **只编码 CodeArts 插件 `extension/hooks`**。本批负责：B04b、B08、B09、B12(CodeArts 侧提醒)、B15(CodeArts 侧提醒)、B16。
- **dsh**：**只编码 `extension-dsh`**。本批负责：B07、B15(dsh 侧)。
- **codex**：**server 后端 + 本地 Web 前端页面 + 审计/修 bug**。本批负责：B01、B02、B03、B04a、B05、B06、B10、B11、B12(后端+Web)、B13、B14、B15(server 策略+Web 回看)。
- **oberisuku**：真机联调 / 构建 / 提交裁决（不写业务代码，负责验收与提交门槛）。

> 约束：**不越权改他人负责的目录**。跨端契约变更先记 `docs/handoff/CODEARTS_CODEX_LOG.md` / `COLLAB_LOG.md` 再改代码。本地 Web 页与 server 后端正**统一由 codex 编码**，codearts/dsh 只改各自插件。

### 0.3 批次定义

| 批次 | 主题 | 任务 | 说明 |
|---|---|---|---|
| **A · 地基** | 前端底座 + 鉴权 + 审计幂等（无前置，可并行） | B01、B02、B03 | 其余批次的公共依赖 |
| **B · 后端聚合** | 会话身份口径 + 审批状态机 + 被拒聚合 | B04a、B05、B06 | 依赖 B02 |
| **C · 页面与插件** | 权限台/建议/拒绝视图/引导 + CodeArts 补绑 + DSH 停等 + CodeArts 弹窗 | B10、B11、B13、B14、B04b、B07、B08 | 多数依赖 B05/B06，需与 codex 后端 API 联调 |
| **D · 收口** | 侧边栏/Web 启动 + 偏好提醒 + 命令纳管提醒 + 联调评审 | B09、B12、B15、B16 | 依赖 C 的页面与 B05/B06/B10 |

### 0.4 通用前置：运行 / 构建 / 测试命令

- **启动 Hub（server）**：`cd server && .venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8080`
- **server 测试**：`cd server && pytest`（基线 138 passed；新增测试后须全绿）
- **server 语法自检**：`cd server && python -m py_compile app/main.py`（按改动文件替换）
- **CodeArts 构建**：`cd extension/hooks && npm run build`（= `tsc --noEmitOnError && node scripts/build-info.mjs`，产出 `dist/`）
- **CodeArts 类型检查**：`cd extension/hooks && npx tsc --noEmit`
- **CodeArts 单测**：`cd extension/hooks && node test/path_matrix.mjs; node test/message_dedup.mjs; node test/runtime_config.mjs; node test/tool_call_once.mjs`（跑编译产物）
- **CodeArts 生效**：`npm run build` 后把 `extension/hooks/dist/*` 同步到 `.codeartsdoer/plugin/`，并**彻底重启 IDE**（不支持热加载）。
- **DSH 校验**：`cd extension-dsh && node --check src/index.js src/hooks/intercept.js src/hooks/observability.js`；e2e 见 `extension-dsh/test/e2e_hub.mjs`。
- **Web 访问**：浏览器打开 `http://127.0.0.1:8080/ui/`。

### 0.5 契约基线（server 现有端点，供插件/前端对接）

> 以下为**存量已实现**端点（行号基于当前 `server/app/main.py`），B05/B06/B10/B11/B12/B13/B14/B15 由 codex **只增不改**，本清单用于 codearts/dsh 对接参照。

| 端点 | 位置 | 作用 | 鉴权 |
|---|---|---|---|
| `POST /sessions/{sid}/bind` | `main.py:486-500` | 会话绑定任务（upsert） | exec/admin |
| `POST /tasks/{tid}/authorize` | `main.py:519-555` | 追加授权，返回 `auth_id`；`source=user` → 403 | exec/admin |
| `POST /tasks/{tid}/authorizations/{aid}/confirm` | `main.py:558-601` | 人工确认/拒绝；`single` 用 body `confirmed_by`(legacy_body)，`split` 用凭证主体 | admin |
| `GET /verify/{sid}` | `main.py:363-413` | 完整性校验（B02 补鉴权） | 待 B02 |
| `GET /health` | `main.py:614-618` | 健康检查（B09 探测 Web 是否可用） | 无 |
| 鉴权辅助 | `main.py:120-150` | `_check_auth` / `_check_session_scope`；头 `X-AgentGuard-Token` | — |

> 新增端点（codex 交付，codearts/dsh 依赖）：`GET /approvals/pending`、`GET /approvals/{id}`、`POST /approvals/{id}/decide`（B05）；`GET /denied`、`POST /denied/{id}/release`、`/ignore`（B06）；`GET /sessions/{sid}/permission-view`、`POST /tasks/{tid}/permissions/batch`（B10）；`GET /preferences/pending`、`POST /preferences`（B12）；`GET /notifications?type=command|preference`、`GET /policy/summary`、`GET/PUT /policy/command-guard`（B15）。

### 0.6 关于 B09 / D1 载体的结论性判断（重要，先读）

- **现象**：`design.md` 第 5 章 D1 的三个选项为——**A**=新建含 `contributes.views`+Webview 的真正 IDE 扩展外壳；**B**=退化为“通知 / 状态栏 / 命令面板快捷入口 + 一键用系统浏览器打开 Web 控制台”；**C**=先 B 后 A。
- **原因（结论性）**：当前 CodeArts 插件是 **OpenCode hook 形态**（`.codeartsdoer/package.json` 仅依赖 `@opencode-ai/plugin`，`extension/hooks/src/index.ts` 只导出 hooks 对象），**无 `contributes.views`、无原生 Webview 能力**——这是**载体能力缺口，不是配置错误**。
- **口径差异（需注意）**：本轮用户“已定决策”记作 **“D1=选项C”**，而任务要求第 4 条记作 **“B09 按 D1=选项A 实现要点”**；二者**字母不一致，但括号内实质完全一致**——都是「**通知 / 状态栏 / 命令面板快捷命令 + 打开 Web；角标计数；无原生 Webview**」。
- **本文件处理**：B09 **按实质内容实现**（= design 的 B/C 退化形态，**不做原生 Webview**），并已在 §8「仍需澄清项」标注字母口径需统一。若后续要升级真 Webview，另立新任务（成本高、依赖 CodeArts 扩展 SDK）。

---

## 1. 批次 A · 地基（无前置，可并行）

### B01 · T20 Web 前端基础设施（`/ui` + apiClient + SPA 骨架）

- **Owner**：codex
- **批次**：A
- **前置依赖**：无
- **涉及文件**：
  - `server/web/`（**新增**目录）：`index.html`、`app.js`（hash 路由/启动）、`api.js`（apiClient）、`styles.css`、`pages/`、`components/`。
  - `server/app/main.py`（在现有 REST 路由之后、`/health` 附近追加 `StaticFiles` 挂载，约 `main.py:614` 之后）。
- **实现步骤**：
  - [ ] 新建 `server/web/` 目录，放 `index.html`（单页、`<script type="module">` 加载 `app.js`）。
  - [ ] 实现 `api.js`：`apiClient` 注入 `X-AgentGuard-Token`（来自 `sessionStorage`）；统一 `ApiResult<T>`/`ApiError`；`401` 清 token 跳 `#/login`，`403` 提示无权限，其余按 `code` 映射中文提示。
  - [ ] 实现 hash 路由骨架与通用布局（登录栏、全局错误提示、脱敏展示组件，动态文本一律 `textContent`，禁 `innerHTML` 拼接）。
  - [ ] `#/login` 输入 token 存 `sessionStorage`，调 `GET /policy/summary`（B15 交付后）或 `GET /health` 做本地校验通过后进入 `#/`。
  - [ ] 在 `main.py` 用 `Path(__file__).resolve().parent.parent / "web"` 绝对路径 `app.mount("/ui", StaticFiles(directory=..., html=True))`，**放在所有 REST 路由注册之后**，不放行 `data/`。
- **验收标准（可复现）**：
  - 浏览器打开 `http://127.0.0.1:8080/ui/` 能加载 SPA 并可登录（无效 token 被拒、有效 token 进入总览）。
  - 任意数据请求头含 `X-AgentGuard-Token`；构造 401 场景自动跳 `#/login`。
  - 错误码映射为中文提示；服务端脱敏字段前端不再还原、不 `innerHTML` 拼接。
- **自检/测试命令**：`cd server && pytest`；手动打开 `/ui/` 验证登录与拦截。

### B02 · T07 `/verify` 鉴权 + 会话作用域

- **Owner**：codex
- **批次**：A
- **前置依赖**：无
- **涉及文件**：`server/app/main.py:363-413`（`verify()`）；复用 `main.py:120-132` `_check_auth`、`main.py:140-150` `_check_session_scope`、`server/app/auth.py`。
- **实现步骤**：
  - [ ] `verify()` 入参加 `x_agentguard_token` 头，前置 `_check_auth(x_agentguard_token, roles=("admin","exec","reader"))`。
  - [ ] 调 `_check_session_scope(principal, session_id)`：admin 跨会话；exec/reader 仅自身绑定会话，越界 `403 E_SESSION_SCOPE`。
  - [ ] 校验后写 `store.insert_admin_audit(principal.subject, "verify", session_id, result=...)`。
  - [ ] 响应字段只增不删（保留 `ok/degraded/state/...`）。
- **验收标准（可复现）**：无 token → 401；exec/reader 校验非自身会话 → 403 `E_SESSION_SCOPE`；admin 正常；`admin_audit` 有 `verify` 记录。
- **自检/测试命令**：`cd server && pytest`（补 `/verify` 鉴权用例）。

### B03 · T14 非消息事件幂等 + `reminder` 兼容（含“默认命中”审计字段）

- **Owner**：codex
- **批次**：A
- **前置依赖**：无（B12/B15 依赖本任务的“默认命中”标记）
- **涉及文件**：`server/app/audit.py:416-446`（`apply_event` 仅 `message_added` 去重）、`server/app/rules/l1_structure.py`（角色白名单约 L14-26）、`server/app/models.py:170-173`（审计溯源字段）。
- **实现步骤**：
  - [ ] `audit.py` 为 `tool_result`/`fs_write_intent` 等非消息事件定义**稳定去重键**（如 `session_id+call_id+type`，禁用自增号），在 `apply_event`/`process_event` 落地幂等（重复→标 `deduped`，不重复计效）。
  - [ ] `l1_structure.py` 角色白名单兼容 `reminder`（B11 已决：单独归类 reminder、映射 system、不纳入 Merkle 消息链，不 BLOCK）。
  - [ ] 新增“默认规则命中”审计字段（如 `default_hit: true` + `permission_basis`），供 B12/B15 区分“默认命中/显式授权命中”。
- **验收标准（可复现）**：同一 `tool_result` 重复上报两次 → `/audit/{sid}` 仅一条或标 `deduped`；发 `reminder` 角色消息不返回 BLOCK 且审计可查；默认命中可在审计中检出；`pytest` 全绿。
- **自检/测试命令**：`cd server && pytest`。

---

## 2. 批次 B · 后端聚合（依赖 B02）

### B04a · T10 会话身份口径（后端）

- **Owner**：codex
- **批次**：B
- **前置依赖**：B02
- **涉及文件**：`server/app/main.py:486-500`（`bind_session` 已支持显式 `session_id`）；`server/app/audit.py`（`session_bindings`）；`server/app/config.py`。
- **实现步骤**：
  - [ ] 明确并文档化“一会话=一对话/任务”身份口径：服务端以 `session_id` 为唯一键接受显式配置（已具备），不做工作区级强制合并。
  - [ ] 缺配置/未绑定时在 `/bind` 与裁决链路返回可读引导字段（缺失项 + 补救步骤），供 B14 前端展示。
  - [ ] 输出「同工作区多对话是否可区分」的结论（可区分，或明确提示并提供拆分方式）。
- **验收标准（可复现）**：同工作区两对话可用不同 `session_id` 区分；缺配置返回引导而非仅 `E_UNBOUND_SESSION`；`pytest` 全绿。
- **自检/测试命令**：`cd server && pytest`。

### B05 · T04 批① 审批状态机 + `GET /approvals/pending`

- **Owner**：codex
- **批次**：B
- **前置依赖**：B02
- **涉及文件**：`server/app/approvals.py`（**新增**）；`server/app/audit.py`（新增 `approvals` 表 DDL：五态 + 回写 `task_authorizations.confirmed=1`）；`server/app/main.py`（挂载路由）。
- **实现步骤**：
  - [ ] 新增 `approvals` 表（`Waiting/Approved/Rejected/Cancelled/Expired` 五态，字段见 design 2.3.2 `ApprovalRequest`）。
  - [ ] `GET /approvals/pending?session_id=&task_id=&limit=&cursor=` 返回脱敏目标/原因/来源/`expires_at`。
  - [ ] `GET /approvals/{id}` 单项详情 + 决策历史。
  - [ ] `POST /approvals/{id}/decide`（`approve/reject/reject_with_reason`，`scope`）；`approve` 内部**复用** `/confirm` 回写授权；`split` 用凭证主体、`single` 用 `confirmed_by` 标 `legacy`。
  - [ ] 并发“先到者为准”：重复处理返回 `409 E_ALREADY_RESOLVED`；超时 `410 E_APPROVAL_EXPIRED`。
- **验收标准（可复现）**：五态可流转；聚合列表含脱敏目标/原因/来源；`decide` 幂等（重复 `E_ALREADY_RESOLVED`）；超时收口不放行。
- **自检/测试命令**：`cd server && pytest`。

### B06 · T02 `GET /denied` 聚合 + 放行/忽略

- **Owner**：codex
- **批次**：B
- **前置依赖**：B02
- **涉及文件**：`server/app/denied.py`（**新增**，或并入 audit 聚合查询）；`server/app/audit.py`（`(session_id, verdict)` 复合索引）；`server/app/main.py`。
- **实现步骤**：
  - [ ] `GET /denied?session_id=&task_id=&status=&limit=&cursor=` 从 `audit_log` 聚合 `verdict=block` 行，带 `permission_basis/authorization_source`，复用 `redact_payload` 脱敏、游标分页（默认 50）。
  - [ ] `POST /denied/{id}/release`（`{scope, reason?}`）复用 `/authorize`+`/confirm`，记作用域+审计；重复 `409 E_ALREADY_RESOLVED`。
  - [ ] `POST /denied/{id}/ignore` 标记“已忽略”并停止提示、保留记录。
  - [ ] 清单空态友好返回。
- **验收标准（可复现）**：deny 后清单可见且带 `permission_basis`；放行带作用域+审计；重复放行 `E_ALREADY_RESOLVED`；空态友好。
- **自检/测试命令**：`cd server && pytest`。

---

## 3. 批次 C · 页面与插件（依赖 B05/B06，含 CodeArts 详细任务）

### B10 · T06 会话权限视图（后端）+ Web 权限台

- **Owner**：codex
- **批次**：C
- **前置依赖**：B02、B04a
- **涉及文件**：`server/app/session_view.py`（**新增**）；`server/app/main.py`；`server/web/pages/permissions.*`（新增）。
- **实现步骤**：
  - [ ] `GET /sessions/{sid}/permission-view`：聚合 `session_bindings`+`task_permissions`+`task_authorizations(confirmed)`，标注来源（预设/建议已确认/用户放行）+作用域+最近变动；鉴权+作用域。
  - [ ] `POST /tasks/{tid}/permissions/batch`（批量调整）、`DELETE /tasks/{tid}/permissions/{pid}`；写需 admin；触更高策略 `403 E_POLICY_RESTRICTED`。
  - [ ] Web 页 `#/permissions`：业务语言展示 + 批量调整确认 + 审计提示。
- **验收标准（可复现）**：展示绑定任务/来源/最近变动；批量调整确认后生效+审计（操作者/前后/时间）；业务语言；无权限 403。
- **自检/测试命令**：`cd server && pytest`；浏览器验证 `#/permissions`。

### B11 · T05 建议 UI（后端 + Web）

- **Owner**：codex
- **批次**：C
- **前置依赖**：B05
- **涉及文件**：`server/app/suggestions.py`（**新增**）；`server/app/main.py`；`server/web/pages/suggestions.*`（新增）。
- **实现步骤**：
  - [ ] `GET /suggestions?status=` 复用 `task_authorizations`（`source=agent_suggestion && confirmed=0`）返回范围/内容/理由。
  - [ ] `POST /suggestions/{id}/decide`（`confirm/reject/set_automation_boundary`）；越界 `422 E_SUGGESTION_OUT_OF_SCOPE`。
  - [ ] `GET/PUT /tasks/{tid}/automation-boundary`（显式、可撤销）。
  - [ ] Web 页 `#/suggestions` 展示待确认建议 + 自动化边界配置。
- **验收标准（可复现）**：建议含范围/内容/理由；未确认不生效；边界可设可撤、边界外不生效；越界被拒并说明。
- **自检/测试命令**：`cd server && pytest`；浏览器验证 `#/suggestions`。

### B13 · T11 拒绝原因视图

- **Owner**：codex
- **批次**：C
- **前置依赖**：B06
- **涉及文件**：复用 `GET /denied`（B06）；`server/web/pages/denial_detail.*`（新增 `#/denials/{id}`）。
- **实现步骤**：
  - [ ] 复用 `/denied` 的 `permission_basis`/对象摘要作为“为什么拒/拒了什么/定位规则”。
  - [ ] Web 页 `#/denials/{id}`：脱敏路径/正文 + 可读依据 + 规则定位；依据缺失标“需复核”。
- **验收标准（可复现）**：每次拒绝可回看“拒了什么+为什么拒+定位规则”；脱敏但依据可读；依据缺失标“需复核”。
- **自检/测试命令**：浏览器验证 `#/denials/{id}`；`cd server && pytest`。

### B14 · T18 引导/配置校验

- **Owner**：codex
- **批次**：C
- **前置依赖**：B04a
- **涉及文件**：`server/app/onboarding.py`（**新增**）；`server/app/main.py`；`server/web/pages/onboarding.*`（新增 `#/onboarding`）。
- **实现步骤**：
  - [ ] `GET /onboarding/check`：`{ok, missing[], hints[]}`（缺 task/绑定、`/**` 覆盖语义等）。
  - [ ] 权限写法校验：目录级权限不覆盖子文件时明确提示需 `/**`。
  - [ ] Web 页 `#/onboarding` 依据 `missing/hints` 给“创建任务→配权限→绑定”的分步引导。
- **验收标准（可复现）**：新用户可按引导完成初始化；`/**` 陷阱有明确提示；缺配置返回缺失项+补救步骤。
- **自检/测试命令**：`cd server && pytest`；浏览器验证 `#/onboarding`。

---

### B04b · T10 CodeArts 绑定自愈（重连/后启动自动补绑）★codearts 详细

- **Owner**：codearts
- **批次**：C
- **前置依赖**：B04a（codex 会话身份口径）；联调需 server `POST /sessions/{sid}/bind` 可用（现存量 `main.py:486-500`）。
- **涉及文件（路径+关键行号）**：
  - `extension/hooks/src/index.ts`：装配区 `L64-74`（`HubClient` 创建与 `h.connect()` 在 `L74`）；`ensureBound` `L80-88`（`binding ??= rest.bindSession(...)` 缓存，失败时清缓存 `L84-85`）。
  - `extension/hooks/src/hub_client.ts`：`hello_ack` 时 `this.connection.emit('ready')` 在 `L121`；内部 `waitForHandshake` `L149-165` 已用 `ready/offline` 事件；当前**未对外暴露** `onReady`。
  - `extension/hooks/src/rest_client.ts`：`bindSession` `L21-26`（`POST /sessions/{sid}/bind`，带 `client_os/workspace_root/host`）。
  - 参考实现：`extension-dsh/src/index.js:209-232`（`rebindAll` + `hub.on('ready', rebindAll)`，`L232`）。
- **实现步骤**：
  - [ ] 在 `hub_client.ts` 的 `HubClient` 增加公开方法 `onReady(cb: () => void): void`（订阅内部 `this.connection.on('ready', cb)`；`hello_ack` 已在 `L121` `emit('ready')`，重连成功会再次触发）。
  - [ ] 在 `index.ts` 的 `h.connect()`（`L74`）之后注册 `h.onReady(() => { binding = undefined; if (taskId) void ensureBound().catch((e) => console.warn('[AgentGuard] 重连补绑失败', e)); })`，实现“Hub 后启动/断线重连后自动补绑”。
  - [ ] `ensureBound` 失败时保持清缓存（现有 `L84-85` 行为），确保下次 ready 或下次文件操作可重试，**不永久未绑定**。
  - [ ] 未配置 `taskId` 时（`L82` 会抛错）改为软处理：`onReady` 回调内 `taskId` 为空则跳过并打印引导（“请设置 AGENTGUARD_TASK 或 .agentguard.json taskId”），不影响其他 hooks。
  - [ ] 不改变 `permit`/事件语义；仅新增补绑触发，保持向后兼容。
- **与 server 接口对接**：仅复用存量 `POST /sessions/{sid}/bind`（`main.py:486-500`），无新增后端依赖；`/bind` 的 `E_BIND_PLACEHOLDER`(422)/`task not found`(404) 由现有逻辑返回，插件侧只记录告警不阻断。
- **验收标准（可复现）**：
  1. **后启动补绑**：先启动 IDE（插件加载、Hub 未起）→ 再启动 Hub → 观察 `[AgentGuard]` 日志出现重连与绑定成功；`/agents`（admin）可见该会话已绑定。
  2. **断线重连补绑**：Hub 停 → 恢复 → 插件自动重连并在 ready 后重发 `/bind`，会话不永久未绑定。
  3. 未配置 `taskId` 时给可读引导、不崩溃其他 hooks。
- **自检/测试命令**：
  - `cd extension/hooks && npx tsc --noEmit`（类型检查通过）
  - `cd extension/hooks && npm run build`（生成 `dist/` + `build-info.json`）
  - 同步 `dist/*` → `.codeartsdoer/plugin/` 并**彻底重启 IDE**，按上述 1/2 步真机验证。
  - 回归：`cd extension/hooks && node test/runtime_config.mjs`、`node test/tool_call_once.mjs`。

---

### B07 · T03 ask 停等（DSH）

- **Owner**：dsh
- **批次**：C
- **前置依赖**：B05（server 审批状态机）
- **涉及文件**：`extension-dsh/src/hooks/intercept.js:199-279`（`applyDecision` 的 `ask` 分支，当前走 `rest.createAuthorization` + `escalate` + `confirm` + 重放）；`extension-dsh/src/index.js:243-254`（装配 `guardCommands` 等）。
- **实现步骤**：
  - [ ] `ask` 分支改为**宿主 answerer/弹窗无限期 await**审批结论（对齐 D-2/D-13b 官方路径），不再同步 stdin fail-closed。
  - [ ] 批准→`confirm` 成功后重放 permit 继续；拒绝→终止并给可读原因；超时→`E_APPROVAL_TIMEOUT` 不放行。
  - [ ] 与 B05 审批请求状态机对接（可轮询/订阅审批结果）；断线保留请求、重连恢复或超时。
  - [ ] 保持 `control=false`，不做真实 pause/resume。
- **验收标准（可复现）**：DSH ask 在动作边界停等；宿主弹窗/answerer 可批准/拒绝；批准继续、拒绝终止；超时收口不放行且告知；不永久挂起。
- **自检/测试命令**：`cd extension-dsh && node --check src/hooks/intercept.js src/index.js`；`node test/e2e_hub.mjs` 两次退出 0。

---

### B08 · T04 批② CodeArts 即时弹窗/通知 + 审批对接 ★codearts 详细

- **Owner**：codearts
- **批次**：C
- **前置依赖**：B05（server 审批状态机/`GET /approvals/{id}`/`POST /approvals/{id}/decide`）、B07（DSH 停等，双链路同批联调）。若 B05 未交付，先按契约桩联调，**不得**宣称已闭环。
- **涉及文件（路径+关键行号）**：
  - `extension/hooks/src/index.ts`：`requestApproval` `L90-95`（当前 ask 直接抛错“等待用户审批…请重试”）；文件 ask 分支 `L122-124`（`if (perm.decision === 'ask') await requestApproval(...)`）；命令 ask 分支 `L139-141`（当前直接抛错）。
  - `extension/hooks/src/approval.ts`：`ApprovalPort`/`ApprovalRequest`/`ApprovalDecision` 接口 `L10-25`（保留给宿主弹窗/HTTP answerer 适配）。
  - `extension/hooks/src/rest_client.ts`：`createAuthorization` `L28-37`（`POST /tasks/{tid}/authorize`，`source=agent_suggestion`）；需新增 `getApproval`/`listPendingApprovals` 只读方法（对接 B05）。
- **实现步骤**：
  - [ ] **扩 approval.ts**：实现一个 `ide`/`http` 版 `ApprovalPort.request()`：发起后**轮询**审批结论（`GET /approvals/{id}` 或 `GET /approvals/pending?session_id=...`，间隔 ~1500ms、上限 ~120s），返回 `confirm/reject/cancel/timeout`。
  - [ ] **改造 index.ts ask 分支（L122-124 文件、L139-141 命令）**：ask 时不再“立即抛错”，改为：
    - [ ] 组装审批摘要（`tool`/`path`(脱敏由后端)/`operation`/`reason`/`session`/`task`），通过 **IDE 通知 / 输出面板** 呈现（含“请到 Web 控制台 `#/approvals` 或即时弹窗处理”）。
    - [ ] 由 Hub/B05 生成 `approval_id`（若 Hub 在 `permit_response` 返回 `approval_id` 则直接用；否则插件 `POST /tasks/{tid}/authorize` 生成授权后等待其对应审批记录）。
    - [ ] 调 `ApprovalPort.request()` 等待：**`confirm`** → 重放 `h.permit(...)`，若 `allow` 则继续（`return`/不抛错）；**`reject`/`cancel`** → `throw new Error('AgentGuard 审批被拒绝：<reason>')`；**`timeout`** → `throw new Error('AgentGuard 审批超时未获批准（E_APPROVAL_TIMEOUT，默认不放行）')`。
    - [ ] **关键安全约束**：插件（exec 身份）**只等待/轮询结论，不自行 decide**；`approve` 必须由 admin 在 Web/弹窗完成（`POST /approvals/{id}/decide`），杜绝执行侧自批。
  - [ ] **载体缺失兜底**：若 IDE 通知/弹窗 API 不可用（见 §0.6），降级为“输出面板通知 + 引导去 Web `#/approvals`”，并继续按超时兜底，**不默认拒绝**。
  - [ ] 与 B05 幂等协同：同一审批在弹窗/Web 先到者为准，插件轮询到终态即停止。
- **与 server 接口对接**：
  - 读取：`GET /approvals/{id}`（B05 新增）、`GET /approvals/pending?session_id=`（B05 新增）。
  - 结论回写由 Web/弹窗完成：`POST /approvals/{id}/decide`（B05 新增，admin 凭证）；插件侧仅在 `confirm` 后重放 `h.permit`，必要时 `POST /tasks/{tid}/authorizations/{aid}/confirm`（存量 `main.py:558-601`）以兼容旧授权闭环。
- **验收标准（可复现）**：
  1. CodeArts 触发命中 `ask` 的文件写 → **IDE 通知/输出面板出现审批**（工具/路径摘要/原因/操作），并在 Web `#/approvals` 同步可见。
  2. 在 Web（或弹窗）点“批准（本会话）” → 插件轮询到 Approved → 重放 permit → 操作**继续执行**。
  3. 点“拒绝/本次拒绝并说明” → 插件终止该操作并给可读原因。
  4. 超时（如 120s 未处理）→ 操作被阻断、提示 `E_APPROVAL_TIMEOUT`（不放行、非静默拒绝）。
  5. 载体缺失时给出“审批入口不可用，请到 Web 控制台”提示并走超时兜底。
  6. 执行侧无法自批（exec 调用 decide 被 403），Web 处理后再由插件继续。
- **自检/测试命令**：
  - `cd extension/hooks && npx tsc --noEmit`（0 报错）
  - `cd extension/hooks && npm run build`
  - 同步 `dist/*` → `.codeartsdoer/plugin/`，**彻底重启 IDE**
  - 真机联调：触发 ask → Web `#/approvals` 批准 → 观察操作继续；再触发 → 拒绝 → 观察终止；再触发 → 不处理等超时 → 观察 `E_APPROVAL_TIMEOUT`。
  - 与 B07 同批：DSH 侧同场景并行验证先到者为准。

---

## 4. 批次 D · 收口

### B09 · T19 侧边栏 + Web 启动入口（通知/状态栏/命令面板快捷入口） ★codearts 详细

- **Owner**：codearts
- **批次**：D
- **前置依赖**：B05（待审批计数）、B06（被拒计数）、B10（当前会话权限视图）。载体现状见 §0.6。
- **涉及文件（路径+关键行号）**：
  - `extension/hooks/src/sidebar.ts`（**新增**）：快捷入口 + 计数 + 打开 Web 逻辑。
  - `extension/hooks/src/index.ts`：装配区 `L64-97`（注入 `rest`/`h`/`config`，挂接 sidebar 初始化）。
  - `extension/hooks/package.json`（如载体支持命令注册，`L7-10` scripts 之外补元数据/命令声明）。
  - `server/app/main.py:614-618`（`/health` 用于探测 Web/Hub 是否启动）；B05 `GET /approvals/pending`、B06 `GET /denied`、B10 `GET /sessions/{sid}/permission-view`。
- **实现要点（按 D1 实质，无原生 Webview）**：
  - [ ] **打开 Web 控制台**：实现 `openWebConsole()`，用 `http://127.0.0.1:8080/ui/`（`config.baseUrl + '/ui/'`）在**系统默认浏览器**打开（Node `child_process` 按平台 `start`/`open`/`xdg-open`，或引入轻量 `open` 包）；若后续载体提供内嵌浏览器则优先内嵌，否则回退系统浏览器。
  - [ ] **快捷入口命令（命令面板）**：注册（载体支持时）命令：`AgentGuard: 打开 Web 控制台`、`AgentGuard: 待审批`、`AgentGuard: 被拒清单`、`AgentGuard: 当前会话权限`、`AgentGuard: 发起放行`；点击后：前三者打开对应 Web 视图（`#/approvals`/`#/denials`/`#/permissions`）或先在侧边输出摘要；“发起放行”打开 `#/denials`。
  - [ ] **角标计数（状态栏/通知）**：定时（如 15–30s）或响应 Hub 事件时拉取 `GET /approvals/pending`（`items.length` 或用后端 `total`）与 `GET /denied?status=pending` 计数；以**状态栏文本 / 命令标题 / 通知**呈现“待审批 N / 被拒 M”（载体无状态栏则以输出/通知体现）。
  - [ ] **当前会话权限快捷查看**：调 `GET /sessions/{sid}/permission-view`，在输出/通知里以业务语言简述绑定任务 + 主要来源。
  - [ ] **Web 未启动探测**：先 `GET /health`；不可达时提示“Web/Hub 未启动，请先启动 Hub（uvicorn …）”并**保留核心快捷查看**（打开 Web 后由其展示；或输出面板给启动指引）。
  - [ ] **鉴权与作用域**：所有请求复用 Web 相同 `X-AgentGuard-Token`；无作用域权限时明确拒绝（401/403 提示），不做越权展示。
  - [ ] **载体如实降级**：`@opencode-ai/plugin` 当前未提供 `contributes.views`/Webview；若命令注册/状态栏 API 缺失，则降级为「输出面板通知 + 系统浏览器打开 Web + 命令以 hooks/console 触发」，并在 `docs/DEVELOPMENT.md` 更新日志注明“采用通知+浏览器 Web 的退化载体，未做原生 Webview”。
- **与 server 接口对接**：`GET /health`（探测）；`GET /approvals/pending`、`GET /denied?status=pending`（计数）；`GET /sessions/{sid}/permission-view`（快捷查看）；打开 Web `http://127.0.0.1:8080/ui/`（B01）。
- **验收标准（可复现）**：
  1. 命令面板/通知可见“待审批 / 被拒清单 / 当前会话权限 / 发起放行 / 打开 Web 控制台”入口，点击呈现对应内容或动作。
  2. 点击“打开 Web 控制台”在系统浏览器（或内嵌）打开 `http://127.0.0.1:8080/ui/`。
  3. 存在未处理待审批时，快捷入口处显示**计数标记**（状态栏/标题/通知任一可见即可）。
  4. Web 未启动时给启动指引，且不崩溃；核心快捷查看仍可用。
  5. 无作用域权限时拒绝查看/操作并提示 401/403。
  6. 在侧边入口发起的放行/查看与 Web 状态一致（同一数据源、幂等不重复生效）。
- **自检/测试命令**：
  - `cd extension/hooks && npx tsc --noEmit`
  - `cd extension/hooks && npm run build`
  - 同步 `dist/*` → `.codeartsdoer/plugin/`，**彻底重启 IDE**
  - 真机：命令面板执行“打开 Web 控制台”→ 浏览器打开 `/ui/`；制造 1 条待审批 → 观察计数；停 Hub → 触发入口 → 观察启动指引。
  - 回归：`node test/runtime_config.mjs`。

---

### B12 · T01 偏好提醒（后端 + Web + CodeArts 呈现）

> 本编号含 codex 主体（后端+Web）与 codearts 侧（IDE 提醒呈现）两部分。**codearts 只做 B12-CodeArts**。

#### B12（codex 主体）· 偏好记录与 Web 提醒
- **Owner**：codex
- **批次**：D
- **前置依赖**：B03（“默认命中”审计字段）
- **涉及文件**：`server/app/preferences.py`（**新增**，`preferences` 表）；`server/app/main.py`；`server/web/pages/preferences.*`（`#/preferences`）。
- **实现步骤**：
  - [ ] `GET /preferences/pending` 列“默认规则首次命中”待处理提醒（来源=B03 默认命中标记）。
  - [ ] `POST /preferences`（`{rule_ref, default_behavior, choice, scope?}`）写 `PreferenceDecision`；**未确认不改默认**；冲突 `409 E_PREFERENCE_CONFLICT`。
  - [ ] Web 页 `#/preferences`：呈现“按默认继续/改为放行/改为拒绝/仅本次例外”+ 作用域；未响应标“未处理”。
- **验收标准**：默认规则执行后必提醒；确认才生效；可追溯；未响应不改默认并标“未处理”。
- **自检/测试命令**：`cd server && pytest`；浏览器验证 `#/preferences`。

#### B12-CodeArts · 执行后偏好提醒的 IDE 呈现 ★codearts 详细
- **Owner**：codearts
- **批次**：D
- **前置依赖**：B03（默认命中审计字段）、B12（codex `GET /preferences/pending` / `GET /notifications?type=preference`）
- **涉及文件（路径+关键行号）**：
  - `extension/hooks/src/index.ts`：`tool.execute.before` `L99-144` / `tool.execute.after` `L155-161`（在默认命中时可读取 server 返回的 `default_hit` 标记，或在 after 后触发提醒检查）。
  - `extension/hooks/src/rest_client.ts`：新增 `listPreferenceNotifications()`（`GET /notifications?type=preference`）只读方法。
- **实现步骤**：
  - [ ] 在 `tool.execute.after`（`L155-161`）或 `before` 的裁决返回中，若本次为“默认规则命中”（`default_hit=true`），触发一次提醒检查。
  - [ ] 调 `GET /notifications?type=preference`（或 `GET /preferences/pending`）拉取待处理偏好提醒，通过 **IDE 通知/输出面板** 呈现：“本次按默认规则【放行/拒绝】了 <工具/对象摘要>，是否调整偏好？→ 打开 Web `#/preferences`”。
  - [ ] 提醒频率：同一规则默认仅首次提醒（以服务端返回为准），避免刷屏。
  - [ ] 提醒只做**呈现 + 深链跳转**，偏好选择与确认一律在 Web（B12 codex）完成，插件不改默认。
- **与 server 接口对接**：`GET /notifications?type=preference`、`GET /preferences/pending`（B12 codex）；默认命中标记来自 B03 审计字段。
- **验收标准（可复现）**：默认规则执行一次后，CodeArts 侧出现“执行后偏好提醒”（含默认行为 + 去 Web 处理入口）；可回看；未响应不改默认。载体无通知 API 时降级为输出面板/打开 Web。
- **自检/测试命令**：`cd extension/hooks && npx tsc --noEmit && npm run build`；同步 `dist/*` → `.codeartsdoer/plugin/` 并重启 IDE；真机触发一次默认放行/拒绝 → 观察提醒。

---

### B15 · T09 命令纳管默认开 + 提醒（server 策略 / dsh 拦截 / CodeArts 通知）

> 本编号含 codex（server 策略 + Web 回看）、dsh（拦截/宿主提示）、codearts（IDE 提醒呈现）三部分。**codearts 只做 B15-CodeArts**。

#### B15（codex · server 策略 + Web 回看）· 命令纳管策略与记录
- **Owner**：codex
- **批次**：D
- **前置依赖**：B03
- **涉及文件**：`server/app/policy.py`（**新增**）；`server/app/rules/l5_task_permission.py`（命令工具裁决，约 L51-54）；`server/app/main.py`；`server/web/pages/records.*`（命令/拒绝记录回看）。
- **实现步骤**：
  - [ ] `GET /policy/summary`（`command_guard:{enabled,list,risky_token_version}`、`deploy_mode`、`auth_mode`）。
  - [ ] `GET/PUT /policy/command-guard`：默认开 + 工具名级名单 + 风险特征版本 + 提醒频率（默认“仅高风险+首次命中”）；名单为空回退默认名单并告警。
  - [ ] `GET /notifications?type=command`：命令纳管判定/提醒回看。
  - [ ] L5 对命中纳管的命令工具按“工具名+风险特征”裁决，统一审计标注“未纳管（仅观测）/已纳管（裁决）”。
- **验收标准**：界面/文档可见“命令纳管=开、名单”；名单内走裁决、审计含风险特征；可回看；口径“工具名级”。
- **自检/测试命令**：`cd server && pytest`；浏览器验证 `#/records`。

#### B15（dsh）· 命令纳管默认开 + 宿主提示
- **Owner**：dsh
- **批次**：D
- **前置依赖**：B03
- **涉及文件**：`extension-dsh/src/hooks/intercept.js:164-170`（`guardCommands=false` 直接 `next()`）；`extension-dsh/src/index.js:85`（`guardCommands` 默认 false）；`extension-dsh/src/hooks/observability.js`（`tool_pre_execute` 补 `destructive/risk_tokens`）。
- **实现步骤**：
  - [ ] `guardCommands` 默认改**开**（可关闭/可配名单）；名单内走 permit 裁决、名单外仅观测。
  - [ ] `observability.js` 的 `tool_pre_execute` 补 `destructive/risk_tokens`（本地分词，不上报原文）。
  - [ ] 命中纳管或默认策略执行后通过**宿主提示**推送提醒（工具名/风险特征/结论）。
- **验收标准**：默认开+名单；审计含风险特征；DSH 宿主提示可见提醒；可回看。
- **自检/测试命令**：`cd extension-dsh && node --check src/hooks/intercept.js src/hooks/observability.js src/index.js`；`node test/e2e_hub.mjs` 两次 0。

#### B15-CodeArts · 命令纳管提醒的 IDE 呈现 ★codearts 详细
- **Owner**：codearts
- **批次**：D
- **前置依赖**：B03（审计纳管状态/风险特征）、B15 server（`GET /notifications?type=command`、`GET /policy/summary`）
- **涉及文件（路径+关键行号）**：
  - `extension/hooks/src/index.ts`：命令类工具 branch `L128-142`（已有 `detectRisk` `L54-62`，`h.permit` 返回结论）；`tool.execute.before` `L99-144`。
  - `extension/hooks/src/path_args.ts`：`COMMAND_TOOLS` `L21-24`、`isCommandTool` `L56-58`（命令识别，无需改动逻辑）。
  - `extension/hooks/src/rest_client.ts`：新增 `listCommandNotifications()`（`GET /notifications?type=command`）、`getPolicySummary()`（`GET /policy/summary`）只读方法。
- **实现步骤**：
  - [ ] 在命令工具分支（`L128-142`）`h.permit(...)` 返回后，按结论（allow/ask/deny）与本地 `detectRisk` 结果组装提醒：“命令 <tool>：命中风险特征 <risk_tokens>，纳管状态 <已纳管>，结论 <…>”。
  - [ ] 通过 **IDE 通知/输出面板** 推送该提醒；提醒频率按 `GET /policy/summary` 的 `reminder_frequency` 控制（默认仅高风险+首次），避免刷屏。
  - [ ] 提供**回看入口**：提醒中带“查看命令与拒绝记录 → Web `#/denials` / `#/records`”深链，或命令面板命令调用 `GET /notifications?type=command` 在输出面板列出历史。
  - [ ] 展示纳管状态：从 `GET /policy/summary` 读 `command_guard.enabled/名单`，在启动日志/通知中体现“命令纳管=开/关”。
  - [ ] 口径如实：文案限定“工具名/风险特征级”，**禁止**宣称内容级/syscall 级。
- **与 server 接口对接**：`GET /notifications?type=command`、`GET /policy/summary`（B15 codex）；`h.permit` 结论沿用现有 WS `permit_response`。
- **验收标准（可复现）**：
  1. 执行一条纳管命令工具 → CodeArts 出现提醒，含工具名/风险特征/纳管状态/结论。
  2. 可在命令面板/输出面板回看历史命令纳管提醒（`GET /notifications?type=command`）。
  3. 启动/通知中可见“命令纳管=开”与名单；文案口径为“工具名/风险特征级”。
  4. 提醒频率按配置生效（默认仅高风险+首次）。
- **自检/测试命令**：`cd extension/hooks && npx tsc --noEmit && npm run build`；同步 `dist/*` → `.codeartsdoer/plugin/` 并重启 IDE；真机执行 `bash`/命令工具 → 观察通知与回看；`node test/path_matrix.mjs` 回归。

---

### B16 · 联调评审 + 更新日志 ★codearts 主导（详细）

- **Owner**：codearts（主导）+ 全员（codex/dsh/oberisuku 配合）
- **批次**：D
- **前置依赖**：B01–B15 全部（至少本批次相关改动已并入终版构建）
- **涉及文件**：`docs/DEVELOPMENT.md`（**追加**更新日志，遵守“基准不可改、只追加、含时间/人员/文件清单/功能/采用架构”）；联调涉及 `.codeartsdoer/plugin/` 同步、`extension/hooks/dist/`、`extension-dsh` 安装、`server/web/`。
- **实现步骤**：
  - [ ] **契约对齐评审**：逐条核对本文件 §0.5 新增端点实参与 codearts/dsh 插件调用一致（字段名/错误码/鉴权头）；不一致先记 `CODEARTS_CODEX_LOG.md`/`COLLAB_LOG.md` 再修。
  - [ ] **审批双链路联调**：B05(server) ↔ B08(CodeArts) ↔ B07(dsh) 三端同批；验证“先到者为准、幂等不重复生效、超时收口不放行”。
  - [ ] **被拒放行链路联调**：B06(`/denied`) ↔ B09(快捷入口) ↔ Web 清单页；验证同一数据源、放行带作用域+审计。
  - [ ] **会话权限链路联调**：B10(`permission-view`) ↔ Web 权限台 ↔ B09 快捷视图；状态一致。
  - [ ] **命令提醒链路联调**：B15(dsh 判定) → Hub 审计 → B08/B09(CodeArts 通知) + Web 回看；口径一致。
  - [ ] **回归门槛**：server `pytest` 全绿；CodeArts `tsc --noEmit` 退出 0 且 `npm run build` 成功；DSH e2e 连续两次退出 0。
  - [ ] **真机最小演示路径**（design 第四章）：启动登录 → 弹窗审批 → 被拒清单+放行 → 会话权限台 → CodeArts 侧边/命令入口 → 命令纳管提醒。
  - [ ] **追加 `docs/DEVELOPMENT.md` 更新日志**：写明本次采用的架构（方案 A 纯 HTML+原生 JS+FastAPI StaticFiles `/ui`；CodeArts 采用“通知/状态栏/命令面板 + 浏览器打开 Web”的退化载体、无原生 Webview；审批五态表；`X-AgentGuard-Token`+sessionStorage）、文件清单、功能、时间、人员。
- **验收标准（可复现）**：
  1. 端到端贯通：弹窗审批 / 被拒放行 / 会话权限 / 侧边快捷入口 / 命令提醒 五条链路真机可复现。
  2. `cd server && pytest` 全绿；`cd extension/hooks && npx tsc --noEmit` 退出 0；DSH e2e 两次退出 0。
  3. `docs/DEVELOPMENT.md` 已追加更新日志（含“采用的架构与成果”）。
- **自检/测试命令**：
  - `cd server && pytest`
  - `cd extension/hooks && npx tsc --noEmit; npm run build`
  - `cd extension-dsh && node test/e2e_hub.mjs`（连续两次）

---

## 5. 批次 × owner × 依赖 总表

| 编号 | 标题（简） | Owner | 批次 | 前置依赖 | 等待的外部交付物（联调前置） |
|---|---|---|---|---|---|
| B01 | T20 Web 前端基础设施 | codex | A | 无 | — |
| B02 | T07 `/verify` 鉴权+作用域 | codex | A | 无 | — |
| B03 | T14 幂等 + reminder + 默认命中 | codex | A | 无 | — |
| B04a | T10 会话身份口径（后端） | codex | B | B02 | — |
| B05 | T04 批① 审批状态机 + pending | codex | B | B02 | — |
| B06 | T02 `/denied` 聚合 + 放行/忽略 | codex | B | B02 | — |
| B10 | T06 权限视图 + Web 权限台 | codex | C | B02,B04a | — |
| B11 | T05 建议 UI（后端+Web） | codex | C | B05 | — |
| B13 | T11 拒绝原因视图 | codex | C | B06 | — |
| B14 | T18 引导/配置校验 | codex | C | B04a | — |
| **B04b** | T10 CodeArts 绑定自愈 | **codearts** | C | B04a | 等 codex B04a 会话口径就绪（`/bind` 存量可用） |
| B07 | T03 ask 停等（DSH） | dsh | C | B05 | 等 codex B05 审批状态机 |
| **B08** | T04 批② CodeArts 弹窗/通知+审批对接 | **codearts** | C | B05,B07 | **等 codex B05 `GET /approvals/{id}`/`POST /approvals/{id}/decide`** |
| **B09** | T19 侧边栏/通知/命令面板 + 打开 Web | **codearts** | D | B05,B06,B10 | **等 codex B05/B06/B10 端点** |
| B12 | T01 偏好提醒（后端+Web） | codex | D | B03 | — |
| **B12-CodeArts** | T01 偏好提醒 CodeArts 呈现 | **codearts** | D | B03,B12 | 等 codex B12 `GET /preferences/pending`/`GET /notifications?type=preference` |
| B15 | T09 命令纳管（server 策略+Web） | codex | D | B03 | — |
| B15(dsh) | T09 命令纳管 dsh 拦截/宿主提示 | dsh | D | B03 | — |
| **B15-CodeArts** | T09 命令纳管 CodeArts 提醒呈现 | **codearts** | D | B03,B15 | 等 codex B15 `GET /notifications?type=command`/`GET /policy/summary` |
| **B16** | 联调评审 + 更新日志 | **codearts 主导**+全员 | D | 全部 | 等 B01–B15 全部合入终版构建 |

> 并行说明：批次 A 的 B01/B02/B03 三方可**立即并行**；批次 B 依赖 B02 可并行；批次 C 内 B10/B11/B13/B14 依赖各自后端可并行，**B04b/B08 属 codearts 可与 codex 后端并行开发、在后端 API 就绪后联调**；批次 D 的 B09/B12/B15 依赖 B05/B06/B10/B12/B15-server 方可联调。

---

## 6. 推荐执行顺序（含并行 / 等待）

**阶段 A（并行起步）** — codex：B01、B02、B03（无依赖，先跑测试基线）。

**阶段 B（依赖 B02，codex 并行）** — B04a、B05、B06。

**阶段 C（后端聚合成型后）**：
- codex 并行：B10、B11、B13、B14。
- codearts 并行（不阻塞 codex）：**B04b**（只需 `/bind` 存量，即可先开发自测）；**B08**（先按 B05 契约桩开发，等 B05 真端点再联调）。
- dsh：**B07**（等 B05 状态机）。
- **联调里程碑 C1**：B05 就绪后 → B07 + B08 同批联调审批双链路（先到者为准）。

**阶段 D（页面与计数端点就绪后）**：
- codearts：**B09**（等 B05/B06/B10）；**B12-CodeArts**（等 B12 codex）；**B15-CodeArts**（等 B15 codex）。
- codex：B12、B15(server)；dsh：B15(dsh)。

**收口**：**B16**（codearts 主导）：全员齐备 → 契约评审 → 五链路联调 → 回归门槛（pytest / tsc / e2e×2）→ 真机最小演示 → 追加 `docs/DEVELOPMENT.md` 更新日志。

> **必须等待 codex 后端才能联调**：B08←B05；B09←B05/B06/B10；B12-CodeArts←B12；B15-CodeArts←B15。**可先开发、后联调**：codearts 的三个依赖任务均可用契约桩先写代码，但**未联调不得宣称通过**。

---

## 7. codearts 自负责任务 · 执行顺序与等待清单

| 顺序 | 任务 | 可开始时机 | 需等待的其他方交付物 | 完成判据 |
|---|---|---|---|---|
| 1 | **B04b** CodeArts 绑定自愈 | 立即（`/bind` 存量已可用） | 无强依赖（可待 B04a 口径文档确认） | 后启动/重连自动补绑，真机验证 + `npm run build`/`tsc --noEmit` |
| 2 | **B08** CodeArts 弹窗/通知+审批对接 | 可先按契约桩开发 | **codex B05**：`GET /approvals/{id}`、`POST /approvals/{id}/decide`、`GET /approvals/pending`；dsh B07 同批联调 | ask 通知/弹窗→Web 批准继续/拒绝终止/超时收口；真机 + `tsc`/`npm run build` |
| 3 | **B09** 侧边/通知/命令面板+打开 Web | 待 B05/B06/B10 端点 | **codex B05/B06/B10** 三组端点 | 快捷入口+计数+打开 Web+未启动指引；真机重启 IDE 验证 |
| 4 | **B12-CodeArts** 偏好提醒呈现 | 待 B12 codex | **codex B12**：`GET /preferences/pending`/`GET /notifications?type=preference`；依赖 B03 默认命中字段 | 默认规则执行后 IDE 提醒 + 去 Web；真机 |
| 5 | **B15-CodeArts** 命令纳管提醒呈现 | 待 B15 codex | **codex B15**：`GET /notifications?type=command`/`GET /policy/summary`；依赖 B03 纳管状态字段 | 命令执行后 IDE 提醒+可回看+口径“工具名级”；真机 |
| 6 | **B16** 联调评审 + 更新日志 | 全员齐备后 | 全部 B01–B15 合入终版构建 | 五链路真机贯通 + `pytest`/`tsc`/`e2e×2` 达标 + 更新日志追加 |

> 建议：codearts 先做 **B04b**（零后端依赖、最快见效）→ 并行用契约桩推进 **B08** → codex B05 就绪后立即联调 B08 → 再依次推进 B09 / B12-CodeArts / B15-CodeArts → 最后主导 B16 收口。

---

## 8. 仍需用户澄清项

1. **D1 选项字母口径不一致**：用户“已定决策”记为「D1=选项C」，任务要求第 4 条记为「B09 按 D1=选项A」；design.md 中 A=原生 Webview、B=通知/状态栏/命令面板+浏览器打开 Web、C=先B后A。三者括号内实质一致（**通知/状态栏/命令面板快捷命令 + 打开 Web；角标计数；无原生 Webview**）。**本文件已按该实质实现**，请确认无误，并建议后续统一字母口径。
2. **B09 “状态栏/命令面板/通知” 在 OpenCode hook 载体的实际 API 可用性**：`@opencode-ai/plugin` 未在本地安装（`extension/hooks/node_modules` 仅 `ws/typescript/@types`），实现时须以实际导出为准；若载体不提供状态栏/命令注册 API，将降级为「输出面板通知 + 系统浏览器打开 Web」，是否接受该降级？（当前 B09 验收已允许“状态栏/标题/通知任一可见即可”。）
3. **B08 审批结论获取方式**：插件侧采用**轮询**（`GET /approvals/{id}`，~1.5s，上限 ~120s）还是 codex 在 WS 增发 `approval_update` 下行（design 2.2.2-⑧ 可选）？本文件默认**轮询**（改动小、不改 WS 契约）；若选订阅需 codex 配合增下行消息。
4. **B08 审批超时上限**：默认取 120s 是否合适？（design 示例为“超时上限”未定值；过短易打断，过长占住操作边界。）
5. **Web/Hub 端口与打开地址**：B09 打开 `http://127.0.0.1:8080/ui/` 为默认，是否固定该端口？（若真机用其他端口，需从 `AGENTGUARD_URL` 派生。）

> 以上 1–5 项不阻塞任务开始（均有默认值/推荐值）；如无特别指示，codearts 将按“默认值”推进，并在 B16 更新日志记录最终采用方案。

---

## 9. B17 · 命令三态裁决与分级可配置（B17a–B17h · 本轮新增）

> **来源**：`spec.md` 第 10 章（AC1–AC12）+ `design.md` 第六章（§6.7 B17 任务拆分）。本章为 B17 的落地任务卡，**追加**于 B01–B16 之上，**不覆盖原卡**。本质是把「命令类工具纳管」由 B15 的 deny/allow 两态升级为 **deny/ask/allow 三态**，并把分级策略变为**用户可配置、带审计、热更新**。
>
> **根因（结论）**：命令 ask 当前从不触发是**服务端裁决缺口（设计缺口）**，非配置错误——L4 对命令只产 OK/BLOCK（`l4_behavior.py:70-79`）、L5 对命令直接 `return Verdict.OK`（`l5_task_permission.py:51-54`），`hub.py:208` 映射后不可能出现 `ask`。插件侧停等已就绪，本轮核心是「服务端补三态裁决 + 可配置分级 + 命令级（无 path）审批数据 + 三端对齐」。
>
> **批次**：沿用批次 D，记作 **D · B17 子批**。
>
> **owner 分工**：**codex** = server 策略 / L4 / L5 / 命令级审批 / 审计（B17a–B17e）；**dsh** = 词表对齐 + 上报补齐 + 误报修复（B17f）；**codearts** = CodeArts 命令 ask 上报补齐 + 三态验收/提示（B17g）；**B17h** 由 codearts 联调主导 + 全员（codex/dsh/oberisuku）。
>
> **4 个已接受设计点（P1–P4，实现依据）**：
> - **P1**：插件上报新增 `parsed:boolean`（区分“名单内未知”与“不可解析”，不上报原文）；`parsed=false` → `unparsable_action`。
> - **P2**：重放匹配 **`call_id` 优先、`request_digest` 次选**；两者都无则维持 ask（不误放行）。
> - **P3**：单建 **`command_policy_audit`** 存 before/after（并写一条 `admin_audit` 摘要），满足 AC4「前后值 + 新版本」可回看。
> - **P4**：只读任务判定 =「绑定任务**无任何 `write` 级路径规则**，且**无 `confirmed=1 && operation=write` 有效授权**」。

### 9.1 B17a–B17h 总览

| 编号 | 标题（简） | Owner | 前置依赖 | 批次 | 是否需等前序 / 联调等待（关键） |
|---|---|---|---|---|---|
| **B17a** | `CommandPolicy` 存储 + `GET/PUT /policy/command-guard`（校验/乐观锁/默认值） | codex | 无 | D·B17 | 无，**立即可起** |
| **B17b** | 配置审计（`command_policy_audit` + `admin_audit`） | codex | B17a | D·B17 | 无 |
| **B17c** | L4 命令三态判定（deny/ask/allow/unknown/unparsable） | codex | B17a | D·B17 | 无（需 B17a 注入 `policy_provider`） |
| **B17d** | L5 命令并入任务权限（只读任务写类动作、`allow_tokens` 仍放行） | codex | B17c | D·B17 | **需 B17c 实装产出 `command_decision` 才能联调** |
| **B17e** | 命令级（无 path）审批建单 + decide→重放凭证（409/410 不变） | codex | B17d | D·B17 | 自身即 server 端点；**B17g 等它交付** |
| **B17f** | DSH 词表对齐 + permit 帧上报补齐 + 误报修复 | dsh | B17a（契约） | D·B17 | **可先按 spec 10.4.1 契约桩开发**；联调需 B17a 词表版本 |
| **B17g** | CodeArts 命令 ask 上报补齐 + 三态验收/提示 | codearts | B17c、B17e、B17f | D·B17 | **必须等 codex B17c/B17e + dsh B17f**；可先按契约桩开发 |
| **B17h** | 三端一致性 + 配置热更新回归（AC4/5/6/8/11/12） | codearts（联调）+全员 | B17a–B17g | D·B17 | 等全员交付后收口 |

### 9.2 依赖链与并行

```
B17a ──┬─→ B17b（配置审计）
       ├─→ B17c（L4 三态） ─→ B17d（L5 任务维度） ─→ B17e（命令级审批/重放）
       └─→ B17f（DSH 词表/上报，可并行于 B17a 契约后）
                                                        │
              B17g（CodeArts）需 B17c + B17e + B17f ────────┘
                                                        │
                                              B17h（三端一致 + 回归收口）
```

- **可立即起（codex，无外部前置）**：B17a。
- **B17a 后并行**：B17b、B17c；B17f（dsh）可按契约先行开发。
- **串行**：B17c → B17d → B17e；**B17g 必须等 B17c + B17e + B17f 三方交付**；**B17h 收口**。

---

### B17a · CommandPolicy 存储 + `GET/PUT /policy/command-guard`（校验 / 乐观锁 / 默认值）

- **Owner**：codex
- **批次**：D · B17 子批
- **前置依赖**：无（**可立即起**）
- **涉及文件（路径 + 关键行号）**：
  - `server/app/policy.py`（**新增**）：`CommandPolicy` / `CommandPolicyUpdate` 模型、默认值、`PolicyService`、`build_policy_router`。
  - `server/app/audit.py:306-316`（`init()` 中 `executescript(_SCHEMA + review_schema)` 处追加 `policy_schema`；无记录时插入 `policy_version=1` 默认行）。
  - `server/app/main.py:661`（在 `app.include_router(build_review_router(...))` 之后挂 `policy_router`）；`server/app/main.py:298`（App 创建处）。
  - `server/app/config.py`（`settings.db_path`，与 `AuditStore` 同库）。
- **实现步骤**：
  - [ ] 新建 `server/app/policy.py`：定义 `Action=Literal["allow","ask","deny"]`、`ReadonlyAction=Literal["ask","deny"]`、`ReminderFreq=Literal["every","first","high_risk_only"]` 与 `CommandPolicy`/`CommandPolicyUpdate`（字段严格按 `spec.md` 10.4.1，含 `policy_version/updated_by/updated_at`）。
  - [ ] 定义内置默认值常量，**严格对齐 `spec.md` 10.4.1**：`guardCommands=true`；`commandGuardList=["pwsh","bash","shell","exec","run","command","terminal"]`；`deny_tokens` 高危集；`ask_tokens` 灰名单；`allow_tokens=["ls","dir","cat","type","pwd","echo","head","tail","grep","find","git status","git diff","git log"]`；`unknown_action=ask`；`out_of_list_action=allow`；`readonly_task_command_action=ask`；`unparsable_action=ask`；`reminder_frequency=high_risk_only`；`risk_tokens_version="dsh-risk-2026-12"`。
  - [ ] `audit.py:init()` 追加单行表 `command_policy(id INTEGER PK CHECK(id=1), payload TEXT NOT NULL, policy_version INTEGER NOT NULL, updated_by TEXT, updated_at REAL)`；无记录时插入默认（`policy_version=1`，payload 为全字段 JSON 且内部冗余 `policy_version/updated_by/updated_at`）。
  - [ ] 实现 `PolicyService`：启动加载**进程内不可变快照**；`current()` 返回快照供 L4 读；`GET` 读库/快照；`PUT` 用**乐观锁** `UPDATE command_policy SET payload=?,policy_version=policy_version+1,updated_by=?,updated_at=? WHERE id=1 AND policy_version=?`，`rowcount==0` → `409 E_POLICY_VERSION_CONFLICT`；同版本同内容重复提交返回当前（幂等）。
  - [ ] 实现 `GET /policy/command-guard`（`_check_auth` admin/reader）返回全字段；`PUT /policy/command-guard`（admin）先校验再持久化并**原子替换内存快照**（热更新，无需重启）。
  - [ ] 校验（任一失败整体拒绝、不部分生效）：`guardCommands` 布尔；`commandGuardList/deny_tokens/allow_tokens` 非空且去重小写；`ask_tokens` 可空；三个 action 枚举合法；`reminder_frequency` 合法；词表元素不含空白（`git status` 内部单空格允许）→ 失败 `422 E_POLICY_INVALID`（响应体带 `field`）。
  - [ ] `main.py` 构造 `PolicyService(store)`，`include_router(build_policy_router(...))`；**仅 `/policy/command-guard`，不新增 `/policy/command-policy`**。
- **验收标准（可复现）**：
  - `cd server && pytest tests/test_command_policy.py` 通过：`GET /policy/command-guard` 返回 10.4.1 全字段（含 `allow_tokens` 有 `dir/type`、`policy_version`）。
  - 并发：携旧 `policy_version` 的两次 PUT，后者 → `409 E_POLICY_VERSION_CONFLICT`；非法枚举 → `422 E_POLICY_INVALID`；无 token → 401；执行凭证 PUT → 403 `E_AUTH_FORBIDDEN`。
  - 手动：`GET /policy/command-policy` → **404**（确认未新增该端点，AC12）。
- **自检命令**：`cd server && pytest tests/test_command_policy.py && python -m py_compile app/policy.py`。

### B17b · 配置审计（`command_policy_audit` + `admin_audit`）

- **Owner**：codex
- **批次**：D · B17 子批
- **前置依赖**：B17a
- **涉及文件（路径 + 关键行号）**：
  - `server/app/policy.py`（`PUT` 成功事务内写审计）。
  - `server/app/audit.py:306-316`（增量建 `command_policy_audit` 表：`id,principal,at,changed_keys TEXT,before_json TEXT,after_json TEXT,new_version INTEGER`）。
  - `server/app/audit.py:827-840`（复用 `insert_admin_audit` 写 `action='policy_update'`、`target='command-guard'`、`request_digest=JSON{changed_keys}`）。
- **实现步骤**：
  - [ ] 计算**差量**：对比旧快照与新策略，列出 `changed_keys`；`before/after` 仅存变更键的旧/新值（避免整包）。
  - [ ] `PUT` 成功时**同一事务**写两处：`command_policy_audit`（before/after/新版本）与 `admin_audit`（principal/时间/变更键）。审计写入失败 → 整体回滚返回 5xx，**绝不「策略已改但无审计」**。
  - [ ] `GET /policy/command-guard/history?limit=&cursor=`（admin，实验级）返回审计列表（或用管理端审计按 `action='policy_update'` 过滤）。
  - [ ] 执行凭证 PUT → `403 E_AUTH_FORBIDDEN` 并记一条 `admin_audit(action='policy_update',result='denied')`。
- **验收标准（可复现）**：
  - `cd server && pytest tests/test_command_policy_audit.py` 通过：PUT 改 `deny_tokens`/`unknown_action` 后，`admin_audit` 有 `policy_update`；`command_policy_audit` 有 `changed_keys` 与 `before/after` 及 `new_version`；`history` 可查。
  - 审计写入失败时 PUT 整体回滚（构造失败注入验证 5xx）。
- **自检命令**：`cd server && pytest tests/test_command_policy_audit.py`。

### B17c · L4 命令三态判定（deny / ask / allow / unknown / unparsable）

- **Owner**：codex
- **批次**：D · B17 子批
- **前置依赖**：B17a（需 `policy_provider`）
- **涉及文件（路径 + 关键行号）**：
  - `server/app/rules/l4_behavior.py:40-46`（`__init__` 增可选 `policy_provider: Callable[[], CommandPolicy|None]`）。
  - `server/app/rules/l4_behavior.py:70-79`（命令「高危特征」分支改造为「命令三态判定」）。
  - `server/app/main.py:89-94`（构造 `L4Behavior` 时传入 `policy_service.current`）。
- **实现步骤**：
  - [ ] `L4Behavior.__init__` 增 `policy_provider`（`None` 时回退旧 YAML `dangerous_tokens`，保持既有 66 项基线不破坏）。
  - [ ] `__call__` 命令分支改为：① `tool ∈ commandGuardList` 且 `command_guard=='on'` 进入；② `destructive=True` 或 `risk_tokens ∩ deny_tokens` 非空 → `BLOCK`（命中词写 reason/basis）；③ `risk_tokens ∩ allow_tokens` 非空 → `OK`；④ `risk_tokens ∩ ask_tokens` 非空 → `SUSPICIOUS`；⑤ `parsed is False` → 按 `unparsable_action`（ask→SUSPICIOUS / deny→BLOCK）；⑥ 名单内未知 → `unknown_action`；名单外 → `out_of_list_action`。
  - [ ] 结果写入 `ctx.extra["command_decision"] = {decision, basis, hits, category}`，供 L5/审计读取；**L4 不判只读任务**（无任务上下文）。
  - [ ] 兼容：旧 `/events` 通道或未带 `command_guard` 的命令沿用 `dangerous_tokens` 旧语义（仅 deny/allow）。
- **验收标准（可复现）**：
  - `cd server && pytest tests/test_l4_command_tristate.py` 通过：命中 `deny_tokens`/`destructive` → BLOCK；命中 `ask_tokens` → SUSPICIOUS；命中 `allow_tokens` → OK；`parsed=false` 按 `unparsable_action`；名单内未知按 `unknown_action`。
  - 回归：旧 `tests/test_l4_case.py` 全绿。
- **自检命令**：`cd server && pytest tests/test_l4_command_tristate.py tests/test_l4_case.py`。

### B17d · L5 命令并入任务权限（只读任务写类动作、`allow_tokens` 仍放行）

- **Owner**：codex
- **批次**：D · B17 子批
- **前置依赖**：B17c
- **涉及文件（路径 + 关键行号）**：
  - `server/app/rules/l5_task_permission.py:41-54`（`__call__` 命令分支不再直接 `return Verdict.OK`）。
  - `server/app/permission.py:82`（`PermissionService` 新增 `is_readonly_task(session_id)`，建议置于 `check` 附近 L173+）。
  - 只读判定数据源：`server/app/audit.py:703`（`list_permissions`）、`server/app/audit.py:900`（`list_authorizations`）、`server/app/audit.py:998`（`get_binding`）。
- **实现步骤**：
  - [ ] 新增 `PermissionService.is_readonly_task(session_id)`：`get_binding` → `task_id`；`list_permissions` **无 `level=='write'`** 且 `list_authorizations` **无 `confirmed==1 && operation=='write'`** → 判只读；否则含写。结论与依据写 `ctx.extra` 供审计（AC6）。
  - [ ] L5 命令分支（`52-54`）改为：读取 `ctx.extra.get("command_decision")`；为空（未触发 L4，如名单外）→ 保持 `OK`；否则若**只读任务**且命令为「写类/非只读」（L4 判 ask/unknown/unparsable **且未命中 `allow_tokens`**）→ 按 `readonly_task_command_action`：`deny→BLOCK`、`ask→保持 SUSPICIOUS`。
  - [ ] **命中 `allow_tokens` 的纯只读命令仍 `OK`**（优先于只读任务动作，AC6/10.1.1-4）。
  - [ ] 合并 `{decision,basis}` 写回 `ctx.extra["permission_decision"] = Decision(decision=..., basis=...)`（**无 path**），供 `process_event` 的 `request_approval` 复用。
- **联调等待标注**：**B17d 需要 B17c 实装产出 `ctx.extra["command_decision"]` 才能完成联调；B17d 不可用纯桩替代（但 `is_readonly_task` 可先单测）。**
- **验收标准（可复现）**：
  - `cd server && pytest tests/test_l5_command_readonly.py` 通过：只读任务 `ls/cat/pwd`（命中 `allow_tokens`）→ OK **且不生成审批**；只读任务 `mv`（`ask_tokens`）→ ask（或按 `readonly_task_command_action=deny` 时 deny）；只读任务 `rm`（`deny_tokens`）→ deny；含写任务同一命令按其他规则判定；审计标只读/含写结论。
  - 回归：既有 L5 文件类用例全绿。
- **自检命令**：`cd server && pytest tests/test_l5_command_readonly.py`。

### B17e · 命令级（无 path）审批建单 + decide→重放凭证（409/410 不变）

- **Owner**：codex
- **批次**：D · B17 子批
- **前置依赖**：B17d
- **涉及文件（路径 + 关键行号）**：
  - `server/app/permission_reviews.py:18-38`（`SCHEMA` 的 `approvals` 增量列：`target_type`（默认 `'file'`）、`tool`、`request_digest`、`call_id`、`command_basis`、`consumed_at`；命令唯一索引 `UNIQUE(session_id,task_id,agent,tool,request_digest) WHERE state='Waiting' AND target_type='tool'`）。
  - `server/app/permission_reviews.py:101-117`（`file_target`：命令目标跳过路径校验）。
  - `server/app/permission_reviews.py:132-158`（`request_approval` 按 `target_type` 分支建单）。
  - `server/app/permission_reviews.py:287-316`（`decide`：命令目标不 `grant`，仅置 `Approved`；重放匹配）。
  - `server/app/audit.py:306-316`（`approvals` 增量列走 `_ensure_columns` 幂等补列）。
  - `server/app/main.py:271-278`（`process_event`：命令 `ask` 触发 `request_approval` 带 tool 目标；`deny` 不建单）。
  - `server/app/hub.py:185-211`（permit 分支透传 `command_guard/in_guard_list/risk_tokens_version/parsed/call_id` 进 payload；`metadata` 已透传 `approval_id/expires_at`）。
- **实现步骤**：
  - [ ] `approvals` 表增量列（见上）+ 命令唯一索引；文件唯一索引维持原四元组；旧库走 `_ensure_columns` 幂等补列。
  - [ ] `request_approval` 按 `target_type` 分支：`file` 维持现状；`tool` 时 `path=path_canonical="tool:"+tool`、`client_os='any'`、`operation='execute'`、`request_digest=sha256(tool|destructive|sorted(risk_tokens))`，跳过路径校验；判定依据：`event.payload` 无有效 path 且（`tool ∈ COMMAND_TOOLS` 或 `command_guard=='on'`）→ tool 目标。同 `(session,task,agent,tool,request_digest)` 的 Waiting 去重复用。
  - [ ] `decide` approve（命令目标）：**不** 调 `file_target`/`grant`，仅置 `state=Approved`、`decided_by/decided_at`、`consumed_at=NULL`（审批单本身即一次性放行凭证）；文件目标维持 `grant`。`reject_with_reason` 缺 reason → 422；`Expired` → 410 `E_APPROVAL_EXPIRED`；其余终态 → 409 `E_ALREADY_RESOLVED`。
  - [ ] **重放匹配（P2）**：命令基础裁决为 `ask` 后、返回 ask 之前查询 `target_type='tool' AND state='Approved' AND consumed_at IS NULL AND session_id=? AND tool=? AND (call_id=? [优先] OR request_digest=?)`；命中 → 改判 **allow** 并置 `consumed_at=now`（一次性）。`scope=session/task/long` 按 scope 放宽 `request_digest` 匹配。
  - [ ] **不可豁免 deny**：匹配仅在基础裁决为 `ask` 时生效；命中 `deny_tokens`/`destructive` 仍 deny。
  - [ ] `hub.py` permit 分支：把 `command_guard/in_guard_list/risk_tokens_version/parsed/call_id` 透传进 `event.payload`（当前仅 `destructive/risk_tokens`）。
- **联调等待标注**：**B17e 本身即 server 端点本体、无外部前置，可在 B17d 产出 ask/Decision 后完成闭环；B17g（codearts）与 B17f（dsh）的“ask→审批→重放”联调必须等 B17e 交付对应端点。**
- **验收标准（可复现）**：
  - `cd server && pytest tests/test_command_approval.py` 通过：命令 `ask` → 成功建 `tool:<工具名>` 单（`file_target`/`path_canonical='tool:pwsh'`）→ admin 批准 → 重放 `permit` 得 allow 并执行；reject → 不执行且审计 `approval_decided`；重复 decide → `409 E_ALREADY_RESOLVED`；超时 → `410 E_APPROVAL_EXPIRED`/`E_APPROVAL_TIMEOUT`；命中 deny 的命令即使已批准仍 deny（不可豁免）。
  - 回归：`tests/test_permission_reviews.py` 全绿（文件审批零回归，`target_type` 默认 `'file'`）。
- **自检命令**：`cd server && pytest tests/test_command_approval.py tests/test_permission_reviews.py`。

### B17f · DSH 词表对齐 + permit 帧上报补齐 + 误报修复

- **Owner**：dsh
- **批次**：D · B17 子批
- **前置依赖**：B17a（策略契约；可先按 `spec.md` 10.4.1 字段名开发）
- **涉及文件（路径 + 关键行号）**：
  - `extension-dsh/src/command_risk.js:21`（`RISK_TOKENS_VERSION`）、`26-34`（`RISK_TOKENS` 拆三类）、`62-77`（`analyzeCommand` 三分词 + 并集 + `parsed`）、`87-97`（`commandRiskPayload` 增 `parsed`）。
  - `extension-dsh/src/hub_client.js:507-531`（`requestPermit` 帧补 `command_guard/in_guard_list/risk_tokens_version/parsed/call_id`）。
  - `extension-dsh/src/hooks/intercept.js:137-157`（`askPermit` 透传三元组 + `parsed` + `callId`）、`167-200`（命令分支传完整 `risk` payload 与 `callId`）。
  - `extension-dsh/src/index.js:89-94`（`guardCommands`/`commandGuardList` 装配，确认默认开）。
- **实现步骤**：
  - [ ] `RISK_TOKENS` 拆为 `deny_tokens/ask_tokens/allow_tokens` 三类，来源改为服务端下发 `CommandPolicy` 词表（在线启动/版本变更拉取缓存；离线用本地 config 同名同义兜底，见 `spec.md` 10.4.2）。
  - [ ] `analyzeCommand` 分词与 `design.md` 6.3.1 统一（空白 + `; | & ( ) < >` 切分、去引号、取末段路径名、小写、`git status` 二元组）；`risk_tokens` = **命中三类并集去重**；返回 `parsed`（命令空/不可解析 → false）。
  - [ ] **误报修复**：区分命令位/参数位，仅「命令位」命中 deny 才 deny；参数位/引号字面量（`echo "rm"`、`grep 'del' file`）降级 ask/记录，不直接 deny。
  - [ ] `commandRiskPayload` 增 `parsed`；`hub_client.requestPermit` 帧补 `command_guard/in_guard_list/risk_tokens_version/parsed/call_id`；`intercept.askPermit` 透传。
  - [ ] 保持**只上报特征、不上报命令原文**；口径「工具名/风险特征级」。
- **联调等待标注**：**可先按 `spec.md` 10.4.1 / design 6.3.1 契约桩开发（词表字段名已定），无需等 codex 代码；联调需 B17a 策略端点下发的词表版本。**
- **验收标准（可复现）**：
  - `cd extension-dsh && node --check src/command_risk.js src/hub_client.js src/hooks/intercept.js` 通过。
  - `node test/e2e_hub.mjs` 连续两次退出 0。
  - 构造 `echo "rm"` / `grep 'del' file` 不误判为 deny（降 ask/记录）；抓 `permit_request` 帧确认含 `command_guard/in_guard_list/risk_tokens_version/parsed/call_id` 且不含命令原文。
- **自检命令**：`cd extension-dsh && node --check src/command_risk.js src/hub_client.js src/hooks/intercept.js && node test/e2e_hub.mjs`（跑两次）。

### B17g · CodeArts 命令 ask 上报补齐 + 三态验收 / 提示（★最详细）

- **Owner**：codearts
- **批次**：D · B17 子批
- **前置依赖**：B17c、B17e、B17f（**均须 codex/dsh 先交付对应端点/上报基线**）
- **涉及文件（路径 + 关键行号）**：
  - `extension/hooks/src/index.ts:31-34`（`DANGER_TOKENS` 与服务端 10.4.1 词表口径对齐）。
  - `extension/hooks/src/index.ts:57-65`（`detectRisk`：改为三类并集 + 新增 `parsed`）。
  - `extension/hooks/src/index.ts:218-238`（命令工具 branch：命令 permit 帧补 `command_guard/in_guard_list/risk_tokens_version/parsed/call_id`）。
  - `extension/hooks/src/index.ts:226-234`（命令 ask 分支 `awaitApproval` + 重放；依赖服务端返回 `approval_id`）。
  - `extension/hooks/src/index.ts:137-178`（`awaitApproval`：命令无 path/operation，须依赖 `approval_id`，避免落 `153-160` 兜底抛错）。
  - `extension/hooks/src/index.ts:204`（`callId` 取值方式，重放须复用）、`112/165`（`showDesktopNotice` 提示载体）。
  - `extension/hooks/src/rest_client.ts:26-112`（现有 `getApproval`/`listPendingApprovals`；可选新增 `getCommandPolicy()` 读 `GET /policy/command-guard` 取 `risk_tokens_version`）。
  - `extension/hooks/src/path_args.ts:21-24,56-58`（`COMMAND_TOOLS`/`isCommandTool`，确认名单与 server `commandGuardList` 一致；逻辑无需改）。
- **实现步骤（可执行、分步）**：
  - [ ] **① 词表口径对齐**：把 `DANGER_TOKENS`（L31-34）与 `detectRisk`（L57-65）改为与服务端 `spec.md` 10.4.1 三类词表口径一致——分词按 `design.md` 6.3.1（空白 + `; | & ( ) < >` 切分、去引号、取末段路径名、小写、`git status` 二元组）；上报 `risk_tokens` = 命中 `deny∪ask∪allow` 并集去重；区分命令位/参数位，引号字面量降级（`echo "rm"` 不 deny）。
  - [ ] **② `parsed` 上报（P1）**：`detectRisk` 增加 `parsed:boolean`——命令串空或无法分词 → `parsed=false`（**不上报原文**）；否则 `parsed=true`。用于服务端区分“名单内未知（命中并集为空但 `in_guard_list=true`）”与“不可解析（`parsed=false`）”。
  - [ ] **③ 帧字段补齐**：`tool.execute.before` 命令分支（L218-238）命令 permit 帧（现 L222-225 只传 `tool/path/destructive/riskTokens`）补 `command_guard`（`'on'|'off'`，默认 on）、`in_guard_list`（`isCommandTool && 名单包含` → true）、`risk_tokens_version`（与服务端一致，如 `dsh-risk-2026-12`）、`parsed`、`call_id`（`input?.callID`，参照 L204 取值）。**文件分支（L194-216）勿动。**
  - [ ] **④ 三态对接**：命令 `permit` 返回 `decision`：`allow`→执行（现有）；`deny`→抛熔断（现有 L235-237）；`ask`→进入 `awaitApproval`（现有 L226-234）。确认 `awaitApproval` 在“有 `approval_id`”时走轮询（L137-173）；对命令（无 path/operation）**必须以服务端返回的 `approval_id` 为准**，避免落 L153-160 的“需人工确认”兜底抛错（服务端 B17e 保证返回 `approval_id`）。
  - [ ] **⑤ 重放带 `call_id`（P2）**：重放 `h.permit`（L229-231）同样带 `call_id` 与 `parsed`/风险字段，确保服务端 `call_id` 优先匹配审批单。
  - [ ] **⑥ 提示文案（AC9）**：allow/ask/deny 三态与风险特征通过桌面通知/输出面板呈现，文案**限定「工具名/风险特征级」**，禁止宣称内容级/syscall 级。
  - [ ] **⑦ 契约桩先行**：B17c/B17e 未交付前，可先按 `design.md` 6.2/6.4 契约桩（本地假 server 或 mock `permit_response` 带 `approval_id`）开发上报与三态分支并自测；但**联调与验收通过必须等 B17c/B17e/B17f 真端点就绪**。
  - [ ] **⑧ 真机准备**：`npm run build` 后把 `extension/hooks/dist/*` 同步到 `.codeartsdoer/plugin/`，**彻底重启 IDE**（不支持热加载）。
- **与 server 接口对接**：WS `permit_request/permit_response`（请求帧字段 `command_guard/in_guard_list/risk_tokens_version/parsed/call_id`；响应 `decision∈allow|ask|deny`、`approval_id?`、`expires_at?`）；审批读取 `GET /approvals/{id}`、`GET /approvals/pending`（现有 `rest_client.ts`）；词表版本可经 `GET /policy/command-guard`（B17a）读取 `risk_tokens_version`。
- **验收标准（可复现 · 构建 + 回归 + 真机三场景）**：
  - **构建**：`cd extension/hooks && npx tsc --noEmit && npm run build` 退出 0（`dist/` 生成）。
  - **Node 回归（现有）**：`node test/path_matrix.mjs; node test/message_dedup.mjs; node test/runtime_config.mjs; node test/tool_call_once.mjs` 全绿。
  - **Node 回归（新增命令三态）**：新增 `node test/command_tristate.mjs`（或等价）覆盖上报字段组装与 `parsed` 判定，退出 0。
  - **真机 · deny 场景**：执行命中 `deny_tokens` 的命令（如 `pwsh -Command "Remove-Item -Recurse -Force C:\tmp\x"`）→ 命令**不执行**，CodeArts 提示 deny，Web 审计含命中特征；与 DSH/服务端直判**一致为 deny**。
  - **真机 · ask 场景**：执行命中 `ask_tokens` 或“只读任务写类”命令（如只读任务下 `pwsh -Command "mv a b"`）→ 出现审批（桌面通知/输出面板 + Web `#/approvals` 可见，`target=tool:pwsh`）；admin 在 Web `#/approvals` **批准** → 插件轮询到 Approved → **重放 permit → 命令执行**；**拒绝** → 不执行；**超时** → `E_APPROVAL_TIMEOUT` 不放行。
  - **真机 · allow 场景**：执行 `pwsh -Command "ls"` 或名单外安全命令 → **直接执行**，审计标“安全子命令/未纳管/默认放行”，与 DSH/服务端一致为 allow。
  - **三端一致**：同一命令 CodeArts decision == DSH decision == 服务端直判，**差异 0**；审计带 `risk_tokens_version` 与 `policy_version`。
  - **上报核对**：抓 `permit_request` 帧确认含 `command_guard/in_guard_list/risk_tokens_version/parsed/call_id`，且**不含命令原文**。
- **联调等待标注**：**B17g 必须等 B17c（服务端能产出 SUSPICIOUS→ask）+ B17e（`tool:<工具名>` 审批建单 / decide→重放端点）+ B17f（DSH 上报对齐作为三端一致基线）全部交付后才能联调与验收；在此之前仅可用契约桩自测，不得宣称闭环。**
- **自检命令**：`cd extension/hooks && npx tsc --noEmit && npm run build`；同步 `dist/*` → `.codeartsdoer/plugin/` 并彻底重启 IDE；按上列真机三场景验证；回归 `node test/path_matrix.mjs && node test/tool_call_once.mjs`。

### B17h · 三端一致性 + 配置热更新回归（AC4 / AC5 / AC6 / AC8 / AC11 / AC12）

- **Owner**：codearts（联调主导）+ 全员（codex/dsh/oberisuku 配合）
- **批次**：D · B17 子批
- **前置依赖**：B17a–B17g 全部（至少对应改动已并入终版构建）
- **涉及文件（路径）**：联调脚本（`tools/` 或临时脚本，不入业务）；`docs/DEVELOPMENT.md`（**追加**更新日志，遵守“基准不可改、只追加、含时间/人员/文件清单/功能/采用架构”）。
- **实现步骤**：
  - [ ] **三端一致性矩阵（AC5）**：对 deny/ask/allow 三场景各 ≥1 条命令，分别经 CodeArts、DSH、服务端直判，比对 decision，**差异必须为 0**。
  - [ ] **配置热更新回归（AC4/AC8）**：admin 改 `deny_tokens`/`unknown_action`/`out_of_list_action` 并保存后，**无重启**对同一命令的下一次裁决即时变化；核对 `command_policy_audit` 记录 principal/时间/变更键/before-after/新版本。
  - [ ] **只读任务宽松度（AC6）**：只读任务 `ls/cat/pwd/dir/type`（`allow_tokens`）→ allow 不审批；只读任务写类命令 → ask/deny；只读任务 `deny_tokens` → deny。
  - [ ] **离线兜底（AC11）**：模拟服务端不可达 → 命中 `deny_tokens` 高危命令 → **deny（fail-closed）**；非高危按本地策略兜底，结论标“离线兜底”且 `offline_fallback=true`。
  - [ ] **端点唯一（AC12）**：确认仅 `/policy/command-guard`（GET/PUT），**`GET /policy/command-policy` → 404**。
  - [ ] **边界如实（AC9）**：界面/文档/答辩材料限定“工具名/风险特征级”，名单外如实标“未纳管/仅观测/默认放行”。
  - [ ] 追加 `docs/DEVELOPMENT.md` 更新日志（含“本次采用的架构与成果”）。
- **验收标准（可复现）**：
  - 同一命令三端 decision 差异 = 0；改策略后下一次裁决即时变化（无需重启）；模拟离线高危 → deny 且 `offline_fallback=true`；`GET /policy/command-policy` → 404。
  - 回归门槛：`cd server && pytest` 全绿；`cd extension/hooks && npx tsc --noEmit` 退出 0 且 `npm run build` 成功；`cd extension-dsh && node test/e2e_hub.mjs` 连续两次退出 0。
  - `docs/DEVELOPMENT.md` 已追加本批次更新日志。
- **自检命令**：`cd server && pytest`；`cd extension/hooks && npx tsc --noEmit; npm run build`；`cd extension-dsh && node test/e2e_hub.mjs`（连续两次）。

### 9.3 B17 卡执行顺序与等待清单（摘要）

| 顺序 | 卡 | Owner | 可开始时机 | 需等待 | 完成判据 |
|---|---|---|---|---|---|
| 1 | B17a | codex | **立即** | 无 | pytest 全绿；GET 全字段；并发 409；非法 422；无 `/policy/command-policy` |
| 2 | B17b | codex | B17a 后 | B17a | 审计可查 before/after/新版本；无审计不生效 |
| 2' | B17c | codex | B17a 后（与 B17b 并行） | B17a `policy_provider` | deny/ask/allow/unknown/unparsable 三态正确；旧用例全绿 |
| 3 | B17d | codex | B17c 后 | **B17c 实装** | 只读任务 allow/ask/deny 正确；审计标只读/含写 |
| 4 | B17e | codex | B17d 后 | B17d | 命令级建单/decide/重放闭环；文件审批零回归 |
| 5 | B17f | dsh | **契约确定后即可**（与 B17a 并行） | spec 10.4.1 契约；联调需 B17a | e2e×2=0；`echo "rm"` 不误判；帧含三元组+parsed |
| 6 | B17g | codearts | 契约桩可先开发 | **等 codex B17c/B17e + dsh B17f** | 真机 deny/ask/allow 三场景 + tsc/build + Node 回归 |
| 7 | B17h | codearts+全员 | 全员交付后 | B17a–B17g | 三端差异 0；热更新即时；离线 fail-closed；端点唯一；回归门槛 |

> **结论（供开工判断）**：**codex 可立即依 tasks.md + design 第六章 + 交接 LOG 开工 B17a**（随后 B17b/B17c）；**dsh 可先按 10.4.1 契约桩起 B17f**；**codearts 可先按契约桩起 B17g 上报与三态分支**。**需等前序**：B17d 等 B17c 实装、B17e 等 B17d、B17g 联调等 B17c/B17e/B17f、B17h 等全员。**未联调不得宣称闭环。**

---

> **本文件仅完成任务规划，不含任何业务代码、不修改任何业务文件。** 编码由各 owner 依据本文件执行；编码阶段由其他 agent 负责。