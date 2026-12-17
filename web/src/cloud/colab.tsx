import { useState } from 'preact/hooks';
import { Icon } from '../icons';
import { Field } from '../ui';
import { active, dateLabel, labels, specLabel, type Machine, type Panel, type Spec, type SpecInfo } from './controller';

const fmt = (n?: number | null) => n == null ? '未知' : Number(n).toFixed(2);
const signature = (s: Spec) => JSON.stringify([s.variant, s.accelerator, s.shape]);
const specTitle = (s: Spec) => {
  const accel = s.accelerator === 'NONE' ? 'CPU' : s.accelerator === 'V5E1' ? 'TPU v5e1' : s.accelerator === 'V6E1' ? 'TPU v6e1' : s.accelerator;
  return s.shape === 'SHAPE_HIGHMEM' ? `${accel} · 高内存` : accel;
};
const memoryLabel = (item: SpecInfo) => {
  if (!item.memory) return '';
  const parts = [`${item.memory.ramGb} GB 内存`];
  if (item.key.variant === 'VARIANT_GPU' && item.memory.deviceGb) parts.push(`${item.memory.deviceGb} GB 显存`);
  return parts.join(' · ');
};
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
  const { account, accounts, subscription, capabilities, auth } = data;
  const granting = data.jobs.some(j => j.action === 'colabAuthorize' && active(j));
  const switching = data.jobs.some(j => j.action === 'colabSelectAccount' && active(j));
  const oauthReady = capabilities.oauth;
  const missing = capabilities.missing;
  const label = (item: { id: string; email?: string }) => item.email || item.id.slice(0, 12);
  return <section class="sheet">
    <div class="row wrap">
      <h2><Icon name="cloud" size={21} />Google Colab</h2>
      <span class={`tag ${account ? 'succeeded' : ''}`}>{account ? `${accounts.length} 个授权账号` : '未连接账号'}</span>
    </div>
    <div class="cloud-metrics">
      <div><small>活动实例</small><strong>{subscription?.assignmentsCount ?? '—'}</strong></div>
      <div><small>可用规格</small><strong>{account && data.refreshedAt ? `${data.specs.filter(i => i.eligible).length} / ${data.specs.length}` : '—'}</strong></div>
      <div><small>CU 余额 / 每小时费率</small><strong>{subscription ? `${fmt(subscription.cuBalance)} / ${fmt(subscription.cuRate)}` : '待同步'}</strong></div>
    </div>
    {accounts.length > 0 && <div class="cloud-accounts stack" role="list" aria-label="已授权 Colab 账号">
      {accounts.map(item => {
        const current = account?.id === item.id;
        return <div class="row wrap" role="listitem" key={item.id}>
          <div class="inline wrap"><code title={item.email || item.id}>{label(item)}</code>
            <span class="tag succeeded">Colab 已授权</span>
            {current && <span class="tag running">当前账号</span>}</div>
          {!current && <button class="btn quiet" disabled={switching} onClick={() => run('colabSelectAccount', { accountId: item.id })}>
            {switching ? '切换中…' : '切换到此账号'}</button>}
        </div>;
      })}
    </div>}
    {account ? <small>当前账号云端清单 · {dateLabel(data.refreshedAt)}</small> :
      <p>使用 google-colab-cli 内置的官方 OAuth 客户端与同一 Colab 会话后端接口授权账号；无需 Google Cloud 项目、启用 API 或自建 OAuth 客户端。订阅附带的 Colab 权益（CPU/GPU/TPU、高内存等）由被授权的 Google 账号决定。</p>}
    <small role="status">{auth.message}</small>
    <div class="inline wrap">
      {!account && <button class="btn primary" disabled={!oauthReady || granting} onClick={() => run('colabAuthorize')}>
        <Icon name="link" />{granting ? '等待浏览器授权…' : '授权 Google 账号'}</button>}
      {account && <button class="btn primary" disabled={!oauthReady} onClick={() => run('colabRefresh')}><Icon name="refresh" />同步 Colab</button>}
      {account && <button class="btn" disabled={!oauthReady || granting} onClick={() => run('colabAuthorize')}>
        <Icon name="link" />添加或重新授权账号</button>}
      {account && <button class="btn quiet danger" disabled={switching} onClick={() => run('colabRevoke')}>撤销当前账号授权</button>}
    </div>
    {missing.length > 0 && <p class="hint">目标 Python 环境缺少 {missing.join('、')}；请安装 backend/adapters/requirements.txt 后重新启用插件。</p>}
    {missing.length === 0 && !oauthReady && <p class="hint">缺少 OAuth 或系统安全库依赖，授权按钮暂不可用。</p>}
    <p class="hint">{granting ? '请在目标设备的系统浏览器中选择要授权的 Google 账号并完成授权。' : accounts.length > 1 ? '切换只改变当前操作与展示的账号，其他账号的授权、资源和作业记录保持独立；撤销只影响当前账号。' : account ? '撤销不会释放已分配的实例。当前账号的资源与作业独立记录。' : '授权使用 google-colab-cli 官方客户端与系统浏览器 PKCE，不读取 Gemini 登录态、AIH 账号或其他浏览器凭据。'}</p>
  </section>;
}

export function Offers({ panel }: { panel: Panel }) {
  const { data, run } = panel;
  const [spec, choose] = useState('');
  const [minutes, adjust] = useState('30');
  const [policy, setPolicy] = useState('whenIdle');
  const [agreed, agree] = useState(false);
  const selected = data.specs.find(item => item.eligible && signature(item.key) === spec);
  const canCreate = data.account && data.capabilities.jupyter && !!selected
    && /^\d{1,4}$/.test(minutes) && +minutes > 0 && +minutes <= 1440;
  return <section class="sheet">
    <div class="row wrap"><h2><Icon name="plus" />申请新实例</h2><small>资格来自当前账号 Colab 订阅 · 不保证库存</small></div>
    {data.specs.length ? <div class="cloud-offers">{data.specs.map(item => {
      const { key, eligible } = item;
      const id = signature(key);
      const mem = memoryLabel(item);
      return <button class="choice cloud-offer" key={id} disabled={!eligible} aria-pressed={spec === id} onClick={() => { choose(id); agree(false); }}>
        <div class="grow"><strong>{specTitle(key)}</strong>
          <small>{mem}{mem ? ' · ' : ''}{eligible ? '可申请' : '订阅无资格'}</small>
          {item.price && <small>参考约 {item.price.cuPerHour.toFixed(2)} CU/小时</small>}</div>
        {spec === id && <Icon name="check" />}
      </button>;
    })}</div> : <p class="hint">同步 Colab 后查看当前账号的订阅授予的 CPU、GPU 或 TPU 规格资格；优先复用已有实例。</p>}
    {data.specs.length > 0 && <p class="hint">内存为 Colab 常见配置参考值；单价为社区实测参考 CU/小时估算，官方不公布固定费率，实际消耗以 Colab 资源面板和运行中账户速率为准。</p>}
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
      <span>接受按实际用量扣费。表中单价为参考估算、非官方固定费率；本地时限不是 CU 硬上限，余额与费率以「同步 Colab」结果为准；设备离线或实例占用可能导致继续计费。</span></label>
    <div class="row wrap"><button class="btn primary" disabled={!canCreate || !agreed} onClick={() => {
      if (!selected || !canCreate || !agreed) return;
      agree(false);
      void run('colabCreate', { spec: selected.key, maxMinutes: +minutes, releasePolicy: policy });
    }}><Icon name="plus" />预览申请</button>
      <small>{!data.account ? '需先授权 Google 账号' : !data.capabilities.jupyter ? '需安装 Jupyter 依赖' : selected ? `${specTitle(selected.key)} · ${memoryLabel(selected)}${selected.price ? ` · 参考约 ${selected.price.cuPerHour.toFixed(2)} CU/小时` : ''}` : '优先复用已有实例'}</small></div>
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
    {!data.runtimes.length && <p class="hint">{!data.account ? '请先授权 Google 账号。' : '未发现实例。先同步云端清单，避免重复申请。'}</p>}
    <p class="hint">刷新只读取 Colab API 清单；不会模拟活动、阻止平台回收或承诺永久在线。释放结果以查询和列表回查为准。</p>
  </section>;
}
