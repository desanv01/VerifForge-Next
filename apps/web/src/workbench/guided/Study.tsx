import { useState } from 'react'
import { Facts } from '../views/shared'
import { useDesk } from '../execution/common'
import { label, runnable, short } from '../execution/model'
import type { Change } from './api'
import { Context, Sources } from './Context'
import { Feedback, Report } from './Feedback'
import { Editor, Plan, startEdit } from './Proposal'
import { UsagePanel, metered, providerState } from './Usage'
import { isChecked, pending, projectName, question, time } from './model'
import type { Draft, Edit, Investigation, Library } from './model'

export function Study({study:s,library,edit,update,duplicate,change,now}:{
  study:Investigation;library:Library;edit?:Edit;update:(e?:Edit)=>void;duplicate:(d:Draft)=>void;change:Change;now:number
}) {
  const {scope,busy} = useDesk()
  const expired = now >= s.expires_at
  const canWrite = runnable(scope)
  const readOnly = scope.capabilities.queue === 'disabled'
  const locked = expired || !canWrite || s.release_id !== scope.release_id || s.workspace_id !== scope.workspace_id
  const primary = s.proposals.filter(p => p.round === 1)
  const second = s.proposals.find(p => p.round === 2)
  const executed = s.runs.find(r => r.kind === 'original')
  const [selection,select] = useState('')
  const selected = primary.find(p => p.id === selection) ?? primary.find(p => p.id === executed?.proposal_id) ?? primary.at(-1)
  const next = s.feedback && executed && isChecked(executed) && !s.calls.some(c => c.round === 2)
  const first = !s.calls.length && !s.proposals.length
  const blocked = locked ? 'Requesting a proposal requires a current review window and execution access.' :
    s.mode === 'live' && s.question !== question ?
      'The current live approval covers the preset reset question only. You can still enter cycles manually.' :
    library.held || s.calls.some(c => c.state === 'unknown' || c.state === 'accepted' && (!metered(c.usage) || c.usage.overrun)) ?
      'Spending on hold. Reconcile unknown usage or an exceeded reservation in the launcher.' :
      library.items.some(x => x.calls.some(pending)) ? 'Finish or cancel the outstanding request first.' :
        !library.remaining ? 'Request limit reached. Manual plans remain available.' :
          first && library.remaining < 2 ? 'The remaining request is reserved for checked feedback in the original investigation.' : ''
  const context = (first || next) && s.project_id === 'fifo_reset_bug'
  return <div className="fx-stack">
    <div className="iv-row iv-title">
      <div><p className="iv-kicker">Guided FIFO / {short(s.id)} / Revision {s.revision}</p>
        <h1>{projectName(s.project_id)}</h1></div>
      {!readOnly && <button disabled={busy} onClick={() => duplicate({project_id:s.project_id,question:s.question})}>Duplicate question</button>}
    </div>
    <p className="g-question">{s.question}</p>
    {expired && <p className="fx-strip">Review window closed. Existing results stay available. No new proposal or original run can start.</p>}
    {s.release_id !== scope.release_id && <p className="fx-strip">Stored under a different release. Review compatibility before replay.</p>}
    <div className="g-layout">
      <div className="fx-stack g-flow">
        {edit ? <Editor study={s} edit={edit} update={update} change={change} locked={locked}/> : <>
          {s.calls.filter(pending).map(c => <UsagePanel key={c.id} call={c} change={change} now={now}/>)}
          {first && <div className="iv-row g-note">
            <div><h2>Manual experiment</h2><p>Build a local plan with no provider or key.</p></div>
            <button disabled={busy || locked} onClick={() => update(startEdit(s))}>Enter cycles manually</button>
          </div>}
          {executed && <Feedback study={s} change={change} expired={expired}/>}
          {context && <Context study={s} change={change} blocked={blocked}/>}
          {second && <Plan p={second} study={s} change={change} update={update} locked/>}
          {selected && <>
            {primary.length > 1 && <label className="fx-field">Saved version
              <select disabled={busy} value={selected.id} onChange={e => select(e.target.value)}>
                {primary.map(p => <option key={p.id} value={p.id}>{label(p.origin)} · {short(p.id)}{p.id === executed?.proposal_id ? ' · Executed':''}</option>)}
              </select>
            </label>}
            <Plan key={selected.id} p={selected} study={s} change={change} update={update} locked={locked}/>
          </>}
          {s.calls.filter(c => !pending(c)).map(c => <UsagePanel key={c.id} call={c} change={change} now={now}/>)}
        </>}
      </div>
      <aside aria-label="Investigation details" className="fx-stack g-side">
        <div className="fx-stack"><h2>DeepSeek Flash</h2>
          <p role="status">{providerState(library,readOnly)} · {library.remaining} of 2 requests available</p>
          {s.mode === 'live' && <p>Key status is private to the launcher. No key is stored in this browser.</p>}
          <p>Review until {time(s.expires_at)}</p>
        </div>
        <Report key={s.report_sha256} study={s}/>
        <Sources fixture={s.project_id}/>
        <details><summary>History and identity</summary>
          <Facts rows={[['Investigation',s.id],['Created',time(s.created_at)],['Workspace',s.workspace_id],
            ['Generation',s.generation],['Release',s.release_id]]}/>
          <ol className="fx-events">{s.events.map(e => <li key={e.revision}>
            <time>{new Date(e.created_at*1000).toLocaleTimeString()}</time>
            <span>{label(e.kind)}<br/><code>{e.object_id}</code></span>
          </li>)}</ol>
        </details>
      </aside>
    </div>
  </div>
}
