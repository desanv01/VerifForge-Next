import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Facts, Icon } from '../views/shared'
import { Notice } from '../execution/common'
import { requireMatch, runnable, short } from '../execution/model'
import { checkJob, projects, proposal, verifiedJob } from './api'
import { jobPage, locationFor, useDesk } from './context'
import { hex, mask, offsets } from './ledger'
import { attempt, cases, checkDetail, contract, corrected, hashText, original, sorted, variant } from './model'
import type { Detail, Fixture, Preview } from './model'

export function NewStudy({copy}:{copy?:string}) {
  const {api,scope,busy,mutate,open} = useDesk()
  const [fixture,pick] = useState<Fixture>(copy === corrected ? corrected:original)
  const catalog = useQuery({queryKey:['projects'],queryFn:({signal}) => projects(api,signal)})
  const rules = useQuery({queryKey:['contract'],queryFn:async ({signal}) => {
    const data = await api.read<object>('/contracts/axil-registers-v1',{signal})
    requireMatch(await hashText(sorted(data)) === contract)
    return data
  }})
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
    <div className="iv-row"><div><p className="iv-kicker">{copy ? 'Duplicate investigation':'New investigation'} / RTL</p><h1>AXI-Lite registers</h1></div>
      <button className="iv-primary" disabled={busy || !runnable(scope) || !p || !!catalog.error || !rules.data || !!rules.error} onClick={() => p && save(p)}>Save draft</button></div>
    <div className="fx-config">
      <label className="fx-field">Configuration<select disabled={busy} value={fixture} onChange={e => pick(e.target.value as Fixture)}>
        <option value={original}>Ignored byte strobes</option><option value={corrected}>Honored byte strobes</option></select></label>
      <strong>4 × 32-bit registers · 8-bit byte address · One read and one write outstanding</strong>
    </div>
    <p>{fixture === original ? 'Trace a full write followed by a partial write with strobe 0101.' : 'Run the reviewed reference as a standalone control.'} Saving a draft starts no simulation.</p>
    {rules.error ? <Notice error={rules.error} retry={rules.refetch}/> : rules.data &&
      <details className="fx-disclose"><summary>Reviewed contract · axil-registers-v1</summary>
        <pre tabIndex={0}>{JSON.stringify(rules.data,null,2)}</pre></details>}
    {catalog.error ? <Notice error={catalog.error} retry={catalog.refetch}/> : !p ? <p role="status">Checking installed plans…</p> :
      <><details className="fx-disclose"><summary>Read-only RTL · registers.sv</summary><Source p={p}/></details>
        <Inputs p={p}/></>}
  </div>
}

export function Inputs({p}:{p:Preview}) {
  const {plan,stimulus} = p
  return <div className="fx-stack">
    <div><h2>{stimulus.length} inputs · Settled before each rising edge</h2>
      <p>{plan.fixture_id} · MUTANT {p.variant} · Seed {plan.seed} · {plan.budget.wall_time_seconds} s native limit · {plan.budget.max_artifact_bytes/1048576} MiB</p></div>
    <div className="ax-map">{offsets.map((address,i) => <div key={i}>
      <strong>R{i} · 0x{hex(address,2)}</strong><code>Reset 00000000</code></div>)}</div>
    <div className="ar-rules">
      <div><code>AW + W → B</code><p>Pair each accepted address with one data beat in either order. A set WSTRB bit replaces its byte.</p></div>
      <div><code>AR → R</code><p>A read takes the old word before a simultaneous write. Unmapped or unaligned addresses return SLVERR.</p></div>
      <div><code>RESETn = 0</code><p>Clear the map and cancel pending work. READY and response bounds are 4 edges. Pairing and stall limits are 8.</p></div>
    </div>
    <div className="iv-scroll" tabIndex={0} role="region" aria-label="Planned inputs">
      <table className="iv-table"><caption>Driven inputs only · Hex address and data · Binary strobe · — inactive offer</caption>
        <thead><tr>{['Edge','Reset_n','AW · Prot','W data','WSTRB','B ready','AR · Prot','R ready'].map(h => <th key={h} scope="col">{h}</th>)}</tr></thead>
        <tbody>{stimulus.map((s,i) => <tr key={i}><th scope="row">{i}</th>
          <td>{+s.reset_n}</td><td>{s.aw_valid ? hex(s.aw_addr,2)+' · '+s.aw_prot : '—'}</td>
          <td>{s.w_valid ? hex(s.w_data) : '—'}</td><td>{s.w_valid ? mask(s.w_strb) : '—'}</td>
          <td>{+s.b_ready}</td><td>{s.ar_valid ? hex(s.ar_addr,2)+' · '+s.ar_prot : '—'}</td><td>{+s.r_ready}</td></tr>)}</tbody>
      </table>
    </div>
    <details><summary>Exact plan, including inactive payloads</summary>
      <pre tabIndex={0}>{JSON.stringify(plan,null,2)}</pre>
      <Facts rows={[['Plan SHA-256',p.plan_hash],['Inputs SHA-256',p.stimulus_sha256],['Source identity',p.identity.source_hash]]}/>
    </details>
  </div>
}

const branch = (source:string) => source.split('\n').find(line => line.includes('MUTANT == 2'))?.trim()
export function Source({p}:{p:Preview}) {
  const [q,search] = useState('')
  const lines = p.source.split('\n').map((text,i) => ({text,i})).filter(x => x.text.toLowerCase().includes(q.toLowerCase()))
  return <div className="fx-stack">
    <div className="iv-row"><h2>registers.sv · Read only</h2>
      <input aria-label="Search RTL" placeholder="Search RTL" value={q} onChange={e => search(e.target.value)}/></div>
    <p>32-bit register bank · MUTANT = {p.variant} · The byte selection condition is highlighted.</p>
    <pre className="ar-code" tabIndex={0}>{lines.length ? lines.map(({text,i}) =>
      <span key={i} className={text.trim() === branch(p.source) ? 'iv-good' : ''}>
        <small>{String(i+1).padStart(2)}</small> {text}{'\n'}</span>) : 'No matching lines.'}</pre>
    <Facts rows={[['File SHA-256',p.source_file_hash],['Source identity',p.identity.source_hash]]}/>
  </div>
}

export function Diff({p}:{p:Preview}) {
  return <div className="fx-stack">
    <div><h2>Configuration diff · MUTANT 2 → 0</h2>
      <p>Both configurations use the same registers.sv. The parameter selects which branch executes.</p>
      <code>{branch(p.source)}</code></div>
    <div className="fx-two">{[original,corrected].map((fixture,i) => <div className="ar-diff" key={fixture}>
      <p className="iv-kicker">{i ? 'Candidate':'Original'} · {variant(fixture as Fixture)}</p>
      <code className={i ? 'iv-good':'iv-bad'}>{i ? '+ MUTANT = 0':'− MUTANT = 2'}</code>
      <code>{fixture}</code>
      <p>{i ? 'Write a lane only when its strobe is set.' : 'Overwrite every lane, even with its strobe clear.'}</p>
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
  if (!p) return <p role="status">Checking the parent and seven plans…</p>
  function authorize() {
    if (!p) return
    mutate(async () => {
      const path = '/attempts/'+id+'/repairs'
      // A lost acknowledgment may already have left a durable active job.
      const {items} = await api.read<{items:unknown[]}>(path)
      const prior = items.map(x => checkJob(x,id))
      const pending = prior.find(j => j.state === 'active')
      if (pending) return open(jobPage(c,pending.id))
      const raw = await api.submit(path,{kind:'candidate',candidate_fixture_id:corrected},async value => {
        const j = await verifiedJob(value,id)
        requireMatch(j.originalHash === p.original_result_hash && j.policyHash === p.policy_hash && j.suite === p.suite_hash)
        requireMatch(j.cases.every((row,i) => sorted(row.plan) === sorted(p.cases[i].plan)))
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
    <div className="iv-row"><h2>Seven ordered checks</h2><span>204 edges · 28 MiB reserved</span></div>
    <p>Reproduce the original first. Six candidate checks follow only if that discrepancy matches. The candidate comes from the curated catalog.</p>
    <div>{p.cases.map((row,i) => <details key={row.ordinal} className="fx-disclose">
      <summary><span className="ar-check"><strong>{row.ordinal} · {cases[i][2]}</strong><span>{row.cycle_count} edges</span>
        <span>{row.role} · {row.label}</span></span></summary>
      <p>{cases[i][3]}</p><Inputs p={row}/>
    </details>)}</div>
    <details><summary>Parent, policy and immutable source identities</summary><Facts rows={[
      ['Parent attempt',id],['Result',p.original_result_hash],['Release',p.release_id],['Policy',p.policy_hash],['Suite',p.suite_hash],
      ['Original source',c.identity.source_hash],['Candidate source',p.cases[1].identity.source_hash],
      ['Checker',c.identity.checker_hash],['Contract',c.identity.contract_hash],
    ]}/></details>
    <div className="iv-row ar-action"><div><strong>Parent {short(id)} · 120 s per simulation</strong>
      <p>One local repair job with a 35-minute deadline. No RTL edits.</p></div>
      {active ? <button className="iv-primary" onClick={() => open(jobPage(c,active.job_id))}>Open seven checks</button> :
        <button className="iv-primary" disabled={busy || !runnable(scope) || c.release_id !== scope.release_id}
          onClick={authorize}>{busy ? 'Checking authorization…':'Authorize seven checks'} <Icon name="arrow"/></button>}</div>
  </>
}
