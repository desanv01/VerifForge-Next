import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Facts, Icon } from '../views/shared'
import { Notice } from '../execution/common'
import { requireMatch, runnable, short } from '../execution/model'
import { checkJob, projects, proposal } from './api'
import { jobPage, locationFor, useDesk } from './context'
import { attempt, cases, checkDetail, corrected, original, variant } from './model'
import type { Detail, Fixture, Preview } from './model'

export function NewStudy() {
  const {api,scope,busy,mutate,open} = useDesk()
  const [fixture,pick] = useState<Fixture>(original)
  const catalog = useQuery({queryKey:['projects'],queryFn:({signal}) => projects(api,signal)})
  const p = catalog.data?.find(x => x.id === fixture)
  function save(project:Preview) {
    mutate(async () => {
      const c = await api.submit<Detail>('/campaigns',{project_id:fixture},async value => {
        await checkDetail(value)
        requireMatch(value.plan_hash === project.plan_hash && value.stimulus_sha256 === project.stimulus_sha256 &&
          !value.job_id && !value.source_attempt_id && value.release_id === scope.release_id)
      })
      open(locationFor(c))
    })
  }
  return <div className="fx-stack">
    <div className="iv-row"><div><p className="iv-kicker">New investigation / RTL</p><h1>Unsigned multiplier</h1></div>
      <button className="iv-primary" disabled={busy || !runnable(scope) || !p || !!catalog.error} onClick={() => p && save(p)}>Save draft</button></div>
    <div className="fx-config">
      <label className="fx-field">Configuration<select disabled={busy} value={fixture} onChange={e => pick(e.target.value as Fixture)}>
        <option value={original}>Truncated product</option><option value={corrected}>Full product</option></select></label>
      <strong>8-bit inputs · 16-bit output · Latency 2</strong>
    </div>
    <p>{fixture === original ? 'Investigate a mask that keeps only the low byte.' : 'Run the reviewed reference as a standalone control.'} Saving a draft starts no simulation.</p>
    {catalog.error ? <Notice error={catalog.error} retry={catalog.refetch}/> : !p ? <p role="status">Checking installed plans…</p> :
      <><details className="fx-disclose"><summary>Read-only RTL · multiplier.sv</summary><Source p={p}/></details>
        <Inputs p={p}/></>}
  </div>
}

export function Inputs({p}:{p:Preview}) {
  const {plan,stimulus,expected} = p
  return <div className="fx-stack">
    <div><h2>{plan.operations.length} operations · {stimulus.length} rising edges</h2>
      <p>Seed {plan.seed} · {plan.budget.max_cycles.toLocaleString()} cycle ceiling · {plan.budget.wall_time_seconds} s native limit · {plan.budget.max_artifact_bytes/1048576} MiB</p></div>
    <div className="ar-rules">
      <div><code>ARITH_PRODUCT</code><p>Unsigned A × B, full precision. No wrap or saturation.</p></div>
      <div><code>ARITH_LATENCY</code><p>An input accepted at n produces a valid result at n + 2. Idle inputs leave bubbles.</p></div>
      <div><code>ARITH_RESET</code><p>Reset clears both outputs, overrides valid input and cancels every pending product.</p></div>
    </div>
    <details><summary>Typed operations and identifiers</summary>
      <pre tabIndex={0}>{JSON.stringify(plan,null,2)}</pre>
      <Facts rows={[['Plan SHA-256',p.plan_hash],['Inputs SHA-256',p.stimulus_sha256],['Source identity',p.identity.source_hash]]}/>
    </details>
    <div className="iv-scroll" tabIndex={0} role="region" aria-label="Predicted outputs">
      <table className="iv-table"><caption>Prediction only · A dash means the product is unspecified.</caption>
        <thead><tr>{['Edge','Operation','Reset','Valid in','A','B','Valid out','Product'].map(h => <th key={h} scope="col">{h}</th>)}</tr></thead>
        <tbody>{stimulus.map((row,i) => <tr key={i}><th scope="row">{i}</th>
          <td>{row.operation_index} · {plan.operations[row.operation_index].op}</td>
          <td>{+row.reset}</td><td>{+row.valid}</td><td>{row.a}</td><td>{row.b}</td>
          <td>{+expected[i].valid}</td><td>{expected[i].product ?? '—'}</td></tr>)}</tbody>
      </table>
    </div>
  </div>
}

const branch = (source:string,mask:boolean) => source.split('\n').find(line => line.includes(mask ? 'if (MUTANT == 2)' : 'else data_pipe[0]'))?.trim()
export function Source({p}:{p:Preview}) {
  const [q,search] = useState('')
  const lines = p.source.split('\n').map((text,i) => ({text,i})).filter(x => x.text.toLowerCase().includes(q.toLowerCase()))
  return <div className="fx-stack">
    <div className="iv-row"><h2>multiplier.sv · Read only</h2>
      <input aria-label="Search RTL" placeholder="Search RTL" value={q} onChange={e => search(e.target.value)}/></div>
    <p>WIDTH = 8 · LATENCY = 2 · MUTANT = {p.variant} · The active product branch is highlighted.</p>
    <pre className="ar-code" tabIndex={0}>{lines.length ? lines.map(({text,i}) =>
      <span key={i} className={text.trim() === branch(p.source,p.variant === 2) ? 'iv-good' : ''}>
        <small>{String(i+1).padStart(2)}</small> {text}{'\n'}</span>) : 'No matching lines.'}</pre>
    <Facts rows={[['File SHA-256',p.source_file_hash],['Source identity',p.identity.source_hash]]}/>
  </div>
}

export function Diff({p}:{p:Preview}) {
  return <div className="fx-stack">
    <div><h2>Configuration diff · MUTANT 2 → 0</h2>
      <p>Both configurations use the same multiplier.sv. The file has no changes. The parameter selects which branch executes.</p></div>
    <div className="fx-two">{[original,corrected].map((fixture,i) => <div className="ar-diff" key={fixture}>
      <p className="iv-kicker">{i ? 'Candidate':'Original'} · {variant(fixture as Fixture)}</p>
      <code className={i ? 'iv-good':'iv-bad'}>{i ? '+ MUTANT = 0':'− MUTANT = 2'}</code>
      <code>{branch(p.source,!i)}</code>
      <p>{i ? 'Keep all 16 product bits.' : 'Discard the high 8 bits through a mask.'}</p>
    </div>)}</div>
  </div>
}

export function Candidate({c}:{c:Detail}) {
  const {api,busy,scope,mutate,open,records} = useDesk()
  const id = attempt(c)
  const active = records.find(item => item.id === c.id)?.jobs?.find(j => j.execution_status === 'active')
  const preview = useQuery({queryKey:['proposal',id],queryFn:({signal}) => proposal(api,c,signal)})
  const p = preview.data
  if (preview.error) return <Notice error={preview.error} retry={preview.refetch}/>
  if (!p) return <p role="status">Checking the parent and six plans…</p>
  function authorize() {
    if (!p) return
    mutate(async () => {
      const path = '/attempts/'+id+'/repairs'
      // A lost acknowledgment may already have left a durable active job.
      const {items} = await api.read<{items:unknown[]}>(path)
      const prior = items.map(x => checkJob(x,id))
      const pending = prior.find(j => j.state === 'active')
      if (pending) return open(jobPage(c,pending.id))
      const raw = await api.submit(path,{kind:'candidate',candidate_fixture_id:corrected},value => {
        const j = checkJob(value,id)
        requireMatch(j.originalHash === p.original_result_hash && j.policyHash === p.policy_hash && j.suite === p.suite_hash)
      },p.confirmation,async () => {
        // Read back a single new matching job. Never retry a POST on a timer.
        const saved = await api.read<{items:unknown[]}>(path)
        const added = saved.items.filter(value => {
          const job = checkJob(value,id)
          return !prior.some(old => old.id === job.id)
        })
        requireMatch(added.length === 1)
        return added[0]
      })
      open(jobPage(c,checkJob(raw,id).id))
    })
  }
  return <>
    <Diff p={c}/>
    <div className="iv-row"><h2>Six ordered checks</h2><span>72 edges · 60 MiB reserved</span></div>
    <p>Reproduce the original first. Five candidate checks follow only if that discrepancy matches. Predictions below come from the reviewed contract.</p>
    <div>{p.cases.map((row,i) => <details key={row.ordinal} className="fx-disclose">
      <summary><span className="ar-check"><strong>{row.ordinal} · {cases[i][2]}</strong><span>{row.cycle_count} edges</span>
        <span>{row.expected.filter(x => x.valid).map(x => x.cycle+' → '+x.product).join(' · ') || 'No valid outputs'}</span></span></summary>
      <p>{cases[i][3]}</p><Inputs p={row}/>
    </details>)}</div>
    <details><summary>Parent, policy and immutable source identities</summary><Facts rows={[
      ['Parent attempt',id],['Result',p.original_result_hash],['Release',p.release_id],['Policy',p.policy_hash],['Suite',p.suite_hash],
      ['Original source',c.identity.source_hash],['Candidate source',p.cases[1].identity.source_hash],
      ['Checker',c.identity.checker_hash],['Contract',c.identity.contract_hash],
    ]}/></details>
    <div className="iv-row ar-action"><div><strong>Parent {short(id)} · 30 s per simulation</strong>
      <p>One local repair job with a 30-minute deadline. No RTL edits.</p></div>
      {active ? <button className="iv-primary" onClick={() => open(jobPage(c,active.job_id))}>Open six checks</button> :
        <button className="iv-primary" disabled={busy || !runnable(scope) || c.release_id !== scope.release_id}
          onClick={authorize}>{busy ? 'Checking authorization…':'Authorize six checks'} <Icon name="arrow"/></button>}</div>
  </>
}
