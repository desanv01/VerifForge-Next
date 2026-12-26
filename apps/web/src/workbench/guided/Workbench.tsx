import { createContext, useContext, useEffect, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Icon, Mark } from '../icons'
import { Overlay, useMedia } from '../Controls'
import { Facts } from '../views/shared'
import { PairedWorkbench } from '../execution/Workbench'
import type { Session } from '../execution/Workbench'
import { Investigation as Attempt } from '../execution/Investigation'
import { Notice, panels, useSaved, Workspace } from '../execution/common'
import type { Page } from '../execution/common'
import { active, label, runnable, short, validID } from '../execution/model'
import { preference, remember, RequestError } from '../execution/api'
import { change, create, historyList } from './api'
import { NewStudy } from './Context'
import { Study } from './Study'
import { providerState } from './Usage'
import { pending, projectName, time } from './model'
import type { Draft, Edit, Investigation, Library } from './model'
import './guided.css'

type Memory = {edit?:Edit;draft?:Draft}
const Drafts = createContext<{memory:Memory;set:(m:Memory)=>void} | null>(null)

export function GuidedWorkbench() {
  // Keep only unsent text and row edits in memory across a pairing interruption.
  // This deliberately outlives the query client. Previews and approvals do not.
  const [memory,set] = useState<Memory>({})
  const dirty = !!(memory.draft || memory.edit)
  useEffect(() => {
    if (!dirty) return
    const warn = (e:BeforeUnloadEvent) => {e.preventDefault();e.returnValue = true}
    window.addEventListener('beforeunload',warn)
    return () => window.removeEventListener('beforeunload',warn)
  },[dirty])
  return <Drafts.Provider value={{memory,set}}>
    <PairedWorkbench Profile={Desk} title="Guided FIFO studies" disconnected={'Cached results are stale. Reconnect to reload saved operations.'+
      (dirty ? ' Unsent edits are held in this tab only. Closing or reloading will discard them.':'')}/>
  </Drafts.Provider>
}

function address(workspace:string) {
  if (!location.hash) return preference<string>('investigation','history',validID)
  const params = new URLSearchParams(location.hash.slice(1))
  const id = params.get('investigation')
  return validID(id) && params.get('workspace') === workspace ? id : 'missing'
}
function state(s:Investigation) {
  const last = s.calls.find(x => x.round === 2) ?? s.calls[0]
  const run = s.runs.find(r => r.kind === 'replay') ?? s.runs[0]
  if (last && (pending(last) || last.round === 2 || !s.proposals.length)) return 'Request '+last.round+' · '+label(last.state)
  return run ? label(run.kind)+' · '+label(run.execution_status) : s.proposals.length ? 'Plan ready' : 'Saved question'
}
function History({items,open,canCreate}:{items:Investigation[];open:(id:string)=>void;canCreate:boolean}) {
  const [term,set] = useState('')
  const filtered = items.filter(s => [s.id,s.question,projectName(s.project_id),state(s),...s.runs.map(r => r.attempt_id),
    ...s.calls.map(c => c.id)].join(' ').toLowerCase().includes(term.toLowerCase().trim()))
  return <div className="iv fx-history fx-stack">
    <div className="iv-row"><div><p className="iv-kicker">Guided FIFO / History</p><h1>Investigations</h1></div>
      {canCreate && <button className="iv-primary" onClick={() => open('new')}><Icon name="plus"/>New investigation</button>}</div>
    <div className="iv-actions"><input type="search" aria-label="Search history" placeholder="Question, request or attempt ID"
      value={term} onChange={e => set(e.target.value)} onKeyDown={e => {
        if (e.key === 'Enter' && filtered.length === 1) open(filtered[0].id)
      }}/></div>
    {!items.length ? <div className="fx-empty"><Icon name="fifo" size={38}/><h2>No investigations yet</h2>
      <p>{canCreate ? 'Start with a reviewed question. You can use manual cycles without a provider key.' :
        'Choose Enable execution in the Windows launcher to create an investigation.'}</p></div> :
      !filtered.length ? <p>No matching investigations. <button onClick={() => set('')}>Clear search</button></p> :
        <div className="fx-results">{filtered.map(s => <button key={s.id} onClick={() => open(s.id)}>
          <Icon name="fifo"/><span><strong>{projectName(s.project_id)}</strong><small>{s.question}</small><small>{short(s.id)}</small></span>
          <time>{time(s.created_at)}</time><span className="iv-actions">{state(s)}</span><Icon name="right"/>
        </button>)}</div>}
  </div>
}

function Desk({api,scope,client}:Session) {
  const {memory,set} = useContext(Drafts)!
  const [id,pick] = useState(() => memory.edit?.id ?? (memory.draft ? 'new' : address(scope.workspace_id)))
  const [attempt,inspect] = useState<Page>()
  const [modal,show] = useState<'menu'|'tools'|'search'>()
  const [theme,setTheme] = useSaved('theme',window.matchMedia?.('(prefers-color-scheme:dark)').matches ? 'dark':'light',
    (x:string) => x === 'dark' || x === 'light')
  const [busy,wait] = useState(false)
  const [problem,fail] = useState<unknown>()
  const [refresh,reviewAgain] = useState(0)
  const [now,tick] = useState(Date.now)
  const locked = useRef(false)
  const main = useRef<HTMLElement>(null)
  const scroll = useRef<HTMLDivElement>(null)
  const small = useMedia('(max-width:1199px)')
  const narrow = useMedia('(max-width:767px)')
  const library = useQuery({queryKey:['guided'],queryFn:({signal}) => historyList(api,signal),
    refetchInterval:q => q.state.data?.items.some(s => s.calls.some(pending) || s.runs.some(r => active(r.execution_status))) ? 2500 : 15000})
  const data = library.data
  const projects = useQuery({queryKey:['projects'],queryFn:({signal}) => api.projects(signal)})
  const records = useQuery({queryKey:['records'],enabled:!!attempt,queryFn:({signal}) => api.list(signal)})
  const study = data?.items.find(x => x.id === id)
  const readOnly = scope.capabilities.queue === 'disabled'
  const access = readOnly ? 'Read-only history' : runnable(scope) ? 'Execution enabled':'Tools unavailable'
  const blocked = busy || !!library.error || !!problem
  function focusMain() {
    requestAnimationFrame(() => {main.current?.focus(); if (scroll.current) scroll.current.scrollTop = 0})
  }
  function go(next:string,draft?:Draft,force=false) {
    if (!force && (locked.current || ((memory.edit || memory.draft) && !window.confirm('Discard unsaved edits and continue?')))) return
    show(undefined); inspect(undefined); set({draft}); pick(next)
    remember('investigation',next)
    history.replaceState(null,'','#'+new URLSearchParams({workspace:scope.workspace_id,investigation:next}))
    focusMain()
  }
  function open(page:Page) {
    if (page.id === 'history') {inspect(undefined);focusMain();return}
    const run = study?.runs.find(r => r.campaign_id === page.id && r.attempt_id === page.attempt)
    if (run && !run.evidence_unavailable && (!page.panel || panels.includes(page.panel))) {
      inspect(page)
      if (page.id !== attempt?.id) focusMain()
    }
  }
  function mutate(work:()=>Promise<void>) {
    if (locked.current || blocked || readOnly || api.signal.aborted) return
    locked.current = true
    wait(true)
    void work().catch(error => {
      if (api.signal.aborted) return
      fail(error instanceof RequestError ? error :
        new Error('Acknowledgment or identity could not be verified. Reload saved operations before continuing. Do not resend a provider request.'))
      focusMain()
    }).finally(async () => {
      if (!api.signal.aborted) {
        await Promise.all(['guided','exports','campaign','records'].map(key => client.invalidateQueries({queryKey:[key]})))
        wait(false)
      }
      locked.current = false
    })
  }
  function saved(s:Investigation) {
    client.setQueryData<Library>(['guided'],old => old && ({...old,items:[s,...old.items.filter(row => row.id !== s.id)]}))
    go(s.id,undefined,true)
  }
  useEffect(() => {
    const key = (e:KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k' && !document.querySelector('dialog[open]')) {
        e.preventDefault();show('search')
      }
    }
    const timer = setInterval(() => tick(Date.now()),1000)
    window.addEventListener('keydown',key)
    return () => {clearInterval(timer);window.removeEventListener('keydown',key)}
  },[])
  const nav = <nav className="vf-nav" aria-label="Explorer">
    <button aria-current={id === 'history' ? 'page':undefined} onClick={() => go('history')}><Icon name="home"/>History</button>
    {!readOnly && <button aria-current={id === 'new' ? 'page':undefined} onClick={() => go('new')}><Icon name="plus"/>New investigation</button>}
    <hr/><p className="vf-label">Recent</p>
    {data?.items.slice(0,10).map(s => <button key={s.id} aria-current={id === s.id ? 'page':undefined} onClick={() => go(s.id)}>
      <Icon name="fifo"/><span>{projectName(s.project_id)}<small>{short(s.id)} · {state(s)}</small></span></button>)}
    <button className="vf-account" onClick={() => show('tools')}><Icon name="workspace"/><span>Local workspace<small>{scope.display_name}</small></span></button>
  </nav>
  const items = data?.items ?? []
  const mode = data?.mode === 'live' ? 'Live profile' : data?.mode === 'rehearsal' ? 'Rehearsal · Synthetic provider':'Checking profile'
  const page = attempt && study?.runs.some(r => r.campaign_id === attempt.id && r.attempt_id === attempt.attempt && !r.evidence_unavailable) ? attempt : undefined
  const historyView = <History items={items} open={go} canCreate={!readOnly}/>
  return <Workspace.Provider value={{scope,api,projects:projects.data ?? [],records:records.data ?? [],open,busy:blocked,mutate,copy:()=>{}}}>
    <div className="vf-workbench vf-desk fx guided" data-theme={theme}>
      <a href="#main" className="vf-skip" onClick={e => {e.preventDefault();focusMain()}}>Skip to investigation</a>
      <header className="vf-bar">
        {small && <button aria-label="Explorer" onClick={() => show('menu')}><Icon name="menu"/></button>}
        <button className="vf-brand" aria-label="VerifForge history" onClick={() => go('history')}><Mark/><span>VerifForge</span></button>
        <button className="vf-workspace-button" onClick={() => show('tools')}><span>{scope.display_name}</span><Icon name="down" size={14}/></button>
        <button className="vf-trigger" aria-label="Search investigations" onClick={() => show('search')}><Icon name="search"/>
          {!narrow && <><span>Search question or ID</span><kbd>Ctrl K</kbd></>}</button>
        <div className="vf-badges"><span>Paired</span>{access}</div>
        <button aria-label={'Switch to '+(theme === 'dark'?'light':'dark')+' theme'} onClick={() => setTheme(theme === 'dark'?'light':'dark')}><Icon name="theme"/></button>
      </header>
      {!small && <aside className="vf-rail">{nav}</aside>}
      <main id="main" ref={main} className="vf-main" tabIndex={-1}>
        <div className="vf-scroll" ref={scroll}>
          <div className="vf-content iv fx-stack">
            <div className="iv-row g-bar">
              <strong>{mode}</strong>
              <span role="status">{busy ? 'Waiting for acknowledgment…' : data && providerState(data,readOnly)}</span>
              <button className="iv-link" disabled={busy} onClick={() => void library.refetch()}>Refresh</button>
            </div>
            {(scope.reason || !runnable(scope)) && <p className="fx-strip">{access} · {scope.reason ?? 'Check the Windows launcher before starting work.'}</p>}
            {problem != null && <div role="alert" className="fx-notice">
              {problem instanceof Error && problem.message} <button onClick={async () => {
                const checked = await library.refetch()
                if (checked.isSuccess) {reviewAgain(x => x+1);fail(undefined)}
              }}>Reload saved operations</button>
            </div>}
            {library.error && <div role="alert" className="fx-notice">Saved data is stale. Writes locked. Check the connection and refresh.</div>}
            {projects.error && <Notice error={projects.error} retry={projects.refetch}/>}
            {!data ? library.error ? <Notice error={library.error} retry={library.refetch}/> : <p role="status">Opening investigations…</p> :
              id === 'history' ? historyView :
              id === 'new' && !readOnly ? <NewStudy draft={memory.draft} update={draft => set({draft})}
                save={draft => mutate(async () => saved(await create(api,draft,data.mode)))}/> :
              !study ? <p role="alert">This investigation is unavailable in the current workspace. <button onClick={() => go('history')}>View history</button></p> :
              page ? <>
                <div><button onClick={() => {inspect(undefined);focusMain()}}><Icon name="left"/>Back to guided investigation</button></div>
                {records.error && <Notice error={records.error} retry={records.refetch}/>}
                <Attempt page={page} guided/>
              </> :
              <Study key={study.id+':'+study.revision+':'+refresh} study={study} library={data} edit={memory.edit} now={Math.floor(now/1000)}
                update={edit => set({edit})} duplicate={draft => go('new',draft)}
                change={(action,body,check) => mutate(async () => {
                  const next = await change(api,study,action,body,check)
                  saved(next)
                  if (action === 'run' || action === 'replay') {
                    const run = next.runs.find(r => r.kind === (action === 'run' ? 'original':'replay'))!
                    inspect({id:run.campaign_id,attempt:run.attempt_id})
                  }
                })}/>}
          </div>
        </div>
      </main>
      <footer className="vf-footer">
        <span><Icon name="lock" size={15}/>{access}</span>
        {!narrow && <span>Last checked {new Date(scope.checked_at*1000).toLocaleTimeString()} · Paired until {time(scope.expires_at)}</span>}
        <button onClick={() => show('tools')}>Tools &amp; access</button>
      </footer>
      {modal === 'menu' && <Overlay mode="menu" label="Explorer" dismiss={() => show(undefined)}>{nav}</Overlay>}
      {modal === 'search' && <Overlay mode="search" label="Search investigations" dismiss={() => show(undefined)}>{historyView}</Overlay>}
      {modal === 'tools' && <Overlay mode="tools" label="Tools and access" dismiss={() => show(undefined)}>
        <div className="vf-settings"><Facts rows={[
          ['Workspace',scope.workspace_id],['Release',scope.release_id],['Generation',scope.generation],
          ['Paired until',time(scope.expires_at)],['Profile',mode],
          ...Object.entries(scope.capabilities).map(([k,v]):[string,string] => [label(k),label(v)]),
          ['DeepSeek Flash',data && providerState(data,readOnly)],['Requests available',data?.remaining],
        ]}/><p>G → M confirms a single matching request. Keys stay in the launcher. Use 4 Stop when idle or 5 Cancel and stop to interrupt work.</p></div>
      </Overlay>}
    </div>
  </Workspace.Provider>
}
