import { useEffect, useRef, useState } from 'react'
import { Overlay } from '../Controls'
import { label } from '../execution/model'
import { Facts } from '../views/shared'
import { sameReview } from './api'
import { permitted, statuses, when } from './model'
import type { Action, Decision, Outcome, Snapshot } from './model'

function title(a:Action) {
  if (a.action === 'approve') return 'Approve '+a.stage
  return {verify:'Verify evidence',cancel:'Cancel attempt',decision:'Record decision'}[a.action]
}

function prompt(a:Action) {
  switch (a.action) {
    case 'approve':return 'Run one Verilator check of the public '+a.stage+' and generate synthetic synthesis and routing reports. Allow 120 seconds each for queue and worker. No Vivado launch or automatic retry.'
    case 'cancel':return 'Request cancellation of this public attempt. Wait for terminal status before considering another approval.'
    case 'verify':return 'Recheck the registered files and archive. This records a verification event without launching a simulator.'
    case 'decision':return 'Save this decision for the public fixture and publish an updated report and ZIP. This cannot modify sources or accept Exercise3.'
  }
}

const drafts = new Map<string,Decision>()
type Review = {action:Action;state:Snapshot}
export function Approval({state:r,locked,send}:{state:Snapshot;locked:boolean;send:(r:Snapshot,a:Action)=>void}) {
  const s = r.studies[0]
  const a = s.attempts.at(-1)
  const start = a?.started_at ?? s.events.find(e => e.attempt_id === a?.id && e.action === 'approve')?.at
  const seconds = start ? Math.max(0,Math.min(120,Math.ceil(120 - (Date.now() - Date.parse(start))/1000))) : null
  const [review,setReview] = useState<Review>()
  const draftKey = r.workspace_id+'/'+s.attempt_id
  const [draft,edit] = useState<Decision>(drafts.get(draftKey) ?? {outcome:'inconclusive',reason:''})
  function update(change:Partial<Decision>) {
    const next = {...draft,...change}
    drafts.set(draftKey,next)
    edit(next)
  }
  const decline = useRef<HTMLButtonElement>(null)
  useEffect(() => { if (review) decline.current?.focus() },[review])
  useEffect(() => { if (s.decision) drafts.delete(draftKey) },[s.decision,draftKey])
  const target = review?.state.studies[0]
  const changed = !!review && (!sameReview(review.state.studies[0],s) || !permitted(r,s,review.action))
  function button(action:Action,primary=false) {
    return <button className={primary ? 'iv-primary':''} disabled={locked || !permitted(r,s,action)}
      onClick={() => setReview({action,state:r})}>{title(action)}</button>
  }
  return <section className="vv-control" aria-label="Rehearsal controls">
    <div className="iv-row">
      <div>
        <h3>{s.next_stage ? label(s.next_stage)+' approval' : a ? label(a.stage)+' · '+statuses[s.status] : statuses[s.status]}</h3>
        {!r.writable ? <p>Read-only history. Checks, cancellation and decisions are disabled.</p> :
          s.next_stage ? <p>{r.ready ? 'Review the public inputs before approving a single run.' : 'Queue, simulator or export unavailable. Check the launcher.'}</p> :
          s.status === 'held' ? <p>Check the worker and custody records in the launcher. Further execution is blocked.</p> :
          s.status === 'cancelling' ? <p>Waiting for the worker to confirm cancellation.</p> :
          a && <p>Last worker observation · {when(a.heartbeat_at)}</p>}
        {seconds !== null && (s.status === 'queued' || s.status === 'running') &&
          <small>Estimated {s.status === 'queued' ? 'queue' : 'worker'} time remaining · {seconds} s at last read</small>}
      </div>
      {r.writable && <div className="iv-actions">
        {s.status === 'completed' && button({action:'verify'})}
        {s.next_stage && button({action:'approve',stage:s.next_stage},true)}
        {(s.status === 'queued' || s.status === 'running') && button({action:'cancel'})}
      </div>}
    </div>
    {s.decision ? <div><strong>Recorded decision · {label(s.decision.outcome)}</strong><p>{s.decision.reason}</p></div> :
      r.writable && s.report?.stages['F-K'] && <div className="vv-review">
        <label>Public rehearsal decision
          <select value={draft.outcome} onChange={e => update({outcome:e.target.value as Outcome})}>
            <option value="inconclusive">Defer · Inconclusive</option><option value="accept">Accept</option><option value="reject">Reject</option>
          </select></label>
        <label>Reason · Public evidence only
          <textarea maxLength={500} rows={2} autoComplete="off" value={draft.reason}
            onChange={e => update({reason:e.target.value})}/></label>
        {button({action:'decision',...draft},true)}
      </div>}
    {review && target && <Overlay label={title(review.action)} mode="decision" dismiss={() => setReview(undefined)}>
      <div className="fx-stack vv-sheet">
        <strong>Public rehearsal only</strong><p>{prompt(review.action)}</p>
        <Facts rows={[
          ['Workspace',r.workspace_id],['Study',s.id],['Version',target.version],
          ['Current attempt',target.attempt_id ?? 'None'],
          ['Requirements',r.project.requirements_sha256],['Synthetic XDC',r.project.xdc_sha256],
          ['Original RTL',r.project.original_sha256],['Candidate RTL',r.project.candidate_sha256],
        ]}/>
        {review.action.action === 'approve' && review.action.stage === 'candidate' && <pre>{r.project.diff}</pre>}
        {review.action.action === 'decision' && <div><strong>{label(review.action.outcome)}</strong><p>{review.action.reason}</p></div>}
        {changed && <p className="iv-warn" role="alert">The study or permissions changed. Close and review again.</p>}
        <div className="iv-actions">
          <button ref={decline} onClick={() => setReview(undefined)}>Decline</button>
          <button className="iv-primary" disabled={locked || changed} onClick={() => {
            setReview(undefined)
            send(review.state,review.action)
          }}>{review.action.action === 'approve' ? 'Confirm '+review.action.stage+' run' :
            review.action.action === 'cancel' ? 'Confirm cancellation' :
            review.action.action === 'decision' ? 'Confirm decision' : 'Confirm verification'}</button>
        </div>
      </div>
    </Overlay>}
  </section>
}
