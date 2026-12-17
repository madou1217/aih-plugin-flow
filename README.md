# Flow · 本机工作流

独立的 AIH `process` 插件 `aih.flow`，入口 `aih.flow.ui`（`ui@1`）。需要支持签名视图、私有 `stateDir` 和生命周期版本 1 的宿主。后端只用 Python 3.9+ 标准库。macOS 需要 `python3`，Windows 需要 `python.exe`；不自动安装依赖。实际可用语言见 `snapshot.languages`：Python、macOS `/bin/sh`、可发现的 `pwsh` 或 Windows PowerShell。**仅运行自己审阅过的脚本**：进程使用服务账户权限，私有工作目录、受限环境和签名不是操作系统沙箱。

## 构建

在 `web/` 已备好前端依赖后执行 `npm run build`，再在仓库根目录执行：

```sh
python3 build.py --target macos --output dist/macos
python3 build.py --target windows --output dist/windows
```

Windows 上可用 `python.exe` 调用构建脚本。省略参数时默认按构建机选择目标并写入 `dist/<target>`。输出目录只包含目标 `plugin.json`、五个 `backend/*.py` 模块及 `ui/aih.flow.ui/{main.js,main.css}`（来自 `web/dist/`，合计最多 4 MiB）。**输出是未签名的打包输入目录**，不是 `.aih-plugin`。在目标平台用 AIH CLI 对该目录打包、签名并安装，密钥和签名制品放在目录外。清单只申请实例 `state` 读写权限。

## 保存和运行

1. 打开工作台不会执行任务。保存片段和工作流，新建时 `id` 为空字符串、`revision` 为 0；修改需携带当前修订号。步骤可固定 `snippetRevision`，省略则在预览时解析最新版。预览后内容改变需重新确认。
2. 工作流最多 64 步，`needs` 引用同图步骤 ID。`concurrency` 为 1–8，实例最多 2 个运行同时调度、8 个步骤同时执行、16 个未结束运行。`timeout` 按秒（1–86400）。`retries` 为 0–5 次额外尝试，仅对能证明脚本未启动的临时资源错误指数退避；非零退出、超时和未知结果不重试。
3. 条件默认 `success()`（直接依赖全部成功）；`failure()` 需要至少一个直接依赖失败；`always()` 等待依赖结束但不要求成功。`params.key == "value"` 和 `!=` 要求直接依赖成功且满足字符串比较。取消或结果不明时停止派发，包含清理步骤。
4. 参数在 `Workflow.params` 中声明，运行时可覆盖已声明值。仅用非敏感字符串，名称为英文字母或下划线开头的环境变量名，不能仅大小写不同。键 `foo` 注入 `FLOW_PARAM_foo`，不拼接命令：Shell 用 `"$FLOW_PARAM_foo"`，Python 用 `os.environ['FLOW_PARAM_foo']`，PowerShell 用 `$env:FLOW_PARAM_foo`。不把凭据写进片段、参数、日志、文件名或产物；日志脱敏只作辅助。
5. 同一运行的步骤共享当前目录 `FLOW_WORK_DIR`，另有 `FLOW_RUN_ID`、`FLOW_STEP_ID`。只把完整的最终文件放入 `FLOW_ARTIFACT_DIR`。进程回收后归档至私有 `stateDir/archive/<runId>/`，`Run.artifacts` 返回相对 `name`、字节 `size` 和 `sha256`。最多 64 个普通文件、共 256 MiB；不接受链接、特殊文件或过深目录。工作区 `stateDir/runs/<runId>/` 不是归档。状态和脚本保存在实例目录，不写入插件包。
6. 关闭页面不取消任务。取消需确认，先停止派发，再回收 macOS 进程组或 Windows Job；不回滚已发生的副作用，不支持自行脱离进程组的后台服务。停用前查看未完成事项。重启核对检查点和可验证回执，不凭历史 PID 杀进程，不重放中断步骤；`unknown` 需人工核实后再决定是否重新运行。

## 宿主接口

标准输入输出为逐行 JSON RPC。`prepare` 使用 `generation` 和 `plugins[0].{instanceId,stateDir}`，返回 `state:prepared,lifecycleVersion:1`；`activate` 后等 `published` 才接管 SQLite 和执行锁；`retiring` 停止派发、回收后释放。两个交接动作均回 `{ok:true}`。只读 `describe` 声明以下动作：

- `snapshot({}) → Snapshot`（当前文档和最多 100 个近期运行，活动优先，受 256 KiB 限制）；`events({runId,after}) → {events,run}`，从 0 起按最后一个 `seq` 增量读取，时间为 Unix 毫秒。输出按行限量、轮转。
- `retireAction: 'retireSummary'`，`retireSummary({}) → {summary}`；无排队、执行、取消中或待核实事项时为空字符串。
- `saveSnippet(Snippet) → Snippet`、`saveWorkflow(Workflow) → Workflow` 直接返回新修订。
- `start({workflowId,revision,params}) → Run`、`cancel({runId}) → Run` 由宿主先发 `phase:preview` 得 `{summary,revision}`。用户确认后将该不透明字符串放入 `phase:execute` 调用的顶层 `revision`，业务参数原样保留；不能替代参数里的数字工作流修订。返回的是受理状态，通过 `events` 查看终态。
