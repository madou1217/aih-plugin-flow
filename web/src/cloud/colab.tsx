import { useState } from 'preact/hooks';
import { Icon } from '../icons';
import { Field } from '../ui';
import { active, dateLabel, labels, specLabel, type Machine, type Panel, type Spec, type SpecInfo } from './controller';

const fmt = (n?: number | null) => n == null ? '未知' : Number(n).toFixed(2);
const fmtBytes = (n?: number | null) => {
  if (n == null || !Number.isFinite(n)) return '—';
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  if (n < 1024 * 1024 * 1024) return `${(n / 1024 / 1024).toFixed(1)} MB`;
  return `${(n / 1024 / 1024 / 1024).toFixed(2)} GB`;
};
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
  if (row.autoRenew && row.status === 'replaced') return '原实例已被自动续租替换，工作区快照已用于恢复新实例';
  if (row.autoRenew && row.status === 'missing') return '实例已被平台回收，正在或等待自动续租重建并恢复工作区快照';
  if (row.autoRenew && (row.restoreState === 'restoring' || row.restoreState === 'pending')) return '已自动续租新实例，正在恢复工作区快照';
  if (row.autoRenew && row.restoreState === 'failed') return `快照恢复未完成：${row.restoreMessage || '请检查快照或手动处理'}`;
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
  const [policy, setPolicy] = useState('manual');
  const [autoRenew, setAutoRenew] = useState(true);
  const [keepAlive, setKeepAlive] = useState(true);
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
        <option value="manual">manual · 手动释放（可反复复用，保活/续期需此策略）</option>
        <option value="whenIdle">whenIdle · 结束/取消/断开/到期且空闲后尝试释放</option></select></Field>
    </div>
    <div class="cloud-toggles">
      <label class="cloud-agree"><input type="checkbox" checked={policy === 'manual' && autoRenew} disabled={policy !== 'manual'}
        onChange={e => { setAutoRenew(e.currentTarget.checked); agree(false); }} />
        <span>自动续期与工作区快照 · 到期前按 {minutes || 'N'} 分钟周期自动延长本地时限；执行/断开后保存 /content 文件与已装 pip 包，实例被平台回收时按同规格自动重建并恢复（内存中进程/变量不保留）</span></label>
      <label class="cloud-agree"><input type="checkbox" checked={policy === 'manual' && keepAlive} disabled={policy !== 'manual'}
        onChange={e => { setKeepAlive(e.currentTarget.checked); agree(false); }} />
        <span>保活心跳 · 约每 5 分钟在独立保活内核执行一次轻量心跳，降低 Colab 空闲回收概率</span></label>
      <small class="hint">{policy === 'whenIdle'
        ? 'whenIdle 会在本次执行结束、取消、断开或到期后尝试关闭空闲会话并释放自建实例；如需反复复用同一实例，请选择 manual 并启用续期/保活。'
        : '自动续期/保活期间实例会持续消耗 CU 直到手动释放；工作区快照保存在目标设备插件私有状态目录，释放实例时删除；续期/保活不能绕过 Google 的平台回收、最长会话限制或配额。'}
        {selected && selected.key.accelerator !== 'NONE' && ' GPU/TPU 分配可能排队较久；提交后会自动核实并持续等待分配，无需手动对账。'}</small>
    </div>
    <label class="cloud-agree"><input type="checkbox" checked={agreed} disabled={!canCreate} onChange={e => agree(e.currentTarget.checked)} />
      <span>接受按实际用量扣费。表中单价为参考估算、非官方固定费率；本地时限不是 CU 硬上限，余额与费率以「同步 Colab」结果为准；启用续期/保活时实例持续计费直至手动释放。</span></label>
    <div class="row wrap"><button class="btn primary" disabled={!canCreate || !agreed} onClick={() => {
      if (!selected || !canCreate || !agreed) return;
      agree(false);
      const manual = policy === 'manual';
      void run('colabCreate', { spec: selected.key, maxMinutes: +minutes, releasePolicy: policy,
        autoRenew: manual && autoRenew, keepAlive: manual && keepAlive });
    }}><Icon name="plus" />预览申请</button>
      <small>{!data.account ? '需先授权 Google 账号' : !data.capabilities.jupyter ? '需安装 Jupyter 依赖' : selected ? `${specTitle(selected.key)} · ${memoryLabel(selected)}${selected.price ? ` · 参考约 ${selected.price.cuPerHour.toFixed(2)} CU/小时` : ''}` : '优先复用已有实例'}</small></div>
  </section>;
}

function MachineRow({ row, panel }: { row: Machine; panel: Panel }) {
  const { data, run } = panel;
  const kernels = data.sessions.filter(s => s.runtimeId === row.runtimeId);
  const workingJob = data.jobs.find(j => active(j) && j.runtimeId === row.runtimeId);
  const expired = !row.autoRenew && !!row.deadline && row.deadline <= data.serverTime;
  const ready = (['available', 'ready'].includes(row.status) || (row.autoRenew && row.status === 'expired')) && !expired;
  const owned = row.owned && !row.releasedAt && row.status !== 'released';
  const hint = machineHint(row, expired);
  const params = { runtimeId: row.runtimeId };
  return <div class="cloud-resource stack">
    <div class="row wrap"><strong>{specLabel(row.spec)}</strong>
      {owned && row.autoRenew && <span class="tag running">自动续期</span>}
      {owned && row.keepAlive && <span class="tag">保活</span>}
      <span class={`tag ${tagTone(row.status)}`}>{labels[row.status] || row.status}</span></div>
    <code>{row.runtimeId}</code>
    <small>{owned ? '本实例创建' : row.releaseStatus === 'borrowed' ? '借用 · 只断开本次会话' : '无释放权限'}
      {row.version && ` · ${row.version}`}{owned && row.releasePolicy && ` · ${row.releasePolicy === 'whenIdle' ? 'whenIdle 自动释放' : 'manual 手动释放'}`}</small>
    <small>{row.deadline ? `${row.autoRenew ? '自动续期有效至' : '本地时限'} ${dateLabel(row.deadline)}` : '无本地时限'}{row.verifiedAt ? ` · 核实于 ${dateLabel(row.verifiedAt)}` : ' · 尚未核实'}{row.releasedAt ? ` · 已释放 ${dateLabel(row.releasedAt)}` : ''}</small>
    {owned && row.autoRenew && <small>自动续期 · 每 {row.leaseMinutes || '—'} 分钟延长本地时限{row.renewedAt ? ` · 最近续期 ${dateLabel(row.renewedAt)}` : ''}</small>}
    {owned && row.autoRenew && <small>工作区快照 · {row.snapshotState === 'saving'
      ? (row.snapshotMessage || '正在保存')
      : row.snapshotState === 'failed'
        ? `保存失败：${row.snapshotMessage || '请稍后重试'}`
        : row.snapshotAt ? `${dateLabel(row.snapshotAt)} · ${fmtBytes(row.snapshotBytes)}` : '等待首次保存（执行或断开后触发）'}</small>}
    {owned && row.autoRenew && row.restoreState && row.restoreState !== 'none' && <small>
      {row.restoreState === 'restored'
        ? `已恢复快照${row.restoreMessage ? ` · ${row.restoreMessage}` : ''}`
        : row.restoreState === 'restoring' || row.restoreState === 'pending'
          ? '正在恢复工作区快照'
          : `快照恢复未完成${row.restoreMessage ? ` · ${row.restoreMessage}` : ''}`}</small>}
    {owned && row.autoRenew && !!row.renewCount && <small>已自动续租重建 {row.renewCount} 次{row.recoveredAt ? ` · 最近 ${dateLabel(row.recoveredAt)}` : ''}</small>}
    {owned && row.keepAlive && <small>保活心跳 · {row.keepAliveAt ? `最近成功 ${dateLabel(row.keepAliveAt)}` : '等待首次心跳'}</small>}
    {row.keepAliveError && <small role="status">{row.keepAliveError}</small>}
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
    <p class="hint">刷新只读取 Colab API 清单；自动续期会在执行/断开后保存工作区快照，实例被平台回收时按同规格自动重建并恢复 /content 与 pip 环境（内存中进程/变量不保留）；保活约每 5 分钟轻量心跳。续期/保活可能持续消耗 CU 且不能阻止 Google 平台回收，释放结果以查询和列表回查为准。</p>
  </section>;
}
