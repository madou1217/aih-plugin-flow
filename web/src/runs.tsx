import { useLayoutEffect, useRef, useState } from 'preact/hooks';
import { call, errorText, type Run, type RunEvent } from './api';
import { Icon, type IconName } from './icons';
import type { Session } from './session';
import { IconButton, InlineError, Search } from './ui';

const statuses: Record<string, [string, IconName]> = {
  queued: ['排队中', 'clock'], running: ['运行中', 'spinner'], succeeded: ['成功', 'check'],
  failed: ['失败', 'warn'], cancelling: ['取消中', 'spinner'], cancelled: ['已取消', 'stop'],
  unknown: ['待核实', 'warn'], skipped: ['已跳过', 'right'],
};
const active = (status: string) => ['queued', 'running', 'cancelling'].includes(status);
function Status({ status }: { status: string }) {
  const [text, icon] = statuses[status] ?? statuses.unknown;
  return <span class={`tag status ${status}`}><Icon name={icon} size={13} />{text}</span>;
}
const timestamp = (ms: number) => new Date(ms).toLocaleString('zh-CN', { hour12: false });
function duration(run: Run) {
  if (!run.endedAt) return '';
  const seconds = (run.endedAt - run.startedAt) / 1000;
  return seconds < 60 ? `${seconds.toFixed(1)} 秒` : `${Math.floor(seconds / 60)} 分 ${Math.floor(seconds % 60)} 秒`;
}

// A terminal run may span several responses. Drain through the first empty
// page. Only one reader for the selected run can advance this cursor.
function useEvents(runId: string, { busy, updateRun, refresh }: Session) {
  const [events, setEvents] = useState<RunEvent[]>([]);
  const [error, setError] = useState('');
  const [reading, setReading] = useState(true);
  const [retry, setRetry] = useState(0);
  const cursor = useRef(0);
  useLayoutEffect(() => {
    if (busy || error) return;
    let closed = false;
    let timer: number;
    async function poll() {
      try {
        const result = await call('events', { runId, after: cursor.current });
        if (closed) return;
        if (result.run.id !== runId) throw new Error('返回的运行 ID 不匹配，请重新核对。');
        const fresh = result.events.filter(item => item.seq > cursor.current);
        if (fresh.length) {
          cursor.current = fresh[fresh.length - 1].seq;
          setEvents(prev => [...prev, ...fresh].slice(-1024));
        }
        updateRun(result.run);
        if (fresh.length || active(result.run.status)) timer = window.setTimeout(poll, fresh.length ? 100 : 1200);
      } catch (e) {
        if (!closed) setError(errorText(e));
      } finally {
        if (!closed) setReading(false);
      }
    }
    // Debounce rapid switching so abandoned details do not flood the channel.
    timer = window.setTimeout(poll, 160);
    return () => { closed = true; clearTimeout(timer); };
  }, [busy, error, retry, runId, updateRun]);
  async function reload() {
    await refresh();
    cursor.current = 0;
    setEvents([]);
    setReading(true);
    setError('');
    setRetry(n => n + 1);
  }
  return { events, error, reading, reload };
}

function Logs({ run, events, filter, reading }: { run: Run; events: RunEvent[]; filter: string; reading: boolean }) {
  const scroll = useRef<HTMLDivElement>(null);
  const follow = useRef(true);
  const names = new Map(run.steps.map(s => [s.id, s.name]));
  const lines = filter ? events.filter(e => e.stepId === filter) : events;
  useLayoutEffect(() => {
    const el = scroll.current;
    if (el && follow.current) el.scrollTop = el.scrollHeight;
  }, [events, filter]);
  return <div class="logs" role="log" aria-label="运行日志" aria-live="off" tabIndex={0} ref={scroll}
    onScroll={e => { const el = e.currentTarget; follow.current = el.scrollTop + el.clientHeight >= el.scrollHeight - 20; }}>
    {!lines.length && <div class="log-empty">{reading ? '正在读取日志…' : filter ? '此步骤暂无日志，可切换至全部日志。' : '暂无日志'}</div>}
    {lines.map(e => <div class="line" key={e.seq}>
      <time title={timestamp(e.at)}>{new Date(e.at).toLocaleTimeString('zh-CN', { hour12: false })}</time>
      <span class="line-step">{names.get(e.stepId) || e.stepId || '流程'}</span>
      <span>{e.message}</span>
    </div>)}
  </div>;
}

function RunDetail({ session, run, edit }: { session: Session; run: Run; edit: () => void }) {
  const { events, error, reading, reload } = useEvents(run.id, session);
  const [filter, setFilter] = useState('');
  const [artifacts, showArtifacts] = useState(false);
  const failures = run.steps.filter(s => s.status === 'failed');
  const canCancel = ['queued', 'running'].includes(run.status);
  function cancel() {
    void session.perform('取消结果未核实，请刷新', async () => {
      const result = await call('cancel', { runId: run.id });
      session.updateRun(result);
    });
  }
  function focus(id: string) {
    showArtifacts(false);
    setFilter(id);
  }
  return <section class="sheet run-detail">
    <div class="row wrap">
      <div class="grow"><h2>{run.name} <Status status={run.status} /></h2>
        <small>{timestamp(run.startedAt)}{run.endedAt ? ` → ${timestamp(run.endedAt)} · ${duration(run)}` : ''}</small></div>
      <div class="inline wrap">
        {session.snapshot.workflows.some(w => w.id === run.workflowId) && <button class="btn quiet" onClick={edit}><Icon name="edit" />打开工作流</button>}
        {canCancel && <button class="btn danger" onClick={cancel}><Icon name="stop" />取消运行</button>}
      </div>
    </div>
    <small class="mono">ID · {run.id}</small>
    {run.status === 'unknown' && <span class="warning">执行结果待核实，请检查实例和日志，勿重复运行。</span>}
    {run.status === 'cancelling' && <span role="status">已请求取消，等待实例确认进程退出。</span>}
    {run.status === 'failed' && <div class="inline wrap danger-text" role="status"><Icon name="warn" />
      {failures.length ? `${failures.length} 个步骤失败` : '运行失败，请查看流程日志。'}
      {failures.map(s => <button class="chip" key={s.id} onClick={() => focus(s.id)}>{s.name}{s.exitCode != null && ` · 退出码 ${s.exitCode}`}</button>)}
    </div>}
    <div class="run-steps">{run.steps.map((s, i) => <button class="run-step" key={s.id} aria-pressed={filter === s.id && !artifacts}
      onClick={() => focus(filter === s.id && !artifacts ? '' : s.id)}>
      <span class="inline"><small class="mono">{String(i + 1).padStart(2, '0')}</small><strong>{s.name}</strong></span>
      <span class="inline"><Status status={s.status} />{s.exitCode != null && <small>退出码 {s.exitCode}</small>}</span>
    </button>)}</div>
    <div class="row wrap"><div class="segmented">
      <button aria-pressed={!artifacts} onClick={() => focus('')}><Icon name="terminal" />日志</button>
      <button aria-pressed={artifacts} onClick={() => showArtifacts(true)}><Icon name="box" />产物 {run.artifacts.length}</button>
    </div>
    {!artifacts && <div class="inline grow log-filter"><select aria-label="日志步骤" value={filter} onChange={e => focus(e.currentTarget.value)}>
      <option value="">全部日志</option>{run.steps.map(s => <option key={s.id} value={s.id}>{s.name}</option>)}
    </select><IconButton title="刷新实例并重新读取日志" icon="refresh" onClick={reload} /></div>}
    </div>
    {error && <InlineError>日志读取中断：{error} <button class="btn" onClick={reload}>刷新并重读</button></InlineError>}
    {artifacts ? <div class="artifacts">{run.artifacts.length ? run.artifacts.map(item => <div key={item.name} class="artifact">
      <div class="row wrap"><strong>{item.name}</strong><small>{item.size.toLocaleString()} B</small></div>
      <code>SHA-256 · {item.sha256}</code></div>) : <p class="muted">{active(run.status) ? '尚未返回归档清单。' : '此次运行没有已归档产物。'}</p>}
    </div> : <Logs key={filter} run={run} events={events} filter={filter} reading={reading} />}
    <small>{artifacts ? '清单来自实例归档，不在浏览器传输文件。' : '仅显示实例返回的最近 1,024 条日志。关闭页面不会取消运行。'}</small>
  </section>;
}

export function Runs({ session, id, select, edit }: { session: Session; id: string; select: (id: string) => void; edit: (id: string) => void }) {
  const { runs } = session.snapshot;
  const current = id ? runs.find(run => run.id === id) : runs[0];
  const [query, search] = useState('');
  const results = runs.filter(r => [r.name, r.id, statuses[r.status]?.[0]].join(' ').toLowerCase().includes(query.trim().toLowerCase()));
  if (!runs.length) return <div class="empty"><Icon name="runs" size={32} /><h2>暂无运行记录</h2><p>保存工作流，在宿主确认执行后查看进度。</p></div>;
  return <div class="page split-page">
    <aside class="catalog">
      <div class="row"><h2>最近运行 <small>{runs.length}</small></h2><IconButton title="刷新运行记录" icon="refresh" onClick={session.refresh} /></div>
      <Search value={query} change={search} placeholder="搜索名称、状态或 ID" />
      <div class="choices">{results.map(r => <button key={r.id} class="choice" aria-pressed={current?.id === r.id} onClick={() => select(r.id)}>
        <span class="grow"><strong class="truncate">{r.name}</strong><small>{timestamp(r.startedAt)}</small></span><Status status={r.status} />
      </button>)}{!results.length && <p class="muted">没有匹配的运行</p>}</div>
    </aside>
    {current ? <RunDetail session={session} key={current.id} run={current} edit={() => edit(current.workflowId)} />
      : <div class="empty">所选运行不在当前快照中，请重新选择。</div>}
  </div>;
}
