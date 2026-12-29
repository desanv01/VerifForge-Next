import { useEffect, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Icon, Mark } from '../icons'
import { useMedia } from '../Controls'
import { PairedWorkbench } from '../execution/Workbench'
import type { Session } from '../execution/Workbench'
import { RequestError } from '../execution/api'
import { useSaved } from '../execution/common'
import { design, label } from '../execution/model'
import { decide, problem, snapshot } from './api'
import { Decision } from './Decision'
import { Inspector } from './Inspector'
import { Readiness } from './Readiness'
import { Timeline } from './Timeline'
import type { Selection } from './Timeline'
import { eventLabel, resultLabel, states, when } from './model'
import type { Action, RecoveryCase } from './model'
import './recovery.css'

function Outcomes({record:c}:{record:RecoveryCase}) {
  const d = c.replacement ?? c.original
  const actor = c.events.at(-1)
  return <dl className="rc-outcomes" aria-live="polite" aria-atomic="true">
    <div><dt>Execution</dt><dd>{d ? label(d.execution_status) : 'Not started'}</dd></div>
    <div><dt>Design verdict</dt><dd className={d?.verdict === 'design_mismatch' ? 'iv-warn':''}>
      {d && design(d) ? label(d.verdict!) : 'No design verdict'}</dd></div>
    <div><dt>{c.mode === 'control' ? 'Control':'Recovery'}</dt>
      <dd className={c.outcome !== 'inconclusive' ? 'iv-ok':''}>{resultLabel(c)}</dd></div>
    <div><dt>Last event</dt><dd>{actor ? eventLabel(actor.action) : 'None recorded'}</dd></div>
  </dl>
}

function Desk({api,scope,client}:Session) {
  const systemDark = useMedia('(prefers-color-scheme: dark)')
  const [dark,toggle] = useSaved('dark',systemDark,v => typeof v === 'boolean')
  const [picked,choose] = useState<Selection>()
  const [busy,setBusy] = useState(false)
  const [error,setError] = useState('')
  const [notice,announce] = useState('')
  const pending = useRef(false)
  const seen = useRef<RecoveryCase | undefined>(undefined)
  const key = ['recovery',scope.workspace_id,scope.generation]
  const query = useQuery({
    queryKey:key, queryFn:async ({signal}) => {
      const next = await snapshot(api,scope,signal)
      const c = next.record
      const prev = seen.current
      if (prev && (prev.id !== c.id || prev.version > c.version ||
          prev.preview.stimulus_sha256 !== c.preview.stimulus_sha256 ||
          prev.original && prev.original.id !== c.original?.id ||
          prev.replacement && prev.replacement.id !== c.replacement?.id)) {
        throw new Error('Case changed')
      }
      seen.current = c
      return next
    },
    refetchInterval:q => q.state.error || busy ? false :
      q.state.data?.readiness.compute && q.state.data.record.state !== 'sealed' ? 2000 : 15000,
    refetchOnWindowFocus:true,
  })
  const state = query.data
  const c = state?.record
  const r = state?.readiness
  const selected = picked ?? (c?.replacement ? 'replacement' : 'original')
  async function submit(review:RecoveryCase,action:Action) {
    if (pending.current || query.error || error) return
    pending.current = true
    setBusy(true)
    announce('')
    try {
      await client.cancelQueries({queryKey:key})
      const response = await decide(api,scope,review,action)
      const updated = await query.refetch({throwOnError:true})
      if (!updated.data || updated.data.record.version < response.version) throw new Error('Pending readback')
      if (action === 'replacement') choose('replacement')
      announce('Recorded '+eventLabel(action).toLowerCase()+' · Version '+response.version)
    } catch (e) {
      if (api.signal.aborted) return
      setError(e instanceof RequestError && e.status < 500 ? problem(e) :
        'Acknowledgement uncertain. Check the decision history and console before taking further action. No automatic retry.')
    } finally {
      setBusy(false)
      pending.current = false
    }
  }
  async function refresh() {
    if (pending.current) return
    const result = await query.refetch()
    if (result.isSuccess) { setError(''); announce('Refreshed '+when(result.data.readiness.checked_at)) }
  }

  return <div className="vf-workbench fx rc" data-theme={dark ? 'dark':'light'}>
    <a className="vf-skip" href="#rc-main">Skip to recovery</a>
    <header className="iv-row">
      <span className="vf-brand"><Mark/>VerifForge</span>
      <div className="vf-actions">
        <span><Icon name="lock" size={16}/> {query.error ? 'Access on hold' :
          !r ? 'Checking access' : r.restored ? 'Restored · Read-only' : r.compute ? 'Approval required' : 'Read-only'}</span>
        <small>Expires {when(scope.expires_at)}</small>
        <button onClick={() => toggle(!dark)}><Icon name="theme"/>{dark ? 'Light':'Dark'} theme</button>
      </div>
    </header>
    <main className="iv" id="rc-main" tabIndex={-1}>
      <div className="iv-row">
        <div><p className="iv-kicker">{!r ? 'Local workspace' : r.mode === 'drill' ? 'Isolated FIFO drill' : 'Uninterrupted FIFO control'}</p>
          <h1>Controlled recovery</h1></div>
        <div className="iv-actions">
          <small>Workspace <code>{scope.workspace_id}</code></small>
          <button disabled={busy} onClick={() => void refresh()}>Refresh</button>
        </div>
      </div>
      {query.error || error ? <div className="fx-notice" role="alert">
        {query.error ? problem(query.error) : error} {r && <>Last verified {when(r.checked_at)}. </>}
        Refresh to read the current state.
      </div> : null}
      <div role="status" className="iv-sr">{notice} {c && states[c.state]} {busy && 'Checking decision…'}</div>
      {state && r && c && !query.error ? <>
        <Outcomes record={c}/>
        <Decision snapshot={state} busy={busy || !!error} submit={submit}/>
        <Readiness data={r}/>
        <div className="rc-desk">
          <Timeline record={c} selected={selected} choose={choose}/>
          <Inspector api={api} record={c} selected={selected} key={selected} />
        </div>
      </> : !query.error && <p role="status">Reading the case and checking access…</p>}
    </main>
  </div>
}

export function RecoveryWorkbench() {
  useEffect(() => {
    const previous = document.title
    document.title = 'Controlled recovery · VerifForge'
    return () => { document.title = previous }
  },[])
  return <PairedWorkbench Profile={Desk} title="Controlled recovery"
    disconnected="Inspect the case and console after reconnecting. Do not repeat a decision with an uncertain outcome."/>
}
