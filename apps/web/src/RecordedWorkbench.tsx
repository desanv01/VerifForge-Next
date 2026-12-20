import { useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { InvestigationError } from './engineeringInvestigationApi'
import { checkRuntime, ReaderChanged, ReviewRequired, sameReview, WorkspaceChanged } from './recordedRuntime'
import type { Runtime } from './recordedRuntime'
import { catalogFor, loadWorkspace } from './workbench/preferences'
import { Desk } from './workbench/Desk'
import { Mark } from './workbench/icons'
import './recordedWorkbench.css'

type Session = Awaited<ReturnType<typeof loadWorkspace>> & {
  controller: AbortController
  client: QueryClient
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
        error = 'Pairing declined. Check the current code in the controller.'
        runtime = await checkRuntime(signal)
      }
      if (signal.aborted) return
      if (runtime.state === 'unpaired') return replace({ kind: 'pair', runtime, error })
      if (runtime.state !== 'ready') return replace({ kind: 'blocked',
        title: runtime.state === 'locked' ? 'Pairing locked' : 'Review required', message: recovery[runtime.state] })
      const records = await loadWorkspace(runtime, signal)
      if (signal.aborted) return
      if (runtime.expires_at * 1000 <= Date.now()) throw new ReviewRequired()
      const client = new QueryClient({ defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false } } })
      signal.addEventListener('abort', () => client.clear(), { once: true })
      setLast(runtime.checked_at)
      setScreen({ kind: 'connected', session: { ...records, controller, client } })
    } catch (cause) {
      if (!signal.aborted) replace(blocked(cause))
    }
  }

  useEffect(() => {
    void connect()
    const retire = () => replace({ kind: 'checking' })
    const restore = (event: PageTransitionEvent) => { if (event.persisted) void connect() }
    function visibility() {
      if (document.hidden) retire()
      else void connect()
    }
    window.addEventListener('pagehide', retire)
    window.addEventListener('pageshow', restore)
    document.addEventListener('visibilitychange', visibility)
    return () => {
      current.current?.abort()
      window.removeEventListener('pagehide', retire)
      window.removeEventListener('pageshow', restore)
      document.removeEventListener('visibilitychange', visibility)
    }
  }, [])

  const session = screen.kind === 'connected' ? screen.session : undefined
  useEffect(() => {
    if (!session) return
    const { workspace: { runtime, catalog }, controller: { signal } } = session
    let pending: AbortController | undefined
    async function verify(guard = false) {
      if (signal.aborted || (pending && !guard)) return
      pending?.abort()
      pending = new AbortController()
      const check = AbortSignal.any([signal, pending.signal])
      const focused = document.activeElement
      if (guard) setVerifying(true)
      try {
        const next = await checkRuntime(check)
        if (check.aborted) return
        if (next.state === 'unpaired') return replace({ kind: 'pair', runtime: next })
        if (!sameReview(runtime, next)) throw new ReviewRequired()
        const currentCatalog = await catalogFor(next, check)
        if (check.aborted) return
        if (currentCatalog.catalog_sha256 !== catalog.catalog_sha256) throw new ReviewRequired()
        setLast(next.checked_at)
      } catch (cause) {
        if (!check.aborted) replace(blocked(cause))
      } finally {
        if (!check.aborted) pending = undefined
        if (!check.aborted && guard) {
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
    const poll = window.setInterval(() => void verify(), 10000)
    const onReturn = () => void verify(true)
    window.addEventListener('focus', onReturn)
    window.addEventListener('offline', onReturn)
    return () => {
      pending?.abort()
      clearInterval(poll)
      clearTimeout(expiry)
      window.removeEventListener('focus', onReturn)
      window.removeEventListener('offline', onReturn)
    }
  }, [session])

  useEffect(() => {
    if (screen.kind === 'pair') document.getElementById('pair-code')?.focus()
    else if (screen.kind === 'blocked') document.getElementById('main')?.focus()
  }, [screen])

  if (session) {
    const { workspace, controller: { signal }, client, saved } = session
    return <QueryClientProvider client={client}>
      <Desk workspace={workspace} signal={signal} saved={saved} checking={verifying}
        checkedAt={last ?? workspace.runtime.checked_at} refresh={() => void connect()}
        fail={(message, title = 'Reconnect required') => {
          if (!signal.aborted) replace({ kind: 'blocked', title, message })
        }} />
    </QueryClientProvider>
  }

  return <div className="vf-workbench vf-entry">
    <div className="vf-brand"><Mark />VerifForge</div>
    <main id="main" tabIndex={-1}>
      {screen.kind === 'checking' && <p role="status">Checking workspace and recorded access…</p>}
      {screen.kind === 'pair' && <Pairing runtime={screen.runtime} error={screen.error} pair={code => void connect(code)} />}
      {screen.kind === 'blocked' && <section className="reader-pair">
        <h1>{screen.title}</h1>
        <p role="alert">{screen.message}</p>
        {last && <p className="muted">Last verified {checkedAt(last)}</p>}
        {screen.action === 'reload' ? <button className="primary" onClick={() => window.location.reload()}>Reload Workbench</button>
          : screen.action !== 'controller' && <button className="primary" onClick={() => void connect()}>Reconnect</button>}
      </section>}
    </main>
  </div>
}
