import { useId, useState } from 'react'
import type { KeyboardEvent, ReactNode } from 'react'
import type { Tab, ViewProps } from '../types'

const marks = {
  file: 'M6 3h8l5 5v13H6ZM14 3v6h5M9 13h6m-6 4h4',
  download: 'M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5',
  code: 'M7 6l-6 6 6 6m10-12 6 6-6 6M14 3l-4 18',
  next: 'M9 5l7 7-7 7', prev: 'M15 5l-7 7 7 7', arrow: 'M3 12h17m-7-7 7 7-7 7',
  swap: 'M3 8h17l-4-4m5 12H4l4 4', check: 'M4 12l5 5L20 6',
  warn: 'M12 3 2 21h20ZM12 9v5m0 3v.5',
  copy: 'M8 8h12v13H8ZM4 15H3V3h12v1', folder: 'M2 5h8l2 3h10v12H2Z',
  find: 'M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0Zm-2 5 6 6',
}
export function Icon({ name }: { name: keyof typeof marks }) {
  return <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor"
    strokeWidth="1.65" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={marks[name]} /></svg>
}

export function Facts({ rows }: { rows: [string, ReactNode][] }) {
  return <dl className="iv-facts">{rows.map(([name, value]) =>
    <div key={name}><dt>{name}</dt><dd>{value ?? 'Unknown'}</dd></div>)}</dl>
}
export function Copy({ value, label }: { value: string; label: string }) {
  const [notice, setNotice] = useState('')
  const id = useId()
  async function copy() {
    try {
      await navigator.clipboard.writeText(value)
      setNotice('Copied')
    } catch { setNotice('Select the value to copy it manually.') }
  }
  return <span className="iv-copy"><button className="iv-link" aria-label={'Copy ' + label} aria-describedby={id}
    onClick={() => void copy()}><Icon name="copy" /></button><span id={id} role="status">{notice}</span></span>
}
export function Verdict({ mismatch }: { mismatch: boolean }) {
  return <span className={'iv-badge ' + (mismatch ? 'iv-bad' : 'iv-good')}>
    <Icon name={mismatch ? 'warn' : 'check'} />{mismatch ? 'Mismatch' : 'Pass within scope'}
  </span>
}
export function Stepper({ index, total, label, select }: {
  index: number; total: number; label: string; select: (n: number) => void
}) {
  return <div className="iv-stepper">
    <button className="iv-link" aria-label={'Previous ' + label} disabled={index === 0} onClick={() => select(index - 1)}>
      <Icon name="prev" /></button>
    <span>{label} {index + 1} of {total}</span>
    <button className="iv-link" aria-label={'Next ' + label} disabled={index >= total - 1} onClick={() => select(index + 1)}>
      <Icon name="next" /></button>
  </div>
}
type Panel = Tab['panel']
export function Panels({ view, options, children }: {
  view: ViewProps; options: [Panel, string][]; children?: ReactNode
}) {
  const { tab, navigate } = view
  function move(e: KeyboardEvent<HTMLButtonElement>, i: number) {
    if (e.ctrlKey || e.altKey || e.metaKey || e.shiftKey) return
    const n = options.length
    const jump: Record<string, number> = { ArrowLeft: (i + n - 1) % n, ArrowRight: (i + 1) % n, Home: 0, End: n - 1 }
    if (jump[e.key] === undefined) return
    e.preventDefault()
    e.currentTarget.parentElement?.querySelectorAll('button')[jump[e.key]].focus()
  }
  return <div className="iv-nav"><div role="tablist" aria-label="Investigation sections">
    {options.map(([id, name], i) => <button key={id} role="tab" id={'iv-tab-' + id}
      className="iv-link" aria-selected={id === tab.panel} aria-controls="iv-panel"
      tabIndex={id === tab.panel ? 0 : -1} onKeyDown={e => move(e, i)}
      onClick={() => {
        if (id !== tab.panel) navigate({ ...tab, panel: id, offset: 0, row: null })
      }}>{name}</button>)}
  </div>{children}</div>
}
