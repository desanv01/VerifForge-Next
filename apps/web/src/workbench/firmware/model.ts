import { digest, label, requireMatch, validID } from '../execution/model'

export const orders = {
  reproduce:['control','bad'],
  validate:['bad-recompile','candidate','bad-replay','candidate-recompile','candidate-replay'],
} as const
export type Operation = keyof typeof orders
export const cases = [...orders.reproduce,...orders.validate]
export type Case = typeof cases[number]
export const names:Record<Case,string> = {
  control:'Control',bad:'Original','bad-recompile':'Recompiled original',candidate:'Corrected',
  'bad-replay':'Saved original','candidate-recompile':'Recompiled correction','candidate-replay':'Saved correction',
}
export const codes:Record<Case,string> = {
  control:'A1',bad:'A2','bad-recompile':'B1',candidate:'B2','bad-replay':'B3','candidate-recompile':'B4','candidate-replay':'B5',
}
export const programFiles = ['start.o','independent_probe.o','main.o','firmware.elf','firmware.bin','firmware.map','disassembly.txt','elf_headers.txt']
export const mode = (name:Case) => name.endsWith('-replay') ? 'saved_program' : name.endsWith('-recompile') ? 'recompiled':'compiled'
export const header = (name:Case) => (name === 'control' ? 'control':name.startsWith('bad') ? 'offset_bug':'candidate')+'/registers.h'
export const registers = ['CONTROL','STATUS','DATA','SCRATCH']
export const register = (address:number) => registers[(address-0x40000000)/4]
export const hex = (n:number,width=8) => '0x'+n.toString(16).padStart(width,'0')
export const time = (n:number) => new Date(n*1000).toLocaleString()
export const uint = (n:unknown):n is number => typeof n === 'number' && Number.isInteger(n) && n >= 0 && n <= 0xffffffff
export const text = (v:unknown) => typeof v === 'string' && v.length > 0
export function canonical(value:unknown):string {
  return JSON.stringify(value,(_,v) => v && typeof v === 'object' && !Array.isArray(v) ?
    Object.fromEntries(Object.keys(v).sort().map(k => [k,v[k]])) : v)
    .replace(/[\u007f-\uffff]/g,c => '\\u'+c.charCodeAt(0).toString(16).padStart(4,'0'))
}
export const same = (a:unknown,b:unknown) => canonical(a) === canonical(b)
const unique = (values:string[]) => new Set(values).size === values.length
type Register = {logical_name:string;header_macro:string;rtl_signal:string;address:number;width_bits:number
  access:string;reset_value:number;byte_strobes:string;side_effects:string}
export type Study = {
  schema_version:string; platform:{core_revision:string;isa:string;abi:string;ram_start:number;ram_end_exclusive:number
    reset_vector:number;completion_mailbox:number;byte_order:string;mmio_start:number;mmio_end_exclusive:number}
  registers:Register[];cases:{case:Case;mode:string;parent:Case|null;fixture_id:string;header:string}[]
  sources:Record<string,string>;texts:Record<string,string>;tools:{name:string;version:string}[];flags:string[]
  candidate_diff:string;candidate_diff_sha256:string;checker_sha256:string;validator_sha256:string;monitor_sha256:string
  contract_sha256:string;max_cycles:number;max_retired:number;wall_time_seconds:number
}
type Origin = {workspace_id:string;generation:string;release_id:string;app_release:string}
export type Profile = Origin & {revision:number;profile:Study;ready:boolean;reason:string|null;source_workspace_id:string
  capacity:{available_mib:number;required_mib:number;reason:string|null}}
type Parent = {job_id:string;version_id:string;attempt_id:string;report_sha256:string}
type Plan = {operation:Operation;parent:Parent|null;preview_sha256:string}
export type Preview = Profile & Plan & {case_order:Case[];job_seconds:number;settle_seconds:number}
export type Conflict = {requirement_id:string;mmio_sequence:number;bus_sequence:number;cycle:number
  expected_address:number;observed_address:number;expected_probe:number;observed_probe:number}
type Signature = {first_cycle:number;failure_class:string;expected:string;observed:string;requirement_id:string;signature_hash:string}
export type Summary = {
  case:Case;attempt_id:string;mode:string;accepted:boolean;execution_status:string;verdict:string;reason:string
  identity:Record<string,string>|null;first_conflict:Conflict|null;failure_signature:Signature|null
  transfer_count:number;retired_count:number;mmio_count:number;cycles:number;mailbox:number|null;termination:string|null
  wall_time_seconds:number;program_hashes:Record<string,string>;parent_attempt_id:string|null;replay:string
  provenance:string;study_environment_hash:string;observation_sha256:string|null;execution_sha256:string
  selected_header_hash:string;original_bad_hash:string;candidate_diff_sha256:string|null
}
export type Slot = {case:Case;campaign_id:string;attempt_id:string;parent_attempt_id:string|null;status:string;summary:Summary|null}
export type Artifact = {id:string;case:Case|null;path:string;size:number;sha256:string}
type Event = {revision:number;created_at:number;kind:string;case:Case|null;reason:string|null}
export const decisions = ['accept','reject','defer'] as const
export type Decision = typeof decisions[number]
type Review = {id:string;version_id:string;decision:Decision;revision:number;generation:string;created_at:number}
export type Job = Origin & Plan & {
  id:string;revision:number;version_id:string|null;created_at:number;deadline:number;finished_at:number|null
  status:string;outcome:string;reason:string|null;integrity:string;cases:Slot[];events:Event[];artifacts:Artifact[];reviews:Review[]
}
export type Library = {revision:number;items:Job[];next_before:number|null}
export const live = (j:Job) => ['queued','running','cancelling'].includes(j.status)
export const verdict = (c:Slot) => c.summary?.verdict ? label(c.summary.verdict) : 'No design verdict'
export const title = (j:Job) => j.operation === 'reproduce' ? 'A · Reproduction':'B · Validation'
export const evidenceState = (j:Job) => live(j) ? 'Evidence pending' : 'Evidence '+j.integrity
export const file = (job:Job,path:string) => job.artifacts.find(a => a.path === path)!
export const parentOf = (j:Job):Parent => ({
  job_id:j.id,version_id:j.version_id!,attempt_id:j.cases[1].attempt_id,report_sha256:file(j,'report.json').sha256,
})
export const reproduced = (j:Job) => j.operation === 'reproduce' && j.outcome === 'reproduced' && j.integrity === 'verified'
export function sourceHash(study:Study,path:string) {
  return Object.entries(study.sources).find(([key]) => key === path || key.endsWith('/'+path))?.[1]
}
export function checkStudy(s:Study) {
  const p = s.platform
  requireMatch(s.schema_version === 'firmware.study.v1' && p.isa === 'RV32I' && p.abi === 'ilp32' &&
    p.reset_vector === 0x80000000 && p.ram_start === p.reset_vector && p.ram_end_exclusive === 0x80010000 &&
    p.completion_mailbox === 0x8000ff00 && p.byte_order === 'little' && p.mmio_start === 0x40000000 &&
    p.mmio_end_exclusive === 0x40000010 && s.registers.length === 4 && s.registers.every((r,i) =>
      r.address === p.mmio_start+4*i && r.logical_name === registers[i].toLowerCase() && r.header_macro === registers[i]+'_ADDR' &&
      r.rtl_signal === 'register_'+i && r.width_bits === 32 && r.access === 'rw' && r.reset_value === 0 &&
      r.byte_strobes === 'per_byte' && r.side_effects === 'none') &&
    s.max_cycles === 200000 && s.max_retired === 4096 && s.wall_time_seconds === 120 &&
    [s.checker_sha256,s.validator_sha256,s.monitor_sha256,s.contract_sha256,...Object.values(s.sources)].every(digest) &&
    s.candidate_diff_sha256 === '32e638c4879824d757900a95439f126cdc517bca3a71abbabc80568cec7cb070' &&
    s.tools.every(t => text(t.name) && text(t.version)) && s.flags.every(text) && s.cases.length === cases.length &&
    ['start.S','main.c','independent_probe.S','link.ld','native_registers.sv','firmware_top.sv','register-contract.json','harness.py',
      ...cases.map(header)].every(k => text(s.texts[k]) && digest(sourceHash(s,k))))
  s.cases.forEach((c,i) => requireMatch(c.case === cases[i] && c.mode === mode(c.case) && c.header === header(c.case) &&
    c.parent === (i < 2 ? null : i < 5 ? 'bad':'candidate') && text(c.fixture_id)))
}
function checkSlot(j:Job,c:Slot,i:number) {
  const parent = i < 3 ? j.parent?.attempt_id ?? null : j.cases[1].attempt_id
  requireMatch(c.case === orders[j.operation][i] && validID(c.campaign_id) && validID(c.attempt_id) &&
    c.parent_attempt_id === parent && ['queued','running','completed','failed','cancelled','skipped','blocked'].includes(c.status))
  const s = c.summary
  const success = j.integrity === 'verified' && ['reproduced','eligible'].includes(j.outcome)
  if (s === null) {
    requireMatch(!success)
    return
  }
  requireMatch(j.integrity === 'verified' && s.case === c.case && s.attempt_id === c.attempt_id &&
    s.parent_attempt_id === parent && s.mode === mode(c.case) && typeof s.accepted === 'boolean' &&
    text(s.execution_status) && text(s.verdict) && typeof s.reason === 'string' &&
    [s.transfer_count,s.retired_count,s.mmio_count,s.cycles].every(uint) &&
    Number.isFinite(s.wall_time_seconds) && s.wall_time_seconds >= 0 && text(s.provenance) && text(s.replay) &&
    Object.values(s.program_hashes).every(digest) && (s.identity === null || Object.values(s.identity).every(digest)))
  const d = s.first_conflict, f = s.failure_signature
  if (d) requireMatch([d.mmio_sequence,d.bus_sequence,d.cycle,d.expected_address,d.observed_address,d.expected_probe,d.observed_probe].every(uint) &&
    d.mmio_sequence < s.mmio_count && d.bus_sequence < s.transfer_count && d.cycle < s.cycles && text(d.requirement_id))
  if (f) requireMatch(digest(f.signature_hash) && text(f.failure_class) && text(f.requirement_id) &&
    uint(f.first_cycle) && text(f.expected) && text(f.observed))
  if (!success) return
  const original = c.case.startsWith('bad')
  const hash = (name:string) => file(j,c.case+'/'+name)?.sha256
  requireMatch(c.status === 'completed' && s.accepted && s.execution_status === 'completed' && s.provenance === 'verified' &&
    s.identity && ['source','checker','experiment','contract','environment'].every(k => digest(s.identity![k+'_hash'])) &&
    s.replay === (s.mode === 'compiled' ? 'not_applicable':'exact') && digest(s.study_environment_hash) &&
    programFiles.every(k => digest(s.program_hashes[k]) && hash(k) === s.program_hashes[k]) &&
    digest(s.observation_sha256) && hash('observation.json') === s.observation_sha256 &&
    hash('registers.h') === s.selected_header_hash && hash('original-bad-registers.h') === s.original_bad_hash &&
    (!c.case.startsWith('candidate') || hash('candidate.diff') === s.candidate_diff_sha256))
  if (original) requireMatch(s.verdict === 'design_mismatch' && s.mailbox === 2 && s.mmio_count === 4 && s.transfer_count === 54 &&
    s.retired_count === 39 && s.cycles === 166 && d?.mmio_sequence === 2 && d.bus_sequence === 31 && d.cycle === 95 &&
    d.expected_address === 0x40000004 && d.observed_address === 0x40000008 && d.expected_probe === 0x55667788 &&
    d.observed_probe === 0 && f?.first_cycle === d.cycle)
  else requireMatch(s.verdict === 'pass_within_scope' && s.mailbox === 1 && s.mmio_count === 9 && s.transfer_count === 72 &&
    s.retired_count === 55 && s.cycles === 218 && d === null && f === null)
}
export function checkJob(j:Job,workspace:string,id = j.id) {
  requireMatch(j.workspace_id === workspace && validID(id) && j.id === id && text(j.generation) &&
    text(j.app_release) && text(j.release_id) && uint(j.revision) && digest(j.preview_sha256) &&
    Number.isFinite(j.created_at) && Number.isFinite(j.deadline) && (j.finished_at === null || Number.isFinite(j.finished_at)) &&
    (live(j) || ['completed','failed','cancelled','interrupted','timed_out'].includes(j.status)) &&
    (j.operation === 'reproduce' ? j.parent === null : j.operation === 'validate' && j.parent &&
      validID(j.parent.job_id) && j.parent.job_id !== j.id && validID(j.parent.attempt_id) &&
      validID(j.parent.version_id) && digest(j.parent.report_sha256)) &&
    ['rejected','inconclusive',j.operation === 'reproduce' ? 'reproduced':'eligible'].includes(j.outcome) &&
    ['verified','unavailable','damaged'].includes(j.integrity) && (j.reason === null || typeof j.reason === 'string') &&
    j.cases.length === orders[j.operation].length && unique(j.cases.map(c => c.attempt_id)) && unique(j.cases.map(c => c.campaign_id)) &&
    j.events.length === j.revision && j.events.every((e,i) => e.revision === i+1 && Number.isFinite(e.created_at) &&
      text(e.kind) && (e.case === null || j.cases.some(c => c.case === e.case)) && (e.reason === null || typeof e.reason === 'string')) &&
    j.reviews.every((r,i) => j.operation === 'validate' && validID(r.id) && r.version_id === j.version_id && uint(r.revision) &&
      r.revision <= j.revision && (!i || r.revision > j.reviews[i-1].revision) && decisions.includes(r.decision) && Number.isFinite(r.created_at)))
  requireMatch(unique(j.artifacts.map(a => a.id)) && unique(j.artifacts.map(a => a.path)) && j.artifacts.every(a =>
    validID(a.id) && digest(a.sha256) && uint(a.size) && a.path.split('/').every(part =>
      /^[a-zA-Z0-9_.-]+$/.test(part) && part !== '.' && part !== '..') &&
    (a.case === null ? ['report.json','manifest.json','export.zip'].includes(a.path) :
      j.cases.some(c => c.case === a.case) && a.path.startsWith(a.case+'/'))))
  if (j.integrity === 'verified') requireMatch(validID(j.version_id) && ['report.json','manifest.json','export.zip'].every(path => file(j,path)))
  else requireMatch(!j.artifacts.length)
  j.cases.forEach((c,i) => checkSlot(j,c,i))
  return j
}
