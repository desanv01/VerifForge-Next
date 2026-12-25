import { useEffect, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Icon } from '../icons'
import { Budget, locationFor, Notice, PlanFacts, Predictions, useDesk } from './common'
import { checkCampaign, checkPreview, requireMatch, short, variant } from './model'
import type { Campaign, Fixture, Operation, Plan, Preview } from './model'

type Row = { key: string; op: Operation['op']; reset: boolean; read: boolean; write: boolean; input: string; count: string }
function row(o: Operation): Row {
  return { key: crypto.randomUUID(), op: o.op, reset: o.op === 'cycle' && o.reset, read: o.op === 'cycle' && o.read,
    write: o.op === 'cycle' && o.write, input: String('value' in o ? o.value : 0), count: String('cycles' in o ? o.cycles : 1) }
}
const both = (): Operation => ({ op:'cycle', reset:false, read:true, write:true, value:0 })
export const numberInput = (s: string) => /^(?:[0-9]+|0[xX][a-fA-F0-9]+)$/.test(s) && Number(s) <= 255
const counted = (s: Row) => s.op === 'idle' || s.op === 'reset'
const valued = (s: Row) => s.op === 'write' || s.op === 'cycle'
const countOK = (s: string) => /^\d+$/.test(s) && Number(s) >= 1 && Number(s) <= 100
const normalize = (s: Row): Operation => {
  const { op,reset,write,read } = s
  if (op === 'read') return { op }
  if (op === 'write') return { op, value:Number(s.input) }
  if (op === 'cycle') return { op,reset,write,read,value:Number(s.input) }
  return { op,cycles:Number(s.count) }
}

export function Editor({ copy }: { copy?: Plan }) {
  const { projects,api,busy,mutate,open,scope } = useDesk()
  const [fixture,choose] = useState<Fixture>(copy?.fixture_id ?? 'fifo_correct')
  const project = projects.find(p => p.id === fixture)!
  const [rows,update] = useState(() => (copy ?? project.plan).operations.map(row))
  const [changed,mark] = useState(!!copy)
  const edit = (next: Row[]) => { mark(true); update(next) }
  const cycles = rows.reduce((n,s) => n + (counted(s) && countOK(s.count) ? Number(s.count) : 1),0)
  const error = !rows.length || !(rows[0].op === 'reset' || (rows[0].op === 'cycle' && rows[0].reset)) ? 'Cycle 0 must assert reset.'
    : cycles > 100 ? 'Reduce the plan to 100 cycles or fewer.'
      : rows.some(s => valued(s) && !numberInput(s.input)) ? 'Write an unsigned byte from 0 to 255, or 0x00 to 0xFF.'
        : rows.some(s => counted(s) && !countOK(s.count)) ? 'Enter a repeat count from 1 to 100.' : ''
  const plan = { ...project.plan, ...(changed ? { experiment_id:'fifo-custom-v1' } : {}), operations:rows.map(normalize) }
  const body = { project_id: fixture, plan }
  const key = JSON.stringify(body)
  const [settled,settle] = useState(key)
  useEffect(() => {
    const timer = setTimeout(() => settle(key),280)
    return () => clearTimeout(timer)
  },[key])
  const preview = useQuery({
    queryKey:['preview',key], enabled: !error && settled === key,
    queryFn: async ({signal}) => checkPreview(await api.read<Preview>('/campaigns/preview',{body,signal}),fixture,plan),
  })
  const data = !error && settled === key && !preview.isFetching ? preview.data : undefined
  function save() {
    if (!data) return
    mutate(async () => {
      const c = await api.submit<Campaign>('/campaigns', { project_id:fixture,plan:data.plan }, saved => {
        checkCampaign(saved)
        requireMatch(saved.project_id === fixture && saved.stimulus_sha256 === data.stimulus_sha256 &&
          saved.identity.experiment_hash === data.identity.experiment_hash)
      })
      open(locationFor(c))
    })
  }
  function insert(i: number, o: Operation) {
    const next = [...rows], added = row(o)
    next.splice(i,0,added)
    edit(next)
    requestAnimationFrame(() => document.getElementById(added.key)?.focus())
  }
  function move(i: number, delta: number) {
    const next = [...rows]
    next.splice(i + delta,0,...next.splice(i,1))
    edit(next)
  }
  return <div className="fx-stack">
    <div className="iv-row iv-title">
      <div><p className="iv-kicker">New investigation / RTL / FIFO</p><h1>Design a FIFO test</h1>
        <Budget data={project} /></div>
      <button className="iv-primary" disabled={busy || !data || scope.capabilities.queue === 'disabled'} onClick={save}>Save draft <Icon name="arrow" /></button>
    </div>
    <div className="fx-config">
      <label className="fx-field">Installed variant
        <select value={fixture} onChange={e => choose(e.target.value as Fixture)}>
          {projects.map(p => <option key={p.id} value={p.id}>{variant(p.id)}</option>)}
        </select></label>
      <div><strong>RESET_BUG = {+(fixture === 'fifo_reset_bug')}</strong>
        <p>{fixture === 'fifo_reset_bug' ? 'Seeded defect · Reset can leave a stale count.' : 'Control · Reset clears the queue and output.'}</p></div>
      <details><summary>Reviewed sources</summary>
        <p>{project.adapter_id} · {project.id} · {project.plan.contract_id}</p><PlanFacts data={project} /></details>
    </div>
    <div className="iv-row"><h2>Operations <small>{rows.length} rows · {cycles} / 100 cycles</small></h2>
      <div className="iv-actions">
        <button onClick={() => { mark(false); update(project.plan.operations.map(row)) }}>Directed example</button>
        <button onClick={() => edit([row({ op:'reset',cycles:1 })])}>Start with reset</button></div>
    </div>
    <p>Use decimal or hex (0–255). Simultaneous operations use the same pre-edge state. Reset overrides both requests.</p>
    {error ? <div role="alert" className="fx-notice">{error}</div> : preview.error ? <Notice error={preview.error} retry={preview.refetch}/> :
      <p className="fx-strip" role="status">{data ? <>Prediction · {cycles} cycles · Stimulus <code>{short(data.stimulus_sha256)}</code> · Saving creates a draft only.</> : 'Checking inputs…'}</p>}
    <div className="fx-rows">
      <div className="fx-operation fx-head" aria-hidden="true"><span>#</span><span>Operation</span><span>Input / count</span>
        <span>Requests</span><span>Predicted output</span><span>Edit row</span></div>
      {rows.map((s,i) => {
        const set = (change: Partial<Row>) => edit(rows.map((o,j) => j === i ? {...s,...change} : o))
        const p = data?.expected.filter(e => e.operation_index === i)
        const first = p?.[0], last = p?.at(-1)
        return <div className="fx-operation" key={s.key} role="group" aria-label={'Operation ' + i}>
          <strong>{i}</strong>
          <select id={s.key} aria-label={'Operation ' + i} value={s.op} onChange={e => {
            const op = e.target.value as Row['op']
            set({op,reset:false,read:op === 'cycle',write:op === 'cycle'})
          }}>
            <option value="reset">Reset</option><option value="idle">Idle</option><option value="read">Read</option>
            <option value="write">Write</option><option value="cycle">Simultaneous</option>
          </select>
          <div>{valued(s) ? <input value={s.input} aria-invalid={!numberInput(s.input)} aria-label={'Value ' + i}
            maxLength={8} onChange={e => set({input:e.target.value})}/> :
            counted(s) && <label className="fx-inline"><input aria-label={'Cycles ' + i} value={s.count} maxLength={3}
              inputMode="numeric" aria-invalid={!countOK(s.count)} onChange={e => set({count:e.target.value})}/> ×</label>}</div>
          <div className="fx-inline">{s.op === 'cycle' && (['reset','read','write'] as const).map(k =>
            <label key={k}><input type="checkbox" aria-label={k + ' ' + i} checked={s[k]} onChange={e => set({[k]:e.target.checked})}/>{k === 'reset' ? 'RST' : k === 'read' ? 'R' : 'W'}</label>)}</div>
          <div>{first && last ? <><small>Cycle {first.cycle}{first !== last && '–' + last.cycle}</small>
            <div><strong>{last.data}</strong>{last.empty ? ' · empty' : last.full ? ' · full' : ''}</div></> : '—'}</div>
          <div className="fx-inline">
            <button aria-label={'Insert after ' + i} title="Insert idle" disabled={rows.length >= 100} onClick={() => insert(i+1,{op:'idle',cycles:1})}>+</button>
            <button aria-label={'Duplicate ' + i} title="Duplicate" disabled={rows.length >= 100 || !data} onClick={() => insert(i+1,normalize(s))}>⧉</button>
            <button aria-label={'Move up ' + i} title="Move up" disabled={!i} onClick={() => move(i,-1)}>↑</button>
            <button aria-label={'Move down ' + i} title="Move down" disabled={i === rows.length-1} onClick={() => move(i,1)}>↓</button>
            <button aria-label={'Delete ' + i} title="Delete" disabled={rows.length === 1} onClick={() => edit(rows.filter(x => x !== s))}>×</button>
          </div>
        </div>
      })}
    </div>
    <div className="iv-actions">{([{op:'write',value:0}, {op:'read'}, both(), {op:'idle',cycles:1},{op:'reset',cycles:1}] as Operation[]).map(o =>
      <button key={o.op} disabled={rows.length >= 100} onClick={() => insert(rows.length,o)}>
        <Icon name="plus" size={15}/>Add {o.op === 'cycle' ? 'simultaneous' : o.op}</button>)}</div>
    {data && <><h2>Cycle preview</h2><Predictions data={data} />
      <details><summary>Normalized plan and identity</summary><PlanFacts data={data}/><pre tabIndex={0}>{JSON.stringify(data.plan,null,2)}</pre></details></>}
  </div>
}
