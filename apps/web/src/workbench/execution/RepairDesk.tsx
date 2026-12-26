import { useContext, useEffect, useRef, useState } from 'react'
import type { CSSProperties, ComponentType, Context } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Icon, Mark } from '../icons'
import { Overlay, Splitter, useMedia } from '../Controls'
import { Facts } from '../views/shared'
import type { Session } from '../execution/Workbench'
import { Notice, useSaved } from '../execution/common'
import { remember, RequestError } from '../execution/api'
import { active, label, runnable, short } from '../execution/model'

type RecordSummary = {
  id:string; project_id:string; execution_status:string; verdict:string|null; source_attempt_id:string|null; created_at:string
  jobs?:{job_id:string;execution_status:string;reason:string|null;report_ready:boolean}[]
}
type Route<P extends string> = {id:string; panel?:P; job?:string; attempt?:string; copy?:string}
type RepairProfile<R extends RecordSummary,P extends string> = {
  name:string; checks:string; heading:string; description:string; className?:string
  address:(scope:Session['scope'])=>Route<P>
  locationFor:(row:R)=>Route<P>
  jobPage:(row:R,id:string,report:boolean)=>Route<P>
  historyList:(api:Session['api'],signal:AbortSignal)=>Promise<R[]>
  title:(row:R)=>string; attempt:(row:R)=>string
  Investigation:ComponentType<{page:Route<P>}>
  Outcome:ComponentType<{c:R}>
  NewStudy:ComponentType<{copy?:string}>
  Workspace:Context<Session & {
    records:R[]; open:(page:Route<P>)=>void; busy:boolean; mutate:(operation:()=>Promise<void>)=>void
  }|null>
}

// Keep navigation, keyboard search and pending writes bound to the paired session.
// Each profile supplies its native parsers and investigation views.
export function createRepairDesk<Summary extends RecordSummary,Panel extends string>(profile:RepairProfile<Summary,Panel>) {
  type Page = Route<Panel>
  const {address,jobPage,locationFor,Workspace,historyList,title,attempt,Investigation,Outcome,NewStudy} = profile
  const home = {id:'history'}
  const pending = (r:Summary) => active(r.execution_status) || r.jobs?.some(j => j.execution_status === 'active')

  return function Desk(session:Session) {
    const {api,scope,client} = session
    const history = useQuery({queryKey:['records'],queryFn:({signal}) => historyList(api,signal),
      refetchInterval:q => q.state.data?.some(pending) ? 3000 : 15000})
    const [page,set] = useState(() => address(scope))
    const [modal,show] = useState<'tools'|'search'|'menu'>()
    const [theme,change] = useSaved('theme',window.matchMedia?.('(prefers-color-scheme:dark)').matches ? 'dark':'light',
      x => x === 'light' || x === 'dark')
    const [rail,resize] = useSaved('rail',224,x => Number.isInteger(x) && x >= 200 && x <= 300)
    const [busy,wait] = useState(false)
    const [error,fail] = useState<unknown>()
    const lock = useRef(false)
    const main = useRef<HTMLElement>(null)
    const scroll = useRef<HTMLDivElement>(null)
    const small = useMedia('(max-width:1199px)')
    const narrow = useMedia('(max-width:767px)')
    function open(next:Page,push=true) {
      set(next)
      fail(undefined)
      show(undefined)
      if (next.id !== 'missing') {
        remember('selection',next)
        const params = new URLSearchParams({workspace:scope.workspace_id,release:scope.release_id,campaign:next.id})
        if (next.attempt) params.set('attempt',next.attempt)
        if (next.copy) params.set('copy',next.copy)
        if (next.job) params.set('job',next.job)
        if (next.panel) params.set('view',next.panel)
        if (push) window.history.pushState(null,'','#'+params)
      }
      if (next.id !== page.id || next.job !== page.job || next.attempt !== page.attempt || ['Correction','Report','Checks'].includes(next.panel ?? '')) {
        requestAnimationFrame(() => {main.current?.focus(); if (scroll.current) scroll.current.scrollTop = 0})
      }
    }
    function mutate(operation:()=>Promise<void>) {
      if (lock.current) return
      lock.current = true
      wait(true)
      fail(undefined)
      void operation().catch(e => {
        if (!api.signal.aborted) fail(e instanceof RequestError ? e : new Error('Acknowledgment could not be verified. Check History before retrying. The same request keeps its original key.'))
      }).finally(() => {
        lock.current = false
        if (api.signal.aborted) return
        wait(false)
        void client.invalidateQueries()
      })
    }
    useEffect(() => {
      const back = () => open(address(scope),false)
      const key = (e:KeyboardEvent) => {
        if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k' && !document.querySelector('dialog[open]')) {
          e.preventDefault()
          show('search')
        }
      }
      window.addEventListener('popstate',back)
      window.addEventListener('keydown',key)
      return () => {window.removeEventListener('popstate',back);window.removeEventListener('keydown',key)}
    },[scope,page])
    const records = history.data ?? []
    const nav = <nav className="vf-nav" aria-label="Explorer">
      <button onClick={() => open(home)} aria-current={page.id === home.id ? 'page':undefined}><Icon name="home"/>History</button>
      <button onClick={() => show('search')}><Icon name="search"/>Search</button>
      <hr/><p className="vf-label">Projects</p><div className="vf-folder"><Icon name="folder"/>RTL</div>
      <button onClick={() => open({id:'new'})} className="vf-child" aria-current={page.id === 'new' ? 'page':undefined}>
        <Icon name="plus"/>New investigation</button>
      <hr/><p className="vf-label">Recent</p>
      {records.slice(0,10).map(row => <button key={row.id} onClick={() => open(locationFor(row))}
        aria-current={page.id === row.id ? 'page':undefined}>
        <Icon name={row.source_attempt_id ? 'compare':'fifo'}/><span>{title(row)}
          <small>{(attempt(row) ?? row.id).slice(0,8)} · {label(row.execution_status)}</small></span></button>)}
      <button className="vf-account" onClick={() => show('tools')}><Icon name="workspace"/><span>Local workspace<small>{scope.display_name}</small></span></button>
    </nav>
    const mode = runnable(scope) ? 'Execution enabled' : scope.capabilities.queue === 'disabled' ? 'Read-only history':'Compute unavailable'
    const verified = new Date(scope.checked_at*1000).toLocaleTimeString()
    return <Workspace.Provider value={{...session,records,open,busy,mutate}}>
      <div className={'vf-workbench vf-desk fx ar '+(profile.className ?? '')} data-theme={theme} style={{'--rail':rail+'px'} as CSSProperties}>
        <a href="#main" className="vf-skip" onClick={e => {e.preventDefault();main.current?.focus()}}>Skip to investigation</a>
        <header className="vf-bar">
          {small && <button aria-label="Explorer" onClick={() => show('menu')}><Icon name="menu"/></button>}
          <button className="vf-brand" onClick={() => open(home)} aria-label="VerifForge history"><Mark/><span>VerifForge</span></button>
          <button className="vf-workspace-button" onClick={() => show('tools')}><span>{scope.display_name}</span><Icon name="down" size={14}/></button>
          <button className="vf-trigger" aria-label="Search investigations" onClick={() => show('search')}><Icon name="search"/>
            {!narrow && <><span>Search investigations, repairs</span><kbd>Ctrl K</kbd></>}</button>
          <div className="vf-badges"><span>Paired</span>{mode}</div>
          <button aria-label={'Switch to '+(theme === 'dark' ? 'light':'dark')+' theme'} onClick={() => change(theme === 'dark' ? 'light':'dark')}><Icon name="theme"/></button>
        </header>
        {!small && <aside className="vf-rail">{nav}<Splitter value={rail} min={200} max={300} resize={resize}/></aside>}
        <main id="main" ref={main} className="vf-main" tabIndex={-1}>
          <div className="vf-scroll" ref={scroll}><div className="vf-content iv">
            {!runnable(scope) && <div className="fx-strip">{mode} · {scope.reason ?? 'Choose Enable execution in the Windows launcher to start work.'}</div>}
            {error != null && <Notice error={error}/>}
            {busy && <p role="status">Waiting for acknowledgment…</p>}
            {history.error && <Notice error={history.error} retry={history.refetch}/>}
            {page.id === 'history' ? <History loading={history.isPending}/> : page.id === 'new' ? <NewStudy key={page.copy} copy={page.copy}/> :
              page.id === 'missing' ? <p role="alert">This link belongs to another workspace or release. <button onClick={() => open(home)}>View history</button></p> :
                <Investigation key={page.id} page={page}/>}
          </div></div>
        </main>
        <footer className="vf-footer"><span><Icon name="lock" size={15}/>{mode}</span>
          {!narrow && <span>{profile.name} · Last verified {verified}</span>}
          <button onClick={() => show('tools')}>Tools &amp; access</button></footer>
        {modal === 'menu' && <Overlay mode="menu" label="Explorer" dismiss={() => show(undefined)}>{nav}</Overlay>}
        {modal === 'tools' && <Overlay mode="tools" label="Tools and access" dismiss={() => show(undefined)}>
          <div className="vf-settings"><Facts rows={[
            ['Mode',mode],['Paired until',new Date(scope.expires_at*1000).toLocaleString()],['Last verified',verified],
            ...Object.entries(scope.capabilities).map(([k,v]):[string,string] => [label(k),label(v)]),
            ['Workspace',scope.workspace_id],['Installed image',scope.release_id],
          ]}/><p>One Verilator simulation at a time with cocotb. No model service required.</p>
            <p>Closing the tab leaves work running. Use Stop in the Windows launcher when finished, or Cancel and stop to interrupt active work.</p>
            <button onClick={() => {resize(224);remember('inspector',320);show(undefined)}}>Reset pane widths</button>
          </div>
        </Overlay>}
        {modal === 'search' && <Overlay mode="search" label="Search investigations" dismiss={() => show(undefined)}>
          <History loading={history.isPending} close={() => show(undefined)}/>
        </Overlay>}
      </div>
    </Workspace.Provider>
  }

  function History({loading,close}:{loading:boolean;close?:()=>void}) {
    const {records,open} = useContext(Workspace)!
    const [q,query] = useState('')
    const filters = {all:'All investigations',draft:'Drafts',live:'In progress',mismatch:'Mismatches',pass:'Passed',repair:'Repairs',replay:'Replays'}
    const [filter,set] = useSaved('filter','all',x => Object.hasOwn(filters,x))
    const rows = records.filter(r => (filter === 'all' || filter === 'draft' && r.execution_status === 'draft' ||
      filter === 'live' && pending(r) || filter === 'mismatch' && r.verdict === 'design_mismatch' ||
      filter === 'pass' && r.verdict === 'pass_within_scope' || filter === 'replay' && r.source_attempt_id ||
      filter === 'repair' && r.jobs?.length) && [title(r),r.id,attempt(r),r.source_attempt_id,r.project_id,r.execution_status,r.verdict,
        ...r.jobs?.map(j => j.job_id+' '+j.reason) ?? []].join(' ').toLowerCase().includes(q.trim().toLowerCase()))
    return <div className="iv fx-stack fx-history">
      {!close && <div className="iv-row"><div><p className="iv-kicker">RTL / {profile.name}</p><h1>Recent investigations</h1></div>
        <button className="iv-primary" onClick={() => open({id:'new'})}><Icon name="plus"/>New investigation</button></div>}
      <div className="iv-actions">
        <input aria-label="Search history" placeholder="Search attempt, repair or configuration" value={q} onChange={e => query(e.target.value)}
          onKeyDown={e => {if (e.key === 'Enter' && rows.length === 1) open(locationFor(rows[0]))}}/>
        <select value={filter} onChange={e => set(e.target.value)} aria-label="Filter history">
          {Object.entries(filters).map(([key,name]) => <option key={key} value={key}>{name}</option>)}</select>
        {close && <button aria-label="Close search" onClick={close}><Icon name="close"/></button>}
      </div>
      {loading ? <p role="status">Loading history…</p> : !records.length ? <div className="fx-empty">
        <Icon name="fifo" size={40}/><h2>{profile.heading}</h2>
        <p>{profile.description}</p></div> :
        !rows.length ? <p>No matches. <button onClick={() => {set('all');query('')}}>Clear filters</button></p> :
        rows.map(r => <div key={r.id}>
          <div className="fx-results"><button onClick={() => open(locationFor(r))}>
            <Icon name={r.source_attempt_id ? 'compare':'fifo'}/><span><strong>{title(r)}</strong>
              <small>{attempt(r) ? 'Attempt':'Campaign'} {short(attempt(r) ?? r.id)}</small></span>
            <time>{new Date(r.created_at).toLocaleString()}</time><Outcome c={r}/><Icon name="right"/></button></div>
          {r.jobs?.map(j => <div className="iv-row ar-related" key={j.job_id}>
            <button className="iv-link" onClick={() => open(jobPage(r,j.job_id,j.report_ready))}>
              <Icon name="evidence"/>{j.report_ready ? 'Report':profile.checks} · {short(j.job_id)}</button>
            <span>{label(j.reason ?? j.execution_status)}</span></div>)}
        </div>)}
    </div>
  }
}
