import { useCallback, useRef, useState } from 'preact/hooks';
import { call, errorText, type Run, type Snapshot } from './api';

export function put<T extends { id: string }>(list: T[], item: T) {
  return [item, ...list.filter(row => row.id !== item.id)];
}

// Writes never retry automatically. An ambiguous result must be reconciled by
// the user against a fresh snapshot, not by replaying the confirmation.
export function useSession() {
  const [snapshot, setSnapshot] = useState<Snapshot>();
  const [verified, setVerified] = useState<number>();
  const [busy, setBusy] = useState('');
  const [error, setError] = useState('');
  const lock = useRef(false);
  const perform = useCallback(async (label: string, work: () => Promise<void>) => {
    if (lock.current) return;
    lock.current = true;
    setError('');
    setBusy(label);
    try {
      await work();
    } catch (e) {
      setError(`${label}：${errorText(e)}`);
    } finally {
      lock.current = false;
      setBusy('');
    }
  }, []);
  const refresh = useCallback(() => perform('刷新实例', async () => {
    const data = await call('snapshot', {});
    setSnapshot(data);
    setVerified(Date.now());
  }), [perform]);
  const update = useCallback((change: (prev: Snapshot) => Snapshot) => {
    setSnapshot(prev => prev && change(prev));
  }, []);
  const updateRun = useCallback((run: Run) => {
    update(prev => ({ ...prev, runs: put(prev.runs, run).sort((a, b) => b.startedAt - a.startedAt) }));
  }, [update]);
  return { snapshot, busy, verified, error, setError, perform, refresh, update, updateRun };
}
export type Session = ReturnType<typeof useSession> & { snapshot: Snapshot };
