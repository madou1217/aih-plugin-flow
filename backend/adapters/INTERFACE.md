# Flow Cloud 环境面板契约

`from adapters import Cloud`。`Cloud.describe_actions()` 是无副作用的静态方法，返回
`[{name, label, mode}]`。只在 **published** 后创建一个 `Cloud(state_dir: str)`，停止时
`close()`；返回表示写锁已释放，超时抛 `CloudError`（`CLOSE_TIMEOUT`），不能发送成功回执。
桌面向导在目标机配置安全库和环境后调用 `cloud.configure_desktop(client_id: str) -> None`，
只更新内存配置，不授权。客户端已配置时不覆盖；这是后端接口，不是页面动作。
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
| `colabSetup` | `{}` | 目标设备 127.0.0.1 短时配置向导（180 秒、一次性 state/nonce），由用户选择 Google 桌面应用 OAuth 客户端 JSON；只保存 client_id 与系统安全库中的 client_secret，不授权、不联网、不申请实例 |
| `colabAuthorize` | `{scope: 'readonly' 或 'full'}` | 目标设备系统浏览器 PKCE；新增账号或更新同账号并设为当前账号，其他账号保留；同账号不能从完整降为只读 |
| `colabSelectAccount` | `{accountId: string}` | 切换当前操作账号；不合并或改投其他账号的实例与作业 |
| `colabRevoke` | `{}` | 撤销**当前账号**授权（有活动或待核实作业时拒绝）；其他账号保留；不等于释放实例 |
| `colabRefresh` | `{}` | 只读刷新订阅、规格；full 另刷新实例列表 |
| `colabCreate` | `{spec: Spec, maxMinutes: 1..1440 的整数, releasePolicy: 'manual' 或 'whenIdle'}` | spec 取 eligible 的 specs[i].key；本地时限不是 CU 硬上限，资格不保证库存 |
| `colabRelease` | `{runtimeId: string}` | 仅有本插件创建回执、身份一致且无占用的实例 |
| `jupyterConnect` | `{runtimeId: string}` | `local` 指自管；Colab 需 full。新建隔离会话，不接管已有内核 |
| `jupyterReconnect` | `{sessionId: string}` | 原会话身份、独占内核、通道复核，不重放代码 |
| `jupyterExecute` | `{sessionId: string, code: string}` | 仅执行已确认代码，断线不重放 |
| `jupyterDisconnect` | `{sessionId: string}` | 仅断开本插件创建的会话，不释放借用实例 |
| `cloudCancel` | `{jobId: string}` | 请求取消目标作业；不表示远端已终止或资源已释放 |
| `cloudReconcile` | `{jobId: string}` | 对账已有作业，以原作业状态为准，不重复提交工作负载 |

`cloudStatus({})` 返回值（TypeScript 记法；时间均为 Unix 毫秒）：

```ts
type Spec = {variant: string; accelerator: string; shape: string};
type Job = {
  jobId: string; action: string;
  status: 'queued' | 'running' | 'cancelling' | 'cancelled' | 'succeeded' | 'failed' | 'unknown';
  message: string; createdAt: number; updatedAt: number;
  runtimeId?: string; sessionId?: string; output?: string; deadline?: number; automatic?: boolean;
  artifacts?: {name: string; size: number; sha256: string; path: string}[];
};
type Desktop = {configured: boolean; pending: boolean; message: string; managed: boolean};
type Account = {id: string; scope: 'readonly' | 'full'};
type CloudStatus = {
  device: string; serverTime: number; refreshedAt: number | null;
  capabilities: {oauth: boolean; jupyter: boolean; local: boolean; missing: string[]};
  desktop: Desktop;
  account: Account | null;
  accounts: Account[];
  subscription: null | {tier: string; cuBalance: null; cuRate: null};
  specs: {key: Spec; eligible: boolean}[];
  runtimes: {runtimeId: string; spec: Spec; version: string; owned: boolean; status: string;
    createdAt?: number; deadline?: number; verifiedAt?: number; releasedAt?: number;
    releasePolicy?: 'manual' | 'whenIdle'; createJob?: string; releaseJob?: string;
    releaseStatus: 'manual' | 'armed' | 'releasing' | 'released' | 'borrowed' | 'unverified' | 'manualRequired'}[];
  sessions: {sessionId: string; runtimeId: string; kernelId: string; status: string; verifiedAt?: number}[];
  jobs: Job[];
};
```

倒计时用 `deadline - serverTime`，不是扣费保证。`whenIdle` 在创建时明确授权自动释放：
**本次执行结束、取消、断开或到期后**尝试核实本次独占空闲会话，关闭后再核实实例无其他占用并释放。
`manual` 必须手动操作。`released` 代表 GET 和列表均已回查。`unverified` / `manualRequired`
不等于已释放，需对账或手动处理。自管 Jupyter 按钮看 `capabilities.local`。`job.output` 仅为当前
进程最近 16 次有输出作业的脱敏纯文本节选（最多 2048 字符加省略号），不持久化；不得作为 HTML 渲染。
`cloudReconcile` 沿用原 jobId。显示 `account.id` 为匿名标识，`cuBalance` / `cuRate` 为 null 时
显示“未知”，**不能用订阅推算余额**。`artifacts[].path` 是相对插件私有 state_dir 的归档路径，
不是下载 URL。UI 不处理凭据、连接地址、代理或 iframe 登录。云端不可用时仍可使用基础插件。
可选依赖见 `requirements.txt`，由目标端安装。

**多账号模型：** 一个桌面 OAuth 客户端可授权多个 Google 账号。`accounts` 保存全部授权账号，
`activeAccount` 指定当前操作账号；`account` 为当前账号投影，`subscription`、`specs`、`refreshedAt`
和 `runtimes` 按账号独立存储（`subscription:<id>`、`specs:<id>`、`refreshedAt:<id>`、
`runtimes:<id>`），刷新令牌按账号保存在系统安全库
`refresh:<namespace>:<accountId>:<grant>`。授权新账号（或同一账号重新授权）会设为当前账号，不影响
其他账号；同一账号从 `full` 授权改为 `readonly` 会被拒绝，必须先撤销。`colabRevoke` 只撤销当前账号，
若仍有活动或待核实作业会拒绝；其他账号保留。旧版单账号状态在启动时迁移为 `accounts` 和按账号刷新
数据。

桌面向导只使用 `desktop.py`：页面只绑定 `127.0.0.1` 随机端口，校验 Host、Origin、请求方法、
Content-Type、Content-Length、一次性 state、页面 nonce 与 32 KiB 上限，响应统一 CSP
`default-src 'none'` 加同源脚本/样式、`no-store`、不分页不写日志。只接受 Google Cloud 下载的
`installed` 客户端 JSON（client_id 格式、client_secret、官方 auth_uri/token_uri、redirect_uris），
不信任输入里的认证地址。客户端 secret 仅存系统安全库服务 `aih-plugin-flow`、条目
`desktop:<clientId>`；同一 key 已有不同 secret 时拒绝覆盖。插件私有状态只持久化
`desktopClient`（非敏感 client_id）；启动时若环境未显式管理则加载它。目标端环境变量
`FLOW_COLAB_DESKTOP=1`、`FLOW_COLAB_CLIENT_ID` 由环境显式提供时视为 `managed`，向导拒绝覆盖。
`FLOW_JUPYTER_PORT` 仅指 127.0.0.1 端口；自管 Jupyter token 在同一安全库
`jupyter:http://127.0.0.1:<port>`。匿名模式不写入清单、不随执行环境传递，不得为测试关闭认证。
`permissions.network` 只声明固定 HTTPS 来源；Colab Jupyter 的动态地址来自已鉴权 API 返回，
权限声明不是 OS 沙箱。