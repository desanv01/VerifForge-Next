import { digest, requireMatch } from '../execution/model'

export type Stage = 'original' | 'candidate'
export type Phase = 'synthesis' | 'routed'
export type FileRef = { id:string; name:string; sha256:string; size:number }
export type Outcome = 'accept' | 'reject' | 'inconclusive'
export type Decision = { outcome:Outcome; reason:string }
export type Action = {action:'approve';stage:Stage} | {action:'cancel'|'verify'} | ({action:'decision'} & Decision)
export type Project = {
  profile:'public_reset_synthetic_reports.v1'; functional_top:'vf_reset'; checker_sha256:string; diff_sha256:string
  part:string; top:string; clock:string; clock_period_ns:number; tool:string; diff:string
  original_sha256:string; candidate_sha256:string; xdc_sha256:string; requirements_sha256:string
}
export type Functional = {
  phase:'functional'; variant:'O'|'K'; rtl_sha256:string; testbench_sha256:string; tool_version:string
  samples:{edge:number;rst:number;d:number;q:number;expected:number}[]; first_mismatch:number|null
  verdict:'pass'|'fail'; trace_file:string
}
export const metrics = {
  wns_ns:'Worst setup',tns_ns:'Total setup',whs_ns:'Worst hold',ths_ns:'Total hold',
  wpws_ns:'Worst pulse width',tpws_ns:'Total pulse width',
}
export type Timing = keyof typeof metrics
export type Finding = {code:string;file:string;line:number;detail:string}
export type Path = {
  kind:'setup'|'hold';startpoint:string;endpoint:string;clock:string
  requirement_ns:number;arrival_ns:number;slack_ns:number;file:string;line:number
}
export type Vendor = {
  phase:Phase; timing:Record<Timing,number>; setup_failing:number; hold_failing:number; pulse_failing:number
  paths:Path[]; utilization:{resource:string;used:number;capacity:number;percent:number}[]
  coverage:{missing_inputs:number;missing_outputs:number;timing18:number;unconstrained:number;endpoints:string[]
    cdc:string;reset:string;exceptions:string;clock_interactions:string}
  route:{routable:number;routed:number;errors:number;drc:number}|null
  findings:Finding[]; reports:string[]; investigation_sha256:string
}
export type Report = {
  schema_version:'vivado.rehearsal.v1'; provenance:'synthetic_rehearsal'; project:Project
  stages:{'F-O':Functional;'F-K'?:Functional;'S-O':Vendor;'S-K'?:Vendor;'R-O':Vendor;'R-K'?:Vendor}
  comparison:Partial<Record<Phase,{status:string;unchanged_requirements:boolean;changed_sources:string[];blockers:string[]}>>
  eligibility:{native:false;disposition:'inconclusive';blockers:string[]}
}
export const statuses = {
  idle:'Awaiting approval',queued:'Queued',running:'Running',completed:'Completed',
  cancelling:'Cancellation requested',cancelled:'Cancelled',held:'Held for review',
}
export type Attempt = {id:string;stage:Stage;status:keyof typeof statuses;started_at:string|null;heartbeat_at:string|null;finished_at:string|null}
export type Study = {
  id:string;version:number;status:keyof typeof statuses;attempt_id:string|null;attempts:Attempt[]
  events:{seq:number;action:string;at:string;attempt_id:string|null}[]
  files:FileRef[];export:FileRef|null;report:Report|null;next_stage:Stage|null;decision:Decision|null
}
export type Discovery = {
  launcher?:boolean; executable?:boolean; package?:boolean
  query?:'unverified'|'held_image'|'verified'; history?:'summary_only'|'local_summary'
}
export type Snapshot = {
  workspace_id:string;writable:boolean;ready:boolean;blocked:string[];studies:Study[];project:Project;discovery?:Discovery
}
export const active = (s:Study) => ['queued','running','cancelling'].includes(s.status)
export const uuid = (v:string) => typeof v === 'string' && /^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/.test(v)
export const when = (date:string|null) => date ? new Date(date).toLocaleString() : 'Unobserved'
const strings = (v:string[]) => Array.isArray(v) && v.every(x => typeof x === 'string')
const count = (v:number) => Number.isSafeInteger(v) && v >= 0
const isStage = (s:Stage) => s === 'original' || s === 'candidate'

export function checkProject(p:Project) {
  requireMatch(p.profile === 'public_reset_synthetic_reports.v1' && p.functional_top === 'vf_reset' &&
    digest(p.checker_sha256) && digest(p.diff_sha256))
  requireMatch([p.part,p.top,p.clock,p.tool,p.diff].every(t => typeof t === 'string') &&
    Number.isFinite(p.clock_period_ns) && [p.original_sha256,p.candidate_sha256,p.xdc_sha256,p.requirements_sha256].every(digest))
}

function checkVendor(v:Vendor,phase:Phase) {
  requireMatch(v.phase === phase && digest(v.investigation_sha256) && strings(v.reports) &&
    (Object.keys(metrics) as Timing[]).every(k => Number.isFinite(v.timing[k])) &&
    [v.setup_failing,v.hold_failing,v.pulse_failing].every(count))
  requireMatch(v.paths.every(p => ['setup','hold'].includes(p.kind) &&
    strings([p.file,p.clock,p.startpoint,p.endpoint]) && count(p.line) &&
    [p.requirement_ns,p.arrival_ns,p.slack_ns].every(Number.isFinite)) &&
    v.utilization.every(u => typeof u.resource === 'string' && [u.used,u.capacity,u.percent].every(Number.isFinite)) &&
    v.findings.every(f => count(f.line) && strings([f.code,f.detail,f.file])))
  const c = v.coverage
  requireMatch([c.missing_inputs,c.missing_outputs,c.timing18,c.unconstrained].every(count) &&
    strings(c.endpoints) && strings([c.cdc,c.reset,c.exceptions,c.clock_interactions]))
  requireMatch(phase === 'synthesis' ? v.route === null :
    v.route && [v.route.routable,v.route.routed,v.route.errors,v.route.drc].every(count))
}

export function checkReport(r:Report) {
  requireMatch(r.schema_version === 'vivado.rehearsal.v1' && r.provenance === 'synthetic_rehearsal' &&
    r.eligibility.native === false && r.eligibility.disposition === 'inconclusive' && strings(r.eligibility.blockers))
  checkProject(r.project)
  const paired = !!r.stages['F-K']
  for (const variant of ['O','K'] as const) {
    if (variant === 'K' && !paired) {
      requireMatch(!r.stages['S-K'] && !r.stages['R-K'])
      continue
    }
    const f = r.stages[`F-${variant}`]
    requireMatch(f?.phase === 'functional' && f.variant === variant &&
      f.rtl_sha256 === (variant === 'O' ? r.project.original_sha256:r.project.candidate_sha256) &&
      digest(f.testbench_sha256) && strings([f.tool_version,f.trace_file]) &&
      f.samples.length === 12 && f.samples.every((s,i) =>
        s.edge === i && [s.rst,s.d,s.q,s.expected].every(x => x === 0 || x === 1)))
    const first = f.samples.find(s => s.q !== s.expected)
    requireMatch((first?.edge ?? null) === f.first_mismatch && f.verdict === (first ? 'fail':'pass'))
    checkVendor(r.stages[`S-${variant}`]!, 'synthesis')
    checkVendor(r.stages[`R-${variant}`]!, 'routed')
  }
  for (const phase of ['synthesis','routed'] as const) {
    const c = r.comparison[phase]
    requireMatch(paired ? c && typeof c.status === 'string' && typeof c.unchanged_requirements === 'boolean' &&
      strings(c.changed_sources) && strings(c.blockers) : !c)
  }
}

export function checkStudy(s:Study,id:string) {
  requireMatch(s.id === id && uuid(id) && count(s.version) && Object.hasOwn(statuses,s.status) &&
    (s.next_stage === null || isStage(s.next_stage)) &&
    (s.decision === null || ['accept','reject','inconclusive'].includes(s.decision.outcome) && typeof s.decision.reason === 'string'))
  requireMatch(s.attempts.every(a => uuid(a.id) && isStage(a.stage) && typeof a.status === 'string') &&
    (s.attempt_id === null || s.attempts.some(a => a.id === s.attempt_id)))
  requireMatch(s.events.every((e,i) => count(e.seq) && (!i || e.seq > s.events[i-1].seq) &&
    typeof e.action === 'string' && Number.isFinite(Date.parse(e.at)) && (e.attempt_id === null || uuid(e.attempt_id))))
  const members = s.export ? [...s.files,s.export] : s.files
  requireMatch(new Set(members.map(x => x.id)).size === members.length &&
    new Set(members.map(x => x.name)).size === members.length &&
    members.every(f => uuid(f.id) && /^[a-zA-Z0-9][a-zA-Z0-9_.-]*$/.test(f.name) && digest(f.sha256) && count(f.size)))
  if (s.status === 'completed') {
    const a = s.attempts.find(a => a.id === s.attempt_id)
    const r = s.report
    requireMatch(a && r && s.export?.name === 'rehearsal.zip' && s.files.some(f => f.name === 'report.json'))
    checkReport(r)
    requireMatch((a.stage === 'candidate') === !!r.stages['F-K'] &&
      s.files.length === (a.stage === 'candidate' ? 41 : 21))
    for (const stage of Object.values(r.stages)) {
      const files = stage.phase === 'functional' ? [stage.trace_file] : stage.reports
      requireMatch(files.every(name => s.files.some(f => f.name === name)))
    }
  } else requireMatch(!s.report && !s.export && !s.files.length && !s.decision)
}

export function permitted(r:Snapshot,s:Study,a:Action) {
  if (!r.writable) return false
  switch (a.action) {
    case 'approve': return r.ready && a.stage === s.next_stage && !s.decision &&
      (s.status === 'cancelled' || (a.stage === 'original' ? s.status === 'idle' :
        s.status === 'completed' && !!s.report && !s.report.stages['F-K']))
    case 'cancel': return !!s.attempt_id && (s.status === 'queued' || s.status === 'running')
    case 'verify': return s.status === 'completed' && !!s.export
    case 'decision': return s.status === 'completed' && !s.next_stage && !!s.report?.stages['F-K'] && !s.decision &&
      a.reason.trim().length > 0 && a.reason.length <= 500
  }
}
