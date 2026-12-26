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
import { EdgeControl } from './Channels'
import { ledger } from './ledger'
import { transactionText, Values } from './Transactions'

export function sampled(c:Detail) {
  const header = 'cycle,reset_n,aw_valid,aw_addr,aw_prot,w_valid,w_data,w_strb,b_ready,ar_valid,ar_addr,ar_prot,r_ready,aw_ready,w_ready,b_valid,b_resp,ar_ready,r_valid,r_data,r_resp,checked'
  const rows = c.stimulus.map((s,i) => {
    const m = c.observed![i]
    return [i,s.reset_n,s.aw_valid,s.aw_addr,s.aw_prot,s.w_valid,s.w_data,s.w_strb,s.b_ready,s.ar_valid,s.ar_addr,s.ar_prot,s.r_ready,
      m.aw_ready,m.w_ready,m.b_valid,m.b_resp,m.ar_ready,m.r_valid,m.r_data,m.r_resp,i < c.check!.checked_cycles].map(Number).join(',')
  })
  return [header,...rows,''].join('\r\n')
}

export function Evidence({c}:{c:Detail}) {
  const desk = useDesk()
  const {api} = desk
  const id = attempt(c)
  const files = useFiles(api,id)
  const [name,select] = useSaved('file.'+id,'observed.json',s => typeof s === 'string' && s.length <= 256)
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
    <Archive desk={desk} c={c} profile="axi_lite"/>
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
          <FileView api={api} profile="axi_lite" id={id} file={file} query={query}/></> : <p>Choose a saved file.</p>}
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
    ['pass_within_scope','design_mismatch','property_failure'].includes(row.verdict ?? '')) choices.set(attempt(row),title(row))
  choices.delete(id)
  const fallback = c.source_attempt_id ?? (job ? c.ordinal ? job.original : job.cases[1].result ? job.cases[1].attempt : null : null)
  const [selected,set] = useSaved('compare.'+id,fallback ?? '',s => validID(s) && s !== id)
  const [cursor,pick] = useState<number>()
  const [transaction,align] = useState<number>()
  const query = useQuery({queryKey:['compare',id,selected],enabled:!!selected,queryFn:async ({signal}) => {
    const other = await byAttempt(api,selected,signal)
    requireMatch(measured(other))
    const pair = c.source_attempt_id === selected || c.original_attempt_id === selected ? [other,c] : [c,other]
    const [a,b] = pair
    const result = await api.compare(attempt(a),attempt(b),signal) as Awaited<ReturnType<typeof api.compare>> & {
      same_check:boolean; same_vcd_samples:boolean
    }
    const count = Math.max(a.stimulus.length,b.stimulus.length)
    const first = Array.from({length:count},(_,i) => i).find(i => sorted(a.observed![i]) !== sorted(b.observed![i]))
    const left = a.attempts[0].result!, right = b.attempts[0].result!
    // The backend adds the simulator release after hashing environment.json.
    const sameRelease = a.release_id === b.release_id
    const sameEnvironment = sameRelease && left.identity!.environment_hash === right.identity!.environment_hash
    const exact = b.source_attempt_id === attempt(a) && a.id !== b.id && left.attempt_id !== right.attempt_id &&
      a.attempts[0].experiment_record_id !== b.attempts[0].experiment_record_id &&
      result.same_stimulus && result.same_environment && result.same_plan && result.same_source && result.same_contract && result.same_checker
    const reproduced = exact && result.same_check && result.same_vcd_samples && result.same_trace && result.same_signature &&
      result.same_tools && result.same_release && a.verdict === b.verdict
    const status = reproduced ? left.failure_signature ? 'defect_reproduced':'pass_reproduced' :
      result.same_stimulus && result.same_environment && !result.same_source ? 'variant_comparison':'different'
    requireMatch(result.same_check === (sorted(a.check) === sorted(b.check)) && typeof result.same_vcd_samples === 'boolean' &&
      result.same_plan === (a.plan_hash === b.plan_hash) && result.same_source === (a.identity.source_hash === b.identity.source_hash) &&
      result.same_contract === (a.identity.contract_hash === b.identity.contract_hash) && result.same_checker === (a.identity.checker_hash === b.identity.checker_hash) &&
      result.same_release === sameRelease && result.same_environment === sameEnvironment &&
      result.same_tools === (sorted(left.tool_versions) === sorted(right.tool_versions)) &&
      result.first_difference === (first ?? null) && result.same_trace === (first === undefined) &&
      result.same_stimulus === (a.stimulus_sha256 === b.stimulus_sha256) &&
      result.same_signature === (sorted(left.failure_signature) === sorted(right.failure_signature)) &&
      result.exact_replay === exact && result.reproduced === reproduced && result.status === status)
    const groups = pair.map(x => ledger(x).transactions)
    return {pair,count,result,groups,positions:Array.from({length:Math.max(...groups.map(x => x.length))},(_,i) => i)}
  }})
  const data = query.data
  const edge = cursor ?? data?.result.first_difference ?? Math.min(7,c.stimulus.length-1)
  return <>
    <label className="fx-field">Compare with
      <select value={selected} onChange={e => {set(e.target.value);pick(undefined);align(undefined)}}>
        <option value="">Choose another checked attempt</option>
        {selected && !choices.has(selected) && <option value={selected}>Saved attempt · {short(selected)}</option>}
        {[...choices].map(([key,name]) => <option key={key} value={key}>{name} · {short(key)}</option>)}
      </select></label>
    {!selected ? <p>Choose a second attempt to compare the same edge on both sides.</p> :
      query.error ? <Notice error={query.error} retry={query.refetch}/> : !data ? <p role="status">Verifying both attempts…</p> : <>
        <div className="iv-row"><div><h2>{label(data.result.status)}</h2>
          <p>{data.result.exact_replay ? 'Exact replay · ' : ''}{data.result.same_stimulus ? 'Identical input bytes':'Different inputs'}</p></div>
          <div className="iv-actions"><select aria-label="Compare by" value={transaction == null ? 'edge':'transaction'}
            onChange={e => align(e.target.value === 'edge' ? undefined:0)}>
            <option value="edge">By edge</option><option value="transaction" disabled={!data.positions.length}>By transaction</option>
          </select>
          {transaction == null ? <EdgeControl value={edge} max={data.count-1} pick={pick}/> :
            <select aria-label="Transaction number" value={transaction} onChange={e => align(+e.target.value)}>
              {data.positions.map(k => <option key={k} value={k}>Transaction {k+1}</option>)}</select>}</div></div>
        {data.result.first_difference == null ? <strong>All {data.count} sampled outputs agree</strong> :
          <button className="iv-link" onClick={() => {align(undefined);pick(data.result.first_difference!)}}>First changed output · Edge {data.result.first_difference}</button>}
        <div className="fx-two">{data.pair.map((row,i) => {
          const t = transaction == null ? undefined : data.groups[i][transaction]
          const position = transaction == null ? edge : t?.end ?? t?.reset ?? t?.start
          return <section className="iv-card fx-stack" key={row.id}>
          <div><p className="iv-kicker">{data.result.exact_replay ? i ? 'Replay':'Source' : i ? 'Right':'Left'} · {position == null ? 'Unpaired' : 'Edge '+position}</p>
            <h3>{title(row)}</h3></div>
          <button className="iv-link" onClick={() => open(locationFor(row,'Timing',row.job_id ?? (attempt(row) === job?.original ? job?.id:undefined)))}>Open {short(attempt(row))}</button>
          <strong>{label(row.verdict!)}</strong>
          {t && <p>{transactionText(t)} · {t.kind === 'Write' ? 'AW '+(t.aw ?? '—')+' / W '+(t.w ?? '—') : 'AR '+t.start}</p>}
          {position == null ? <p>No corresponding transaction.</p> : <Values c={row} i={position}/>}
        </section>})}</div>
        <div className="fx-checks">{Object.entries(data.result).filter(([k]) => k.startsWith('same_')).map(([k,v]) =>
          <div key={k} className={v ? 'iv-good':'iv-bad'}>{label(k.slice(5))} · {v ? 'Same':'Changed'}</div>)}</div>
      </>}
  </>
}
