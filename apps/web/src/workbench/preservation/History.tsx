import { useState } from 'react'
import { Icon } from '../icons'
import { published } from './api'
import type { Download, Investigation, State } from './api'
import { Copy } from './Source'
import type { Controls } from './useController'

export function Quarantine({state}: {state: State}) {
  const entries = state.evidence.quarantine
  const archive = state.provenance === 'historical'
  return <section className="pv-stack">
    <h2>Quarantine</h2>
    {archive ? <p>{entries?.length} unlinked files · Metadata only. These files are excluded from campaign downloads and the evidence ZIP.</p>
      : <p>Retained records stay isolated. A stored completion cannot authorize execution or change a verdict.</p>}
    {entries?.length ? entries.map(q => <div className="pv-detail" key={q.id}>
      <h3>Quarantined</h3>
      <Copy value={q.id} label="quarantined record ID"/>
      <p>{q.reason}</p>
    </div>) : <p className="vf-muted">{entries ? 'No quarantined items reported for this run.' : 'Inventory unavailable until capture.'}</p>}
  </section>
}

export function File({file, controls:c, version, related}: {
  file: Download; controls: Controls; version?: string; related?: Investigation[]
}) {
  const files = c.session!.state.evidence.downloads ?? []
  const matches = related?.flatMap(record => files.filter(other => record.artifacts.includes(other.id) &&
    other.id !== file.id && other.size === file.size && other.sha256 === file.sha256))
  return <li>
    <div className="pv-row">
      <div><h3>{file.name}</h3><small>{file.size.toLocaleString()} bytes · ID {file.id}</small></div>
      <button onClick={() => c.download(file,version)} disabled={c.stale || c.busy} aria-label={'Download ' + file.name}>
        <Icon name="evidence"/>Download
      </button>
    </div>
    <Copy label={file.name + ' SHA-256'} value={file.sha256}/>
    {matches?.map(other => <p className="pv-ok" key={other.id}>Same bytes as {other.name} · Separate association</p>)}
  </li>
}

export function Downloads({state, controls}: {state: State; controls: Controls}) {
  const claimed = new Set(state.evidence.investigations?.flatMap(record => record.artifacts))
  const files = state.evidence.downloads?.filter(file => !claimed.has(file.id)) ?? []
  return <section className="pv-stack">
    <h2>Downloads</h2>
    {state.provenance === 'historical'
      ? <p>Download the verification report or the ZIP of verified linked evidence. For individual files, select a campaign in Investigations.</p>
      : claimed.size > 0 && <p>For version-specific files, open Investigations and select the original or linked child.</p>}
    <p>Each selected file is checked against its registered size and SHA-256 before saving. Capture archives stay private.</p>
    {published(state) && files.length ? <ul className="pv-files">
      {files.map(file => <File key={file.id} file={file} controls={controls}/>)}
    </ul> : <p>{published(state) ? 'No approved files are registered.' : 'Files are locked until read-only publication.'}</p>}
  </section>
}

export function History({state, controls}: {state: State; controls: Controls}) {
  const records = state.evidence.investigations ?? []
  const [project,setProject] = useState('')
  const [query,search] = useState('')
  const [version,select] = useState('')
  const [page,setPage] = useState(0)
  if (!published(state) || !records.length) return <section>
    <h2>Investigations</h2>
    <p>{published(state) ? 'No investigations registered for this run.' : 'Investigation history is locked until read-only publication.'}</p>
  </section>
  const filtered = records.filter(r => (!project || r.project === project) &&
    [r.project,r.id,r.version,r.parent,r.sha256].some(s => s.toLowerCase().includes(query.trim().toLowerCase())))
  const selected = records.find(r => r.version === version)
  const parent = records.find(r => r.version === selected?.parent && r.project === selected?.project)
  const children = records.filter(r => r.parent === selected?.version && r.project === selected?.project)
  const start = page * 4
  const open = (v: string) => {
    select(v)
    const position = filtered.findIndex(r => r.version === v)
    if (position < 0) { search(''); setProject(''); setPage(Math.floor(records.findIndex(r => r.version === v)/4)) }
    else setPage(Math.floor(position/4))
  }
  return <div className="pv-stack">
    <div className="pv-row">
      <h2>Investigations</h2>
      <select aria-label="Project" value={project} onChange={e => {setProject(e.target.value);setPage(0);select('')}}>
        <option value="">All projects</option>
        {[...new Set(records.map(r => r.project))].map(id => <option key={id}>{id}</option>)}
      </select>
    </div>
    <input type="search" aria-label="Search investigations" placeholder="Project, investigation, version or digest"
      value={query} onChange={e => { search(e.target.value); setPage(0); select('') }}
      onKeyDown={e => {
        if (e.key === 'Enter' && filtered.length === 1) open(filtered[0].version)
        if (e.key === 'Escape') {search('');setPage(0);select('')}
      }}/>
    <div className="pv-inspect">
      <div>
        <p role="status">{filtered.length ? filtered.length + ' matching versions · Check the full ID before selecting.' : 'No results. Check the ID or change filters.'}</p>
        <ul className="pv-versions">{filtered.slice(start,start+4).map(r => <li key={r.version}>
          <button aria-pressed={r.version === version} onClick={() => open(r.version)}>
            <strong>{r.project} · {r.parent ? 'Child' : 'Original'}</strong>
            <span>Investigation {r.id}</span><code>Version {r.version}</code>
          </button>
        </li>)}</ul>
        {filtered.length > 4 && <div className="pv-row">
          <button disabled={!page} onClick={() => {setPage(page-1);select('')}}>Previous</button>
          <span>Page {page+1} of {Math.ceil(filtered.length/4)}</span>
          <button disabled={start+4 >= filtered.length} onClick={() => {setPage(page+1);select('')}}>Next</button>
        </div>}
      </div>
      <section className="pv-detail" aria-label="Selected version">
        <h3>Version details</h3>
        {selected ? <>
          <dl>
            <dt>Investigation</dt><dd><Copy value={selected.id} label="investigation ID"/></dd>
            <dt>Version</dt><dd><Copy value={selected.version} label="version ID"/></dd>
            <dt>SHA-256</dt><dd><Copy value={selected.sha256} label="version SHA-256"/></dd>
            <dt>Parent</dt><dd>{parent ? <button onClick={() => open(parent.version)}>{parent.version}</button>
              : selected.parent ? 'Outside this history · ' + selected.parent : 'Original version'}</dd>
            {children.length > 0 && <><dt>Linked children</dt><dd>{children.map(r =>
              <button key={r.version} onClick={() => open(r.version)}>{r.version}</button>)}</dd></>}
          </dl>
          <h3>Version evidence</h3>
          <ul className="pv-files">{selected.artifacts.map(id => {
            const file = state.evidence.downloads?.find(f => f.id === id)
            return file ? <File key={id} file={file} version={selected.version} controls={controls}
              related={parent ? [parent,...children] : children}/> :
              <li key={id}>{id} · No download authorized for this version.</li>
          })}</ul>
          {!selected.artifacts.length && <p>No downloadable artifacts linked.</p>}
          <small>Read-only review. Validator execution is unavailable in this workspace.</small>
        </> : <p>Select a version to inspect its parent and evidence.</p>}
      </section>
    </div>
    {selected && <details>
      <summary>Source and checker for this rehearsal</summary>
      <dl>
        {['Source volume','Capture SHA-256','Checker SHA-256','Verified UTC'].map(name => {
          const value = state.evidence.summary?.[name]
          return <div key={name}><dt>{name}</dt><dd>{value ? <Copy value={value} label={name}/> : 'Unavailable'}</dd></div>
        })}
      </dl>
    </details>}
  </div>
}
