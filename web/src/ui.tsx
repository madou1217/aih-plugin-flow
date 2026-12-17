import type { ComponentChildren, JSX } from 'preact';
import { useEffect, useRef, useState } from 'preact/hooks';
import { Icon, type IconName } from './icons';
import type { Language } from './api';

export const languages: Record<Language, string> = { python: 'Python', shell: 'Shell', powershell: 'PowerShell' };
export const languageName = (id: string) => languages[id as Language] || id;
export function LanguageMark({ language }: { language?: Language }) {
  return <span aria-hidden="true" class={`language-mark ${language}`}>{language === 'python' ? 'Py' : language === 'powershell' ? 'PS' : language === 'shell' ? '>_' : '?'}</span>;
}
export function IconButton({ icon, title, ...props }: JSX.ButtonHTMLAttributes<HTMLButtonElement> & { icon: IconName; title: string }) {
  return <button type="button" class="icon-btn" title={title} aria-label={title} {...props}><Icon name={icon} /></button>;
}
export function Field({ title, children }: { title: string; children: ComponentChildren }) {
  return <label class="field"><span>{title}</span>{children}</label>;
}
export function InlineError({ children, dismiss }: { children: ComponentChildren; dismiss?: () => void }) {
  return <div role="alert" class="inline-error"><Icon name="warn" /><span>{children}</span>
    {dismiss && <IconButton title="关闭提示" icon="x" onClick={dismiss} />}</div>;
}
export function Search({ value, placeholder, change }: { value: string; placeholder: string; change: (v: string) => void }) {
  return <label class="search"><Icon name="search" />
    <input type="search" aria-label={placeholder} placeholder={placeholder} value={value} onInput={e => change(e.currentTarget.value)} />
  </label>;
}
export function Reset({ label, reset }: { label: string; reset: () => void }) {
  const [armed, arm] = useState(false);
  return armed ? <span class="inline"><button type="button" class="btn danger" onClick={() => { arm(false); reset(); }}>确认{label}</button>
    <IconButton icon="x" title="保留草稿" onClick={() => arm(false)} /></span>
    : <button type="button" class="btn quiet" onClick={() => arm(true)}>{label}</button>;
}
export function Revision({ revision, dirty }: { revision: number; dirty: boolean }) {
  return <span class={`tag ${dirty ? 'pending' : ''}`}>{revision ? `v${revision}` : '新建'}{dirty ? ' · 未保存' : ''}</span>;
}
export function useNarrow() {
  const [narrow, set] = useState(() => matchMedia('(max-width: 760px)').matches);
  useEffect(() => {
    const media = matchMedia('(max-width: 760px)');
    const resize = () => set(media.matches);
    media.addEventListener('change', resize);
    return () => media.removeEventListener('change', resize);
  }, []);
  return narrow;
}

export function Editor({ label, value, change, placeholder }: {
  label: string; value: string; change?: (value: string) => void; placeholder?: string;
}) {
  const gutter = useRef<HTMLDivElement>(null);
  const count = value.split('\n').length;
  return <div class="editor">
    <div class="line-nos" aria-hidden="true" ref={gutter}>{Array.from({ length: count }, (_, i) => i + 1).join('\n')}</div>
    <textarea spellcheck={false} autoCapitalize="off" autoComplete="off" wrap="off" aria-label={label}
      readOnly={!change} value={value} placeholder={placeholder}
      onScroll={e => { if (gutter.current) gutter.current.scrollTop = e.currentTarget.scrollTop; }}
      onInput={e => change?.(e.currentTarget.value)}
      onKeyDown={e => {
        if (e.key !== 'Tab' || e.shiftKey || !change) return;
        e.preventDefault();
        const input = e.currentTarget;
        input.setRangeText('  ', input.selectionStart, input.selectionEnd, 'end');
        change(input.value);
      }} />
  </div>;
}
