import { useEffect, useState } from 'react'
import type { KeyboardEvent, ReactNode } from 'react'
import { Icon } from '../icons'
import { Facts } from '../views/shared'
import { Notice } from '../execution/common'
import type { Client } from '../execution/api'
import { label, short } from '../execution/model'
import { codes, evidenceState, live, names, parentOf, reproduced, same, time, title, verdict } from './model'
import type { Case, Decision, Job, Slot, Study } from './model'
import { Diff, Program } from './Program'
import { Transfers } from './Transfers'
import { Evidence } from './Evidence'
import { Repair, Replays, Review, useTrace } from './Repair'

export const sections = ['Overview','Transfers','Program','Repair','Replays','Evidence'] as const
type Section = typeof sections[number]
export type View = {id:string;case:Case|'auto';panel:Section;index:number;version:string}
export const at = (id:string):View => ({id,case:'auto',panel:'Overview',index:2,version:''})
export function selected(j:Job,c:Slot,panel:Section='Transfers'):View {
  return {id:j.id,version:j.version_id ?? '',case:c.case,panel,index:c.summary?.first_conflict?.mmio_sequence ?? 2}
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
    <Facts rows={[[ 'Job',job.id],['Version',job.version_id],['Workspace',job.workspace_id],['Generation',job.generation],
      ['Application',job.app_release],['Producer',job.release_id],['Preview SHA-256',job.preview_sha256],['Campaign',slot.campaign_id],
      ['Attempt',slot.attempt_id],['Parent',slot.parent_attempt_id ?? 'None'],['Execution',s?.execution_status],['Runner reason',s?.reason],
      ['Verdict',verdict(slot)],['Provenance',s?.provenance],['Replay',s?.replay],['Mailbox',s?.mailbox],['Termination',s?.termination],
      ['Environment receipt',s?.study_environment_hash],['Execution SHA-256',s?.execution_sha256],['Observation SHA-256',s?.observation_sha256],
      ['Header SHA-256',s?.selected_header_hash],['Preserved original',s?.original_bad_hash],
      ...Object.entries(s?.identity ?? {}),...Object.entries(s?.failure_signature ?? {})]}/>
  </details>
}
type Props = {api:Client;job:Job;jobs:Job[];original?:Job;study?:Study;view:View;open:(v:View)=>void;readOnly:boolean
  correct:(trigger:HTMLButtonElement)=>void;canReview:boolean;locked:boolean;decide:(decision:Decision)=>void;cancel:ReactNode}
function Overview({job,open,study}:Props) {
  const current = job.cases.find(c => c.status === 'running')
  const count = job.cases.filter(c => c.status === 'completed').length
  const last = job.events.at(-1)
  return <>
    <div className="iv-row">
      <strong role="status">{count} of {job.cases.length} completed{current && ' · '+names[current.case]}
        {last && live(job) && ' · '+label(last.kind)}</strong>
      <small>Deadline {time(job.deadline)} · 60 s settlement allowance</small>
    </div>
    <div className="fw-overview">{job.cases.map(c => {
      const s = c.summary
      return <div className="fw-case" key={c.case}>
        <div><small>{codes[c.case]} · {label(c.status)}</small><h3>{names[c.case]}</h3>
          <small>{c.parent_attempt_id ? 'From '+short(c.parent_attempt_id):'Independent case'}</small></div>
        <div><strong className={s?.first_conflict ? 'iv-warn':''}>{live(job) ? 'Verdict pending':verdict(c)}</strong>
          {s && <p>{s.mmio_count} MMIO · {s.transfer_count} bus · {s.retired_count} retired<br/>{s.cycles} cycles · {s.wall_time_seconds.toFixed(2)} s</p>}</div>
        <div>{s && <><span>Provenance · {label(s.provenance)}</span><p>Replay · {label(s.replay)}</p>
          {!s.accepted && <p className="iv-warn">{s.reason}</p>}</>}</div>
        {s && <button disabled={!study} onClick={() => open(selected(job,c,s.retired_count ? 'Transfers':'Evidence'))}>
          Inspect {names[c.case].toLowerCase()}<Icon name="right"/></button>}
      </div>
    })}</div>
    {reproduced(job) && <p>The control passed. The original reached the expected STATUS address conflict and returned failure to the mailbox.</p>}
    <Events job={job}/>
  </>
}
function CaseTrace({api,job,slot,study,view,open}:{api:Client;job:Job;slot:Slot;study:Study;view:View;open:(view:View)=>void}) {
  const trace = useTrace(api,job,slot,study,true)
  if (!slot.summary?.retired_count) return <p>This case has no validated trace. Check the activity and evidence.</p>
  if (trace.error) return <Notice error={trace.error} retry={trace.refetch}/>
  if (!trace.data) return <p role="status">Checking the bus and retirement trace…</p>
  const props = {api,job,slot,study,data:trace.data,index:view.index,choose:(index:number) => open({...view,index,panel:'Transfers'})}
  return view.panel === 'Program' ? <Program {...props}/> :
    <Transfers {...props} program={() => open({...view,panel:'Program'})}/>
}
function Failure({job}:{job:Job}) {
  if (live(job) || job.integrity === 'verified' && job.status === 'completed') return null
  const reason = job.integrity === 'damaged' ? 'Evidence failed verification. Downloads and verdicts are withheld. Restore a verified backup into a fresh workspace.' :
    job.status === 'timed_out' ? 'The time limit expired. Check capacity and the last recorded stage.' :
    job.status === 'cancelled' ? 'Cancellation settled. Review activity before starting a new draft.' :
    job.status === 'interrupted' ? 'The worker stopped. Recover in the launcher before retrying.' :
    job.integrity === 'verified' ? 'Open the failed case and its logs in Evidence. A build failure leaves the design inconclusive.' :
    'Publication is incomplete. Check the worker and storage in the launcher. No design conclusion is available.'
  return <div className="fx-notice" role="alert">{reason} Reference · {job.id} / revision {job.revision}</div>
}
export function Investigation(props:Props) {
  const {api,job,jobs,view,open,original,study,cancel,readOnly,canReview,correct} = props
  const verified = job.integrity === 'verified'
  const panel = verified ? view.panel:'Overview'
  const slot = job.cases.find(c => c.case === view.case) ?? job.cases[1]
  const first = job.cases.find(c => c.summary?.first_conflict && c.summary.accepted)
  const validations = reproduced(job) ? jobs.filter(j => same(j.parent,parentOf(job))):[]
  const inspect = (j:Job,c:Slot,index:number) => open({...selected(j,c),index})
  const correction = !readOnly && reproduced(job) &&
    <button className="iv-primary" disabled={!canReview} onClick={e => correct(e.currentTarget)}>Review correction<Icon name="arrow"/></button>
  function move(e:KeyboardEvent<HTMLButtonElement>,i:number) {
    const n = sections.length
    const keys:Record<string,number> = {ArrowRight:(i+1)%n,ArrowLeft:(i+n-1)%n,Home:0,End:n-1}
    if (!Object.hasOwn(keys,e.key)) return
    e.preventDefault()
    e.currentTarget.parentElement?.querySelectorAll('button')[keys[e.key]].focus()
  }

  return <>
    <div className="iv-row iv-title"><div><p className="iv-kicker">PicoRV32 / RV32I / STATUS · {short(job.id)}</p>
      <div className="iv-headline"><h1>{title(job)}</h1><span className="iv-badge">{label(job.status)}</span></div>
      <p>{time(job.created_at)} · {evidenceState(job)}{verified && ' · '+label(job.outcome)}</p></div>
      <div className="iv-actions">
        {first && <button className={panel === 'Overview' ? 'iv-primary':''} disabled={!study}
          onClick={() => open(selected(job,first))}>First wrong transfer<Icon name="arrow"/></button>}
        {panel !== 'Repair' && correction}
        {cancel}
        {!readOnly && !live(job) && panel === 'Overview' && <button onClick={() => open(at('new'))}>New draft</button>}
      </div>
    </div>
    {job.reason && <div className="fx-strip">{job.reason}</div>}
    <Failure job={job}/>
    {verified && <div className="iv-nav fw-tabs">
      <div role="tablist" aria-label="Study sections">{sections.map((s,i) =>
        <button key={s} role="tab" id={'fw-'+s} aria-selected={s === panel} aria-controls="fw-panel" tabIndex={s === panel ? 0:-1}
          className="iv-link" onKeyDown={e => move(e,i)} onClick={() => open({...view,case:slot.case,panel:s})}>{s}</button>)}</div>
      <div className="iv-actions">
        <label className="fx-field">Case
          <select value={slot.case} onChange={e => open(selected(job,job.cases.find(c => c.case === e.target.value)!,
            ['Overview','Repair','Replays'].includes(panel) ? 'Transfers':panel))}>
            {job.cases.map(c => <option value={c.case} key={c.case}>{codes[c.case]} · {names[c.case]}</option>)}
          </select>
        </label>
        <small>{verdict(slot)}</small>
      </div>
    </div>}
    <div id="fw-panel" className="fx-stack" {...(verified ? {role:'tabpanel','aria-labelledby':'fw-'+panel} : {})}>
      {panel === 'Overview' ? <Overview {...props}/> : !study ? null :
        panel === 'Evidence' ? <Evidence key={slot.attempt_id} api={api} job={job} slot={slot}/> :
        panel === 'Repair' || panel === 'Replays' ?
          job.operation === 'reproduce' ? <>
            {panel === 'Repair' && <Diff study={study}/>}
            <p>Validation requires its own approval. It adds a correction and two replays for each parent.</p>
            {panel === 'Repair' && <div className="iv-actions">{correction}</div>}
          </> : !original ? null : panel === 'Replays' ?
            <Replays job={job} original={original} inspect={inspect}/> :
            <Repair job={job} original={original} api={api} study={study} inspect={inspect}
              index={view.index} select={index => open({...view,index})}/> :
          <CaseTrace key={slot.attempt_id} api={api} job={job} slot={slot} study={study} view={view} open={open}/>}
      {verified && job.operation === 'validate' && ['Overview','Repair','Replays'].includes(panel) && <Review {...props}/>}
      <div className="iv-actions">
        {original && <button onClick={() => open(selected(original,original.cases[1],'Evidence'))}>Open original report · {short(original.id)}</button>}
        {validations.map(j => <button key={j.id} onClick={() => open(selected(j,j.cases[1],panel === 'Evidence' ? 'Evidence':'Overview'))}>
          Open validation · {short(j.id)}</button>)}
      </div>
      <Identity job={job} slot={slot}/>
    </div>
  </>
}
