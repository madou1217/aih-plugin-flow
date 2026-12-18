import { useCallback, useEffect, useRef, useState } from 'preact/hooks';
import { errorText } from '../api';

export type Spec = { variant: string; accelerator: string; shape: string };
export type SpecInfo = {
  key: Spec; eligible: boolean;
  memory?: { ramGb: number; deviceGb: number | null };
  price?: { cuPerHour: number; estimated: boolean };
};
export type Machine = {
  runtimeId: string; spec: Spec; version: string; owned: boolean; status: string;
  releasePolicy?: 'manual' | 'whenIdle'; releaseStatus?: string; deadline?: number;
  createdAt?: number; verifiedAt?: number; releasedAt?: number; createJob?: string; releaseJob?: string;
  autoRenew?: boolean; keepAlive?: boolean; leaseMinutes?: number; renewedAt?: number;
  keepAliveAt?: number; keepAliveError?: string;
  snapshotAt?: number; snapshotBytes?: number; snapshotState?: string; snapshotMessage?: string;
  restoreState?: string; restoreMessage?: string; renewCount?: number; recoveredAt?: number;
  renewFrom?: string; replacedBy?: string;
};
export type Kernel = { sessionId: string; runtimeId: string; kernelId: string; status: string; verifiedAt?: number };
export type Job = {
  jobId: string; action: string; status: string; message: string; createdAt: number; updatedAt: number;
  runtimeId?: string; sessionId?: string; output?: string; deadline?: number;
  artifacts?: { name: string; size: number; sha256: string; path: string }[];
};
export type Auth = { source: string; client: string; message: string };
export type Account = { id: string; scope: string; email?: string };
export type CloudStatus = {
  device: string; serverTime: number; refreshedAt?: number | null;
  capabilities: { oauth: boolean; jupyter: boolean; local: boolean; missing: string[] };
  auth: Auth;
  account: Account | null;
  accounts: Account[];
  subscription: null | { tier?: string | null; cuBalance: number | null; cuRate: number | null; assignmentsCount?: number | null };
  specs: SpecInfo[];
  runtimes: Machine[];
  sessions: Kernel[];
  jobs: Job[];
};
export const actions: Record<string, string> = {
  colabAuthorize: 'Google 授权', colabSelectAccount: '切换当前账号', colabRevoke: '撤销授权',
  colabRefresh: '同步 Colab', colabCreate: '申请实例', colabRelease: '释放实例',
  jupyterConnect: '连接内核', jupyterReconnect: '重连原会话', jupyterExecute: '执行代码',
  jupyterDisconnect: '断开会话', cloudCancel: '请求取消', cloudReconcile: '核实原作业',
  colabRenew: '自动续租重建'
};
export const labels: Record<string, string> = {
  queued: '排队中', running: '执行中', cancelling: '正在取消', cancelled: '已取消', failed: '失败',
  succeeded: '成功', unknown: '待核实', connected: '已连接', available: '已发现', allocated: '已分配',
  creating: '申请中', pending: '等待分配', released: '已释放', missing: '未找到', identityChanged: '身份有变',
  borrowed: '借用', manualRequired: '需人工处理', unverified: '未核实', ready: '就绪', disconnected: '已断开',
  expired: '已到期', armed: '等待自动释放', releasing: '正在释放', manual: '手动释放',
  starting: '启动中', connected_unverified: '待核实', replaced: '已续租替换'
};
export const specLabel = (s: Spec) => [s.variant.replace('VARIANT_', ''), s.accelerator === 'NONE' ? '' : s.accelerator,
  s.shape === 'SHAPE_HIGHMEM' ? '高内存' : '标准内存'].filter(Boolean).join(' · ');
export const dateLabel = (n?: number | null) => n ? new Date(n).toLocaleString('zh-CN', { hour12: false }) : '尚未核实';
export const active = (j: { status: string }) => ['running', 'queued', 'cancelling'].includes(j.status);

// Observe durable local receipts. Polling never initiates a network action on Colab.
export function useCloud() {
  const [data, set] = useState<CloudStatus>();
  const [loading, spin] = useState(true);
  const [busy, wait] = useState('');
  const [error, report] = useState('');
  const [networkError, offline] = useState('');
  const [selected, focus] = useState('');
  const lock = useRef(false);
  const epoch = useRef(0);
  const refresh = useCallback(async () => {
    const request = ++epoch.current;
    try {
      const next = await window.aih.call<CloudStatus>('cloudStatus', {});
      if (request !== epoch.current) return;
      if (!next?.capabilities || !Array.isArray(next.jobs) || !Array.isArray(next.accounts) || !next.auth) throw new Error('环境返回格式无效');
      set(next);
      offline('');
    } catch (e) {
      if (request === epoch.current) offline(errorText(e));
    } finally {
      if (request === epoch.current) spin(false);
    }
  }, []);
  const live = data?.jobs.some(active);
  useEffect(() => {
    let timer = 0;
    let stopped = false;
    async function watch() {
      window.clearTimeout(timer);
      if (!document.hidden) await refresh();
      if (!stopped) timer = window.setTimeout(watch, live ? 1400 : 15000);
    }
    void watch();
    document.addEventListener('visibilitychange', watch);
    return () => {
      stopped = true;
      epoch.current++;
      window.clearTimeout(timer);
      document.removeEventListener('visibilitychange', watch);
    };
  }, [live, refresh]);
  async function run(action: string, params: object = {}) {
    if (lock.current || networkError) return;
    lock.current = true;
    wait(action);
    report('');
    try {
      const receipt = await window.aih.call<{ jobId?: string }>(action, params);
      if (receipt?.jobId) focus(receipt.jobId);
    } catch (e) {
      report(`${actions[action] || action}：${errorText(e)}`);
    } finally {
      await refresh();
      lock.current = false;
      wait('');
    }
  }
  return { data, refresh, loading, error, report, networkError, run, busy, selected, focus };
}
export type Panel = ReturnType<typeof useCloud> & { data: CloudStatus };
