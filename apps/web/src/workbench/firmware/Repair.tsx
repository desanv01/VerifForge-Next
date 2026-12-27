import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Facts } from '../views/shared'
import { Notice } from '../execution/common'
import type { Client } from '../execution/api'
import { label, short } from '../execution/model'
import { projection } from './api'
import { Save } from './Evidence'
import { decisions, file, hex, names, programFiles, register, time, verdict } from './model'
import type { Decision, Job, Slot, Study } from './model'
import { operations, strobes, word } from './projection'
import type { MMIO } from './projection'
import { Diff } from './Program'
import { Effect, Grid } from './Transfers'

type Pair = {job:Job;original:Job;inspect:(job:Job,c:Slot,index:number)=>void}
export function useTrace(api:Client,job:Job,slot:Slot,study:Study,enabled:boolean) {
  return useQuery({queryKey:['trace',job.id,job.version_id,slot.attempt_id],
    queryFn:({signal}) => projection(api,job,slot,study,signal),enabled:enabled && !!slot.summary?.retired_count,
    staleTime:Infinity,gcTime:120000})
}
function CaseDetail({name,m,inspect}:{name:string;m?:MMIO;inspect:()=>void}) {
  return <section className="iv-card fx-stack"><h3>{name}</h3>
    {m ? <>
      <div className="fw-instruction"><strong>{register(m.address)} · {hex(m.address)}</strong>
        <code>Bus {m.sequence} · Cycle {m.cycle}</code>
        <code>Order {m.order} · Retired at {m.retirement_cycle}</code>
        <code>PC {hex(m.pc)} · {hex(m.encoding)}</code>
        <code>{m.width_bits}-bit {m.write_strobes ? 'store':'load'} · {hex(m.effective_address)}</code>
        <code>Bus word {hex(word(m))} · Strobes {strobes(m.write_strobes)}</code></div>
      <Effect m={m}/>
      <button onClick={inspect}>Inspect {name.toLowerCase()} · {m.source} line {m.line}</button>
    </> : <p>Not reached</p>}
  </section>
}
export function Repair({api,job,original,study,index,select,inspect}:Pair & {
  api:Client;study:Study;index:number;select:(index:number)=>void
}) {
  const bad = original.cases[1], candidate = job.cases[1]
  const a = useTrace(api,original,bad,study,true)
  const b = useTrace(api,job,candidate,study,true)
  const [order,toggle] = useState(false)
  if (a.error || b.error) return <Notice error={a.error || b.error} retry={() => {void a.refetch();void b.refetch()}}/>
  if (!candidate.summary?.retired_count) return <p>No corrected trace was published. Inspect the validation activity and evidence.</p>
  if (!a.data || !b.data) return <p role="status">Checking both observations…</p>
  const before = a.data.mmio, after = b.data.mmio
  const location = (m?:MMIO) => m ? (order ? m.order+' / '+m.retirement_cycle:m.sequence+' / '+m.cycle):'Not reached'
  const delta = before[index] && after[index] ? before[index].cycle-after[index].cycle:null
  const diff = file(job,'candidate/candidate.diff')
  return <>
    <div className="iv-row"><div><h2>Original / Corrected</h2>
      <p>Aligned by intended operation. Each program keeps its own timing.</p></div>
      <div className="fw-picker" role="group" aria-label="Comparison coordinates">
        <button aria-pressed={!order} onClick={() => toggle(false)}>Raw cycles</button>
        <button aria-pressed={order} onClick={() => toggle(true)}>Retirement order</button>
      </div>
    </div>
    <div className="fw-callout"><strong>MMIO {index} · {operations[index]}</strong>
      <p>{delta === null ? 'This operation was not reached by both programs.' :
        !delta ? 'Both programs transfer on the same cycle.' :
          'The corrected transfer occurs '+Math.abs(delta)+' cycles '+(delta > 0 ? 'earlier':'later')+' ('+after[index].cycle+' vs '+before[index].cycle+').'}</p>
    </div>
    <div className="fx-two">
      <CaseDetail name="Original" m={before[index]} inspect={() => inspect(original,bad,index)}/>
      <CaseDetail name="Corrected" m={after[index]} inspect={() => inspect(job,candidate,index)}/>
    </div>
    <p>{order ? 'Retirement order / cycle':'Bus sequence / cycle'} · The original returns early after its independent STATUS load.</p>
    <Grid name="Operation comparison" columns={['MMIO','Intended operation','Original','Original target','Corrected','Corrected target']}>
      {operations.map((name,i) => <tr key={name} className={i === index ? 'iv-picked':''}>
        <th scope="row"><button className="iv-link" aria-pressed={i === index} aria-label={'Compare MMIO '+i+' '+name} onClick={() => select(i)}>{i}</button></th>
        <td>{name}</td><td>{location(before[i])}</td><td>{before[i] && register(before[i].address)}</td>
        <td>{location(after[i])}</td><td>{after[i] && register(after[i].address)}</td></tr>)}
    </Grid>
    <Diff study={study}/>
    {diff && <Save api={api} job={job} item={diff}>Download candidate.diff</Save>}
    <Facts rows={[[ 'Original attempt',bad.attempt_id],['Corrected attempt',candidate.attempt_id],
      ['Protected checker',candidate.summary.identity?.checker_hash],['Protected contract',candidate.summary.identity?.contract_hash],
      ['Original header',bad.summary?.selected_header_hash],['Restored header',candidate.summary.selected_header_hash],
      ['Diff SHA-256',candidate.summary.candidate_diff_sha256]]}/>
  </>
}
export function Replays({job,original,inspect}:Pair) {
  const [corrected,pick] = useState(false)
  const owner = corrected ? job:original
  const parent = owner.cases[1]
  const children = corrected ? job.cases.slice(3):[job.cases[0],job.cases[2]]
  const checks = [...programFiles,'observation.json','cycles.json','check.json','source_hash','checker_hash','contract_hash','environment_hash']
  function compare(k:string,c:Slot) {
    const hash = (job:Job,c:Slot) => k.endsWith('_hash') ? c.summary?.identity?.[k]:file(job,c.case+'/'+k)?.sha256
    const a = hash(owner,parent), b = hash(job,c)
    return !a || !b ? 'Unavailable':a === b ? 'Identical':'Different'
  }
  return <>
    <div className="iv-row"><h2>Replay comparison</h2><div className="fw-picker" role="group" aria-label="Replay parent">
      <button aria-pressed={!corrected} onClick={() => pick(false)}>Original</button>
      <button aria-pressed={corrected} onClick={() => pick(true)}>Corrected</button>
    </div></div>
    <div className="iv-actions"><button onClick={() => inspect(owner,parent,2)}>Open {names[parent.case].toLowerCase()} parent</button>
      <code>{parent.attempt_id}</code></div>
    <div className="fx-two">{children.map((c,i) => {
      const s = c.summary
      const first = checks.find(k => compare(k,c) === 'Different')
      return <section className="iv-card fx-stack" key={c.case}><h3>{names[c.case]}</h3>
        <p>{i ? 'Uses the sealed program without compiling firmware. Rebuilds RTL.' : 'Rebuilds firmware from the parent sources and runs fresh RTL.'}</p>
        <Facts rows={[[ 'Direct parent',c.parent_attempt_id],['Attempt',c.attempt_id],['Execution',label(c.status)],['Design',verdict(c)],
          ['Provenance',s?.provenance],['Replay',s && label(s.replay)],['Failure signature',s?.failure_signature?.signature_hash ?? 'None']]}/>
        {first && <p className="iv-warn">First difference · {first}</p>}
        {s && !s.accepted && <p>{s.reason}</p>}
        {s && <button onClick={() => inspect(job,c,2)}>Inspect {names[c.case].toLowerCase()}</button>}
      </section>
    })}</div>
    <Grid name="Replay identities" columns={['Compared to '+names[parent.case],'Recompiled','Saved']}>
      {checks.map(k => <tr key={k}><th scope="row">{k}</th>
        {children.map(c => <td key={c.case}>{compare(k,c)}</td>)}</tr>)}
    </Grid>
    <p>Each replay has a separate attempt, execution receipt and evidence IDs, even when the bytes match.</p>
  </>
}
export function Review({job,decide,locked,readOnly}:{job:Job;decide:(decision:Decision)=>void;locked:boolean;readOnly:boolean}) {
  const latest = job.reviews.at(-1)
  return <section className="fx-stack iv-card">
    <div className="iv-row"><h2>Human review</h2>
      <strong role="status">{latest ? 'Recorded · '+label(latest.decision):'Awaiting review'}</strong></div>
    <p>{job.outcome === 'eligible' ? 'Eligible within this fixed study. Review the corrected write, independent probe, neighboring registers and all four replays.' :
      'Acceptance is withheld. Inspect the first unsuccessful check before resolving this version.'}
      {' '}Recording a decision leaves the project and evidence unchanged.</p>
    {!readOnly && <div className="iv-actions">{decisions.map(k => <button key={k} className={k === 'accept' ? 'iv-primary':''}
      disabled={locked || (k === 'accept' && job.outcome !== 'eligible')} onClick={() => decide(k)}>{label(k)}</button>)}</div>}
    {job.reviews.length > 0 && <details className="fx-disclose"><summary>Review history · {short(job.version_id!)}</summary>
      <ol className="fx-events">{job.reviews.slice().reverse().map(r => <li key={r.id}><time>{time(r.created_at)}</time>
        <span>{label(r.decision)} · Revision {r.revision} · {r.id}</span></li>)}</ol></details>}
  </section>
}
