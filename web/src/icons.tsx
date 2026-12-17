// Single stroke icons inherit the control's text colour in both themes.
const paths = {
  graph: 'M3 4h6v6H3zM15 14h6v6h-6zM9 7h6q3 0 3 3v4M6 10v4q0 3 3 3h6',
  list: 'M8 6h13M8 12h13M8 18h13M3 6h.6M3 12h.6M3 18h.6',
  source: 'm7 7-5 5 5 5m10-10 5 5-5 5M14 4l-4 16',
  snippet: 'M9 3h9q2 0 2 2v14q0 2-2 2H6q-2 0-2-2V5q0-2 2-2h3ZM8 8l3 3-3 3m5 1h3',
  runs: 'M3 11a9 9 0 1 1 2 7m-2-7V5m0 6h6m3-4v6l3 2',
  clock: 'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0M12 7v5l3 2',
  cloud: 'M7 19a5 5 0 1 1 .6-10A6 6 0 0 1 19 11a4 4 0 0 1-1 8z',
  desktop: 'M4 4h16q2 0 2 2v9q0 2-2 2H4q-2 0-2-2V6q0-2 2-2ZM12 17v4m-5 0h10',
  refresh: 'M20 10A8 8 0 0 0 6 6L3 9m0-5v5h5M4 14a8 8 0 0 0 14 4l3-3m0 5v-5h-5',
  play: 'M6 5q0-2 2-1L20 11q1.5 1 0 2L8 20q-2 1-2-1Z',
  stop: 'M6 6h12v12H6z',
  save: 'M4 3h12l5 5v12a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1ZM7 3v6h9V3M7 21v-7h10v7',
  plus: 'M5 12h14M12 5v14', minus: 'M5 12h14',
  x: 'M6 6l12 12M6 18 18 6', check: 'm4 12 5 5L20 6',
  right: 'm9 6 6 6-6 6', left: 'm15 6-6 6 6 6',
  link: 'm10 8 3-3a4 4 0 1 1 6 6l-3 3M8 10l-3 3a4 4 0 0 0 6 6l3-3M9 15l6-6',
  layout: 'M3 9h6v6H3zM15 3h6v6h-6zM15 15h6v6h-6zM9 12h3m3-6h-3v12h3',
  fit: 'M3 9V4h5m8 0h5v5m0 6v5h-5m-8 0H3v-5M9 9h6v6H9z',
  sliders: 'M3 7h4m4 0h10M3 17h10m4 0h4M7 5h4v4H7zm6 10h4v4h-4z',
  trash: 'M3 6h18M9 6V3h6v3M6 6l1 15h10l1-15M10 10v7m4-7v7',
  search: 'M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0m-2 5 6 6',
  warn: 'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M12 7v6m0 3v.3',
  terminal: 'm4 5 7 7-7 7m9 0h7',
  box: 'M12 2 3 7v10l9 5 9-5V7zM3 7l9 5 9-5M12 12v10M7.5 4.5l9 5',
  copy: 'M8 8h12v13H8zM4 17V4h12',
  params: 'M9 3Q6 3 6 6v3q0 3-3 3 3 0 3 3v3q0 3 3 3m6-18q3 0 3 3v3q0 3 3 3-3 0-3 3v3q0 3-3 3',
  branch: 'M8 6a2 2 0 1 1-4 0 2 2 0 1 1 4 0Zm12 1a2 2 0 1 1-4 0 2 2 0 1 1 4 0ZM8 18a2 2 0 1 1-4 0 2 2 0 1 1 4 0ZM6 8v8M6 14q12 0 12-5',
  edit: 'M4 15 16 3l5 5L9 20l-6 1zM14 5l5 5',
  spinner: 'M21 12a9 9 0 0 0-9-9M3 12a9 9 0 0 0 9 9',
};

export type IconName = keyof typeof paths;
export function Icon({ name, size = 16 }: { name: IconName; size?: number }) {
  return <svg aria-hidden="true" width={size} height={size} viewBox="0 0 24 24" fill="none"
    stroke="currentColor" strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round"
    class={name === 'spinner' ? 'spin' : undefined}><path d={paths[name]} /></svg>;
}
