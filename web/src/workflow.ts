import type { Snippet, Step, Workflow } from './api';

// Rows, rather than object keys, keep empty or duplicate edits recoverable.
export type Row = [string, string];
export type Draft = Omit<Workflow, 'params'> & {
  params: Row[];
  source?: { text: string; wasDirty: boolean };
};
export const blankFlow: Workflow = { id: '', revision: 0, name: '', steps: [], params: {}, concurrency: 1 };
export const editFlow = (flow: Workflow): Draft => ({ ...flow, params: Object.entries(flow.params) });
export const documentOf = ({ source: _source, params, ...rest }: Draft): Workflow => ({
  ...rest, params: Object.fromEntries(params),
});

export function checkParams(rows: Row[]) {
  const seen = new Set<string>();
  if (rows.length > 32) throw new Error('最多可添加 32 个参数。');
  for (const [i, [key, value]] of rows.entries()) {
    if (!/^[A-Za-z_][A-Za-z0-9_]{0,63}$/.test(key)) throw new Error(`参数 ${i + 1}：用字母或下划线开头，只可含字母、数字和下划线，最长 64 位。`);
    if (seen.has(key.toUpperCase())) throw new Error(`参数 ${key} 重复，不能只用大小写区分。`);
    if (typeof value !== 'string' || value.includes('\0') || [...value].length > 2048) throw new Error(`参数 ${key} 需要字符串，最长 2048 个字符。`);
    seen.add(key.toUpperCase());
  }
  if (new TextEncoder().encode(JSON.stringify(Object.fromEntries(rows))).length > 8192) {
    throw new Error('工作流参数合计不能超过 8 KiB。');
  }
}

function record(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}
function fields(value: object, allowed: string[], prefix = '') {
  for (const key of Object.keys(value)) {
    if (!allowed.includes(key)) throw new Error(`${prefix}不支持字段 ${key}。`);
  }
}
function integer(n: unknown, min: number, max: number) {
  return typeof n === 'number' && Number.isSafeInteger(n) && n >= min && n <= max;
}
function validName(name: unknown) {
  return typeof name === 'string' && name.trim() && [...name].length <= 80;
}
function validId(id: unknown) {
  return typeof id === 'string' && /^[a-zA-Z0-9_][a-zA-Z0-9_.:-]{0,63}$/.test(id);
}

// Validate the source projection before it can replace the last editable graph.
export function validateFlow(value: unknown, original: Draft, snippets: Snippet[]): asserts value is Workflow {
  if (!record(value)) throw new Error('工作流需要 JSON 对象。');
  fields(value, ['id', 'revision', 'name', 'params', 'concurrency', 'steps']);
  if (value.id !== original.id || value.revision !== original.revision) throw new Error('不能修改工作流 id 或 revision。请用「另存副本」创建新工作流。');
  if (!validName(value.name)) throw new Error('请填写工作流名称，最多 80 个字符。');
  if (!integer(value.concurrency, 1, 8)) throw new Error('并发数应为 1 至 8 的整数。');
  if (!record(value.params)) throw new Error('params 需要键值对象。');
  checkParams(Object.entries(value.params) as Row[]);
  if (!Array.isArray(value.steps) || value.steps.length < 1 || value.steps.length > 64) throw new Error('工作流需要 1 至 64 个步骤。');
  const ids = new Set<string>();
  const library = new Map(snippets.map(s => [s.id, s]));
  for (const [i, step] of value.steps.entries()) {
    const prefix = `步骤 ${i + 1}：`;
    if (!record(step)) throw new Error(prefix + '需要步骤对象。');
    fields(step, ['id', 'name', 'needs', 'snippetId', 'snippetRevision', 'x', 'y', 'timeout', 'retries', 'condition'], prefix);
    const s = step as unknown as Step;
    if (!validId(s.id) || ids.has(s.id)) throw new Error(prefix + 'id 无效或重复。');
    ids.add(s.id);
    if (!validName(s.name)) throw new Error(prefix + '请填写名称，最多 80 个字符。');
    const snippet = library.get(s.snippetId);
    if (!snippet) throw new Error(prefix + '引用的片段不存在，请重新选择。');
    if (s.snippetRevision !== undefined && !integer(s.snippetRevision, 1, snippet.revision)) throw new Error(prefix + '片段版本无效。');
    if (![s.x, s.y].every(n => Number.isFinite(n) && Math.abs(n) <= 1e7)) throw new Error(prefix + '画布坐标无效。');
    if (!integer(s.timeout, 1, 86400)) throw new Error(prefix + '超时应为 1 至 86400 秒。');
    if (!integer(s.retries, 0, 5)) throw new Error(prefix + '重试次数应为 0 至 5 的整数。');
    if (!Array.isArray(s.needs) || !s.needs.every(validId) || new Set(s.needs).size !== s.needs.length) throw new Error(prefix + 'needs 需要不重复的步骤 ID 数组。');
    if (s.condition !== undefined) {
      if (typeof s.condition !== 'string' || s.condition.length > 256) throw new Error(prefix + '条件需要 256 字符以内的文本。');
      const expr = s.condition.trim();
      const match = /^params\.([A-Za-z_][A-Za-z0-9_]*)\s*(?:==|!=)\s*(?:"[^"\\]*"|'[^'\\]*')$/.exec(expr);
      if (expr && !/^(?:success(?:\(\))?|succeeded|true|always(?:\(\))?|failure(?:\(\))?|failed|false)$/.test(expr)
        && !(match && Object.prototype.hasOwnProperty.call(value.params, match[1]))) {
        throw new Error(prefix + '条件无效或引用了未声明的参数。');
      }
    }
  }
  levels(value.steps);
}

export function levels(steps: Step[]) {
  const children = new Map(steps.map(s => [s.id, [] as string[]]));
  const pending = new Map(steps.map(s => [s.id, s.needs.length]));
  const depth = new Map(steps.map(s => [s.id, 0]));
  const ready = steps.filter(s => !s.needs.length).map(s => s.id);
  for (const s of steps) {
    for (const dep of s.needs) {
      const list = children.get(dep);
      if (!list) throw new Error(`步骤 ${s.id} 依赖的 ${dep} 不存在。`);
      list.push(s.id);
    }
  }
  for (const id of ready) {
    for (const child of children.get(id)!) {
      depth.set(child, Math.max(depth.get(child)!, depth.get(id)! + 1));
      const count = pending.get(child)! - 1;
      pending.set(child, count);
      if (!count) ready.push(child);
    }
  }
  if (ready.length !== steps.length) throw new Error('连线会导致循环依赖，请调整上游步骤。');
  return depth;
}

export function arrange(steps: Step[]) {
  const depth = levels(steps);
  const rows = new Map<number, number>();
  return steps.map(s => {
    const column = depth.get(s.id)!;
    const row = rows.get(column) || 0;
    rows.set(column, row + 1);
    return { ...s, x: column * 276, y: row * 144 };
  });
}

export function appendStep(steps: Step[], snippet: Snippet, parent?: Step): Step {
  let n = steps.length + 1;
  while (steps.some(s => s.id === `step_${n}`)) n++;
  const x = parent ? parent.x + 276 : 0;
  let y = parent?.y ?? 0;
  while (steps.some(s => Math.abs(s.x - x) < 224 && Math.abs(s.y - y) < 112)) y += 144;
  return {
    id: `step_${n}`, name: snippet.name, needs: parent ? [parent.id] : [], snippetId: snippet.id,
    x, y, timeout: 300, retries: 0,
  };
}
