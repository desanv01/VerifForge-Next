import { useEffect, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import type { CSSProperties, KeyboardEvent } from 'react'
import { Splitter } from '../Controls'
import type { Sample } from '../types'
import { Icon } from '../icons'
import { Facts } from '../views/shared'
import { Download, identity, locationFor, Notice, OtherAttempt, Outcome, title, useDesk, useOther, useSaved } from './common'
import { difference, label, mismatch, samples, short } from './model'
import type { Campaign } from './model'
import type { Client } from './api'

const lanes = [
  ['reset','Reset','hot'],['read','Read request','request'],['read_accepted','Read predicted','accent'],
  ['write','Write request','request'],['write_accepted','Write predicted','accent'],['value','Data in','request'],
  ['expected_full','Full expected','boundary'],['observed_full','Full observed','boundary'],
  ['expected_empty','Empty expected','boundary'],['observed_empty','Empty observed','boundary'],
  ['expected_data','Data expected','accent'],['observed_data','Data observed','accent'],
] as const
type Lane = typeof lanes[number][0]
type Cycle = { c:Campaign;cycle:number;select:(cycle:number) => void }
const fault = (r: Sample,k: Lane) => (k === 'observed_data' && r.expected_data !== r.observed_data) ||
  (k === 'observed_empty' && r.expected_empty !== r.observed_empty) || (k === 'observed_full' && r.expected_full !== r.observed_full)

function Controls({cycle,count,select}: Omit<Cycle,'c'> & {count:number}) {
  return <div className="fx-inline">
    <button disabled={!cycle} aria-label="Previous cycle" onClick={() => select(cycle-1)}><Icon name="left"/></button>
    <select aria-label="Jump to cycle" value={cycle} onChange={e => select(+e.target.value)}>
      {Array.from({length:count},(_,i) => <option key={i} value={i}>Cycle {i}</option>)}
    </select>
    <button disabled={cycle === count-1} aria-label="Next cycle" onClick={() => select(cycle+1)}><Icon name="right"/></button>
  </div>
}

function Values({ sample:s }: { sample?: Sample }) {
  if (!s) return <p>Cycle unavailable on this side.</p>
  return <div className="fx-stack">
    <div><span className="iv-kicker">Operation {s.operation_index}</span>
      <p>{s.reset ? 'Reset overrides both requests.' : 'Reset low.'} Read {+s.read} · Write {+s.write} · Input {s.value}</p></div>
    <div><span className="iv-kicker">Predicted acceptance</span>
      <div className="iv-row">{(['read','write'] as const).map(k =>
        <span key={k}>{label(k)} <strong>{s[k+'_accepted' as 'read_accepted'|'write_accepted'] ? 'accepted' : s[k] ? 'declined' : 'idle'}</strong></span>)}</div></div>
    <div className="fx-values">
      <div><span>Signal</span><span>Expected</span><span>Observed</span></div>
      {([['Data out',s.expected_data,s.observed_data],['Full',+s.expected_full,+s.observed_full],['Empty',+s.expected_empty,+s.observed_empty]] as const).map(([name,want,got]) =>
        <div className={want !== got ? 'iv-bad' : ''} key={name}><strong>{name}</strong><code>{want}</code><code>{want !== got ? '≠ ' : ''}{got}</code></div>)}
    </div>
    <p className={mismatch(s) ? 'iv-warn':'iv-ok'}><Icon name={mismatch(s) ? 'alert':'check'}/>{mismatch(s) ? 'Mismatch at this cycle' : 'Outputs match at this cycle'}</p>
  </div>
}

export function Trace(props: Cycle) {
  const { api } = useDesk()
  return <CycleTrace {...props} api={api}/>
}

export function CycleTrace({ c,cycle,select,api }: Cycle & { api:Client }) {
  const rows = samples(c)
  const id = identity(c)
  const [zoom,scale] = useSaved('zoom',36,n => [28,36,48,64,80].includes(n))
  const [second,pin] = useSaved<number | null>('cursor.' + id,null,v => v === null || (Number.isInteger(v) && !!rows[v]))
  const [inspector,resize] = useSaved('inspector',320,n => Number.isInteger(n) && n >= 256 && n <= 392)
  const [signals,choose] = useSaved<Lane[]>('lanes',lanes.map(([k]) => k),v => Array.isArray(v) && v.length > 0 &&
    v.length === new Set(v).size && v.every(k => lanes.some(([key]) => key === k)))
  const [marks,save] = useSaved<{ cycle:number;name:string }[]>('marks.' + id,[],v => Array.isArray(v) && v.length <= rows.length &&
    v.every(m => Number.isInteger(m.cycle) && !!rows[m.cycle] && typeof m.name === 'string' && m.name.length <= 48))
  const [filter,query] = useState('')
  const [name,edit] = useState('')
  const area = useRef<HTMLDivElement>(null)
  const shown = lanes.filter(([k]) => signals.includes(k))
  const visible = lanes.filter(([,name]) => name.toLowerCase().includes(filter.toLowerCase()))
  const q:number[] = []
  rows.slice(0,cycle).forEach(s => {
    if (s.reset) q.length = 0
    if (s.read_accepted) q.shift()
    if (s.write_accepted) q.push(s.value)
  })
  const zooms = [28,36,48,64,80]
  useEffect(() => {
    const viewport = area.current
    const btn = viewport?.querySelector<HTMLButtonElement>('[aria-pressed=true]')
    if (!viewport || !btn) return
    const labels = viewport.firstElementChild!.clientWidth
    const left = btn.offsetLeft + labels
    if (left < viewport.scrollLeft+labels || left + btn.offsetWidth > viewport.scrollLeft+viewport.clientWidth) {
      viewport.scrollLeft = left - (viewport.clientWidth+labels-btn.offsetWidth)/2
    }
  },[cycle,zoom])
  function step(e: KeyboardEvent) {
    if (e.ctrlKey || e.altKey || e.metaKey) return
    const target:Record<string,number> = {Home:0,End:rows.length-1,ArrowLeft:Math.max(0,cycle-1),ArrowRight:Math.min(rows.length-1,cycle+1)}
    if (!Object.hasOwn(target,e.key)) return
    e.preventDefault()
    select(target[e.key])
    area.current?.querySelectorAll('button')[target[e.key]].focus({preventScroll:true})
  }
  const current = rows[cycle]
  const moments = rows.filter((s,i) => mismatch(s) || (i && s.reset) || s.write && !s.write_accepted || i === rows.length-1)
  return <>
    <div className="iv-row">
      <Controls count={rows.length} cycle={cycle} select={select}/>
      <div className="fx-inline">
        <button aria-label="Zoom out" disabled={zoom === 28} onClick={() => scale(zooms[zooms.indexOf(zoom)-1])}>−</button>
        <button aria-label="Reset zoom" onClick={() => scale(36)}>{Math.round(zoom/36*100)}%</button>
        <button aria-label="Zoom in" disabled={zoom === 80} onClick={() => scale(zooms[zooms.indexOf(zoom)+1])}>+</button>
        <button aria-label="Pan left" onClick={() => area.current?.scrollBy({left:-zoom*4})}><Icon name="left"/></button>
        <button aria-label="Pan right" onClick={() => area.current?.scrollBy({left:zoom*4})}><Icon name="right"/></button>
      </div>
      <Download name={'fifo-' + id + '.csv'} load={signal => api.binary('/attempts/' + id + '/samples.csv','text/csv',null,signal)}>Cycle data CSV</Download>
    </div>
    <details className="fx-disclose"><summary>Signals · {shown.length} of {lanes.length}</summary>
      <div className="iv-actions"><input aria-label="Filter signals" placeholder="Filter signals" value={filter} onChange={e => query(e.target.value)}/>
        <button onClick={() => {choose(lanes.map(([k]) => k));query('')}}>Show all</button></div>
      <div className="fx-signals">{visible.map(([k,name]) => <label key={k}>
        <input type="checkbox" disabled={signals.length === 1 && signals[0] === k} checked={signals.includes(k)}
          onChange={e => choose(e.target.checked ? [...signals,k] : signals.filter(t => t !== k))}/>{name}</label>)}
        {!visible.length && <p>No matching signals.</p>}</div>
    </details>
    <div className="fx-work" style={{'--side':inspector+'px'} as CSSProperties}>
      <div className="fx-stack">
        <div className="iv-row"><span className="iv-kicker">Sampled cycles · 0–{rows.length - 1}</span>
          <div className="fx-inline"><button className="iv-link" onClick={() => pin(cycle)}>Pin B at {cycle}</button>
            {second !== null && <button onClick={() => pin(null)} aria-label="Clear cursor B">B {second} · Δ {Math.abs(cycle-second)} ×</button>}</div></div>
        <div ref={area} className="fx-plot" role="group" aria-label="Sampled waveform. Use left and right arrows, Home or End.">
          <div className="fx-scale" aria-hidden="true"><strong>Cycle</strong>
            {shown.map(([k,name,tone]) => <span key={k}><i style={{background:'var(--'+tone+')'}}/>{name}</span>)}</div>
          <div className="fx-graph" style={{minWidth:zoom*rows.length}}>
            <svg viewBox={'0 0 ' + rows.length*32 + ' ' + shown.length*34} preserveAspectRatio="none" aria-hidden="true">
              {shown.map(([k,,tone],j) => {
                if (typeof rows[0][k] !== 'boolean') return null
                const y = j*34
                const path = rows.map((r,i) => (i ? 'V':'M0 ') + (y+(r[k] ? 8:26)) + 'H' + (i+1)*32).join('')
                return <g key={k} style={{color:'var(--'+tone+')'}}>
                  <path d={path + 'V' + (y+26) + 'H0Z'} fill="currentColor" fillOpacity=".08"/>
                  <path d={path} stroke="currentColor" strokeWidth="2" fill="none" vectorEffect="non-scaling-stroke"/>
                </g>
              })}
            </svg>
            {rows.map((s,i) => <button key={i} aria-pressed={cycle === i} tabIndex={cycle === i ? 0:-1}
              data-pinned={second === i} aria-label={'Cycle ' + i + ', data out ' + s.observed_data + (mismatch(s) ? ', mismatch':'')}
              onKeyDown={step} onClick={() => select(i)}>
              <strong className={mismatch(s) ? 'iv-bad':''}>{i}{mismatch(s) && '!'}</strong>
              {shown.map(([k,name]) => <span key={k} title={name+' · '+Number(s[k])} className={fault(s,k) ? 'fx-fault':''}>
                {typeof s[k] !== 'boolean' ? s[k] : fault(s,k) ? '!' : ''}</span>)}
            </button>)}
          </div>
        </div>
        <small>One sample per cycle. Acceptance is predicted. Data out, full and empty are observed after the edge.</small>
        <div className="iv-actions">{moments.slice(0,6).map(s =>
          <button key={s.cycle} onClick={() => select(s.cycle)}>Cycle {s.cycle} · {mismatch(s) ? 'Mismatch' : s.reset ? 'Reset' : s.write && !s.write_accepted ? 'Write declined' : 'Final sample'}</button>)}</div>
      </div>
      <aside className="fx-stack fx-side">
        <Splitter value={inspector} min={256} max={392} right resize={resize}/>
        <span className="iv-kicker">Cycle inspector</span>
        <h2 aria-live="polite">Cycle {cycle}</h2>
        <p>Expected queue before edge · {q.length ? q.join(' → ') : 'empty'}</p>
        <Values sample={current}/>
        <form className="iv-actions" onSubmit={e => {
          e.preventDefault()
          if (!name.trim()) return
          save([...marks.filter(m => m.cycle !== cycle),{cycle,name:name.trim()}])
          edit('')
        }}><input aria-label="Bookmark name" value={name} maxLength={48} onChange={e => edit(e.target.value)} placeholder="Bookmark name"/>
          <button disabled={!name.trim()}><Icon name="saved"/>Save bookmark</button></form>
        {marks.map(m => <div className="iv-row" key={m.cycle}><button className="iv-link" onClick={() => select(m.cycle)}>{m.cycle} · {m.name}</button>
          <button aria-label={'Remove bookmark ' + m.name} onClick={() => save(marks.filter(x => x !== m))}>×</button></div>)}
      </aside>
    </div>
    <div className="iv-scroll" role="region" aria-label="Cycle samples" tabIndex={0}>
      <table className="iv-table"><caption>Requests and predictions show read / write. Outputs show expected / observed.</caption>
        <thead><tr>{['Cycle','Op','Reset','Input','Request','Predicted','Output','Full','Empty','Check'].map(k => <th scope="col" key={k}>{k}</th>)}</tr></thead>
        <tbody>{rows.map(s => <tr key={s.cycle} className={s.cycle === cycle ? 'iv-picked':''}>
          <th scope="row"><button className="iv-link" onClick={() => select(s.cycle)}>{s.cycle}</button></th>
          <td>{s.operation_index}</td><td>{+s.reset}</td><td>{s.value}</td><td>{+s.read} / {+s.write}</td>
          <td>{+s.read_accepted} / {+s.write_accepted}</td><td>{s.expected_data} / {s.observed_data}</td>
          <td>{+s.expected_full} / {+s.observed_full}</td><td>{+s.expected_empty} / {+s.observed_empty}</td>
          <td className={mismatch(s) ? 'iv-warn':''}>{mismatch(s) ? 'Mismatch':'Match'}</td></tr>)}</tbody></table>
    </div>
  </>
}

export function Compare({ c,cycle,select,selected,choose }: Cycle & { selected:string;choose:(id:string)=>void }) {
  const { api,open } = useDesk()
  const other = useOther(selected)
  const parent = selected === c.source_attempt_id
  const first = parent ? selected : identity(c), second = parent ? identity(c) : selected
  const comparison = useQuery({queryKey:['compare',first,second],enabled:!!other.data,
    queryFn:({signal}) => api.compare(first,second,signal)})
  const [extra,set] = useState<number>()
  const data = comparison.data
  const pair = other.data ? parent ? [other.data,c] : [c,other.data] : []
  const sides = pair.map(samples)
  const count = Math.max(...sides.map(x => x.length))
  const cursor = extra != null && extra < count ? extra : cycle
  function pick(i: number) {
    set(i >= c.stimulus.length ? i:undefined)
    if (i < c.stimulus.length) select(i)
  }
  const changed = Array.from({length:count},(_,i) => i).find(i => !sides[0][i] || !sides[1][i] || difference(sides[0][i],sides[1][i]))
  return <>
    <OtherAttempt selected={selected} current={c} set={v => {set(undefined);choose(v)}}/>
    {!selected ? <p>Choose another checked attempt to inspect the same cycle on both sides.</p> :
      other.error || comparison.error ? <Notice error={other.error ?? comparison.error}/> :
        !data || !other.data ? <p role="status">Checking both publications…</p> : <>
          <div className="iv-row"><div><h2>{label(data.status)}</h2>
            <p>{data.exact_replay ? 'Exact replay' : data.status === 'variant_comparison' ? 'Prepared variants · Same physical RTL, different RESET_BUG parameter.' : 'Independent comparison'}</p></div>
            <Controls cycle={cursor} select={pick} count={count}/></div>
          <div className="iv-actions">
            {changed === undefined ? <strong>All {count} samples agree</strong> :
              <button onClick={() => pick(changed)}>First changed sample · Cycle {changed}</button>}
            <span>{data.same_stimulus ? 'Identical input bytes' : 'Different stimulus · Aligned by cycle only'}</span>
          </div>
          <div className="fx-two">{pair.map((r,i) => {
            const sig = r.attempts[0].result?.failure_signature
            return <section key={r.id} className="fx-stack iv-card">
              <span className="iv-kicker">{data.exact_replay ? i ? 'Replay':'Source' : i ? 'Right':'Left'} · Cycle {cursor}</span>
              <h3>{title(r)}</h3>
              <button className="iv-link" onClick={() => open(locationFor(r))}>Open {short(identity(r))}</button>
              <Outcome row={r}/><Values sample={sides[i][cursor]}/>
              {sig && <p>{sig.failure_class} · First at {sig.first_cycle} · Expected {sig.expected} · Observed {sig.observed}</p>}
              <details><summary>Identity and tools</summary>
                <Facts rows={[[ 'Attempt',identity(r)],['Stimulus',r.stimulus_sha256],['Checker',r.identity.checker_hash],
                  ['Contract',r.identity.contract_hash],['Source',r.identity.source_hash],['Signature',sig?.signature_hash ?? 'None'],
                  ['Environment',r.attempts[0].result?.identity?.environment_hash],['Image',r.release_id],
                  ['Tools',r.attempts[0].result?.tool_versions.map(t => t.name+' '+t.version).join(' · ')]]}/>
              </details></section>
          })}</div>
          <div className="fx-checks">{Object.entries(data).filter(([k]) => k.startsWith('same_')).map(([k,v]) =>
            <div key={k} className={v ? 'iv-good':'iv-bad'}>{label(k.slice(5))} · {v ? 'Same':'Changed'}</div>)}</div>
        </>}
  </>
}
