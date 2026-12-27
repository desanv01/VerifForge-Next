import { useEffect, useRef, useState } from 'react'
import type { CSSProperties, ComponentType } from 'react'
import { QueryClient, QueryClientProvider, useQuery, useQueryClient } from '@tanstack/react-query'
import { Icon, Mark } from '../icons'
import { Overlay, Splitter, useMedia } from '../Controls'
import { Facts } from '../views/shared'
import { Client, connect, forgetPairing, preference, remember, RequestError } from './api'
import { active, design, label, runnable, short, validID, variant } from './model'
import type { Plan, Scope, Summary } from './model'
import { identity, locationFor, Notice, Outcome, panels, title, useDesk, useSaved, Workspace } from './common'
import type { Page } from './common'
import { Editor } from './Editor'
import { Investigation } from './Investigation'
import './execution.css'

export type Session = { api: Client; scope: Scope; client: QueryClient; reconnect?: () => void }
const recovery: Record<string,string> = {
  expired:'Access expired. Reopen FIFO studies from the Windows launcher.',
  withdrawn:'Access withdrawn. Check the workspace in the launcher.',
  locked:'Pairing locked. Restart FIFO studies from the Windows launcher.',
  unavailable:'Connection lost. Check the database and the execution workspace, then reconnect.',
}

export function FifoWorkbench() {
  return <PairedWorkbench Profile={Desk} title="FIFO studies"/>
}

export function PairedWorkbench({ Profile,title,disconnected,retainOnDisconnect }: {
  Profile:ComponentType<Session>; title:string; disconnected?:string; retainOnDisconnect?:boolean
}) {
  const [session,set] = useState<Session>()
  const [pair,offer] = useState<Scope>()
  const [error,report] = useState('')
  const ref = useRef<AbortController | null>(null)
  const verified = useRef<number>(0)
  const localRecovery = title !== 'FIFO studies'
  function reset(message = '') {
    if (retainOnDisconnect && message) forgetPairing()
    ref.current?.abort()
    set(undefined)
    offer(undefined)
    report(message.replace('FIFO studies',title))
  }
  async function open(code?: string) {
    reset()
    const owner = new AbortController()
    ref.current = owner
    const { signal } = owner
    const unpair = () => { if (!signal.aborted) reset('Session changed. Reconnect to pair this browser again.') }
    try {
      const scope = await connect(signal,code)
      if (signal.aborted) return
      if (scope.state === 'unpaired') return offer(scope)
      if (scope.state !== 'ready') return reset(recovery[scope.state] ?? recovery.unavailable)
      // Installed repair studies unmount on disconnect. The query manager can miss the
      // online event while unmounted. A freshly verified loopback session
      // must be able to read its saved selection without internet access.
      const client = new QueryClient({ defaultOptions:{queries:{
        networkMode:localRecovery ? 'always':'online', retry:false, refetchOnWindowFocus:false, gcTime:0,
      }} })
      signal.addEventListener('abort',() => client.clear(),{ once:true })
      verified.current = scope.checked_at
      let stale = false, reconciling = false
      const disconnect = () => {
        if (signal.aborted) return
        if (!retainOnDisconnect) return reset(recovery.unavailable)
        stale = true
        set(current => current && {...current,reconnect:check})
      }
      const api = new Client(scope,signal,unpair,localRecovery ? disconnect : undefined,
        retainOnDisconnect ? () => !stale && !reconciling : undefined)
      set({ api,scope,client })
      let checking = false
      async function check() {
        if (signal.aborted || checking) return
        checking = true
        try {
          const next = await connect(signal)
          if (signal.aborted) return
          if (next.state !== 'ready') return reset(recovery[next.state] ?? 'Pairing changed. Reconnect to review this workspace.')
          if (next.csrf_token !== scope.csrf_token || next.expires_at !== scope.expires_at) return unpair()
          if (stale) {
            reconciling = true
            stale = false
            await client.invalidateQueries({predicate:query => ['profile','jobs','job'].includes(String(query.queryKey[0]))},
              {throwOnError:true})
            if (signal.aborted || stale) return
          }
          verified.current = next.checked_at
          set({ scope:next,client,api })
        } catch (e) {
          if (retainOnDisconnect && (e instanceof TypeError || e instanceof Error && e.name === 'TimeoutError' ||
              e instanceof RequestError && e.status >= 500)) disconnect()
          else if (!signal.aborted) reset(recovery.unavailable)
        }
        finally { checking = false; reconciling = false }
      }
      const expiry = window.setTimeout(() => reset(recovery.expired),scope.expires_at*1000-Date.now())
      const poll = window.setInterval(check,8000)
      window.addEventListener('focus',check,{signal})
      window.addEventListener('offline',localRecovery ? disconnect : check,{signal})
      signal.addEventListener('abort',() => { clearTimeout(expiry); clearInterval(poll) },{once:true})
    } catch (e) {
      if (signal.aborted) return
      if (code && e instanceof RequestError && [400,401].includes(e.status)) {
        try {
          const next = await connect(signal)
          if (next.state === 'unpaired') {
            offer(next)
            return report('Pairing declined. Check the current eight-digit code.')
          }
        } catch { /* Report disconnection below. */ }
      }
      if (!signal.aborted) reset(e instanceof Error && !(e instanceof TypeError) ? e.message : recovery.unavailable)
    }
  }
  useEffect(() => {
    void open()
    const hide = () => reset()
    const restore = (e: PageTransitionEvent) => { if (e.persisted) void open() }
    window.addEventListener('pagehide',hide)
    window.addEventListener('pageshow',restore)
    return () => {
      ref.current?.abort()
      window.removeEventListener('pagehide',hide)
      window.removeEventListener('pageshow',restore)
    }
  },[])
  if (session) return <QueryClientProvider client={session.client}><Profile {...session} /></QueryClientProvider>
  return <div className="vf-workbench vf-entry">
    <div className="vf-brand"><Mark/>VerifForge</div>
    <main><section className="reader-pair">
      <span className="eyebrow">{title} · Local workspace</span>
      {pair ? <><h1>Pair this browser</h1>
        <p>Confirm <strong>{pair.display_name}</strong> in the Windows launcher and enter its eight-digit code.</p>
        <form autoComplete="off" onSubmit={e => {
          e.preventDefault()
          const input = e.currentTarget.querySelector('input')!
          const code = input.value
          input.value = ''
          if (/^[0-9]{8}$/.test(code)) void open(code)
        }}>
          <label htmlFor="fifo-code">Pairing code</label>
          <div className="reader-actions">
            <input id="fifo-code" autoFocus required autoComplete="off" inputMode="numeric" pattern="[0-9]{8}" maxLength={8}/>
            <button className="primary" type="submit">Pair browser</button>
          </div>
          {error && <p role="alert" className="error">{error}</p>}
        </form><p className="muted">Five incorrect attempts lock pairing.</p></> :
        error ? <><h1>Reconnect required</h1><p role="alert">{error}</p>
          {localRecovery && !!verified.current && <p>Last verified {new Date(verified.current * 1000).toLocaleString()}. A disconnected tab does not cancel work. Check History after pairing.</p>}
          {!!verified.current && disconnected && <p>{disconnected}</p>}
          <button className="primary" onClick={() => void open()}>Reconnect</button></> :
          <p role="status">Checking workspace access…</p>}
    </section></main>
  </div>
}

const home = {id:'history'}
function address(scope: Scope): Page {
  if (!location.hash) return preference<Page>('page',home,validPage)
  const params = new URLSearchParams(location.hash.slice(1))
  const page: Page = { id:params.get('campaign') ?? '', attempt:params.get('attempt') ?? undefined,
    panel:(params.get('view') ?? undefined) as Page['panel'] }
  return params.get('workspace') === scope.workspace_id && validPage(page) ? page : {id:'missing'}
}
function validPage(p: Page) {
  return (p.id === 'history' && !p.attempt && !p.panel) ||
    (/^[0-9a-f-]{36}$/.test(p.id) && (!p.attempt || validID(p.attempt)) && (!p.panel || panels.includes(p.panel)))
}

function Desk({ api,scope }: Session) {
  const client = useQueryClient()
  const projects = useQuery({queryKey:['projects'],queryFn:({signal}) => api.projects(signal)})
  const records = useQuery({queryKey:['records'],queryFn:({signal}) => api.list(signal),
    refetchInterval:q => q.state.data?.some(r => active(r.execution_status)) ? 3000 : 15000})
  const [page,setPage] = useState(() => address(scope))
  const [draft,setDraft] = useState<Plan>()
  const [modal,show] = useState<'menu'|'tools'|'search'>()
  const [theme,setTheme] = useSaved('theme',window.matchMedia?.('(prefers-color-scheme:dark)').matches ? 'dark' : 'light',
    (x:string) => x === 'dark' || x === 'light')
  const [rail,resize] = useSaved('rail',224,x => Number.isInteger(x) && x >= 200 && x <= 300)
  const [busy,setBusy] = useState(false)
  const [problem,fail] = useState<unknown>()
  const locked = useRef(false)
  const small = useMedia('(max-width:1199px)')
  const narrow = useMedia('(max-width:767px)')
  const main = useRef<HTMLElement>(null)
  const scroll = useRef<HTMLDivElement>(null)
  function go(next: Page, push = true) {
    show(undefined)
    fail(undefined)
    setPage(next)
    if (validPage(next)) {
      remember('page',next)
      const params = new URLSearchParams({workspace:scope.workspace_id,campaign:next.id})
      if (next.attempt) params.set('attempt',next.attempt)
      if (next.panel) params.set('view',next.panel)
      if (push) history.pushState(null,'','#' + params)
    } else if (next.id === 'new') history.pushState(null,'',location.pathname)
    if (next.id !== page.id || next.attempt !== page.attempt) {
      requestAnimationFrame(() => { main.current?.focus(); if (scroll.current) scroll.current.scrollTop = 0 })
    }
  }
  function open(next: Page) {
    if (page.id === 'new' && !window.confirm('Discard this unsaved editor and continue?')) return
    setDraft(undefined)
    go(next)
  }
  const navigate = (next: Page) => { if (!locked.current) open(next) }
  function mutate(work: () => Promise<void>) {
    if (locked.current) return
    locked.current = true
    setBusy(true)
    fail(undefined)
    void work().catch(e => {
      if (!api.signal.aborted) fail(e instanceof RequestError ? e : new Error('Acknowledgment unavailable. Check History or retry the same action to recover the original request.'))
    }).finally(() => {
      locked.current = false
      if (api.signal.aborted) return
      setBusy(false)
      void client.invalidateQueries({queryKey:['records']})
      void client.invalidateQueries({queryKey:['campaign']})
      void client.invalidateQueries({queryKey:['exports']})
    })
  }
  useEffect(() => {
    const back = () => go(address(scope),false)
    const key = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k' && !document.querySelector('dialog[open]')) {
        e.preventDefault()
        show('search')
      }
    }
    window.addEventListener('popstate',back)
    window.addEventListener('keydown',key)
    return () => { window.removeEventListener('popstate',back); window.removeEventListener('keydown',key) }
  },[page,scope])
  const recent = records.data ?? []
  const nav = <nav className="vf-nav" aria-label="Explorer">
    <button aria-current={page.id === 'history' ? 'page' : undefined} onClick={() => navigate(home)}><Icon name="home"/>History</button>
    <button onClick={() => show('search')}><Icon name="search"/>Search</button>
    <hr/><p className="vf-label">Projects</p>
    <div className="vf-folder"><Icon name="folder"/>RTL</div>
    <button className="vf-child" onClick={() => navigate({id:'new'})} aria-current={page.id === 'new' ? 'page' : undefined}>
      <Icon name="fifo"/>New investigation</button>
    <hr/><p className="vf-label">Recent</p>
    {recent.slice(0,10).map(row => <button key={row.id} onClick={() => navigate(locationFor(row))}
      aria-current={page.id === row.id ? 'page' : undefined}>
      <Icon name={row.source_attempt_id ? 'compare':'fifo'}/><span>{title(row)}
        <small>{identity(row).slice(0,8)} · {label(row.execution_status)}</small></span></button>)}
    <button className="vf-account" onClick={() => show('tools')}><Icon name="workspace"/><span>Local workspace<small>{scope.display_name}</small></span></button>
  </nav>
  const capability = runnable(scope) ? 'Execution enabled' : 'Compute offline'
  return <Workspace.Provider value={{api,scope,records:recent,projects:projects.data ?? [],busy,mutate,
    open:next => locked.current ? go(next) : navigate(next),
    copy:c => { if (!locked.current) { setDraft(c.plan); go({id:'new'}) } }}}>
    <div className="vf-workbench vf-desk fx" data-theme={theme} style={{'--rail':rail + 'px'} as CSSProperties}>
      <a href="#main" className="vf-skip" onClick={e => {e.preventDefault();main.current?.focus()}}>Skip to investigation</a>
      <header className="vf-bar">
        {small && <button aria-label="Explorer" onClick={() => show('menu')}><Icon name="menu"/></button>}
        <button className="vf-brand" onClick={() => navigate(home)} aria-label="VerifForge history"><Mark/><span>VerifForge</span></button>
        <button className="vf-workspace-button" onClick={() => show('tools')}><span>{scope.display_name}</span><Icon name="down" size={14}/></button>
        <button className="vf-trigger" aria-label="Search investigations" onClick={() => show('search')}><Icon name="search"/>
          {!narrow && <><span>Search investigations, attempts</span><kbd>Ctrl K</kbd></>}</button>
        <div className="vf-badges"><span>Paired</span>{capability}</div>
        <button aria-label={'Switch to ' + (theme === 'dark' ? 'light':'dark') + ' theme'} onClick={() => setTheme(theme === 'dark' ? 'light':'dark')}><Icon name="theme"/></button>
      </header>
      {!small && <aside className="vf-rail">{nav}<Splitter value={rail} min={200} max={300} resize={resize}/></aside>}
      <main id="main" ref={main} className="vf-main" tabIndex={-1}>
        <div className="vf-scroll" ref={scroll}>
          <div className="vf-content iv">
            {scope.reason && <div className="fx-strip">{scope.reason}</div>}
            {problem != null && <Notice error={problem}/>}
            {busy && <p role="status">Waiting for acknowledgment…</p>}
            {records.error && <Notice error={records.error} retry={records.refetch}/>}
            {page.id === 'history' ? <History loading={records.isPending}/> :
              page.id === 'missing' ? <div role="alert">This link is invalid or belongs to another workspace. <button onClick={() => navigate(home)}>View history</button></div> :
              page.id === 'new' ? projects.error ? <Notice error={projects.error} retry={projects.refetch}/> :
                projects.data ? <Editor copy={draft}/> : <p role="status">Loading installed RTL…</p> :
                <Investigation key={page.id} page={page}/>}
          </div>
        </div>
      </main>
      <footer className="vf-footer"><span><Icon name="lock" size={15}/>{capability}</span>
        {!narrow && <span>{busy ? 'Request pending' : 'Local FIFO studies'} · Last checked {new Date(scope.checked_at*1000).toLocaleTimeString()}</span>}
        <button onClick={() => show('tools')}>Tools &amp; access</button></footer>
      {modal === 'menu' && <Overlay mode="menu" label="Explorer" dismiss={() => show(undefined)}>{nav}</Overlay>}
      {modal === 'tools' && <Overlay mode="tools" label="Tools and access" dismiss={() => show(undefined)}>
        <div className="vf-settings"><Facts rows={[
          ...Object.entries(scope.capabilities).map(([k,v]):[string,string] => [label(k),label(v)]),
          ['Workspace',scope.workspace_id],['Image',scope.release_id],['Paired until',new Date(scope.expires_at*1000).toLocaleString()],
        ]}/><p>{scope.reason ?? 'Verilator and cocotb · One simulation at a time. No AI service required.'}</p></div>
      </Overlay>}
      {modal === 'search' && <Overlay mode="search" label="Search investigations" dismiss={() => show(undefined)}>
        <History search loading={records.isPending} close={() => show(undefined)} />
      </Overlay>}
    </div>
  </Workspace.Provider>
}

function History({search,loading,close}: { search?: boolean;loading:boolean;close?:()=>void }) {
  const {records,open,busy} = useDesk()
  const [q,query] = useState('')
  const [filter,set] = useSaved('filter','all',x => ['all','draft','active','failed','passed','replay'].includes(x))
  const shown = records.filter(r => (filter === 'all' || (filter === 'draft' && r.execution_status === 'draft') ||
    (filter === 'active' && active(r.execution_status)) || (filter === 'failed' && r.verdict === 'design_mismatch') ||
    (filter === 'passed' && r.verdict === 'pass_within_scope') || (filter === 'replay' && r.source_attempt_id)) &&
    [r.id,r.project_id,r.source_attempt_id,identity(r),title(r),r.execution_status,r.verdict,variant(r.project_id)].join(' ').toLowerCase().includes(q.trim().toLowerCase()))
  return <div className="iv fx-stack fx-history">
    {!search && <div className="iv-row"><div><p className="iv-kicker">RTL / FIFO</p><h1>Recent investigations</h1></div>
      <button className="iv-primary" disabled={busy} onClick={() => open({id:'new'})}><Icon name="plus"/>New investigation</button></div>}
    <div className="iv-actions"><input aria-label="Search history" placeholder="Search attempt, variant or campaign" value={q}
      onChange={e => query(e.target.value)} onKeyDown={e => {
        if (e.key === 'Enter' && shown.length === 1 && !busy) open(locationFor(shown[0]))
      }}/>
      <select aria-label="Filter history" value={filter} onChange={e => set(e.target.value)}>
        {Object.entries({all:'All investigations',draft:'Drafts',active:'In progress',failed:'Mismatches',passed:'Passed',replay:'Replays'})
          .map(([k,v]) => <option key={k} value={k}>{v}</option>)}</select>
      {close && <button aria-label="Close search" onClick={close}><Icon name="close"/></button>}
    </div>
    {loading ? <p role="status">Loading history…</p> : !records.length ?
      <div className="fx-empty"><Icon name="fifo" size={38}/><h2>Start your first FIFO investigation</h2>
        <p>Review a directed example or build a test from reset. Save the draft before starting a simulation.</p></div> :
      !shown.length ? <p>No matches. <button onClick={() => {query('');set('all')}}>Clear filters</button></p> :
        <div className="fx-results">{shown.map(row => <button key={row.id} disabled={busy} onClick={() => open(locationFor(row))}>
          <Icon name={row.source_attempt_id ? 'compare' : 'fifo'}/><span><strong>{title(row)}</strong>
            <small>{row.attempts.length ? 'Attempt' : 'Campaign'} {short(identity(row))}</small></span>
          <time>{new Date(row.created_at).toLocaleString()}</time><Outcome row={row}/><Icon name="right"/></button>)}</div>}
  </div>
}
