import { useState } from 'react'
import { Overlay } from '../Controls'
import { Facts } from '../views/shared'
import { useDesk } from '../execution/common'
import { label, requireMatch, short } from '../execution/model'
import type { Change } from './api'
import { invalidPlan, occupancy, samePlan, sameRow, time } from './model'
import type { Cycle, Edit, Investigation, Proposal } from './model'

const zero:Cycle = {op:'cycle',reset:false,read:false,write:false,value:0}
export function startEdit(s:Investigation,p?:Proposal):Edit {
  // No model response is ever synthesized. This starter belongs to manual entry only.
  const rows = p?.operations ?? [{...zero,reset:true},{...zero,write:true,value:42},
    {...zero,reset:true,write:true,read:true,value:99},{...zero,read:true}]
  return {id:s.id,revision:s.revision,parent_id:p?.id ?? null,seed:String(p?.seed ?? 0),
    rows:rows.map(r => ({...r,value:String(r.value)}))}
}
const numeric = (x:string) => /^\d+$/.test(x) ? Number(x) : NaN
const summary = (r?:Cycle) => r ? [+r.reset,+r.read,+r.write,Number.isNaN(r.value) ? '?' : r.value].join(' / ') : '—'
function Diff({before,rows,seed}:{before:Proposal;rows:Cycle[];seed:number}) {
  const changes = Array.from({length:Math.max(before.operations.length,rows.length)},(_,i) => i)
    .filter(i => !rows[i] || !before.operations[i] || !sameRow(before.operations[i],rows[i]))
  return <div className="g-note">
    <strong>{changes.length} changed {changes.length === 1 ? 'cycle' : 'cycles'} · Compared with {short(before.id)}</strong>
    {before.seed !== seed && <p>Seed {before.seed} → {Number.isNaN(seed) ? '?' : seed}</p>}
    {!!changes.length && <div className="iv-scroll" tabIndex={0} role="region" aria-label="Cycle differences">
      <table className="iv-table"><caption>Reset / Read / Write / Input</caption>
        <thead><tr><th>Cycle</th><th>Before</th><th>After</th></tr></thead>
        <tbody>{changes.map(i => <tr key={i}><th scope="row">{i}</th><td>{summary(before.operations[i])}</td>
          <td>{summary(rows[i])}</td></tr>)}</tbody>
      </table>
    </div>}
  </div>
}

type EditorProps = {study:Investigation;edit:Edit;update:(next?:Edit)=>void;change:Change;locked:boolean}
export function Editor({study:s,edit,update,change,locked}:EditorProps) {
  const {busy} = useDesk()
  const rows = edit.rows.map(row => ({...row,value:numeric(row.value)}))
  const seed = numeric(edit.seed)
  const counts = occupancy(rows)
  const before = s.proposals.find(p => p.id === edit.parent_id)
  const stale = edit.revision !== s.revision
  const error = stale ? 'This edit belongs to an older revision. Review the saved investigation and discard this edit before continuing.' :
    invalidPlan(rows,seed) ?? (before && samePlan(before.operations,rows) && seed === before.seed ? 'Change a cycle or seed to save a revision.' : '')
  function patch(i:number,value:Partial<Edit['rows'][number]>) {
    update({...edit,rows:edit.rows.map((row,k) => k === i ? {...row,...value} : row)})
  }
  function save() {
    if (busy || locked || error) return
    change('revisions',{parent_id:edit.parent_id,seed,operations:rows},saved => {
      requireMatch(saved.proposals.some(p => p.parent_id === edit.parent_id && p.round === 1 &&
        p.seed === seed && samePlan(p.operations,rows) && !s.proposals.some(prior => prior.id === p.id)))
    })
  }
  return <section className="fx-stack">
    <div className="iv-row"><h2>{before ? 'Edit proposal' : 'Manual plan'}</h2>
      <label className="fx-field">Seed<input inputMode="numeric" maxLength={10} size={11} disabled={busy}
        value={edit.seed} onChange={e => update({...edit,seed:e.target.value})}/></label></div>
    <p>Local, unsaved changes. Each row drives one rising edge. Edit 4–12 cycles. Occupancy is predicted after each edge.</p>
    <div className="g-grid">
      <div className="g-header" aria-hidden="true"><span>Cycle</span><span>Reset / Read / Write</span><span>Input</span><span>Slots</span><span/></div>
      {edit.rows.map((row,i) => <div key={i} className="g-cycle" role="group" aria-label={'Cycle '+i}>
        <strong>{i}</strong>
        <div className="g-bits">{(['reset','read','write'] as const).map(bit =>
          <label key={bit}><input type="checkbox" disabled={busy} aria-label={label(bit)+' cycle '+i}
            checked={row[bit]} onChange={e => patch(i,{[bit]:e.target.checked})}/>{label(bit)}</label>)}</div>
        <input inputMode="numeric" aria-label={'Input cycle '+i} maxLength={3} value={row.value}
          disabled={busy} aria-invalid={!(numeric(row.value) <= 255)} onChange={e => patch(i,{value:e.target.value})}/>
        <code>{counts[i]} / 4</code>
        <button aria-label={'Remove cycle '+i} disabled={busy || rows.length <= 4}
          onClick={() => update({...edit,rows:edit.rows.filter((_,k) => k !== i)})}>Remove</button>
      </div>)}
    </div>
    <div className="iv-actions"><button disabled={busy || rows.length >= 12}
      onClick={() => update({...edit,rows:[...edit.rows,{...zero,value:'0'}]})}>Add cycle</button>{rows.length} / 12</div>
    {before && <Diff rows={rows} before={before} seed={seed}/>}
    <p role="status" className={error ? 'fx-notice':'fx-strip'}>{error || 'Ready for server validation. Saving never starts a simulation.'}</p>
    <div className="iv-actions">
      <button disabled={busy} onClick={() => {if (window.confirm('Discard your unsaved cycle edits?')) update()}}>Discard edit</button>
      <button className="iv-primary" disabled={!!error || locked || busy} onClick={save}>Validate and save revision</button>
    </div>
  </section>
}

export function Plan({study:s,p,update,change,locked}:{study:Investigation;p:Proposal;update:(e:Edit)=>void;change:Change;locked:boolean}) {
  const [confirm,set] = useState(false)
  const {busy} = useDesk()
  const second = p.round === 2
  const parent = s.proposals.find(row => row.id === (second ? s.runs.find(r => r.kind === 'original')?.proposal_id : p.parent_id))
  const run = s.runs.find(r => r.proposal_id === p.id)
  const permit = !second && !s.runs.length && !locked && !busy
  function approve() {
    if (!permit) return
    set(false)
    change('run',{proposal_id:p.id,plan_sha256:p.plan_sha256},saved => {
      requireMatch(saved.runs.some(r => r.kind === 'original' && r.proposal_id === p.id))
    })
  }
  return <section className="fx-stack">
    <div className="iv-row"><h2>{second ? 'Proposal 2' : p.origin === 'model' ? 'Proposal 1' : label(p.origin)+' plan'}</h2>
      <strong className="iv-badge">{second ? 'Proposed · never run' : run ? 'Approved for execution' : 'Not run'}</strong></div>
    <p>{p.operations.length} cycles · Seed {p.seed} · {time(p.created_at)}</p>
    <div className="iv-scroll" role="region" tabIndex={0} aria-label="Proposed cycles">
      <table className="iv-table">
        <caption>One rising edge per cycle · Predicted occupancy after each edge</caption>
        <thead><tr>{['Cycle','Reset','Read','Write','Input','Slots'].map(x => <th scope="col" key={x}>{x}</th>)}</tr></thead>
        <tbody>{p.operations.map((r,i) => <tr key={i} className={r.reset && r.read && r.write && p.occupancy[i-1] > 0 ? 'iv-picked':''}>
          <th scope="row">{i}</th><td>{+r.reset}</td><td>{+r.read}</td><td>{+r.write}</td><td>{r.value}</td><td>{p.occupancy[i]} / 4</td>
        </tr>)}</tbody>
      </table>
    </div>
    {parent && <Diff before={parent} rows={p.operations} seed={p.seed}/>}
    <details><summary>Plan identity · {short(p.plan_sha256)}</summary><Facts rows={[
      ['Proposal',p.id],['Origin',label(p.origin)],['Parent',p.parent_id ?? 'None'],['Request',p.call_id ?? 'None'],
      ['Plan SHA-256',p.plan_sha256],['Stimulus SHA-256',p.stimulus_sha256],
    ]}/></details>
    {!second && !s.runs.length && <div className="iv-actions">
      <button disabled={!permit} onClick={() => update(startEdit(s,p))}>Edit cycles</button>
      <button disabled={!permit} className="iv-primary" onClick={() => set(true)}>Review execution</button>
    </div>}
    {confirm && permit && <Overlay mode="confirm" label="Approve one simulation" dismiss={() => set(false)}>
      <div className="vf-settings">
        <p>{label(p.origin)} plan · {p.operations.length} cycles · One local run without model access.</p>
        <Facts rows={[[s.project_id,p.id],['Revision',s.revision],['Plan SHA-256',p.plan_sha256],['Stimulus SHA-256',p.stimulus_sha256]]}/>
        <p>Verilator and cocotb · 120 seconds · 10 MiB · Independent FIFO checker</p>
        <button className="primary" onClick={approve}>Approve this version and run</button>
      </div>
    </Overlay>}
  </section>
}
