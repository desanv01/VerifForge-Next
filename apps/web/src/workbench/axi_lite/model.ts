import { digest, requireMatch, validID } from '../execution/model'
import type { Comparison, Result } from '../execution/model'
import { sha256 } from '../execution/api'
import { ledger } from './ledger'

export const original = 'axil_strobe_bug'
export const corrected = 'axil_registers_correct'
export type Fixture = typeof original | typeof corrected
export const variant = (id:Fixture) => id === original ? 'Ignored byte strobes' : 'Honored byte strobes'
export const cases = [
  ['reproduce','original-failure-replay','Reproduce the failure','Repeat the parent and match the entire read discrepancy at edge 7.'],
  ['witness','original-witness','Corrected witness','Change only MUTANT. Read 11BB33DD at edge 7 with OKAY.'],
  ['neighbor','payload-neighbor','Toggle WDATA bit 0','Toggle the low bit on all nine rows, even while invalid. Read 11BB33DC at edge 7.'],
  ['neighbor','settlement-neighbor','Extend the drain','Append one quiet edge. No duplicate response or pending work through edge 9.'],
  ['regression','axil-order','Separated write','Accept AW at 2 and W at 3. Expect B at 4 and read 11223344 at 9.'],
  ['regression','axil-response','Stalled response','Hold BVALID and OKAY through two stalled edges. Transfer once at 5. No readback.'],
  ['regression','axil-register-regression','Register regression','Both write orders, 16 masks, collision, invalid addresses, stalls and reset cancellation.'],
] as const

// Reviewed identities only. Plans, RTL and every displayed row come from the paired API.
export const plans = [
  'a9549965bf3c0edadde2c93aa887c433d20697eaf8fc15875446edd6bb455ccf',
  '95fb4b9161524777a48c62714184bd7872916fe881c080a6d22524a6406c2f37',
  'db2a7659ee3d72a2d3fad9f7a567b5c2d8e235a065014d8d7c5f7d9906aa5547',
  '32b85c55514b87bf4a42f96dc5a67d6d1ba0157a4b69fd8004e0a72a3b820084',
  '915f7599eaf7d48f7bbe83d4af9f2b5037093793b391c9d3c3f4670a97331777',
  '13dfd5a8ce588de574c76d7ae22825c3607ead653a54b78ecb00033e3a874492',
  '4599294cc0ee9fa1f5d3b54cd695472cb652f2a617b3f06548bf2d9208aa8c46',
]
export const suite = 'f4a2497105c9f1e88b1cc51196942d7e519989f822a82f63cfc7034b773911c0'
export const signature = '94a92ca3c042d3481c194c6a1220017ac61df37eebdcc4428165d3a50789aa69'
export const checker = 'e5e79ca257a56ce14ee98ff71d58bd991cb188ada0b87132c3022af1b149b060'
export const contract = '6e2511a28604b4492580d0b2b88512f8dace18c75e17bb82833ed52785dff903'
export const sourceHash = (fixture:Fixture) => fixture === original ?
  '8bb7323614ad7aee879150885eccdcb792fc2f74dbf5de4d584493a8a77d222b' :
  '7089968dd17cb16274b3f43b61e4c05dccc57060af51df78de51ffcf58bcfbc9'
export const harness = {
  contracts_hash:'67c6d17e047be8fad4b8caf7fdb41949d206440e1eb6188c7233b94942dc45eb',
  sim_test_hash:'6f52009d7cf9eb28d3bd9dcacf50a78bdc88a59d38c59b48b17b2cbe78c0c9f4',
  sim_job_hash:'2391f8ac1c20590a11b6a40254f2f86e2b493b7f73ab8f6779be5f01261150f6',
  runner_hash:'e1a26db5ff98384ebce692527587ad4932bd94f018b71825af69d3130cb3eb66',
}

export type Input = {
  reset_n:boolean; aw_valid:boolean; aw_addr:number; aw_prot:number; w_valid:boolean; w_data:number
  w_strb:number; b_ready:boolean; ar_valid:boolean; ar_addr:number; ar_prot:number; r_ready:boolean
}
export type Pin = {
  cycle:number; aw_ready:boolean; w_ready:boolean; b_valid:boolean; b_resp:number
  ar_ready:boolean; r_valid:boolean; r_data:number; r_resp:number
}
type Check = {
  schema_version:string; verdict:string; checked_cycles:number; registers:number[]; uncertainties:string[]
  failure:{cycle:number; requirement_id:string; failure_class:string; expected:string; observed:string}|null
}
export type Plan = {
  experiment_id:string; fixture_id:Fixture; contract_id:string; schema_version:string; target:string; adapter:string
  seed:number; objective_ids:string[]; parameters:Record<string,number>; cycles:Input[]
  budget:{max_cycles:number;wall_time_seconds:number;max_artifact_bytes:number}
}
export type Preview = typeof harness & {
  plan:Plan; plan_hash:string; source:string; variant:number; source_file_hash:string
  identity:NonNullable<Result['identity']>; stimulus:Input[]; cycle_count:number
  stimulus_sha256:string; stimulus_size:number; applied_cycles_sha256:string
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
  evidence_state:'none'|'verified'|'missing'|'damaged'|'unpublished'
  evidence_unavailable:boolean; replay_ready:boolean; replay_reason:string|null; repair_ready:boolean
  check:Check|null; observed:Pin[]|null; comparison:Comparison|null; contract_snapshot:object
}
export const attempt = (c:Summary) => c.attempts[0]?.id
export const title = (c:Summary) => variant(c.project_id) + (c.source_attempt_id ? ' · Replay' : '')
export const design = (c:Summary) => ['pass_within_scope','design_mismatch','property_failure'].includes(c.verdict ?? '')
export const measured = (c:Detail) => c.evidence_state === 'verified' && !c.evidence_unavailable && c.execution_status === 'completed' &&
  design(c)
export const sorted = (value:unknown) => JSON.stringify(value,(_key,v) =>
  v && typeof v === 'object' && !Array.isArray(v) ? Object.fromEntries(Object.keys(v).sort().map(k => [k,v[k]])) : v)
export const hashText = (text:string) => sha256(new TextEncoder().encode(text).buffer)


export const planDigest = (plan:object) => hashText(sorted(plan).replace('"wall_time_seconds":120}', '"wall_time_seconds":120.0}'))
export async function checkPreview(p:Preview,fixture:Fixture,planHash?:string) {
  const {plan,identity}=p
  requireMatch((fixture === original || fixture === corrected) && plan.fixture_id === fixture &&
    p.variant === (fixture === original ? 2 : 0) && p.plan_hash === identity.experiment_hash &&
    (planHash ? p.plan_hash === planHash : plans.includes(p.plan_hash)) && identity.source_hash === sourceHash(fixture) &&
    identity.checker_hash === checker && identity.contract_hash === contract && typeof p.source === 'string' &&
    Object.entries(harness).every(([k,h]) => p[k as keyof typeof harness] === h))
  const stimulus = sorted(plan.cycles)
  const [planHashActual,source,bytes,sourceIdentity] = await Promise.all([planDigest(plan),hashText(p.source),hashText(stimulus),
    hashText(sorted({source:p.source_file_hash,variant:p.variant,parameters:plan.parameters}))])
  requireMatch(source === p.source_file_hash && source === '07f980801f8dbc1fc1a361cd7d84e8147e36c9426990d926ad80c3371085aba9' &&
    planHashActual === p.plan_hash && sourceIdentity === identity.source_hash &&
    bytes === p.stimulus_sha256 && p.applied_cycles_sha256 === bytes && stimulus.length === p.stimulus_size &&
    plan.cycles.length === p.cycle_count && stimulus === sorted(p.stimulus))
  return p
}

export function checkSummary(c:Summary) {
  requireMatch(validID(c.id) && [original,corrected].includes(c.project_id) &&
    (c.source_attempt_id === null || validID(c.source_attempt_id)) && typeof c.execution_status === 'string' &&
    c.attempts.length <= 1 && c.attempts.every(a => validID(a.id) && validID(a.experiment_record_id)) &&
    (!c.jobs || c.jobs.every(j => validID(j.job_id) && typeof j.execution_status === 'string')))
  return c
}


const unsigned = (n:number,bits:number) => Number.isInteger(n) && n >= 0 && n < 2**bits
export function checkMeasurements(c:Detail) {
  const blocked = ['missing','damaged','unpublished'].includes(c.evidence_state)
  requireMatch(c.evidence_unavailable === blocked)
  if (!measured(c)) return requireMatch((blocked || c.evidence_state === 'none' && !design(c)) &&
    c.check === null && c.observed === null && c.comparison === null && !c.replay_ready && !c.repair_ready &&
    (!blocked || c.attempts.every(a => a.result == null)))
  const a = c.attempts[0], r = a?.result, m = c.observed, check = c.check
  requireMatch(Array.isArray(m) && m.length === c.stimulus.length && r?.usage.cycles === m.length && r.verdict === c.verdict &&
    r.execution_status === 'completed' && a.execution_status === 'completed' && a.verdict === c.verdict &&
    r.identity?.experiment_hash === c.plan_hash && r.identity.source_hash === c.identity.source_hash &&
    r.identity.checker_hash === checker && r.identity.contract_hash === contract && digest(r.identity.environment_hash) &&
    check && check.schema_version === 'axi_lite.check.v1' && check.verdict === r.verdict &&
    check.registers.length === 4 && check.registers.every(n => unsigned(n,32)) && Array.isArray(check.uncertainties))
  m.forEach((s,i) => requireMatch(s.cycle === i && Object.keys(s).length === 9 &&
    [s.aw_ready,s.w_ready,s.b_valid,s.ar_ready,s.r_valid].every(b => typeof b === 'boolean') &&
    unsigned(s.b_resp,2) && unsigned(s.r_resp,2) && unsigned(s.r_data,32)))
  const sig = r.failure_signature, f = check.failure
  const view = ledger(c)
  const first = view.rows.findIndex(x => x.difference)
  if (c.verdict === 'pass_within_scope') {
    return requireMatch(first === -1 && f === null && sig === null && check.checked_cycles === m.length &&
      sorted(check.registers) === sorted(view.rows.at(-1)!.registers) && view.transactions.every(t => t.end != null || t.reset != null))
  }
  requireMatch(sig && f && digest(sig.signature_hash) && Number.isInteger(f.cycle) && m[f.cycle] &&
    check.checked_cycles === f.cycle+1 && (first === -1 || first === f.cycle) &&
    sorted(f) === sorted({cycle:sig.first_cycle,requirement_id:sig.requirement_id,failure_class:sig.failure_class,
      expected:sig.expected,observed:sig.observed}))
  if (f.failure_class === 'axil.read_value') {
    const row = view.rows[f.cycle], sample = m[f.cycle]
    requireMatch(first === f.cycle && c.verdict === 'design_mismatch' && f.requirement_id === 'AXIL_READ' &&
      row.response && sample.r_valid && f.expected === '('+row.response.resp+', '+row.response.data+')' &&
      f.observed === '('+sample.r_resp+', '+sample.r_data+')')
  }
}

// A matching signature also occurs in a different long, zero-mask regression.
export function originalWitness(c:Detail) {
  const s = c.attempts[0]?.result?.failure_signature
  if (!measured(c) || c.plan_hash !== plans[0] || s?.signature_hash !== signature ||
      s.requirement_id !== 'AXIL_READ' || s.failure_class !== 'axil.read_value' ||
      s.first_cycle !== 7 || s.expected !== '(0, 297481181)' || s.observed !== '(0, 2864434397)') return false
  const {transactions} = ledger(c)
  return transactions.length === 3 && transactions.every((t,i) => t.start === 2+i*2 && t.end === 3+i*2 && t.resp === 0 &&
    (i === 2 ? t.kind === 'Read' : t.kind === 'Write' && t.aw === t.start && t.w === t.start))
}
export async function checkDetail(c:Detail,id?:string,selected?:string) {
  checkSummary(c)
  requireMatch((!id || c.id === id) && (!selected || attempt(c) === selected) &&
    (c.job_id === null ? c.ordinal === null : validID(c.job_id) && validID(c.original_attempt_id) &&
      c.ordinal != null && Number.isInteger(c.ordinal) && c.ordinal >= 1 && c.ordinal <= 7))
  await checkPreview(c,c.project_id,c.ordinal ? plans[c.ordinal-1] : c.source_attempt_id ? undefined : plans[c.project_id === original ? 0:1])
  requireMatch(await hashText(sorted(c.contract_snapshot)) === contract)
  checkMeasurements(c)
  if (c.repair_ready) requireMatch(!c.job_id && !c.source_attempt_id && originalWitness(c))
  return c
}
