import { useEffect, useRef, useState } from 'react'
import type { FormEvent, MouseEvent } from 'react'
import { WorkbenchShell } from './WorkbenchShell'
import { caseLabels, StatusEvidence } from './LocalStatusInvestigation'
import { InvestigationError, artifactHref } from './engineeringInvestigationApi'
import { readArtifactBytes } from './RecordedArtifactPreview'
import {
  checkRuntime, openRecorded, ReaderChanged, ReviewRequired, sameReview, saveCase, WorkspaceChanged,
} from './recordedRuntime'
import type { CaseId, RecordedData, Runtime } from './recordedRuntime'
import './recordedWorkbench.css'

type Session = {
  runtime: Runtime
  controller: AbortController
  data?: RecordedData
}
type Screen =
  | { kind: 'checking' }
  | { kind: 'pair'; runtime: Runtime; error?: string }
  | { kind: 'connected'; session: Session }
  | { kind: 'blocked'; title: string; message: string; action?: 'reload' | 'controller' }

const recovery = {
  unavailable: 'Check the database and reader in the Windows controller, then reconnect.',
  locked: 'Restart the reader from the Windows controller to get a new pairing code.',
  expired: 'Access expired. Renew the review in the Windows controller before reconnecting.',
  withdrawn: 'Access was withdrawn. Confirm this workspace and its review in the Windows controller.',
}

function blocked(error: unknown): Screen {
  if (error instanceof WorkspaceChanged) return {
    kind: 'blocked', title: 'Workspace changed', action: 'controller',
    message: 'This address no longer matches the workspace you opened. Open the intended workspace from the Windows controller.',
  }
  if (error instanceof ReaderChanged) return {
    kind: 'blocked', title: 'Reader restarted', action: 'reload',
    message: 'Reload the Workbench to verify the new reader and pair this browser again.',
  }
  if (error instanceof ReviewRequired || error instanceof InvestigationError && error.status === 409) return {
    kind: 'blocked', title: 'Review required', message: 'Recorded access could not be verified. Check the active review in the Windows controller.',
  }
  if (error instanceof InvestigationError && error.status === 404) return {
    kind: 'blocked', title: 'Saved investigation unavailable',
    message: 'Check the registered project and version in the Windows controller. No alternate version was opened.',
  }
  return { kind: 'blocked', title: 'Reconnect required', message: recovery.unavailable }
}

function checkedAt(seconds: number) {
  const time = new Date(seconds * 1000)
  return <time dateTime={time.toISOString()}>{time.toLocaleString()}</time>
}

function Pairing({ runtime, error, pair }: { runtime: Runtime; error?: string; pair: (code: string) => void }) {
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const input = event.currentTarget.querySelector('input')!
    const code = input.value
    input.value = ''
    if (/^[0-9]{8}$/.test(code)) pair(code)
  }
  return <section className="reader-pair" aria-labelledby="pair-heading">
    <span className="eyebrow">BROWSER ACCESS</span>
    <h1 id="pair-heading">Pair this browser</h1>
    <p>Confirm <strong>{runtime.display_name}</strong> in the Windows controller and enter its eight-digit code.</p>
    <form onSubmit={submit} autoComplete="off">
      <label htmlFor="pair-code">Pairing code</label>
      <div className="reader-actions">
        <input id="pair-code" inputMode="numeric" pattern="[0-9]{8}" maxLength={8} required autoComplete="off"
          aria-describedby="pair-help" spellCheck={false} />
        <button className="primary" type="submit">Pair browser</button>
      </div>
      {error && <p role="alert" className="notice error">{error}</p>}
    </form>
    <p id="pair-help" className="muted">Use the current reader’s code. Five incorrect attempts lock pairing.</p>
  </section>
}

const tools = [
  ['simulation', 'Simulation'], ['queue', 'Job queue'], ['repair', 'Repair'], ['export', 'ZIP export'],
  ['planner', 'Planner'], ['deepseek_flash', 'DeepSeek Flash'], ['vivado', 'Vivado'], ['kicad', 'KiCad'],
] as const

function RuntimeSummary({ runtime, refresh, verifying }: { runtime: Runtime; refresh: () => void; verifying: boolean }) {
  return <section className="reader-summary" aria-labelledby="reader-heading">
    <div className="reader-actions">
      <div>
        <h1 id="reader-heading">{runtime.display_name}</h1>
        <p className="reader-state" role="status">{verifying ? 'Verifying reader access…' : 'Ready for recorded investigations'}</p>
      </div>
      <button onClick={refresh} disabled={verifying}>Refresh recorded evidence</button>
    </div>
    <dl className="reader-facts">
      <div><dt>PostgreSQL</dt><dd>Connected</dd></div>
      <div><dt>Reviewed evidence</dt><dd>{runtime.evidence ? `${runtime.evidence.artifact_count} artifacts` : 'Empty workspace'}</dd></div>
      <div><dt>Last checked</dt><dd>{checkedAt(runtime.checked_at)}</dd></div>
    </dl>
    <details>
      <summary>Reader details and optional tools</summary>
      <dl className="reader-tools">
        {tools.map(([key, label]) => {
          const state = runtime.capabilities?.[key]
          return <div key={key}><dt>{label}</dt><dd>{state === 'disabled' ? 'Disabled' : state === 'not_checked' ? 'Not checked' : 'Unknown'}</dd></div>
        })}
      </dl>
      <p>Recorded evidence opens without running tools or contacting a model. Use a separate execution profile to run experiments.</p>
      <dl className="reader-identity">
        <div><dt>Workspace ID</dt><dd><code>{runtime.workspace_id}</code></dd></div>
        <div><dt>Installed release</dt><dd><code>{runtime.release_id}</code></dd></div>
        <div><dt>Reader generation</dt><dd><code>{runtime.generation}</code></dd></div>
        <div><dt>Access expires</dt><dd>{checkedAt(runtime.expires_at)}</dd></div>
      </dl>
      <p>Change workspaces or stop the reader from the Windows controller.</p>
    </details>
  </section>
}

function Evidence({ session, data, fail }: { session: Session; data: RecordedData; fail: (message: string) => void }) {
  const { runtime, controller: { signal } } = session
  const { project, detail, artifacts, projection, selection } = data
  const [label, setLabel] = useState<CaseId | null>(selection === 'unavailable' ? null : selection)
  const [busy, setBusy] = useState<'save' | 'download' | null>(null)
  const [notice, setNotice] = useState('')
  const select = async (next: CaseId) => {
    if (busy || signal.aborted) return
    setBusy('save')
    setNotice('Saving the selected case…')
    try {
      await saveCase(runtime, next, signal)
      if (signal.aborted) return
      setLabel(next)
      setNotice('Selection saved in this workspace.')
      setBusy(null)
      if (!label) requestAnimationFrame(() => {
        if (!signal.aborted) document.getElementById('daily-case')?.focus()
      })
    } catch {
      if (!signal.aborted) fail('The selected case could not be saved. Reconnect to check the last saved selection.')
    }
  }
  async function download(event: MouseEvent<HTMLElement>) {
    const anchor = (event.target as Element).closest<HTMLAnchorElement>('a[download]')
    if (!anchor) return
    event.preventDefault()
    if (busy || signal.aborted) return
    setBusy('download')
    setNotice('Checking the download…')
    try {
      const row = artifacts.find(item => artifactHref(detail, item) === anchor.getAttribute('href'))
      if (!row || runtime.expires_at * 1000 <= Date.now()) throw new Error()
      const bytes = await readArtifactBytes(detail, row, signal, true)
      if (signal.aborted) return
      const file = document.createElement('a')
      const url = URL.createObjectURL(new Blob([bytes], { type: 'application/octet-stream' }))
      file.download = `${row.sha256}.bin`
      file.href = url
      file.click()
      window.setTimeout(() => URL.revokeObjectURL(url), 1000)
      setNotice(`${row.size} bytes verified. Check your browser’s downloads.`)
      setBusy(null)
    } catch {
      if (!signal.aborted) fail('Download incomplete. Reconnect and choose the file again.')
    }
  }
  return <section id="recorded-evidence" className="panel local-status reader-evidence" aria-labelledby="daily-title"
    onClick={event => void download(event)}>
    <div className="reader-actions">
      <div>
        <span className="eyebrow">RECORDED INVESTIGATION</span>
        <h2 id="daily-title">{project}</h2>
        <p>Version {detail.ordinal} · {label ? caseLabels[label] : 'Saved replay of restored header'}</p>
      </div>
      {label ? <button onClick={() => document.getElementById('daily-case')?.focus()}>Resume investigation</button>
        : <button className="primary" disabled={!!busy} onClick={() => void select('candidate-replay')}>Open restored STATUS replay</button>}
    </div>
    {selection === 'unavailable' && !label && <p className="notice" role="alert">The last selection does not match this reviewed investigation. Open the verified replay to replace it.</p>}
    <details>
      <summary>Project and version identity</summary>
      <dl className="reader-identity">
        <div><dt>Project</dt><dd><code>{detail.projectId}</code></dd></div>
        <div><dt>Investigation</dt><dd><code>{detail.investigationId}</code></dd></div>
        <div><dt>Version</dt><dd><code>{detail.id}</code></dd></div>
        <div><dt>Version SHA-256</dt><dd><code>{detail.contentHash}</code></dd></div>
      </dl>
    </details>
    <div role="status" className="reader-notice">{notice}</div>
    {label && <StatusEvidence uid="daily" detail={detail} artifacts={artifacts} projection={projection}
      label={label} setLabel={next => void select(next)} saving={!!busy}
      onPreviewFailure={() => fail('The preview could not be verified. Reconnect to review the original evidence.')} />}
  </section>
}

export function RecordedWorkbench() {
  const [screen, setScreen] = useState<Screen>({ kind: 'checking' })
  const [last, setLast] = useState<number>()
  const [verifying, setVerifying] = useState(false)
  const current = useRef<AbortController | null>(null)

  function replace(next: Screen) {
    current.current?.abort()
    current.current = null
    setVerifying(false)
    setScreen(next)
  }

  async function connect(code?: string) {
    replace({ kind: 'checking' })
    const controller = new AbortController()
    current.current = controller
    const { signal } = controller
    try {
      let runtime: Runtime
      let error: string | undefined
      try {
        runtime = await checkRuntime(signal, code)
      } catch (cause) {
        if (!code || !(cause instanceof InvestigationError) || ![400, 401, 403, 429].includes(cause.status)) throw cause
        error = 'Code not accepted. Check the current code in the Windows controller.'
        runtime = await checkRuntime(signal)
      }
      if (signal.aborted) return
      if (runtime.state === 'unpaired') return replace({ kind: 'pair', runtime, error })
      if (runtime.state !== 'ready') return replace({ kind: 'blocked',
        title: runtime.state === 'locked' ? 'Pairing locked' : 'Review required', message: recovery[runtime.state] })
      const data = runtime.evidence ? await openRecorded(runtime.evidence, signal) : undefined
      if (signal.aborted) return
      if (runtime.expires_at * 1000 <= Date.now()) throw new ReviewRequired()
      setLast(runtime.checked_at)
      setScreen({ kind: 'connected', session: { runtime, controller, data } })
    } catch (cause) {
      if (!signal.aborted) replace(blocked(cause))
    }
  }

  useEffect(() => {
    void connect()
    const offline = () => replace(blocked(null))
    const restore = (event: PageTransitionEvent) => { if (event.persisted) void connect() }
    window.addEventListener('offline', offline)
    window.addEventListener('pagehide', offline)
    window.addEventListener('pageshow', restore)
    return () => {
      current.current?.abort()
      window.removeEventListener('offline', offline)
      window.removeEventListener('pagehide', offline)
      window.removeEventListener('pageshow', restore)
    }
  }, [])

  const session = screen.kind === 'connected' ? screen.session : undefined
  useEffect(() => {
    if (!session) return
    const { runtime, controller: { signal } } = session
    let pending = false
    async function verify() {
      if (signal.aborted || pending) return
      pending = true
      const focused = document.activeElement
      setVerifying(true)
      try {
        const next = await checkRuntime(signal)
        if (signal.aborted) return
        if (next.state === 'unpaired') return replace({ kind: 'pair', runtime: next })
        if (!sameReview(runtime, next)) throw new ReviewRequired()
        setLast(next.checked_at)
      } catch (cause) {
        if (!signal.aborted) replace(blocked(cause))
      } finally {
        pending = false
        if (!signal.aborted) {
          setVerifying(false)
          if (focused instanceof HTMLElement) requestAnimationFrame(() => {
            if (!signal.aborted && document.activeElement === document.body && focused.isConnected) focused.focus({ preventScroll: true })
          })
        }
      }
    }
    const expiry = window.setTimeout(() => {
      if (!signal.aborted) replace(blocked(new ReviewRequired()))
    }, Math.max(0, runtime.expires_at * 1000 - Date.now()))
    const poll = window.setInterval(verify, 10000)
    window.addEventListener('focus', verify)
    return () => {
      clearInterval(poll)
      clearTimeout(expiry)
      window.removeEventListener('focus', verify)
    }
  }, [session])

  useEffect(() => {
    if (screen.kind === 'pair') document.getElementById('pair-code')?.focus()
    else if (screen.kind !== 'checking') document.getElementById('main')?.focus()
  }, [screen])

  return <WorkbenchShell project={session?.runtime.display_name ?? 'VerifForge Next'} recorded={{ evidence: !!session?.data }}>
    <div className="reader">
      {screen.kind === 'checking' && <p role="status">Checking workspace and recorded access…</p>}
      {screen.kind === 'pair' && <Pairing runtime={screen.runtime} error={screen.error} pair={code => void connect(code)} />}
      {screen.kind === 'blocked' && <section className="reader-pair">
        <h1>{screen.title}</h1>
        <p role="alert">{screen.message}</p>
        {last && <p className="muted">Last verified {checkedAt(last)}</p>}
        {screen.action === 'reload' ? <button className="primary" onClick={() => window.location.reload()}>Reload Workbench</button>
          : screen.action !== 'controller' && <button className="primary" onClick={() => void connect()}>Reconnect</button>}
      </section>}
      {session && <>
        <RuntimeSummary runtime={{ ...session.runtime, checked_at: last ?? session.runtime.checked_at }} refresh={() => void connect()} verifying={verifying} />
        {session.data && <div inert={verifying} aria-busy={verifying}
          onClickCapture={event => { if (verifying) { event.preventDefault(); event.stopPropagation() } }}>
          <Evidence session={session} data={session.data}
            fail={message => { if (!session.controller.signal.aborted) replace({ kind: 'blocked', title: 'Reconnect required', message }) }} />
        </div>}
      </>}
    </div>
  </WorkbenchShell>
}
