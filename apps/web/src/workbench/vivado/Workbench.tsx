import { useEffect, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Icon, Mark } from '../icons'
import { useMedia } from '../Controls'
import { Facts } from '../views/shared'
import { PairedWorkbench } from '../execution/Workbench'
import type { Session } from '../execution/Workbench'
import { RequestError } from '../execution/api'
import { useSaved } from '../execution/common'
import { label, short } from '../execution/model'
import { history, reconcile, snapshot, submit } from './api'
import { Approval } from './Approval'
import { Comparison, FunctionalChecks, Inputs } from './Comparison'
import { Evidence, Reader } from './Evidence'
import type { Reference } from './Evidence'
import { History } from './History'
import { active, statuses, uuid, when } from './model'
import type { Action, Snapshot, Study } from './model'
import './vivado.css'

const panels = ['Inputs','Activity','Functional','Synthesis','Routed','Evidence'] as const
type Panel = typeof panels[number]

function Activity({study:s}:{study:Study}) {
  const a = s.attempts.find(a => a.id === s.attempt_id)
  if (!a) return <p>No attempts recorded. The original awaits separate approval.</p>
  return <>
    <Facts rows={[['Attempt',a.id],['Started',when(a.started_at)],['Last observed',when(a.heartbeat_at)],
      ['Finished',when(a.finished_at)],['Limits','120 s in queue · 120 s worker']]} />
    <h3>{label(a.stage)} events</h3>
    <ol className="vv-events">
      {s.events.filter(e => e.attempt_id === a.id).map(e => <li key={e.seq}>
        <code>#{e.seq}</code><strong>{label(e.action)}</strong><time dateTime={e.at}>{when(e.at)}</time>
      </li>)}
    </ol>
  </>
}

function Inspector({api,state:r,study:s,current,locked,send}:Pick<Session,'api'> & {
  state:Snapshot;study:Study;current:boolean;locked:boolean;send:(r:Snapshot,input:Action)=>void
}) {
  const a = s.attempts.find(a => a.id === s.attempt_id)
  const report = s.report
  const [panel,set] = useState<Panel>()
  const [reference,show] = useState<Reference>()
  const open = (file:string,line?:number) => show({file,line})
  const selected = panel ?? (report ? 'Functional' : a ? 'Activity' : 'Inputs')
  const functional = a?.stage === 'candidate' ? report?.stages['F-K'] : report?.stages['F-O']
  return <article className="vv-study">
    <div className="vv-sheet">
      <div className="iv-row">
        <div><p className="iv-kicker">Public rehearsal · vf_reset</p><h2>Reset priority</h2></div>
        <small>Version {s.version} · {current ? 'Current':'Saved attempt'}</small>
      </div>
      <p>Verilator runs the public circuit. Synthesis and routing reports are synthetic.
        Live Vivado and Exercise3 repair remain blocked.</p>
      <dl className="vv-summary">
        <div><dt>{label(a?.stage ?? 'original')} execution</dt><dd>{statuses[s.status]}</dd></div>
        <div><dt>Functional verdict</dt><dd className={functional ? functional.verdict === 'pass' ? 'iv-ok':'iv-warn':''}>
          {functional ? functional.verdict === 'pass' ? 'Pass within scope':'Mismatch' : 'Unevaluated'}</dd></div>
        <div><dt>Native comparison</dt><dd>Inconclusive</dd></div>
      </dl>
      {current && <Approval state={r} locked={locked} send={send}/>}
      <details><summary>Readiness and study identity</summary>
        <Facts rows={[
          ['Study',s.id],['Workspace',r.workspace_id],['Rehearsal',!r.writable ? 'Read-only' : r.ready ? 'Ready':'Unavailable'],
          ['Licensed study','Blocked'],['Board','Unassessed'],
        ]}/>
        <ul>{r.blocked.map(b => <li key={b}>{b}</li>)}</ul>
      </details>
    </div>
    <nav className="vv-tabs" aria-label="Study views">
      {panels.map(name => <button key={name} aria-current={name === selected ? 'page':undefined}
        onClick={() => set(name)}>{name}</button>)}
    </nav>
    <div className="vv-sheet" key={selected}>
      {selected === 'Inputs' ? <>
        <h2>Independent public check</h2>
        <p>Drive reset and data while the clock is low. On each of twelve rising edges Q must be zero when reset is high,
          otherwise Q must equal data. Both variants share the checker and synthetic XDC marker.</p>
        <Inputs project={r.project}/>
      </> : selected === 'Activity' ? <Activity study={s}/> :
        selected === 'Evidence' ? <Evidence api={api} study={s} current={current} open={open}/> :
        !report ? <p>No published result for this attempt. Check Activity for observed events.</p> :
        selected === 'Functional' ? <FunctionalChecks report={report} open={open}/> :
        <Comparison report={report} phase={selected === 'Synthesis' ? 'synthesis':'routed'} open={open}/>}
    </div>
    {reference && <Reader reference={reference} dismiss={() => show(undefined)} api={api} study={s} current={current}/>}
  </article>
}

function Desk({api,scope,client,reconnect}:Session) {
  const systemDark = useMedia('(prefers-color-scheme: dark)')
  const [dark,toggle] = useSaved('dark',systemDark,v => typeof v === 'boolean')
  const [picked,pick] = useSaved<string>('selected','audit',v => v === 'audit' || v === 'latest' || uuid(v))
  const [busy,setBusy] = useState(false)
  const [error,fail] = useState('')
  const [notice,announce] = useState('')
  const writing = useRef(false)
  const previous = useRef<Snapshot>(undefined)
  const key = ['profile','vivado',scope.workspace_id,scope.generation]
  const query = useQuery({
    queryKey:key,queryFn:async ({signal}) => {
      const state = await snapshot(api,scope,signal,previous.current)
      const hold = await reconcile(api,scope,state.studies[0],signal)
      signal.throwIfAborted()
      previous.current = state
      return {state,hold}
    },
    refetchInterval:q => busy || reconnect || q.state.error ? false :
      q.state.data && active(q.state.data.state.studies[0]) ? 2000 : 15000,
  })
  const state = query.data?.state
  const latest = state?.studies[0]
  const audit = picked === 'audit'
  const current = picked === 'latest' || picked === latest?.attempt_id
  const saved = useQuery({
    queryKey:['vivado-attempt',latest?.id,picked],enabled:!!latest && !audit && !current && !reconnect,
    queryFn:({signal}) => history(api,latest!,picked,signal),
  })
  const study = current ? latest : saved.data
  const issue = query.error || (!current && !audit && saved.error)
  const warning = reconnect ? 'Connection lost. Last known state only. Reconnect to check the request history.' :
    issue ? 'Study unavailable or evidence failed validation. Refresh to check the selected workspace.' :
    error || query.data?.hold
  async function refresh() {
    if (writing.current) return
    if (reconnect) return reconnect()
    const updated = await query.refetch()
    if (!audit && !current) await saved.refetch()
    if (updated.isSuccess) {fail('');announce('Refreshed study history.')}
  }
  async function send(state:Snapshot,input:Action) {
    if (writing.current || warning || !current) return
    writing.current = true
    setBusy(true)
    announce('')
    try {
      await client.cancelQueries({queryKey:key})
      const version = await submit(api,scope,state,input)
      const updated = await query.refetch({throwOnError:true})
      if (!updated.data || updated.data.state.studies[0].version < version) throw new Error('Stale read')
      pick('latest')
      announce(input.action === 'verify' ? 'Evidence and archive verified.' : 'Recorded '+input.action+' · Version '+version)
    } catch (e) {
      if (api.signal.aborted) return
      fail(e instanceof RequestError && e.status < 500 ? 'Request refused. Refresh and review the version and permissions.' :
        'Acknowledgment uncertain. Refresh to check the registered request. No automatic retry.')
    } finally {
      writing.current = false
      setBusy(false)
    }
  }
  return <div className="vf-workbench fx vv" data-theme={dark ? 'dark':'light'}>
    <a className="vf-skip" href="#vv-main">Skip to studies</a>
    <header className="iv-row">
      <span className="vf-brand"><Mark/>VerifForge</span>
      <div className="vf-actions">
        <span><Icon name="lock" size={16}/> {warning ? 'Access on hold' : !state ? 'Checking access' :
          state.writable ? 'Approval required':'Read-only'}</span>
        <small>Expires {when(new Date(scope.expires_at*1000).toISOString())}</small>
        <button onClick={() => toggle(!dark)}><Icon name="theme"/>{dark ? 'Light':'Dark'} theme</button>
      </div>
    </header>
    <main className="iv" id="vv-main" tabIndex={-1}>
      <div className="iv-row">
        <div><p className="iv-kicker">Local workspace · {scope.display_name}</p><h1>Vivado studies</h1></div>
        <div className="iv-actions">
          <small>{query.dataUpdatedAt ? 'Last read '+new Date(query.dataUpdatedAt).toLocaleTimeString() : 'Reading history…'}</small>
          <button disabled={busy} onClick={() => void refresh()}>{reconnect ? 'Reconnect':'Refresh'}</button>
        </div>
      </div>
      {warning && <div className="fx-notice" role="alert">{warning}</div>}
      <div className="vv-message" role="status">{busy ? 'Confirming action…' : notice}
        {latest && <span className="iv-sr">Public rehearsal · {statuses[latest.status]}</span>}</div>
      {state && latest && <div className="vv-grid">
        <aside>
          <nav aria-label="Projects" className="vv-projects">
            <button aria-pressed={audit} onClick={() => pick('audit')}>
              <strong>Exercise3</strong><span>Nexys Video · Artix-7</span><small className="iv-warn">Audit only · Live blocked</small>
            </button>
            <button aria-pressed={current} onClick={() => pick('latest')}>
              <strong>Public rehearsal</strong><span>Verilator · Synthetic reports</span><small>{statuses[latest.status]}</small>
            </button>
          </nav>
          {!!latest.attempts.length && <nav className="vv-history" aria-label="Attempt history">
            <h2>History</h2>
            {[...latest.attempts].reverse().map(a => <button key={a.id}
              aria-pressed={!audit && study?.attempt_id === a.id} onClick={() => pick(a.id)}>
              <strong>{label(a.stage)} · {label(a.status)}</strong><code>{short(a.id)}</code>
            </button>)}
          </nav>}
        </aside>
        {audit ? <History discovery={state.discovery}/> : study ? <Inspector key={study.attempt_id ?? 'idle'} api={api} state={state}
          study={study} current={current} locked={busy || !!warning} send={send}/> :
          !warning && <p role="status">Reading selected attempt…</p>}
      </div>}
    </main>
  </div>
}

export function VivadoWorkbench() {
  useEffect(() => {
    const previous = document.title
    document.title = 'Vivado studies · VerifForge'
    return () => {document.title = previous}
  },[])
  return <PairedWorkbench Profile={Desk} title="Vivado studies" retainOnDisconnect
    disconnected="Reopen History to check existing requests before considering another approval."/>
}
