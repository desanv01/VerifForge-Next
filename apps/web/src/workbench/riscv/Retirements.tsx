import { useRef, useState } from 'react'
import type { KeyboardEvent } from 'react'
import { Icon } from '../icons'
import { hex, same } from './model'
import type { Slot } from './model'
import type { Projection, Retirement, Row } from './projection'

const aliases = 'zero ra sp gp tp t0 t1 t2 s0 s1 a0 a1 a2 a3 a4 a5 a6 a7 s2 s3 s4 s5 s6 s7 s8 s9 s10 s11 t3 t4 t5 t6'.split(' ')
const register = (n:number) => 'x'+n+' / '+aliases[n]
const pc = (r:Retirement|null) => r ? hex(r.pc) : '—'
const display = (value:unknown) => typeof value === 'number' ? hex(value) : JSON.stringify(value)
const memory = (m:Retirement['memory']) => m ? [
  m.kind,hex(m.address),m.width+' B','mask 0x'+m.byte_mask.toString(16),hex(m.value),
].join(' · ') : 'None'
const writes = (r:Retirement) => r.rd ? 'x'+r.rd+' ← '+hex(r.rd_value) : r.memory?.kind ?? '—'
const effect = (r:Retirement|null) => r ? writes(r) : '—'
function difference({reference:a,observed:b}:Row) {
  return !a || !b || a.pc !== b.pc || a.instruction !== b.instruction || a.rd !== b.rd ||
    a.rd_value !== b.rd_value || a.trap !== b.trap || a.interrupt !== b.interrupt || !same(a.memory,b.memory)
}
function Values({row}:{row:Row}) {
  const fields:[string,(r:Retirement)=>string][] = [
    ['PC',pc],['Encoding',r => hex(r.instruction)],['Destination',r => r.rd ? register(r.rd) : 'None'],
    ['Value',r => r.rd ? hex(r.rd_value) : '—'],['Memory',r => memory(r.memory)],
    ['Trap',r => r.trap ? 'Yes':'No'],['Interrupt',r => r.interrupt ? 'Yes':'No'],
  ]
  return <div className="rv-values">
    <div><span>Field</span><strong>Spike</strong><strong>PicoRV32</strong></div>
    {fields.map(([field,render]) => {
      const a = row.reference ? render(row.reference) : 'Unknown'
      const b = row.observed ? render(row.observed) : 'Unknown'
      return <div key={field} className={a === b ? '' : 'iv-bad'}>
        <span>{field}{a !== b && ' ≠'}</span><code>{a}</code><code>{b}</code>
      </div>
    })}
    <div><span>Source</span><span>{row.reference ? 'Line '+row.reference.source_line:'—'}</span>
      <span>{row.observed ? 'Cycle '+row.observed.source_cycle:'—'}</span></div>
  </div>
}
type Props = {data:Projection;order:number;choose:(order:number)=>void}
function Registers({data,order,choose}:Props) {
  const [filter,set] = useState(false)
  const {reference,observed} = data.registers
  const writer = (n:number|null) => n === null ? '—' :
    <button className="iv-link" aria-label={'Jump to writer at order '+n} onClick={() => choose(n)}>{n}</button>
  const value = (n:number|null) => n === null ? 'Unknown' : hex(n)
  const rows = reference.filter((r,i) => !filter || r.value !== observed[i].value)
  return <section className="fx-stack">
    <div className="iv-row"><h3>Registers after order {order}</h3>
      <label className="fx-field"><input type="checkbox" checked={filter} onChange={e => set(e.target.checked)}/>Differences only</label></div>
    <p>Writer links jump to the last recorded write. Unwritten registers stay unknown. x0 is fixed at zero.</p>
    {data.registers.at_order !== order ? <p role="status">Reading register state…</p> :
      !rows.length ? <p>No differences in recorded register values.</p> :
        <div className="iv-scroll" role="region" aria-label="Register values" tabIndex={0}>
          <table className="iv-table"><thead><tr>{['Register','Spike','Writer','DUT','Writer'].map((t,i) =>
            <th key={i} scope="col">{t}</th>)}</tr></thead>
            <tbody>{rows.map(a => {
              const b = observed[a.register], diff = a.value !== b.value
              return <tr key={a.register} className={diff ? 'iv-picked':''}>
                <th scope="row">{register(a.register)}{diff && ' ≠'}</th><td>{value(a.value)}</td><td>{writer(a.last_order)}</td>
                <td>{value(b.value)}</td><td>{writer(b.last_order)}</td>
              </tr>
            })}</tbody>
          </table>
        </div>}
  </section>
}
export function Retirements({data,slot,order,choose}:Props & {slot:Slot}) {
  const [address,set] = useState('')
  const [miss,error] = useState(false)
  const selection = useRef<HTMLButtonElement>(null)
  const details = useRef<HTMLElement>(null)
  const {rows} = data.retirements
  const current = rows[order]
  const conflict = data.first_divergence
  const summary = slot.summary!
  const listing = (r:Retirement|null) => data.disassembly.find(ins => ins.pc === r?.pc)?.text
  const matches = (address:number) => rows.filter(r => r.reference?.pc === address || r.observed?.pc === address)
  const jump = (n:number) => {
    choose(n)
    requestAnimationFrame(() => selection.current?.focus())
  }
  function move(e:KeyboardEvent<HTMLButtonElement>,i:number) {
    if (e.metaKey || e.ctrlKey || e.altKey) return
    const keys:Record<string,number> = {ArrowRight:i+1,ArrowLeft:i-1,ArrowDown:i+1,ArrowUp:i-1,Home:0,End:rows.length-1}
    if (!Object.hasOwn(keys,e.key)) return
    e.preventDefault()
    const next = Math.max(0,Math.min(rows.length-1,keys[e.key]))
    const group = e.currentTarget.closest('[data-orders]')
    choose(next)
    group?.querySelectorAll('button')[next]?.focus()
  }
  function find() {
    const value = address.trim()
    const hits = /^(?:0x)?[0-9a-f]{1,8}$/i.test(value) ? matches(parseInt(value,16)) : []
    error(!hits.length)
    if (hits.length) jump((hits.find(r => r.order > order) ?? hits[0]).order)
  }
  return <section aria-label="Retirement comparison" className="fx-stack">
    {conflict && <div className="rv-conflict">
      <Icon name="alert" size={22}/>
      <div><strong>Order {conflict.order} · Cycle {conflict.cycle} · {conflict.field === 'rd_value' ?
        register(rows[conflict.order].reference!.rd) : conflict.field}</strong>
        <div><code>{display(conflict.expected)}</code> expected · <code>{display(conflict.observed)}</code> observed</div></div>
      <div><strong>{summary.failure_signature?.failure_class}</strong><div>{conflict.requirement_id}</div></div>
      <button onClick={() => jump(conflict.order)}>First divergence<Icon name="arrow"/></button>
    </div>}
    <div className="iv-row">
      <div><h2>Retirement timeline</h2><p>Spike {summary.reference_count} · DUT {summary.retired_count} · Checked {summary.compared_count} · {summary.cycles} cycles</p></div>
      <form className="iv-actions" onSubmit={e => {e.preventDefault();find()}}>
        <input type="search" aria-label="Find program counter in hex" placeholder="PC in hex" value={address}
          aria-invalid={miss} size={12} onChange={e => {set(e.target.value);error(false)}}/>
        <button>Find next PC</button>
      </form>
    </div>
    {miss && <p role="alert">No retirement at this PC. Enter a hexadecimal address, such as 0x80000004.</p>}
    <div className="rv-rail" role="group" aria-label="Retirement order and DUT cycle" data-orders>
      <div><span>Order</span><span>Cycle</span></div>
      {rows.map(r => <button key={r.order} aria-pressed={order === r.order} tabIndex={order === r.order ? 0:-1}
        aria-label={'Order '+r.order+(r.observed ? ', cycle '+r.observed.source_cycle:', no DUT row')+(conflict?.order === r.order ? ', first divergence':'')}
        data-conflict={r.order === conflict?.order} onClick={() => choose(r.order)} onKeyDown={e => move(e,r.order)}>
        <strong>{r.order}{r.order === conflict?.order && '!'}</strong><span>{r.observed?.source_cycle ?? '—'}</span>
      </button>)}
    </div>
    <div className="iv-row">
      <small>Order starts at 0. Arrows step through retirements. Cycle gaps include idle clocks.</small>
      <button className="iv-link" onClick={() => details.current?.focus()}>Inspect order {order}<Icon name="down"/></button>
    </div>
    <div className="rv-inspect">
      <div className="fx-stack">
        <div className="iv-scroll" role="region" aria-label="Retirement rows" tabIndex={0}>
          <table className="iv-table"><thead><tr>{['Order','Cycle','Spike PC','DUT PC','Spike effect','DUT effect'].map(x =>
            <th scope="col" key={x}>{x}</th>)}</tr></thead>
            <tbody data-orders>{rows.map(r => <tr key={r.order} className={r.order === order ? 'iv-picked':''}>
              <th scope="row"><button className="iv-link" ref={r.order === order ? selection:null}
                aria-label={'Select retirement '+r.order} aria-pressed={order === r.order} tabIndex={order === r.order ? 0:-1}
                onKeyDown={e => move(e,r.order)} onClick={() => choose(r.order)}>{r.order}{r.order === conflict?.order && ' !'}</button></th>
              <td>{r.observed?.source_cycle ?? '—'}</td><td>{pc(r.reference)}</td><td>{pc(r.observed)}</td>
              <td>{effect(r.reference)}</td><td className={difference(r) ? 'iv-warn':''}>{difference(r) && '≠ '}{effect(r.observed)}</td>
            </tr>)}</tbody>
          </table>
        </div>
        {conflict && <p>Checking stopped at the first divergence. Later rows show the recorded effects only. A dash marks a missing row or absent write.</p>}
      </div>
      <section className="fx-stack" ref={details} aria-label="Selected instruction" tabIndex={-1}>
        <div className="iv-row"><h3 aria-live="polite">Order {order} · {current.observed ? 'Cycle '+current.observed.source_cycle:'No DUT retirement'}</h3>
          <button className="iv-link" onClick={() => jump(order)}>Back to row</button></div>
        <div className="rv-instruction"><code>{listing(current.reference) ?? 'No Spike instruction'}</code>
          {listing(current.reference) !== listing(current.observed) && <div>DUT · <code>{listing(current.observed) ?? 'Unknown'}</code></div>}</div>
        <Values row={current}/>
        {!current.observed && <p>Showing the last recorded DUT state. No effects are inferred after the final DUT retirement.</p>}
        <Registers data={data} order={order} choose={jump}/>
      </section>
    </div>
  </section>
}
