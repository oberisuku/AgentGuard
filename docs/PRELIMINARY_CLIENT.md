# Windows 客户端接入与验收

下载 [clients.zip](https://github.com/oberisuku/AgentGuard/releases/latest/download/clients.zip) 并解压到固定目录，另备一个独立的测试项目。需要 CodeArts、Python 3.11 至 3.13 和 Node.js（含 npm）。DSH 仅用于双端协作。

1. 在客户端目录的 PowerShell 运行 `.\AgentGuard.cmd check-env` 检查环境，然后运行 `.\AgentGuard.cmd 1`。输入项目目录，新项目回车默认仅 CodeArts。按提示安装 ws、输入客户端接入码并确认备份。
2. 在 CodeArts 扩展页面从 VSIX 安装包内侧栏扩展。保存工作并退出 CodeArts。
3. 双击 AgentGuard.cmd 选 2 启动。在 AgentGuard 侧栏切换空间，填写服务地址、网页码及客户端码。发送“只读查看项目结构”，在工作台批准正确的工作区后重试，检查操作记录。单端到此完成，无须配对。
4. 选 4 检查连接。选 5 只启动 CodeArts，不改变已有双端项目的设置。配置及备份仅保存在本机个人目录的 .agentguard/projects 下，请勿上传。

## 可选的双端协作

安装时选 2 使用 CodeArts + DSH。已有单端项目可选 1 更新，选双端并沿用空间。用 DSH 插件管理器安装 extension-dsh 和助手显示的 dsh-mcp 目录。旧版同名配置包需先卸载。完全退出两端后选 2 启动，输入 DSH 路径，或输入 0 本次跳过。

双方打开同一目录并发起只读操作。核对工作区后在协同中心创建任务，复制本机助手配置，侧栏启动助手选 3 粘贴。分别调用 project_overview，确认角色不同、目标相同。若绑定失效，回原任务恢复协作并重新执行选项 3。

## 录屏提示词

- CodeArts 先执行「作为技术负责人，先查看当前协作任务。请给已有模拟登录接口增加昵称，运行后端测试，预检并发布更新后的接口成果，委托 DSH 适配欢迎语。不要改前端，等待回传。」
- DSH 执行「查看协作收件箱，接受前端委托，获取并复核最新接口，按接口适配欢迎语并测试。登记采用，交付时关联委托和依赖。不要改后端。」
- CodeArts 执行「查收前端交付，核对依赖版本，运行前后端测试。报告实测结果与尚未验证的部分，不再改动代码。」

录制时隐藏所有令牌、配对配置和个人目录。未观察到空闲主动提醒时，展示真实的查收动作。视频按 team.mp4、review.mp4、verify.mp4 命名，每条不超过两分钟。

## R8 使用提示

- 侧栏自动接入的项目可选 7 补齐双端配置。切换项目时先完全退出两个应用，再从助手选 2 并确认两端打开相同的项目文件夹。
- 首次安装要联网下载 Python 依赖。若长时间停在 Installing client dependencies，请检查当前网络能否访问所配置的 pip 源。在客户端目录运行以下命令可查看具体错误。

```powershell
.\.client-env\Scripts\python.exe -I -m pip install --timeout 15 --retries 1 httpx
```

## 从源码构建 Windows 客户端

在仓库根目录执行以下命令，产物位于 dist/r8。仅构建客户端无需历史 ECS 部署包。

```powershell
npm --prefix extension/hooks ci
npm --prefix extension/hooks run build
py -3.11 tools/build_client_r8.py --client-only
```

## 本地可信核验示例

在已装好服务端依赖的 Windows 源码环境中运行以下命令。示例使用预置的错误报告和项目的独立复算、JSON 字段修订函数。第二条命令在示例目录生成 report-draft.json，原报告不变。示例不连接线上 Hub，负责人和单位仍需人工核对。

```powershell
.\server\examples\planning\video-03\verify.cmd
.\server\examples\planning\video-03\verify.cmd --repair
```
