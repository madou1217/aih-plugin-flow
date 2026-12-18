import type { ComponentChildren } from 'preact';
import type { Snippet } from '../api';
import { Icon } from '../icons';
import { IconButton, InlineError } from '../ui';
import { Account, Machines, Offers } from './colab';
import { actions, active, dateLabel, labels, useCloud, type Panel } from './controller';
import { Notebook } from './notebook';
import './cloud.css';

function History({ panel }: { panel: Panel }) {
  const { data, run, selected, focus } = panel;
  const job = data.jobs.find(j => j.jobId === selected) || data.jobs[0];
  const cancellable = (j: { status: string; action: string }) => active(j) && j.status !== 'cancelling'
    && !['colabRevoke', 'colabRelease'].includes(j.action);
  return <section class="sheet cloud-history">
    <div class="row wrap"><h2><Icon name="runs" />操作记录</h2>
      <small role="status">{data.jobs.filter(active).length} 项进行中 · {data.jobs.filter(j => j.status === 'unknown').length} 项待核实</small></div>
    {!job ? <p class="hint">每次授权、申请、执行与释放都会留下独立记录。关闭页面不会取消任务；重启后未核实作业需对账。</p> : <>
      <div class="cloud-jobs">{data.jobs.map(j => <button class="choice" key={j.jobId} onClick={() => focus(j.jobId)} aria-pressed={job.jobId === j.jobId}>
        <div class="grow"><strong>{actions[j.action] || j.action}</strong><small>{dateLabel(j.createdAt)}</small></div>
        <span class={`tag ${j.status}`}>{labels[j.status] || j.status}</span>
      </button>)}</div>
      <div class="cloud-resource stack" aria-live="polite">
        <div class="row wrap"><strong>{actions[job.action] || job.action}</strong><small>{dateLabel(job.updatedAt)}</small></div>
        <p>{job.message}</p>
        {job.output && <pre class="cloud-output" tabIndex={0}>{job.output}</pre>}
        <small>{job.runtimeId && `运行时 ${job.runtimeId} · `}操作 {job.jobId}{job.deadline ? ` · 本地期限 ${dateLabel(job.deadline)}` : ''}</small>
        {job.artifacts?.map(item => <div key={item.path} class="artifact"><strong>{item.name} · {item.size} B</strong><p>{item.path}</p><code>{item.sha256}</code></div>)}
        {job.status === 'unknown' && <div><button class="btn" onClick={() => run('cloudReconcile', { jobId: job.jobId })}>
          <Icon name="refresh" />核实原操作</button></div>}
        {cancellable(job) && <div><button class="btn danger" onClick={() => run('cloudCancel', { jobId: job.jobId })}>
          <Icon name="stop" />请求取消</button></div>}
      </div>
    </>}
    <p class="hint">等待分配中的申请会自动核实并继续等待；「请求取消」只是登记取消并等待核实，不代表远端已终止或资源已释放。仅结果未知时需先对账，不要重复申请。</p>
  </section>;
}

export function Cloud({ snippets, children }: { snippets: Snippet[]; children: ComponentChildren }) {
  const panel = useCloud();
  const { data, loading, error, networkError, busy, report, refresh } = panel;
  const ready = data && { ...panel, data };
  return <div class="page cloud-page stack">
    <div class="row wrap">
      <div class="inline wrap"><strong>Colab 与内核</strong><small>目标设备 · {data?.device || '正在连接'}</small></div>
      <div class="inline"><small role="status">{busy ? `${actions[busy] || busy} · 等待确认` : loading ? '读取记录中…' : '本地快照'}</small>
        <IconButton icon="refresh" title="刷新本地记录" disabled={!!busy} onClick={refresh} /></div>
    </div>
    {networkError && <InlineError>{networkError} · 请刷新记录，勿重复提交。</InlineError>}
    {error && <InlineError dismiss={() => report('')}>{error}</InlineError>}
    {data && data.capabilities.missing.length > 0 && <div class="hint" role="status">目标 Python 环境缺少 {data.capabilities.missing.join('、')}。请在目标机安装 backend/adapters/requirements.txt 后重新启用插件。</div>}
    {ready && <fieldset class="cloud-columns" disabled={!!busy || !!networkError}>
      <div class="stack">
        <Account panel={ready} />
        <Machines panel={ready} />
        <Offers panel={ready} key={ready.data.account?.id} />
      </div>
      <div class="stack">
        <History panel={ready} />
        <Notebook panel={ready} snippets={snippets} />
      </div>
    </fieldset>}
    <details><summary>本机解释器与运行环境</summary>{children}</details>
  </div>;
}
