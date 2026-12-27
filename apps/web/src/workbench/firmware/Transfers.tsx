import { useLayoutEffect, useRef, useState } from 'react'
import type { KeyboardEvent, ReactNode } from 'react'
import type { Client } from '../execution/api'
import { Icon } from '../icons'
import { Facts } from '../views/shared'
import { header, hex, register } from './model'
import type { Job, Slot, Study } from './model'
import { differs, mask, operations, strobes, value, word } from './projection'
import type { Bus, MMIO, Trace } from './projection'
import { Source } from './Program'

type Props = {api:Client;job:Job;slot:Slot;data:Trace;study:Study;index:number;choose:(index:number)=>void;program:()=>void}
const lanes = [0,1,2,3]
const byte = (word:number,i:number) => hex(word >>> (8*i) & 255,2).slice(2)
export function Effect({m}:{m:MMIO}) {
  return <section>
    <div className="iv-row"><h3>{register(m.address)} · Register model</h3>
      <code>{hex(m.model_before)} → {hex(m.model_after)}</code></div>
    <div className="iv-lanes">
      <div><span>Lane</span>{lanes.map(i => <code key={i}>{i}</code>)}</div>
      {(['Before','Bus word','Write','After'] as const).map(row =>
        <div key={row}><span>{row}</span>{lanes.map(i => {
          const enabled = !!(m.write_strobes & 1<<i)
          return <code key={i} className={enabled && row !== 'Before' ? 'iv-good':''}>{row === 'Write' ? enabled ? 'On':'Off':
            byte(row === 'Before' ? m.model_before:row === 'Bus word' ? word(m):m.model_after,i)}</code>
        })}</div>)}
    </div>
    <p>Little endian · Lane 0 holds the least significant byte. {m.write_strobes ?
      'The model updates only enabled bytes.':'A read leaves the word unchanged.'}</p>
  </section>
}
function Inspector({m,data,program,choose,...props}:Props & {m:MMIO}) {
  const [source,jump] = useState<{path:string;line:number}>()
  const sourceRef = useRef<HTMLDivElement>(null)
  const ins = data.disassembly.find(i => i.address === m.pc)!
  function locate(path:string,line:number) {
    jump({path,line})
    requestAnimationFrame(() => sourceRef.current?.focus())
  }
  const event = data.events[m.order]
  return <aside className="fw-inspector fx-stack" aria-label="Transfer inspector">
    <div>
      <div className="iv-row"><h2>MMIO {m.mmio_sequence} · {operations[m.mmio_sequence]}</h2>
        <strong className={differs(m) ? 'iv-warn':'iv-ok'}><Icon name={differs(m) ? 'alert':'check'}/> {differs(m) ? 'Mismatch':'Match'}</strong></div>
      <div className="fw-values">
        <div><span>Check</span><span>Expected</span><span>Observed</span></div>
        {[
          ['Register',register(m.expected_address),register(m.address)],
          ['Address',hex(m.expected_address),hex(m.address)],
          ['Strobes',strobes(m.expected_strobes),strobes(m.write_strobes)],
          ['Data',hex(m.expected_data),hex(value(m))],
        ].map(([k,a,b]) => <div key={k}><span>{k}</span><code>{a}</code><code className={a !== b ? 'iv-bad':''}>{b}</code></div>)}
      </div>
      <p>{m.width_bits}-bit {m.write_strobes ? 'store':'load'} · Effective {hex(m.effective_address)}
        {m.write_strobes !== 0 && <> · Expanded mask {hex(mask(m.write_strobes))}</>}</p>
    </div>
    <Effect m={m}/>
    <div className="fw-instruction">
      <strong>Bus {m.sequence} · cycle {m.cycle} → order {m.order} · cycle {m.retirement_cycle}</strong>
      <code>{hex(m.pc)} · {hex(m.encoding)} · {ins.mnemonic} {ins.operands.split(' #')[0]}</code>
      <code>RVFI read {strobes(event.rvfi_mem_rmask)} · write {strobes(event.rvfi_mem_wmask)}</code>
    </div>
    <div className="iv-actions">
      {m.header_line && <button onClick={() => locate(header(props.slot.case),m.header_line!)}>{register(m.expected_address)}_ADDR</button>}
      <button onClick={() => locate(m.source,m.line)}>{m.source} · line {m.line}</button>
      <button onClick={program}>Disassembly</button>
      <button onClick={() => locate('native_registers.sv',m.rtl_line)}>RTL decode</button>
      <button onClick={() => locate('harness.py',47+Math.floor(m.mmio_sequence/2))}>Checker</button>
      {m.mmio_sequence === 2 && data.mmio[3] && <button onClick={() => choose(3)}>Independent probe</button>}
    </div>
    {source && <div ref={sourceRef} tabIndex={-1}>
      <Source key={source.path+source.line} study={props.study} context={props} location={source}/></div>}
  </aside>
}
function move(e:KeyboardEvent<HTMLButtonElement>,index:number,total:number,select:(n:number)=>void) {
  const keys:Record<string,number> = {ArrowRight:index+1,ArrowDown:index+1,ArrowUp:index-1,ArrowLeft:index-1,Home:0,End:total-1}
  if (!Object.hasOwn(keys,e.key)) return
  e.preventDefault()
  const n = Math.max(0,Math.min(total-1,keys[e.key]))
  const owner = e.currentTarget.closest('[data-sequence]')
  owner?.querySelectorAll<HTMLButtonElement>('button')[n]?.focus()
  select(n)
}
export function Grid({name,columns,children,selected}:{name:string;columns:string[];children:ReactNode;selected?:number}) {
  const el = useRef<HTMLDivElement>(null)
  useLayoutEffect(() => {
    const frame = el.current, row = frame?.querySelector<HTMLElement>('.iv-picked')
    if (frame && row && selected !== undefined) frame.scrollTop = row.offsetTop - frame.clientHeight/2
  },[name,selected])
  return <div className="iv-scroll fw-grid" ref={el} tabIndex={0} role="region" aria-label={name}>
    <table className="iv-table"><thead><tr>{columns.map(k => <th scope="col" key={k}>{k}</th>)}</tr></thead>
      <tbody>{children}</tbody></table>
  </div>
}
const kind = (t:Bus) => t.instruction ? 'Fetch':(register(t.address) ? 'MMIO':t.address === 0x8000ff00 ? 'Mailbox':'RAM')+(t.write_strobes ? ' write':' read')
function Timeline({data,index,choose,mode,slot}:Props & {mode:string}) {
  const m = data.mmio[index]
  const retirement = mode === 'Retirement order'
  const pageSize = 24
  const total = retirement ? data.events.length:slot.summary!.cycles
  const selected = retirement ? m.order:m.cycle
  const [page,show] = useState(Math.floor(selected/pageSize))
  const start = page*pageSize, end = Math.min(total,start+pageSize)
  const rows = Array.from({length:end-start},(_,i) => start+i)
  const jump = (n:number) => show(Math.floor(n/pageSize))
  const numbers = retirement ? 'Orders':'Cycles'
  return <div className="fx-stack">
    <div className="iv-row"><strong>{numbers} {start}–{end-1} · {total} total</strong>
      <div className="iv-actions">
        <button disabled={!page} onClick={() => show(page-1)}>Previous</button>
        <button onClick={() => jump(selected)}>Locate MMIO {index}</button>
        <button disabled={end === total} onClick={() => show(page+1)}>Next</button>
      </div></div>
    <Grid name={mode} selected={selected} columns={retirement ?
      ['Order','Cycle','PC','Encoding','RD','Value','Read mask','Write mask','Bus','MMIO'] :
      ['Cycle','Reset','Valid','Ready','Bus','Operation','Address','Write word','Read word','Strobes','RVFI order','MMIO']}>
      {rows.map(n => {
        const e = retirement ? data.events[n]:data.events.find(event => event.cycle === n)
        const bus = data.transfers.find(b => retirement ? data.byBus.get(b.sequence) === e:b.cycle === n)
        const target = bus && data.mmio.find(t => t.sequence === bus.sequence)
        return <tr key={n} className={n === selected ? 'iv-picked':''}>
          <th scope="row">{n}</th>
          {retirement && e ? <>
            <td>{e.cycle}</td><td>{hex(e.rvfi_pc_rdata)}</td><td>{hex(e.rvfi_insn)}</td><td>{'x'+e.rvfi_rd_addr}</td>
            <td>{hex(e.rvfi_rd_wdata)}</td><td>{strobes(e.rvfi_mem_rmask)}</td><td>{strobes(e.rvfi_mem_wmask)}</td><td>{bus?.sequence ?? '—'}</td>
          </> : <>
            <td>{n < data.timing.release_cycle ? 'Held':'Off'}</td><td>{bus || data.timing.stall_cycles.includes(n) ? 1:0}</td><td>{bus ? 1:0}</td>
            <td>{bus?.sequence ?? '—'}</td><td>{bus ? kind(bus):data.timing.stall_cycles.includes(n) ? 'Stall':'—'}</td>
            <td>{bus && hex(bus.address)}</td><td>{bus && hex(bus.write_data)}</td><td>{bus && hex(bus.read_data)}</td>
            <td>{bus && strobes(bus.write_strobes)}</td><td>{e?.rvfi_order ?? '—'}</td>
          </>}
          <td>{target && <button className="iv-link" onClick={() => choose(target.mmio_sequence)}>MMIO {target.mmio_sequence}</button>}</td>
        </tr>
      })}
    </Grid>
    <p>Zero-based indices · The bus is sampled before the edge and retirement after it. Only accepted transfers advance the bus sequence.
      Fetches can be speculative. {data.timing.stall_cycles.length} stalled cycles.</p>
  </div>
}
export function Transfers(props:Props) {
  const {data,index,choose} = props
  const m = data.mmio[index]
  const [mode,set] = useState('MMIO')
  if (!m) return <p role="alert">This operation was not reached. <button onClick={() => choose(0)}>Open first transfer</button></p>
  const switchTo = (n:number) => {set('MMIO');choose(n)}
  const probe = data.mmio[3]
  return <>
    {m.mmio_sequence === 2 && m.address !== m.expected_address && <div className="fw-callout">
      <strong>STATUS targeted DATA · {hex(m.address)} instead of {hex(m.expected_address)}</strong>
      <p>Both addresses decode correctly. The header aliases STATUS to DATA.
        {probe && <> The independent load from {hex(probe.address)} returned {hex(probe.read_data)}.</>}</p>
    </div>}
    <div className="iv-row">
      <div className="fw-picker" role="group" aria-label="Timeline">
        {['MMIO','Raw cycles','Retirement order'].map(k => <button key={k} aria-pressed={mode === k} onClick={() => set(k)}>{k}</button>)}
      </div>
      <small>MMIO {index} · Bus {m.sequence} · Cycle {m.cycle} · Order {m.order}</small>
    </div>
    {mode === 'MMIO' ? <div className="fw-split">
      <div className="fx-stack">
        <div className="fw-rail" data-sequence="" role="group" aria-label="MMIO operations">
          {data.mmio.map((t,i) => <button key={i} className={differs(t) ? 'iv-bad':''} aria-pressed={i === index}
            aria-label={'MMIO '+i+', cycle '+t.cycle+', '+operations[i]} tabIndex={i === index ? 0:-1}
            onKeyDown={e => move(e,i,data.mmio.length,choose)} onClick={() => choose(i)}>
            <span>{i}</span><strong>{t.write_strobes ? 'W':'R'}{differs(t) && '!'}</strong><span>{t.cycle}</span>
          </button>)}
        </div>
        <Grid name="Accepted MMIO transfers" columns={['MMIO','Bus','Cycle','Register','Address','Bus word','Strobe']}>
          {data.mmio.map((t,i) => <tr key={i} className={i === index ? 'iv-picked':''}>
            <th scope="row"><button className="iv-link" aria-pressed={i === index} onClick={() => choose(i)}>{i} · {t.write_strobes ? 'Write':'Read'}</button></th>
            <td>{t.sequence}</td><td>{t.cycle}</td><td>{register(t.address)}{differs(t) && ' !'}</td>
            <td>{hex(t.address)}</td><td>{hex(word(t))}</td><td>{hex(t.write_strobes,1)}</td>
          </tr>)}
        </Grid>
        <p>W = write · R = read · ! = mismatch. The table shows full bus words. The checker compares enabled bytes for writes.</p>
        <details className="fx-disclose"><summary>Raw bus and retirement fields</summary>
          <Facts rows={[...Object.entries(data.transfers[m.sequence]).map(([k,v]):[string,string] => [k,String(v)]),
            ...Object.entries(data.events[m.order]).map(([k,v]):[string,string] => ['RVFI · '+k,String(v)])]}/></details>
      </div>
      <Inspector key={index} {...props} m={m}/>
    </div> : <Timeline key={mode+index} {...props} mode={mode} choose={switchTo}/>}
  </>
}
