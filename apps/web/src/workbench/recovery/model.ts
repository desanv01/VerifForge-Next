import { checkCampaign, checkPreview, design, digest, label, requireMatch, validID } from '../execution/model'
import type { Campaign, Events, ExportJob, Project, Scope } from '../execution/model'

type Role = {
  status:string; id:string; cpu_percent:number|null; memory_bytes:number|null
  processes:{pid:number;ppid:number;name:string}[]
}
type Observation = {
  workspace_id:string; generation:string; checked_at:number; ready:boolean
  roles:Record<string,Role>; disk_free_bytes:number; memory_available_bytes:number
  versions:Record<string,unknown>; broker:{queued:number;started:number}
  reason:string|null
}
type Binding = { workspace_id:string; generation:string; mode:'control'|'drill' }
export type Readiness = Binding & {
  checked_at:number; case_id:string; compute:boolean; restored:boolean; observed:Observation|null
  health:Record<'queue'|'worker'|'simulator'|'export',boolean>
  versions:Record<string,unknown>; capacity:Record<string,unknown>
}
export type Detail = Campaign & {
  heartbeat_at:string|null; events:Events['items']; publication?:boolean
}
export const checks = {
  same_stimulus:'Stimulus', same_plan:'Plan', same_source:'Source', same_checker:'Checker',
  same_contract:'Contract', same_environment:'Environment', same_release:'Release',
  same_tools:'Tools', same_trace:'All sampled cycles', same_signature:'Failure signature',
}
export const states = {
  fresh:'Awaiting submission', held:'Waiting for interruption approval', armed:'Interruption authorized',
  signaling:'Checking worker loss', interrupted:'Worker lost · Awaiting reconciliation',
  fenced:'Original fenced', reconciled:'Awaiting replacement approval', authorized:'Replacement authorized',
  replacement:'Replacement', control:'Uninterrupted control', cancelled:'Cancelled',
  hold:'Inspection required', sealed:'Sealed',
}
const allowed = {submit:'fresh', cancel:'held', replacement:'authorized', export:'replacement'} as const
export type Action = keyof typeof allowed
export type RecoveryCase = Binding & {
  id:string; version:number; state:keyof typeof states; preview:Project
  original:Detail|null; replacement:Detail|null; export:ExportJob|null
  quarantine:{files:{path:string;size:number;sha256:string}[];receipt_sha256:string}|null
  report_ready:boolean; report_sha256?:string|null; actions:Action[]
  events:{sequence:number;action:string;actor:string;generation:string;created_at:string}[]
  epoch_now:number; expires_at:number|null; unpublished_count?:number
  comparison:(Record<keyof typeof checks,boolean> & {verified:boolean})|null
  outcome:'verified'|'inconclusive'|'control_matched'
}
export type Snapshot = { readiness:Readiness; record:RecoveryCase }
export const when = (value:string|number) =>
  new Date(typeof value === 'number' ? value*1000 : value).toLocaleString()
export const resultLabel = (record:RecoveryCase) => record.outcome === 'verified' ? 'Recovery verified' :
  record.outcome === 'control_matched' ? 'Control matched' : 'Inconclusive'
export const eventLabel = (kind:string) => label(kind.replaceAll('.',' '))
export const expired = (c:RecoveryCase) => c.expires_at != null && c.expires_at <= Math.max(c.epoch_now,Date.now()/1000)
export const fresh = (r:Readiness) => !!r.observed &&
  Math.abs(Math.max(r.checked_at,Date.now()/1000)-r.observed.checked_at) <= 30

export function permitted({record:c,readiness:r}:Snapshot, action:Action) {
  if (!r.compute || r.restored || !c.actions.includes(action)) return false
  if (action === 'cancel') return ['held','armed','control','replacement'].includes(c.state) &&
    ['queued','running'].includes((c.replacement ?? c.original)?.execution_status ?? '')
  if (allowed[action] !== c.state) return false
  if (!fresh(r) || !r.observed?.ready || !r.health.queue || !r.health.worker) return false
  if (action === 'submit') return !c.original && r.health.simulator
  if (expired(c) || c.expires_at == null || c.mode !== 'drill') return false
  if (action === 'replacement') return r.health.simulator && !c.replacement &&
    !!c.quarantine && c.original?.execution_status === 'interrupted'
  return r.health.export && !c.export && !!c.replacement && design(c.replacement) && !c.replacement.evidence_unavailable
}

const epoch = (n:number) => Number.isFinite(n) && n > 0 && n < 8640000000000
const timestamp = (text:string) => typeof text === 'string' && Number.isFinite(Date.parse(text))
export function checkReadiness(r:Readiness, scope:Scope) {
  requireMatch(r.workspace_id === scope.workspace_id && r.generation === scope.generation &&
    validID(r.case_id) && ['drill','control'].includes(r.mode) && epoch(r.checked_at) &&
    typeof r.compute === 'boolean' && typeof r.restored === 'boolean' && !(r.restored && r.compute) &&
    [r.health.worker,r.health.queue,r.health.simulator,r.health.export].every(v => typeof v === 'boolean'))
  const o = r.observed
  if (o) {
    requireMatch(o.workspace_id === r.workspace_id && o.generation === r.generation && epoch(o.checked_at))
    for (const role of Object.values(o.roles)) {
      requireMatch(typeof role.status === 'string' && typeof role.id === 'string' &&
        Array.isArray(role.processes) && role.processes.every(p =>
          Number.isInteger(p.pid) && Number.isInteger(p.ppid) && typeof p.name === 'string'))
    }
  }
}

function sameInput(a:Project|Detail,b:Project) {
  return a.plan.experiment_id === b.plan.experiment_id && a.stimulus_sha256 === b.stimulus_sha256 &&
    a.canonical_sha256 === b.canonical_sha256 && a.source_file_hash === b.source_file_hash &&
    a.runner_hash === b.runner_hash && a.driver_hash === b.driver_hash &&
    a.identity.experiment_hash === b.identity.experiment_hash && a.identity.source_hash === b.identity.source_hash &&
    a.identity.checker_hash === b.identity.checker_hash && a.identity.contract_hash === b.identity.contract_hash &&
    JSON.stringify(a.stimulus) === JSON.stringify(b.stimulus) && JSON.stringify(a.expected) === JSON.stringify(b.expected)
}

export function checkCase(c:RecoveryCase, r:Readiness) {
  const {original:a,replacement:b,preview:p,quarantine:q,export:job} = c
  requireMatch(c.id === r.case_id && c.workspace_id === r.workspace_id && c.generation === r.generation &&
    c.mode === r.mode && Number.isSafeInteger(c.version) && c.version >= 0 && Object.hasOwn(states,c.state) &&
    epoch(c.epoch_now) && (c.expires_at === null || epoch(c.expires_at)) &&
    Array.isArray(c.actions) && c.actions.every(k => Object.hasOwn(allowed,k)) &&
    new Set(c.actions).size === c.actions.length && typeof c.report_ready === 'boolean' &&
    ['verified','inconclusive','control_matched'].includes(c.outcome) &&
    (!c.report_ready || c.state === 'sealed') && (!c.report_sha256 || digest(c.report_sha256)))
  checkPreview(p,'fifo_reset_bug')
  requireMatch(p.id === 'fifo_reset_bug' && p.adapter_id === 'rtl.fifo.v1' &&
    p.plan.experiment_id === 'fifo-directed-v1' && p.stimulus.length === 18 &&
    p.plan.budget.wall_time_seconds === 120 && p.plan.budget.max_cycles === 100 &&
    p.plan.budget.max_artifact_bytes === 10485760 &&
    [p.identity.experiment_hash,p.identity.source_hash,p.identity.checker_hash,p.identity.contract_hash,
      p.canonical_sha256,p.source_file_hash,p.driver_hash,p.runner_hash].every(digest))
  requireMatch(c.events.every((e,i) => e.sequence === i+1 && timestamp(e.created_at) &&
    typeof e.actor === 'string' && typeof e.action === 'string' && validID(e.generation)))
  for (const d of [a,b]) {
    if (!d) continue
    checkCampaign(d)
    const attempt = d.attempts[0]
    requireMatch(attempt && d.project_id === p.id && d.source_attempt_id === null && sameInput(d,p) &&
      validID(attempt.experiment_record_id) && attempt.execution_status === d.execution_status &&
      typeof d.execution_status === 'string' && (d.verdict === null || typeof d.verdict === 'string') &&
      (d.heartbeat_at === null || timestamp(d.heartbeat_at)) &&
      d.events.every((e,i,list) => (!i || e.sequence > list[i-1].sequence) && timestamp(e.created_at) && typeof e.kind === 'string'))
  }
  if (c.mode === 'control') requireMatch(!b && !q && !job)
  if (c.mode === 'drill' && a) requireMatch(!a.verdict && !a.attempts[0].result && !a.publication)
  if (q) requireMatch(a?.execution_status === 'interrupted' && digest(q.receipt_sha256) && q.files.length === 14 &&
    q.files.every(f => typeof f.path === 'string' && digest(f.sha256) && Number.isSafeInteger(f.size) && f.size >= 0) &&
    new Set(q.files.map(f => f.path)).size === q.files.length)
  if (b) requireMatch(a && q && a.id !== b.id && a.attempts[0].id !== b.attempts[0].id &&
    a.attempts[0].experiment_record_id !== b.attempts[0].experiment_record_id)
  if (job) requireMatch(b && design(b) && job.attempt_id === b.attempts[0].id && validID(job.id) &&
    typeof job.status === 'string' && (job.status !== 'completed' ||
      digest(job.sha256) && Number.isSafeInteger(job.size_bytes) && job.size_bytes! > 0))
  if (c.outcome === 'verified') requireMatch(c.report_ready && c.mode === 'drill' && b &&
    design(b) && !b.evidence_unavailable && b.verdict === 'design_mismatch' &&
    job?.status === 'completed' && c.comparison?.verified === true &&
    Object.keys(checks).every(key => c.comparison?.[key as keyof typeof checks] === true))
  if (c.outcome === 'control_matched') requireMatch(c.report_ready && c.mode === 'control' && a && design(a) && !a.evidence_unavailable)
}

export function sameReview(a:RecoveryCase,b:RecoveryCase) {
  return a.id === b.id && a.version === b.version && a.mode === b.mode && a.state === b.state &&
    a.generation === b.generation && a.workspace_id === b.workspace_id && sameInput(a.preview,b.preview) &&
    a.original?.attempts[0].id === b.original?.attempts[0].id &&
    a.replacement?.attempts[0].id === b.replacement?.attempts[0].id && a.expires_at === b.expires_at
}
