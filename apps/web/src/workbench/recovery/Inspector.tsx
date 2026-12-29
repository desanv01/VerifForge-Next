import { useState } from 'react'
import { Icon } from '../icons'
import { Facts } from '../views/shared'
import { Budget, PlanFacts, Predictions } from '../execution/common'
import { CycleTrace } from '../execution/Trace'
import { design, label, mismatch, samples } from '../execution/model'
import type { Client } from '../execution/api'
import type { Project } from '../execution/model'
import { Evidence, Quarantine, Report } from './Report'
import { Activity, attemptName } from './Timeline'
import type { Selection } from './Timeline'
import type { Detail, RecoveryCase } from './model'

function Input({data:p}:{data:Project}) {
  return <>
    <div className="iv-row"><h2>Frozen FIFO input</h2><code>{p.plan.experiment_id}</code></div>
    <div><strong>{p.id} · RESET_BUG = 1</strong><Budget data={p}/></div>
    <p>All executions use the same stimulus. The seeded defect tests reset priority when read and write coincide.</p>
    <details><summary>Source, contract and input hashes</summary>
      <PlanFacts data={p}/><Facts rows={[[ 'Canonical stimulus SHA-256',p.canonical_sha256 ]]}/>
    </details>
    <Predictions data={p}/>
  </>
}

function Trace({d,api}:{d:Detail;api:Client}) {
  const first = samples(d).find(mismatch)
  const [cycle,select] = useState(first?.cycle ?? 0)
  const signature = d.attempts[0].result?.failure_signature
  return <>
    {first && signature && <div className="rc-finding">
      <strong className="iv-warn"><Icon name="alert"/> First mismatch · Cycle {first.cycle}</strong>
      <p>{signature.requirement_id} · {signature.failure_class}</p>
      <div className="iv-actions">
        {([['Empty',+first.expected_empty,+first.observed_empty],['Full',+first.expected_full,+first.observed_full],
          ['Data out',first.expected_data,first.observed_data]] as const).map(([k,want,got]) =>
            want !== got && <span key={k}>{k} · Expected <b>{want}</b> · Observed <b>{got}</b></span>)}
      </div>
      <details><summary>Failure signature</summary><code>{signature.signature_hash}</code></details>
    </div>}
    <CycleTrace api={api} c={d} cycle={cycle} select={select}/>
  </>
}

const panels = ['Activity','Frozen input','Trace','Evidence','Recovery report'] as const
type Panel = typeof panels[number]

export function Inspector({record:c,selected,api}:{record:RecoveryCase;selected:Selection;api:Client}) {
  const d = c[selected]
  const original = selected === 'original' && c.mode === 'drill'
  const checked = !!d && !original && design(d) && d.publication && !d.evidence_unavailable
  const [choice,set] = useState<Panel>()
  const active = choice ?? (checked ? 'Trace' : !d ? 'Frozen input' : original && c.quarantine ? 'Evidence' : 'Activity')
  const a = d?.attempts[0]
  return <section className="rc-inspector">
    {d && a && <div className="rc-detail">
      <div className="iv-row">
        <h2>{attemptName(c,selected)} · {label(d.execution_status)}</h2>
        <strong className={design(d) && d.verdict === 'design_mismatch' ? 'iv-warn' : ''}>
          {design(d) ? label(d.verdict!) : 'No design verdict'}
        </strong>
      </div>
      <details><summary>Attempt <code>{a.id}</code></summary>
        <Facts rows={[
          ['Campaign',d.id],['Experiment',a.experiment_record_id],['Release',d.release_id],
          ['Runner',a.result?.attempt_id ?? 'No published result'],
          ['Recovery of',selected === 'replacement' ? c.original?.attempts[0].id : 'None'],
          ['Source SHA-256',d.identity.source_hash],['Stimulus SHA-256',d.stimulus_sha256],
          ['Checker SHA-256',d.identity.checker_hash],['Contract SHA-256',d.identity.contract_hash],
          ['Environment SHA-256',a.result?.identity?.environment_hash],
        ]}/>
        {a.result?.tool_versions && <Facts rows={a.result.tool_versions.map(t => [t.name,t.version])}/>}
      </details>
      {d.evidence_unavailable && <p className="fx-notice" role="alert">Evidence missing or changed. The historical verdict is retained. Trace and downloads blocked.</p>}
    </div>}
    <nav className="rc-nav" aria-label="Inspection">
      {panels.map(key => <button key={key} aria-current={active === key ? 'page':undefined}
        onClick={() => set(key)}>{key}</button>)}
    </nav>
    <div className="fx-stack rc-pad" key={active}>
      {active === 'Activity' && (d ? <Activity record={c} detail={d}/> : <p>No attempt yet. Review the frozen FIFO input.</p>)}
      {active === 'Frozen input' && <Input data={c.preview}/>}
      {active === 'Trace' && (checked ? <Trace api={api} d={d}/> :
        <p>No published samples for this attempt. Predictions are available under Frozen input.</p>)}
      {active === 'Evidence' && (original ? <Quarantine record={c}/> : checked ?
        <Evidence api={api} record={c} detail={d}/> : <p>Downloads require an independently checked publication.</p>)}
      {active === 'Recovery report' && <Report api={api} record={c}/>}
    </div>
  </section>
}
