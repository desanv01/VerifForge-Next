import { byte, digest, requireMatch, validID } from '../execution/model'
import type { Fixture, Operation } from '../execution/model'

export type Mode = 'live' | 'rehearsal'
export type Cycle = Extract<Operation,{op:'cycle'}>
export type Proposal = {
  id:string; call_id:string|null; round:number; origin:'model'|'edited'|'manual'; parent_id:string|null
  seed:number; operations:Cycle[]; occupancy:number[]; plan_sha256:string; stimulus_sha256:string; created_at:number
}
export type Preview = {
  payload:string; sha256:string; bytes:number; model:string; destination:string
  reservation:{prompt_tokens:number;completion_tokens:number;peak_usd:string;tariff:string}
  schema_sha256:string; prompt_sha256:string; context_sha256:string
}
export type Usage = {
  prompt_tokens:number|null; completion_tokens:number|null; total_tokens:number|null
  prompt_cache_hit_tokens:number|null; prompt_cache_miss_tokens:number|null
  peak_usd:string|null; off_peak_usd:string|null; tariff:string; invoice_usd:null; known:boolean; overrun:boolean
  calculated_usd:string|null; period:string; time_basis:string
}
export type Call = {
  id:string; round:number; state:string; created_at:number; expires_at:number; sha256:string
  feedback_id:string|null; feedback_sha256:string|null; preview:Preview; reason:string|null
  usage:Usage|null; identity:object|null; response_sha256:string|null
}
export type Run = {
  id:string; proposal_id:string; kind:'original'|'replay'; campaign_id:string; attempt_id:string
  execution_status:string; verdict:string|null; created_at:number; evidence_unavailable:boolean
}
type Feedback = {
  id:string; attempt_id:string; sha256:string; created_at:number
  data:{operations:Cycle[];execution_status:string;verdict:string;coverage:{cycles:number;occupied_reset:number}
    first_difference:null|{cycle:number;requirement:string;expected:boolean|number;observed:boolean|number}}
}
export type Investigation = {
  id:string; project_id:Fixture; question:string; mode:Mode; created_at:number; expires_at:number
  revision:number; release_id:string; workspace_id:string; generation:string
  calls:Call[]; proposals:Proposal[]; runs:Run[]; feedback:Feedback|null
  events:{kind:string;revision:number;created_at:number;object_id:string}[]
  report_sha256:string|null; report_size:number|null
}
export type Library = {items:Investigation[]; mode:Mode; remaining:number; held:boolean}
export type Edit = {id:string; revision:number; parent_id:string|null; seed:string; rows:(Omit<Cycle,'value'>&{value:string})[]}
export type Draft = {question:string; project_id:Fixture}
export const question = 'Does reset clear a nonempty FIFO when read and write are asserted together?'
export const projectName = (id:Fixture) => id === 'fifo_correct' ? 'Correct FIFO' : 'Reset while occupied'
export const time = (seconds:number) => new Date(seconds*1000).toLocaleString()
export const pending = (c:Call) => ['pending','claimed','invoked'].includes(c.state)
export const isChecked = (r:Run) => !r.evidence_unavailable && r.execution_status === 'completed' &&
  ['design_mismatch','pass_within_scope'].includes(r.verdict ?? '')
export const sameRow = (a:Cycle,b:Cycle) => a.reset === b.reset && a.read === b.read && a.write === b.write && a.value === b.value
export const samePlan = (a:Cycle[],b:Cycle[]) => a.length === b.length && a.every((row,i) => sameRow(row,b[i]))
export const unique = (items:{id:string}[]) => items.every(x => validID(x.id)) && new Set(items.map(x => x.id)).size === items.length

// Predict occupancy from pre-edge state. Acceptance shown here is never a measured pin.
export function occupancy(rows:Cycle[]) {
  let n = 0
  return rows.map(r => n = r.reset ? 0 : n + Number(r.write && n < 4) - Number(r.read && n > 0))
}
export function invalidPlan(rows:Cycle[],seed:number) {
  if (!Number.isInteger(seed) || seed < 0 || seed > 4294967295) return 'Enter a seed from 0 to 4,294,967,295.'
  if (rows.length < 4 || rows.length > 12) return 'Use 4 to 12 cycles.'
  if (!rows[0].reset) return 'Assert reset on cycle 0.'
  if (rows.some(r => r.op !== 'cycle' || !byte(r.value) || [r.reset,r.read,r.write].some(x => typeof x !== 'boolean')))
    return 'Each input must be an unsigned byte from 0 to 255.'
  const counts = occupancy(rows)
  if (!rows.some((r,i) => i > 0 && i < rows.length-1 && r.reset && r.write && r.read && counts[i-1] > 0))
    return 'Fill at least one slot. Assert reset, read and write together while occupied, then add an observation cycle.'
}

export function checkInvestigation(s:Investigation,id?:string) {
  requireMatch(validID(s.id) && (!id || s.id === id) && ['live','rehearsal'].includes(s.mode) &&
    ['fifo_reset_bug','fifo_correct'].includes(s.project_id) && typeof s.question === 'string' && s.question.length <= 240 &&
    Number.isSafeInteger(s.revision) && s.revision >= 0 && Number.isFinite(s.expires_at) &&
    unique(s.calls) && unique(s.proposals) && unique(s.runs) && Array.isArray(s.events) &&
    s.calls.length <= 2 && s.runs.length <= 2)
  for (const c of s.calls) {
    requireMatch([1,2].includes(c.round) && digest(c.sha256) && c.preview.sha256 === c.sha256 &&
      typeof c.state === 'string' && typeof c.preview.payload === 'string')
    if (c.round === 2) requireMatch(s.feedback && c.feedback_id === s.feedback.id && c.feedback_sha256 === s.feedback.sha256)
  }
  for (const p of s.proposals) {
    requireMatch([1,2].includes(p.round) && digest(p.plan_sha256) && digest(p.stimulus_sha256) &&
      !invalidPlan(p.operations,p.seed) && p.occupancy.length === p.operations.length &&
      occupancy(p.operations).every((n,i) => p.occupancy[i] === n))
    if (p.origin === 'model') requireMatch(s.calls.some(c => c.id === p.call_id && c.round === p.round &&
      (c.state === 'accepted' || (p.round === 2 && c.state === 'repeated'))))
  }
  const parent = s.runs.find(r => r.kind === 'original')
  for (const r of s.runs) {
    requireMatch(parent && validID(r.attempt_id) && validID(r.campaign_id) && r.proposal_id === parent.proposal_id &&
      s.proposals.some(p => p.id === r.proposal_id && p.round === 1) &&
      (r === parent || (r.kind === 'replay' && r.campaign_id !== parent.campaign_id && r.attempt_id !== parent.attempt_id)))
  }
  const f = s.feedback
  if (f) requireMatch(parent && f.attempt_id === parent.attempt_id && digest(f.sha256) && validID(f.id) &&
    samePlan(s.proposals.find(p => p.id === parent.proposal_id)!.operations,f.data.operations))
  return s
}
