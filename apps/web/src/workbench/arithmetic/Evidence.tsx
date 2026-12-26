import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Download, Notice, useSaved } from '../execution/common'
import { Archive, FileView, route, useFiles } from '../execution/Evidence'
import { label, requireMatch, short, validID } from '../execution/model'
import { locationFor, useDesk } from './context'
import { byAttempt } from './api'
import type { Job } from './api'
import { attempt, cases, hashText, measured, sorted, title } from './model'
import type { Detail } from './model'
import { EdgeControl, Values } from './Pipeline'

function sampled(c:Detail) {
  const header = 'cycle,operation_index,reset,in_valid,a,b,expected_valid,expected_product,observed_valid,observed_product'
  const rows = c.stimulus.map((s,i) => {
    const p = c.expected[i],m = c.observed![i]
    return [i,s.operation_index,s.reset,s.valid,s.a,s.b,p.valid,p.product,m.valid,m.product]
      .map(v => typeof v === 'boolean' ? v ? 'True':'False' : v).join(',')
  })
  return [header,...rows,''].join('\r\n')
}

export function Evidence({c}:{c:Detail}) {
  const desk = useDesk()
  const {api} = desk
  const id = attempt(c)
  const files = useFiles(api,id)
  const [name,select] = useSaved('file.'+id,'arithmetic-trace.json',s => typeof s === 'string' && s.length <= 256)
  const [filter,set] = useState('')
  const [query,search] = useState('')
  const wave = files.data?.find(f => f.path === 'dump.vcd' && f.downloadable)
  const file = files.data?.find(f => f.path === name)
  if (files.error) return <Notice error={files.error} retry={files.refetch}/>
  if (!files.data) return <p role="status">Verifying the selected files…</p>
  return <>
    <div className="iv-actions">
      <Download name={id+'-samples.csv'} load={async signal => {
        const csv = sampled(c)
        return api.binary('/attempts/'+id+'/samples.csv','text/csv',{sha256:await hashText(csv),size_bytes:csv.length},signal)
      }}>Download sampled CSV</Download>
      {wave ? <Download name={id+'.vcd'} load={signal => api.binary(route(id,wave),'application/octet-stream',wave,signal)}>
        Download VCD</Download> : <p role="alert">Waveform unavailable. Check the saved artifacts.</p>}
    </div>
    <Archive desk={desk} c={c} profile="arithmetic"/>
    <h2>Attempt files</h2>
    <div className="fx-tree">
      <aside className="fx-stack">
        <input aria-label="Filter file names" placeholder="Filter file names" value={filter} onChange={e => set(e.target.value)}/>
        <nav aria-label="Attempt files">{files.data.filter(f => f.path.toLowerCase().includes(filter.toLowerCase())).map(f =>
          <button key={f.artifact_id} aria-pressed={f.path === name} onClick={() => {select(f.path); search('')}}>{f.path}</button>)}</nav>
      </aside>
      <div className="fx-stack">
        {file ? <>{file.downloadable && file !== wave && <input placeholder="Search file text" aria-label="Search file text"
          value={query} onChange={e => search(e.target.value)}/>}
          <FileView api={api} profile="arithmetic" id={id} file={file} query={query}/></> : <p>Choose a saved file.</p>}
      </div>
    </div>
  </>
}

export function Compare({c,job}:{c:Detail;job?:Job}) {
  const {api,open,records} = useDesk()
  const id = attempt(c)
  const choices = new Map<string,string>()
  if (c.source_attempt_id) choices.set(c.source_attempt_id,'Replay source')
  if (job) {
    choices.set(job.original,'Original parent')
    for (const row of job.cases) if (row.attempt && row.result) choices.set(row.attempt,row.ordinal+' · '+cases[row.ordinal-1][2])
  }
  for (const row of records) if (attempt(row) && !choices.has(attempt(row)) &&
    ['pass_within_scope','design_mismatch'].includes(row.verdict ?? '')) choices.set(attempt(row),title(row))
  choices.delete(id)
  const fallback = c.source_attempt_id ?? (job ? c.ordinal ? job.original : job.cases[1].result ? job.cases[1].attempt : null : null)
  const [selected,set] = useSaved('compare.'+id,fallback ?? '',s => validID(s) && s !== id)
  const [cursor,pick] = useState<number>()
  const query = useQuery({queryKey:['compare',id,selected],enabled:!!selected,queryFn:async ({signal}) => {
    const other = await byAttempt(api,selected,signal)
    requireMatch(measured(other))
    const pair = c.source_attempt_id === selected || c.original_attempt_id === selected ? [other,c] : [c,other]
    const [a,b] = pair
    const result = await api.compare(attempt(a),attempt(b),signal)
    const count = Math.max(a.stimulus.length,b.stimulus.length)
    const first = Array.from({length:count},(_,i) => i).find(i => sorted([a.expected[i],a.observed![i]]) !== sorted([b.expected[i],b.observed![i]]))
    requireMatch(result.first_difference === (first ?? null) && result.same_trace === (first === undefined) &&
      result.same_stimulus === (a.stimulus_sha256 === b.stimulus_sha256) &&
      result.same_signature === (sorted(a.attempts[0].result?.failure_signature) === sorted(b.attempts[0].result?.failure_signature)) &&
      (!result.reproduced || result.exact_replay && b.source_attempt_id === attempt(a) && a.verdict === b.verdict && result.same_trace &&
        result.same_stimulus && result.same_signature && result.same_environment && result.same_tools && result.same_release &&
        result.same_plan && result.same_source && result.same_contract && result.same_checker))
    return {pair,count,result}
  }})
  const data = query.data
  const edge = cursor ?? data?.result.first_difference ?? Math.min(6,c.stimulus.length-1)
  return <>
    <label className="fx-field">Compare with
      <select value={selected} onChange={e => {set(e.target.value);pick(undefined)}}>
        <option value="">Choose another checked attempt</option>
        {selected && !choices.has(selected) && <option value={selected}>Saved attempt · {short(selected)}</option>}
        {[...choices].map(([key,name]) => <option key={key} value={key}>{name} · {short(key)}</option>)}
      </select></label>
    {!selected ? <p>Choose a second attempt to compare the same edge on both sides.</p> :
      query.error ? <Notice error={query.error} retry={query.refetch}/> : !data ? <p role="status">Verifying both attempts…</p> : <>
        <div className="iv-row"><div><h2>{label(data.result.status)}</h2>
          <p>{data.result.exact_replay ? 'Exact replay · ' : ''}{data.result.same_stimulus ? 'Identical input bytes':'Different inputs · Aligned by edge only'}</p></div>
          <EdgeControl value={edge} max={data.count-1} pick={pick}/></div>
        {data.result.first_difference == null ? <strong>All {data.count} sampled outputs agree</strong> :
          <button className="iv-link" onClick={() => pick(data.result.first_difference!)}>First changed output · Edge {data.result.first_difference}</button>}
        <div className="fx-two">{data.pair.map((row,i) => <section className="iv-card fx-stack" key={row.id}>
          <div><p className="iv-kicker">{data.result.exact_replay ? i ? 'Replay':'Source' : i ? 'Right':'Left'} · Edge {edge}</p>
            <h3>{title(row)}</h3></div>
          <button className="iv-link" onClick={() => open(locationFor(row,undefined,row.job_id ?? undefined))}>Open {short(attempt(row))}</button>
          <strong>{label(row.verdict!)}</strong><Values c={row} i={edge}/>
        </section>)}</div>
        <div className="fx-checks">{Object.entries(data.result).filter(([k]) => k.startsWith('same_')).map(([k,v]) =>
          <div key={k} className={v ? 'iv-good':'iv-bad'}>{label(k.slice(5))} · {v ? 'Same':'Changed'}</div>)}</div>
      </>}
  </>
}
