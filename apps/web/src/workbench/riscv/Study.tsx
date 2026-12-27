import { useEffect, useState } from 'react'
import type { KeyboardEvent } from 'react'
import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { Icon } from '../icons'
import { Facts } from '../views/shared'
import { Notice } from '../execution/common'
import { label, short } from '../execution/model'
import type { Client } from '../execution/api'
import { evidence, file, projection } from './api'
import { evidenceState, live, names, time } from './model'
import type { CaseName, Job, Slot } from './model'
import { Evidence, Program, Replays } from './Program'
import { Retirements } from './Retirements'

export const sections = ['Overview','Retirements','Program','Replays','Evidence'] as const
type Section = typeof sections[number]
export type View = {id:string;case:CaseName;panel:Section;order:number}
export const at = (id:string):View => ({id,case:'control',panel:'Overview',order:0})
export function selected(j:Job,c:Slot,panel:Section='Retirements'):View {
  return {id:j.id,case:c.case,panel,order:c.summary?.first_divergence?.order ?? 0}
}
export function verdict(c:Slot) {
  return c.summary?.verdict ? label(c.summary.verdict) : 'No design verdict'
}
function Clock({job}:{job:Job}) {
  const [now,tick] = useState(Date.now)
  useEffect(() => {
    const timer = setInterval(() => tick(Date.now()),1000)
    return () => clearInterval(timer)
  },[])
  const elapsed = Math.max(0,Math.floor(now/1000)-job.created_at)
  const budget = job.deadline-job.created_at
  return <span>{elapsed} s elapsed · {budget} s budget{elapsed >= budget && ' · Waiting for settlement'}</span>
}
function Events({job}:{job:Job}) {
  return <section className="fx-stack">
    <div className="iv-row"><h2>Activity</h2>
      {live(job) ? <Clock job={job}/> : job.finished_at && <small>{job.finished_at-job.created_at} s · Finished {time(job.finished_at)}</small>}</div>
    <ol className="fx-events">{job.events.slice().reverse().map(event => <li key={event.revision}>
      <time title={time(event.created_at)}>{new Date(event.created_at*1000).toLocaleTimeString()}</time>
      <div>{event.case && names[event.case]+' · '}<strong>{label(event.kind)}</strong>{event.reason && ' · '+event.reason}</div>
    </li>)}</ol>
  </section>
}
function Identity({job,slot}:{job:Job;slot:Slot}) {
  const s = slot.summary
  return <details className="fx-disclose">
    <summary>Attempt, signature and provenance</summary>
    <Facts rows={[
      ['Job',job.id],['Workspace',job.workspace_id],['Generation',job.generation],['Application',job.app_release],
      ['Producer release',job.release_id],['Preview SHA-256',job.preview_sha256],['Campaign',slot.campaign_id],
      ['Attempt',slot.attempt_id],['Native attempt',s?.native_attempt_id],['Parent',slot.parent_attempt_id ?? 'None'],
      ['Runner status',s?.execution_status],['Runner reason',s?.reason],['Provenance',s?.provenance],['Replay',s?.replay],
      ['Study environment',s?.study_environment_hash],
      ...Object.entries(s?.identity ?? {}), ...Object.entries(s?.failure_signature ?? {}),
    ]}/>
  </details>
}
function Overview({job,open}:{job:Job;open:(v:View)=>void}) {
  return <>
    <div className="rv-overview">
      {job.cases.map((c,i) => <div key={c.case} className="rv-case">
        <div><small>0{i+1} · {label(c.status)}</small><h3>{names[c.case]}</h3>
          <small>{c.parent_attempt_id ? 'From '+short(c.parent_attempt_id) : 'Independent case'}</small></div>
        <div><strong className={c.summary?.first_divergence ? 'iv-warn':''}>{live(job) ? 'Verdict pending' : verdict(c)}</strong>
          {c.summary && <p>{c.summary.retired_count} DUT rows · {c.summary.cycles} cycles · {c.summary.wall_time_seconds.toFixed(2)} s</p>}</div>
        <div>{c.summary && <><span>Provenance · {c.summary.provenance}</span><p>Replay · {label(c.summary.replay)}</p></>}</div>
        {c.summary && job.integrity === 'verified' && <button onClick={() => open(selected(job,c))}>Inspect {names[c.case].toLowerCase()}<Icon name="right"/></button>}
      </div>)}
    </div>
    {job.cases[1].summary?.first_divergence && job.cases[1].summary.accepted &&
      <p>The seeded case exposed the expected register fault. Both replays check the original control.</p>}
    <Events job={job}/>
  </>
}
type Props = {api:Client;job:Job;view:View;open:(v:View)=>void}
function Trace({api,job,view,open,slot}:{slot:Slot} & Props) {
  const {order} = view
  const report = useQuery({queryKey:['report',job.id,file(job,'report.json').sha256],
    queryFn:({signal}) => evidence(api,job,signal)})
  const trace = view.panel === 'Retirements' || view.panel === 'Program'
  const count = Math.max(slot.summary?.reference_count ?? 0,slot.summary?.retired_count ?? 0)
  const rows = useQuery({queryKey:['projection',job.id,slot.attempt_id,order],
    enabled:trace && order < count && !!report.data,placeholderData:keepPreviousData,
    queryFn:({signal}) => projection(api,job,slot,order,signal)})
  if (report.error) return <Notice error={report.error} retry={report.refetch}/>
  if (!report.data) return <p role="status">Checking report and manifest…</p>
  if (view.panel === 'Evidence') return <Evidence api={api} job={job} slot={slot}/>
  if (view.panel === 'Replays') return <Replays job={job} select={c => open(selected(job,c,'Program'))}/>
  if (!count) return <p>This case has no validated trace. Check its activity and evidence.</p>
  if (order >= count) return <p role="alert">Order {order} is outside this case. <button onClick={() => open(selected(job,slot))}>Open first available order</button></p>
  if (rows.error) return <Notice error={rows.error} retry={rows.refetch}/>
  if (!rows.data) return <p role="status">Reading retirement state…</p>
  const choose = (n:number) => open({...view,order:n,panel:'Retirements'})
  return view.panel === 'Program' ?
    <Program api={api} job={job} slot={slot} data={rows.data} choose={choose} study={report.data.profile} order={order}/> :
    <Retirements slot={slot} data={rows.data} order={order} choose={choose}/>
}
export function Study({api,job,view,open,duplicate,cancel,locked}:Props & {
  duplicate?:()=>void;cancel?:()=>void;locked:boolean
}) {
  const slot = job.cases.find(c => c.case === view.case)!
  const verified = job.integrity === 'verified'
  const panel = verified ? view.panel : 'Overview'
  const first = job.cases.find(c => c.summary?.first_divergence)
  function move(e:KeyboardEvent<HTMLButtonElement>,i:number) {
    const n = sections.length
    const keys:Record<string,number> = {ArrowRight:(i+1)%n,ArrowLeft:(i+n-1)%n,Home:0,End:n-1}
    if (!Object.hasOwn(keys,e.key)) return
    e.preventDefault()
    e.currentTarget.parentElement?.querySelectorAll('button')[keys[e.key]].focus()
  }
  return <>
    <div className="iv-row iv-title"><div><p className="iv-kicker">PicoRV32 / RV32I / Spike · {short(job.id)}</p>
      <div className="iv-headline"><h1>{panel === 'Overview' ? 'Four-case study' : names[slot.case]}</h1>
        <span className="iv-badge">{label(job.status)}</span></div>
      <p>{time(job.created_at)} · {evidenceState(job)}{verified && ' · Study '+job.outcome}</p></div>
      <div className="iv-actions">
        {verified && first && panel !== 'Retirements' && <button className="iv-primary" onClick={() => open(selected(job,first))}>
          First divergence<Icon name="arrow"/></button>}
        {duplicate && !live(job) && <button disabled={locked} onClick={duplicate}>Duplicate as draft</button>}
        {cancel && live(job) && <button disabled={locked || job.status === 'cancelling'} onClick={cancel}>Cancel job</button>}
      </div>
    </div>
    {job.reason && <div className="fx-strip">{job.reason}</div>}
    {job.integrity === 'damaged' ? <div role="alert" className="fx-notice">Evidence failed verification. Downloads and verdicts are withheld. Restore a verified backup in a fresh workspace.</div> :
      !verified && !live(job) && <p className="fx-strip">
        {job.status === 'timed_out' ? 'The time limit expired. Check capacity and the last recorded stage.' :
          job.status === 'cancelled' ? 'Cancellation settled. Review the activity before approving a new job.' :
            'Publication is incomplete. Check worker status in the Windows launcher.'} No architectural conclusion is available.</p>}
    {verified && <div className="iv-nav">
      <div role="tablist" aria-label="Study sections">{sections.map((s,i) =>
        <button key={s} role="tab" id={'rv-'+s} aria-selected={s === panel} aria-controls="rv-panel" tabIndex={s === panel ? 0:-1}
          className="iv-link" onKeyDown={e => move(e,i)} onClick={() => open({...view,panel:s})}>{s}</button>)}</div>
      <label className="fx-field">Case
        <select value={slot.case} onChange={e => open(selected(job,job.cases.find(c => c.case === e.target.value)!,panel === 'Overview' ? 'Retirements':panel))}>
          {job.cases.map(c => <option value={c.case} key={c.case}>{names[c.case]}</option>)}
        </select>
      </label>
    </div>}
    <div id="rv-panel" className="fx-stack" {...(verified ? {role:'tabpanel','aria-labelledby':'rv-'+panel} : {})}>
      {panel === 'Overview' ? <Overview job={job} open={open}/> :
        <Trace key={slot.attempt_id} api={api} job={job} view={view} open={open} slot={slot}/>}
      <Identity job={job} slot={slot}/>
    </div>
  </>
}
