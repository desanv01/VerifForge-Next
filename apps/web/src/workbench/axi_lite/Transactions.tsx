import { useState } from 'react'
import { byteAt, channels, hex, lanes, ledger, mask, offsets, response } from './ledger'
import type { Transaction } from './ledger'
import type { Detail } from './model'

export function StepLinks({t,go,edge}:{t:Transaction;go:(i:number)=>void;edge?:number}) {
  const link = (s:string,i?:number) => i == null ? null :
    <button key={s+i} aria-pressed={edge === i} onClick={() => go(i)}>{s} {i}</button>
  return <div className="iv-actions">
    {t.kind === 'Read' ? link('AR',t.start) : <>{link('AW',t.aw)}{link('W',t.w)}</>}
    {t.stalls.map(i => link('Stall',i))}
    {link(t.kind === 'Read' ? 'R':'B',t.end)}
    {link('Reset',t.reset)}
  </div>
}

export function transactionText(t:Transaction) {
  const address = t.address == null ? 'awaiting address' : '0x'+hex(t.address,2)
  if (t.kind === 'Write') return 'Write '+address+' · '+(t.data == null ? 'awaiting data' : hex(t.data)+' / '+mask(t.strobe!))
  return 'Read '+address+' · '+(t.returned == null ? 'no data' : hex(t.returned))
}

export function Transactions({c,edge,go}:{c:Detail;edge:number;go:(i:number)=>void}) {
  const {transactions,rows} = ledger(c)
  const [filter,set] = useState('All')
  const selected = transactions.filter(t => filter === 'All' || t.kind === filter ||
    filter === 'Stalled' && t.stalls.length || filter === 'Reset' && t.reset != null || filter === 'Errors' && t.resp === 2)
  return <>
    <div className="iv-row"><h2>Accepted requests · {transactions.length}</h2>
      <select aria-label="Filter transactions" value={filter} onChange={e => set(e.target.value)}>
        {['All','Read','Write','Stalled','Reset','Errors'].map(x => <option key={x}>{x}</option>)}</select></div>
    <p>In order of first acceptance. Follow a handshake to the timing diagram. Values are hexadecimal, masks are binary.</p>
    <div className="ar-path ax-transactions">
      {selected.map(t => <div key={t.kind+t.start} className={rows[edge].active.includes(t) ? 'ax-current':''}>
        <div><strong>{transactionText(t)}</strong>
          <p>{t.kind === 'Read' ? 'Snapshot '+hex(t.before!) :
            t.after != null ? 'Model '+hex(t.before!)+' → '+hex(t.after) :
              t.commit == null ? 'Unpaired write' : 'Outside map · No update'}</p></div>
        <StepLinks t={t} edge={edge} go={go}/>
        <span>{t.reset != null ? 'Cancelled by reset' : t.end == null ? 'Pending' : response(t.resp!)}
          {t.end != null && ' · '+(t.end-t.start)+' edges'}</span>
      </div>)}
      {!selected.length && <p>No matching transactions.</p>}
    </div>
  </>
}

export function Values({c,i,base=16,go}:{c:Detail;i:number;base?:number;go?:(edge:number)=>void}) {
  if (!c.observed?.[i]) return <p>No sample at this edge.</p>
  const row = ledger(c).rows[i]
  const current = row.response?.request ?? row.active[0]
  const write = current?.kind === 'Write' ? current : current?.writes?.at(-1)
  const sample = c.observed[i]
  const expected = row.response?.data
  const active = channels(c.stimulus[i],sample,base).filter(x => x.valid)
  const value = (n:number) => base === 16 ? hex(n) : String(n)
  const observed = expected == null ? undefined : sample.r_data
  const changed = lanes.filter(k => observed != null && byteAt(observed,k) !== byteAt(expected!,k))
  const bytes = (label:string,n:number) => <div><span>{label}</span>{lanes.map(k =>
    <code key={k} className={changed.includes(k) && (label === 'Read' || label === 'Expected') ? 'iv-bad':''}>{hex(byteAt(n,k),2)}</code>)}</div>
  return <div className="fx-stack ax-inspector">
    <div>
      {!c.stimulus[i].reset_n ? <strong>Reset · Clear and cancel</strong> :
        !active.length ? <strong>No active offers</strong> : active.map(x => <div key={x.name}>
          <strong>{x.name} {x.transfer ? 'transfer':'stalled'}</strong> · <code>{x.data} {x.detail}</code></div>)}
      {i >= c.check!.checked_cycles && <p className="iv-warn">Recorded after scoring stopped</p>}
    </div>
    {write && write.before != null && write.commit! <= i && <div className="ax-byteview">
      <p className="iv-kicker">Byte lanes · Hex · Write at {write.commit}</p>
      <div className="ax-bytes">
        <div><span>Lane</span>{lanes.map(k => <strong key={k}>{k}</strong>)}</div>
        {bytes('Before',write.before)}{bytes('WDATA',write.data!)}
        <div><span>WSTRB</span>{lanes.map(k => <span className={write.strobe! & (1<<k) ? 'iv-good':''} key={k}>{(write.strobe!>>k)&1}</span>)}</div>
        {bytes('Expected',expected ?? write.after!)}
        {observed != null && bytes('Read',observed)}
      </div>
      {!!changed.length && <p className="iv-warn">Byte{changed.length === 1 ? '' : 's'} {changed.join(' and ')} changed
        {changed.every(k => !(write.strobe! & (1<<k))) && ' with strobes clear'}.</p>}
    </div>}
    {expected != null && <p>Expected {response(row.response!.resp)} · <code>{value(expected)}</code></p>}
    {go && current && <div className="ar-path">
      <p className="iv-kicker">Follow the handshakes</p>
      {current.writes?.slice(-2).map(t => <StepLinks key={t.start} edge={i} t={t} go={go}/>)}
      {row.active.map(t => <StepLinks key={t.kind+t.start} edge={i} t={t} go={go}/>)}
    </div>}
    <div>
      <div className="ax-registers">
        <div><span>Offset</span><span>Model</span><span>Last read</span></div>
        {offsets.map((a,k) => <div key={k}><span>0x{hex(a,2)}</span><code>{value(row.registers[k])}</code>
          <code>{row.reads[k] == null ? '—' : value(row.reads[k])}</code></div>)}
      </div>
      <p>Model after edge · Last transferred read since reset</p>
    </div>
  </div>
}
