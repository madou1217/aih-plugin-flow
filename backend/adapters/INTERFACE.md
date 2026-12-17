# Flow Cloud 环境面板契约

`from adapters import Cloud`。`Cloud.describe_actions()` 是无副作用的静态方法，返回
`[{name, label, mode}]`。只在 **published** 后创建一个 `Cloud(state_dir: str)`，停止时
`close()`。后端原样转发 `call(action: str, params: dict, phase: str, request_id: str,
revision: str = '') -> dict`，异常为带 `.code` 的 `ValueError`，`str(error)` 可展示。

面板只调用 `window.aih.call(action, params)`。只读动作直接读取；confirm 动作必须由宿主先
`preview` 得到 `{summary: string, revision: string}`，用户确认后才 `execute`，传相同参数和
原 revision，后端重新核对。不要从页面传 phase、confirmed、revision、URL、令牌或密钥。
除 `cloudStatus` 之外所有动作都是 **confirm**，执行返回 `{jobId: string, status: string}`；
按 jobId 轮询 `cloudStatus({})`，接单并非执行成功。`unknown` 不能作为失败盲重试。

| 动作 | params（字段均必填，拒绝额外字段） | 语义 |
| --- | --- | --- |
| `cloudStatus` | `{}` | 唯一 read；本地快照，不联网、不读取系统凭据 |
| `colabAuthorize` | `{scope: 'readonly' 或 'full'}` | 目标设备系统浏览器 PKCE；更换账号须先撤销 |
| `colabRevoke` | `{}` | 撤销当前授权，不等于释放实例 |
| `colabRefresh` | `{}` | 只读刷新订阅、规格；full 另刷新实例列表 |
| `colabCreate` | `{spec: Spec, maxMinutes: 1..1440 的整数, releasePolicy: 'manual' 或 'whenIdle'}` | spec 取 eligible 的 specs[i].key；本地时限不是 CU 硬上限，资格不保证库存 |
| `colabRelease` | `{runtimeId: string}` | 仅有本插件创建回执、身份一致且无占用的实例 |
| `jupyterConnect` | `{runtimeId: string}` | `local` 指自管；Colab 需 full。新建隔离会话，不接管已有内核 |
| `jupyterExecute` | `{sessionId: string, code: string}` | 仅执行已确认代码，断线不重放 |
| `jupyterDisconnect` | `{sessionId: string}` | 仅断开本插件创建的会话，不释放借用实例 |
| `comfyProbe` | `{}` | 自管回环服务，探测设备、版本和本地归档空间 |
| `comfySubmit` | `{workflow: object}` | 自管 ComfyUI API 格式节点映射，不包 prompt，不接收 UI graph、脚本或凭据 |
| `cloudCancel` | `{jobId: string}` | 请求取消目标作业；不表示远端已终止或资源已释放 |
| `cloudReconcile` | `{jobId: string}` | 对账已有作业，以原作业状态为准，不重复提交工作负载 |

`cloudStatus({})` 返回值（TypeScript 记法；时间均为 Unix 毫秒）：

```ts
type Spec = {variant: string; accelerator: string; shape: string};
type Job = {
  jobId: string; action: string;
  status: 'queued' | 'running' | 'cancelling' | 'cancelled' | 'succeeded' | 'failed' | 'unknown';
  message: string; createdAt: number; updatedAt: number;
  runtimeId?: string; sessionId?: string; promptId?: string;
  artifacts?: {name: string; size: number; sha256: string; path: string}[];
};
type CloudStatus = {
  device: string;
  capabilities: {oauth: boolean; jupyter: boolean; comfy: boolean; missing: string[]};
  account: null | {id: string; scope: 'readonly' | 'full'};
  subscription: null | {tier: string; cuBalance: null; cuRate: null};
  specs: {key: Spec; eligible: boolean}[];
  runtimes: {runtimeId: string; spec: Spec; version: string; owned: boolean; status: string}[];
  sessions: {sessionId: string; runtimeId: string; kernelId: string; status: string}[];
  jobs: Job[];
  comfy: null | {version: string; devices: {name: string; type: string; vramTotal: number; vramFree: number}[]; freeBytes: number};
};
```

显示 `account.id` 为匿名标识，`cuBalance` / `cuRate` 为 null 时显示“未知”，**不能用订阅推算余额**。
`artifacts[].path` 是相对插件私有 state_dir 的归档路径，不是下载 URL。UI 不处理凭据、连接地址、
代理或 iframe 登录。云端不可用时仍可使用基础插件。可选依赖见 `requirements.txt`，由目标端安装。
目标端配置 `FLOW_COLAB_DESKTOP=1`、`FLOW_COLAB_CLIENT_ID`，桌面客户端 secret 存系统安全库
服务 `aih-plugin-flow`、条目 `desktop:<clientId>`。`FLOW_JUPYTER_PORT`、`FLOW_COMFY_PORT`
仅指 127.0.0.1 端口；自管 Jupyter token 在同一安全库 `jupyter:http://127.0.0.1:<port>`，
只有隔离无凭据环境显式 `FLOW_JUPYTER_ANONYMOUS=1`。不向前端暴露这些配置。
