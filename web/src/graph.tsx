import type { JSX } from 'preact';
import { useLayoutEffect, useRef, useState } from 'preact/hooks';
import { Icon } from './icons';
import { IconButton, languageName, LanguageMark } from './ui';
import type { Snippet, Step } from './api';

const width = 204, height = 94, padding = 38;
type Point = { x: number; y: number };
type Camera = Point & { scale: number };
type Gesture = { pointer: number; origin: Point; base: Point; kind: 'pan' | 'move' | 'link'; id?: string };
type Pointer = JSX.TargetedPointerEvent<HTMLElement>;
type GraphProps = {
  steps: Step[]; snippets: Snippet[]; selected: string; select: (id: string) => void;
  move: (id: string, point: Point) => void; link: (from: string, to: string) => void;
  layout: () => void;
};

function fit(el: HTMLElement, steps: Step[], focus: string): Camera {
  const left = Math.min(...steps.map(s => s.x));
  const top = Math.min(...steps.map(s => s.y));
  const dx = Math.max(...steps.map(s => s.x)) - left + width;
  const dy = Math.max(...steps.map(s => s.y)) - top + height;
  const w = el.clientWidth, h = el.clientHeight - 48;
  const scale = Math.max(.5, Math.min(1, (w - 2 * padding) / dx, (h - 2 * padding) / dy));
  const node = steps.find(s => s.id === focus) || steps[0];
  return {
    scale,
    x: dx * scale > w ? w / 2 - (node.x + width / 2) * scale : (w - dx * scale) / 2 - left * scale,
    y: dy * scale > h ? h / 2 - (node.y + height / 2) * scale : (h - dy * scale) / 2 - top * scale,
  };
}

function path(a: Point, b: Point) {
  const bend = Math.max(42, Math.abs(b.x - a.x) * .45);
  if (a.x < b.x) return `M${a.x},${a.y} C${a.x + bend},${a.y} ${b.x - bend},${b.y} ${b.x},${b.y}`;
  const mid = Math.abs(b.y - a.y) < height + 18 ? Math.min(a.y, b.y) - height : (a.y + b.y) / 2;
  return `M${a.x},${a.y} C${a.x + 42},${a.y} ${a.x + 42},${mid} ${a.x},${mid}
    L${b.x},${mid} C${b.x - 42},${mid} ${b.x - 42},${b.y} ${b.x},${b.y}`;
}

const outlet = (s: Step) => ({ x: s.x + width + 7, y: s.y + height / 2 });
const inlet = (s: Step) => ({ x: s.x - 7, y: s.y + height / 2 });

export function Graph({ steps, snippets, selected, select, move, link, layout }: GraphProps) {
  const surface = useRef<HTMLDivElement>(null);
  const gesture = useRef<Gesture | null>(null);
  const dragged = useRef(false);
  const [camera, setCamera] = useState<Camera>({ x: 0, y: 0, scale: 1 });
  const [wire, setWire] = useState('');
  const [end, setEnd] = useState<Point>();
  const [moving, setMoving] = useState<(Point & { id: string })>();
  const [layoutId, setLayoutId] = useState(0);
  const scene = steps.map(s => moving?.id === s.id ? { ...s, ...moving } : s);
  const byId = new Map(scene.map(s => [s.id, s]));
  const source = byId.get(wire);
  const { scale, x, y } = camera;
  const latest = useRef({ steps, selected });
  latest.current = { steps, selected };
  useLayoutEffect(() => {
    const el = surface.current!;
    const center = () => setCamera(fit(el, latest.current.steps, latest.current.selected));
    center();
    const observer = new ResizeObserver(center);
    observer.observe(el);
    return () => observer.disconnect();
  }, [steps.length, layoutId]);

  function zoom(delta: number) {
    const el = surface.current!;
    const next = Math.min(1.6, Math.max(.3, Math.round((scale + delta) * 100) / 100));
    setCamera({ scale: next, x: x + (el.clientWidth / 2 - x) * (1 - next / scale),
      y: y + (el.clientHeight / 2 - y) * (1 - next / scale) });
  }
  function begin(e: Pointer, kind: Gesture['kind'], step?: Step) {
    if (e.button !== 0 || !e.isPrimary) return;
    e.stopPropagation();
    dragged.current = false;
    if (kind === 'move' && source) return;
    if (kind === 'link') setWire(step!.id === wire ? '' : step!.id);
    e.currentTarget.setPointerCapture(e.pointerId);
    gesture.current = { kind, pointer: e.pointerId, origin: { x: e.clientX, y: e.clientY }, base: step ?? camera, id: step?.id };
  }
  function drag(e: Pointer) {
    const g = gesture.current;
    if (!g || g.pointer !== e.pointerId) return;
    const dx = e.clientX - g.origin.x, dy = e.clientY - g.origin.y;
    if (Math.abs(dx) + Math.abs(dy) < 3) return;
    if (g.kind === 'pan') setCamera({ x: g.base.x + dx, y: g.base.y + dy, scale });
    if (g.kind === 'move') setMoving({ id: g.id!, x: Math.round(g.base.x + dx / scale), y: Math.round(g.base.y + dy / scale) });
    if (g.kind === 'link') {
      const rect = surface.current!.getBoundingClientRect();
      setEnd({ x: (e.clientX - rect.left - x) / scale, y: (e.clientY - rect.top - y) / scale });
    }
  }
  function clear() {
    gesture.current = null;
    setMoving(undefined);
    setEnd(undefined);
  }
  function finish(e: Pointer) {
    const g = gesture.current;
    if (!g || g.pointer !== e.pointerId) return;
    if (moving && g.kind === 'move') {
      // A pointer click follows a drag in Edge. Do not open the inspector and
      // recenter the graph when the user only intended to move a node.
      dragged.current = true;
      move(moving.id, { x: moving.x, y: moving.y });
    }
    if (end && g.kind === 'link' && source) {
      const target = document.elementFromPoint(e.clientX, e.clientY)?.closest<HTMLElement>('[data-step]')?.dataset.step;
      if (target && target !== wire) {
        link(wire, target);
        setWire('');
      }
    }
    if (g.kind === 'pan' && Math.abs(e.clientX - g.origin.x) + Math.abs(e.clientY - g.origin.y) < 3) {
      setWire('');
      select('');
    }
    clear();
  }
  function choose(id: string) {
    if (source) {
      if (wire !== id) link(wire, id);
      setWire('');
    } else select(id);
  }
  return <div class="graph" ref={surface} onPointerDown={e => begin(e, 'pan')} onPointerMove={drag}
    onPointerUp={finish} onPointerCancel={() => { clear(); setWire(''); }}
    onKeyDown={e => { if (e.key === 'Escape') { clear(); setWire(''); } }}>
    <div class="world" style={{ transform: `translate(${x}px, ${y}px) scale(${scale})` }}>
      <svg class="wires" aria-hidden="true" width="1" height="1">
        {scene.map(to => to.needs.map(id => {
          const from = byId.get(id)!;
          const port = inlet(to);
          return <g key={`${id}/${to.id}`} class={selected === id || selected === to.id ? 'lit' : ''}>
            <path d={path(outlet(from), port)} />
            <path d={`M${port.x - 6} ${port.y - 4}l6 4-6 4`} />
          </g>;
        }))}
        {end && source && <path class="rubber" d={path(outlet(source), end)} />}
      </svg>
      {scene.map((s, index) => {
        const snippet = snippets.find(t => t.id === s.snippetId);
        const active = s.id === selected || s.id === wire;
        return <div data-step={s.id} key={s.id} class={`node ${active ? 'active' : ''} ${source && s.id !== wire ? 'target' : ''}`}
          style={{ transform: `translate(${s.x}px, ${s.y}px)`, width, height }}>
          <button class="node-body" title={`${s.name} · ${s.id}（方向键微调位置）`} aria-pressed={s.id === selected}
            onPointerDown={e => begin(e, 'move', s)} onClick={e => {
              if (!dragged.current || e.detail === 0) choose(s.id);
            }}
            onKeyDown={e => {
              const vector = new Map([['ArrowLeft', [-8, 0]], ['ArrowRight', [8, 0]], ['ArrowUp', [0, -8]], ['ArrowDown', [0, 8]]]).get(e.key);
              if (vector) { e.preventDefault(); move(s.id, { x: s.x + vector[0], y: s.y + vector[1] }); }
            }}>
            <span class="node-title"><LanguageMark language={snippet?.language} />
              <span class="grow"><strong class="truncate">{s.name || '未命名步骤'}</strong>
                <small class="truncate">{snippet ? `${languageName(snippet.language)} · ${s.snippetRevision ? `固定 v${s.snippetRevision}` : `跟随 v${snippet.revision}`}` : '未找到片段'}</small></span></span>
            <span class="node-meta"><span class="mono">{String(index + 1).padStart(2, '0')}</span>
              {!!s.condition && <Icon name="branch" size={13} />}<span class="spacer" /><Icon name="clock" size={13} />{s.timeout}s
              {s.retries > 0 && ` · 重试 ${s.retries}`}</span>
          </button>
          <button class="port" aria-pressed={wire === s.id} title={`从「${s.name}」连线：拖至或点选下游步骤`}
            aria-label={`从${s.name}连线`} onPointerDown={e => begin(e, 'link', s)}
            onClick={e => { if (e.detail === 0) setWire(wire === s.id ? '' : s.id); }}><Icon name="plus" size={13} /></button>
        </div>;
      })}
    </div>
    {source && <div role="status" class="wire-hint" onPointerDown={e => e.stopPropagation()}>
      <Icon name="link" /><span class="truncate">从「{source.name}」连接至…</span><IconButton title="取消连线" icon="x" onClick={() => setWire('')} />
    </div>}
    <div class="graph-tools" onPointerDown={e => e.stopPropagation()}>
      <IconButton title="缩小" icon="minus" disabled={scale <= .3} onClick={() => zoom(-.1)} />
      <span class="mono">{Math.round(scale * 100)}%</span>
      <IconButton title="放大" icon="plus" disabled={scale >= 1.6} onClick={() => zoom(.1)} />
      <IconButton title="适应画布" icon="fit" onClick={() => setLayoutId(layoutId + 1)} />
      <button class="btn quiet" onClick={() => { layout(); setLayoutId(layoutId + 1); }}><Icon name="layout" />自动布局</button>
    </div>
  </div>;
}
