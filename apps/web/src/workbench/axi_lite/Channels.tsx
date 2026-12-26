import { useEffect, useRef, useState } from 'react'
import type { CSSProperties, KeyboardEvent } from 'react'
import { Splitter } from '../Controls'
import { Icon } from '../icons'
import { useSaved } from '../execution/common'
import { attempt } from './model'
import type { Detail } from './model'
import { channels } from './ledger'
import { Values } from './Transactions'

export function EdgeControl({value,max,pick}:{value:number;max:number;pick:(n:number)=>void}) {
  return <div className="fx-inline">
    <button aria-label="Previous edge" disabled={value === 0} onClick={() => pick(value-1)}><Icon name="left"/></button>
    <select aria-label="Jump to edge" value={value} onChange={e => pick(+e.target.value)}>
      {Array.from({length:max+1},(_,i) => <option value={i} key={i}>Edge {i}</option>)}</select>
    <button aria-label="Next edge" disabled={value === max} onClick={() => pick(value+1)}><Icon name="right"/></button>
  </div>
}

export function Channels({c,edge,pick,source,transactions}:{c:Detail;edge:number;pick:(i:number)=>void;source:()=>void;transactions:()=>void}) {
  const id = attempt(c), n = c.stimulus.length
  const [zoom,scale] = useSaved('zoom',88,x => [80,88,108,132].includes(x))
  const [base,radix] = useSaved('base',16,x => x === 10 || x === 16)
  const [side,resize] = useSaved('inspector',320,x => Number.isInteger(x) && x >= 270 && x <= 390)
  const [second,pin] = useSaved<number|null>('cursor.'+id,null,x => Number.isInteger(x) && x != null && !!c.stimulus[x])
  const [marks,save] = useSaved<number[]>('marks.'+id,[],m => Array.isArray(m) && m.every(i => Number.isInteger(i) && !!c.stimulus[i]))
  const [table,show] = useState(false)
  const plot = useRef<HTMLDivElement>(null)
  const rows = c.stimulus.map((s,i) => channels(s,c.observed![i],base))
  const fault = c.check!.failure?.cycle
  const sample = (i:number) => fault === i ? 'Finding' : i >= c.check!.checked_cycles ? 'Unchecked' : 'Checked'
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
  return <div className="fx-work" style={{'--side':side+'px'} as CSSProperties}>
    <div className="fx-stack">
      <div className="iv-row">
        <EdgeControl max={n-1} value={edge} pick={pick}/>
        <div className="iv-actions"><select aria-label="Number format" value={base} onChange={e => radix(+e.target.value)}>
          <option value="10">Decimal</option><option value="16">Hex</option></select>
          {!table && <select aria-label="Timing zoom" value={zoom} onChange={e => scale(+e.target.value)}>
            {[80,88,108,132].map((x,i) => <option key={x} value={x}>{[90,100,125,150][i]}%</option>)}</select>}
          <button onClick={() => show(!table)}>{table ? 'Timing diagram':'Sample table'}</button></div>
      </div>
      {table ? <div className="iv-scroll" tabIndex={0} role="region" aria-label="Sampled edge table">
        <table className="iv-table"><caption>Settled before rising edge · VALID / READY · Payload only when valid</caption>
          <thead><tr><th scope="col">Edge</th><th scope="col">Reset_n</th>
            {rows[0].map(x => <th scope="col" key={x.name}>{x.name}</th>)}<th scope="col">Check</th></tr></thead>
          <tbody>{rows.map((row,i) => <tr key={i} className={edge === i ? 'iv-picked':''}>
            <th scope="row"><button aria-pressed={edge === i} onClick={() => pick(i)}>{i}</button></th>
            <td>{+c.stimulus[i].reset_n}</td>
            {row.map(x => <td key={x.name}>{+x.valid}/{+x.ready} {x.data} {x.detail} {x.transfer ? 'Transfer':x.stall ? 'Stall':''}</td>)}
            <td>{sample(i)}</td></tr>)}</tbody></table>
      </div> : <div className="fx-plot" ref={plot} role="group" aria-label="Pre-edge samples. Use left and right arrow keys to step.">
        <div className="fx-scale" aria-hidden="true"><strong>Edge</strong>
          {rows[0].map((x,k) => <span key={k}><b>{x.name}</b>
            <small>{['Address','Data · mask','Response','Address','Data · resp'][k]}</small></span>)}</div>
        <div className="fx-graph" style={{minWidth:n*(base === 16 ? zoom:Math.max(zoom,98))}}>
          {rows.map((row,i) =>
            <button key={i} tabIndex={edge === i ? 0 : -1} aria-pressed={edge === i} onKeyDown={step} onClick={() => pick(i)}
              data-pinned={i === second} data-unchecked={i >= c.check!.checked_cycles}
              aria-label={'Edge '+i+', '+sample(i)+', reset_n '+Number(c.stimulus[i].reset_n)+', '+row.map(x =>
                x.name+' VALID '+Number(x.valid)+' READY '+Number(x.ready)+' '+x.data+' '+x.detail+(x.transfer ? ' transfer':x.stall ? ' stall':'')).join(', ')}>
              <strong>{second === i && 'B '}{marks.includes(i) && '★ '}{i}{fault === i ? ' !':!c.stimulus[i].reset_n ? ' RST':i >= c.check!.checked_cycles ? ' *':''}</strong>
              {row.map(x => <span key={x.name} className={fault === i && x.name === 'R' && c.check!.failure?.failure_class === 'axil.read_value' ? 'fx-fault':x.stall ? 'ax-stall':x.transfer ? 'ax-fire':''}>
                {x.valid && <><b>{x.data}</b><small>{x.transfer ? '◆':'Ⅱ'} {x.detail}</small></>}
              </span>)}
            </button>)}
          <svg viewBox={'0 0 '+n*100+' 320'} preserveAspectRatio="none" aria-hidden="true">
            {rows[0].map((x,k) => (['valid','ready'] as const).map((signal,l) =>
              <path key={x.name+signal} vectorEffect="non-scaling-stroke" strokeWidth="1.75" fill="none"
                stroke={l ? 'var(--boundary)':'var(--accent)'}
                d={rows.map((row,i) => (i ? 'V':'M0 ')+(k*64+l*12+(row[k][signal] ? 4:12))+'h100').join(' ')}/>))}
          </svg>
        </div>
      </div>}
      <div className="ax-legend"><span>VALID</span><span>READY</span><span>◆ Transfer</span><span>Ⅱ Stall</span>
        {c.check!.checked_cycles < n && <span>* Unchecked</span>}</div>
      <div className="iv-row">
        <button onClick={() => pin(second === edge ? null : edge)}>{second === edge ? 'Clear cursor B':'Set cursor B'}</button>
        {second != null && <button className="iv-link" onClick={() => pick(second)}>B · Edge {second} · Δ {edge-second} edges</button>}
        <button aria-pressed={mark} onClick={() => save(mark ? marks.filter(m => m !== edge):[...marks,edge].sort((a,b) => a-b))}>
          <Icon name="saved"/>{mark ? 'Remove bookmark':'Bookmark edge'}</button>
      </div>
      {!!marks.length && <div className="iv-actions">Bookmarks {marks.map(i => <button key={i} onClick={() => pick(i)}>Edge {i}</button>)}</div>}
      <p>Samples settle before each rising edge. Both VALID and READY must be high to transfer. P denotes protection bits.</p>
      <div className="iv-actions"><button className="iv-link" onClick={transactions}>View transactions <Icon name="arrow"/></button>
        <button className="iv-link" onClick={source}>View RTL <Icon name="arrow"/></button></div>
    </div>
    <aside className="fx-side fx-stack" aria-label="Selected edge">
      <Splitter right value={side} min={270} max={390} resize={resize}/>
      <div role="status" className="iv-row"><h2>Edge {edge}</h2><strong className={fault === edge ? 'iv-warn':''}>{sample(edge)}</strong></div>
      <Values c={c} i={edge} base={base} go={pick}/>
    </aside>
  </div>
}
