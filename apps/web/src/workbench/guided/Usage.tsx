import { useState } from 'react'
import { Overlay } from '../Controls'
import { Facts } from '../views/shared'
import { useDesk } from '../execution/common'
import { label, requireMatch } from '../execution/model'
import type { Change } from './api'
import { pending, time } from './model'
import type { Call, Library, Usage } from './model'

export function providerState(data:Library,readOnly:boolean) {
  if (readOnly) return 'Disabled · History only'
  if (data.held) return 'Unavailable · Usage on hold'
  const calls = data.items.flatMap(s => s.calls)
  const current = calls.find(pending)
  if (current) return current.state === 'invoked' ? 'In flight' : 'Awaiting launcher approval'
  if (!data.remaining) return 'Disabled · Request limit reached'
  if (data.mode === 'rehearsal') return 'Synthetic responses only'
  if (calls.some(c => c.state === 'accepted')) return 'Last verified response saved'
  if (calls.some(c => c.state === 'rejected')) return 'Last request rejected'
  return 'Configured · Untested'
}

export function metered(u:Usage|null, hasOutput = true):u is Usage {
  return !!u?.known && [u.prompt_tokens,u.completion_tokens,u.total_tokens,u.prompt_cache_hit_tokens,
    u.prompt_cache_miss_tokens].every(n => n != null && Number.isSafeInteger(n) && n >= 0) &&
    u.prompt_tokens !== 0 && (!hasOutput || u.completion_tokens !== 0) && u.prompt_tokens === u.prompt_cache_hit_tokens! + u.prompt_cache_miss_tokens! &&
    u.total_tokens === u.prompt_tokens! + u.completion_tokens!
}
const usd = (value:string|null) => value == null ? 'Unknown' : '$'+value
export function UsagePanel({call:c,change,now}:{call:Call;change:Change;now:number}) {
  const {busy,scope} = useDesk()
  const [confirm,set] = useState(false)
  const u = c.usage
  const active = pending(c)
  const expired = c.expires_at <= now && c.state !== 'invoked'
  const mode = c.state === 'pending' && !expired ? 'Awaiting launcher approval' :
    c.state === 'invoked' ? 'In flight' : active && expired ? 'Approval expired · Check launcher' : label(c.state)
  const model = c.preview.model
  return <section className="fx-stack g-call">
    <div className="iv-row"><h3>Request {c.round} · {model}</h3><strong role="status">{mode}</strong></div>
    {active && <>
      {!expired && c.state === 'pending' && <p>In the Windows launcher choose <strong>G → M</strong>. Match the request ID and digest before confirming. Leave at least 100 seconds on the grant for a live request. Enter a key only in the protected launcher prompt. Without a key, cancel here and use a manual investigation.</p>}
      <Facts rows={[['Request',c.id],['SHA-256',c.sha256],['Invoke by',time(c.expires_at)]]}/>
      <div><button disabled={busy || scope.capabilities.queue === 'disabled'} onClick={() => set(true)}>Cancel request</button></div>
    </>}
    {c.reason && <p className="fx-notice">{label(c.reason)}</p>}
    {c.state === 'unknown' && <p className="fx-notice">Remote settlement unknown. Do not resend. Reconcile in the launcher.</p>}
    {c.state === 'repeated' && <p>Repeated stimulus. No distinct follow-up was accepted.</p>}
    {c.state === 'stop' && <p>The model stopped without proposing an experiment.</p>}
    {metered(u, ['accepted','repeated','stop'].includes(c.state)) ? <>
      <p>{u.total_tokens} tokens · {u.prompt_tokens} input · {u.completion_tokens} output</p>
      {u.overrun && <p className="fx-notice">Reservation exceeded. Further spending is blocked.</p>}
      <details><summary>Usage and estimated cost</summary><Facts rows={[
        ['Cache hits',u.prompt_cache_hit_tokens],['Cache misses',u.prompt_cache_miss_tokens],
        ['Peak USD',usd(u.peak_usd)],['Off-peak USD',usd(u.off_peak_usd)],
        ['Tariff',u.tariff],['Time basis',u.time_basis],['Period',u.period],['Calculated USD',usd(u.calculated_usd)],['Invoice USD',usd(u.invoice_usd)],
      ]}/></details>
    </> : !active && !['cancelled','expired'].includes(c.state) && <p className="fx-notice">Measured usage and cost unknown.</p>}
    <details><summary>Saved request and response receipt</summary>
      <Facts rows={[['Request',c.id],['Created',time(c.created_at)],['Request SHA-256',c.sha256],
        ['Response SHA-256',c.response_sha256],['Feedback',c.feedback_id ?? 'None'],['Feedback SHA-256',c.feedback_sha256 ?? 'None']]}/>
      {c.identity && <pre tabIndex={0}>{JSON.stringify(c.identity,null,2)}</pre>}
      <pre tabIndex={0}>{c.preview.payload}</pre>
    </details>
    {confirm && active && <Overlay mode="confirm" label="Cancel this request?" dismiss={() => set(false)}>
      <div className="vf-settings"><p>Revoke the local grant. A request already sent can still be billed.</p>
        <button disabled={busy} onClick={() => {set(false); change('cancel',{call_id:c.id},next => {
          requireMatch(next.calls.some(x => x.id === c.id && !pending(x)))
        })}}>Confirm cancellation</button></div>
    </Overlay>}
  </section>
}
