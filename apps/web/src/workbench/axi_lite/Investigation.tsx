import { useEffect, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Overlay } from '../Controls'
import { Facts, Icon, Verdict } from '../views/shared'
import { Notice, useSaved } from '../execution/common'
import { active, label, requireMatch, runnable, short } from '../execution/model'
import { byAttempt, verifiedJob } from './api'
import type { Job } from './api'
import { home, jobPage, locationFor, useDesk } from './context'
import type { Page, Panel } from './context'
import { attempt, cases, checkDetail, measured, original, plans, title } from './model'
import type { Detail, Summary } from './model'
import { Candidate, Inputs, Source } from './Candidate'
import { CaseSelector, Checks, Clock, Report } from './Report'
import { Channels } from './Channels'
import { Transactions } from './Transactions'
import { hex, ledger } from './ledger'
import { Compare, Evidence } from './Evidence'

const evidenceAdvice = {
  missing:'Published evidence is missing. Check the workspace storage in the launcher and restore the matching backup before reopening this attempt.',
  damaged:'Evidence verification failed. The files or their recorded identities could not be verified. Preserve the current workspace and check a known-good backup.',
  unpublished:'Evidence was not published. Partial output may be quarantined. Check the execution events and launcher status before starting a fresh investigation.',
}

export function Outcome({c}:{c:Summary}) {
  return <div className="iv-actions"><span>{label(c.execution_status)}</span>
    {c.execution_status === 'completed' && c.verdict === 'property_failure' ? <span className="iv-badge iv-bad">Property failure</span> :
    c.execution_status === 'completed' && ['design_mismatch','pass_within_scope'].includes(c.verdict ?? '') ?
      <Verdict mismatch={c.verdict === 'design_mismatch'}/> :
      <span className="iv-badge">{c.verdict ? label(c.verdict)+' · ':''}No design verdict</span>}</div>
}

export function Investigation({page}:{page:Page}) {
  const {api,scope,open} = useDesk()
  const query = useQuery({
    queryKey:['campaign',page.id,page.attempt,scope.capabilities.simulation],
    queryFn:async ({signal}) => checkDetail(await api.read<Detail>('/campaigns/'+page.id,{signal}),page.id,page.attempt),
    refetchInterval:q => active(q.state.data?.execution_status ?? '') ? 1500 : false,
  })
  if (query.error) return <><Notice error={query.error} retry={query.refetch}/><button onClick={() => open(home)}>View history</button></>
  if (!query.data) return <p role="status">Verifying the selected investigation…</p>
  return <Study key={(attempt(query.data) ?? query.data.id)+'.'+measured(query.data)} c={query.data} page={page}/>
}

function Study({c,page}:{c:Detail;page:Page}) {
  const {api,scope,open,busy,mutate,records,client} = useDesk()
  const a = c.attempts[0], r = a?.result, sig = r?.failure_signature
  const [confirm,set] = useState<'replay'|'cancel'>()
  const live = active(c.execution_status), checked = measured(c), draft = c.execution_status === 'draft' && !c.job_id
  const enabled = runnable(scope) && c.release_id === scope.release_id
  const jobID = c.evidence_unavailable ? null : page.job ?? c.job_id
  const parentID = c.original_attempt_id ?? attempt(c)
  const jobKey = ['job',parentID,jobID]
  const related = records.find(row => row.id === c.id)?.jobs ?? []
  const list = useQuery({
    queryKey:jobKey,enabled:!!jobID,
    queryFn:async ({signal}) => {
      requireMatch(jobID && parentID && (!c.job_id || jobID === c.job_id))
      const job = await verifiedJob(await api.read('/repairs/'+jobID,{signal,expectedStatus:200}),parentID,jobID,client.getQueryData<Job>(jobKey))
      if (c.job_id) {
        const row = job.cases[c.ordinal!-1]
        requireMatch(row.attempt === attempt(c) && row.campaign === c.id && row.experiment === a.experiment_record_id &&
          row.planHash === c.plan_hash && (!row.result || live || row.result.attempt === r?.attempt_id))
      }
      return job
    },refetchInterval:q => q.state.data?.state === 'active' ? 2000:false,
  })
  const job = list.data
  const parent = useQuery({queryKey:['parent',parentID],enabled:!!jobID && !!c.job_id,queryFn:({signal}) => byAttempt(api,parentID,signal)})
  const originalStudy = c.job_id ? parent.data : c
  const [edge,pick] = useSaved('edge.'+(attempt(c) ?? c.id)+'.'+c.execution_status,sig?.first_cycle ?? ([plans[1],plans[2],plans[3]].includes(c.plan_hash) ? 7 : 0),
    i => Number.isInteger(i) && !!c.stimulus[i])
  useEffect(() => {
    if (!live) void client.invalidateQueries({queryKey:['records']})
  },[live,client,job?.state])
  const command = (action:'start'|'replay'|'cancel') => {
    set(undefined)
    const replay = action === 'replay'
    const path = replay ? '/attempts/'+a.id+'/replay' : '/campaigns/'+c.id+'/'+action
    mutate(async () => {
      const next = await api.submit<Detail>(path,{},async saved => {
        await checkDetail(saved,replay ? undefined:c.id,action === 'cancel' ? a?.id:undefined)
        requireMatch(saved.plan_hash === c.plan_hash && saved.stimulus_sha256 === c.stimulus_sha256 &&
          saved.attempts.length === 1 && !saved.job_id)
        if (replay) requireMatch(saved.id !== c.id && attempt(saved) !== a.id && saved.source_attempt_id === a.id)
      })
      open(locationFor(next))
    })
  }
  if (list.error || parent.error) return <><Notice error={list.error ?? parent.error} retry={() => {
    if (list.error) void list.refetch()
    if (parent.error) void parent.refetch()
  }}/><button onClick={() => open(home)}>View history</button></>
  if (jobID && (!job || !originalStudy)) return <p role="status">Binding the repair and parent attempt…</p>
  const blocked = c.evidence_state === 'verified' || c.evidence_state === 'none' ? null : evidenceAdvice[c.evidence_state]
  const panel = blocked && !['Inputs','Source','Identity'].includes(page.panel ?? '') ? 'Events' :
    page.panel ?? (checked ? c.source_attempt_id ? 'Compare':'Timing' : draft ? 'Inputs':'Events')
  const show = (view:Panel) => open(locationFor(c,view,jobID ?? undefined))
  const available:Panel[] = ['Inputs','Source','Events','Identity']
  if (checked) available.splice(0,0,'Timing','Transactions','Compare','Evidence')
  const canReview = checked && c.repair_ready && !c.job_id && !c.source_attempt_id
  const repairView = ['Checks','Report','Correction'].includes(panel)
  const nextJob = related[0]
  const read = checked && sig?.failure_class === 'axil.read_value' ? ledger(c).rows[sig.first_cycle].response : undefined
  const pin = read && sig ? c.observed![sig.first_cycle] : undefined
  return <>
    {!blocked && job && originalStudy && <CaseSelector job={job} parent={originalStudy} c={c}/>}
    <div className="iv-row iv-title">
      <div><p className="iv-kicker">RTL / AXI-Lite registers / {c.ordinal ? 'Case '+c.ordinal : draft ? 'Saved draft' : c.source_attempt_id ? 'Replay' : 'Original'}</p>
        <div className="iv-headline"><h1>{panel === 'Report' ? 'Repair report' : panel === 'Checks' ? 'Seven checks' :
          panel === 'Correction' ? 'Review correction' : c.ordinal ? cases[c.ordinal-1][2] : title(c)}</h1>
          {!repairView && <Outcome c={c}/>}</div>
        <p>{c.ordinal ? title(c)+' · ' : ''}{c.stimulus.length} {checked ? 'sampled · '+c.check!.checked_cycles+' checked' : 'planned edges'} · {a ? 'Attempt':'Campaign'} <code>{short(a?.id ?? c.id)}</code> · Input <code>{short(c.stimulus_sha256)}</code></p>
      </div>
      <div className="iv-actions">
        {blocked ? <button onClick={() => open(home)}>View history</button> :
          repairView ? <button onClick={() => open(locationFor(c))}>Back to investigation</button> : <>
          {draft && <button className="iv-primary" disabled={busy || !enabled} onClick={() => command('start')}>
            {c.project_id === original ? 'Run original':'Run reference'} <Icon name="arrow"/></button>}
          {plans.slice(0,2).includes(c.plan_hash) && !c.job_id &&
            <button disabled={busy} onClick={() => open({id:'new',copy:c.project_id})}>Duplicate</button>}
          {live && !c.job_id && <button disabled={busy || scope.capabilities.queue === 'disabled'} onClick={() => set('cancel')}>Cancel run</button>}
          {checked && <button disabled={busy || !enabled || !c.replay_ready} onClick={() => set('replay')}>Replay exact stimulus</button>}
          {canReview && !related.some(j => j.execution_status === 'active') &&
            <button className={nextJob ? '':'iv-primary'} disabled={busy || !enabled} onClick={() => open(locationFor(c,'Correction'))}>Review correction</button>}
          {!job && nextJob && <button className="iv-primary" onClick={() => open(jobPage(c,nextJob.job_id,nextJob.report_ready))}>
            {nextJob.report_ready ? 'Open report':'Seven checks'}</button>}
        </>}
      </div>
    </div>
    {blocked && <div className="fx-notice" role="alert">{blocked} Timing, replay, repair and downloads are blocked.</div>}
    {c.release_id !== scope.release_id && <p className="fx-notice">The release changed. Review the recorded study or create a fresh draft.</p>}
    {checked && c.replay_reason && (runnable(scope) || c.replay_reason !== scope.reason) &&
      <p className="fx-strip">{c.replay_reason}</p>}
    {repairView ? <section className="fx-stack fx-panel">
      {panel === 'Correction' && canReview ? <Candidate c={c}/> :
        job && originalStudy && panel === 'Checks' ? <Checks job={job} parent={originalStudy}/> :
        job?.reportReady && panel === 'Report' ? <Report key={job.id} job={job}/> :
          <p role="alert">This repair view is unavailable. Check execution access and the saved job status.</p>}
    </section> : <>
      {checked && sig && <div className="fx-find"><button className="iv-link" onClick={() => {pick(sig.first_cycle);show('Timing')}}>
        <Icon name="warn"/>First {c.verdict === 'property_failure' ? 'property failure':'mismatch'} · Edge {sig.first_cycle} · {sig.requirement_id} / {sig.failure_class} · {read && pin && pin.r_resp === read.resp ?
          'Expected 0x'+hex(read.data)+', observed 0x'+hex(pin.r_data) : 'Expected '+sig.expected+', observed '+sig.observed}
      </button></div>}
      <div className="iv-nav"><div role="tablist" aria-label="Investigation sections">
        {available.map((name,i) => <button role="tab" className="iv-link" key={name} aria-selected={name === panel} aria-controls="study-panel"
          tabIndex={name === panel || (!available.includes(panel) && i === 0) ? 0:-1}
          onKeyDown={e => {
            const n = available.length
            const next:Record<string,number> = {Home:0,End:n-1,ArrowLeft:(i+n-1)%n,ArrowRight:(i+1)%n}
            if (Object.hasOwn(next,e.key)) {e.preventDefault();e.currentTarget.parentElement?.querySelectorAll('button')[next[e.key]].focus()}
          }} onClick={() => show(name)}>{name}</button>)}
      </div></div>
      <section className="fx-stack fx-panel" role="tabpanel" id="study-panel" aria-label={panel}>
        {!available.includes(panel) ? <p role="alert">This view is unavailable. Select a supported section.</p> :
          panel === 'Timing' ? <Channels c={c} edge={edge} pick={pick} source={() => show('Source')} transactions={() => show('Transactions')}/> :
          panel === 'Transactions' ? <Transactions c={c} edge={edge} go={i => {pick(i);show('Timing')}}/> :
          panel === 'Inputs' ? <Inputs p={c}/> :
          panel === 'Source' ? <Source p={c}/> :
          panel === 'Compare' ? <Compare c={c} job={job}/> :
          panel === 'Evidence' ? <Evidence c={c}/> :
          panel === 'Events' ? <Events c={c}/> : <Identity c={c}/>}
      </section>
    </>}
    {confirm && <Overlay mode="confirm" label={confirm === 'replay' ? 'Replay exact stimulus':'Cancel this run?'} dismiss={() => set(undefined)}>
      <div className="vf-settings"><Facts rows={[[ 'Source attempt',a.id],['Stimulus SHA-256',c.stimulus_sha256]]}/>
        {confirm === 'replay' ? <><p>Run one new linked attempt from {c.stimulus_size} saved bytes. Preserve the original study and repair cases.</p>
          <p>120 s native limit · 4 MiB · Same installed simulator</p>
          <button className="primary" disabled={busy || !enabled || !c.replay_ready} onClick={() => command('replay')}>Confirm replay</button></> :
          <><p>A completed result will be preserved.</p><button disabled={!live || busy || scope.capabilities.queue === 'disabled'} onClick={() => command('cancel')}>Confirm cancellation</button></>}
      </div></Overlay>}
  </>
}

function Events({c}:{c:Detail}) {
  const {api,records,open} = useDesk()
  const a = c.attempts[0],live = active(c.execution_status)
  const events = useQuery({queryKey:['events',c.id,c.execution_status],queryFn:({signal}) => api.events(c.id,signal),
    refetchInterval:live ? 1500 : false})
  const launch = events.data?.find(x => x.kind === 'attempt.queued')
  const current = events.data?.at(-1)?.kind
  const status = current === 'attempt.checking' ? 'Checking evidence' : label(c.execution_status)
  return <>
    <div className="iv-row"><h2>Execution history</h2>{live && <Clock start={launch?.created_at ?? a?.created_at ?? c.updated_at}/>}</div>
    <p role="status">{live ? status+' · Polling every 1.5 seconds. The 120 s native budget starts inside the worker.' :
      measured(c) ? 'Independent check complete. Results saved.' : 'No checked design result. Review the recorded events and launcher status.'}</p>
    {!live && !measured(c) && <div className="fx-strip">
      {c.verdict === 'timeout' ? 'The native deadline expired. No design conclusion can be drawn.' :
        c.execution_status === 'interrupted' ? 'Execution was interrupted. Review the last saved event before creating another draft.' :
        c.verdict === 'harness_error' ? 'The harness could not produce a valid check.' :
        c.execution_status === 'cancelled' ? 'Execution was cancelled. Saved events remain available.' :
        'Execution · '+label(c.execution_status)+' · '+label(c.verdict ?? 'no_verdict')}</div>}
    {a?.result?.uncertainties?.map((s,i) => <p key={i}>{s}</p>)}
    {events.error ? <Notice error={events.error} retry={events.refetch}/> : <ol className="fx-events">
      {events.data?.map(e => <li key={e.sequence}><time>{new Date(e.created_at).toLocaleTimeString()}</time>
        <details><summary>{e.kind}</summary><pre tabIndex={0}>{JSON.stringify(e.payload,null,2)}</pre></details></li>)}
    </ol>}
    {records.filter(row => attempt(row) === c.source_attempt_id || a && row.source_attempt_id === a.id).map(row =>
      <button key={row.id} className="iv-link" onClick={() => open(locationFor(row))}>{title(row)} · {short(attempt(row))}</button>)}
  </>
}

function Identity({c}:{c:Detail}) {
  const a = c.attempts[0], r = a?.result
  return <>
    <h2>Provenance</h2>
    <Facts rows={[
      ['Campaign',c.id],['Fixture',c.project_id],['Attempt',a?.id ?? 'Draft'],['Runner attempt',r?.attempt_id ?? 'None'],
      ['Experiment',c.plan.experiment_id],['Experiment record',a?.experiment_record_id ?? 'Draft'],
      ['Replay source',c.source_attempt_id ?? 'None'],['Repair parent',c.original_attempt_id ?? 'None'],['Job',c.job_id ?? 'None'],
      ['Image',c.release_id],['Environment',r?.identity?.environment_hash ?? 'Unavailable'],
      ['Tools',r?.tool_versions?.map(t => t.name+' '+t.version).join(' · ') || 'Unavailable'],
      ['Plan',c.plan_hash],['Source file',c.source_file_hash],['Configuration',c.identity.source_hash],['Contract',c.identity.contract_hash],
      ['Checker',c.identity.checker_hash],['Stimulus · '+c.stimulus_size+' bytes',c.stimulus_sha256],['Applied cycles',c.applied_cycles_sha256],
      ['Driver',c.sim_test_hash],['Runner',c.runner_hash],['Simulator job',c.sim_job_hash],['Checker schema',c.contracts_hash],
    ]}/>
    {c.check && <details><summary>Independent checker result · {c.check.checked_cycles} checked edges</summary>
      <pre tabIndex={0}>{JSON.stringify(c.check,null,2)}</pre></details>}
    {r?.failure_signature && <><h3>Failure signature</h3><pre tabIndex={0}>{JSON.stringify(r.failure_signature,null,2)}</pre></>}
    <details><summary>Reviewed contract</summary><pre tabIndex={0}>{JSON.stringify(c.contract_snapshot,null,2)}</pre></details>
  </>
}
