import { useState } from 'preact/hooks';
import { call, errorText, type Snippet, type Step, type Workflow } from './api';
import type { Documents } from './documents';
import { Graph } from './graph';
import { Icon, type IconName } from './icons';
import { Launch, Picker, Settings, StepEditor } from './inspector';
import { put, type Session } from './session';
import { Editor, IconButton, InlineError, LanguageMark, Reset, Revision, useNarrow } from './ui';
import { appendStep, arrange, checkParams, documentOf, editFlow, levels, validateFlow, type Draft } from './workflow';

export type FlowDocs = Documents<Workflow, Draft>;
interface Props {
  session: Session; docs: FlowDocs; selected: string; select: (id: string) => void;
  snippet: (id?: string) => void; showRun: (id: string) => void;
}
type Mode = 'graph' | 'list' | 'source';
type Panel = 'settings' | 'step' | 'add' | 'launch' | '';
const modes: [Mode, string][] = [['graph', '画布'], ['list', '步骤'], ['source', '源码']];
const panels: Record<Exclude<Panel, ''>, [IconName, string]> = {
  settings: ['sliders', '工作流设置'], step: ['graph', '步骤设置'], add: ['plus', '添加步骤'], launch: ['play', '运行设置'],
};

export function addToFlow(docs: FlowDocs, snippet: Snippet, parent?: Step) {
  const flow = docs.current;
  const step = appendStep(flow.steps, snippet, parent);
  docs.change({ ...flow, steps: [...flow.steps, step] });
  return step.id;
}

function StepList({ steps, snippets, selected, choose }: {
  steps: Step[]; snippets: Snippet[]; selected: string; choose: (id: string) => void;
}) {
  const names = new Map(steps.map(s => [s.id, s.name]));
  return <div class="step-list">{steps.map((step, i) => {
    const snippet = snippets.find(s => s.id === step.snippetId);
    return <button class="choice step-row" key={step.id} aria-pressed={step.id === selected} onClick={() => choose(step.id)}>
      <span class="mono muted">{String(i + 1).padStart(2, '0')}</span><LanguageMark language={snippet?.language} />
      <span class="grow"><strong class="truncate">{step.name || '未命名步骤'}</strong>
        <small class="truncate">{snippet ? `${snippet.name} · ${step.snippetRevision ? `固定 v${step.snippetRevision}` : `跟随 v${snippet.revision}`}` : '未找到片段'}</small>
        <small class="truncate">{step.needs.length ? `依赖：${step.needs.map(id => names.get(id)).join('、')}` : '起点 · 无依赖'}</small></span>
      <small>{step.timeout}s · 重试 {step.retries}</small><Icon name="right" />
    </button>;
  })}</div>;
}

function EmptyCanvas({ hasSnippets, add }: { hasSnippets: boolean; add: () => void }) {
  return <div class="empty empty-canvas">
    <svg class="sketch" width="172" height="74" viewBox="0 0 172 74" fill="none" aria-hidden="true">
      <path d="M30 38h25c12 0 6-20 18-20h32m-75 20h41c15 0 8 18 23 18h33" stroke="currentColor" strokeWidth="2" strokeDasharray="4 3" />
      <rect x="8" y="20" width="36" height="36" rx="10" fill="var(--accent)" />
      <path d="m19 33 5 5-5 5m8 0h6" stroke="var(--on-accent)" strokeWidth="2" strokeLinecap="round" />
      {[{ x: 91, y: 3 }, { x: 112, y: 41 }].map(({ x, y }) => <g key={x} transform={`translate(${x} ${y})`}>
        <rect x="1" y="1" width="50" height="28" rx="8" fill="var(--surface)" stroke="currentColor" />
        <circle cx="14" cy="15" r="5" fill="var(--accent-soft)" stroke="currentColor" /><path d="M24 12h19m-19 6h12" stroke="currentColor" />
      </g>)}
    </svg>
    <h2>从第一个步骤开始</h2>
    <p>{hasSnippets ? '选择一个脚本片段，连线定义执行顺序。' : '先保存一段脚本，再把它加入工作流。'}</p>
    <button class="btn primary" onClick={add}><Icon name="plus" />{hasSnippets ? '添加步骤' : '新建片段'}</button>
  </div>;
}

export function Compose({ session, docs, selected, select, snippet, showRun }: Props) {
  const { snapshot, perform, update, updateRun } = session;
  const { current: flow, change, stale, dirty } = docs;
  const { steps } = flow;
  const step = steps.find(s => s.id === selected);
  const narrow = useNarrow();
  const [mode, setMode] = useState<Mode>(flow.source !== undefined ? 'source' : 'graph');
  const [panel, open] = useState<Panel>(step ? 'step' : !narrow && !flow.id ? 'settings' : '');
  const [issue, setIssue] = useState('');
  const view = narrow && mode === 'graph' ? 'list' : mode;
  const side = view === 'source' || (panel === 'step' && !step) ? '' : panel;
  const inSource = flow.source !== undefined;
  const source = view === 'source' ? flow.source?.text ?? JSON.stringify(documentOf(flow), null, 2) : '';

  function patch(part: Partial<Draft>) {
    change({ ...flow, ...part });
    setIssue('');
  }
  function choose(id: string) {
    select(id);
    open(id ? 'step' : '');
  }
  function patchStep(id: string, part: Partial<Step>) {
    patch({ steps: steps.map(s => {
      if (s.id !== id) return s;
      const next = { ...s, ...part };
      if (next.snippetRevision === undefined) delete next.snippetRevision;
      if (next.condition === undefined) delete next.condition;
      return next;
    }) });
  }
  function connect(from: string, to: string, toggle = false) {
    const target = steps.find(s => s.id === to)!;
    const exists = target.needs.includes(from);
    if (exists && !toggle) { choose(to); return true; }
    const needs = exists ? target.needs.filter(id => id !== from) : [...target.needs, from];
    const next = steps.map(s => s.id === to ? { ...s, needs } : s);
    try {
      levels(next);
      patch({ steps: next });
      choose(to);
      return true;
    } catch (e) {
      setIssue(errorText(e));
      return false;
    }
  }
  function remove() {
    if (!step) return;
    patch({ steps: steps.filter(s => s.id !== step.id).map(s => ({ ...s, needs: s.needs.filter(id => id !== step.id) })) });
    choose('');
  }
  function read(): Workflow {
    if (!inSource) checkParams(flow.params);
    const result: unknown = inSource ? JSON.parse(source) : documentOf(flow);
    validateFlow(result, flow, snapshot.snippets);
    return result;
  }
  function switchView(next: Mode) {
    try {
      if (next === 'source') {
        checkParams(flow.params);
        if ([flow.concurrency, ...steps.flatMap(s => [s.timeout, s.retries])].some(n => !Number.isFinite(n))) {
          throw new Error('请先填写并发数、超时和重试次数。');
        }
        open('');
      } else if (inSource) {
        const doc = read();
        change(editFlow(doc));
        choose('');
      }
      setMode(next);
      setIssue('');
    } catch (e) { setIssue(errorText(e)); }
  }
  function undoSource() {
    if (flow.source?.wasDirty) change({ ...flow, source: undefined });
    else docs.clear(docs.key);
    setIssue('');
    setMode('graph');
  }
  function save() {
    if (!inSource && !flow.name.trim()) {
      setMode('graph');
      open('settings');
      setIssue('请先填写工作流名称。');
      return;
    }
    try {
      const value = read();
      setIssue('');
      void perform('保存工作流', async () => {
        const saved = await call('saveWorkflow', value);
        update(prev => ({ ...prev, workflows: put(prev.workflows, saved) }));
        docs.clear(saved.id);
      });
    } catch (e) { setIssue(errorText(e)); }
  }
  function start(params: Workflow['params']) {
    void perform('启动未核实，请先刷新运行记录', async () => {
      checkParams(Object.entries(params));
      const run = await call('start', { workflowId: flow.id, revision: flow.revision, params });
      updateRun(run);
      showRun(run.id);
    });
  }
  function discard() {
    docs.clear();
    choose('');
    setIssue('');
    setMode('graph');
  }
  function duplicate() {
    docs.create({ ...flow, name: `${flow.name.slice(0, 75)} 副本` });
  }
  function add() {
    if (snapshot.snippets.length) open('add');
    else snippet();
  }
  const runDisabled = dirty || !flow.id || stale || !steps.length;
  return <div class="compose page">
    <div class="doc-bar">
      <div class="inline doc-select">
        <select aria-label="切换工作流" value={docs.key} onChange={e => { select(''); docs.select(e.currentTarget.value); }}>
          {Array.from(docs.options, ([id, item]) => <option key={id} value={id}>{item.name || '未命名工作流'}{docs.drafts.has(id) ? ' *' : ''}</option>)}
        </select>
        <button class="btn quiet" aria-label="新建工作流" title="新建工作流" onClick={() => { select(''); docs.create(); }}>
          <Icon name="plus" />新建</button>
        <Revision revision={flow.revision} dirty={dirty} />
      </div>
      <div class="inline doc-actions">
        <button class="btn" disabled={!dirty || stale} onClick={save}><Icon name="save" />保存</button>
        <button class="btn primary" disabled={runDisabled} title={runDisabled ? '请先保存工作流' : '设置本次参数并预览'}
          onClick={() => { setMode('graph'); open('launch'); }}><Icon name="play" />运行</button>
      </div>
    </div>
    {issue && <InlineError dismiss={() => setIssue('')}>{issue}</InlineError>}
    {stale && <div class="conflict" role="status">实例已有新版本。当前草稿仍保留，{inSource ? '请先应用源码。' : '可另存副本。'}
      {!inSource && <button class="btn" onClick={duplicate}>另存副本</button>}<Reset label="放弃草稿" reset={discard} /></div>}
    <div class={`studio ${side ? 'with-side' : ''}`}>
      <div class="canvas-pane">
        <div class="tools">
          <div class="segmented" role="group" aria-label="编排视图">
            {modes.filter(([id]) => !(id === 'graph' && narrow)).map(([id, name]) => <button key={id}
              aria-pressed={view === id} onClick={() => switchView(id)}><Icon name={id} />{name}</button>)}
          </div>
          {view === 'source' ? <div class="inline wrap">
            {inSource && <Reset label="撤销源码编辑" reset={undoSource} />}
            <button class="btn" onClick={() => switchView('graph')}><Icon name="check" />应用源码</button>
          </div> : <div class="inline">
            <button class="btn quiet" aria-pressed={side === 'settings'} onClick={() => open(side === 'settings' ? '' : 'settings')}><Icon name="sliders" />设置与参数</button>
            <button class="btn tinted" disabled={steps.length >= 64} onClick={add}><Icon name="plus" />添加步骤</button>
          </div>}
        </div>
        {view === 'source' ? <Editor label="工作流 JSON" value={source}
          change={text => patch({ source: { text, wasDirty: flow.source?.wasDirty ?? dirty } })} />
          : !steps.length ? <EmptyCanvas hasSnippets={!!snapshot.snippets.length} add={add} />
          : view === 'graph' ? <Graph steps={steps} snippets={snapshot.snippets} selected={selected} select={choose}
            move={patchStep} link={connect} layout={() => patch({ steps: arrange(steps) })} />
          : <StepList steps={steps} snippets={snapshot.snippets} selected={selected} choose={choose} />}
        <footer class="canvas-foot"><span>{steps.length} 步 · {flow.params.length} 个参数</span>
          <span>{view === 'source' ? 'JSON · id 和 revision 不可改' : view === 'graph' && steps.length ? '拖动节点定位，拖出 + 连线' : '仅保存在当前实例'}</span></footer>
      </div>
      {side && <aside class="inspector" key={side + selected}>
        <div class="side-title"><h3><Icon name={panels[side][0]} />{panels[side][1]}</h3>
          <IconButton icon={narrow ? 'left' : 'x'} title={narrow ? '返回步骤列表' : '收起面板'} onClick={() => open('')} /></div>
        <div class="inspector-content">
          {side === 'settings' && <Settings flow={flow} change={patch} copy={duplicate} discard={dirty ? discard : undefined} />}
          {side === 'step' && step && <StepEditor step={step} steps={steps} snapshot={snapshot} patch={p => patchStep(step.id, p)}
            toggle={id => connect(id, step.id, true)} remove={remove} add={add} editSnippet={snippet} />}
          {side === 'add' && <Picker snapshot={snapshot} create={() => snippet()} parent={step} append={(s, chained) => {
            choose(addToFlow(docs, s, chained ? step : undefined));
            setIssue('');
          }} />}
          {side === 'launch' && !runDisabled && <Launch key={flow.revision} snapshot={snapshot} flow={flow} start={start} />}
          {side === 'launch' && runDisabled && <p class="hint">工作流已更改，请重新保存再运行。</p>}
        </div>
      </aside>}
    </div>
  </div>;
}
