import { Circuit, Icon } from './icons'
import { cases } from './views/evidence'
import { initialTab } from './state'
import type { Preferences, Tab, Workspace } from './types'

export const labels = { status: 'STATUS', fifo: 'FIFO', compare: 'Compare' }

export function title(tab: Tab) {
  if (tab.kind === 'fifo') return 'FIFO · Cycle ' + tab.cycle
  if (tab.kind === 'compare') return [cases[tab.case_id], tab.right === 'fifo' ? 'FIFO' : cases[tab.right]].join(' / ')
  return 'STATUS · ' + cases[tab.case_id]
}

export const replayTab = (): Tab => ({ ...initialTab('status'), case_id: 'candidate-replay' })

export function Home({ workspace, prefs, open, filter, settings }: {
  workspace: Workspace
  prefs: Preferences
  open: (tab: Tab) => void
  filter: () => void
  settings: () => void
}) {
  const { data, runtime, fifo } = workspace
  const latest = prefs.recent[0]
  const last = prefs.tabs.find(t => t.kind === latest?.kind)
  const replay = data?.artifacts.find(a => a.id === runtime.evidence?.replay_id)
  const visits = (kind: Tab['kind']) => prefs.recent.find(v => v.kind === kind)?.at
  const entries: Tab['kind'][] = fifo ? ['status','fifo'] : ['status']
  entries.sort((a,b) => (visits(b) ?? 0) - (visits(a) ?? 0))
  return <section className="vf-home">
    <div className="vf-heading">
      <h1>{runtime.display_name}</h1>
      <button className="vf-access" onClick={settings}><Icon name="check" />Paired locally</button>
    </div>
    {!data ? <div className="vf-empty"><h2>Empty workspace</h2>
      <p>Enroll a reviewed recording from the Windows controller to start an investigation.</p></div> : <>
      <div className="vf-hero">
        <div>
          <div className="vf-label">{last ? 'Continue review' : 'Recorded firmware'}</div>
          <h2>{last ? title(last) : 'Restored STATUS replay'}</h2>
          {last && latest ? <p>Last viewed here · <time dateTime={new Date(latest.at*1000).toISOString()}>
            {new Date(latest.at*1000).toLocaleString()}</time></p>
            : <p><Icon name="evidence" size={23} /><code>firmware.bin · {replay?.size} bytes</code></p>}
          <button className="vf-primary" onClick={() => open(last ?? replayTab())}>
            {last ? 'Resume investigation' : 'Open saved replay'} <Icon name="arrow" size={20} />
          </button>
        </div>
        <Circuit />
      </div>
      <div className="vf-heading">
        <h2>{latest ? 'Recent investigations' : 'Available recordings'}</h2>
        <button aria-label="Filter investigations" onClick={filter}><Icon name="filter" /></button>
      </div>
      <div className="vf-index">
        {entries.map(kind => {
          const tab = prefs.tabs.find(t => t.kind === kind) ?? initialTab(kind)
          const at = visits(kind)
          return <button key={kind} onClick={() => open(tab)}>
            <Icon name={kind} size={26} />
            <strong>{kind === 'status' ? 'Firmware STATUS' : 'FIFO'}</strong>
            <span>{kind === 'status' ? cases[tab.case_id] : fifo?.trace.length + ' cycles · Historical'}</span>
            <small>{at ? 'Viewed ' + new Date(at * 1000).toLocaleString() : 'Available'}</small>
            <Icon name="right" size={16} />
          </button>
        })}
      </div>
      <div className="vf-callout">
        <div><strong>STATUS write reached DATA</strong>
          <p>Compare the recorded address mismatch with the checked correction.</p></div>
        <button onClick={() => open(initialTab('compare'))}><Icon name="compare" />Compare correction</button>
      </div>
      {!fifo && <p className="vf-muted">FIFO is unavailable in this workspace. Enroll the reviewed recording in the Windows controller.</p>}
    </>}
    <button className="vf-health" onClick={settings}><Icon name="workspace" /> PostgreSQL connected · Reader details and optional tools</button>
  </section>
}

const tools = [
  ['simulation','Simulation'], ['queue','Job queue'], ['repair','Repair'], ['export','ZIP export'],
  ['planner','Planner'], ['deepseek_flash','DeepSeek Flash'], ['vivado','Vivado'], ['kicad','KiCad'],
] as const

export function Settings({ runtime, checkedAt, prefs, setTheme, refresh, reset, checking }: {
  runtime: Workspace['runtime']
  checkedAt: number
  prefs: Preferences
  setTheme: (value: Preferences['theme']) => void
  refresh: () => void
  reset: () => void
  checking: boolean
}) {
  return <div className="vf-settings">
    <h2>{runtime.display_name}</h2>
    <p>Paired locally · Read only · PostgreSQL connected</p>
    <div className="vf-actions">
      <label>Theme <select value={prefs.theme} onChange={e => setTheme(e.target.value as Preferences['theme'])}>
        <option value="system">System</option><option value="light">Light</option><option value="dark">Dark</option>
      </select></label>
      <button onClick={reset}>Reset layout</button>
      <button disabled={checking} onClick={refresh}>Refresh recorded evidence</button>
    </div>
    <dl>
      <dt>Last verified</dt><dd>{new Date(checkedAt * 1000).toLocaleString()}</dd>
      <dt>Access expires</dt><dd>{new Date(runtime.expires_at * 1000).toLocaleString()}</dd>
      <dt>Workspace ID</dt><dd><code>{runtime.workspace_id}</code></dd>
      <dt>Reader generation</dt><dd><code>{runtime.generation}</code></dd>
      <dt>Installed release</dt><dd><code>{runtime.release_id}</code></dd>
    </dl>
    <h3>Optional tools</h3>
    <dl>{tools.map(([key, label]) => {
      const state = runtime.capabilities?.[key]
      return <div key={key}><dt>{label}</dt><dd>{state === 'disabled' ? 'Disabled' : state === 'not_checked' ? 'Not checked' : 'Unknown'}</dd></div>
    })}</dl>
    <p>Reading evidence runs no jobs and contacts no model. Use the Windows controller to change workspaces or stop the reader. Files already downloaded remain on this computer.</p>
  </div>
}
