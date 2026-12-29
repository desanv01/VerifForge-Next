import { useState } from 'react'
import { Facts } from '../views/shared'
import { Icon } from '../icons'
import { Download, Notice } from '../execution/common'
import { FileView, useFiles, Verify } from '../execution/Evidence'
import { label, requireMatch } from '../execution/model'
import { sha256 } from '../execution/api'
import type { Client } from '../execution/api'
import { route } from './api'
import { checks, resultLabel } from './model'
import type { Detail, RecoveryCase } from './model'

type Props = { api:Client; record:RecoveryCase }
const names = ['stimulus.json','observed.json','fifo.sv','contract.json','checker.py','dump.vcd']

export function Report({api,record:c}:Props) {
  const name = 'recovery-'+c.id+'.json'
  return <div className="fx-stack">
    <div className="iv-row"><h2>Recovery report</h2>
      <strong className={c.outcome !== 'inconclusive' ? 'iv-ok':''}>{resultLabel(c)}</strong></div>
    <Facts rows={[
      ['Case',c.id],['Workspace',c.workspace_id],['Session generation',c.generation],
      [c.mode === 'control' ? 'Control' : 'Original',c.original?.attempts[0].id ?? 'No attempt'],
      ['Replacement',c.replacement?.attempts[0].id ?? 'No attempt'],
      ['Export',c.export?.id ?? 'None registered'],
    ]}/>
    {c.comparison && <>
      <h3>Replacement compared with the uninterrupted control</h3>
      <dl className="rc-comparison">{(Object.keys(checks) as (keyof typeof checks)[]).map(k =>
        <div key={k}><dt>{checks[k]}</dt><dd className={c.comparison![k] ? 'iv-ok':'iv-warn'}>
          {c.comparison![k] ? 'Match' : 'Different'}</dd></div>)}</dl>
    </>}
    {c.report_ready && c.report_sha256 ? <>
      <small>Sealed report SHA-256</small><code>{c.report_sha256}</code>
      <Download name={name} load={async signal => {
        const blob = await api.binary(route(c.id)+'/report','application/json',null,signal,name)
        requireMatch(await sha256(await blob.arrayBuffer()) === c.report_sha256)
        return blob
      }}>Download recovery JSON</Download>
    </> : <p>The report becomes available after the console seals this case.</p>}
  </div>
}

export function Quarantine({record:c}:{record:RecoveryCase}) {
  const q = c.quarantine
  return <div className="fx-stack">
    <h2><Icon name="lock"/> Original evidence</h2>
    <p>The original has no accepted result. Replay, file downloads and export are unavailable. Private quarantine exposes metadata only.</p>
    {q ? <>
      <strong>{q.files.length} files quarantined</strong>
      <Facts rows={[[ 'Receipt SHA-256',q.receipt_sha256 ]]}/>
      <div className="iv-scroll" tabIndex={0} role="region" aria-label="Quarantine inventory">
        <table className="iv-table">
          <thead><tr><th scope="col">Relative path</th><th scope="col">Bytes</th><th scope="col">SHA-256</th></tr></thead>
          <tbody>{q.files.map(f => <tr key={f.path}><th scope="row">{f.path}</th>
            <td>{f.size.toLocaleString()}</td><td><code>{f.sha256}</code></td></tr>)}</tbody>
        </table>
      </div>
    </> : <p>No sealed quarantine receipt.</p>}
  </div>
}

export function Evidence({api,record:c,detail:d}:Props & {detail:Detail}) {
  const id = d.attempts[0].id
  const job = c.export
  const files = useFiles(api,id)
  const [name,pick] = useState(names[0])
  const [query,setQuery] = useState('')
  const list = files.data
  const file = list?.find(f => f.path === name)
  const complete = list && list.every(f => typeof f.path === 'string' && f.downloadable === names.includes(f.path))
    && names.every(path => list.some(f => f.path === path))
  if (files.error) return <Notice error={files.error} retry={files.refetch}/>
  if (!list) return <p role="status">Checking evidence references…</p>
  if (!complete) return <p role="alert" className="fx-notice">The permitted evidence set is incomplete or changed. Downloads blocked.</p>
  return <div className="fx-stack">
    <div className="iv-row"><h2>Published evidence</h2>
      <Download name={'fifo-'+id+'.csv'} load={signal =>
        api.binary('/attempts/'+id+'/samples.csv','text/csv',null,signal)}>Cycle data CSV</Download></div>
    {job && <section className="fx-archive fx-stack">
      <h3>Evidence ZIP · {label(job.status)}</h3>
      <code>{job.id}</code>
      {job.error_type && <p role="alert">{job.error_type}</p>}
      {job.status === 'completed' && <>
        <p>Eight members · Manifest, experiment, report and five portable artifacts. The waveform is separate.</p>
        <code>{job.sha256} · {job.size_bytes!.toLocaleString()} B</code>
        <Download name={'veriforge-'+job.id+'.zip'} load={signal => api.binary('/exports/'+job.id+'/download',
          'application/zip',{sha256:job.sha256!,size_bytes:job.size_bytes!},signal)}>Download evidence ZIP</Download>
        <Verify c={d} job={job} desk={{api}} profile="fifo"/>
      </>}
    </section>}
    <div className="fx-tree">
      <nav aria-label="Published files">{names.map(path => <button key={path} aria-pressed={name === path}
        onClick={() => {pick(path);setQuery('')}}>
        <Icon name={path === 'dump.vcd' ? 'fifo':'evidence'}/>{path}
      </button>)}</nav>
      {file && <div className="fx-stack">
        {name !== 'dump.vcd' && <input aria-label="Search file text" placeholder="Search file text"
          value={query} onChange={event => setQuery(event.target.value)}/>}
        <FileView key={file.artifact_id} api={api} id={id} file={file} query={query}/>
      </div>}
    </div>
    <details><summary>All registered file hashes · {list.length}</summary>
      <Facts rows={list.map(f => [f.path,f.sha256])}/>
    </details>
  </div>
}
