import { parseInvestigationJson } from '../../engineeringInvestigationApi'
import { compatibleStatus, parseRepairReport, parseRepairStatus } from '../../repairApi'
import type { Client } from '../execution/api'
import { digest, requireMatch, validID } from '../execution/model'
import { attempt, cases, checkDetail, checkPreview, checkSummary, checker, contract, corrected, hashText, measured,
  original, plans, signature, sorted, sourceHash, suite } from './model'
import type { Detail, Fixture, Preview, Summary } from './model'

export async function projects(api:Client,signal:AbortSignal) {
  const {items} = await api.read<{items:(Preview & {id:Fixture;adapter_id:string})[]}>('/projects',{signal})
  requireMatch(items.length === 2 && new Set(items.map(p => p.id)).size === 2)
  await Promise.all(items.map(p => {
    requireMatch(p.adapter_id === 'rtl.arithmetic.v1')
    return checkPreview(p,p.id,plans[p.id === original ? 0 : 1])
  }))
  return items
}

export async function historyList(api:Client,signal:AbortSignal) {
  const rows:Summary[] = []
  while (true) {
    const {items,total} = await api.read<{items:Summary[];total:number}>('/campaigns?limit=50&offset='+rows.length,{signal})
    requireMatch(Number.isSafeInteger(total) && total >= 0 && items.length <= 50 && (items.length || rows.length >= total))
    rows.push(...items.map(checkSummary))
    if (rows.length >= total) break
  }
  requireMatch(new Set(rows.map(c => c.id)).size === rows.length)
  return rows
}

export async function byAttempt(api:Client,id:string,signal:AbortSignal) {
  requireMatch(validID(id))
  return checkDetail(await api.read<Detail>('/attempts/'+id,{signal}),undefined,id)
}

type Decision = { decision:'accept'|'reject'; report_hash:string; created_at:string }
type JobMeta = { decisions:Decision[]; created_at:string; updated_at:string }
export type Job = ReturnType<typeof parseRepairStatus> & JobMeta

export function checkJob(value:unknown,parent:string,id?:string,prior?:Job):Job {
  const j = compatibleStatus(prior ?? null,parseRepairStatus(value,parent,'arithmetic',id,true))
  const {decisions,created_at,updated_at} = value as JobMeta
  requireMatch(validID(j.id) && j.kind === 'candidate' && j.candidate === corrected && j.suite === suite &&
    j.cases.length === 6 && j.cycles === 72 && j.bytes === 60*1048576 && j.limits.seconds === 1800 &&
    j.provenance.origin === 'curated_catalog' && Array.isArray(decisions) && decisions.every(d =>
      ['accept','reject'].includes(d.decision) && j.reportHash && d.report_hash === j.reportHash && Number.isFinite(Date.parse(d.created_at))))
  const ids = new Set([parent])
  j.cases.forEach((row,i) => {
    requireMatch(row.planHash === plans[i] && row.role === cases[i][0] && row.label === cases[i][1] &&
      row.fixture === (i ? corrected : original) && validID(row.campaign))
    for (const key of [row.campaign,row.experiment,row.attempt,row.result?.attempt]) if (key) {
      requireMatch(validID(key) && !ids.has(key))
      ids.add(key)
    }
    if (row.result) {
      const identity = row.result.identity
      requireMatch(identity.checker === checker && identity.contract === contract &&
        identity.source === sourceHash(i ? corrected : original) && identity.experiment === plans[i])
    }
  })
  return {...j,decisions,created_at,updated_at}
}

export type Proposal = {
  confirmation:string; original_attempt_id:string; original_result_hash:string; release_id:string
  policy_hash:string; suite_hash:string; reserved_cycles:number; reserved_artifact_bytes:number
  limits:{max_wall_seconds:number}; cases:(Preview & {ordinal:number;role:string;label:string})[]
}
export async function proposal(api:Client,c:Detail,signal:AbortSignal) {
  const p = await api.read<Proposal>('/attempts/'+attempt(c)+'/repairs/preview',{signal})
  requireMatch(c.repair_ready && p.original_attempt_id === attempt(c) && p.release_id === c.release_id &&
    p.cases.length === 6 && p.reserved_cycles === 72 && p.reserved_artifact_bytes === 60*1048576 &&
    p.limits.max_wall_seconds === 1800 && p.suite_hash === suite && digest(p.original_result_hash) &&
    digest(p.policy_hash) && typeof p.confirmation === 'string' && p.confirmation.length > 0)
  await Promise.all(p.cases.map((row,i) => {
    requireMatch(row.ordinal === i+1 && row.role === cases[i][0] && row.label === cases[i][1] &&
      row.source === c.source && row.source_file_hash === c.source_file_hash)
    return checkPreview(row,i ? corrected : original,plans[i])
  }))
  return p
}

type WrappedReport = {
  canonical_json:string; sha256:string
  report:{original_plan:object;original_result:object;reserved_cycles:number;reserved_artifact_bytes:number;deadline_at:string;
    family_candidate_report?:{validation:{original_result:object;original_replay:object;candidate_experiments:object[];
      witness:object;neighbors:object[];regressions:object[];source_review:object}}}
}

export async function checkedReport(api:Client,job:Job,signal:AbortSignal) {
  requireMatch(job.reportReady && job.reportHash)
  const raw = await api.read<WrappedReport>('/repairs/'+job.id+'/report',{signal,expectedStatus:200})
  requireMatch(typeof raw.canonical_json === 'string' && await hashText(raw.canonical_json) === job.reportHash &&
    sorted(parseInvestigationJson(raw.canonical_json)) === sorted(raw.report))
  const parent = await byAttempt(api,job.original,signal)
  const originalResult = parent.attempts[0].result
  requireMatch(measured(parent) && originalResult?.failure_signature?.signature_hash === signature &&
    originalResult.failure_signature.first_cycle === 6 && originalResult.failure_signature.expected === '65025' &&
    originalResult.failure_signature.observed === '1' && sorted(raw.report.original_plan) === sorted(parent.plan) &&
    sorted(raw.report.original_result) === sorted(originalResult) && raw.report.reserved_cycles === job.cycles &&
    raw.report.reserved_artifact_bytes === job.bytes && Date.parse(raw.report.deadline_at) === Date.parse(job.deadline))
  const parsed = parseRepairReport(raw,job,'arithmetic',originalResult.attempt_id)
  requireMatch(parsed.reason === job.reason && parsed.cleanup === job.cleanup)
  // Fetch each published case through its own authorized read. Never bind DB
  // attempts to runner attempts on the basis of equal content or equal stimuli.
  const checked:Detail[] = []
  for (const row of job.cases) if (row.result) {
    requireMatch(row.attempt)
    const c = await byAttempt(api,row.attempt,signal)
    requireMatch(measured(c) && c.job_id === job.id && c.original_attempt_id === job.original &&
      c.ordinal === row.ordinal && c.id === row.campaign && c.attempts[0].experiment_record_id === row.experiment &&
      sorted(c.plan) === sorted(row.plan) && sorted(c.attempts[0].result) === sorted(row.checkedResult))
    checked.push(c)
  }
  const v = raw.report.family_candidate_report?.validation
  const candidate = parsed.candidate
  if (candidate && candidate.status !== 'original_not_reproduced') {
    requireMatch(v && job.state === 'completed' && candidate.status === job.reason && checked.length === 6 &&
      candidate.sources && !candidate.sources.bytesChanged && candidate.sources.configurationChanged &&
      candidate.sources.original.variant === 2 && candidate.sources.candidate.variant === 0 &&
      candidate.sources.original.fileHash === parent.source_file_hash && !candidate.sourceDiff && candidate.configurationDiff &&
      sorted(v.original_result) === sorted(originalResult) && sorted(v.candidate_experiments) === sorted(job.cases.slice(1).map(c => c.plan)) &&
      sorted([v.original_replay,v.witness,...v.neighbors,...v.regressions]) === sorted(job.cases.map(c => c.checkedResult)) &&
      sorted(checked[0].observed) === sorted(parent.observed) &&
      sorted(checked[0].attempts[0].result?.failure_signature) === sorted(originalResult.failure_signature))
    const pass = checked.slice(1).every(c => c.verdict === 'pass_within_scope')
    requireMatch(pass === (candidate.status === 'validated_under_checks'))
  } else requireMatch(job.reason !== 'validated_under_checks' && job.reason !== 'failed_under_checks')
  return {...parsed,canonical:raw.canonical_json,parent,checked}
}
