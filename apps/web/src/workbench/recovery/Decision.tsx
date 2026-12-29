import { useEffect, useRef, useState } from 'react'
import { Overlay } from '../Controls'
import { Icon } from '../icons'
import { Facts } from '../views/shared'
import { expired, fresh, permitted, sameReview, states, when } from './model'
import type { Action, RecoveryCase, Snapshot } from './model'

const titles = {
  submit:'Queue original', cancel:'Cancel queued study', replacement:'Run replacement', export:'Prepare evidence ZIP',
}
function prompt(c:RecoveryCase,action:Action) {
  if (action === 'submit') return c.mode === 'control'
    ? 'Run one uninterrupted simulation with the seeded reset defect. No interruption is permitted in this workspace.'
    : 'Queue one original attempt. Dispatch stays on hold until you separately approve the interruption in the Windows console.'
  if (action === 'cancel') return c.state === 'held' ? 'Withdraw this queued attempt. No design verdict will be issued.' :
    'Request cooperative cancellation. The service must disarm the interruption before cancellation. If a signal is already pending, inspect the console. Cancellation spends this attempt.'
  if (action === 'replacement') return 'Use the current console authorization for one new campaign with the same frozen input. This spends the replacement even if it fails.'
  return 'Prepare the single permitted eight-member ZIP for the checked replacement. The waveform and cycle CSV are separate downloads.'
}

function guidance(c:RecoveryCase) {
  switch (c.state) {
    case 'fresh': return 'Review the frozen FIFO stimulus and predicted outputs before submission.'
    case 'held': return 'Dispatch is held. Approve or decline the interruption in the Windows console. Declining keeps the study queued.'
    case 'armed': return 'The console controls the one permitted interruption. Wait for the verified checkpoint.'
    case 'signaling': return 'The console is checking the signal and process exit. Do not repeat the interruption.'
    case 'interrupted': return 'The database may still show Running. After the stale interval, review the worker and publication evidence in the console before reconciliation.'
    case 'fenced': return 'The original lease was revoked. Wait for the console to verify custody of the unpublished files.'
    case 'reconciled': return 'Review the original and frozen input. A replacement requires separate authorization in the Windows console.'
    case 'authorized': return 'Review the frozen input against the interrupted original before using the console authorization.'
    case 'replacement': return c.export ? 'Inspect the export status and wait for the console to seal the comparison.' :
      'Only the checked replacement can supply a result. Review its trace before preparing the export.'
    case 'control': return 'Inspect the uninterrupted attempt and its independent check. Seal the control in the console.'
    case 'cancelled': return 'This attempt cannot resume. Check shutdown and retention in the Windows console.'
    case 'hold': return 'Inspect the queue, worker, commit and custody journal in the console. Do not repeat uncertain work.'
    case 'sealed': return 'Review the sealed report and registered evidence. Use the Windows console to verify shutdown.'
  }
}

export function Decision({snapshot:s,busy,submit}:{
  snapshot:Snapshot; busy:boolean; submit:(review:RecoveryCase,action:Action)=>void
}) {
  const {record:c,readiness:r} = s
  const [review,set] = useState<{action:Action;record:RecoveryCase}>()
  const decline = useRef<HTMLButtonElement>(null)
  useEffect(() => { if (review) decline.current?.focus() },[review])
  const changed = review && (!sameReview(review.record,c) || !permitted(s,review.action))
  const control = c.mode === 'control'
  const title = (action:Action) => control && action === 'submit' ? 'Run control' :
    action === 'cancel' && c.state !== 'held' ? 'Cancel attempt' : titles[action]
  const target = review?.record
  return <section className="rc-decision" aria-label="Operator decision">
    <div className="rc-instruction">
      <h2>{states[c.state]}</h2>
      <p>{guidance(c)}</p>
      {c.expires_at != null && c.state !== 'sealed' && <small className={expired(c) ? 'iv-warn' : ''}>
        Authority {expired(c) ? 'expired' : 'expires'} {when(c.expires_at)}. Expiry grants no further action.
      </small>}
      {!r.compute ? <small><Icon name="lock" size={14}/> Read-only history. Execution and new exports are disabled.</small> :
        !fresh(r) || !r.observed?.ready ? <small className="iv-warn">
          {r.observed?.reason || (!fresh(r) ? 'Missing or stale host observation.' : 'Host checks incomplete.')} New work is on hold.
        </small> : null}
    </div>
    <div className="rc-target">
      <small>Target case · Version {c.version}</small><code>{c.id}</code>
      {r.compute && !r.restored && c.actions.map(action =>
        <button key={action} className={action === 'cancel' ? '' : 'iv-primary'}
          disabled={busy || !permitted(s,action)} onClick={() => set({action,record:c})}>
          {title(action)}<Icon name={action === 'cancel' ? 'close':'arrow'} size={16}/>
        </button>)}
    </div>
    {review && target && <Overlay label={title(review.action)} mode="decision" dismiss={() => set(undefined)}>
      <div className="fx-stack rc-pad">
        <p>{prompt(target,review.action)}</p>
        <Facts rows={[
          ['Workspace',target.workspace_id],['Case',target.id],['Generation',target.generation],
          ['Version',target.version],['Attempt',(target.replacement ?? target.original)?.attempts[0].id ?? 'New'],
          ['Input',target.preview.plan.experiment_id + ' · ' + target.preview.stimulus.length + ' cycles'],
          ['Stimulus SHA-256',target.preview.stimulus_sha256],
        ]}/>
        {changed && <p role="alert" className="iv-warn">The case or permission changed. Close this review and refresh.</p>}
        <div className="iv-actions">
          <button ref={decline} onClick={() => set(undefined)}>Decline</button>
          <button className="iv-primary" disabled={busy || changed} onClick={() => {
            set(undefined)
            submit(target,review.action)
          }}>Confirm {title(review.action).toLowerCase()}</button>
        </div>
      </div>
    </Overlay>}
  </section>
}
