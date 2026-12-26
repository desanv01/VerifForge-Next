import { useEffect, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Overlay } from '../Controls'
import { Facts, Icon } from '../views/shared'
import { Budget, identity, locationFor, Notice, Outcome, panels, PlanFacts, Predictions, title, useDesk, useSaved } from './common'
import type { Page, Panel } from './common'
import { active, checkCampaign, design, label, requireMatch, runnable, short, validID } from './model'
import type { Campaign } from './model'
import { Evidence } from './Evidence'
import { Compare, Trace } from './Trace'

export function Investigation({ page,guided }: { page:Page; guided?:boolean }) {
  const { api,open,scope } = useDesk()
  const result = useQuery({
    queryKey:['campaign',page.id,page.attempt,scope.capabilities.simulation],
    queryFn:({signal}) => api.campaign(page.id,page.attempt,signal),
    refetchInterval:q => active(q.state.data?.execution_status ?? '') ? 1500 : false,
  })
  if (result.error) return <><Notice error={result.error} retry={result.refetch}/>
    <button onClick={() => open({id:'history'})}>View history</button></>
  if (!result.data) return <p role="status">Opening selected investigation…</p>
  return <Study key={identity(result.data)} c={result.data} page={page} guided={guided}/>
}

function Study({ c,page,guided }: { c:Campaign;page:Page;guided?:boolean }) {
  const { api,scope,busy,mutate,open,copy,records } = useDesk()
  const [confirm,set] = useState<'replay'|'cancel'>()
  const queryClient = useQueryClient()
  const a = c.attempts[0], result = a?.result
  const draft = c.execution_status === 'draft', live = active(c.execution_status), checked = design(c) && !c.evidence_unavailable
  const [other,choose] = useSaved('compare.' + identity(c),c.source_attempt_id ?? '',id => validID(id) && id !== a?.id)
  const [cycle,select] = useSaved('cycle.' + identity(c),result?.failure_signature?.first_cycle ?? 0,
    i => Number.isInteger(i) && i >= 0 && i < c.stimulus.length)
  const panel = page.panel ?? (checked ? 'Trace' : draft ? 'Stimulus' : 'History')
  const options = panels.filter(p => checked || ['Stimulus','History','Identity'].includes(p))
  const show = (panel: Panel) => open(locationFor(c,panel))
  const permitted = runnable(scope) && c.release_id === scope.release_id
  const events = useQuery({
    queryKey:['events',c.id,c.execution_status], queryFn:({signal}) => api.events(c.id,signal),
    refetchInterval:live ? 1600 : false,
  })
  useEffect(() => {
    if (!live) void queryClient.invalidateQueries({queryKey:['records']})
  },[live,queryClient])
  function act(action: 'start'|'cancel'|'replay') {
    const replay = action === 'replay'
    const endpoint = replay ? '/attempts/' + a.id + '/replay' : '/campaigns/' + c.id + '/' + action
    set(undefined)
    mutate(async () => {
      const saved = await api.submit<Campaign>(endpoint,{},next => {
        checkCampaign(next,replay ? undefined : c.id,action === 'cancel' ? a?.id : undefined)
        requireMatch(next.project_id === c.project_id && next.stimulus_sha256 === c.stimulus_sha256 &&
          next.identity.experiment_hash === c.identity.experiment_hash && next.attempts.length === 1)
        if (replay) requireMatch(next.source_attempt_id === a.id && next.id !== c.id && next.attempts[0].id !== a.id)
      })
      queryClient.setQueryData(['campaign',saved.id,saved.attempts[0].id,scope.capabilities.simulation],saved)
      open(locationFor(saved))
    })
  }
  const first = result?.failure_signature?.first_cycle
  const links = records.filter(r => r.attempts[0]?.id === c.source_attempt_id || (a && r.source_attempt_id === a.id))
  return <>
    <div className="iv-row iv-title">
      <div><p className="iv-kicker">RTL / FIFO / {c.source_attempt_id ? 'Replay' : draft ? 'Saved draft' : 'Investigation'}</p>
        <div className="iv-headline"><h1>{title(c)}</h1><Outcome row={c}/></div>
        <p>{c.stimulus.length} cycles · {a ? 'Attempt' : 'Campaign'} <code title={identity(c)}>{short(identity(c))}</code> · Input <code>{short(c.stimulus_sha256)}</code></p>
      </div>
      <div className="iv-actions">
        {!guided && (draft || checked) && <button disabled={busy} onClick={() => copy(c)}>Edit and run</button>}
        {!guided && draft && <button className="iv-primary" disabled={busy || !permitted} onClick={() => act('start')}>Run <Icon name="arrow"/></button>}
        {live && <button disabled={busy || scope.capabilities.queue === 'disabled'} onClick={() => set('cancel')}>Cancel run</button>}
        {!guided && checked && <button className="iv-primary" disabled={busy || !permitted || !c.replay_ready}
          onClick={() => set('replay')}>Replay exact stimulus <Icon name="arrow"/></button>}
      </div>
    </div>
    {draft && <p className="fx-strip">Review the normalized plan below. Run starts one simulation.</p>}
    {c.evidence_unavailable && <div className="fx-notice" role="alert">
      Evidence unavailable. The database retains the original verdict. Current files could not be verified.
      Trace, downloads, comparison and replay are blocked. Check the evidence store in the launcher.
    </div>}
    {c.release_id !== scope.release_id && <p className="fx-notice">The installed release changed. Review a new draft to run again.</p>}
    {checked && c.replay_reason && <p className="fx-strip">{c.replay_reason}</p>}
    {checked && <div className="iv-row fx-find">
      {first != null && <button className="iv-link" onClick={() => {select(first);show('Trace')}}>
        <Icon name="warn"/>First mismatch · Cycle {first} · {result?.failure_signature?.failure_class}</button>}
      {c.source_attempt_id && <button className="iv-link" onClick={() => {choose(c.source_attempt_id!);show('Compare')}}>
        Compare with parent · {short(c.source_attempt_id)}</button>}
    </div>}
    <div className="iv-nav"><div role="tablist" aria-label="Investigation sections">
      {options.map((p,i) => <button role="tab" className="iv-link" key={p} aria-selected={panel === p} aria-controls="study-panel"
        tabIndex={p === panel || (!options.includes(panel) && i === 0) ? 0 : -1}
        onKeyDown={e => {
          const next:Record<string,number> = {Home:0,End:options.length-1,ArrowLeft:(i+options.length-1)%options.length,ArrowRight:(i+1)%options.length}
          if (Object.hasOwn(next,e.key)) { e.preventDefault(); e.currentTarget.parentElement?.querySelectorAll('button')[next[e.key]].focus() }
        }} onClick={() => show(p)}>{p}</button>)}
    </div></div>
    <section id="study-panel" className="fx-stack fx-panel" role="tabpanel" aria-label={panel}>
      {!options.includes(panel) ? <p role="alert">This view is unavailable for the current execution state.</p> :
        panel === 'Trace' ? <Trace c={c} cycle={cycle} select={select}/> :
        panel === 'Compare' ? <Compare c={c} cycle={cycle} select={select} selected={other} choose={choose}/> :
        panel === 'Evidence' || panel === 'Source' ? <Evidence key={panel} source={panel === 'Source'} c={c} selected={other} choose={choose}/> :
        panel === 'Stimulus' ? <>
          <div className="iv-row"><h2>Normalized plan</h2><Budget data={c}/></div>
          <p>Stimulus SHA-256 · {c.stimulus_size} B</p><code>{c.stimulus_sha256}</code>
          <details><summary>Typed operations and source identity</summary>
            <pre tabIndex={0}>{JSON.stringify(c.plan,null,2)}</pre><PlanFacts data={c}/></details>
          <Predictions data={c}/>
        </> : panel === 'History' ? <>
          <div className="iv-row"><h2>Execution history</h2>{live && <Elapsed start={events.data?.find(x => x.kind.includes('queued'))?.created_at ?? c.updated_at}/>}</div>
          <p role="status">{draft ? 'Draft saved. No simulation has started.' : live ? label(c.execution_status) + ' · Waiting for the worker’s next event.' :
            checked ? 'Independent check complete.' : 'No checked design result. Review the execution status and diagnostics.'}</p>
          {result?.uncertainties?.map((s,i) => <p key={i}>{s}</p>)}
          {events.error ? <Notice error={events.error} retry={events.refetch}/> :
            <ol className="fx-events">{events.data?.map(event => <li key={event.sequence}>
              <time>{new Date(event.created_at).toLocaleTimeString()}</time>
              <details><summary>{event.kind}</summary><pre tabIndex={0}>{JSON.stringify(event.payload,null,2)}</pre></details>
            </li>)}</ol>}
          {!!links.length && <><h3>Related attempts</h3>{links.map(r => <div className="iv-row" key={r.id}>
            <button className="iv-link" onClick={() => open(locationFor(r))}>{r.source_attempt_id === a.id ? 'Replay' : 'Parent'} · {identity(r)}</button>
            {checked && design(r) && <button onClick={() => { choose(identity(r)); show('Compare') }}>Compare</button>}</div>)}</>}
        </> : <>
          <h2>Provenance</h2>
          <Facts rows={[
            ['Campaign',c.id],['Project',c.project_id],['Experiment',c.plan.experiment_id],['Experiment record',a?.experiment_record_id ?? 'Draft'],
            ['Attempt',a?.id ?? 'None'],['Runner attempt',result?.attempt_id ?? 'None'],['Parent attempt',c.source_attempt_id ?? 'None'],
            ['Release',c.release_id],['Environment SHA-256',result?.identity?.environment_hash],
            ['Tools',result?.tool_versions?.map(t => t.name + ' ' + t.version).join(' · ') || 'Awaiting a result'],
            ['Coverage',result?.requirement_coverage?.join(', ')],['Canonical stimulus SHA-256',c.canonical_sha256],
          ]}/><PlanFacts data={c}/>
          {result?.failure_signature && <><h3>Failure signature</h3><pre tabIndex={0}>{JSON.stringify(result.failure_signature,null,2)}</pre></>}
          <details><summary>Reviewed contract</summary><pre tabIndex={0}>{JSON.stringify(c.contract_snapshot,null,2)}</pre></details>
        </>}
    </section>
    {confirm && <Overlay mode="confirm" label={confirm === 'cancel' ? 'Cancel this run?' : 'Replay exact stimulus'} dismiss={() => set(undefined)}>
      <div className="vf-settings">
        <Facts rows={[[confirm === 'cancel' ? 'Attempt':'Source attempt',a.id],['Stimulus SHA-256',c.stimulus_sha256]]}/>
        {confirm === 'replay' ? <>
          <p>{c.stimulus_size} bytes · Same installed image. The worker checks the saved input and tool versions before publishing the replay.</p>
          <Budget data={c}/><p>One new local simulation. Your source attempt stays unchanged.</p>
          <button className="primary" disabled={busy || !permitted || !c.replay_ready} onClick={() => act('replay')}>Confirm replay</button>
        </> : <><p>A result that already finished will be preserved.</p>
          <button disabled={busy || !live || scope.capabilities.queue === 'disabled'} onClick={() => act('cancel')}>Confirm cancellation</button></>}
      </div>
    </Overlay>}
  </>
}

function Elapsed({ start }: { start: string }) {
  const [now,tick] = useState(Date.now)
  useEffect(() => {
    const timer = setInterval(() => tick(Date.now()),1000)
    return () => clearInterval(timer)
  },[])
  return <span>{Math.max(0,Math.floor((now-Date.parse(start))/1000))} s elapsed</span>
}
