import { digest, requireMatch, validID } from '../execution/model'

export const cases = ['control','mutant','control-replay','control-saved-replay'] as const
export type CaseName = typeof cases[number]
export const names = {
  control:'Control',mutant:'Seeded divergence','control-replay':'Recompiled replay','control-saved-replay':'Saved-program replay',
}
export const programFiles = ['smoke.o','smoke.elf','smoke.bin'] as const
export type Tool = {name:string;version:string}
type Plan = {case:CaseName;mode:string;experiment_id:string;fixture_id:string;parent:CaseName|null}
export type Study = {
  schema_version:string; platform:{profile_id:string;isa:string;ram_base:number;ram_bytes:number;entry:number
    completion:number;completion_value:number;stack_top:number;endian:string}
  cases:Plan[];sources:Record<string,string>;tools:Tool[];program:string;decoder_sha256:string;validator_sha256:string
}
type Origin = {workspace_id:string;generation:string;release_id:string;app_release:string}
export type Profile = Origin & {revision:number;profile:Study;ready:boolean;reason:string|null;source_workspace_id:string
  capacity:{available_mib:number;required_mib:number;reason:string|null}}
export type Preview = Profile & {preview_sha256:string}
export type Conflict = {
  order:number;cycle:number;field:string;expected:unknown;observed:unknown;requirement_id:string
}
type Signature = {first_cycle:number;failure_class:string;expected:string;observed:string;requirement_id:string;signature_hash:string}
type Summary = {
  case:CaseName;attempt_id:string;native_attempt_id:string;mode:string;accepted:boolean;execution_status:string
  verdict:string|null;reason:string;identity:Record<string,string>|null;first_divergence:Conflict|null
  failure_signature:Signature|null;reference_count:number;retired_count:number;compared_count:number;cycles:number
  wall_time_seconds:number;program_hashes:Record<string,string>;parent_attempt_id:string|null;replay:string
  provenance:string;study_environment_hash:string
}
export type Slot = {
  case:CaseName;campaign_id:string;attempt_id:string;parent_attempt_id:string|null;status:string;summary:Summary|null
}
export type Artifact = {id:string;case:CaseName|null;path:string;size:number;sha256:string}
type Event = {revision:number;created_at:number;kind:string;case:CaseName|null;reason:string|null}
export type Job = Origin & {
  id:string;revision:number;preview_sha256:string;created_at:number;deadline:number;finished_at:number|null
  status:string;outcome:string;reason:string|null;integrity:string;cases:Slot[];events:Event[];artifacts:Artifact[]
}
export type Library = {revision:number;items:Job[]}
export const live = (j:Job) => ['queued','running','cancelling'].includes(j.status)
export const evidenceState = (j:Job) => live(j) ? 'Evidence pending' : 'Evidence '+j.integrity
export const hex = (n:number) => '0x'+n.toString(16).padStart(8,'0')
export const time = (n:number) => new Date(n*1000).toLocaleString()
export const uint = (n:unknown):n is number => typeof n === 'number' && Number.isInteger(n) && n >= 0 && n <= 0xffffffff
export const text = (v:unknown) => typeof v === 'string' && v.length > 0
export function canonical(value:unknown):string {
  return JSON.stringify(value,(_,v) => v && typeof v === 'object' && !Array.isArray(v) ?
    Object.fromEntries(Object.keys(v).sort().map(k => [k,v[k]])) : v)
}
const unique = (values:string[]) => new Set(values).size === values.length
export const same = (a:unknown,b:unknown) => canonical(a) === canonical(b)
export const mode = (index:number) => ['compiled','compiled','recompiled','saved_program'][index]
export function checkStudy(s:Study) {
  const p = s.platform
  requireMatch(s.schema_version === 'riscv.study.v1' && p.profile_id === 'picorv32-rv32i-v1' &&
    p.entry === 0x80000000 && p.ram_base === p.entry && p.ram_bytes === 65536 && p.endian === 'little' &&
    p.isa === 'RV32I' && p.completion === 0x8000ff00 && p.completion_value === 1 && p.stack_top === 0x8000fef0 &&
    digest(s.decoder_sha256) && digest(s.validator_sha256) && text(s.program) &&
    Object.values(s.sources).length > 0 && Object.values(s.sources).every(digest) &&
    s.tools.every(t => text(t.name) && text(t.version)) && s.cases.length === 4)
  s.cases.forEach((c,i) => requireMatch(c.case === cases[i] && c.mode === mode(i) &&
    c.fixture_id === (i === 1 ? 'picorv32_reg_write_bug':'picorv32_rv32i') && c.parent === (i >= 2 ? 'control':null) &&
    c.experiment_id === (i === 1 ? 'rv32i-functional-register-mutant-v1':'rv32i-control-v1')))
}
function checkSlot(j:Job,c:Slot,i:number) {
  requireMatch(c.case === cases[i] && validID(c.campaign_id) && validID(c.attempt_id) &&
    c.parent_attempt_id === (i >= 2 ? j.cases[0].attempt_id : null) &&
    ['queued','running','completed','failed','cancelled','skipped'].includes(c.status))
  const s = c.summary
  if (s === null) {
    requireMatch(j.integrity !== 'verified' || j.outcome !== 'accepted')
    return
  }
  requireMatch(j.integrity !== 'damaged' && s.case === c.case && s.attempt_id === c.attempt_id &&
    s.parent_attempt_id === c.parent_attempt_id && s.mode === mode(i) && typeof s.accepted === 'boolean' &&
    text(s.execution_status) && (s.verdict === null || text(s.verdict)) && typeof s.reason === 'string' &&
    [s.reference_count,s.retired_count,s.compared_count,s.cycles].every(uint) &&
    Number.isFinite(s.wall_time_seconds) && s.wall_time_seconds >= 0 && text(s.provenance) && text(s.replay) &&
    Object.values(s.program_hashes).every(digest) && (s.identity === null || Object.values(s.identity).every(digest)))
  const d = s.first_divergence, f = s.failure_signature
  if (d) requireMatch(d.requirement_id === 'RISCV_ARCH_RETIREMENT' && [d.order,d.cycle].every(uint) &&
    d.order < s.compared_count && d.cycle < s.cycles && ['pc','instruction','rd','rd_value','memory','trap','interrupt'].includes(d.field) && f &&
    f.first_cycle === d.cycle && f.requirement_id === d.requirement_id && f.failure_class === 'riscv.'+d.field &&
    same(JSON.parse(f.expected),d.expected) && same(JSON.parse(f.observed),d.observed) && digest(f.signature_hash))
  if (j.integrity === 'verified' && j.outcome === 'accepted') {
    requireMatch(c.status === 'completed' && s.accepted && s.execution_status === 'completed' && s.provenance === 'verified' &&
      s.reference_count === 17 && s.identity && digest(s.study_environment_hash) &&
      ['source','checker','experiment','contract','environment'].every(k => digest(s.identity![k+'_hash'])) &&
      s.replay === (i >= 2 ? 'exact':'not_applicable') && programFiles.every(k => digest(s.program_hashes[k]) &&
        s.program_hashes[k] === j.cases[0].summary!.program_hashes[k] &&
        j.artifacts.some(a => a.path === c.case+'/'+k && a.sha256 === s.program_hashes[k])))
    if (i === 1) requireMatch(s.verdict === 'design_mismatch' && s.retired_count === 14 && s.cycles === 59 &&
      s.compared_count === 2 && d?.order === 1 && d.field === 'rd_value' && d.cycle === 14 && d.expected === 0x8000fef0 && d.observed === 0x8000fef1)
    else requireMatch(s.verdict === 'pass_within_scope' && s.retired_count === 17 && s.cycles === 68 &&
      s.compared_count === 17 && d === null && f === null)
  }
}
export function checkJob(j:Job,workspace:string,id = j.id) {
  requireMatch(j.workspace_id === workspace && validID(id) && j.id === id && text(j.generation) &&
    text(j.app_release) && text(j.release_id) && uint(j.revision) && digest(j.preview_sha256) &&
    Number.isFinite(j.created_at) && Number.isFinite(j.deadline) && (j.finished_at === null || Number.isFinite(j.finished_at)) &&
    (live(j) || ['completed','failed','cancelled','interrupted','timed_out'].includes(j.status)) &&
    ['accepted','rejected','inconclusive'].includes(j.outcome) && (j.outcome !== 'accepted' || j.status === 'completed') &&
    ['verified','unavailable','damaged'].includes(j.integrity) && (j.reason === null || typeof j.reason === 'string') &&
    j.cases.length === 4 && unique(j.cases.map(c => c.attempt_id)) && unique(j.cases.map(c => c.campaign_id)) &&
    j.events.every((e,i) => uint(e.revision) && Number.isFinite(e.created_at) && text(e.kind) &&
      (!i || e.revision > j.events[i-1].revision) && (e.case === null || cases.includes(e.case)) &&
      (e.reason === null || typeof e.reason === 'string')))
  requireMatch(unique(j.artifacts.map(a => a.id)) && unique(j.artifacts.map(a => a.path)) && j.artifacts.every(a =>
    validID(a.id) && digest(a.sha256) && uint(a.size) && a.path.split('/').every(part =>
      /^[a-zA-Z0-9_.-]+$/.test(part) && part !== '.' && part !== '..') &&
    (a.case === null || (cases.includes(a.case) && a.path.startsWith(a.case+'/')))))
  if (j.integrity === 'verified') requireMatch(['report.json','manifest.json','export.zip'].every(path =>
    j.artifacts.some(a => a.path === path && a.case === null)))
  else requireMatch(!j.artifacts.length)
  j.cases.forEach((c,i) => checkSlot(j,c,i))
  return j
}
