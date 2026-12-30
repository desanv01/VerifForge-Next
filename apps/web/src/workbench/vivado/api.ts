import { RequestError } from '../execution/api'
import type { Client } from '../execution/api'
import { requireMatch } from '../execution/model'
import type { Scope } from '../execution/model'
import { checkProject, checkStudy, permitted, uuid } from './model'
import type { Action, FileRef, Snapshot, Study } from './model'

const path = (s:Study) => '/vivado/studies/'+s.id
const pendingKey = (scope:Scope) => 'vf.vivado.pending.'+scope.workspace_id

export async function snapshot(api:Client,scope:Scope,signal:AbortSignal,previous?:Snapshot) {
  const r = await api.read<Snapshot>('/vivado/readiness',{signal})
  requireMatch(r.workspace_id === scope.workspace_id && typeof r.writable === 'boolean' &&
    typeof r.ready === 'boolean' && Array.isArray(r.blocked) && r.blocked.every(x => typeof x === 'string') &&
    r.studies.length === 1)
  checkProject(r.project)
  const s = r.studies[0]
  checkStudy(s,s.id)
  if (previous) {
    const p = previous.studies[0]
    requireMatch(p.id === s.id && s.version >= p.version &&
      JSON.stringify(r.project) === JSON.stringify(previous.project))
  }
  if (s.report) requireMatch(s.report.project.original_sha256 === r.project.original_sha256 &&
    s.report.project.candidate_sha256 === r.project.candidate_sha256 &&
    s.report.project.requirements_sha256 === r.project.requirements_sha256 &&
    s.report.project.xdc_sha256 === r.project.xdc_sha256)
  return r
}

export async function history(api:Client,s:Study,attempt:string,signal:AbortSignal) {
  requireMatch(s.attempts.some(a => a.id === attempt))
  const result = await api.read<Study>(path(s)+'/attempts/'+attempt,{signal})
  checkStudy(result,s.id)
  requireMatch(result.attempt_id === attempt)
  return result
}

export function sameReview(a:Study,b:Study) {
  return a.id === b.id && a.version === b.version && a.status === b.status && a.next_stage === b.next_stage &&
    a.attempt_id === b.attempt_id && a.export?.sha256 === b.export?.sha256
}

export function pending(scope:Scope) {
  try { return sessionStorage.getItem(pendingKey(scope)) }
  catch { return 'unavailable' }
}

export async function reconcile(api:Client,scope:Scope,s:Study,signal:AbortSignal) {
  const key = pending(scope)
  if (!key) return ''
  if (!uuid(key)) return 'Browser storage unavailable. Writes are disabled.'
  try {
    const reply = await api.read<{attempt_id:string;version:number;action:string}>(path(s)+'/requests/'+key,{signal})
    requireMatch(s.version >= reply.version && s.attempts.some(a => a.id === reply.attempt_id))
    if (pending(scope) === key) sessionStorage.removeItem(pendingKey(scope))
    return ''
  } catch {
    return 'Awaiting confirmation of request '+key+'. Refresh to check its history. No request will be repeated.'
  }
}

export async function submit(api:Client,scope:Scope,review:Snapshot,input:Action) {
  const r = await snapshot(api,scope,api.signal,review)
  const s = r.studies[0]
  if (!sameReview(review.studies[0],s) || !permitted(r,s,input) || pending(scope)) {
    throw new RequestError(409,'Review changed. Refresh before continuing.')
  }
  const {action,...fields} = input
  const key = crypto.randomUUID()
  sessionStorage.setItem(pendingKey(scope),key)
  try {
    const reply = await api.read<Study>(path(s)+'/'+action,{key,body:{
      workspace_id:scope.workspace_id,expected_version:s.version,attempt_id:s.attempt_id,request_key:key,...fields,
    }})
    checkStudy(reply,s.id)
    requireMatch(reply.version >= s.version && (action === 'approve' || reply.attempt_id === s.attempt_id))
    sessionStorage.removeItem(pendingKey(scope))
    return reply.version
  } catch (error) {
    if (error instanceof RequestError && [400,401,403,404,409,412,422].includes(error.status)) {
      sessionStorage.removeItem(pendingKey(scope))
    }
    throw error
  }
}

export function binary(api:Client,s:Study,f:FileRef,signal:AbortSignal,current:boolean) {
  const zip = s.export === f
  const report = current && f.name === 'report.json'
  const route = zip ? '/exports/'+f.id : report ? '/report' : '/files/'+f.id
  return api.binary(path(s)+route,zip ? 'application/zip' : report ? 'application/json':'application/octet-stream',
    {sha256:f.sha256,size_bytes:f.size},signal,f.name)
}
