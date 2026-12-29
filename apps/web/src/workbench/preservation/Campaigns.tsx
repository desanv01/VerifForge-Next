import { useRef, useState } from 'react'
import type { Archive, Campaign, Download } from './api'
import { File } from './History'
import { Copy, label } from './Source'
import type { Controls } from './useController'

const pageSize = 4
const verdict = (r: Campaign) => r.verdict === 'none' ? 'No verdict' : label(r.verdict)

function Evidence({record, downloads, controls}: {record: Campaign; downloads: Download[]; controls: Controls}) {
  const [query, search] = useState('')
  const files = new Map(downloads.map(f => [f.id, f]))
  const filter = query.trim().toLowerCase()
  const visible = record.artifacts.map(id => files.get(id)!).filter(f =>
    [f.name, f.id, f.sha256].some(v => v.toLowerCase().includes(filter)))
  if (!record.artifacts.length) return <p>No files linked to this campaign.</p>
  return <div className="pv-stack">
    <div className="pv-row">
      <h3>Campaign evidence</h3>
      <small role="status">{visible.length} of {record.artifacts.length} files</small>
    </div>
    <input aria-label="Search campaign files" type="search" placeholder="File name, ID or SHA-256"
      value={query} onChange={e => search(e.target.value)}/>
    {visible.length ? <ul className="pv-files">{visible.map(f =>
      <File key={f.id} file={f} controls={controls} version={record.version}/>)}</ul>
      : <p>No files match this search.</p>}
  </div>
}

export function Campaigns({state, controls}: {state: Archive; controls: Controls}) {
  const records: Campaign[] = state.evidence.investigations
  const [project, setProject] = useState('')
  const [query, search] = useState('')
  const [id, select] = useState('')
  const details = useRef<HTMLElement>(null)
  const [page, setPage] = useState(0)
  const filter = query.trim().toLowerCase()
  const filtered = records.filter(r => (!project || r.project === project) &&
    [r.id, r.project, r.adapter, r.attempt, r.experiment, r.sha256, r.execution, r.verdict, verdict(r)]
      .some(v => v.toLowerCase().includes(filter)))
  const visible = filtered.slice(page * pageSize, (page + 1) * pageSize)
  const selected = visible.find(r => r.id === id) ?? visible[0]
  const children = records.filter(r => r.parent === selected?.id)

  function reset(nextPage = 0) { setPage(nextPage); select('') }
  function open(target: string) {
    let position = filtered.findIndex(r => r.id === target)
    if (position < 0) {
      search('')
      setProject('')
      position = records.findIndex(r => r.id === target)
    }
    setPage(Math.floor(position / pageSize))
    select(target)
    details.current?.focus()
  }
  return <div className="pv-stack">
    <div className="pv-row">
      <h2>Investigations</h2>
      <select aria-label="Project" value={project} onChange={e => { setProject(e.target.value); reset() }}>
        <option value="">All projects</option>
        {[...new Set(records.map(r => r.project))].map(name => <option key={name}>{name}</option>)}
      </select>
    </div>
    <input type="search" aria-label="Search investigations" placeholder="Campaign, project, adapter, attempt, experiment, result or plan hash"
      value={query} onChange={e => { search(e.target.value); reset() }}
      onKeyDown={e => {
        if (e.key === 'Enter' && selected) open(selected.id)
        if (e.key === 'Escape') { search(''); reset() }
      }}/>
    <div className="pv-inspect pv-campaigns">
      <div>
        <p role="status">{filtered.length ? filtered.length + ' of ' + records.length + ' campaigns' :
          'No campaigns match. Check the ID or change filters.'}</p>
        <ul className="pv-versions">{visible.map(r => <li key={r.id}>
          <button aria-pressed={r === selected} onClick={() => open(r.id)}>
            <strong>{r.project} · {r.adapter}</strong>
            <code>Campaign {r.id}</code>
            <span>{label(r.execution)} · {verdict(r)}</span>
          </button>
        </li>)}</ul>
        {filtered.length > pageSize && <div className="pv-row">
          <button disabled={!page} onClick={() => reset(page - 1)}>Previous</button>
          <span>Page {page + 1} of {Math.ceil(filtered.length / pageSize)}</span>
          <button disabled={(page + 1) * pageSize >= filtered.length} onClick={() => reset(page + 1)}>Next</button>
        </div>}
      </div>
      {selected && <section className="pv-detail" aria-label="Selected campaign" tabIndex={-1} ref={details}>
        <h3>Campaign details</h3>
        <dl>
          <dt>Campaign ID</dt><dd><Copy value={selected.id} label="campaign ID"/></dd>
          <dt>Project</dt><dd>{selected.project}</dd>
          <dt>Adapter</dt><dd>{selected.adapter}</dd>
          <dt>Execution</dt><dd>{label(selected.execution)}</dd>
          <dt>Design verdict</dt><dd className={selected.verdict === 'design_mismatch' ? 'pv-danger' : ''}>{verdict(selected)}</dd>
          <dt>Experiment</dt><dd><Copy value={selected.experiment} label="experiment"/></dd>
          <dt>Attempt</dt><dd>{selected.attempt ? <Copy value={selected.attempt} label="attempt"/> : 'No attempt'}</dd>
          <dt>Events</dt><dd>{selected.events}</dd>
          <dt>Findings</dt><dd>{selected.findings}</dd>
          <dt>Plan hash · SHA-256</dt><dd><Copy value={selected.sha256} label="plan hash"/></dd>
          <dt>Parent</dt><dd>{selected.parent
            ? <button onClick={() => open(selected.parent)}>{selected.parent}</button> : 'No parent'}</dd>
          {children.length > 0 && <><dt>Linked children</dt><dd className="vf-actions">{children.map(r =>
            <button key={r.id} onClick={() => open(r.id)}>{r.id}</button>)}</dd></>}
        </dl>
        <Evidence key={selected.id} record={selected} downloads={state.evidence.downloads} controls={controls}/>
      </section>}
    </div>
  </div>
}
