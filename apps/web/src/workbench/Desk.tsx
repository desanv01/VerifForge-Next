import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import type { CSSProperties } from 'react'
import { InvestigationError } from '../engineeringInvestigationApi'
import { Home, labels, replayTab, Settings } from './Home'
import { Icon, Mark } from './icons'
import { Overlay, Splitter, TabBar, useMedia } from './Controls'
import { Palette, describe } from './Palette'
import type { SearchSession } from './Palette'
import { activeTab, fragment, resolveFragment, startState } from './navigation'
import { buildIndex } from './search'
import { clearFilter, defaults, filterId, initialTab, reducer, validTab } from './state'
import { PreferenceWriter } from './preferences'
import { InvestigationHeader, InvestigationView, Inspector } from './views'
import type { Preferences, Saved, Tab, ViewProps, Workspace } from './types'

type DeskProps = {
  workspace: Workspace
  signal: AbortSignal
  saved: Saved
  checking: boolean
  checkedAt: number
  refresh: () => void
  fail: (message: string, title?: string) => void
}
const overlays = { settings: 'Local workspace', menu: 'Explorer', details: 'Inspector', saved: 'Saved views', search: 'Search' }
type OverlayName = keyof typeof overlays
const now = () => Math.floor(Date.now() / 1000)

export function Desk({ workspace, signal, saved, checking, checkedAt, refresh, fail }: DeskProps) {
  const { runtime, data, fifo } = workspace
  // The browser preserves history.state across reload and page suspension. A
  // locally generated fragment awaiting a save is not an explicit incoming link.
  const [initial] = useState(() => startState(workspace, saved,
    history.state?.pendingView === location.hash ? '' : location.hash))
  const [issue, problem] = useState(initial.issue)
  const [prefs, render] = useState(initial.state)
  const latest = useRef(prefs)
  const tab = activeTab(prefs)
  const [message, notify] = useState(saved.state ? 'View restored' : 'Recorded evidence')
  const [overlay, modal] = useState<OverlayName | null>(null)
  const [explore, toggle] = useState(true)
  const [search, prepare] = useState<SearchSession>({ filter: prefs.filter, pos: 0, query: '' })
  const [width, measure] = useState(window.innerWidth)
  const dark = useMedia('(prefers-color-scheme: dark)')
  const theme = prefs.theme === 'system' ? (dark ? 'dark' : 'light') : prefs.theme
  const narrow = width < 768, wide = width >= 1200
  const visible = wide && prefs.expanded
  const maxInspector = Math.min(480, Math.max(260, width - prefs.rail - 620))
  const inspector = Math.min(maxInspector, prefs.inspector)
  const maxRail = visible ? Math.min(360, Math.max(184, width - inspector - 620)) : 360
  const rail = Math.min(maxRail, prefs.rail)
  const index = useMemo(() => buildIndex(workspace), [workspace])
  const [writer] = useState(() => new PreferenceWriter(workspace, signal, saved.revision,
    (ok, state) => {
      if (state !== latest.current) return
      if (ok && history.state?.pendingView === location.hash) {
        history.replaceState({ vf: history.state.vf }, '', location.href)
      }
      notify(ok ? 'View saved' : 'Saving view…')
    }, error => {
      // A failed write cannot turn an optimistic locator into an explicit
      // deep link on reconnect. Let the reader resolve the winning revision.
      history.replaceState(null, '', location.pathname + location.search)
      if (error instanceof InvestigationError && error.status === 409) {
        fail('The saved view changed elsewhere. Reconnect to read the last acknowledged selection.', 'Save conflict')
      } else fail('The last view could not be confirmed. Reconnect to check what was saved.', 'Save interrupted')
    }))
  const pending = useRef<number | undefined>(undefined)
  const scroll = useRef<HTMLDivElement>(null)
  const navigation = useRef({ depth: 0, end: 0, search: new Map<number, SearchSession>() })
  const focus = useRef<'selected' | 'main' | 'tab' | null>('main')

  function commit(next: Preferences, defer = false) {
    if (signal.aborted) return
    history.replaceState({ vf: history.state?.vf, pendingView: location.hash }, '', location.href)
    latest.current = next
    render(next)
    clearTimeout(pending.current)
    if (defer) {
      notify('Saving view…')
      pending.current = window.setTimeout(() => writer.save(next), 180)
    } else writer.save(next)
  }
  function patch(values: Extract<Parameters<typeof reducer>[1], { type: 'patch' }>['values'], defer = false) {
    commit(reducer(latest.current, { type: 'patch', values }), defer)
  }
  function route(next: Preferences, replace: boolean, session?: SearchSession) {
    const h = navigation.current
    if (session) {
      h.search.set(h.depth, session)
      if (h.search.size > 20) h.search.delete(h.search.keys().next().value!)
    }
    const hash = fragment(workspace, activeTab(next))
    if (!replace && (location.hash !== hash || session)) {
      h.end = ++h.depth
      for (const key of h.search.keys()) if (key >= h.depth) h.search.delete(key)
      history.pushState({ vf: h.depth }, '', hash)
    } else history.replaceState({ vf: h.depth }, '', hash)
  }
  function go(target: Tab | null, replace = false, session?: SearchSession, keepScroll = false) {
    if (signal.aborted || checking) return
    const nextTab = target ? { ...target, scroll: keepScroll || replace ? target.scroll : 0 } : null
    if (nextTab && !validTab(nextTab, workspace)) { problem('invalid'); modal(null); return }
    const base = session ? { ...latest.current, filter: session.filter } : latest.current
    const state = reducer(base, { type: 'open', tab: nextTab, at: now() })
    if (!replace) {
      focus.current = session ? 'selected' : keepScroll ? 'tab' : 'main'
      modal(null)
    }
    problem(null)
    route(state, replace, session)
    commit(state, replace)
  }
  function choose(kind: Tab['kind']) {
    const previous = prefs.tabs.find(t => t.kind === kind)
    go(previous ?? initialTab(kind), false, undefined, !!previous)
  }
  function close(t: Tab) {
    const next = reducer(latest.current, { type: 'close', kind: t.kind })
    focus.current = 'tab'
    route(next, false)
    commit(next)
  }
  function find(filter = latest.current.filter, editing = false) {
    prepare({ filter, editing, pos: 0, query: '' })
    modal('search')
  }
  function details() {
    if (wide) patch({ expanded: !visible })
    else modal('details')
  }

  useEffect(() => {
    const resize = () => measure(window.innerWidth)
    window.addEventListener('resize', resize)
    return () => {
      window.removeEventListener('resize', resize)
      clearTimeout(pending.current)
    }
  }, [])

  useLayoutEffect(() => {
    if (initial.issue !== 'invalid') history.replaceState({ vf: 0 }, '', fragment(workspace, activeTab(initial.state)))
    let applied = location.hash
    const historyChange = (event: PopStateEvent | HashChangeEvent) => {
      if (signal.aborted || event.type === 'hashchange' && location.hash === applied) return
      applied = location.hash
      const target = resolveFragment(applied, workspace)
      modal(null)
      if (target === 'invalid') { problem('invalid'); return }
      const h = navigation.current
      const depth = history.state?.vf
      h.depth = Number.isSafeInteger(depth) && depth >= 0 && depth <= h.end ? depth : 0
      const previous = latest.current.tabs.find(t => t.kind === target?.kind)
      if (previous && target && fragment(workspace, previous) === applied) target.scroll = previous.scroll
      const result = h.search.get(h.depth)
      if (result) { prepare(result); modal('search') }
      focus.current = result ? null : 'main'
      problem(null)
      commit(reducer(latest.current, { type: 'open', tab: target, at: now() }))
    }
    window.addEventListener('popstate', historyChange)
    window.addEventListener('hashchange', historyChange)
    return () => {
      window.removeEventListener('popstate', historyChange)
      window.removeEventListener('hashchange', historyChange)
    }
  }, [initial, signal, workspace])

  useLayoutEffect(() => {
    if (!focus.current || overlay || issue) return
    const selected = focus.current === 'selected' ? document.querySelector<HTMLElement>('[data-vf-focus="selected"]') : null
    const tabStop = focus.current === 'tab' && tab ? document.getElementById('vf-tab-' + tab.kind) : null
    const node = selected ?? tabStop ?? document.getElementById('main')
    node?.focus({ preventScroll: true })
    if (scroll.current) scroll.current.scrollTop = tab?.scroll ?? 0
    selected?.scrollIntoView?.({ block: 'nearest' })
    focus.current = null
  })
  useEffect(() => {
    function shortcuts(event: KeyboardEvent) {
      if (event.defaultPrevented || event.isComposing || checking || issue || overlay || signal.aborted) return
      if ((event.ctrlKey || event.metaKey) && !event.altKey && !event.shiftKey && event.key.toLowerCase() === 'k') {
        event.preventDefault()
        find()
      }
    }
    window.addEventListener('keydown', shortcuts)
    return () => window.removeEventListener('keydown', shortcuts)
  }, [overlay, checking, issue, signal])

  const view: ViewProps | null = data && tab ? {
    runtime, data, fifo, tab, session: signal, checking, catalog_sha256: workspace.catalog.catalog_sha256,
    navigate: (target, replace) => {
      if (target.kind === 'fifo' && tab.kind !== 'fifo') choose('fifo')
      else go(target, replace)
    },
    showInspector: () => wide ? patch({ expanded: true }) : modal('details'),
    onAccessLost: () => fail('Evidence could not be verified. Reconnect to inspect the original recording.'),
  } : null
  const menu = <nav className="vf-nav" aria-label="Workspace">
    <button aria-current={!tab ? 'page' : undefined} onClick={() => go(null)}><Icon name="home" />Home</button>
    <button onClick={() => find()}><Icon name="search" />Search</button>
    <hr />
    <button className="vf-label" aria-expanded={explore} onClick={() => toggle(!explore)}>Projects<Icon name="down" size={15} /></button>
    {explore && <>
      {data && <><div className="vf-folder" title={data.project}><Icon name="folder" />Firmware</div>
        <button className="vf-child" aria-current={tab?.kind === 'status' ? 'page' : undefined}
          onClick={() => choose('status')}><Icon name="status" />STATUS</button></>}
      {fifo && <><div className="vf-folder"><Icon name="folder" />RTL</div>
        <button className="vf-child" aria-current={tab?.kind === 'fifo' ? 'page' : undefined}
          onClick={() => choose('fifo')}><Icon name="fifo" />FIFO</button></>}
      {!data && <span className="vf-folder">No recordings</span>}
    </>}
    <hr /><div className="vf-label">Workspace</div>
    <button disabled={!data} aria-current={tab?.kind === 'compare' ? 'page' : undefined}
      onClick={() => choose('compare')}><Icon name="compare" />Compare</button>
    <button disabled={!data} onClick={() => {
      const target = tab?.kind === 'fifo' ? tab : prefs.tabs.find(t => t.kind === 'status') ?? replayTab()
      go({ ...target, panel: 'evidence' })
    }}><Icon name="evidence" />Evidence</button>
    <button onClick={() => modal('saved')}><Icon name="saved" />Saved views</button>
    <button className="vf-account" onClick={() => modal('settings')}><Icon name="workspace" />
      <span>Local workspace<small>{runtime.display_name}</small></span></button>
  </nav>

  if (issue) return <div className="vf-workbench vf-entry" data-theme={theme}>
    <div className="vf-brand"><Mark />VerifForge</div>
    <main id="main" tabIndex={-1} className="reader-pair">
      <h1>{issue === 'invalid' ? 'Link unavailable' : 'Saved selection unavailable'}</h1>
      <p role="alert">{issue === 'invalid'
        ? 'This link does not resolve to the reviewed workspace, recording or selection. No alternate version was opened.'
        : 'The saved view no longer matches the verified records. Choose a new selection to replace it.'}</p>
      <div className="vf-actions">
        {data && <button className="primary" onClick={() => go(replayTab())}>Open restored STATUS replay</button>}
        <button onClick={() => go(null)}>Go to Home</button>
      </div>
    </main>
  </div>
  const { depth, end } = navigation.current
  return <div className="vf-workbench vf-desk" data-theme={theme} inert={checking} aria-busy={checking}
    style={{ '--rail': rail + 'px', '--inspector': inspector + 'px' } as CSSProperties}>
    <a className="vf-skip" href="#main" onClick={e => { e.preventDefault(); document.getElementById('main')?.focus() }}>Skip to content</a>
    <header className="vf-bar">
      {!wide && <button aria-label="Open explorer" onClick={() => modal('menu')}><Icon name="menu" size={22} /></button>}
      <button className="vf-brand" aria-label="VerifForge Home" onClick={() => go(null)}><Mark /><span>VerifForge</span></button>
      {!narrow && <div className="vf-history">
        <button aria-label="Back" disabled={!depth} onClick={() => history.back()}><Icon name="left" /></button>
        <button aria-label="Forward" disabled={depth >= end} onClick={() => history.forward()}><Icon name="right" /></button>
      </div>}
      <button className="vf-workspace-button" onClick={() => modal('settings')}><span>{runtime.display_name}</span>
        {!narrow && <Icon name="down" size={14} />}</button>
      <button className="vf-trigger" aria-keyshortcuts="Control+K" aria-label="Search recorded evidence" onClick={() => find()}>
        <Icon name="search" />{!narrow && <><span>Search investigations, cycles, files</span><kbd>Ctrl K</kbd></>}</button>
      {!narrow && <>
        <span className="vf-badges"><span>Paired</span><Icon name="lock" size={16} />Read only</span>
        <button aria-label={'Theme: ' + prefs.theme + '. Switch to ' + (theme === 'dark' ? 'light' : 'dark')}
          title="Switch theme" onClick={() => patch({ theme: theme === 'dark' ? 'light' : 'dark' })}><Icon name="theme" /></button>
      </>}
      {tab && <button aria-label={visible ? 'Hide inspector' : 'Show inspector'} aria-expanded={visible || overlay === 'details'}
        onClick={details}><Icon name="layout" size={20} /></button>}
    </header>
    {wide && <aside className="vf-rail">{menu}<Splitter value={rail} min={184} max={maxRail} resize={value => patch({ rail: value }, true)} /></aside>}
    <main id="main" tabIndex={-1} className="vf-main">
      <TabBar prefs={prefs} narrow={narrow} activate={t => choose(t.kind)} close={close} search={() => find()} />
      {!narrow && prefs.tabs.filter(t => t.kind !== prefs.active).map(t => <div hidden key={t.kind} role="tabpanel"
        aria-labelledby={'vf-tab-' + t.kind} id={'vf-panel-' + t.kind} />)}
      <div className="vf-scroll" ref={scroll} onScroll={event => {
        if (!tab || signal.aborted || latest.current.active !== tab.kind) return
        const y = Math.round(Math.max(0, Math.min(1000000, event.currentTarget.scrollTop)))
        const current = activeTab(latest.current)
        if (current && current.scroll !== y) commit(reducer(latest.current, { type: 'open', tab: { ...current, scroll: y } }), true)
      }}>
        {view && tab ? <div role={narrow ? undefined : 'tabpanel'} id={'vf-panel-' + tab.kind}
          aria-labelledby={narrow ? undefined : 'vf-tab-' + tab.kind} className="vf-content"
          key={[tab.kind,tab.case_id,tab.right].join('/')}>
          <InvestigationHeader {...view} />
          <div className="vf-panes" data-inspector={visible}>
            <div className="vf-center"><InvestigationView {...view} /></div>
            {visible && <aside className="vf-inspector" aria-label="Inspector">
              <Splitter right value={inspector} min={260} max={maxInspector} resize={value => patch({ inspector: value }, true)} />
              <Inspector {...view} />
            </aside>}
          </div>
        </div> : <Home workspace={workspace} prefs={prefs} open={target => go(target, false, undefined, true)}
          filter={() => find(prefs.filter, true)} settings={() => modal('settings')} />}
      </div>
    </main>
    <footer className="vf-footer">
      <span><Icon name="lock" size={14} />Read only</span>
      <span role="status">{message === 'View saved' && <Icon name="check" size={16} />}{checking ? 'Verifying access…' : message}</span>
      {!narrow && <><span>Recorded evidence</span><button onClick={() => modal('settings')}>Reader details</button></>}
    </footer>
    {overlay && <Overlay key={overlay} mode={overlay} label={overlays[overlay]} dismiss={() => modal(null)}>
      {overlay === 'menu' && menu}
      {overlay === 'details' && view && <Inspector {...view} />}
      {overlay === 'settings' && <Settings runtime={runtime} checkedAt={checkedAt} prefs={prefs}
        setTheme={theme => patch({ theme })} refresh={refresh} checking={checking}
        reset={() => patch({ rail: defaults.rail, inspector: defaults.inspector, expanded: true })} />}
      {overlay === 'search' && <Palette index={index} prefs={prefs} initial={search}
        apply={(filter,saved) => patch(saved ? { filter, saved } : { filter })}
        select={(hit, session) => go(hit.target, false, session)} dismiss={() => modal(null)} />}
      {overlay === 'saved' && <div className="vf-settings">
        <h3>Saved filters</h3>
        {!prefs.saved.length && <p>Choose filters in Search, then select Save filter.</p>}
        {prefs.saved.map(f => <div className="vf-actions" key={filterId(f)}>
          <button onClick={() => find(f)}>{describe(f)}</button>
          <button aria-label={'Delete ' + describe(f)} onClick={() => patch({ saved: prefs.saved.filter(s => s !== f) })}><Icon name="close" /></button>
        </div>)}
        <button onClick={() => find(clearFilter, true)}>Create a filter</button>
        {prefs.tabs.length > 0 && <h3>Open tabs</h3>}
        {prefs.tabs.map(t => <button key={t.kind} onClick={() => choose(t.kind)}>{labels[t.kind]}</button>)}
      </div>}
    </Overlay>}
  </div>
}
