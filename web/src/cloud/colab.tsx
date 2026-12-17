import { useState } from 'preact/hooks';
import { Icon } from '../icons';
import { Field } from '../ui';
import { active, dateLabel, labels, specLabel, type Machine, type Panel, type Spec } from './controller';

const tiers: Record<string, string> = {
  SUBSCRIPTION_TIER_FREE: '免费', SUBSCRIPTION_TIER_PRO: 'Pro', SUBSCRIPTION_TIER_PLUS: 'Pro+',
  SUBSCRIPTION_TIER_PRO_PLUS: 'Pro+', SUBSCRIPTION_TIER_UNSPECIFIED: '未指定'
};
const signature = (s: Spec) => JSON.stringify([s.variant, s.accelerator, s.shape]);
const tagTone = (status: string) => ['ready', 'available', 'connected', 'released'].includes(status) ? 'succeeded'
  : ['creating', 'pending', 'allocated', 'starting', 'releasing'].includes(status) ? 'running'
    : ['identityChanged', 'missing', 'failed'].includes(status) ? 'failed'
      : ['expired', 'unverified', 'manualRequired'].includes(status) ? 'pending' : '';
const machineHint = (row: Machine, expired: boolean) => {
  if (row.releasedAt || row.status === 'released') return '已通过实例查询和列表回查确认释放';
  if (row.releaseStatus === 'unverified') return '释放结果待核实；请对账或手动处理，不算已释放';
  if (row.releaseStatus === 'manualRequired') return '需要人工核实或手动处理';
  if (row.status === 'identityChanged') return '实例身份与创建回执不一致，已停止派发';
  if (row.status === 'missing') return '云端清单未找到自建实例，待核实';
  if (row.status === 'expired' || expired) return '本地时限已过，请核实或释放';
  if (row.status === 'creating' || row.status === 'pending') return '申请或分配仍在进行，尚未核实就绪';
  if (row.status === 'allocated') return '实例已分配，等待就绪核验';
  if (!row.owned && row.releaseStatus === 'borrowed') return '借用实例，只断开本次会话，不会释放';
  return '';
};

export function Account({ panel }: { panel: Panel }) {
  const { data, run } = panel;
  const { account, subscription, capabilities, desktop } = data;
  const complete = account?.scope === 'full';
  const granting = data.jobs.some(j => j.action === 'colabAuthorize' && active(j));
  const settingUp = data.jobs.some(j => j.action === 'colabSetup' && active(j));
  const oauthReady = capabilities.oauth;
  const missing = capabilities.missing;
  return <section class="sheet">
    <div class="row wrap">
      <h2><Icon name="cloud" size={21} />Google Colab</h2>
      <span class={`tag ${account ? 'succeeded' : ''}`}>{account ? complete ? '实例管理授权' : '只读授权' : '未连接账号'}</span>
    </div>
    <div class="cloud-metrics">
      <div><small>Colab 订阅</small><strong>{subscription ? tiers[subscription.tier] || subscription.tier : '待查询'}</strong></div>
      <div><small>可用规格</small><strong>{account && data.refreshedAt ? `${data.specs.filter(i => i.eligible).length} / ${data.specs.length}` : '—'}</strong></div>
      <div><small>CU 余额 / 费率</small><strong>{subscription?.cuBalance ?? '未知'} / {subscription?.cuRate ?? '未知'}</strong></div>
    </div>
    {account ? <div class="row wrap"><code title={account.id}>账号 · {account.id.slice(0, 12)}</code>
      <small>云端清单 · {dateLabel(data.refreshedAt)}</small></div> :
      <p>先配置桌面 OAuth 客户端并授权目标设备上的 Google 账号：只读可查询订阅与规格，连接、创建和释放实例需要完整 Colab 权限。</p>}
    {desktop.managed && !desktop.configured && <p class="hint" role="status">桌面客户端由目标环境变量管理；请核对 FLOW_COLAB_CLIENT_ID、系统安全库密钥与 Python 依赖后重新启用插件，插件内向导不会覆盖。</p>}
    {!desktop.managed && !desktop.configured && <div class="cloud-setup stack">
      <strong>1 · 配置 Google 桌面 OAuth 客户端</strong>
      <p class="hint">在 Google Cloud 项目启用 Colab API，创建类型为「桌面应用」的 OAuth 客户端并下载 JSON。点击后在目标设备打开 180 秒本机配置页导入；无需把文件内容粘贴到此处。</p>
      <div><button class="btn" disabled={desktop.pending || settingUp || missing.length > 0}
        onClick={() => run('colabSetup')}><Icon name="sliders" />{desktop.pending || settingUp ? '等待本机导入客户端 JSON…' : '在目标设备配置'}</button></div>
    </div>}
    {desktop.message && <small role="status">{desktop.message}</small>}
    <div class="inline wrap">
      {!account && <button class="btn primary" disabled={!oauthReady || granting} onClick={() => run('colabAuthorize', { scope: 'readonly' })}>
        <Icon name="link" />只读连接</button>}
      {account && <button class="btn primary" disabled={!oauthReady} onClick={() => run('colabRefresh')}><Icon name="refresh" />同步 Colab</button>}
      <button class="btn" disabled={!oauthReady || granting} onClick={() => run('colabAuthorize', { scope: 'full' })}>
        <Icon name="desktop" />{complete ? '重新授权' : '授权管理实例'}</button>
      {account && <button class="btn quiet danger" onClick={() => run('colabRevoke')}>撤销授权</button>}
    </div>
    {missing.length > 0 && <p class="hint">目标 Python 环境缺少 {missing.join('、')}；请安装 backend/adapters/requirements.txt 后重新启用插件。</p>}
    {missing.length === 0 && !oauthReady && !desktop.configured && <p class="hint">尚未配置桌面 OAuth 客户端，授权按钮暂不可用。授权只使用你自己的客户端，不读取 Gemini 登录态或其他账号凭据。</p>}
    <p class="hint">{granting ? '请在目标设备的系统浏览器完成授权。' : account ? '撤销不会释放已分配的实例。切换账号前，请先核实并处理原账号的资源。' : '订阅名称不能代替 Colab 授权，也不能用来推算 CU 余额。'}</p>
  </section>;
}

export function Offers({ panel }: { panel: Panel }) {
  const { data, run } = panel;
  const [spec, choose] = useState('');
  const [minutes, adjust] = useState('30');
  const [policy, setPolicy] = useState('whenIdle');
  const [agreed, agree] = useState(false);
  const selected = data.specs.find(item => item.eligible && signature(item.key) === spec);
  const canCreate = data.account?.scope === 'full' && data.capabilities.jupyter && !!selected
    && /^\d{1,4}$/.test(minutes) && +minutes > 0 && +minutes <= 1440;
  return <section class="sheet">
    <div class="row wrap"><h2><Icon name="plus" />申请新实例</h2><small>资格不保证实时库存</small></div>
    {data.specs.length ? <div class="cloud-offers">{data.specs.map(({ key, eligible }) => {
      const id = signature(key);
      return <button class="choice" key={id} disabled={!eligible} aria-pressed={spec === id} onClick={() => { choose(id); agree(false); }}>
        <div class="grow"><strong>{key.accelerator === 'NONE' ? 'CPU' : key.accelerator}</strong>
          <small>{key.shape === 'SHAPE_HIGHMEM' ? '高内存' : '标准内存'} · {eligible ? '可申请' : '无资格'}</small></div>
        {spec === id && <Icon name="check" />}
      </button>;
    })}</div> : <p class="hint">同步 Colab 后，选择账号有资格使用的 CPU、GPU 或 TPU 规格；优先复用已有实例。</p>}
    <div class="cloud-fields">
      <Field title="本地时限 · 1–1440 分钟"><input inputMode="numeric" value={minutes} onInput={e => { adjust(e.currentTarget.value); agree(false); }} /></Field>
      <Field title="回收策略"><select value={policy} onChange={e => { setPolicy(e.currentTarget.value); agree(false); }}>
        <option value="whenIdle">whenIdle · 结束/取消/断开/到期且空闲后尝试释放</option>
        <option value="manual">manual · 手动释放</option></select></Field>
    </div>
    <p class="hint">{policy === 'whenIdle'
      ? 'whenIdle：本次执行结束、取消、断开或到期后，尝试关闭独占空闲会话；仅当能核实无其他占用时才释放自建实例，离线或无法核实时需手动处理。'
      : 'manual：本地时限只停止派发，不会自动释放；实例可能继续计费，必须自行释放。'}</p>
    <label class="cloud-agree"><input type="checkbox" checked={agreed} disabled={!canCreate} onChange={e => agree(e.currentTarget.checked)} />
      <span>接受按实际用量扣费。本地时限不是 CU 硬上限，余额与费率未知；设备离线或实例占用可能导致继续计费。</span></label>
    <div class="row wrap"><button class="btn primary" disabled={!canCreate || !agreed} onClick={() => {
      if (!selected || !canCreate || !agreed) return;
      agree(false);
      void run('colabCreate', { spec: selected.key, maxMinutes: +minutes, releasePolicy: policy });
    }}><Icon name="plus" />预览申请</button>
      <small>{data.account?.scope !== 'full' ? '需实例管理权限' : !data.capabilities.jupyter ? '需安装 Jupyter 依赖' : selected ? specLabel(selected.key) : '优先复用已有实例'}</small></div>
  </section>;
}

function MachineRow({ row, panel }: { row: Machine; panel: Panel }) {
  const { data, run } = panel;
  const kernels = data.sessions.filter(s => s.runtimeId === row.runtimeId);
  const workingJob = data.jobs.find(j => active(j) && j.runtimeId === row.runtimeId);
  const expired = !!row.deadline && row.deadline <= data.serverTime;
  const ready = ['available', 'ready'].includes(row.status) && !expired;
  const owned = row.owned && !row.releasedAt && row.status !== 'released';
  const hint = machineHint(row, expired);
  const params = { runtimeId: row.runtimeId };
  return <div class="cloud-resource stack">
    <div class="row wrap"><strong>{specLabel(row.spec)}</strong><span class={`tag ${tagTone(row.status)}`}>{labels[row.status] || row.status}</span></div>
    <code>{row.runtimeId}</code>
    <small>{owned ? '本实例创建' : row.releaseStatus === 'borrowed' ? '借用 · 只断开本次会话' : '无释放权限'}
      {row.version && ` · ${row.version}`}{owned && row.releasePolicy && ` · ${row.releasePolicy === 'whenIdle' ? 'whenIdle 自动释放' : 'manual 手动释放'}`}</small>
    <small>{row.deadline ? `本地时限 ${dateLabel(row.deadline)}` : '无本地时限'}{row.verifiedAt ? ` · 核实于 ${dateLabel(row.verifiedAt)}` : ' · 尚未核实'}{row.releasedAt ? ` · 已释放 ${dateLabel(row.releasedAt)}` : ''}</small>
    {row.releaseStatus && <small>释放状态：{labels[row.releaseStatus] || row.releaseStatus}{row.status === 'expired' ? ' · 已到期' : ''}</small>}
    {hint && <small role="status">{hint}</small>}
    <div class="inline wrap"><button class="btn" disabled={!ready || !!workingJob || kernels.length > 0}
      onClick={() => run('jupyterConnect', params)}><Icon name="link" />连接内核</button>
      {owned && <button class="btn danger" disabled={!!workingJob || kernels.length > 0} onClick={() => run('colabRelease', params)}>停止并释放</button>}
      {workingJob ? <small>有任务进行中</small> : kernels.length > 0 && <small>请先断开内核会话再释放</small>}
    </div>
  </div>;
}

export function Machines({ panel }: { panel: Panel }) {
  const { data } = panel;
  return <section class="sheet">
    <div class="row wrap"><h2><Icon name="desktop" />运行时</h2><span class="tag">{data.runtimes.length}</span></div>
    {data.runtimes.map(row => <MachineRow key={row.runtimeId} row={row} panel={panel} />)}
    {!data.runtimes.length && <p class="hint">{data.account?.scope !== 'full' ? '需要管理权限才能查看已有实例。' : '未发现实例。先同步云端清单，避免重复申请。'}</p>}
    <p class="hint">刷新只读取云端清单；不会模拟活动、阻止平台回收或承诺永久在线。释放结果以查询和列表回查为准。</p>
  </section>;
}
