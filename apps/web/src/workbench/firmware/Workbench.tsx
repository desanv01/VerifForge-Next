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
import { approve, cancel, detail, evidence, list, preview, profile, recordDecision } from './api'
import { cases, codes, evidenceState, live, names, parentOf, reproduced, same, time, title, uint, verdict } from './model'
import type { Decision, Job, Library, Preview } from './model'
import { Approval, Capacity, Plan, Tools } from './Program'
import { at, sections, selected, Investigation } from './Study'
import type { View } from './Study'
import './firmware.css'

export function FirmwareWorkbench() {
  return <PairedWorkbench Profile={Desk} retainOnDisconnect title="Firmware MMIO studies"
    disconnected="Cached study data is stale. Reconnect to read the selected job before approving new work."/>
}
function address(workspace:string) {
  const valid = (v:View) => validID(v.id) && v.id !== 'missing' && (v.case === 'auto' || cases.includes(v.case)) &&
    sections.includes(v.panel) && uint(v.index) && v.index < 9 && typeof v.version === 'string' && (!v.version || validID(v.version))
  if (!location.hash) return preference('selection',at('history'),valid)
  const params = new URLSearchParams(location.hash.slice(1))
  if ([...params.keys()].some(k => !['workspace','id','case','index','version','panel'].includes(k) || params.getAll(k).length !== 1)) return at('missing')
  const view = {...at('missing'),...Object.fromEntries(params),index:Number(params.get('index') ?? 2)}
  return valid(view) && params.get('workspace') === workspace ? view : at('missing')
}
function History({first,api,source,refresh,go,newStudy,dismiss}:{
  first:Library;api:Session['api'];source:string;refresh:()=>void;go:(view:View)=>void;newStudy:()=>void;dismiss?:()=>void
}) {
  const [term,set] = useState('')
  const [status,filter] = useState('all')
  const [cursors,page] = useState<number[]>([])
  const before = cursors.at(-1)
  const older = useQuery({queryKey:['jobs',source,'before',before],enabled:!!before,
    queryFn:({signal}) => list(api,source,signal,before)})
  const changed = !!before && !!older.data && older.data.revision !== first.revision
  useEffect(() => {
    if (changed) {page([]);refresh()}
  },[changed,refresh])
  const current = before && !changed ? older.data:first
  const jobs = current?.items ?? []
  const next = current?.next_before
  const start = before ? first.revision-before+2:1
  const items = jobs.filter(j => (status === 'all' || j.status === status) &&
    [j.id,j.status,j.outcome,j.reason,j.operation,j.version_id,j.parent?.job_id,j.reviews.at(-1)?.decision,...j.cases.flatMap(c => [c.campaign_id,c.attempt_id,c.summary?.failure_signature?.signature_hash,
      c.summary?.failure_signature?.failure_class,c.summary?.failure_signature?.requirement_id])].join(' ').toLowerCase().includes(term.toLowerCase().trim()))
  return <div className="iv fx-history fx-stack">
    <div className="iv-row"><div><p className="iv-kicker">Firmware MMIO studies / History</p><h1>Investigations</h1></div>
      {!dismiss && <button className="iv-primary" onClick={newStudy}><Icon name="status"/>PicoRV32 · RV32I · STATUS offset</button>}</div>
    <div className="iv-actions"><input type="search" aria-label="Search history" placeholder="Job, attempt or failure signature"
      value={term} onChange={e => set(e.target.value)} onKeyDown={e => {
        if (e.key === 'Enter' && items.length === 1) go(at(items[0].id))
      }}/>
      <select aria-label="Execution status" value={status} onChange={e => filter(e.target.value)}>
        <option value="all">All statuses</option>
        {[...new Set([...jobs.map(j => j.status),...(status === 'all' ? []:[status])])].map(s => <option key={s} value={s}>{label(s)}</option>)}</select>
      {dismiss && <button aria-label="Close search" onClick={dismiss}><Icon name="close"/></button>}
    </div>
    {(before || next) && <div className="iv-row">
      <small role="status">{current ? start+'–'+(start+jobs.length-1)+' of '+first.revision+' · Filters apply to this page':'Reading history…'}</small>
      <div className="iv-actions">
        <button disabled={!before} onClick={() => page(cursors.slice(0,-1))}>Newer studies</button>
        <button disabled={!next || !!older.error} onClick={() => next && page([...cursors,next])}>Older studies</button>
      </div>
    </div>}
    {before && older.error && <Notice error={older.error} retry={older.refetch}/>}
    {!current ? null : !jobs.length ? <div className="fx-empty"><Icon name="status" size={38}/><h2>No studies yet</h2>
      <p>Open the PicoRV32 profile to review the boot code, native register map and STATUS address before starting a run.</p></div> :
      !items.length ? <p>No matching studies. <button onClick={() => {set('');filter('all')}}>Clear filters</button></p> :
        <div className="fx-results">{items.map(j => <button key={j.id} onClick={() => go(at(j.id))}>
          <Icon name="status"/><span><strong>{short(j.id)}</strong><small>{title(j)}</small></span>
          <time>{time(j.created_at)}</time><span>{label(j.status)}<small>{j.integrity === 'verified' ? label(j.outcome) : evidenceState(j)}</small></span>
          <Icon name="right"/>
        </button>)}</div>}
  </div>
}
function Desk({api,scope,client,reconnect}:Session) {
  const [view,set] = useState(() => address(scope.workspace_id))
  const [theme,setTheme] = useSaved('theme',window.matchMedia?.('(prefers-color-scheme:dark)').matches ? 'dark':'light',
    (value:string) => ['light','dark'].includes(value))
  const [modal,show] = useState<'menu'|'search'|'tools'|'cancel'>()
  const [decision,confirm] = useState<{value:Decision;job:Job}>()
  const [review,bind] = useState<Preview>()
  const [problem,fail] = useState<Error>()
  const [busy,wait] = useState(false)
  const locked = useRef(false)
  const reviewTrigger = useRef<HTMLButtonElement | null>(null)
  const returnFocus = useRef(false)
  const main = useRef<HTMLElement>(null)
  const scroll = useRef<HTMLDivElement>(null)
  const small = useMedia('(max-width:1199px)')
  const narrow = useMedia('(max-width:767px)')
  const {id} = view
  const reading = !['history','new','missing'].includes(id)
  const setup = useQuery({queryKey:['profile'],queryFn:({signal}) => profile(api,scope,signal),refetchInterval:reconnect ? false:15000})
  const source = setup.data?.source_workspace_id
  const library = useQuery({queryKey:['jobs',source],queryFn:({signal}) => list(api,source!,signal),enabled:!!source,
    refetchInterval:reconnect ? false:q => q.state.data?.items.some(live) ? false:30000})
  const record = useQuery({queryKey:['job',source,id],queryFn:({signal}) => detail(api,source!,id,signal),enabled:reading && !!source,
    refetchInterval:reconnect ? false:q => q.state.data && live(q.state.data) ? 1800:30000})
  // Refresh a single active job even when looking at another page. Revalidating the entire
  // first page on every heartbeat repeatedly opens multiple immutable evidence sets.
  const running = library.data?.items.find(live)
  const following = useQuery({queryKey:['job',source,running?.id],enabled:!!running && running.id !== id,
    queryFn:({signal}) => detail(api,source!,running!.id,signal),
    refetchInterval:reconnect ? false:q => !q.state.data || live(q.state.data) ? 2500:false})
  const latest = running?.id === id ? record.data:following.data
  const jobs = (library.data?.items ?? []).map(j => latest?.id === j.id && latest.revision >= j.revision ? latest:j)
  const settings = setup.data
  const job = reading ? record.data : undefined
  const readOnly = scope.capabilities.queue === 'disabled'
  const ready = runnable(scope) && settings?.ready && settings.capacity.available_mib >= settings.capacity.required_mib
  const active = job && live(job) ? job : jobs.find(j => live(j) && j.id !== job?.id)
  useEffect(() => {
    if (settings && library.data && settings.revision > library.data.revision && !reconnect) {
      void client.invalidateQueries({queryKey:['jobs',source],exact:true})
    }
  },[settings?.revision,library.data?.revision,reconnect,client,source])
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
  const access = reconnect ? 'Stale · writes locked' : readOnly ? 'Read-only history' : active ? 'Job '+active.status :
    setup.error ? 'Check connection' : rechecking ? 'Checking tools' :
    ready ? 'Execution enabled' : settings ? 'Runs unavailable' : 'Checking tools'
  const stale = !!(reconnect || library.error || setup.error || (reading && record.error) || (running && following.error))
  const blocked = busy || stale || !!problem
  const current = settings && library.data && library.data.revision === settings.revision

  const wrongVersion = !!job && ((!!view.version && job.version_id !== view.version && job.integrity !== 'damaged') ||
    (view.case !== 'auto' && !job.cases.some(c => c.case === view.case)))
  const verified = job?.integrity === 'verified' && !wrongVersion
  const parentId = verified ? job?.parent?.job_id:undefined
  const recentParent = jobs.find(j => j.id === parentId)
  const prior = useQuery({queryKey:['job',source,parentId],enabled:!!parentId && !recentParent,
    queryFn:({signal}) => detail(api,source!,parentId!,signal)})
  const original = recentParent ?? (!prior.error ? prior.data:undefined)
  const linked = original && reproduced(original) && same(job?.parent,parentOf(original)) && original.release_id === job?.release_id ? original:undefined
  const report = useQuery({queryKey:['report',id,job?.version_id],enabled:verified,
    queryFn:({signal}) => evidence(api,job!,signal)})
  const parent = useQuery({queryKey:['report',linked?.id,linked?.version_id],enabled:verified && !!linked,
    queryFn:({signal}) => evidence(api,linked!,signal)})
  const consistent = !job?.parent || (!!linked && !!parent.data && !!report.data && same(report.data,parent.data) && !parent.error)
  const trusted = verified && !report.error && !!report.data && consistent
  const remaining = scope.expires_at-Math.floor(Date.now()/1000)
  const insufficientTime = remaining <= (id === 'new' ? 480:1020)
  const canReview = ready && !blocked && current && !active && !rechecking && !insufficientTime &&
    (id === 'new' || (job && trusted && reproduced(job) && settings.release_id === job.release_id && same(settings.profile,report.data)))
  const valid = canReview && review && review.revision === settings?.revision && same(review.profile,settings.profile) &&
    review.app_release === settings.app_release && (review.parent ? job && same(review.parent,parentOf(job)):id === 'new')
  const startReview = (trigger:HTMLButtonElement) => {
    reviewTrigger.current = trigger
    if (canReview && settings) void change(async () => bind(await preview(api,scope,settings,job)))
  }
  function decline() {
    returnFocus.current = true
    bind(undefined)
  }
  // Some browsers blur a button as soon as the asynchronous preview disables it.
  useEffect(() => {
    if (!returnFocus.current || busy || review) return
    returnFocus.current = false
    if (reviewTrigger.current?.isConnected && !reviewTrigger.current.disabled) reviewTrigger.current.focus()
    else main.current?.focus()
  },[busy,review])
  // Pin a selection to its first sealed version, including a job opened while it was still running.
  useEffect(() => {
    if (!job?.version_id || view.version || !verified) return
    const pinned = {...view,case:view.case === 'auto' ? job.cases[1].case:view.case,version:job.version_id}
    remember('selection',pinned)
    set(pinned)
    history.replaceState(null,'','#'+new URLSearchParams({workspace:scope.workspace_id,id,case:pinned.case,
      panel:view.panel,index:String(view.index),version:job.version_id}))
  },[view,id,job,verified,scope.workspace_id])
  useEffect(() => {
    if (stale) {bind(undefined);confirm(undefined);show(undefined)}
  },[stale])
  function focusMain() {
    requestAnimationFrame(() => {main.current?.focus();if (scroll.current) scroll.current.scrollTop = 0})
  }
  function go(next:View,force = false) {
    if (locked.current && !force) return
    show(undefined);bind(undefined);confirm(undefined)
    if (next.id === job?.id && job.version_id) next = {...next,case:next.case === 'auto' ? job.cases[1].case:next.case,version:job.version_id}
    set(next)
    remember('selection',next)
    history.replaceState(null,'','#'+new URLSearchParams({workspace:scope.workspace_id,id:next.id,
      case:next.case,panel:next.panel,index:String(next.index),version:next.version}))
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
    const results = await Promise.all([setup.refetch(),...(source ? [library.refetch()]:[]),...(source && reading ? [record.refetch()]:[]),
      ...(parentId && !recentParent ? [prior.refetch()]:[]),...(running && running.id !== id ? [following.refetch()]:[])])
    await client.invalidateQueries({queryKey:['jobs',source,'before']})
    if (results.every(r => r.isSuccess)) fail(undefined)
  }
  async function change(work:()=>Promise<void>) {
    if (locked.current || blocked || readOnly || api.signal.aborted) return
    locked.current = true
    wait(true)
    try {await work()}
    catch (err) {
      if (!api.signal.aborted) {
        bind(undefined);confirm(undefined)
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
  const historyView = (dismiss?:()=>void) => library.data && source ?
    <History key={library.data.revision} api={api} source={source} first={{...library.data,items:jobs}} refresh={library.refetch}
      go={go} newStudy={newStudy} dismiss={dismiss}/> : <p role="status">Reading studies…</p>
  const nav = <nav className="vf-nav" aria-label="Explorer">
    <button aria-current={id === 'history' ? 'page':undefined} onClick={home}><Icon name="home"/>History</button>
    <button aria-current={id === 'new' ? 'page':undefined} onClick={newStudy}><Icon name="status"/>PicoRV32 profile</button>
    {job && !wrongVersion && <><hr/><p className="vf-label">Selected job</p>
      <button aria-current={view.panel === 'Overview' ? 'page':undefined} onClick={() => go(at(job.id))}><Icon name="layout"/>Overview</button>
      {job.cases.map(c => <button key={c.case} disabled={job.integrity !== 'verified'}
        aria-current={view.case === c.case && view.panel !== 'Overview' ? 'page':undefined}
        onClick={() => go(selected(job,c))}><span>{codes[c.case]}</span><span>{names[c.case]}<small>{c.summary ? verdict(c):label(c.status)}</small></span></button>)}</>}
    <hr/><p className="vf-label">Recent</p>
    {jobs.slice(0,8).map(j => <button key={j.id} aria-current={j.id === id ? 'page':undefined} onClick={() => go(at(j.id))}>
      <Icon name="evidence"/><span>{short(j.id)}<small>{label(j.status)}{!live(j) && ' · '+(j.integrity === 'verified' ? j.outcome : j.integrity)}</small></span></button>)}
    <button className="vf-account" onClick={() => show('tools')}><Icon name="workspace"/><span>Local workspace<small>{scope.display_name}</small></span></button>
  </nav>
  return <div className="vf-workbench vf-desk fx fw" data-theme={theme}>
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
          <div className="iv-row fw-bar"><span role="status">{busy ? 'Waiting for acknowledgment…':'Local workspace · '+access}</span>
            <button className="iv-link" disabled={busy} onClick={reconnect ?? (() => void refresh())}>{reconnect ? 'Reconnect':'Refresh'}</button></div>
          {settings && !ready && !active && !rechecking && !setup.error && <div className="fx-strip">
            {settings.reason ?? scope.reason ?? (readOnly ? 'Select 2 in the Windows launcher to enable execution.' : 'Check tool availability in the Windows launcher.')}
            {id !== 'new' && <Capacity value={settings.capacity}/>}</div>}
          {stale && <div role="alert" className="fx-notice">Cached data is stale. Writes locked. Last verified session {time(scope.checked_at)}. Reconnect and check history before retrying.</div>}
          {ready && !active && insufficientTime && (id === 'new' || job && reproduced(job)) &&
            <p className="fx-strip">Reopen the workspace to allow enough session time for this job and settlement.</p>}
          {ready && job && reproduced(job) && settings.release_id !== job.release_id &&
            <p className="fx-strip">This reproduction used a different producer release. Open a compatible installation to validate this version.</p>}
          {library.error && <Notice error={library.error} retry={library.refetch}/>}
          {setup.error && <Notice error={setup.error} retry={setup.refetch}/>}
          {problem && <div className="fx-notice" role="alert">{problem.message}
            <button disabled={busy} onClick={() => {home();if (reconnect) reconnect();else void refresh()}}>Reload history</button></div>}
          {id === 'history' ? (!library.error || library.data) && historyView() :

            id === 'new' ? settings ? <>
              <div className="iv-row"><div><p className="iv-kicker">Firmware MMIO studies / Profile</p><h1>PicoRV32 · RV32I · STATUS offset</h1></div>
                <button className="iv-primary" disabled={!canReview} onClick={e => startReview(e.currentTarget)}>Review reproduction<Icon name="arrow"/></button></div>
              {active && <p>One study is active. <button onClick={() => go(at(active.id))}>Follow active job</button></p>}
              <Plan profile={settings}/>
            </> : !setup.error && <p role="status">Checking installed profile…</p> :
            !reading || wrongVersion ? <p role="alert">This link does not match the workspace, case or version. <button onClick={home}>View history</button></p> :
            job ? <>
              {record.error && <Notice error={record.error} retry={record.refetch}/>}
              {verified && report.error && <Notice error={report.error} retry={report.refetch}/>}
              {verified && job.parent && !consistent &&
                (!recentParent && prior.error ? <Notice error={prior.error} retry={prior.refetch}/> :
                  parent.error ? <Notice error={parent.error} retry={parent.refetch}/> :
                  (original && !linked) || (report.data && parent.data) ? <p className="fx-notice" role="alert">The sealed parent could not be matched. Refresh both records before reviewing.</p> :
                    <p role="status">Checking the original report…</p>)}
              {verified && !report.error && !report.data && <p role="status">Checking report and manifest…</p>}
              <Investigation api={api} job={job} jobs={jobs} study={verified && !report.error ? report.data:undefined}
                original={consistent ? linked:undefined} view={view} open={go} locked={blocked || !trusted}
                correct={startReview} canReview={!!canReview} readOnly={readOnly} decide={value => confirm({value,job})}
                cancel={!readOnly && live(job) ? <button disabled={blocked || job.status === 'cancelling'} onClick={() => show('cancel')}>Cancel job</button>:null}/>
            </> : record.error ? <Notice error={record.error} retry={record.refetch}/> : <p role="status">Reading selected job…</p>}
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
      {historyView(() => show(undefined))}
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

    {review && <Overlay mode="fw-review" label={review.parent ? 'Review correction':'Review reproduction'} dismiss={decline}>
      <div className="iv fx-stack vf-settings">
        <Approval value={review}/>
        {!busy && !valid && <p role="alert">This preview is stale. Decline it and refresh before reviewing again.</p>}
        <div className="iv-actions"><button disabled={busy} onClick={decline}>Decline</button>
          <button className="iv-primary" disabled={!valid} onClick={() => void change(async () => saved(await approve(api,review)))}>
            {review.parent ? 'Approve validation':'Approve reproduction'}</button></div>
      </div>
    </Overlay>}
    {decision && job && <Overlay mode="tools" label="Record human review?" dismiss={() => confirm(undefined)}>
      <div className="vf-settings iv fx-stack">
        <p>This appends a decision to the history for this version. The report and project files stay unchanged.</p>
        <Facts rows={[[ 'Decision',label(decision.value)],['Job',job.id],['Version',decision.job.version_id]]}/>
        {job.revision !== decision.job.revision && <p role="alert">The review history changed. Reopen this decision.</p>}
        <div className="iv-actions"><button onClick={() => confirm(undefined)}>Go back</button>
          <button className="iv-primary" disabled={blocked || !trusted || job.revision !== decision.job.revision || job.version_id !== decision.job.version_id}
            onClick={() => void change(async () => {
              const result = await recordDecision(api,decision.job,decision.value)
              client.setQueryData(['job',source,id],result)
              confirm(undefined)
            })}>Record {decision.value}</button></div>
      </div>
    </Overlay>}
  </div>
}
