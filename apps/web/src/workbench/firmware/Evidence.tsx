import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Facts } from '../views/shared'
import { Download, Notice } from '../execution/common'
import type { Client } from '../execution/api'
import { download, filename } from './api'
import { file, hex, names } from './model'
import type { Artifact, Job, Slot } from './model'

type Context = {api:Client;job:Job}
export function Save({api,job,item,children}:{item:Artifact;children:string} & Context) {
  return <Download name={filename(item)} load={signal => download(api,job,item,signal)}>{children}</Download>
}
export function FileFacts({item}:{item:Artifact}) {
  return <Facts rows={[['File',item.path],['Artifact ID',item.id],['Size',item.size.toLocaleString()+' bytes'],['SHA-256',item.sha256]]}/>
}

export function PreviewBytes({api,job,item}:Context & {item:Artifact}) {
  const [cursor,pick] = useState(0)
  const preview = useQuery({queryKey:['bytes',job.id,item.id,item.sha256],queryFn:async ({signal}) => {
    const blob = await download(api,job,item,signal)
    return new Uint8Array(await blob.arrayBuffer())
  }})
  const bytes = preview.data
  if (preview.error) return <Notice error={preview.error} retry={preview.refetch}/>
  if (!bytes) return <p role="status">Verifying bytes…</p>
  if (!bytes.length) return <p role="status">SHA-256 verified · Empty file (0 bytes). No bytes to inspect.</p>
  const offset = Math.floor(cursor/128)*128
  return <div className="fx-stack">
    <div className="iv-actions">
      <label>Byte offset <input type="number" min={0} max={bytes.length-1} value={cursor}
        onChange={e => {const n=e.target.valueAsNumber;if (Number.isInteger(n) && n >= 0 && n < bytes.length) pick(n)}}/></label>
      <button disabled={!offset} onClick={() => pick(offset-128)}>Previous bytes</button>
      <button disabled={offset+128 >= bytes.length} onClick={() => pick(offset+128)}>Next bytes</button></div>
    <p role="status">SHA-256 verified · Offset {hex(cursor)} · Value {hex(bytes[cursor],2)}</p>
    <div className="iv-scroll" role="region" aria-label="Hexadecimal bytes" tabIndex={0}>
      <table className="iv-table"><thead><tr><th scope="col">Offset</th>
        {Array.from({length:16},(_,i) => <th scope="col" key={i}>{i.toString(16)}</th>)}</tr></thead>
        <tbody>{Array.from({length:Math.min(8,Math.ceil((bytes.length-offset)/16))},(_,j) => {
          const base = offset+j*16
          return <tr key={base}><th scope="row">{hex(base,4)}</th>
            {Array.from(bytes.slice(base,base+16),(v,i) => <td key={i}>
              <button className="iv-link" aria-label={'Byte '+(base+i)+' '+hex(v,2)} aria-pressed={cursor === base+i}
                onClick={() => pick(base+i)}>{hex(v,2).slice(2)}</button></td>)}</tr>
        })}</tbody></table>
    </div>
  </div>
}
export function PreviewText({api,job,item}:Context & {item:Artifact}) {
  const preview = useQuery({queryKey:['text',job.id,item.id,item.sha256],queryFn:async ({signal}) => {
    const blob = await download(api,job,item,signal)
    return new TextDecoder('utf-8',{fatal:true}).decode(await blob.arrayBuffer())
  }})
  return preview.error ? <Notice error={preview.error} retry={preview.refetch}/> :
    preview.data === undefined ? <p role="status">Verifying bytes…</p> : <><p role="status">SHA-256 verified · {item.path}</p><pre tabIndex={0}>{preview.data || 'Empty file'}</pre></>
}
export function Evidence({api,job,slot}:Context & {slot:Slot}) {
  const [scope,setScope] = useState<string>(slot.case)
  const [query,filter] = useState('')
  const [choice,pick] = useState('')
  const [inspect,show] = useState('')
  const [report,read] = useState(false)
  const members = job.artifacts.filter(a => a.path !== 'export.zip')
  const files = members.filter(a => (scope === 'all' || a.case === scope || (!a.case && scope === 'job')) &&
    a.path.toLowerCase().includes(query.toLowerCase().trim()))
  const selected = files.find(a => a.id === choice) ?? files[0]
  return <section className="fx-stack">
    <div><h2>Immutable report and archive</h2><p>{members.length} ZIP members · Includes the report and manifest.
      Report and manifest verified. Each download checks its registered size and SHA-256 before saving.</p></div>
    <div className="fx-two">{['report.json','export.zip'].map(path => {
      const item = file(job,path)
      return <div className="iv-card fx-stack" key={path}><FileFacts item={item}/>
        <Save api={api} job={job} item={item}>{path === 'report.json' ? 'Download report':'Download ZIP'}</Save></div>
    })}</div>
    <details className="fx-disclose" onToggle={e => read(e.currentTarget.open)}><summary>Open immutable report</summary>
      {report && <PreviewText api={api} job={job} item={file(job,'report.json')}/>}</details>
    <h3>Archive members</h3>
    <div className="iv-actions"><select aria-label="Evidence scope" value={scope} onChange={e => {setScope(e.target.value);pick('')}}>
      <option value="all">All members</option><option value="job">Report and manifest</option>
      {job.cases.map(c => <option key={c.case} value={c.case}>{names[c.case]}</option>)}</select>
      <input type="search" placeholder="Filter by filename" aria-label="Filter by filename" value={query} onChange={e => filter(e.target.value)}/>
      <span>{files.length} files</span></div>
    {selected ? <>
      <select aria-label="Archive member" value={selected.id} onChange={e => pick(e.target.value)}>
        {files.map(a => <option key={a.id} value={a.id}>{a.path}</option>)}</select>
      <FileFacts item={selected}/>
      <div className="iv-actions"><Save api={api} job={job} item={selected} key={selected.id}>Download selected file</Save>
        {/\.(elf|o|bin)$/.test(selected.path) ? <button onClick={() => show(inspect === selected.id ? '':selected.id)}>{inspect === selected.id ? 'Close preview':'Inspect bytes'}</button> : selected.size <= 1024*1024 &&
          <button onClick={() => show(inspect === selected.id ? '':selected.id)}>{inspect === selected.id ? 'Close preview':'Preview verified text'}</button>}</div>
      {inspect === selected.id && (/\.(elf|o|bin)$/.test(selected.path) ? <PreviewBytes key={selected.id} api={api} job={job} item={selected}/> : <PreviewText api={api} job={job} item={selected}/>)}
    </> : <p>No matching files. <button onClick={() => {filter('');setScope('all')}}>Show all members</button></p>}
  </section>
}
