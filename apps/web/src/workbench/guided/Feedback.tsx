import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Overlay } from '../Controls'
import { Facts } from '../views/shared'
import { Download, Notice, useDesk } from '../execution/common'
import { sha256 } from '../execution/api'
import { active, label, requireMatch, runnable, short } from '../execution/model'
import { report } from './api'
import type { Change } from './api'
import { isChecked, pending } from './model'
import type { Investigation, Run } from './model'

function Attempt({run:r}:{run:Run}) {
  const {open} = useDesk()
  const ready = isChecked(r)
  const replay = r.kind === 'replay'
  const link = {id:r.campaign_id,attempt:r.attempt_id}
  return <section className="fx-stack g-run">
    <div className="iv-row">
      <h3>{replay ? 'Exact replay' : 'Original simulation'}</h3>
      <div className="iv-actions" role="status">
        <span>{label(r.execution_status)}</span>
        <strong className={'iv-badge '+(ready ? r.verdict === 'design_mismatch' ? 'iv-bad':'iv-good':'')}>
          {ready ? label(r.verdict!) : 'No verified design verdict'}</strong>
      </div>
    </div>
    <code>Attempt {r.attempt_id}</code>
    {r.evidence_unavailable ? <p role="alert" className="fx-notice">Evidence unavailable or quarantined. Recheck the stored files before using this result.</p> :
      <div className="iv-actions">
        <button onClick={() => open(link)}>{ready ? 'Inspect trace' : active(r.execution_status) ? 'Follow run' : 'Review diagnostics'}</button>
        {ready && <button onClick={() => open({...link,panel:'Evidence'})}>Files and ZIP</button>}
        {ready && replay && <button onClick={() => open({...link,panel:'Compare'})}>Compare with original</button>}
      </div>}
  </section>
}

export function Feedback({study:s,change,expired}:{study:Investigation;change:Change;expired:boolean}) {
  const {api,busy,scope} = useDesk()
  const [confirm,set] = useState(false)
  const original = s.runs.find(r => r.kind === 'original')!
  const replay = s.runs.find(r => r.kind === 'replay')
  const plan = s.proposals.find(p => p.id === original.proposal_id)!
  const f = s.feedback
  const diff = f?.data.first_difference
  const ready = isChecked(original)
  const allow = ready && !replay && runnable(scope) && !s.calls.some(pending)
  const parent = useQuery({
    queryKey:['replay-check',original.attempt_id],enabled:allow,
    queryFn:async ({signal}) => {
      const c = await api.campaign(original.campaign_id,original.attempt_id,signal)
      requireMatch(c.project_id === s.project_id && c.stimulus_sha256 === plan.stimulus_sha256 && !c.evidence_unavailable)
      return c
    },
  })
  const canReplay = allow && !busy && !parent.error && parent.data?.replay_ready && parent.data.release_id === scope.release_id
  return <>
    <Attempt run={original}/>
    {f && ready ? <section className="fx-stack g-note">
      <h2>Checked feedback</h2>
      <strong>{diff ? diff.requirement+' · Cycle '+diff.cycle+' · Expected '+String(diff.expected)+' · Observed '+String(diff.observed) :
        'No output or flag difference within scope.'}</strong>
      <p>{f.data.coverage.cycles} checked cycles · {f.data.coverage.occupied_reset} occupied reset events</p>
      <details><summary>Feedback identity · {short(f.id)}</summary>
        <Facts rows={[[f.id,f.sha256],['Original attempt',f.attempt_id]]}/>
        <pre tabIndex={0}>{JSON.stringify(f.data,null,2)}</pre>
      </details>
    </section> : ready && !expired && s.calls.some(c => c.round === 1 && c.state === 'accepted') &&
      <section className="fx-stack"><h2>Independent feedback</h2>
        <p>Recheck the publication and waveform before saving evidence for a second request. This step is local.</p>
        <div><button className="iv-primary" disabled={busy || !runnable(scope)}
          onClick={() => change('feedback',{attempt_id:original.attempt_id},next => requireMatch(next.feedback?.attempt_id === original.attempt_id))}>
          Save checked feedback</button></div>
      </section>}
    {replay ? <Attempt run={replay}/> : ready && <div className="fx-stack">
      <div className="iv-actions"><button disabled={!canReplay} onClick={() => set(true)}>Replay exact stimulus</button>
        <span>One new child · No model access</span></div>
      {allow && parent.error && <Notice error={parent.error} retry={parent.refetch}/>}
      {allow && parent.data?.replay_reason && <p>{parent.data.replay_reason}</p>}
    </div>}
    {confirm && canReplay && <Overlay mode="confirm" label="Replay without AI" dismiss={() => set(false)}>
      <div className="vf-settings">
        <p>Start a separate simulation with the original input and compare the independent results.</p>
        <Facts rows={[['Source attempt',original.attempt_id],['Plan SHA-256',plan.plan_sha256],['Stimulus SHA-256',plan.stimulus_sha256]]}/>
        <button className="primary" onClick={() => {
          set(false)
          change('replay',{attempt_id:original.attempt_id,plan_sha256:plan.plan_sha256},saved => requireMatch(
            saved.runs.some(r => r.kind === 'replay' && r.proposal_id === plan.id && r.attempt_id !== original.attempt_id)))
        }}>Confirm replay</button>
      </div>
    </Overlay>}
  </>
}

export function Report({study:s}:{study:Investigation}) {
  const {api} = useDesk()
  const [status,set] = useState('')
  return <section className="fx-stack g-report">
    <h3>Investigation report</h3>
    {s.report_sha256 && s.report_size ? <>
      <code>{s.report_sha256}</code>
      <Download name={'guided-'+s.id+'-r'+s.revision+'.json'} load={signal => report(api,s,signal)}>Download report JSON</Download>
      <label className="g-field">Verify a saved report
        <input type="file" accept=".json" onChange={async e => {
          const file = e.target.files?.[0]
          e.target.value = ''
          if (!file) return
          try {
            set(file.size === s.report_size && await sha256(await file.arrayBuffer()) === s.report_sha256 ?
              'Matches selected report' : 'Different or altered report')
          } catch { set('Unable to verify this report.') }
        }}/>
      </label>
      <small role="status">{status}</small>
    </> : <p>Unavailable until the current evidence can be verified.</p>}
  </section>
}
