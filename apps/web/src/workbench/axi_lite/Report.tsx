import { useEffect, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Overlay } from '../Controls'
import { Icon } from '../icons'
import { Facts } from '../views/shared'
import { Download, Notice } from '../execution/common'
import { label, requireMatch, runnable, short } from '../execution/model'
import { checkedReport, checkJob } from './api'
import type { Job } from './api'
import { cases } from './model'
import type { Detail } from './model'
import { casePage, jobPage, locationFor, useDesk } from './context'
import { Diff } from './Candidate'

export function Clock({start,deadline}:{start:string;deadline?:string}) {
  const [now,tick] = useState(Date.now)
  useEffect(() => {
    const timer = setInterval(() => tick(Date.now()),1000)
    return () => clearInterval(timer)
  },[])
  const elapsed = Math.max(0,Math.floor((now-Date.parse(start))/1000))
  const left = deadline && Math.max(0,Math.floor((Date.parse(deadline)-now)/1000))
  return <span>{elapsed} s elapsed {deadline && '· '+left+' s to deadline'}</span>
}

export function CaseSelector({job,c,parent}:{job:Job;c:Detail;parent:Detail}) {
  const {open} = useDesk()
  return <div className="ar-sticky iv-row">
    <select aria-label="Select repair case" value={c.ordinal ?? 0}
      onChange={e => open(+e.target.value ? casePage(job,+e.target.value-1):locationFor(parent,undefined,job.id))}>
      <option value={0}>Original parent</option>
      {job.cases.map((row,i) => <option key={row.id} value={row.ordinal} disabled={!row.attempt}>
        {row.ordinal} · {cases[i][2]} · {label(row.verdict ?? row.execution)}</option>)}
    </select>
    <div className="iv-actions">
      <button className="iv-link" onClick={() => open(jobPage(parent,job.id))}>Seven checks</button>
      {job.reportReady && <button className="iv-link" onClick={() => open(jobPage(parent,job.id,true))}>Report</button>}
    </div>
  </div>
}

function Rows({job}:{job:Job}) {
  const {open} = useDesk()
  return <div className="ar-list">
    {job.cases.map((row,i) => <div key={row.id} className="ar-case" data-live={job.active === row.id && job.state === 'active'}>
      <div><span className="iv-kicker">{row.ordinal} · {row.role} · MUTANT {i ? 0:2}</span>
        <h3>{cases[i][2]}</h3>
        {row.attempt && <button className="iv-link" onClick={() => open(casePage(job,i))}>Attempt {short(row.attempt)} <Icon name="arrow" size={14}/></button>}
      </div>
      <div><p className="iv-kicker">Execution</p><strong>{label(row.execution)}</strong>
        {row.result && <p>{row.result.cycles} sampled · {row.result.failure ? row.result.failure.cycle+1:row.result.cycles} checked<br/>{row.result.seconds.toFixed(2)} s</p>}</div>
      <div><p className="iv-kicker">Design</p>
        <strong className={row.verdict === 'design_mismatch' || row.verdict === 'property_failure' ? 'iv-warn':row.verdict === 'pass_within_scope' ? 'iv-ok':''}>
          {['design_mismatch','property_failure','pass_within_scope'].includes(row.verdict ?? '') ? label(row.verdict!) : 'No verdict'}</strong>
        {row.result?.failure && <p>Edge {row.result.failure.cycle} · {row.result.failure.expected} ≠ {row.result.failure.observed}</p>}
        {row.verdict && !row.result && <p>{['design_mismatch','property_failure','pass_within_scope'].includes(row.verdict)
          ? (job.state === 'active' && row.state === 'queued' ? 'Verifying evidence…':'Evidence not accepted')
          :label(row.verdict)}</p>}</div>
      <div>{row.result ? <button onClick={() => open(casePage(job,i,'Evidence'))}>Evidence</button> :
        <span>{row.state === 'queued' ? 'Awaiting check':label(row.state)}</span>}</div>
    </div>)}
  </div>
}

export function Checks({job,parent}:{job:Job;parent:Detail}) {
  const {open,scope,busy,api,mutate} = useDesk()
  const [confirm,set] = useState(false)
  const active = job.state === 'active'
  const completed = job.cases.filter(r => r.state === 'completed').length
  function cancel() {
    set(false)
    mutate(async () => {
      await api.submit('/repairs/'+job.id+'/cancel',{},raw => {
        requireMatch(checkJob(raw,job.original,job.id,job).state !== 'active')
      })
    })
  }
  return <>
    <div className="iv-row"><div>
      <p className="iv-kicker">Repair {short(job.id)}</p>
      <h2 role="status">{completed} of 7 checks complete · {label(job.state)}</h2>
      <p>Started {new Date(job.created_at).toLocaleString()} · {active ? <Clock start={job.created_at} deadline={job.deadline}/> :
        'Updated '+new Date(job.updated_at).toLocaleString()}</p>
    </div>
      {active && <button disabled={busy || scope.capabilities.queue === 'disabled'} onClick={() => set(true)}>Cancel repair</button>}
      {job.reportReady && <button className="iv-primary" onClick={() => open(jobPage(parent,job.id,true))}>Open report <Icon name="arrow"/></button>}
    </div>
    <p>204 edges reserved · 28 MiB · 120 s native limit per simulation · {active ? 'Polling every 2 seconds.' : 'No further checks queued.'}</p>
    {job.reason && <div className="fx-strip">{label(job.reason)}. {job.reportReady ? 'Open the report to verify the disposition and review the configuration.' : 'No report available yet.'}</div>}
    <Rows job={job}/>
    {confirm && <Overlay mode="confirm" label="Cancel repair?" dismiss={() => set(false)}>
      <div className="vf-settings"><p>Stop the active check and block the remaining cases. Saved evidence stays available. No automatic retry.</p>
        <button disabled={!active || busy} onClick={cancel}>Confirm cancellation</button></div></Overlay>}
  </>
}

export function Report({job}:{job:Job}) {
  const {api,busy,scope,mutate,open} = useDesk()
  const report = useQuery({queryKey:['report',job.id,job.reportHash],queryFn:({signal}) => checkedReport(api,job,signal)})
  const [decision,set] = useState<'accept'|'reject'>()
  const data = report.data
  if (report.error) return <><Notice error={report.error} retry={report.refetch}/>
    <p>Report verification failed. Review the saved job and evidence. Configuration decisions are blocked.</p></>
  if (!data) return <p role="status">Verifying the report hash and published attempts…</p>
  const {candidate,parent,sha256} = data
  const validated = candidate?.status === 'validated_under_checks'
  const failed = candidate?.status === 'failed_under_checks'
  const permitted = runnable(scope) && parent.release_id === scope.release_id
  function decide(choice:'accept'|'reject') {
    set(undefined)
    mutate(async () => {
      await api.submit('/repairs/'+job.id+'/decision',{decision:choice,report_hash:sha256},value => {
        const next = checkJob(value,job.original,job.id,job)
        requireMatch(next.decisions.some(d => d.decision === choice && d.report_hash === sha256))
      })
    })
  }
  return <>
    <div className="iv-row">
      <div><p className="iv-kicker">Verified report · {short(job.id)}</p>
        <h2 className={validated ? 'iv-ok' : 'iv-warn'}>{validated ? 'Validated under checks' : failed ? 'Failed under checks':'Repair inconclusive'}</h2>
        <p>Execution · {label(job.state)} · {job.cases.filter(x => x.result).length} checked results</p></div>
      <Download name={'repair-'+job.id+'.json'} load={async signal => {
        const verified = await checkedReport(api,job,signal)
        return new Blob([verified.canonical],{type:'application/json'})
      }}>Download report JSON</Download>
    </div>
    <p>{validated ? 'The original discrepancy reproduced and all six byte-strobe checks passed. This result covers only this configuration and these inputs.' :
      failed ? 'At least one candidate check exposed a design discrepancy. Review the affected cases before rejecting the configuration.' :
      'The recorded checks could not establish a repair. Review the execution history. '+label(job.reason ?? job.state)}</p>
    <Facts rows={[[ 'Report SHA-256',sha256],['Parent attempt',job.original]]}/>
    <div className="ar-action fx-stack">
      <div><h3>Configuration review</h3><p>A decision adds an event to this report. RTL, checker and recorded results stay unchanged.</p></div>
      {job.decisions.map((d,i) => <strong key={i} role="status">{d.decision === 'accept' ? 'Accepted':'Rejected'} · {new Date(d.created_at).toLocaleString()}</strong>)}
      {permitted ? <div className="iv-actions">
        <button disabled={busy || !validated || report.isFetching} className="iv-primary" onClick={() => set('accept')}>Accept configuration</button>
        <button disabled={busy || report.isFetching} onClick={() => set('reject')}>Reject configuration</button>
      </div> : <p>Enable execution on the matching release to record a decision.</p>}
    </div>
    <div className="iv-row"><h2>Recorded checks</h2>
      <button onClick={() => open(locationFor(parent,undefined,job.id))}>Open original parent</button></div>
    {job.cases[1].result && <div className="iv-actions">
      <button onClick={() => open(casePage(job,1,'Compare'))}>Compare corrected witness</button>
      <button onClick={() => open(locationFor(parent,'Evidence',job.id))}>Parent evidence</button>
      <button onClick={() => open(casePage(job,1,'Evidence'))}>Corrected evidence</button>
    </div>}
    <Rows job={job}/>
    <details className="fx-disclose"><summary>Coverage and limitations</summary>
      <p>One outstanding read and one write, 32-bit words, four aligned registers and bounded stalls. The register regression exercises both write orders, all 16 masks, collisions, SLVERR, backpressure and reset.</p>
      <p>The stalled-response case has no readback. The regression does not read every mapped register immediately after invalid writes. No claim of exhaustive protocol coverage.</p>
      {data.checked.map(c => <p key={c.id}>Case {c.ordinal} · {c.check!.checked_cycles} checked of {c.stimulus.length} sampled · {cases[c.ordinal!-1][3]}</p>)}
    </details>
    <Diff p={parent}/>
    {candidate && <details><summary>Recorded configuration diff</summary><pre tabIndex={0}>{candidate.configurationDiff}</pre></details>}
    <details><summary>Provenance and limits</summary><Facts rows={[
      ['Job',job.id],['Original result',job.originalHash],['Candidate',job.candidate],['Source review',candidate?.reviewHash],
      ['Checker',parent.identity.checker_hash],['Contract',parent.identity.contract_hash],['Source',parent.identity.source_hash],
      ['Candidate source',candidate?.sources?.candidate.identityHash],['Input',parent.stimulus_sha256],
      ['Suite',job.suite],['Request',job.requestHash],['Policy',job.policyHash],['Release',parent.release_id],
      ['Deadline',new Date(job.deadline).toLocaleString()],['Reservation','204 edges · 28 MiB · 2,100 s'],
      ['Cleanup',label(job.cleanup)],['Physical cleanup verified','False'],['Operational acceptance','False'],
    ]}/></details>
    <p>Physical cleanup and operational acceptance require separate records.</p>
    {decision && <Overlay mode="confirm" label={label(decision)+' configuration?'} dismiss={() => set(undefined)}>
      <div className="vf-settings"><Facts rows={[[ 'Report SHA-256',sha256]]}/>
        <p>Save this decision permanently for the reviewed byte-strobe configuration.</p>
        <button disabled={busy || !permitted || decision === 'accept' && !validated} onClick={() => decide(decision)}>Confirm {decision === 'accept' ? 'acceptance':'rejection'}</button>
      </div></Overlay>}
  </>
}
