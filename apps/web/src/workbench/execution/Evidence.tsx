import { useEffect, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Icon } from '../icons'
import { Facts } from '../views/shared'
import { Download, identity, Notice, OtherAttempt, useDesk, useOther, useSaved } from './common'
import { active, digest, label, requireMatch, short, validID } from './model'
import type { Artifact, Campaign, ExportJob, Verification } from './model'
import type { Desk } from './common'
import type { Client } from './api'
import { sha256 } from './api'

const sources = ['fifo.sv','contract.json','checker.py']
const review = [...sources,'observed.json','stimulus.json']
type ArchiveProfile = 'fifo' | 'arithmetic' | 'axi_lite'
const count = {fifo:'eight',arithmetic:'nine',axi_lite:'ten'}
const archiveMembers = (profile:ArchiveProfile) => ['manifest.json','experiment.json','REPORT.txt',...(profile === 'axi_lite' ?
  ['check.json','checker.py','checker-contracts.py','contract.json','observed.json','registers.sv','stimulus.json'] : profile === 'arithmetic' ?
  ['multiplier.sv','contract.json','checker.py','observed.json','stimulus.json','arithmetic-trace.json'] : review).map(x => 'artifacts/' + x)]
const messages = {
  matches_selected_export:'Matches selected export', unverified:'Internally consistent, origin unverified',
  different_attempt:'Different attempt', corrupt_or_unsupported:'Corrupt or unsupported',
}

export function useFiles(api:Client,id: string) {
  return useQuery({queryKey:['files',id],enabled:!!id,queryFn:async ({signal}) => {
    const list = await api.read<{attempt_id:string;items:Artifact[]}>('/attempts/' + id + '/artifacts',{signal})
    requireMatch(list.attempt_id === id && list.items.length <= 1000 &&
      list.items.every(f => validID(f.artifact_id) && digest(f.sha256) && Number.isInteger(f.size_bytes) && f.size_bytes >= 0) &&
      new Set(list.items.map(f => f.artifact_id)).size === list.items.length && new Set(list.items.map(f => f.path)).size === list.items.length)
    return list.items
  }})
}

export const route = (id: string,f: Artifact) => '/attempts/' + id + '/artifacts/' + f.artifact_id + '/download'
export function FileView({ api,id,file,query,profile="fifo" }: { api:Client;id:string;file:Artifact;query:string;profile?:ArchiveProfile }) {
  const preview = file.downloadable && archiveMembers(profile).includes('artifacts/' + file.path) && file.size_bytes <= 256*1024
  const text = useQuery({
    queryKey:['preview-file',id,file.artifact_id,file.sha256],enabled:preview,
    queryFn:async ({signal}) => {
      const raw = await api.binary(route(id,file),'application/octet-stream',file,signal)
      return new TextDecoder('utf-8',{fatal:true}).decode(await raw.arrayBuffer())
    },
  })
  const term = query.toLowerCase()
  const lines = text.data?.split('\n').map((line,i) => ({line,i})).filter(({line}) => line.toLowerCase().includes(term))
  return <div className="fx-stack">
    <div><h3>{file.path}</h3><small>Attempt {short(id)} · {file.artifact_id} · {file.size_bytes.toLocaleString()} B</small></div>
    <code>{file.sha256}</code>
    {!file.downloadable ? <p>Metadata only. This file is outside the approved download set.</p> :
      <Download key={id+file.artifact_id} name={id + '-' + file.path}
        load={signal => api.binary(route(id,file),'application/octet-stream',file,signal)}>
        {'Download ' + file.path}
      </Download>}
    {preview && (text.error ? <Notice error={text.error} retry={text.refetch}/> : !lines ? <p>Verifying preview…</p> :
      !lines.length ? <p>No matching lines.</p> : <pre tabIndex={0} aria-label={file.path + ' text'}>
        {lines.map(({line,i}) => (i+1) + '  ' + line).join('\n')}</pre>)}
    {file.downloadable && !preview && <p>Download only. Text previews are limited to reviewed files up to 256 KiB.</p>}
  </div>
}

type Props = { c:Campaign;source:boolean;selected:string;choose:(id:string)=>void }
export function Evidence({ c,source,selected,choose }: Props) {
  const id = identity(c)
  const desk = useDesk()
  const files = useFiles(desk.api,id)
  const [name,pick] = useSaved('file.'+source+'.'+id,source ? 'fifo.sv':'stimulus.json',x => typeof x === 'string' && x.length <= 512)
  const [filter,set] = useState('')
  const [search,query] = useState('')
  const [category,group] = useSaved('files.filter','all',x => ['all','download','metadata'].includes(x))
  const [compare,toggle] = useState(false)
  const pair = useOther(compare ? selected:'')
  const side = useFiles(desk.api,pair.data ? identity(pair.data):'')
  const visible = files.data?.filter(f => (source ? sources.includes(f.path) :
    (category === 'all' || f.downloadable === (category === 'download'))) && f.path.toLowerCase().includes(filter.toLowerCase()))
  const file = files.data?.find(f => f.path === name && (!source || sources.includes(f.path)))
  const other = side.data?.find(f => f.path === name)
  return <>
    {!source && <Archive c={c} desk={desk}/>}
    <div className="iv-row"><h2>{source ? 'Installed source and contract':'Attempt files'}</h2>
      <button aria-pressed={compare} onClick={() => toggle(!compare)}><Icon name="compare"/>{compare ? 'Close comparison':'Compare files'}</button></div>
    {source && <p>Effective RESET_BUG = {+(c.project_id === 'fifo_reset_bug')} · Checker source is shown as inert text.</p>}
    {files.error ? <Notice error={files.error} retry={files.refetch}/> : !visible ? <p>Reading file references…</p> :
      <div className="fx-tree">
        <aside className="fx-stack">
          <input aria-label="Filter file names" placeholder="Filter file names" value={filter} onChange={e => set(e.target.value)}/>
          {!source && <select aria-label="Filter file access" value={category} onChange={e => group(e.target.value)}>
            <option value="all">All files</option><option value="download">Downloadable</option><option value="metadata">Metadata only</option>
          </select>}
          <nav aria-label="Attempt files">{visible.map(f => <button key={f.artifact_id} aria-pressed={f.path === name} onClick={() => {pick(f.path);query('')}}>
            <Icon name={f.path.endsWith('.vcd') ? 'fifo':'evidence'} size={16}/>{f.path}</button>)}
            {!visible.length && <p>No matching files.</p>}</nav>
        </aside>
        <div className="fx-stack">
          {compare && <OtherAttempt selected={selected} set={choose} current={c}/>}
          {file && review.includes(file.path) && <input placeholder="Search text in selected file" aria-label="Search file text"
            value={search} onChange={e => query(e.target.value)}/>}
          {compare && other && file && <strong>{other.sha256 === file.sha256 ? 'Identical file bytes':'File contents differ'}</strong>}
          <div className={compare ? 'fx-two':''}>
            {file ? <FileView api={desk.api} id={id} file={file} query={search}/> : <p>The saved file is unavailable. Select another reference.</p>}
            {compare && (side.error || pair.error ? <Notice error={side.error ?? pair.error}/> :
              !selected ? <p>Choose a comparison attempt.</p> : other ? <FileView api={desk.api} id={selected} file={other} query={search}/> :
                <p>{side.data ? 'File missing on the other side.' : 'Loading comparison…'}</p>)}
          </div>
        </div>
      </div>}
  </>
}

type ArchiveRecord = {
  id:string; source_attempt_id:string|null
  attempts:{id:string;experiment_record_id:string;result?:{attempt_id:string}|null}[]
  job_id?:string|null; ordinal?:number|null
}
type ExportDesk = Pick<Desk,'api'|'scope'|'busy'|'mutate'>
export function Archive({ c,desk,profile="fifo" }: { c:ArchiveRecord;desk:ExportDesk;profile?:ArchiveProfile }) {
  const { api,mutate,busy,scope } = desk
  const members = archiveMembers(profile)
  const cache = useQueryClient()
  const id = c.attempts[0].id
  const [which,pick] = useSaved<string>('export.' + id,'',validID)
  function check(job: ExportJob) {
    requireMatch(job.attempt_id === id && validID(job.id) && (job.status !== 'completed' ||
      digest(job.sha256) && job.size_bytes != null && Number.isInteger(job.size_bytes) && job.size_bytes > 0))
    return job
  }
  const list = useQuery({queryKey:['exports',id],queryFn:async ({signal}) => {
    const rows = await api.read<{attempt_id:string;items:ExportJob[]}>('/attempts/' + id + '/exports',{signal})
    requireMatch(rows.attempt_id === id && new Set(rows.items.map(x => x.id)).size === rows.items.length)
    return rows.items.map(check)
  }})
  const jobs = list.data ?? []
  const selected = which || (jobs.length === 1 ? jobs[0].id : '')
  const detail = useQuery({queryKey:['export',id,selected],enabled:!!selected,queryFn:async ({signal}) => {
    const result = check(await api.read<ExportJob>('/exports/' + selected,{signal}))
    requireMatch(result.id === selected)
    return result
  },refetchInterval:q => active(q.state.data?.status ?? '') ? 1300 : false})
  const job = detail.data
  function submit(cancel?: ExportJob) {
    mutate(async () => {
      const path = cancel ? '/exports/' + cancel.id + '/cancel' : '/attempts/' + id + '/exports'
      const result = await api.submit<ExportJob>(path,{},x => {
        check(x)
        if (cancel) requireMatch(x.id === cancel.id)
      })
      cache.setQueryData(['export',id,result.id],result)
      pick(result.id)
    })
  }
  return <div className="fx-stack fx-archive">
    <div className="iv-row"><h2>Evidence bundle</h2>
      <button className="iv-primary" disabled={busy || active(job?.status ?? '') || scope.capabilities.export !== 'ready'}
        onClick={() => submit()}>Prepare evidence ZIP</button></div>
    <p>Attempt <code>{id}</code> · The bundle should contain {count[profile]} portable files. Download the sampled CSV or raw waveform separately.</p>
    {list.error && <Notice error={list.error} retry={list.refetch}/>}
    {!!(jobs.length || selected) && <label className="fx-field">Selected export
      <select value={selected} onChange={e => pick(e.target.value)}>
        <option value="">Choose an export</option>
        {selected && !jobs.some(j => j.id === selected) && <option value={selected}>{selected}</option>}
        {jobs.map(j => <option key={j.id} value={j.id}>{j.id} · {label(j.id === job?.id ? job.status : j.status)}</option>)}
      </select></label>}
    {detail.error ? <Notice error={detail.error} retry={detail.refetch}/> :
      job && <div key={job.id} className="fx-stack">
        <div className="iv-actions"><strong role="status">Export · {label(job.status)}</strong>
          {job.error_type && <span>{job.error_type}</span>}
          {active(job.status) && <button disabled={busy || scope.capabilities.queue === 'disabled'} onClick={() => submit(job)}>Cancel export</button>}</div>
        {job.status === 'completed' && <>
          <code>{job.sha256} · {job.size_bytes!.toLocaleString()} B</code>
          <details><summary>Expected archive contents · {members.length} members</summary>
            <ul>{members.map(n => <li key={n}><code>{n}</code></li>)}</ul></details>
          <Download name={'veriforge-' + job.id + '.zip'} load={signal => api.binary('/exports/' + job.id + '/download','application/zip',
            {sha256:job.sha256!,size_bytes:job.size_bytes!},signal)}>Download evidence bundle</Download>
          <Verify c={c} job={job} desk={desk} profile={profile}/>
        </>}
      </div>}
  </div>
}

export function Verify({ c,job,desk,profile }: { c:ArchiveRecord;job:ExportJob;desk:Pick<ExportDesk,'api'>;profile:ArchiveProfile }) {
  const { api } = desk
  const members = archiveMembers(profile)
  const controller = useRef<AbortController | null>(null)
  const [state,set] = useState<{busy?:boolean;message?:string;result?:Verification}>({})
  useEffect(() => () => controller.current?.abort(),[])
  async function verify(file: File) {
    controller.current?.abort()
    const request = new AbortController()
    controller.current = request
    if (file.size > 20 * 1024 * 1024 || !file.size) return set({message:'Corrupt or unsupported · Select a nonempty ZIP up to 20 MiB.'})
    set({busy:true})
    try {
      const hash = await sha256(await file.arrayBuffer())
      request.signal.throwIfAborted()
      const result = await api.read<Verification & {origin_workspace_id?:string}>('/exports/' + job.id + '/verify',
        {body:file.slice(0,file.size,'application/zip'),signal:request.signal})
      requireMatch(result.sha256 === hash && result.size_bytes === file.size && Object.hasOwn(messages,result.status))
      if (result.status === 'matches_selected_export') {
        const ids = result.manifest?.lineage as Record<string,unknown>
        const names = Object.keys(result.manifest?.members as object)
        requireMatch(ids?.attempt_id === c.attempts[0].id && ids.campaign_id === c.id && ids.export_id === job.id &&
          ids.parent_attempt_id === c.source_attempt_id && ids.runner_attempt_id === c.attempts[0].result?.attempt_id &&
          ids.experiment_record_id === c.attempts[0].experiment_record_id && names.length === members.length-1 &&
          members.slice(1).every(path => names.includes(path)) && file.size === job.size_bytes && hash === job.sha256)
        if (profile !== 'fifo') requireMatch(result.manifest?.schema_version === (profile === 'arithmetic' ? 'arithmetic-studies.v1' : 'axi-lite-studies.v1') &&
          !!result.origin_workspace_id && ids.workspace_id === result.origin_workspace_id &&
          ids.job_id === c.job_id && ids.ordinal === c.ordinal)
      }
      set({result})
    } catch { if (!request.signal.aborted) set({message:'Verification failed. Check local access and the selected file.'}) }
  }
  const result = state.result
  const lineage = result?.manifest?.lineage as Record<string,string|null> | undefined
  return <div className="fx-stack">
    <label className="fx-field">Verify local ZIP
      <input type="file" accept=".zip,application/zip" onChange={e => {
        const file = e.target.files?.[0]
        if (file) void verify(file)
      }}/></label>
    <small>The paired local service checks the file in memory. Nothing is imported or executed.</small>
    {state.busy && <p role="status">Checking member hashes, trace and origin…</p>}
    {state.message && <p role="alert">{state.message}</p>}
    {result && <><strong role="status" className={result.status === 'matches_selected_export' ? 'iv-ok':'iv-warn'}>{messages[result.status]}</strong>
      <Facts rows={[[ 'ZIP SHA-256',result.sha256],['Attempt in file',lineage?.attempt_id],['Export in file',lineage?.export_id]]}/>
      {profile !== 'fifo' && lineage?.workspace_id && <Facts rows={[[ 'Original workspace',lineage.workspace_id ]]}/>}
      {result.status === 'matches_selected_export' && <p>Verified all {count[profile]} members, file hashes and selected attempt identity.</p>}
      {result.manifest && <details><summary>Manifest and file hashes in this ZIP</summary><pre tabIndex={0}>{JSON.stringify(result.manifest,null,2)}</pre></details>}</>}
  </div>
}
