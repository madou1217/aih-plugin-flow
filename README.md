# Flow · 本机工作流与 Colab 内核

独立的 AIH `process` 插件 `aih.flow`，入口 `aih.flow.ui`（`ui@1`）。需要支持签名视图、私有 `stateDir` 和生命周期版本 1 的宿主。后端本体只用 Python 3.9+ 标准库；macOS 需要 `python3`，Windows 需要 `python.exe`；不自动安装依赖。当前版本优先提供 Colab 账号/实例/内核管理与本机代码片段；Docker、SSH、独立 ComfyUI 服务管理不在本版本范围内。实际可用语言见 `snapshot.languages`：Python、macOS `/bin/sh`、可发现的 `pwsh` 或 Windows PowerShell。**仅运行自己审阅过的脚本**：进程使用服务账户权限，私有工作目录、受限环境和签名不是操作系统沙箱。

## 构建

在 `web/` 已备好前端依赖后执行 `npm run build`，再在仓库根目录执行：

```sh
python3 build.py --target macos --output dist/macos
python3 build.py --target windows --output dist/windows
```

Windows 上可用 `python.exe` 调用构建脚本。省略参数时默认按构建机选择目标并写入 `dist/<target>`。输出目录只包含目标 `plugin.json`、`backend/*.py`、`backend/adapters/*.py`、`backend/adapters/requirements.txt` 及 `ui/aih.flow.ui/{main.js,main.css}`（来自 `web/dist/`，合计最多 4 MiB）。**输出是未签名的打包输入目录**，不是 `.aih-plugin`。在目标平台用 AIH CLI 对该目录打包、签名并安装，密钥和签名制品放在目录外。

清单申请实例 `state` 读写权限，并声明网络来源与非敏感环境变量 `FLOW_JUPYTER_PORT`。权限声明只用于安装核对，不是 OS 沙箱。完整 Colab/Jupyter 功能需要目标设备 Python 安装 `backend/adapters/requirements.txt`（`requests`、`google-auth[requests]`、`keyring`、`websockets`）；缺少可选依赖时基础工作台仍可打开，界面会提示缺少的项。

## Colab 使用指南

1. 在目标设备准备 Python 依赖（建议独立 venv，例如 `python -m venv <目录> && <venv>/bin/pip install -r backend/adapters/requirements.txt`，再把 venv 的 Python 放到插件进程的 PATH 前面）。插件不会静默安装依赖。
2. **无需 Google Cloud 项目、无需在 Cloud Console 启用 API，也无需自建 OAuth 客户端或安装 gcloud。** Flow 使用 `google-colab-cli` 内置的公开 OAuth 客户端（client_id `764086051850-...`，项目 `colab-cli`；与 <https://github.com/googlecolab/google-colab-cli> 的 `oauth_config.json` 一致，Apache-2.0），请求同一组公开 scope，并调用 **google-colab-cli 默认使用的 Colab 会话后端接口**（`https://colab.research.google.com/tun/m/ccu-info|assignments|assign|unassign` 与运行时 Jupyter 代理），即 Google 订阅附带的 Colab 能力。Colaboratory Public REST API（`colaboratory.googleapis.com`）需要单独启用服务/配额项目，官方 CLI 公开客户端调用会返回 403 `SERVICE_DISABLED`，因此本插件不使用它。打开 Flow 的 **Colab** 页，点击「授权 Google 账号」→ 宿主显示确认摘要 → 目标设备系统浏览器完成 Google PKCE 授权（选择你的 Google 账号；若出现应用未验证提示，确认是可信的 Google 官方客户端后继续）→ 浏览器回调本机 `127.0.0.1` 随机端口（180 秒、一次性 state、PKCE S256、nonce），刷新令牌写入系统安全库服务 `aih-plugin-flow`。
3. **可以授权多个 Google 账号**：每次授权会新增账号或更新同账号，并把该账号设为当前账号；其他账号的授权、订阅/规格和实例独立保留，可在账号列表切换当前账号。所有账号均使用 google-colab-cli 的公开 Colab 授权范围（`colaboratory`、`userinfo.email` 等，见 `backend/adapters/oauth.py`）。插件不使用 Gemini 登录态、AIH 账号凭据或浏览器 cookie。
4. 授权后点击「同步 Colab」查看**当前账号**的 CU 余额/每小时费率、活动实例数、后端返回可用 GPU/TPU 规格资格（CPU 始终提供，高内存按订阅资格由后端判定）和已有实例；规格选择同时显示常见内存/显存配置与参考 CU/小时单价（参考估算、非官方固定费率，实际以 Colab 资源面板及运行中速率为准）；切换账号刷新视图，不会合并或改投其他账号的实例与作业。申请新实例前核对账号、规格、本地时限、释放策略与续期/保活开关：`whenIdle` 表示本次执行结束、取消、断开或到期后尝试核实独占空闲会话并仅释放可证明无其他占用的自建实例；`manual` 必须手动释放。`manual` 下可勾选**自动续期与工作区快照**（到期前按 `maxMinutes` 周期自动延长，不因本地倒计时停止使用或自动释放；每次执行或断开后把 `/content` 工作区与常见模型缓存 `~/.cache/huggingface|torch|modelscope` 打包为快照，并保存完整 `pip freeze` 清单（另记录相对基线的变化供概览）；若实例被 Colab 平台回收，自动按相同规格重新申请并恢复快照，再按新实例与快照的 pip 差异安装缺失或有版本变化的包）和**保活心跳**（约每 5 分钟在实例内独立隐藏内核执行一次轻量心跳，降低 Colab 空闲回收概率）；启用时实例持续消耗 CU 直到手动释放。快照保存在目标设备插件私有状态目录 `cloud/snapshots/<account>/<keepId>.*`，释放实例时删除。同一实例存活期间可反复连接/新建内核复用已搭建环境和已下载文件；自动续期/保活不能绕过 Google 的平台回收、最长会话或配额限制，重建后仅恢复文件与 pip 包，内存中进程/变量不保留。本地时限不是 CU 硬上限，规格资格不保证库存，余额与费率以同步结果为准。GPU/TPU 分配可能受 Colab 容量与排队影响等待较久（CPU/T4 通常更快）：提交申请后插件会以同一申请标识自动核实已有分配并持续等待，单次读取超时或接口 5xx 不会直接变成“待人工核实”，直到分配成功、Colab 明确拒绝（如 412/400）、用户取消或超过申请等待时限；进度消息会显示已等待时间。插件不会伪造活动、绕过回收或静默申请收费资源。
5. 在运行时区域连接内核（自管 Jupyter 需在目标环境配置 `FLOW_JUPYTER_PORT` 并在安全库保存 `jupyter:http://127.0.0.1:<port>` 的 token；Colab 用已授权账号）。每个会话使用独立内核，执行 Python 片段前由宿主显示确认摘要；断线不重放代码，需对账或人工核实。关闭页面不会取消作业，重新打开按本地持久化记录追赶状态。
6. 停用/卸载前查看摘要：所有已授权账号的未完成云端作业、待核实作业、尚未释放的自建实例、借用实例和已连接会话都会列出。**停用插件不会释放云端实例，也不会撤销授权，自动回收、自动续期、保活与工作区快照保存都会暂停。** 请先在插件内断开会话并释放自建实例。卸载默认保留私有状态目录，宿主会显示保留位置。

## 保存和运行

1. 打开工作台不会执行任务。保存片段和工作流，新建时 `id` 为空字符串、`revision` 为 0；修改需携带当前修订号。步骤可固定 `snippetRevision`，省略则在预览时解析最新版。预览后内容改变需重新确认。
2. 工作流最多 64 步，`needs` 引用同图步骤 ID。`concurrency` 为 1–8，实例最多 2 个运行同时调度、8 个步骤同时执行、16 个未结束运行。`timeout` 按秒（1–86400）。`retries` 为 0–5 次额外尝试，仅对能证明脚本未启动的临时资源错误指数退避；非零退出、超时和未知结果不重试。
3. 条件默认 `success()`（直接依赖全部成功）；`failure()` 需要至少一个直接依赖失败；`always()` 等待依赖结束但不要求成功。`params.key == "value"` 和 `!=` 要求直接依赖成功且满足字符串比较。取消或结果不明时停止派发，包含清理步骤。
4. 参数在 `Workflow.params` 中声明，运行时可覆盖已声明值。仅用非敏感字符串，名称为英文字母或下划线开头的环境变量名，不能仅大小写不同。键 `foo` 注入 `FLOW_PARAM_foo`，不拼接命令：Shell 用 `"$FLOW_PARAM_foo"`，Python 用 `os.environ['FLOW_PARAM_foo']`，PowerShell 用 `$env:FLOW_PARAM_foo`。不把凭据写进片段、参数、日志、文件名或产物；日志脱敏只作辅助。
5. 同一运行的步骤共享当前目录 `FLOW_WORK_DIR`，另有 `FLOW_RUN_ID`、`FLOW_STEP_ID`。只把完整的最终文件放入 `FLOW_ARTIFACT_DIR`。进程回收后归档至私有 `stateDir/archive/<runId>/`，`Run.artifacts` 返回相对 `name`、字节 `size` 和 `sha256`。最多 64 个普通文件、共 256 MiB；不接受链接、特殊文件或过深目录。工作区 `stateDir/runs/<runId>/` 不是归档。状态和脚本保存在实例目录，不写入插件包。
6. 关闭页面不取消任务。取消需确认，先停止派发，再回收 macOS 进程组或 Windows Job；不回滚已发生的副作用，不支持自行脱离进程组的后台服务。停用前查看未完成事项。重启核对检查点和可验证回执，不凭历史 PID 杀进程，不重放中断步骤；`unknown` 需人工核实后再决定是否重新运行。

## 宿主接口

标准输入输出为逐行 JSON RPC。`prepare` 使用 `generation` 和 `plugins[0].{instanceId,stateDir}`，返回 `state:prepared,lifecycleVersion:1`；`activate` 后等 `published` 才接管 SQLite、云端记录和执行锁；`retiring` 停止派发、回收后释放。两个交接动作均回 `{ok:true}`。只读 `describe` 声明以下动作：

- `snapshot({}) → Snapshot`（当前文档和最多 100 个近期运行，活动优先，受 256 KiB 限制）；`events({runId,after}) → {events,run}`，从 0 起按最后一个 `seq` 增量读取，时间为 Unix 毫秒。输出按行限量、轮转。
- `retireAction: 'retireSummary'`，`retireSummary({}) → {summary}`；合并本机未完成任务与云端未完成/待核实作业、自建未释放实例、借用实例和会话摘要，没有未完成事项时为空字符串。
- `saveSnippet(Snippet) → Snippet`、`saveWorkflow(Workflow) → Workflow` 直接返回新修订。
- `start({workflowId,revision,params}) → Run`、`cancel({runId}) → Run` 由宿主先发 `phase:preview` 得 `{summary,revision}`。用户确认后将该不透明字符串放入 `phase:execute` 调用的顶层 `revision`，业务参数原样保留；不能替代参数里的数字工作流修订。返回的是受理状态，通过 `events` 查看终态。
- Colab/内核动作由 `adapters.Cloud.describe_actions()` 追加，接口与 DTO 见 `backend/adapters/INTERFACE.md`。`cloudStatus` 只读来自 `cloudStatus`；所有写操作都是 confirm 并返回异步 `jobId`，进度通过 `cloudStatus({})` 本地快照读取。Cloud 后端使用 google-colab-cli 相同的 Colab 会话后端（`colab.research.google.com/tun/m`）与本机/Colab 运行时 proxy 连接；公开 REST API（`colaboratory.googleapis.com`）需要额外服务启用/配额项目，官方 CLI 公开客户端会收到 403，故不作为默认路径。