import { render } from 'preact';
import { useEffect, useState } from 'preact/hooks';
import type { Snapshot, Snippet } from './api';
import { addToFlow, Compose } from './compose';
import { useDocuments } from './documents';
import { Icon, type IconName } from './icons';
import { Runs } from './runs';
import { useSession, type Session } from './session';
import { blankSnippet, editSnippet, Snippets } from './snippets';
import { IconButton, InlineError, languageName, languages } from './ui';
import { blankFlow, editFlow } from './workflow';
import './main.css';

const pages = [
  ['compose', 'graph', '编排'], ['snippets', 'snippet', '片段'], ['runs', 'runs', '运行记录'], ['cloud', 'cloud', '算力'],
] as const satisfies readonly [string, IconName, string][];
type Page = typeof pages[number][0];

function Instance({ snapshot, verified }: { snapshot: Snapshot; verified?: number }) {
  return <section class="instance">
    <div class="sheet">
      <div class="row wrap"><h2><Icon name="desktop" size={20} />当前插件实例 · {snapshot.platform}</h2>
        {verified && <small>核验于 {new Date(verified).toLocaleString('zh-CN', { hour12: false })}</small>}</div>
      <p class="hint">脚本在目标设备上执行，工作流和归档保存在该实例。切换设备请返回宿主。</p>
      <div class="capabilities">{Object.entries(languages).map(([key, language]) => {
        const available = snapshot.languages.includes(key);
        return <div class="row" key={key}><strong>{language}</strong>
          <span class={`tag ${available ? 'succeeded' : ''}`}><Icon name={available ? 'check' : 'minus'} />{available ? '解释器可用' : '未检测到'}</span>
        </div>;
      })}</div>
    </div>
  </section>;
}

function Workspace({ session }: { session: Session }) {
  const { snapshot, verified, refresh, busy, error, setError } = session;
  const [page, setPage] = useState<Page>('compose');
  const [selected, select] = useState('');
  const [run, setRun] = useState('');
  const flows = useDocuments(snapshot.workflows, blankFlow, editFlow);
  const snippets = useDocuments(snapshot.snippets, blankSnippet, editSnippet);
  function navigate(next: Page) {
    setError('');
    setPage(next);
    if (next === 'runs' && next !== page) void refresh();
  }
  function snippet(id?: string) {
    if (id) snippets.select(id);
    else snippets.create();
    navigate('snippets');
  }
  function attach(snippet: Snippet) {
    const parent = flows.current.steps.find(s => s.id === selected);
    select(addToFlow(flows, snippet, parent));
    navigate('compose');
  }
  const blocked = flows.current.source !== undefined ? '请先应用工作流源码。' : flows.current.steps.length >= 64 ? '工作流已达 64 步上限。' : '';
  return <div class="workspace">
    <header class="topbar">
      <div class="brand"><span><Icon name="graph" size={21} /></span>Flow</div>
      <nav aria-label="工作台">{pages.map(([id, icon, name]) => <button key={id} disabled={!!busy}
        aria-current={page === id ? 'page' : undefined} onClick={() => navigate(id)}>
        <Icon name={icon} />{name}
        {((id === 'compose' && flows.drafts.size > 0) || (id === 'snippets' && snippets.drafts.size > 0)) && <span class="dot" aria-label="存在未保存的草稿" />}
      </button>)}</nav>
      <div class="inline instance-tools">
        {busy ? <small role="status"><Icon name="spinner" />处理中</small>
          : <button class="btn quiet device" onClick={() => navigate('cloud')} title={`当前实例 · ${snapshot.platform} · ${snapshot.languages.map(languageName).join(' / ')}`}>
            <Icon name="desktop" /><span class="truncate">{snapshot.platform}</span></button>}
        <IconButton icon="refresh" title="刷新实例快照，保留当前草稿" onClick={refresh} disabled={!!busy} />
      </div>
    </header>
    {error && <InlineError dismiss={() => setError('')}>{error}</InlineError>}
    <main class="viewport" aria-busy={!!busy} inert={!!busy && page !== 'cloud'} key={page}>
      {page === 'compose' && <Compose key={flows.key} session={session} docs={flows} selected={selected} select={select}
        snippet={snippet} showRun={id => { setRun(id); setPage('runs'); }} />}
      {page === 'snippets' && <Snippets docs={snippets} session={session} blocked={blocked} target={flows.current.name} attach={attach} />}
      {page === 'runs' && <Runs id={run} select={setRun} session={session} edit={id => { flows.select(id); select(''); navigate('compose'); }} />}
      {page === 'cloud' && <>
        {/* CloudPanel mounts here with snapshot and refresh; the viewport owns scrolling. */}
        <Instance snapshot={snapshot} verified={verified} />
      </>}
    </main>
  </div>;
}

function App() {
  const session = useSession();
  const { refresh, snapshot, error, busy } = session;
  useEffect(() => { void refresh(); }, [refresh]);
  if (!snapshot) return <div class="empty startup" role="status">
    {error ? <><Icon name="warn" size={28} /><h2>无法读取实例</h2><p>{error}</p>
      <button class="btn" onClick={refresh} disabled={!!busy}><Icon name="refresh" />重试</button></>
      : <><Icon name="spinner" size={24} />正在连接 Flow…</>}
  </div>;
  return <Workspace session={{ ...session, snapshot }} />;
}

render(<App />, document.getElementById('root')!);
