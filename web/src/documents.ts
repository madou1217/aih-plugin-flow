import { useRef, useState } from 'preact/hooks';

type Document = { id: string; name: string; revision: number };

// Only modified documents live here. A snapshot can advance clean documents,
// but never replaces a local draft or its optimistic concurrency token.
export function useDocuments<T extends Document, D extends Document>(saved: T[], blank: T, edit: (doc: T) => D) {
  const [key, select] = useState(saved[0]?.id || '~0');
  const serial = useRef(0);
  const [drafts, setDrafts] = useState(new Map<string, D>());
  const persisted = saved.find(doc => doc.id === key);
  const current = drafts.get(key) ?? edit(persisted || blank);
  const dirty = drafts.has(key);
  const stale = !!current.id && current.revision !== persisted?.revision;
  const options = new Map<string, Document>(saved.map(doc => [doc.id, doc]));
  for (const [id, draft] of drafts) options.set(id, draft);
  options.set(key, current);

  function change(next: D) {
    setDrafts(prev => new Map(prev).set(key, next));
  }
  function create(copy?: D) {
    const id = `~${++serial.current}`;
    if (copy) setDrafts(prev => new Map(prev).set(id, { ...copy, id: '', revision: 0 }));
    select(id);
  }
  function clear(selectId?: string) {
    setDrafts(prev => {
      const next = new Map(prev);
      next.delete(key);
      return next;
    });
    select(selectId ?? persisted?.id ?? saved[0]?.id ?? '~0');
  }
  return { key, current, persisted, dirty, stale, drafts, options, change, create, clear, select };
}

export type Documents<T extends Document, D extends Document> = ReturnType<typeof useDocuments<T, D>>;
