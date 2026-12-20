import { useLayoutEffect, useMemo, useRef, useState } from 'react'
import { localStatusLabels } from '../engineeringInvestigationApi'
import { clearFilter, filterId } from './state'
import { cases, short } from './views/evidence'
import { search } from './search'
import type { Hit } from './search'
import { Icon } from './icons'
import type { Filter, Preferences } from './types'

export type SearchSession = { filter: Filter; query: string; pos: number; editing?: boolean }

const types = { all: 'All entries', case: 'Cases', transfer: 'MMIO only', artifact: 'Artifacts', cycle: 'Cycles' }
const verdicts = { all: 'Any verdict', mismatch: 'Mismatches', pass: 'Pass within scope' }
const sources = { all: 'All recordings', status: 'Firmware', fifo: 'FIFO' }

export function describe(filter: Filter) {
  return [filter.source !== 'all' && sources[filter.source], filter.result !== 'all' && verdicts[filter.result],
    filter.type !== 'all' && types[filter.type], filter.cases.map(c => cases[c]).join(' + '),
    filter.sort === 'name' && 'By name'].filter(Boolean).join(' · ') || 'All recordings'
}

function choices(map: Record<string, string>) {
  return Object.entries(map).map(([value, label]) => <option value={value} key={value}>{label}</option>)
}

export function Palette({ index, prefs, initial, apply, select, dismiss }: {
  index: Hit[]
  prefs: Preferences
  initial: SearchSession
  apply: (filter: Filter, saved?: Filter[]) => void
  select: (hit: Hit, session: SearchSession) => void
  dismiss: () => void
}) {
  const [query, type] = useState(initial.query)
  const [pos, move] = useState(initial.pos)
  const [filter, change] = useState(initial.filter)
  const [editing, edit] = useState(!!initial.editing)
  const [preview, show] = useState(false)
  const input = useRef<HTMLInputElement>(null)
  const pair = prefs.tabs.find(t => t.kind === 'compare')
  const list = useMemo(() => search(index, query, filter), [index, query, filter])
  const current = list[pos]
  const saved = prefs.saved.some(f => filterId(f) === filterId(filter))
  const set = (patch: Partial<Filter>) => {
    change({ ...filter, ...patch })
    move(0)
  }
  const open = (hit: Hit, at: number) => select(hit, { filter, query, pos: at })
  // Promote an explicit case token to a removable, allowlisted chip.
  // Remaining search terms exist only in this paired session.
  function update(text: string) {
    const label = localStatusLabels.find(c => new RegExp('(?:^|\\s)case:' + c + '\\s', 'i').test(text))
    if (label) {
      set({ cases: [label] })
      text = text.replace(new RegExp('(?:^|\\s)case:' + label + '\\s','i'), ' ').trimStart()
    }
    type(text)
    move(0)
  }
  useLayoutEffect(() => { document.getElementById('vf-hit-' + pos)?.scrollIntoView?.({ block: 'nearest' }) }, [pos, list])
  const chip = (label: string, clear: () => void) => <button type="button" key={label} className="vf-chip"
    aria-label={'Remove ' + label} onClick={clear}>{label} <Icon name="close" size={14} /></button>

  return <div className="vf-palette">
    <div className="vf-query">
      <Icon name="search" size={24} />
      <input ref={input} role="combobox" type="text" maxLength={192} value={query} aria-expanded="true"
        autoComplete="off" aria-controls="vf-results" aria-autocomplete="list" aria-label="Search recorded evidence"
        aria-activedescendant={current ? 'vf-hit-' + pos : undefined}
        spellCheck={false} placeholder="Search investigations, cycles, files" onChange={e => update(e.target.value)}
        onKeyDown={e => {
          if (e.nativeEvent.isComposing || e.metaKey || e.altKey || e.ctrlKey) return
          if (e.key === 'Enter' && current) { e.preventDefault(); open(current, pos) }
          else if (['ArrowDown','ArrowUp'].includes(e.key) && list.length) {
            e.preventDefault()
            move((pos + (e.key === 'ArrowUp' ? -1 : 1) + list.length) % list.length)
          }
        }} />
      <button onClick={dismiss} aria-label="Close search"><kbd>Esc</kbd></button>
    </div>
    <div className="vf-chips">
      <button aria-expanded={editing} onClick={() => edit(!editing)}><Icon name="filter" size={15} /> Filters</button>
      {pair && pair.right !== 'fifo' && !filter.cases.length &&
        <button onClick={() => {
          if (pair.right !== 'fifo') set({ ...clearFilter, cases: [pair.case_id, pair.right], type: 'transfer' })
        }}>Compared transfers</button>}
      {filter.source !== 'all' && chip(sources[filter.source], () => set({ source: 'all' }))}
      {filter.type !== 'all' && chip(types[filter.type], () => set({ type: 'all' }))}
      {filter.result !== 'all' && chip(verdicts[filter.result], () => set({ result: 'all' }))}
      {filter.cases.map(c => chip(cases[c], () => set({ cases: filter.cases.filter(item => item !== c) })))}
      {filter.sort === 'name' && chip('By name', () => set({ sort: 'relevance' }))}
      <span role="status">{list.length} matching {filter.type === 'transfer' ? 'transfers' : 'results'}</span>
    </div>
    {editing && <div className="vf-filter">
      <label>Source<select value={filter.source} onChange={e => set({ source: e.target.value as Filter['source'] })}>{choices(sources)}</select></label>
      <label>Type<select value={filter.type} onChange={e => set({ type: e.target.value as Filter['type'] })}>{choices(types)}</select></label>
      <label>Case verdict<select value={filter.result} onChange={e => set({ result: e.target.value as Filter['result'] })}>{choices(verdicts)}</select></label>
      <label>Sort<select value={filter.sort} onChange={e => set({ sort: e.target.value as Filter['sort'] })}>
        <option value="relevance">Relevance</option><option value="name">Name</option></select></label>
      <fieldset><legend>Firmware cases</legend>
        {localStatusLabels.map(c => <label key={c}><input type="checkbox" checked={filter.cases.includes(c)}
          onChange={e => set({ cases: e.target.checked ? [...filter.cases, c] : filter.cases.filter(v => v !== c) })} /> {cases[c]}</label>)}
      </fieldset>
      <div className="vf-actions">
        <button onClick={() => set(clearFilter)}>Clear filters</button>
        <button onClick={() => { apply(filter); edit(false); input.current?.focus() }}>Apply filters</button>
      </div>
    </div>}
    {!list.length && <div className="vf-empty"><h2>No matching records</h2>
      <p>Try a case, filename, hexadecimal address or cycle:95.</p>
      <button onClick={() => { set(clearFilter); type(''); input.current?.focus() }}>Clear search and filters</button></div>}
    <div className="vf-results" role="listbox" id="vf-results" aria-label="Matching records">
      {list.map((hit, i) => <div role="presentation" key={i}>
        {hit.group !== list[i-1]?.group && <div aria-hidden="true" className="vf-label">{hit.group}</div>}
        <div role="option" aria-selected={i === pos} id={'vf-hit-' + i} onClick={() => open(hit, i)}
          aria-label={[hit.group, hit.title, hit.description, hit.detail].join(', ')} className="vf-hit">
          <Icon name={hit.type === 'artifact' ? 'evidence' : hit.title.includes('reached') ? 'alert' : hit.target.kind} />
          <div><strong>{hit.title}</strong><small>{hit.description}</small></div>
          <code>{hit.detail}</code><Icon name="right" size={14} />
        </div>
      </div>)}
    </div>
    {current && preview && <div className="vf-preview" aria-live="polite"><strong>{current.group} · {current.title}</strong>
      <span>{current.description} · {current.detail}</span>
      {current.target.row && <code>Row {short(current.target.row)}</code>}</div>}
    <div className="vf-result-actions">
      <span>↑ ↓ Move · Enter Open</span>
      <button onClick={() => show(!preview)} disabled={!current} aria-pressed={preview}>Preview</button>
      <button disabled={saved || prefs.saved.length >= 10} title="Save filter chips and sort only. Search text stays private to this session."
        onClick={() => apply(filter, [...prefs.saved, filter])}>
        {saved ? 'Filter saved' : prefs.saved.length >= 10 ? '10 filters saved' : 'Save filter'}</button>
    </div>
  </div>
}
