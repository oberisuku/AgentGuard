# 项目简报 · oberisuku（历史存档）

> **已停止维护（2026-12-08）**：个人简报机制已废止，内容与后续进展以
> `docs/DEVELOPMENT.md` 的统一开发文档为准。本文件仅作历史存档，不再更新。
>
> 本文件是 **oberisuku** 的个人简报，同时也是**给队友的当前信息基准**。
> 内部 agent 协作文档（交接/协作日志/路线图/审查记录）**不随仓库分发**；队友以本文件为准。
> 若与其他成员简报冲突，按 README「团队协作规范」报告处理。

## 1. 项目一句话

**AgentGuard**：给 AI Agent 加一层"上下文完整性保护 + 篡改熔断 + 操作溯源"的安全监护系统。参赛：华为 ICT 创新赛。

## 2. 当前状态（2026-12-01）

- ✅ **服务端 Hub**（Python + FastAPI + WebSocket）：事件接入、规则引擎（L1/L2/L4）、SQLite 审计、`/verify` 重放校验、`/control` 指令下发、**文件租约**（读写互斥）。
- ✅ **CodeArts 扩展**（Hook，按官方 **OpenCode Plugin 格式**）：`tool.execute.before` → 向 Hub 申请许可（`permit`）→ 危险则中断；事件上报。**真机实测通过**（`rm` → deny、内置 `deleteFile` → deny、正常工具 → allow）。
- ✅ **DSH 插件**（`extension-dsh/`，dsh 维护）：A 档观测真机验收通过（`tool_pre_execute`/`tool_result`/`agent_status` 已落库）。
- ⬜ DSH 侧 B 档（`ask` + `approval answerer` 转发 permit）。
- ⬜ 阶段 3：文件租约协调（CodeArts 持写锁时 DSH 写等待）——Hook 目前只做许可，**尚未申请租约**。
- ⬜ DSH 侧上下文完整性仍缺 `message_added` 数据源（OQ-10，dsh 在查安装包 API）。
- ⬜ demo 编排 / 答辩口径。

## 3. 架构（简）

```
CodeArts Hook / DSH 插件 ──WS 出站──▶ Hub（规则引擎 → 审计 → 熔断 / 租约）
codex 等 ──进程旁路 /events──────────┘
```

- Hub 作 WebSocket server；插件**出站**连接 `ws://127.0.0.1:8080/ws/agent?token=...`（不用 DSH 无鉴权的 19387 入站）。
- 核心数据结构：Merkle 树（上下文指纹）+ 链式根校验 + `/verify` 重放。

## 4. 如何跑通（本地 demo）

### 4.1 服务端
```bash
cd server
py -3.11 -m venv .venv        # 首次（需 Python ≥ 3.10）
.venv\Scripts\activate
pip install -e .
uvicorn app.main:app --host 127.0.0.1 --port 8080
```
健康检查：`GET http://127.0.0.1:8080/health` 返回 ok。

### 4.2 CodeArts Hook
```bash
cd extension/hooks
npm install        # 首次
npm run build
```
然后：
1. 把 `extension/hooks/dist/*` 复制到 `<项目根>/.codeartsdoer/plugin/`；
2. `<项目根>/.codeartsdoer/package.json` 写 `{"dependencies":{"ws":"^8.18.0"}}`（CodeArts 启动自动装）；
3. `<项目根>/.codeartsdoer/plugin/package.json` 写 `{"type":"module"}`；
4. **重启 IDE**（Hook 不支持热加载）。

### 4.3 DSH 插件
见 `extension-dsh/`（dsh 维护；bundle 安装由负责人用 `plugin_manager` 执行）。

### 4.4 自检脚本
```bash
node tools/smoke_ws.mjs
# 期望：permit(read_file)=allow、permit(rm)=deny、lease=true
```

## 5. 能力边界（答辩务必如实）

- **删除一律拦**（含内置 `deleteFile`）；**写敏感文件**（`.env`/`.ssh`/凭证）拦。
- `echo > .env`（bash 重定向）**不拦**——命令层不做文件内容级拦截，属已知边界。
- 解释器内删除（如 Python `os.remove`）可绕过——无 syscall 级写拦截，属已知逃逸。
- 危险检测按**命令分词精确匹配**（不做子串），且**只对命令执行类工具**。
- DSH：**无损暂停只在 `tools/pre-execute` / `agent/pre-step` 的动作边界**成立。

## 6. 今天（2026-12-01）实现的功能

1. **服务端 Hub**：WebSocket `/ws/agent`、文件租约 `lease.py`、控制路由 `control.py`、`/verify` 重放。
2. **规则引擎修复**：`TOOL_PRE_EXECUTE` 纳入判定（BUG-1）、Merkle 链式根校验（正常追加不误熔断）、`tool` 类型防御（对象→字符串）。
3. **CodeArts Hook 重构**：按官方 OpenCode Plugin 格式重写，映射 `tool.execute.before`/`permission.ask`/`tool.execute.after`/`chat.message`/`experimental.chat.messages.transform`；`permit` 带 8s 超时兜底（Hub 不可达不卡死）。
4. **安全加固**：删除类工具加入黑名单；敏感路径；Hub permit 必回响应（异常 fail-open，杜绝会话卡死）。
5. **实测**：`rm`/`deleteFile` 被拦并中断，正常操作放行，Hub 终端可见 `[AgentGuard] permit ... decision=...`。

## 7. 下一步

1. DSH 侧 B 档（`ask` + answerer）。
2. 阶段 3：租约协调（Hook 写类工具申请 `lease`）。
3. OQ-10：`message_added` 数据源（DSH 上下文完整性）。
4. demo 编排与答辩口径统一。

## 8. 协作说明

- 个人简报：`docs/briefs/<git用户名>.md`（新人复制 `_template.md`）。
- 内部 agent 协作文档在 `docs/handoff/`（**不随仓库分发**）。
- `codex` 为只读审查者，不写代码；`codearts` 主导规划与测试。