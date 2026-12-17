import { useState } from 'preact/hooks';
import type { Snapshot, Snippet, Step } from './api';
import { Icon } from './icons';
import { Field, IconButton, LanguageMark, Reset, Search, languageName } from './ui';
import type { Draft, Row } from './workflow';

export function matches(snippet: Snippet, query: string) {
  const haystack = [snippet.name, ...snippet.tags, languageName(snippet.language)].join(' ').toLowerCase();
  return query.trim().toLowerCase().split(/\s+/).every(word => haystack.includes(word));
}

export function Picker({ snapshot, append, create, parent }: {
  snapshot: Snapshot; append: (snippet: Snippet, chained: boolean) => void; create: () => void; parent?: Step;
}) {
  const [query, search] = useState('');
  const [chained, chain] = useState(!!parent);
  const results = snapshot.snippets.filter(s => matches(s, query));
  return <div class="stack">
    <Search value={query} change={search} placeholder="名称、标签或语言" />
    {parent && <label class="tick"><input type="checkbox" checked={chained} onChange={e => chain(e.currentTarget.checked)} />
      <span>接在「{parent.name}」之后</span></label>}
    <div class="choices">{results.map(s => <button key={s.id} class="choice" onClick={() => append(s, chained)}>
      <LanguageMark language={s.language} /><span class="grow">
        <strong class="truncate">{s.name}</strong><small>{languageName(s.language)} · v{s.revision}{!snapshot.languages.includes(s.language) && ' · 本机不可用'}</small>
      </span><Icon name="plus" /></button>)}
      {!results.length && <p class="muted">{query ? '没有匹配的片段' : '先保存一段脚本，再加入工作流。'}</p>}
    </div>
    <button class="btn" onClick={create}><Icon name="snippet" />新建片段</button>
  </div>;
}

function NumberField({ title, value, change, min, max }: {
  title: string; value: number; change: (n: number) => void; min: number; max: number;
}) {
  return <Field title={title}><input type="number" min={min} max={max} step="1" value={Number.isNaN(value) ? '' : value}
    onInput={e => change(e.currentTarget.valueAsNumber)} /></Field>;
}

export function Settings({ flow, change, copy, discard }: {
  flow: Draft; change: (patch: Partial<Draft>) => void; copy: () => void; discard?: () => void;
}) {
  const params = flow.params;
  function update(index: number, row: Row) {
    change({ params: params.map((item, i) => i === index ? row : item) });
  }
  return <div class="stack">
    <Field title="工作流名称"><input value={flow.name} maxLength={80} placeholder="输入名称" onInput={e => change({ name: e.currentTarget.value })} /></Field>
    <NumberField title="最大并发数 · 1–8" min={1} max={8} value={flow.concurrency} change={concurrency => change({ concurrency })} />
    <div class="row"><h3><Icon name="params" />参数 <small>{params.length}/32</small></h3>
      <button class="btn quiet accent" disabled={params.length >= 32} onClick={() => change({ params: [...params, ['', '']] })}><Icon name="plus" />添加参数</button></div>
    {params.map(([name, value], i) => <div class="param" key={i}>
      <div class="inline"><input aria-label={`参数名 ${i + 1}`} placeholder="参数名" value={name} class="mono" maxLength={64}
        onInput={e => update(i, [e.currentTarget.value, value])} />
        <IconButton icon="trash" title={`移除参数 ${i + 1}`} onClick={() => change({ params: params.filter((_, j) => j !== i) })} /></div>
      <textarea aria-label={`默认值 ${i + 1}`} rows={1} placeholder="默认值" value={value} onInput={e => update(i, [name, e.currentTarget.value])} />
      {name && <small class="mono">FLOW_PARAM_{name}</small>}
    </div>)}
    <p class="hint">例如 <code>INPUT</code> 会注入为 <code>FLOW_PARAM_INPUT</code>。仅填写非敏感字符串，合计最多 8 KiB，运行前可临时改值。</p>
    <div class="inline wrap">{flow.id && <button class="btn" onClick={copy}><Icon name="copy" />另存副本</button>}
      {discard && <Reset label="放弃草稿" reset={discard} />}</div>
  </div>;
}

export function StepEditor({ step, steps, snapshot, patch, toggle, remove, add, editSnippet }: {
  step: Step; steps: Step[]; snapshot: Snapshot; patch: (patch: Partial<Step>) => void;
  toggle: (id: string) => boolean; remove: () => void; add: () => void; editSnippet: (id: string) => void;
}) {
  const snippet = snapshot.snippets.find(s => s.id === step.snippetId);
  const current = !step.snippetRevision || step.snippetRevision === snippet?.revision;
  return <div class="stack">
    <Field title="步骤名称"><input value={step.name} maxLength={80} onInput={e => patch({ name: e.currentTarget.value })} /></Field>
    <Field title="引用片段"><select value={step.snippetId} onChange={e => patch({ snippetId: e.currentTarget.value, snippetRevision: undefined })}>
      {!snippet && <option value={step.snippetId}>片段不可用</option>}
      {snapshot.snippets.map(s => <option key={s.id} value={s.id}>{s.name} · {languageName(s.language)}</option>)}
    </select></Field>
    {snippet && <>
      <div class="inline"><select aria-label="片段版本" value={step.snippetRevision ?? ''} onChange={e => patch({ snippetRevision: Number(e.currentTarget.value) || undefined })}>
        <option value="">跟随最新 · v{snippet.revision}</option>
        {!current && <option value={step.snippetRevision}>固定 · v{step.snippetRevision}</option>}
        <option value={snippet.revision}>固定 · v{snippet.revision}</option>
      </select><IconButton title="编辑最新片段" icon="edit" onClick={() => editSnippet(snippet.id)} /></div>
      {current ? <details><summary>查看脚本 · {languageName(snippet.language)}</summary><pre class="peek">{snippet.code}</pre></details>
        : <p class="hint">已固定 v{step.snippetRevision}，最新为 v{snippet.revision}。历史脚本以宿主预览为准。</p>}
      {current && !snapshot.languages.includes(snippet.language) && <small class="warning">当前实例不支持 {languageName(snippet.language)}</small>}
    </>}
    <section class="dependencies"><h3><Icon name="link" />上游依赖 <small>{step.needs.length}</small></h3>
      {steps.length === 1 && <small>无依赖，作为起点运行。</small>}
      {steps.filter(s => s.id !== step.id).map(s => <label key={s.id} class="tick">
        <input type="checkbox" checked={step.needs.includes(s.id)} onChange={e => {
          if (!toggle(s.id)) e.currentTarget.checked = step.needs.includes(s.id);
        }} />
        <span>{s.name} <small class="mono">{s.id}</small></span></label>)}
    </section>
    <div class="twins">
      <NumberField title="超时（秒）" value={step.timeout} min={1} max={86400} change={timeout => patch({ timeout })} />
      <NumberField title="重试次数" value={step.retries} min={0} max={5} change={retries => patch({ retries })} />
    </div>
    <Field title="执行条件"><input placeholder="默认 · 上游成功" class="mono" maxLength={256} value={step.condition ?? ''}
      onInput={e => patch({ condition: e.currentTarget.value || undefined })} /></Field>
    <div class="inline wrap">{[['success()', '成功时'], ['failure()', '失败时'], ['always()', '始终']].map(([value, title]) =>
      <button key={value} class="chip" aria-pressed={(step.condition || 'success()') === value} onClick={() => patch({ condition: value })}>{title}</button>)}</div>
    <p class="hint">也可用 <code>params.INPUT == "值"</code> 或 <code>!=</code> 判断已声明参数。</p>
    <div class="inline wrap"><button class="btn" onClick={add} disabled={steps.length >= 64}><Icon name="plus" />接下一步</button>
      <Reset label="移除步骤" reset={remove} /></div>
    <small class="mono">ID · {step.id}</small>
  </div>;
}

export function Launch({ snapshot, flow, start }: {
  snapshot: Snapshot; flow: Draft; start: (params: Record<string, string>) => void;
}) {
  const [params, setParams] = useState(() => Object.fromEntries(flow.params));
  const missing = new Set<string>();
  const steps = flow.steps.map(s => {
    const snippet = snapshot.snippets.find(item => item.id === s.snippetId);
    const latest = !s.snippetRevision || s.snippetRevision === snippet?.revision;
    if (snippet && latest && !snapshot.languages.includes(snippet.language)) missing.add(languageName(snippet.language));
    return <div key={s.id} class="run-plan"><strong>{s.name}</strong>
      <small>{!snippet ? '未找到片段' : latest ? `${snippet.name} · ${languageName(snippet.language)} · v${snippet.revision}` : `已固定历史版本 v${s.snippetRevision}`}</small>
    </div>;
  });
  return <div class="stack">
    <div><h3>{flow.name} · v{flow.revision}</h3><small>{snapshot.platform} · {steps.length} 步 · 并发 {flow.concurrency}</small></div>
    {flow.params.map(([key]) => <Field key={key} title={key}>
      <textarea rows={2} value={params[key]} onInput={e => setParams({ ...params, [key]: e.currentTarget.value })} />
    </Field>)}
    {!!flow.params.length && <small>仅本次运行生效，不会改动默认值。请勿填写凭据。</small>}
    <div>{steps}</div>
    {missing.size > 0 ? <p class="warning">当前实例缺少 {Array.from(missing).join('、')} 解释器，请检查后刷新。</p>
      : <p class="hint">仅使用已保存的片段。下一步在宿主核对命令并确认执行。关闭页面不会取消运行。</p>}
    <button class="btn primary" disabled={!!missing.size} onClick={() => start(params)}><Icon name="play" />预览并运行</button>
  </div>;
}
