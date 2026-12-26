import { byte, digest, requireMatch, validID } from '../execution/model'
import type { Comparison, Result } from '../execution/model'
import { sha256 } from '../execution/api'

export const original = 'multiplier_data_bug'
export const corrected = 'multiplier_correct'
export type Fixture = typeof original | typeof corrected
export const variant = (id:Fixture) => id === original ? 'Truncated product' : 'Full product'
export const cases = [
  ['reproduce','original-failure-replay','Reproduce the failure','Repeat the original input and match the complete discrepancy at edge 6.'],
  ['witness','original-witness','Restore the high byte','Apply the same 15 edges to the full-width configuration.'],
  ['neighbor','operand-neighbor','Toggle operand A','Flip the low bit of A on valid inputs, including the reset edge.'],
  ['neighbor','drain-neighbor','Extend the drain','One more idle edge must produce no extra output.'],
  ['regression','zero-and-maximum','Zero and maximum','Check consecutive valid products, including a real zero.'],
  ['regression','reset-cancels-pipeline','Reset in flight','Clear the result before its due edge. No valid output should follow.'],
] as const

// These six identities pin the reviewed plans, independently of an admission preview.
export const plans = [
  '81844c989952096c3fb88a2cd449d6eb8ce1ca4bd442501a05c238cbf7f4c110',
  '548a7b2d099c92693974656392b7bb57273c4b9a3ef894d2b87f5d24f2420b6c',
  'ad64de83c4c359ee4d6587b994c0e90bd72dff8c6a5f05d4c74c69dce2f605af',
  'b1fac4db6f8a97537153b5e3819a375dd49095ba806071012a66097fb9e65372',
  'd9fac869da49938564392b22e1522960e6fef0a050f36a444cdd9bcdf8bbde0a',
  'f3bd4c5fb4865147291d12d3a7dffed3e3f423adec8a117df2572059232622ff',
]
export const suite = '429071fa673c32fbb9cf7701688cfeda2ba7b108ab55a10b4a3a92c1c55beec7'
export const signature = 'f76b6e4e6e04da30ade43b83f613130e86924a126b96ea513d6a67bab0710af1'
export const checker = '7e927b441b5d4ab9e4262d114f7372bf508b04d5a02cdc189c3694ed56dd628e'
export const contract = 'c0d4141269fec5a2c191fc50339caaf99a9341cd68277abc24d0738317ced003'
export const sourceHash = (fixture:Fixture) => fixture === original ?
  'd5a2e5426cccf79dbbf9d847a60535a3d130e003f11d079b2a36293bd62a9fb3' :
  '9a26cbb691e692540fa9d403b8bbd86cb72e2d66c0a0de0e8e62da82610c2ba2'

export type Input = { operation_index:number; a:number; b:number; reset:boolean; valid:boolean }
export type Pin = { cycle:number; valid:boolean; product:number }
export type Prediction = Omit<Pin,'product'> & { operation_index:number;reset:boolean;product:number|null }
type Operation = {op:'reset'|'idle'; cycles:number} | {op:'multiply';a:number;b:number} | (Omit<Input,'operation_index'> & {op:'cycle'})
export type Plan = {
  experiment_id:string; fixture_id:Fixture; contract_id:string; schema_version:string; target:string; adapter:string
  seed:number; objective_ids:string[]; parameters:{width:number;latency:number}; operations:Operation[]
  budget:{max_cycles:number;wall_time_seconds:number;max_artifact_bytes:number}
}
export type Preview = {
  plan:Plan; plan_hash:string; source:string; variant:number; source_file_hash:string
  identity:NonNullable<Result['identity']>; stimulus:Input[]; expected:Prediction[]; cycle_count:number
  stimulus_sha256:string; stimulus_size:number; applied_cycles_sha256:string; driver_hash:string; runner_hash:string; job_hash:string
}
export type JobLink = { job_id:string; execution_status:string; reason:string|null; report_ready:boolean }
export type Summary = {
  id:string; project_id:Fixture; execution_status:string; verdict:string|null; source_attempt_id:string|null
  created_at:string; updated_at:string; jobs?:JobLink[]
  attempts:{id:string;experiment_record_id:string;execution_status:string;verdict:string|null;created_at:string
    result?:Omit<Result,'trace'>|null}[]
}
export type Detail = Preview & Summary & {
  release_id:string; job_id:string|null; ordinal:number|null; original_attempt_id:string|null
  evidence_unavailable:boolean; replay_ready:boolean; replay_reason:string|null; repair_ready:boolean
  observed:Pin[]|null; comparison:Comparison|null; contract_snapshot:object
}
export const attempt = (c:Summary) => c.attempts[0]?.id
export const title = (c:Summary) => variant(c.project_id) + (c.source_attempt_id ? ' · Replay' : '')
export const measured = (c:Detail) => !c.evidence_unavailable && c.execution_status === 'completed' &&
  (c.verdict === 'pass_within_scope' || c.verdict === 'design_mismatch')
export const sorted = (value:unknown) => JSON.stringify(value,(_key,v) =>
  v && typeof v === 'object' && !Array.isArray(v) ? Object.fromEntries(Object.keys(v).sort().map(k => [k,v[k]])) : v)
export const hashText = (text:string) => sha256(new TextEncoder().encode(text).buffer)

export function expand(operations:Operation[]) {
  const inputs:Input[] = []
  for (const [operation_index,op] of operations.entries()) {
    const count = 'cycles' in op ? op.cycles : 1
    requireMatch(Number.isSafeInteger(count) && count >= 1 && inputs.length + count <= 16)
    const reset = op.op === 'reset' || op.op === 'cycle' && op.reset
    const valid = op.op === 'multiply' || op.op === 'cycle' && op.valid
    const a = 'a' in op ? op.a : 0, b = 'b' in op ? op.b : 0
    requireMatch(byte(a) && byte(b) && typeof reset === 'boolean' && typeof valid === 'boolean')
    for (let i=0;i<count;i++) inputs.push({operation_index,a,b,reset,valid})
  }
  requireMatch(inputs[0]?.reset)
  return inputs
}

// The independent checker owns verdicts. These checks prevent display of shifted,
// incomplete or cross-attempt data, including on reset and invalid cycles.
export async function checkPreview(p:Preview,fixture:Fixture,planHash?:string) {
  const {plan,identity}=p
  requireMatch((fixture === original || fixture === corrected) && plan.fixture_id === fixture &&
    plan.budget.wall_time_seconds === 30 && plan.parameters.width === 8 && plan.parameters.latency === 2 &&
    p.variant === (fixture === original ? 2 : 0) && p.plan_hash === identity.experiment_hash &&
    (planHash ? p.plan_hash === planHash : plans.includes(p.plan_hash)) && identity.source_hash === sourceHash(fixture) &&
    identity.checker_hash === checker && identity.contract_hash === contract && typeof p.source === 'string')
  const inputs = expand(plan.operations)
  const stimulus = sorted(inputs)
  // In arithmetic.v1 wall time is the sole floating-point field. Python emits 30.0.
  const canonical = sorted(plan).replace('"wall_time_seconds":30}', '"wall_time_seconds":30.0}')
  const [planDigest,source,bytes,sourceIdentity] = await Promise.all([hashText(canonical),hashText(p.source),hashText(stimulus),
    hashText(sorted({source:p.source_file_hash,variant:p.variant,parameters:plan.parameters}))])
  requireMatch(source === p.source_file_hash && planDigest === p.plan_hash && sourceIdentity === identity.source_hash &&
    bytes === p.stimulus_sha256 && stimulus.length === p.stimulus_size && inputs.length === p.cycle_count &&
    sorted(inputs) === sorted(p.stimulus) && p.expected.length === inputs.length)
  inputs.forEach(({operation_index,reset},cycle) => {
    const due = inputs[cycle-2]
    const valid = !!due?.valid && !due.reset && !inputs[cycle-1].reset && !reset
    const product = reset ? 0 : valid ? due.a*due.b : null
    requireMatch(sorted(p.expected[cycle]) === sorted({cycle,operation_index,reset,valid,product}))
  })
  return p
}

export function checkSummary(c:Summary) {
  requireMatch(validID(c.id) && [original,corrected].includes(c.project_id) &&
    (c.source_attempt_id === null || validID(c.source_attempt_id)) && typeof c.execution_status === 'string' &&
    c.attempts.length <= 1 && c.attempts.every(a => validID(a.id) && validID(a.experiment_record_id)) &&
    (!c.jobs || c.jobs.every(j => validID(j.job_id) && typeof j.execution_status === 'string')))
  return c
}

export const mismatch = (p:Prediction,m:Pin) => p.valid !== m.valid || p.product !== null && p.product !== m.product
export function checkMeasurements(c:Detail) {
  if (!measured(c)) return
  const a = c.attempts[0], r = a?.result, m = c.observed
  requireMatch(m && m.length === c.expected.length && r?.usage.cycles === m.length && r.verdict === c.verdict &&
    r.execution_status === 'completed' && a.execution_status === 'completed' && a.verdict === c.verdict &&
    r.identity?.experiment_hash === c.plan_hash && r.identity.source_hash === c.identity.source_hash &&
    r.identity.checker_hash === checker && r.identity.contract_hash === contract && digest(r.identity.environment_hash))
  m.forEach((s,i) => requireMatch(s.cycle === i && typeof s.valid === 'boolean' && Number.isSafeInteger(s.product) &&
    s.product >= 0 && s.product <= 65535 && Object.keys(s).length === 3))
  const first = m.findIndex((s,i) => mismatch(c.expected[i],s))
  const sig = r.failure_signature
  if (first === -1) return requireMatch(!sig && c.verdict === 'pass_within_scope')
  const expected = c.expected[first], actual = m[first]
  const valid = expected.valid !== actual.valid
  requireMatch(sig && c.verdict === 'design_mismatch' && sig.first_cycle === first &&
    sig.failure_class === (valid ? 'arithmetic.valid' : 'arithmetic.product') &&
    sig.requirement_id === (expected.reset ? 'ARITH_RESET' : valid ? 'ARITH_LATENCY' : 'ARITH_PRODUCT') &&
    sig.expected === (valid ? expected.valid ? 'True' : 'False' : String(expected.product)) &&
    sig.observed === (valid ? actual.valid ? 'True' : 'False' : String(actual.product)) && digest(sig.signature_hash))
}
export async function checkDetail(c:Detail,id?:string,selected?:string) {
  checkSummary(c)
  requireMatch((!id || c.id === id) && (!selected || attempt(c) === selected) &&
    (c.job_id === null ? c.ordinal === null : validID(c.job_id) && validID(c.original_attempt_id) &&
      c.ordinal != null && Number.isInteger(c.ordinal) && c.ordinal >= 1 && c.ordinal <= 6))
  await checkPreview(c,c.project_id,c.ordinal ? plans[c.ordinal-1] : undefined)
  checkMeasurements(c)
  if (c.repair_ready) {
    const s = c.attempts[0]?.result?.failure_signature
    requireMatch(measured(c) && !c.job_id && c.plan_hash === plans[0] && s?.signature_hash === signature &&
      s.first_cycle === 6 && s.expected === '65025' && s.observed === '1')
  }
  return c
}
