export type Language = 'shell' | 'powershell' | 'python';
export interface Snippet {
  id: string;
  revision: number;
  name: string;
  language: Language;
  code: string;
  tags: string[];
}
export interface Step {
  id: string;
  name: string;
  needs: string[];
  snippetId: string;
  snippetRevision?: number;
  x: number;
  y: number;
  timeout: number;
  retries: number;
  condition?: string;
}
export interface Workflow {
  id: string;
  revision: number;
  name: string;
  steps: Step[];
  params: Record<string, string>;
  concurrency: number;
}
export interface Run {
  id: string;
  name: string;
  workflowId: string;
  status: string;
  startedAt: number;
  endedAt?: number;
  steps: { id: string; name: string; status: string; exitCode?: number }[];
  artifacts: { name: string; size: number; sha256: string }[];
}
export interface Snapshot {
  snippets: Snippet[];
  workflows: Workflow[];
  runs: Run[];
  platform: string;
  languages: string[];
}
export interface RunEvent {
  seq: number;
  stepId: string;
  message: string;
  at: number;
}

type Actions = {
  snapshot: [Record<string, never>, Snapshot];
  saveSnippet: [Snippet, Snippet];
  saveWorkflow: [Workflow, Workflow];
  start: [{ workflowId: string; revision: number; params: Workflow['params'] }, Run];
  cancel: [{ runId: string }, Run];
  events: [{ runId: string; after: number }, { events: RunEvent[]; run: Run }];
};

declare global {
  interface Window {
    aih: { call<T>(action: string, params?: object): Promise<T> };
  }
}

export async function call<K extends keyof Actions>(name: K, params: Actions[K][0]) {
  if (!window.aih?.call) throw new Error('宿主通道未连接，请从插件管理重新打开 Flow。');
  if (new TextEncoder().encode(JSON.stringify(params)).length > 256 * 1024) {
    throw new Error('参数超过 256 KiB，请缩小内容后再试。');
  }
  return window.aih.call<Actions[K][1]>(name, params);
}

export function errorText(error: unknown): string {
  if (error && typeof error === 'object' && 'message' in error) return String(error.message);
  return String(error || '未收到结果，请刷新核对实例状态。');
}
