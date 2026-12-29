import { useEffect, useState } from 'react'
import { useMedia } from '../Controls'
import { Icon, Mark } from '../icons'
import { active, published, stages } from './api'
import type { State } from './api'
import { Compare, Inventory } from './Compare'
import { Campaigns } from './Campaigns'
import { Downloads, History, Quarantine } from './History'
import { Code, label, Source, when, Workflow } from './Source'
import { useController } from './useController'
import type { Controls } from './useController'
import './preservation.css'

const views = {
  Stages: 'workspace', Comparison: 'compare', Investigations: 'folder',
  Quarantine: 'lock', Downloads: 'evidence',
} as const

function Desk({state:s, controls:c}: {state: State; controls: Controls}) {
  const [view,set] = useState<keyof typeof views>(published(s) ? 'Investigations' : 'Stages')
  const narrow = useMedia('(max-width: 860px)')
  const op = s.operations.at(-1)
  const archive = s.provenance === 'historical'
  const execution = op ? label(op.execution) : 'Not started'
  return <main id="pv-main" tabIndex={-1}>
    <div className="pv-top">
      <div className="pv-row">
        <div>
          <p className="pv-kicker">{archive ? 'Private archive' : 'Rehearsal'} · Revision {s.revision}</p>
          <h1>{archive ? 'Historical archive' : 'Preservation and adoption'}</h1>
        </div>
        <div className="vf-actions">
          <code>Run {s.runId}</code>
          <button disabled={c.busy} onClick={c.refresh}>{c.stale ? 'Reconcile run':'Refresh'}</button>
        </div>
      </div>
      <dl className="pv-outcomes">
        {archive ? <div><dt>Campaigns</dt><dd>{s.evidence.investigations.length}</dd></div>
          : <div><dt>Execution</dt><dd>{execution}</dd></div>}
        <div><dt>Integrity</dt><dd className={s.integrity === 'match' ? 'pv-ok' : s.integrity === 'mismatch' ? 'pv-danger':''}>{label(s.integrity)}</dd></div>
        <div><dt>Provenance</dt><dd>{label(s.provenance)}</dd></div>
        <div><dt>Adoption</dt><dd>{label(s.adoption)}</dd></div>
        <div><dt>{archive ? 'Access' : 'Human decision'}</dt><dd>{label(s.decision)}</dd></div>
      </dl>
      {c.error && <p className="pv-alert" role="alert">{c.error}</p>}
      {c.notice && <p className="pv-ok" role="status">{c.notice}</p>}
      {op && <span className="pv-sr" role="status">{stages[op.stage]} · {execution} · {op.phase}</span>}
    </div>
    <div className="pv-desk">
      {narrow ? <details>
        <summary>Source and destination</summary>
        <Source state={s}/>
      </details> : <Source state={s}/>}
      <div className="pv-content">
        <nav aria-label="Preservation">
          {(Object.keys(views) as (keyof typeof views)[]).filter(key => !archive || key !== 'Stages').map(key =>
            <button key={key} aria-current={view === key ? 'page' : undefined} onClick={() => set(key)}>
              <Icon name={views[key]}/>{key}
            </button>)}
        </nav>
        <div className="pv-stack pv-pad" key={s.generation}>
          {!archive && view === 'Stages' && <><Workflow state={s} controls={c}/><Inventory state={s}/></>}
          {view === 'Comparison' && <Compare state={s}/>}
          {archive ? <div hidden={view !== 'Investigations'}><Campaigns state={s} controls={c}/></div>
            : view === 'Investigations' && <History state={s} controls={c}/>}
          {view === 'Quarantine' && <Quarantine state={s}/>}
          {view === 'Downloads' && <Downloads state={s} controls={c}/>}
        </div>
      </div>
    </div>
  </main>
}

export function PreservationWorkbench() {
  const c = useController()
  const session = c.session
  const current = session?.state.operations.at(-1)
  const systemDark = useMedia('(prefers-color-scheme: dark)')
  const [dark,set] = useState<boolean>()
  const night = dark ?? systemDark
  useEffect(() => {
    const title = document.title
    document.title = 'Preservation · VerifForge'
    return () => { document.title = title }
  }, [])
  return <div className="vf-workbench pv" data-theme={night ? 'dark':'light'}>
    <a className="vf-skip" href="#pv-main">Skip to preservation</a>
    <header className="pv-row">
      <span className="vf-brand"><Mark/>VerifForge</span>
      <div className="vf-actions">
        <span className="pv-access"><Icon name="lock" size={16}/>
          {c.stale ? 'Disconnected' : !session || !session.writer || published(session.state) ? 'Read-only' : 'Approval required'}
        </span>
        {session && <small>Expires {when(session.expiresAt)}</small>}
        <button onClick={() => set(!night)}><Icon name="theme"/>{night ? 'Light':'Dark'} theme</button>
        {session && <button disabled={c.busy || (!c.stale && active(current))} onClick={c.disconnect}>
          {c.stale ? 'Pair again' : 'Unpair'}
        </button>}
      </div>
    </header>
    {session ? <Desk key={session.state.runId} state={session.state} controls={c}/> :
      <main id="pv-main" tabIndex={-1} className="pv-pair pv-stack">
        <p className="pv-kicker">Local workspace · H</p>
        <h1>Pair with Preservation</h1>
        <p>Open <strong>VerifForge-Next.cmd</strong> and choose <strong>H — Preservation and adoption</strong>.
          For the read-only historical archive, choose <strong>A</strong>. Enter the one-time code from that Windows console.</p>
        <Code label="Pairing code" action="Pair" submit={c.connect} disabled={c.busy}/>
        {c.error && <p className="pv-alert" role="alert">{c.error}</p>}
        <small>Pairing replaces access in other tabs and can stop an active operation. Each rehearsal step requires a separate approval.</small>
      </main>}
  </div>
}
