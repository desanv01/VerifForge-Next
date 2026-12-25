import { createContext, useContext, useEffect, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Client, preference, remember } from './api'
import { design, label, short, variant } from './model'
import type { Campaign, Preview, Project, Scope, Summary } from './model'
import { Icon, Verdict, Facts } from '../views/shared'

export const panels = ['Trace','Stimulus','Source','Evidence','Compare','History','Identity'] as const
export type Panel = typeof panels[number]
export type Page = { id: string; attempt?: string; panel?: Panel }
export type Desk = {
  api: Client; scope: Scope; projects: Project[]; records: Summary[]; busy: boolean
  open: (page: Page) => void; copy: (c: Campaign) => void
  mutate: (operation: () => Promise<void>) => void
}
export const Workspace = createContext<Desk | null>(null)
export const useDesk = () => useContext(Workspace)!
export const locationFor = (row: Summary, panel?: Panel): Page => ({ id: row.id, attempt: row.attempts[0]?.id, panel })
export const title = (row: Summary) => variant(row.project_id) + (row.source_attempt_id ? ' · Replay' : '')
export const identity = (row: Summary) => row.attempts[0]?.id ?? row.id

export function useSaved<T>(key: string, fallback: T, valid: (v: T) => boolean) {
  const [value, set] = useState(() => preference(key,fallback,valid))
  useEffect(() => { remember(key,value) },[key,value])
  return [value,set] as const
}

export function Notice({ error, retry }: { error: unknown; retry?: () => void }) {
  return <div className="fx-notice" role="alert">
    {error instanceof Error && !(error instanceof TypeError) ? error.message : 'Connection lost. Check the local workspace and reconnect.'}
    {retry && <button onClick={retry}>Try again</button>}
  </div>
}

export function Outcome({ row }: { row: Summary }) {
  return <div className="iv-actions">
    <span>{label(row.execution_status)}</span>
    {design(row) ? <Verdict mismatch={row.verdict === 'design_mismatch'} /> :
      <span className="iv-badge">{row.verdict ? label(row.verdict) + ' · ' : ''}No design verdict</span>}
  </div>
}

export function PlanFacts({ data }: { data: Preview }) {
  return <Facts rows={[
    ['Stimulus SHA-256 · ' + data.stimulus_size.toLocaleString() + ' B',data.stimulus_sha256],
    ['Plan SHA-256',data.identity.experiment_hash],['Source set SHA-256',data.identity.source_hash],
    ['fifo.sv SHA-256',data.source_file_hash],['Checker SHA-256',data.identity.checker_hash],
    ['Contract SHA-256',data.identity.contract_hash],['Driver SHA-256',data.driver_hash],['Runner SHA-256',data.runner_hash],
  ]} />
}

export function Budget({ data: { plan } }: { data: Preview }) {
  return <p>8-bit unsigned · Depth 4 · {plan.contract_id} · {plan.budget.max_cycles} cycles max · {plan.budget.wall_time_seconds} s · {plan.budget.max_artifact_bytes / 1048576} MiB</p>
}

export function Predictions({ data }: { data: Preview }) {
  return <div className="iv-scroll" tabIndex={0} role="region" aria-label="Predicted cycles">
    <table className="iv-table">
      <caption>Prediction only · Reset takes priority. Acceptance uses the queue before the edge.</caption>
      <thead><tr>{['Cycle','Op','Reset','In','Request R/W','Predicted R/W','Output','Full','Empty'].map(x => <th scope="col" key={x}>{x}</th>)}</tr></thead>
      <tbody>{data.stimulus.map((s,i) => {
        const p = data.expected[i]
        return <tr key={i}><th scope="row">{i}</th><td>{s.operation_index}</td><td>{+s.reset}</td><td>{s.value}</td>
          <td>{+s.read} / {+s.write}</td><td>{+p.accepted_read} / {+p.accepted_write}</td>
          <td>{p.data}</td><td>{+p.full}</td><td>{+p.empty}</td></tr>
      })}</tbody>
    </table>
  </div>
}

export function Download({ name, load, children }: {
  name: string; load: (signal: AbortSignal) => Promise<Blob>; children: string
}) {
  const controller = useRef<AbortController | null>(null)
  const [status,set] = useState('')
  useEffect(() => () => { controller.current?.abort() },[])
  async function download() {
    if (controller.current) return
    const request = new AbortController()
    controller.current = request
    set('Checking…')
    try {
      const data = await load(request.signal)
      request.signal.throwIfAborted()
      const link = document.createElement('a')
      link.href = URL.createObjectURL(data)
      link.download = name.replace(/[^a-zA-Z0-9._-]/g,'_')
      link.click()
      setTimeout(() => URL.revokeObjectURL(link.href),30000)
      set('Verified · ' + data.size.toLocaleString() + ' B')
    } catch {
      if (!request.signal.aborted) set('Download blocked. Check file integrity and access.')
    } finally { controller.current = null }
  }
  return <div className="fx-download"><button disabled={status === 'Checking…'} onClick={() => void download()}>
    <Icon name="download" />{children}</button><small role="status">{status}</small></div>
}

export function OtherAttempt({ selected, set, current }: { selected: string; set: (id: string) => void; current: Campaign }) {
  const { records } = useDesk()
  const choices = records.filter(r => r.id !== current.id && design(r))
  return <label className="fx-field">Compare with
    <select value={selected} onChange={e => set(e.target.value)}>
      <option value="">Select a checked attempt</option>
      {selected && !choices.some(c => identity(c) === selected) && <option value={selected}>Unavailable · {selected}</option>}
      {choices.map(row => <option key={row.id} value={identity(row)}>{title(row)} · {short(identity(row))} · {label(row.verdict!)}</option>)}
    </select></label>
}
export function useOther(selected: string) {
  const { api, records } = useDesk()
  const row = records.find(r => r.attempts[0]?.id === selected && design(r))
  return useQuery({
    queryKey: ['compared',selected,row?.id], enabled: !!selected,
    queryFn: async ({ signal }) => {
      if (!row) throw new Error('The selected comparison is unavailable. Select another checked attempt.')
      const campaign = await api.campaign(row.id,selected,signal)
      if (campaign.evidence_unavailable) throw new Error('The selected comparison has unavailable evidence. Check the original files.')
      return campaign
    },
  })
}
