const symbols = {
  home: 'M3 10 12 3l9 7v11h-6v-7H9v7H3Z',
  search: 'M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0ZM15 15l6 6',
  folder: 'M3 5h7l2 3h9v12H3Z',
  status: 'M5 5h14v14H5ZM9 9h6v6H9ZM9 2v3m6-3v3M9 19v3m6-3v3M2 9h3m-3 6h3M19 9h3m-3 6h3',
  fifo: 'M2 16h5V8h5v8h5V8h5',
  compare: 'M8 3v17m-4-4 4 4 4-4M16 21V4l-4 4m4-4 4 4',
  evidence: 'M5 2h9l5 5v15H5ZM13 2v6h6M9 12h6m-6 4h4',
  saved: 'M6 3h12v18l-6-5-6 5Z',
  workspace: 'M3 3h7v7H3Zm11 0h7v7h-7ZM3 14h7v7H3Zm11 0h7v7h-7Z',
  lock: 'M5 10h14v11H5Zm3 0V7a4 4 0 1 1 8 0v3m-4 4v3',
  theme: 'M17 12a5 5 0 1 1-10 0 5 5 0 1 1 10 0ZM12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M5 19l1.5-1.5m11-11L19 5',
  layout: 'M2 4h20v16H2ZM15 4v16',
  down: 'm6 9 6 6 6-6', left: 'm15 5-7 7 7 7', right: 'm9 5 7 7-7 7',
  close: 'm6 6 12 12M6 18 18 6', plus: 'M12 4v16M4 12h16', menu: 'M3 6h18M3 12h18M3 18h18',
  check: 'm4 12 5 5L20 6', arrow: 'M3 12h17m-7-7 7 7-7 7',
  filter: 'M2 4h20l-8 9v8l-4-3v-5Z',
  alert: 'M12 3 2 21h20ZM12 10v4m0 3v.3',
}
export type SymbolName = keyof typeof symbols

export function Icon({ name, size = 18 }: { name: SymbolName; size?: number }) {
  return <svg aria-hidden="true" width={size} height={size} viewBox="0 0 24 24" fill="none"
    stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round"><path d={symbols[name]} /></svg>
}

export function Mark() {
  return <svg aria-hidden="true" width="36" height="28" viewBox="0 0 36 28">
    <path fill="#ff8a17" d="M0 1h11l6 9-5 8Z" />
    <path fill="#f56516" d="M25 1h11L17 27l-4-7Z" />
    <path fill="#d84c06" d="m13 20 7-2-3 9Z" />
  </svg>
}

// Decorative traces are kept separate from the measured FIFO signals.
export function Circuit() {
  return <svg className="vf-circuit" viewBox="0 0 420 248" fill="none" aria-hidden="true">
    {[0, 180].map(rotation => <g key={rotation} transform={'rotate(' + rotation + ' 210 124)'}>
      {['M162 92H140L91 43H40L13 16','M162 108H103L81 86H29','M162 124H12',
        'M162 140H90L45 185H19','M162 156H119L89 186H74','M178 76V57L140 19',
        'M194 76V31L175 12','M210 76V22','M226 76V49L267 8','M242 76V61L269 34H301L322 13'].map((path, i) =>
        <path key={path} d={path} stroke="currentColor" opacity={i % 3 ? '.55' : '.86'} strokeWidth="1.5" />)}
      {[[13,16],[29,86],[12,124],[19,185],[74,186],[140,19],[175,12],[210,22],[267,8],[322,13]].map(([x,y],i) =>
        <circle key={i} cx={x} cy={y} r="4.5" stroke={i%5 === 1 ? 'var(--orange)' : 'currentColor'} fill="var(--panel)" strokeWidth="2.5" />)}
      {[0,1,2,3,4].map(i => <path key={i} d={'M147 ' + (92+i*16) + 'h15M'+(178+i*16)+' 61v15'} stroke="currentColor" strokeWidth="4" />)}
    </g>)}
    <rect x="162" y="76" width="96" height="96" rx="12" fill="var(--panel)" stroke="currentColor" strokeWidth="4" />
    <g transform="translate(185 104) scale(1.4)"><Mark /></g>
  </svg>
}
