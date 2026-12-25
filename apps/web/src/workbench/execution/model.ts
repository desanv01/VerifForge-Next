import type { Sample } from '../types'

export type Fixture = 'fifo_correct' | 'fifo_reset_bug'
export type Operation =
  | { op: 'reset' | 'idle'; cycles: number }
  | { op: 'read' }
  | { op: 'write'; value: number }
  | { op: 'cycle'; reset: boolean; read: boolean; write: boolean; value: number }
export type Plan = {
  experiment_id: string
  fixture_id: Fixture
  contract_id: 'fifo-v1'
  operations: Operation[]
  parameters: { width: number; depth: number }
  budget: { max_cycles: number; wall_time_seconds: number; max_artifact_bytes: number }
}
export type Input = Pick<Sample, 'operation_index' | 'reset' | 'read' | 'write' | 'value'>
type Expected = {
  cycle: number; operation_index: number; accepted_read: boolean; accepted_write: boolean
  data: number; empty: boolean; full: boolean
}
type Identity = {
  source_hash: string; checker_hash: string; contract_hash: string; experiment_hash: string
  environment_hash?: string
}
export type Preview = {
  plan: Plan; identity: Identity; stimulus: Input[]; expected: Expected[]
  stimulus_sha256: string; stimulus_size: number; canonical_sha256: string
  source_file_hash: string; driver_hash: string; runner_hash: string
}
export type Project = Preview & { id: Fixture; name: string; adapter_id: string }
type Signature = {
  requirement_id: string; failure_class: string; first_cycle: number
  expected: string; observed: string; signature_hash: string
}
export type Result = {
  attempt_id: string; identity: Identity | null; verdict: string | null; execution_status: string
  trace: Omit<Sample, keyof Omit<Input,'operation_index'>>[]
  failure_signature: Signature | null
  tool_versions: { name: string; version: string }[]
  requirement_coverage: string[]; uncertainties: string[]
  usage: { wall_time_seconds: number; cycles: number; artifact_bytes: number }
}
export type Summary = {
  id: string; project_id: Fixture; execution_status: string; verdict: string | null
  source_attempt_id: string | null; created_at: string; updated_at: string
  attempts: { id: string; experiment_record_id: string; execution_status: string; verdict: string | null; result?: Result | null }[]
}
export type Campaign = Summary & Preview & {
  evidence_unavailable?: boolean
  comparison: Comparison | null; replay_ready: boolean; replay_reason: string | null
  release_id: string; contract_snapshot: object
}
export type Comparison = {
  first_id: string; second_id: string; first_difference: number | null; status: string
  exact_replay: boolean; reproduced: boolean; same_stimulus: boolean; same_trace: boolean; same_signature: boolean
  same_environment: boolean; same_source: boolean; same_checker: boolean; same_contract: boolean
  same_plan: boolean; same_tools: boolean; same_release: boolean
}
export type Events = { campaign_id: string; items: { sequence: number; kind: string; created_at: string; payload: object }[] }
export type BlobRef = { sha256: string; size_bytes: number }
export type Artifact = BlobRef & { artifact_id: string; path: string; media_type: string; downloadable: boolean }
export type ExportJob = { id: string; attempt_id: string; status: string; error_type: string | null; sha256: string | null; size_bytes: number | null }
export type Verification = BlobRef & { status: 'matches_selected_export' | 'unverified' | 'different_attempt' | 'corrupt_or_unsupported'; manifest: Record<string,unknown> | null }
export type Scope = {
  workspace_id: string; generation: string; release_id: string; display_name: string
  checked_at: number; expires_at: number; state: string; paired: boolean; csrf_token: string
  capabilities: Record<'data'|'queue'|'simulation'|'export', 'ready'|'disabled'|'unavailable'>; reason: string | null
}
export const variant = (id: Fixture) => id === 'fifo_correct' ? 'Correct' : 'Reset defect'
export const short = (id: string) => id.length > 14 ? id.slice(0,8) + '…' + id.slice(-4) : id
export const label = (key: string) => key.charAt(0).toUpperCase() + key.slice(1).replaceAll('_',' ')
export const active = (status: string) => ['pending','queued','preparing','running','finalizing','cancelling','cancel_requested'].includes(status)
export const runnable = (s: Scope) => s.capabilities.simulation === 'ready' && s.capabilities.queue === 'ready'
export const design = (row: Summary) => row.execution_status === 'completed' && ['pass_within_scope','design_mismatch'].includes(row.verdict ?? '')
export function requireMatch(ok: unknown): asserts ok {
  if (!ok) throw new Error('The response does not match the selected record. Reopen it or check the execution workspace.')
}
export const validID = (s: unknown): s is string => typeof s === 'string' && /^[a-zA-Z0-9_-]{1,128}$/.test(s)
export const digest = (s: unknown): s is string => typeof s === 'string' && /^[a-f0-9]{64}$/.test(s)
export const byte = (s: unknown) => typeof s === 'number' && Number.isInteger(s) && s >= 0 && s < 256
export const mismatch = (s: Sample) => s.expected_data !== s.observed_data || s.expected_empty !== s.observed_empty || s.expected_full !== s.observed_full
export const difference = (a: Sample, b: Sample) => (Object.keys(a) as (keyof Sample)[]).some(k => a[k] !== b[k])

export function expand(ops: Operation[]) {
  const rows: Input[] = []
  for (const [operation_index, op] of ops.entries()) {
    const n = 'cycles' in op ? op.cycles : 1
    requireMatch(Number.isSafeInteger(n) && n >= 1 && rows.length + n <= 100)
    for (let i = 0; i < n; i++) rows.push({
      operation_index, reset: op.op === 'reset' || (op.op === 'cycle' && op.reset),
      read: op.op === 'read' || (op.op === 'cycle' && op.read),
      write: op.op === 'write' || (op.op === 'cycle' && op.write),
      value: 'value' in op ? op.value : 0,
    })
  }
  return rows
}

export function checkPreview(p: Preview, project: Fixture, submitted = p.plan) {
  requireMatch(['fifo_correct','fifo_reset_bug'].includes(project) && p.plan.fixture_id === project &&
    p.plan.contract_id === 'fifo-v1' && p.plan.parameters.depth === 4 && p.plan.parameters.width === 8 &&
    digest(p.stimulus_sha256) && p.stimulus_size > 0)
  const inputs = expand(submitted.operations)
  requireMatch(inputs[0]?.reset && inputs.length === p.expected.length && inputs.length === p.stimulus.length)
  inputs.forEach((input, i) => {
    const s = p.stimulus[i], pred = p.expected[i]
    requireMatch((Object.keys(input) as (keyof Input)[]).every(k => input[k] === s[k]) && byte(s.value) &&
      pred.cycle === i && pred.operation_index === input.operation_index && byte(pred.data) &&
      [pred.empty,pred.full,pred.accepted_read,pred.accepted_write,s.read,s.write,s.reset].every(x => typeof x === 'boolean'))
  })
  return p
}

// Bind every observation to its original request and to the independent prediction.
// Invalid evidence must never turn into a discrepancy marker or a passing view.
export function samples(c: Campaign): Sample[] {
  checkPreview(c, c.project_id)
  if (!design(c) || c.evidence_unavailable) return []
  const a = c.attempts[0], result = a?.result
  requireMatch(result && result.execution_status === 'completed' && a.verdict === c.verdict && result.verdict === c.verdict &&
    result.trace.length === c.stimulus.length)
  const rows = c.stimulus.map((input,i) => {
    const r = result.trace[i], p = c.expected[i]
    requireMatch(r.cycle === i && input.operation_index === r.operation_index &&
      r.read_accepted === p.accepted_read && r.write_accepted === p.accepted_write &&
      r.expected_data === p.data && r.expected_empty === p.empty && r.expected_full === p.full &&
      byte(r.observed_data) && typeof r.observed_empty === 'boolean' && typeof r.observed_full === 'boolean')
    return { ...r, ...input }
  })
  const first = rows.find(mismatch)
  requireMatch(first ? c.verdict === 'design_mismatch' && first.cycle === result.failure_signature?.first_cycle
    : c.verdict === 'pass_within_scope' && !result.failure_signature)
  return rows
}
export function checkSummary(row: Summary) {
  requireMatch(validID(row.id) && ['fifo_correct','fifo_reset_bug'].includes(row.project_id) &&
    row.attempts.length <= 1 && row.attempts.every(a => validID(a.id)) && (!design(row) || row.attempts.length === 1))
  return row
}
export function checkCampaign(c: Campaign, campaignID?: string, attemptID?: string) {
  checkSummary(c)
  requireMatch((!campaignID || c.id === campaignID) && (!attemptID || c.attempts[0]?.id === attemptID))
  samples(c)
  return c
}
