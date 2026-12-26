import { useEffect, useRef, useState } from 'react'
import type { CSSProperties, KeyboardEvent } from 'react'
import { Splitter } from '../Controls'
import { Icon } from '../icons'
import { useSaved } from '../execution/common'
import { attempt, mismatch } from './model'
import type { Detail } from './model'

const lanes = [
  ['Reset','hot'],['Valid in','request'],['Operand A','request'],['Operand B','request'],
  ['Expected valid','accent'],['Observed valid','boundary'],['Expected product','accent'],['Observed product','boundary'],
] as const
const hex = (value:number,digits=4) => '0x'+value.toString(16).padStart(digits,'0').toUpperCase()
const accepted = (c:Detail,i:number) => c.stimulus[i]?.valid && !c.stimulus[i].reset

// Stage positions are inferred only from the admitted input and reset schedule.
export function path(c:Detail,index:number) {
  const start = c.expected[index].valid ? index-2 : accepted(c,index) ? index :
    [index-1,index-2].find(n => accepted(c,n) && !c.stimulus.slice(n+1,index).some(s => s.reset))
  if (start === undefined) return
  const reset = [start+1,start+2].find(i => c.stimulus[i]?.reset)
  return {start,reset,end:reset ?? start+2}
}

export function Values({c,i}:{c:Detail;i:number}) {
  const s = c.stimulus[i],p = c.expected[i], m = c.observed?.[i]
  if (!m) return <p>No sample at this edge.</p>
  const lost = p.product === 65025 && m.product === 1 && m.valid
  return <div className="fx-stack">
    <div><span className="iv-kicker">Operation {s.operation_index} · {c.plan.operations[s.operation_index].op}</span>
      <p>{s.reset ? 'Reset clears the pipeline.' : s.valid ? 'Input accepted.' : 'Bubble at input.'} A = {s.a} · B = {s.b}</p></div>
    <div className="fx-values">
      <div><span>Signal</span><span>Expected</span><span>Observed</span></div>
      <div className={p.valid !== m.valid ? 'iv-bad':''}><strong>Valid</strong><code>{+p.valid}</code><code>{+m.valid}</code></div>
      <div className={p.product !== null && p.product !== m.product ? 'iv-bad':''}><strong>Product</strong>
        <code>{p.product ?? '—'}</code><code>{m.product}</code></div>
      <div><span>Hex</span><span>{lost ? <>0x<mark>FE</mark>01</> : p.product === null ? '—':hex(p.product)}</span>
        <span>{lost ? <>0x<mark>00</mark>01</> : hex(m.product)}</span></div>
    </div>
    {lost && <p className="iv-warn">The high byte changed from FE to 00. Only the low byte remains.</p>}
    {p.product === null && <p>Invalid product bits are sampled but ignored.</p>}
  </div>
}

export function EdgeControl({value,max,pick}:{value:number;max:number;pick:(n:number)=>void}) {
  return <div className="fx-inline">
    <button aria-label="Previous edge" disabled={value === 0} onClick={() => pick(value-1)}><Icon name="left"/></button>
    <select aria-label="Jump to edge" value={value} onChange={e => pick(+e.target.value)}>
      {Array.from({length:max+1},(_,i) => <option value={i} key={i}>Edge {i}</option>)}</select>
    <button aria-label="Next edge" disabled={value === max} onClick={() => pick(value+1)}><Icon name="right"/></button>
  </div>
}

export function Pipeline({c,edge,pick,source}:{c:Detail;edge:number;pick:(i:number)=>void;source:()=>void}) {
  const id = attempt(c), n = c.stimulus.length
  const [zoom,scale] = useSaved('zoom',54,x => [46,54,72,96].includes(x))
  const [base,radix] = useSaved('base',10,x => x === 10 || x === 16)
  const [side,resize] = useSaved('inspector',320,x => Number.isInteger(x) && x >= 270 && x <= 390)
  const [second,pin] = useSaved<number|null>('cursor.'+id,null,x => Number.isInteger(x) && x != null && !!c.stimulus[x])
  const [marks,save] = useSaved<number[]>('marks.'+id,[],m => Array.isArray(m) && m.every(i => Number.isInteger(i) && !!c.stimulus[i]))
  const [table,show] = useState(false)
  const plot = useRef<HTMLDivElement>(null)
  const chain = path(c,edge)
  const rows = c.stimulus.map((s,i) => {
    const p = c.expected[i],m = c.observed![i]
    return [s.reset,s.valid,s.a,s.b,p.valid,m.valid,p.product,m.product]
  })
  const value = (i:number,k:number) => {
    const v = rows[i][k]
    return v === null ? '—' : typeof v === 'boolean' ? +v : base === 16 ? hex(v,k < 4 ? 2:4) : v
  }
  function step(e:KeyboardEvent) {
    if (e.altKey || e.ctrlKey || e.metaKey) return
    const next:Record<string,number> = {Home:0,End:n-1,ArrowLeft:Math.max(0,edge-1),ArrowRight:Math.min(n-1,edge+1)}
    if (!Object.hasOwn(next,e.key)) return
    e.preventDefault()
    pick(next[e.key])
    plot.current?.querySelectorAll('button')[next[e.key]].focus({preventScroll:true})
  }
  useEffect(() => {
    const area = plot.current
    const button = area?.querySelector<HTMLButtonElement>('[aria-pressed=true]')
    if (!area || !button) return
    const reveal = () => {
      const width = area.clientWidth - (area.firstElementChild?.clientWidth ?? 0)
      if (width > 0 && (button.offsetLeft < area.scrollLeft ||
          button.offsetLeft + button.offsetWidth > area.scrollLeft + width)) {
        area.scrollLeft = button.offsetLeft - (width-button.offsetWidth)/2
      }
    }
    reveal()
    if (typeof ResizeObserver !== 'undefined') {
      const observer = new ResizeObserver(reveal)
      observer.observe(area)
      return () => observer.disconnect()
    }
    window.addEventListener('resize',reveal)
    return () => window.removeEventListener('resize',reveal)
  },[edge,zoom,table,base,side])
  const mark = marks.includes(edge)
  const changed = mismatch(c.expected[edge],c.observed![edge])
  return <div className="fx-work" style={{'--side':side+'px'} as CSSProperties}>
    <div className="fx-stack">
      <div className="iv-row">
        <EdgeControl max={n-1} value={edge} pick={pick}/>
        <div className="iv-actions"><select aria-label="Number format" value={base} onChange={e => radix(+e.target.value)}>
          <option value="10">Decimal</option><option value="16">Hex</option></select>
          {!table && <select aria-label="Timing zoom" value={zoom} onChange={e => scale(+e.target.value)}>
            {[46,54,72,96].map((x,i) => <option key={x} value={x}>{[85,100,133,178][i]}%</option>)}</select>}
          <button onClick={() => show(!table)}>{table ? 'Timing diagram':'Sample table'}</button></div>
      </div>
      {table ? <div className="iv-scroll" tabIndex={0} role="region" aria-label="Sampled edge table">
        <table className="iv-table"><caption>Settled samples at rising edges · — unspecified</caption>
          <thead><tr><th scope="col">Edge</th>{lanes.map(([name]) => <th scope="col" key={name}>{name}</th>)}<th scope="col">Check</th></tr></thead>
          <tbody>{rows.map((row,i) => <tr key={i} className={edge === i ? 'iv-picked':''}>
            <th scope="row"><button aria-pressed={edge === i} onClick={() => pick(i)}>{i}</button></th>
            {row.map((_,k) => <td key={k}>{value(i,k)}</td>)}
            <td>{mismatch(c.expected[i],c.observed![i]) ? 'Mismatch':'Match'}</td></tr>)}</tbody></table>
      </div> : <div className="fx-plot" ref={plot} role="group" aria-label="Rising edges. Use left and right arrow keys to step.">
        <div className="fx-scale" aria-hidden="true"><strong>Edge</strong>
          {lanes.map(([name,color]) => <span key={name}><i style={{background:'var(--'+color+')'}}/>{name}</span>)}</div>
        <div className="fx-graph" style={{minWidth:n*(base === 16 ? Math.max(60,zoom):zoom)}}>
          {rows.map((row,i) => {
            const fault = mismatch(c.expected[i],c.observed![i])
            return <button key={i} tabIndex={edge === i ? 0 : -1} aria-pressed={edge === i} onKeyDown={step} onClick={() => pick(i)}
              data-pinned={i === second} aria-label={'Edge '+i+(fault ? ', mismatch':'')+', '+lanes.map(([l],k) => l+' '+value(i,k)).join(', ')}>
              <strong>{second === i ? 'B ':marks.includes(i) ? '★ ':''}{i}{fault ? ' !':''}</strong>
              {row.map((s,k) => <span key={k} className={k === 5 && s !== row[4] || k === 7 && row[6] !== null && s !== row[6] ? 'fx-fault':''}>
                {typeof s !== 'boolean' && value(i,k)}</span>)}
            </button>
          })}
          <svg viewBox={'0 0 '+n*100+' 272'} preserveAspectRatio="none" aria-hidden="true">
            {[0,1,4,5].map(k => <path key={k} vectorEffect="non-scaling-stroke" strokeWidth="2" fill="none"
              stroke={'var(--'+lanes[k][1]+')'} d={rows.map((row,i) => (i ? 'V':'M0 ')+(k*34+(row[k] ? 7:26))+'h100').join(' ')}/>)}
          </svg>
        </div>
      </div>}
      <div className="iv-row">
        <button onClick={() => pin(second === edge ? null : edge)}>{second === edge ? 'Clear cursor B':'Set cursor B'}</button>
        {second != null && <button className="iv-link" onClick={() => pick(second)}>B · Edge {second} · Δ {edge-second} edges</button>}
        <button aria-pressed={mark} onClick={() => save(mark ? marks.filter(m => m !== edge):[...marks,edge].sort((a,b) => a-b))}>
          <Icon name="saved"/>{mark ? 'Remove bookmark':'Bookmark edge'}</button>
      </div>
      {!!marks.length && <div className="iv-actions">Bookmarks {marks.map(i => <button key={i} onClick={() => pick(i)}>Edge {i}</button>)}</div>}
      <p>Outputs sampled after each rising edge. Arrow keys step along the diagram. A dash marks an unspecified product.</p>
    </div>
    <aside className="fx-side fx-stack">
      <Splitter right value={side} min={270} max={390} resize={resize}/>
      <div role="status" className="iv-row"><h2>Edge {edge}</h2><strong className={changed ? 'iv-warn':'iv-ok'}>{changed ? 'Mismatch':'Match'}</strong></div>
      <Values c={c} i={edge}/>
      <div className="ar-path">
        <p className="iv-kicker">Inferred pipeline · n → n + 2</p>
        {chain ? <>
          <strong>{c.stimulus[chain.start].a} × {c.stimulus[chain.start].b} = {c.stimulus[chain.start].a*c.stimulus[chain.start].b}</strong>
          <div className="iv-actions">{Array.from({length:chain.end-chain.start+1},(_,k) => chain.start+k).map(i =>
            <button key={i} aria-pressed={i === edge} onClick={() => pick(i)}>
              {i === chain.start ? 'Input' : i === chain.reset ? 'Reset' : i === chain.end ? 'Due':'Stage'} {i}</button>)}</div>
          {chain.reset != null && <p>Reset at edge {chain.reset} cancels the product due at edge {chain.start+2}.</p>}
        </> : <p>{c.stimulus[edge].reset ? 'Reset overrides valid input and clears all stages.' : 'No output due at this edge.'}</p>}
        {c.stimulus[edge].reset && c.stimulus[edge].valid && <p>Valid input suppressed by reset.</p>}
        {c.expected[edge].valid && accepted(c,edge) && <button className="iv-link" onClick={() => pick(edge+2)}>Follow this input to edge {edge+2} →</button>}
      </div>
      <button className="iv-link" onClick={source}>View active RTL branch <Icon name="arrow"/></button>
    </aside>
  </div>
}
