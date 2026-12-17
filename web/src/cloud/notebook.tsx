import { useState } from 'preact/hooks';
import type { Snippet } from '../api';
import { Icon } from '../icons';
import { Editor, Field } from '../ui';
import { active, dateLabel, labels, type Panel } from './controller';

const probe = `import platform, shutil, subprocess
print(platform.python_version(), platform.machine())
print('Disk free:', shutil.disk_usage('.').free // 2**30, 'GiB')
if shutil.which('nvidia-smi'):
    subprocess.run(['nvidia-smi', '--query-gpu=name,memory.total,memory.free', '--format=csv'], check=True)
else:
    print('未发现 NVIDIA 设备工具')`;

export function Notebook({ panel, snippets }: { panel: Panel; snippets: Snippet[] }) {
  const { data, run } = panel;
  const [selected, select] = useState('');
  const [code, edit] = useState('');
  const [template, choose] = useState('');
  const sources = [{ id: 'probe', name: '检查 Python / GPU / 磁盘', code: probe },
    ...snippets.filter(item => item.language === 'python').map(item => ({ ...item, name: `${item.name} · v${item.revision}` }))];
  const session = data.sessions.find(s => s.sessionId === selected);
  const using = !!session && data.jobs.some(j => active(j) && j.sessionId === session.sessionId);
  const unresolved = !!session && data.jobs.some(j => j.status === 'unknown' && j.sessionId === session.sessionId);
  const canRun = !!session && session.status === 'connected' && !using && !unresolved && !!code.trim();
  const local = data.sessions.find(s => s.runtimeId === 'local');
  return <section class="sheet">
    <div class="row wrap"><h2><Icon name="terminal" />Python 内核</h2>
      <span class="tag">会话 {data.sessions.length}</span></div>
    {!data.sessions.length && <p class="hint">在运行时选择「连接内核」。每次执行前请核对会话与完整代码，断开会话不代表释放实例。</p>}
    {data.sessions.map(s => <div class="row wrap" key={s.sessionId}>
      <button class="choice grow" aria-pressed={selected === s.sessionId} onClick={() => select(s.sessionId)}>
        <span class="grow"><strong>{s.runtimeId === 'local' ? '自管 Jupyter' : s.runtimeId}</strong>
          <small>内核 {s.kernelId.slice(0, 10)} · 会话 {s.sessionId.slice(0, 10)} · {labels[s.status] || s.status}
            {s.verifiedAt ? ` · 核实于 ${dateLabel(s.verifiedAt)}` : ''}</small></span>
        {selected === s.sessionId && <Icon name="check" />}
      </button>
      <button class="btn quiet" title="仅核实原会话、独占内核和通道，不重放代码"
        disabled={data.jobs.some(j => active(j) && j.sessionId === s.sessionId)}
        onClick={() => run('jupyterReconnect', { sessionId: s.sessionId })}>重连原会话</button>
      <button class="btn quiet" disabled={data.jobs.some(j => active(j) && j.sessionId === s.sessionId)}
        onClick={() => run('jupyterDisconnect', { sessionId: s.sessionId })}>断开</button>
    </div>)}
    <div class="cloud-source">
      <Field title="从片段载入 · 不自动执行"><select value={template} onChange={e => choose(e.currentTarget.value)}>
        <option value="">选择 Python 片段</option>
        {sources.map(s => <option key={s.id} value={s.id}>{s.name}</option>)}</select></Field>
      <button class="btn" disabled={!template} onClick={() => {
        const source = sources.find(s => s.id === template);
        if (source) edit(code ? `${code}\n${source.code}` : source.code);
      }}><Icon name="plus" />{code ? '追加' : '载入'}</button>
    </div>
    <Editor label="内核代码" value={code} change={edit} placeholder="输入 Python 代码，不要粘贴凭据" />
    <div class="row wrap"><button class="btn primary" disabled={!canRun} onClick={() => session && run('jupyterExecute', { sessionId: session.sessionId, code })}>
      <Icon name="play" />预览执行</button>
      <small>{session ? `目标 · ${session.runtimeId} / ${session.kernelId.slice(0, 10)}` : '请先选定会话'}
        {using ? ' · 原会话有任务进行中' : unresolved ? ' · 原作业待核实，请先核实' : ''}</small></div>
    {data.capabilities.local && !local && <div><button class="btn quiet" onClick={() => run('jupyterConnect', { runtimeId: 'local' })}>
      <Icon name="link" />连接自管 Jupyter</button></div>}
    <p class="hint">重连只核实原会话身份、独占内核与通道，不重放代码；断线后不会自动重复执行。关闭页面不会取消作业或断开内核。</p>
  </section>;
}
