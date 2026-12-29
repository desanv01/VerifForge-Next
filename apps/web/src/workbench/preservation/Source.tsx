import { useEffect, useState } from 'react'
import { Overlay } from '../Controls'
import { Icon } from '../icons'
import { active, published, route, stages } from './api'
import type { State, Stage, Preview, Operation } from './api'
import type { Controls } from './useController'

export function Copy({value, label}: {value: string; label: string}) {
  const [result, set] = useState('')
  useEffect(() => set(''), [value])
  return <span className="pv-copy">
    <code>{value}</code>
    <button type="button" aria-label={'Copy ' + label} onClick={async () => {
      try { await navigator.clipboard.writeText(value); set('Copied') }
      catch { set('Select text to copy') }
    }}>{result || 'Copy'}</button>
    <span className="pv-sr" role="status">{result && label + ' · ' + result}</span>
  </span>
}

const dates = new Intl.DateTimeFormat(undefined,{dateStyle:'medium', timeStyle:'medium'})
export function when(iso: string) { return dates.format(new Date(iso)) }
export function label(s: string) { return s.replaceAll('_',' ').replace(/^./,c => c.toUpperCase()) }

export function Code({label, action, submit, disabled}: {
  label: string; action: string; submit: (code: string) => void; disabled: boolean
}) {
  const [code, setCode] = useState('')
  useEffect(() => {
    if (!code) return
    const warn = (e: BeforeUnloadEvent) => { e.preventDefault(); e.returnValue = true }
    window.addEventListener('beforeunload',warn)
    return () => window.removeEventListener('beforeunload',warn)
  }, [!!code])
  return <form autoComplete="off" onSubmit={e => {
    e.preventDefault()
    if (!disabled && code) { submit(code); setCode('') }
  }}>
    <label htmlFor="pv-code">{label}</label>
    <div className="pv-input">
      <input id="pv-code" type="password" autoComplete="off" autoCapitalize="none" spellCheck={false}
        maxLength={256} required value={code} disabled={disabled} onChange={e => setCode(e.target.value)}/>
      <button type="submit" className="vf-primary" disabled={!code || disabled}>{action}<Icon name="arrow"/></button>
    </div>
  </form>
}

export function Source({state:s}: {state: State}) {
  const a = s.availability
  const archive = s.provenance === 'historical'
  return <aside className="pv-rail" aria-label="Source and destination">
    {archive ? <>
      <h2><Icon name="lock"/> Archive limits</h2>
      <p className="vf-muted">Saved results only. No editing, replay or repair. A matching archive preserves the recorded verdicts, including any design mismatches.</p>
    </> : <>
      <h2><Icon name="folder"/> Disposable rehearsal</h2>
      <p className="vf-muted">Synthetic data · Starting revision {s.revision}</p>
    </>}
    <dl>
      <dt>Source</dt><dd><code>{a.source || 'Unavailable'}</code></dd>
      <dt>Private destination</dt><dd><code>{a.destination || 'Unavailable'}</code></dd>
      <dt>Input pin</dt><dd>{a.pin ? <Copy value={a.pin} label="input pin"/> : 'Unverified'}</dd>
    </dl>
    {!archive && <details>
      <summary>Other sources</summary>
      <h3>Historical handoff unavailable</h3>
      <p>Original location unknown. A trusted receipt, manifest, physical payloads and independent reference records are missing.</p>
      <h3>Authorized cold source unavailable</h3>
      <p>Custody, writer exclusion, clean shutdown and separate permission are required.</p>
      <h3>Registered successor copy</h3>
      <p>Use the Windows launcher for the separate logical restore control. It cannot establish original custody.</p>
      <h3>Another rehearsal</h3>
      <p>Choose revision 13, 14 or 15 and a fresh destination in the controller. Pair the new run separately.</p>
    </details>}
    <details>
      <summary>Run identity</summary>
      <dl>
        <dt>Run ID</dt><dd><Copy value={s.runId} label="run ID"/></dd>
        <dt>Generation</dt><dd>{s.generation}</dd>
        <dt>Release</dt><dd><Copy value={s.release} label="release"/></dd>
      </dl>
    </details>
  </aside>
}

function Approval({preview:p, controls:c}: {preview: Preview; controls: Controls}) {
  return <Overlay label={stages[p.stage]} mode="preserve" dismiss={c.dismiss}>
    <div className="pv-stack pv-pad">
      <p className="pv-kicker">Rehearsal · Revision {p.revision} · Generation {p.generation}</p>
      <dl className="pv-fields">
        <dt>Run</dt><dd><code>{p.runId}</code></dd>
        <dt>Release</dt><dd><code>{p.release}</code></dd>
        <dt>Read</dt><dd><code>{p.source}</code></dd>
        <dt>Write</dt><dd><code>{p.destination}</code></dd>
        <dt>Input pin</dt><dd><Copy value={p.pin} label="preview pin"/></dd>
        <dt>Changes</dt><dd><ul>{p.changes.map((change,i) => <li key={i}>{change}</li>)}</ul></dd>
        <dt>Cleanup</dt><dd>{p.cleanup}</dd>
        <dt>Budget</dt><dd>{p.budgetSeconds} seconds</dd>
        <dt>Expires</dt><dd>{when(p.expiresAt)}</dd>
        <dt>Preview SHA-256</dt><dd><Copy value={p.digest} label="preview SHA-256"/></dd>
      </dl>
      <p>Check this run and preview against the Windows console. Its one-time code approves this step only.</p>
      <Code label="Approval code" action={'Approve ' + p.stage} submit={c.approve} disabled={c.busy || c.stale}/>
    </div>
  </Overlay>
}

const plan: Record<Stage,string> = {
  capture: 'Seal the stopped synthetic database and its artifacts. Keep the original dataset outside this run.',
  restore: 'Restore A from the sealed input and compare its contents. Keep A for rollback.',
  clone: 'Create a separate B from the same input. Check B before authorizing any schema changes.',
  migrate: 'Upgrade B only. Keep A and the sealed input unchanged.',
  verify: 'Revision 15 already has the target schema. Check B without running a migration.',
  recover: 'Back up B and restore into a fresh C. Check recovery before publication.',
  publish: 'Make the verified copies available for private, read-only review. Existing defaults stay unchanged.',
}

function Timing({op}: {op: Operation}) {
  const [now,set] = useState(Date.now)
  useEffect(() => {
    const timer = window.setInterval(() => set(Date.now()),1000)
    return () => window.clearInterval(timer)
  }, [])
  const elapsed = Math.max(0,Math.floor((now-Date.parse(op.startedAt))/1000))
  return <p>{elapsed}s elapsed · {Math.max(0,op.budgetSeconds-elapsed)}s remaining in the {op.budgetSeconds}s budget</p>
}

export function Workflow({state:s, controls:c}: {state: State; controls: Controls}) {
  const last = s.operations.at(-1)
  const running = active(last)
  const failure = s.operations.find(op => op.error)
  const next = s.nextStage
  const done = published(s)
  const order = route(s)
  const writable = c.session!.writer && !c.stale
  return <div className="pv-stack">
    <div className="pv-split">
      <section>
        <h2>Preservation stages</h2>
        <ol className="pv-stages">
          {order.map((stage,i) => {
            const op = s.operations.filter(o => o.stage === stage).at(-1)
            const current = running ? stage === last?.stage : next === stage
            return <li key={stage} aria-current={current ? 'step':undefined}>
              <span>{op?.execution === 'completed' ? <Icon name="check"/> : i+1}</span>
              <div><strong>{stages[stage]}</strong><small>{op ? label(op.execution) : current ? 'Next step' : 'Pending'}</small></div>
            </li>
          })}
        </ol>
      </section>
      <div className="pv-stack">
        <section className="pv-action pv-stack">
          <p className="pv-kicker">{running ? 'In progress' : done ? 'Read-only' : 'Controller preflight'}</p>
          <h2>{running && last ? stages[last.stage] : done ? 'History published' : next ? stages[next] : 'Run on hold'}</h2>
          {!done && s.availability.reason && <p className={s.availability.ready ? 'vf-muted':'pv-danger'}>{s.availability.reason}</p>}
          {running && last ? <>
            <p role="status">{last.execution === 'cancelling' && <strong>Checking outcome · </strong>}{last.phase}</p>
            {!c.stale && <Timing op={last}/>}
            {writable && last.execution === 'running' &&
              <button disabled={c.busy} onClick={c.cancel}>Cancel at safe boundary</button>}
          </> : done ? <p>Review Investigations and Downloads. Historical adoption remains open.</p> : next ? <>
            <p>{plan[next]}</p>
            {next === 'migrate' && <p>{s.revision === '13' ?
              'Apply 14u3repairjobs and 15edarepairjobs. Expect three new empty tables.' :
              'Apply 15edarepairjobs. Expect one new empty table.'}</p>}
            {writable && <button className="vf-primary" disabled={!s.availability.ready} aria-disabled={c.busy}
              onClick={() => { if (!c.busy) c.review() }}>
              Preview {next}<Icon name="arrow"/>
            </button>}
          </> : <p>Check the last recorded step and reconcile with the controller before taking further action.</p>}
          {!c.session!.writer && !done && <p>Read-only access. Request operation access in the controller to continue.</p>}
          {failure && <p className="pv-danger" role="alert">First failed check · {stages[failure.stage]} · {failure.error}</p>}
        </section>
        <section>
          <h2>Operation journal</h2>
          {!last && <p className="vf-muted">No operations recorded for this run.</p>}
          {last && <p className="vf-muted">Last recorded step · {last.phase}</p>}
          {[...s.operations].reverse().map(op => <details key={op.operationId}>
            <summary>{label(op.execution)} · {stages[op.stage]}</summary>
            <p>{op.phase}</p>
            {op.error && <p className="pv-danger">{op.error}</p>}
            <small>{when(op.startedAt)} → {op.finishedAt ? when(op.finishedAt) : 'Awaiting settlement'}</small>
            <Copy label="operation ID" value={op.operationId}/>
          </details>)}
        </section>
      </div>
    </div>
    {c.preview && <Approval preview={c.preview} controls={c}/>}
  </div>
}
