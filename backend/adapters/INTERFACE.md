# Flow Cloud 环境面板契约

`from adapters import Cloud`。`Cloud.describe_actions()` 是无副作用的静态方法，返回
`[{name, label, mode}]`。只在 **published** 后创建一个 `Cloud(state_dir: str)`，停止时
`close()`；返回表示写锁已释放，超时抛 `CloudError`（`CLOSE_TIMEOUT`），不能发送成功回执。
后端原样转发 `call(action: str, params: dict, phase: str, request_id: str,
revision: str = '') -> dict`，异常为带 `.code` 的 `ValueError`，`str(error)` 可展示。

面板只调用 `window.aih.call(action, params)`。只读动作直接读取；confirm 动作必须由宿主先
`preview` 得到 `{summary: string, revision: string}`，用户确认后才 `execute`，传相同参数和
原 revision，后端重新核对。不要从页面传 phase、confirmed、revision、URL、令牌或密钥。
除 `cloudStatus` 之外所有动作都是 **confirm**，执行返回 `{jobId: string, status: string}`；
按 jobId 轮询 `cloudStatus({})`，接单并非执行成功。`unknown` 不能作为失败盲重试。

| 动作 | params（字段均必填，拒绝额外字段） | 语义 |
| --- | --- | --- |
| `cloudStatus` | `{}` | 唯一 read；本地快照，不联网、不读取系统凭据 |
| `colabAuthorize` | `{}` | 使用 google-colab-cli 官方 OAuth 客户端在目标设备系统浏览器完成 Google PKCE 授权；新增账号或更新同账号并设为当前账号，其他账号保留 |
| `colabSelectAccount` | `{accountId: string}` | 切换当前操作账号；不合并或改投其他账号的实例与作业 |
| `colabRevoke` | `{}` | 撤销**当前账号**授权（有活动或待核实作业时拒绝）；其他账号保留；不等于释放实例 |
| `colabRefresh` | `{}` | 只读刷新当前账号的 CU 余额/费率、活动实例数、可用 GPU/TPU 规格资格和实例清单 |
| `colabCreate` | `{spec: Spec, maxMinutes: 1..1440 的整数, releasePolicy: 'manual' 或 'whenIdle', autoRenew: boolean, keepAlive: boolean}` | spec 取 eligible 的 specs[i].key；`autoRenew`/`keepAlive` 仅允许配合 `manual`；`autoRenew` 启用本地续期、工作区快照与回收后自动续租恢复；本地时限不是 CU 硬上限，资格不保证库存 |
| `colabRelease` | `{runtimeId: string}` | 仅有本插件创建回执（分配 endpoint + 规格 identity）、身份一致且无占用的实例；释放为 `unassign` 后按分配清单回查 |
| `jupyterConnect` | `{runtimeId: string}` | `local` 指自管；Colab 用当前已授权账号。新建隔离会话，不接管已有内核 |
| `jupyterReconnect` | `{sessionId: string}` | 原会话身份、独占内核、通道复核，不重放代码 |
| `jupyterExecute` | `{sessionId: string, code: string}` | 仅执行已确认代码，断线不重放 |
| `jupyterDisconnect` | `{sessionId: string}` | 仅断开本插件创建的会话，不释放借用实例 |
| `cloudCancel` | `{jobId: string}` | 请求取消目标作业；不表示远端已终止或资源已释放 |
| `cloudReconcile` | `{jobId: string}` | 对账已有作业，以原作业状态为准，不重复提交工作负载 |

`cloudStatus({})` 返回值（TypeScript 记法；时间均为 Unix 毫秒）：

```ts
type Spec = {variant: string; accelerator: string; shape: string};
type SpecInfo = {
  key: Spec; eligible: boolean;
  memory?: {ramGb: number; deviceGb: number | null};
  price?: {cuPerHour: number; estimated: boolean};
};
type Job = {
  jobId: string; action: string;
  status: 'queued' | 'running' | 'cancelling' | 'cancelled' | 'succeeded' | 'failed' | 'unknown';
  message: string; createdAt: number; updatedAt: number;
  runtimeId?: string; sessionId?: string; output?: string; deadline?: number; automatic?: boolean;
  artifacts?: {name: string; size: number; sha256: string; path: string}[];
};
type AuthInfo = {source: 'google-colab-cli'; client: string; message: string};
type Account = {id: string; scope: 'full'; email?: string};
type CloudStatus = {
  device: string; serverTime: number; refreshedAt: number | null;
  capabilities: {oauth: boolean; jupyter: boolean; local: boolean; missing: string[]};
  auth: AuthInfo;
  account: Account | null;
  accounts: Account[];
  subscription: null | {cuBalance: number | null; cuRate: number | null; assignmentsCount?: number | null};
  specs: SpecInfo[];
  runtimes: {runtimeId: string; spec: Spec; version: string; owned: boolean; status: string;
    createdAt?: number; deadline?: number; verifiedAt?: number; releasedAt?: number;
    releasePolicy?: 'manual' | 'whenIdle'; createJob?: string; releaseJob?: string;
    autoRenew?: boolean; keepAlive?: boolean; leaseMinutes?: number; renewedAt?: number;
    keepAliveAt?: number; keepAliveError?: string;
    snapshotAt?: number; snapshotBytes?: number; snapshotState?: 'saving' | 'saved' | 'failed';
    snapshotMessage?: string; restoreState?: 'pending' | 'restoring' | 'restored' | 'failed' | 'none';
    restoreMessage?: string; renewCount?: number; recoveredAt?: number;
    renewFrom?: string; replacedBy?: string;
    releaseStatus: 'manual' | 'armed' | 'releasing' | 'released' | 'borrowed' | 'unverified' | 'manualRequired'}[];
  sessions: {sessionId: string; runtimeId: string; kernelId: string; status: string; verifiedAt?: number}[];
  jobs: Job[];
};
```

倒计时用 `deadline - serverTime`，不是扣费保证。`whenIdle` 在创建时明确授权自动释放：
**本次执行结束、取消、断开或到期后**尝试核实本次独占空闲会话，关闭后再核实实例无其他占用并释放；
`whenIdle` 不允许同时启用 `autoRenew` 或 `keepAlive`。`manual` 必须手动操作。
`autoRenew: true` 会在本地期限剩余不足一半（至少提前 1 分钟）时自动把 `deadline` 延后一个 `leaseMinutes`（即创建时的 `maxMinutes`）周期并记录 `renewedAt`，实例不会因本地倒计时停止派发或被自动释放；使用该实例的 `jupyterConnect`/`jupyterExecute` 作业不再被本地期限截断。启用后创建时在隐藏内核记录基线 pip 清单；每次成功的 `jupyterExecute`/`jupyterDisconnect` 结算后标记快照待保存，由后台打包 `/content`（排除 `.flow-*`、`drive`、`sample_data`、检查点与 `__pycache__`）及 `~/.cache/huggingface|torch|modelscope` 到目标设备插件私有状态目录 `cloud/snapshots/<account>/<keepId>.tar.gz`，元数据保存完整 `pip freeze` 清单，`packages` 另记录相对基线新增项供概览。后台约每 60 秒通过 `assignments` 检查实例是否仍存在；若被平台回收（`status: 'missing'`，不置 `lost`），创建内部 `colabRenew` 作业按相同规格重新申请实例，成功后旧记录标为 `replaced`（`replacedBy`），移除旧内核会话，新记录继承 `leaseMinutes`/`keepId`/`keepAlive`，上传快照分片解压恢复文件，并用完整 pip 清单与新实例当前环境比较，安装缺失或版本不同的 `name==version` 包（避免基础镜像同版本包干扰），记录 `restoreState`/`restoreMessage`/`renewCount`/`recoveredAt`。快照失败或恢复失败会记录 `snapshotState`/`restoreState` 并在稍后重试；`colabRelease` 确认释放后删除该 `keepId` 的快照文件与保活内核。`colabRenew` 需要对账时同样走 `cloudReconcile`，不会因未知结果重复申请。
`keepAlive: true` 在无其他活动作业时约每 5 分钟通过已鉴权 `assignments` 连接实例，在一个路径为 `flow-keepalive.ipynb` 的独立隐藏内核上执行一次轻量 `pass` 心跳，并把最近成功时间/错误记入 `keepAliveAt`/`keepAliveError`；失败会缩短到约 1 分钟后重试。心跳只降低 Colab 空闲回收概率，不能绕过 Google 的平台回收、最长会话或配额限制。`autoRenew: false` 时实例被回收后 `status` 可变为 `missing` 并置 `lost`/`unverified`，不会自动重建或恢复。保活内核不影响用户会话，`colabRelease` 会在核实空闲前先删除这些隐藏内核。`released` 代表 GET 和列表均已回查。`unverified` / `manualRequired`
不等于已释放，需对账或手动处理。自管 Jupyter 按钮看 `capabilities.local`。`job.output` 仅为当前
进程最近 16 次有输出作业的脱敏纯文本节选（最多 2048 字符加省略号），不持久化；不得作为 HTML 渲染。
`cloudReconcile` 沿用原 jobId。显示 `account.email`（若 OAuth 身份声明提供）或匿名 `account.id`，
`cuBalance` / `cuRate` / `assignmentsCount` 来自后端 `/tun/m/ccu-info`，为 null 时显示“未知”，**不能用订阅推算余额**。
`specs[].memory`（系统内存/GPU 显存）与 `specs[].price.cuPerHour`（CU/小时参考估算，`estimated: true`）来自插件内置的 Colab 常见配置与社区实测参考表，仅供选择规格时参考；Google 未公布固定的 Pro/Pro+ CU 费率表，实际消耗以 Colab 资源面板及运行中 `ccu-info` 的 `consumptionRateHourly` 为准。`artifacts[].path` 是相对
插件私有 state_dir 的归档路径，不是下载 URL。UI 不处理凭据、连接地址、代理或 iframe 登录。
云端不可用时仍可使用基础插件。可选依赖见 `requirements.txt`，由目标端安装。

**时限与复用的边界：** 自动续期延长插件本地租约并在实例被回收时自动重建、从本机私有快照恢复工作区与 pip 环境；保活只做周期性轻量执行。两者都会让实例继续消耗 CU，直到手动释放。同一实例存活期间，断开会话只会删除该会话内核并丢弃内核内变量，不会释放实例，运行环境、文件系统与已下载模型在后续新建/重连会话中仍可复用。快照保存在目标设备磁盘（占用本机空间；大模型传输和打包耗时更长），只包含 `/content`、常见模型缓存与 pip 冻结清单（恢复时按差异安装缺失/版本不同的包）；**内存中正在运行的进程、变量、未落盘结果不会恢复**，重建后需重新连接内核；Google 仍可能基于资源策略、最长会话时限或配额回收实例，续期/保活不能绕过这些限制。

**OAuth 与 Colab 权益：** 插件复用 `google-colab-cli`（Apache-2.0）内置的公开 OAuth 客户端配置，
并请求与其相同的公开 scope（`openid`、`userinfo.profile`、`userinfo.email`、
`cloud-platform`、`colaboratory`、`drive.file`），因此**不需要 Google Cloud 项目、启用 API、自建 OAuth
客户端或 gcloud**。授权在目标设备打开系统浏览器，回调仅绑定 `127.0.0.1` 随机端口（180 秒、一次性
state、PKCE S256、nonce；Host 仅允许 `localhost:<port>` / `127.0.0.1:<port>`），ID token 校验
audience 与 nonce 后才把刷新令牌保存到系统安全库服务 `aih-plugin-flow`、条目
`refresh:<namespace>:<accountId>:<grant>`；访问令牌仅保存在当前进程内存。

**Colab 会话后端（与 google-colab-cli 默认路径一致）：** `https://colab.research.google.com/tun/m`：
`GET ccu-info` 返回 `currentBalance`、`consumptionRateHourly`、`assignmentsCount`、`eligibleGpus`、
`eligibleTpus`；`GET assignments` 返回分配清单（`endpoint`、`accelerator`、`variant`、
`machineShape`、`runtimeProxyInfo`）；`GET assign?nbh=&variant=&accelerator=[&shape=hm]` 返回既有
分配或待确认 XSRF token，`POST assign` 带 `X-Goog-Colab-Token` 和相同参数完成分配；分配请求可能在 Colab
侧排队较久。`colabCreate`/`colabRenew` 在读取超时、连接中断或 502/503/504 时保持作业运行，按指数退避
（默认 10s 起、封顶 60s）自动用同一 `nbh` 重新 GET 核实：若已分配直接采用，否则用刷新后的 token 继续
POST；不会创建第二个实例，进度消息显示已等待时间。只有 400/401/403/412/429 等明确拒绝、用户取消、
超过申请等待时限或显式设置 `COLAB_CLI_ASSIGN_RETRIES` 达到上限时才结束重试。释放为
`GET unassign/<endpoint>` 取 XSRF 后 `POST unassign/<endpoint>`。响应可带 XSSI 前缀 `)]}'`。
运行时的 `runtimeId` 即分配 `endpoint`；身份校验用 `digest([endpoint, spec])`。运行时代理连接
使用 `runtimeProxyInfo.url` 与 `X-Colab-Runtime-Proxy-Token`（短时 token 由 `assignments` 重新获取，
Kernel 通道同时携带 `token`/`colab-runtime-proxy-token` 参数与 `X-Colab-Client-Agent: colab-cli`）。
未使用 `colaboratory.googleapis.com` Public REST API：该服务需要额外启用/配额项目，官方 CLI 的
公开客户端调用会返回 HTTP 403 `SERVICE_DISABLED`（已实测），而上述会话后端接口对同一授权可用。
插件不读取 Gemini 登录态、AIH 账号凭据或浏览器 cookie。

**多账号模型：** 官方 OAuth 客户端可授权多个 Google 账号。`accounts` 保存全部授权账号，
`activeAccount` 指定当前操作账号；`account` 为当前账号投影，`subscription`、`specs`、`refreshedAt`
和 `runtimes` 按账号独立存储（`subscription:<id>`、`specs:<id>`、`refreshedAt:<id>`、
`runtimes:<id>`）。授权新账号（或同一账号重新授权）会设为当前账号，不影响其他账号；
`colabRevoke` 只撤销当前账号，若仍有活动或待核实作业会拒绝；其他账号保留。旧版单账号状态在启动时
迁移为 `accounts` 和按账号刷新数据；绑定到旧自建 OAuth 客户端的账号会在启动时清理。

`FLOW_JUPYTER_PORT` 仅指 127.0.0.1 端口；自管 Jupyter token 在同一安全库
`jupyter:http://127.0.0.1:<port>`。匿名模式不写入清单、不随执行环境传递，不得为测试关闭认证。
`permissions.network` 只声明固定 HTTPS 来源；Colab Jupyter 的动态地址来自已鉴权 API 返回，
权限声明不是 OS 沙箱。
