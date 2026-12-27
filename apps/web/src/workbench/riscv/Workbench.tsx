import { useEffect, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Overlay, useMedia } from '../Controls'
import { Icon, Mark } from '../icons'
import { Facts } from '../views/shared'
import { PairedWorkbench } from '../execution/Workbench'
import type { Session } from '../execution/Workbench'
import { Notice, useSaved } from '../execution/common'
import { preference, remember, RequestError } from '../execution/api'
import { label, runnable, short, validID } from '../execution/model'
import { approve, cancel, detail, list, preview, profile } from './api'
import { cases, evidenceState, live, names, same, time, uint } from './model'
import type { Job, Preview } from './model'
import { Capacity, Plan, Tools } from './Program'
import { at, sections, selected, Study, verdict } from './Study'
import type { View } from './Study'
import './riscv.css'

export function RiscvWorkbench() {
  return <PairedWorkbench Profile={Desk} title="RISC-V studies"
    disconnected="Cached study data is stale. Reconnect to read the selected job before approving new work."/>
}
function address(workspace:string) {
  const valid = (v:View) => validID(v.id) && cases.includes(v.case) && sections.includes(v.panel) && uint(v.order)
  if (!location.hash) return preference('selection',at('history'),valid)
  const params = new URLSearchParams(location.hash.slice(1))
  const view = {...at('missing'),...Object.fromEntries(params),order:Number(params.get('order'))}
  return valid(view) && params.get('workspace') === workspace ? view : at('missing')
}
function History({jobs,go,newStudy,dismiss}:{jobs:Job[];go:(view:View)=>void;newStudy:()=>void;dismiss?:()=>void}) {
  const [term,set] = useState('')
  const [status,filter] = useState('all')
  const items = jobs.filter(j => (status === 'all' || j.status === status) &&
    [j.id,j.status,j.outcome,j.reason,...j.cases.flatMap(c => [c.campaign_id,c.attempt_id,c.summary?.failure_signature?.signature_hash,
      c.summary?.failure_signature?.failure_class,c.summary?.failure_signature?.requirement_id])].join(' ').toLowerCase().includes(term.toLowerCase().trim()))
  return <div className="iv fx-history fx-stack">
    <div className="iv-row"><div><p className="iv-kicker">RISC-V studies / History</p><h1>Investigations</h1></div>
      {!dismiss && <button className="iv-primary" onClick={newStudy}><Icon name="status"/>PicoRV32 · RV32I · Spike</button>}</div>
    <div className="iv-actions"><input type="search" aria-label="Search history" placeholder="Job, attempt or failure signature"
      value={term} onChange={e => set(e.target.value)} onKeyDown={e => {
        if (e.key === 'Enter' && items.length === 1) go(at(items[0].id))
      }}/>
      <select aria-label="Execution status" value={status} onChange={e => filter(e.target.value)}>
        <option value="all">All statuses</option>
        {[...new Set(jobs.map(j => j.status))].map(s => <option key={s} value={s}>{label(s)}</option>)}</select>
      {dismiss && <button aria-label="Close search" onClick={dismiss}><Icon name="close"/></button>}
    </div>
    {!jobs.length ? <div className="fx-empty"><Icon name="status" size={38}/><h2>No studies yet</h2>
      <p>Open the PicoRV32 profile to review the smoke program, register fault and both replays.</p></div> :
      !items.length ? <p>No matching studies. <button onClick={() => {set('');filter('all')}}>Clear filters</button></p> :
        <div className="fx-results">{items.map(j => <button key={j.id} onClick={() => go(at(j.id))}>
          <Icon name="status"/><span><strong>{short(j.id)}</strong><small>RV32I · Four cases</small></span>
          <time>{time(j.created_at)}</time><span>{label(j.status)}<small>{j.integrity === 'verified' ? 'Study '+j.outcome : evidenceState(j)}</small></span>
          <Icon name="right"/>
        </button>)}</div>}
  </div>
}
function Desk({api,scope,client}:Session) {
  const [view,set] = useState(() => address(scope.workspace_id))
  const [theme,setTheme] = useSaved('theme',window.matchMedia?.('(prefers-color-scheme:dark)').matches ? 'dark':'light',
    (value:string) => ['light','dark'].includes(value))
  const [modal,show] = useState<'menu'|'search'|'tools'|'cancel'>()
  const [review,bind] = useState<Preview>()
  const [problem,fail] = useState<Error>()
  const [busy,wait] = useState(false)
  const locked = useRef(false)
  const main = useRef<HTMLElement>(null)
  const scroll = useRef<HTMLDivElement>(null)
  const small = useMedia('(max-width:1199px)')
  const narrow = useMedia('(max-width:767px)')
  const {id} = view
  const reading = !['history','new','missing'].includes(id)
  const setup = useQuery({queryKey:['profile'],queryFn:({signal}) => profile(api,scope,signal),refetchInterval:15000})
  const source = setup.data?.source_workspace_id
  const library = useQuery({queryKey:['jobs',source],queryFn:({signal}) => list(api,source!,signal),enabled:!!source,
    refetchInterval:q => q.state.data?.items.some(live) ? 2500 : 30000})
  const record = useQuery({queryKey:['job',source,id],queryFn:({signal}) => detail(api,source!,id,signal),enabled:reading && !!source,
    refetchInterval:q => q.state.data && live(q.state.data) ? 1800:30000})
  const jobs = library.data?.items ?? []
  const settings = setup.data
  const job = reading ? record.data : undefined
  const readOnly = scope.capabilities.queue === 'disabled'
  const ready = runnable(scope) && settings?.ready && settings.capacity.available_mib >= settings.capacity.required_mib
  const active = job && live(job) ? job : jobs.find(j => live(j) && j.id !== job?.id)
  // The profile disallows a second job until the active one settles. The
  // detail poll is faster, so recheck admission as soon as it goes terminal.
  const [wasActive,track] = useState(false)
  const rechecking = wasActive && !active
  const activeId = active?.id
  useEffect(() => {
    if (activeId) {track(true);return}
    if (!wasActive) return
    let current = true
    void Promise.all([client.invalidateQueries({queryKey:['profile']}),client.invalidateQueries({queryKey:['jobs']})])
      .then(() => {if (current) track(false)})
    return () => {current = false}
  },[activeId,wasActive,client])
  const access = readOnly ? 'Read-only history' : active ? 'Job '+active.status :
    setup.error ? 'Check connection' : rechecking ? 'Checking tools' :
    ready ? 'Execution enabled' : settings ? 'Runs unavailable' : 'Checking tools'
  const stale = !!(library.error || setup.error || (reading && record.error))
  const blocked = busy || stale || !!problem
  const current = settings && library.data && library.data.revision === settings.revision
  const canReview = ready && !blocked && current && !active && !rechecking
  const valid = canReview && review && review.revision === settings?.revision && same(review.profile,settings.profile)
  function focusMain() {
    requestAnimationFrame(() => {main.current?.focus();if (scroll.current) scroll.current.scrollTop = 0})
  }
  function go(next:View,force = false) {
    if (locked.current && !force) return
    show(undefined);bind(undefined);set(next)
    remember('selection',next)
    history.replaceState(null,'','#'+new URLSearchParams({workspace:scope.workspace_id,id:next.id,
      case:next.case,panel:next.panel,order:String(next.order)}))
    if (next.id !== id || next.case !== view.case || modal || (view.panel !== next.panel && !document.activeElement?.matches('[role=tab]'))) focusMain()
  }
  const newStudy = () => go(at('new'))
  const home = () => go(at('history'))
  function saved(result:Job) {
    // New jobs open from a fresh detail read. A cache entry written before its
    // observer mounts could be collected immediately in this paired session.
    if (result.id === id) client.setQueryData(['job',source,id],result)
    go(at(result.id),true)
  }
  async function refresh() {
    const results = await Promise.all([setup.refetch(),...(source ? [library.refetch()]:[]),...(source && reading ? [record.refetch()]:[])])
    if (results.every(r => r.isSuccess)) fail(undefined)
  }
  async function change(work:()=>Promise<void>) {
    if (locked.current || blocked || readOnly || api.signal.aborted) return
    locked.current = true
    wait(true)
    try {await work()}
    catch (err) {
      if (!api.signal.aborted) {
        bind(undefined)
        fail(err instanceof RequestError ? err : new Error('The acknowledgment could not be verified. Check history before approving another job.'))
        focusMain()
      }
    } finally {
      if (!api.signal.aborted) {
        await Promise.all([client.invalidateQueries({queryKey:['jobs']}),client.invalidateQueries({queryKey:['profile']})])
        wait(false)
      }
      locked.current = false
    }
  }
  useEffect(() => {
    const key = (e:KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k' && !document.querySelector('dialog[open]')) {
        e.preventDefault();show('search')
      }
    }
    window.addEventListener('keydown',key)
    return () => window.removeEventListener('keydown',key)
  },[])
  const historyView = <History jobs={jobs} go={go} newStudy={newStudy}/>
  const nav = <nav className="vf-nav" aria-label="Explorer">
    <button aria-current={id === 'history' ? 'page':undefined} onClick={home}><Icon name="home"/>History</button>
    <button aria-current={id === 'new' ? 'page':undefined} onClick={newStudy}><Icon name="status"/>PicoRV32 profile</button>
    {job && <><hr/><p className="vf-label">Selected job</p>
      <button aria-current={view.panel === 'Overview' ? 'page':undefined} onClick={() => go(at(job.id))}><Icon name="layout"/>Overview</button>
      {job.cases.map((c,i) => <button key={c.case} disabled={job.integrity !== 'verified'}
        aria-current={view.case === c.case && view.panel !== 'Overview' ? 'page':undefined}
        onClick={() => go(selected(job,c))}><span>0{i+1}</span><span>{names[c.case]}<small>{c.summary ? verdict(c):label(c.status)}</small></span></button>)}</>}
    <hr/><p className="vf-label">Recent</p>
    {jobs.slice(0,8).map(j => <button key={j.id} aria-current={j.id === id ? 'page':undefined} onClick={() => go(at(j.id))}>
      <Icon name="evidence"/><span>{short(j.id)}<small>{label(j.status)}{!live(j) && ' · '+(j.integrity === 'verified' ? j.outcome : j.integrity)}</small></span></button>)}
    <button className="vf-account" onClick={() => show('tools')}><Icon name="workspace"/><span>Local workspace<small>{scope.display_name}</small></span></button>
  </nav>
  return <div className="vf-workbench vf-desk fx rv" data-theme={theme}>
    <a href="#main" className="vf-skip" onClick={e => {e.preventDefault();focusMain()}}>Skip to study</a>
    <header className="vf-bar">
      {small && <button aria-label="Explorer" onClick={() => show('menu')}><Icon name="menu"/></button>}
      <button className="vf-brand" aria-label="VerifForge history" onClick={home}><Mark/><span>VerifForge</span></button>
      <button className="vf-workspace-button" onClick={() => show('tools')}><span>{scope.display_name}</span><Icon name="down" size={14}/></button>
      <button className="vf-trigger" aria-label="Search studies" onClick={() => show('search')}><Icon name="search"/>
        {!narrow && <><span>Search job or signature</span><kbd>Ctrl K</kbd></>}</button>
      <div className="vf-badges"><span>Paired</span>{access}</div>
      <button aria-label={'Switch to '+(theme === 'dark'?'light':'dark')+' theme'} onClick={() => setTheme(theme === 'dark'?'light':'dark')}><Icon name="theme"/></button>
    </header>
    {!small && <aside className="vf-rail">{nav}</aside>}
    <main id="main" ref={main} className="vf-main" tabIndex={-1}>
      <div className="vf-scroll" ref={scroll}>
        <div className="vf-content iv fx-stack">
          <div className="iv-row rv-bar"><span role="status">{busy ? 'Waiting for acknowledgment…':'Local workspace · '+access}</span>
            <button className="iv-link" disabled={busy} onClick={() => void refresh()}>Refresh</button></div>
          {settings && !ready && !active && !rechecking && !setup.error && <div className="fx-strip">
            {settings.reason ?? scope.reason ?? (readOnly ? 'Select 2 in the Windows launcher to enable execution.' : 'Check tool availability in the Windows launcher.')}
            {id !== 'new' && <Capacity value={settings.capacity}/>}</div>}
          {stale && <div role="alert" className="fx-notice">Cached data is stale. Writes locked. Check the workspace, then refresh.</div>}
          {library.error && <Notice error={library.error} retry={library.refetch}/>}
          {setup.error && <Notice error={setup.error} retry={setup.refetch}/>}
          {problem && <div className="fx-notice" role="alert">{problem.message}
            <button disabled={busy} onClick={() => {home();void refresh()}}>Reload history</button></div>}
          {id === 'history' ? library.data ? historyView : !library.error && <p role="status">Reading studies…</p> :
            id === 'new' ? settings ? <>
              <div><p className="iv-kicker">RISC-V studies / {review ? 'Approval':'Study profile'}</p><h1>PicoRV32 · RV32I · Spike</h1></div>
              <Plan profile={review ?? settings}/>
              {active && <div>One study is active. <button onClick={() => go(at(active.id))}>Follow active job</button></div>}
              {!review ? <div className="iv-actions">
                <button className="iv-primary" disabled={!canReview} onClick={() => void change(async () => bind(await preview(api,scope,settings)))}>
                  Review four cases<Icon name="arrow"/></button>
                <button onClick={home}>Back to history</button></div> :
                <section className="fx-stack iv-card"><h2>Approve this study?</h2>
                  <p>One job runs all four cases. Declining submits nothing. Each new job builds its own control.</p>
                  <Facts rows={[['Application',review.app_release],['Release',review.release_id],['Preview SHA-256',review.preview_sha256]]}/>
                  {!busy && !valid && <p role="alert">This preview is stale. Decline it and refresh before reviewing again.</p>}
                  <div className="iv-actions">
                    <button className="iv-primary" disabled={!valid} onClick={() => void change(async () => saved(await approve(api,review)))}>Approve four cases</button>
                    <button disabled={busy} onClick={() => bind(undefined)}>Decline</button></div></section>}
            </> : !setup.error && <p role="status">Checking installed profile…</p> :
              !reading ? <p role="alert">This link does not match the workspace. <button onClick={home}>View history</button></p> :
                record.error ? <Notice error={record.error} retry={record.refetch}/> :
                  job ? <Study api={api} job={job} view={view} open={go} locked={blocked}
                    duplicate={readOnly ? undefined:newStudy} cancel={readOnly ? undefined:() => show('cancel')}/> :
                    <p role="status">Reading selected job…</p>}
        </div>
      </div>
    </main>
    <footer className="vf-footer">
      <span><Icon name="lock" size={15}/>{access}</span>
      {!narrow && <span>Last checked {new Date(scope.checked_at*1000).toLocaleTimeString()} · Paired until {time(scope.expires_at)}</span>}
      <button onClick={() => show('tools')}>Tools &amp; access</button>
    </footer>
    {modal === 'menu' && <Overlay mode="menu" label="Explorer" dismiss={() => show(undefined)}>{nav}</Overlay>}
    {modal === 'search' && <Overlay mode="search" label="Search studies" dismiss={() => show(undefined)}>
      <History jobs={jobs} go={go} newStudy={newStudy} dismiss={() => show(undefined)}/>
    </Overlay>}
    {modal === 'tools' && <Overlay mode="tools" label="Tools and access" dismiss={() => show(undefined)}>
      <div className="vf-settings iv fx-stack"><Facts rows={[
        ['Workspace',scope.workspace_id],['Release',scope.release_id],['Generation',scope.generation],
        ['Paired until',time(scope.expires_at)], ...Object.entries(scope.capabilities).map(([k,v]):[string,string] => [label(k),label(v)]),
      ]}/>{settings && <><Capacity value={settings.capacity}/><Tools study={settings.profile}/></>}
      <p>Use the Windows launcher to switch between history and execution. Closing this tab leaves active jobs running.</p></div>
    </Overlay>}
    {modal === 'cancel' && job && <Overlay mode="tools" label="Cancel this job?" dismiss={() => show(undefined)}>
      <div className="vf-settings iv fx-stack"><p>Stop the remaining work for {job.id}. The activity history will be retained.</p>
        <div className="iv-actions"><button onClick={() => show(undefined)}>Keep running</button>
          <button disabled={blocked || !live(job)} onClick={() => {
            show(undefined);void change(async () => saved(await cancel(api,job)))
          }}>Confirm cancellation</button></div></div>
    </Overlay>}
  </div>
}
