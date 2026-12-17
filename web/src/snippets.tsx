import { useState } from 'preact/hooks';
import { call, type Language, type Snippet } from './api';
import type { Documents } from './documents';
import { Icon } from './icons';
import { matches } from './inspector';
import { put, type Session } from './session';
import { Editor, Field, LanguageMark, languageName, languages, Reset, Revision, Search } from './ui';

export const blankSnippet: Snippet = { id: '', revision: 0, name: '', language: 'python', code: '', tags: [] };
export const editSnippet = (item: Snippet) => ({ ...item, labels: item.tags.join('，') });
type SnippetDraft = ReturnType<typeof editSnippet>;
export type SnippetDocs = Documents<Snippet, SnippetDraft>;
const tags = (labels: string) => labels.split(/[,，]/).map(t => t.trim()).filter(Boolean);
const paramSyntax: Record<Language, string> = {
  python: 'os.environ["FLOW_PARAM_INPUT"]', shell: '"$FLOW_PARAM_INPUT"', powershell: '$env:FLOW_PARAM_INPUT',
};

export function Snippets({ docs, session, attach, blocked, target }: {
  docs: SnippetDocs; session: Session; attach: (snippet: Snippet) => void; blocked: string; target: string;
}) {
  const { snapshot, perform, update } = session;
  const { current: draft, persisted, dirty, stale } = docs;
  const [query, search] = useState('');
  const [compare, setCompare] = useState(false);
  const supported = snapshot.languages.includes(draft.language);
  const bytes = new TextEncoder().encode(draft.code).length;
  const options = Array.from(docs.options, ([id]) => {
    const d = docs.drafts.get(id);
    const item = d ? { ...d, tags: tags(d.labels) } : snapshot.snippets.find(s => s.id === id) ?? draft;
    return { id, item };
  });
  const results = options.filter(({ item }) => matches(item, query));
  function change(patch: Partial<SnippetDraft>) {
    docs.change({ ...draft, ...patch });
  }
  function save(add: boolean) {
    if (!dirty && persisted) {
      if (add) attach(persisted);
      return;
    }
    void perform('保存片段', async () => {
      const { labels, ...doc } = draft;
      if (!doc.name.trim()) throw new Error('请填写片段名称。');
      if (!doc.code.trim()) throw new Error('请先输入脚本。');
      if (bytes > 32768) throw new Error('脚本不能超过 32 KiB。');
      const list = tags(labels);
      if (list.length > 32 || list.some(t => [...t].length > 40)) throw new Error('最多 32 个标签，每个不超过 40 个字符。');
      const saved = await call('saveSnippet', { ...doc, tags: list });
      update(prev => ({ ...prev, snippets: put(prev.snippets, saved) }));
      docs.clear(saved.id);
      setCompare(false);
      search('');
      if (add) attach(saved);
    });
  }
  return <div class="page split-page snippets">
    <aside class="catalog">
      <div class="row"><h2>片段库 <small>{snapshot.snippets.length}</small></h2>
        <button class="btn tinted" onClick={() => { docs.create(); setCompare(false); search(''); }}><Icon name="plus" />新建片段</button></div>
      <Search value={query} placeholder="名称、标签或语言" change={search} />
      <div class="choices">{results.map(({ id, item }) => <button key={id} class="choice" aria-pressed={docs.key === id}
        onClick={() => { docs.select(id); setCompare(false); }}>
        <LanguageMark language={item.language} /><span class="grow"><strong class="truncate">{item.name || '未命名片段'}</strong>
          <small class="truncate">{languageName(item.language)} · {item.id ? `v${item.revision}` : '新建'}{docs.drafts.has(id) && ' · 未保存'}</small>
          {!!item.tags.length && <small class="truncate">{item.tags.map(t => `#${t}`).join(' ')}</small>}</span>
      </button>)}{!results.length && <p class="muted">没有匹配的片段</p>}</div>
    </aside>
    <section class="sheet snippet-edit" key={docs.key}>
      <div class="row wrap"><h3><Icon name="snippet" />片段编辑 <Revision revision={draft.revision} dirty={dirty} /></h3>
        <div class="inline wrap">
          {draft.id && <button class="btn quiet" onClick={() => { docs.create({ ...draft, name: `${draft.name.slice(0, 75)} 副本` }); setCompare(false); }}>另存副本</button>}
          {dirty && <Reset label="放弃草稿" reset={() => { docs.clear(); setCompare(false); }} />}
        </div></div>
      {stale && <span role="status" class="warning">实例版本已变更。已保留草稿，请对比后另存副本，或放弃草稿。</span>}
      <div class="snippet-fields">
        <Field title="片段名称"><input value={draft.name} placeholder="为脚本命名" maxLength={80} onInput={e => change({ name: e.currentTarget.value })} /></Field>
        <Field title="脚本语言"><select value={draft.language} onChange={e => change({ language: e.currentTarget.value as Language })}>
          {Object.entries(languages).map(([id, name]) => <option key={id} value={id}>{name}{snapshot.languages.includes(id) ? '' : ' · 不可用'}</option>)}
        </select></Field>
        <Field title="标签"><input value={draft.labels} placeholder="用逗号分隔" onInput={e => change({ labels: e.currentTarget.value })} /></Field>
      </div>
      <div class="row wrap"><h3><Icon name="terminal" />{languageName(draft.language)} <small class={bytes > 32768 ? 'danger-text' : ''}>UTF-8 · {bytes.toLocaleString()} B / 32 KiB</small></h3>
        {persisted && dirty && <button class="chip" aria-pressed={compare} onClick={() => setCompare(!compare)}>{compare ? '结束对比' : `对比 v${persisted.revision}`}</button>}
      </div>
      <div class={`code-area ${compare && persisted && dirty ? 'compare' : ''}`}>
        {compare && persisted && dirty && <div class="code-pane"><small>实例 v{persisted.revision} · {languageName(persisted.language)}</small><Editor label="已保存脚本" value={persisted.code} /></div>}
        <div class="code-pane">{compare && persisted && dirty && <small>当前草稿</small>}
          <Editor label="脚本代码" value={draft.code} placeholder="输入或粘贴脚本，保存不会执行。" change={code => change({ code })} /></div>
      </div>
      <p class="hint">{!supported && <span class="warning">实例无此解释器，可编辑但无法运行。 </span>}
        读取参数 INPUT：<code>{paramSyntax[draft.language]}</code> · 工作目录 <code>FLOW_WORK_DIR</code> · 产物目录 <code>FLOW_ARTIFACT_DIR</code>。请勿写入凭据。</p>
      <div class="row wrap"><span class="muted truncate">{blocked || `加入：${target || '未命名工作流'}`}</span>
        <div class="inline wrap">
          <button class="btn" disabled={!dirty || stale} onClick={() => save(false)}><Icon name="save" />保存片段</button>
          <button class="btn primary" disabled={!!blocked || stale || (!dirty && !persisted)} onClick={() => save(true)}>
            <Icon name="plus" />{dirty ? '保存并加入工作流' : '加入工作流'}
          </button>
        </div></div>
    </section>
  </div>;
}
