import { parseInvestigationJson } from '../../engineeringInvestigationApi'
import { Client, sha256 } from '../execution/api'
import { digest, requireMatch, validID } from '../execution/model'
import type { Scope } from '../execution/model'
import { canonical, checkJob, checkStudy, file, header, orders, parentOf, reproduced, same, sourceHash, text, uint } from './model'
import type { Artifact, Decision, Job, Library, Preview, Profile, Slot, Study } from './model'
import { assemble } from './projection'
import type { Observation, Projection } from './projection'

const jobs = '/firmware/jobs'
const path = (j:Job) => jobs+'/'+j.id
const hash = (text:string) => sha256(new TextEncoder().encode(text).buffer)
async function verifySources(study:Study) {
  checkStudy(study)
  await Promise.all(Object.entries(study.texts).map(async ([k,v]) => requireMatch(await hash(v) === sourceHash(study,k))))
  requireMatch(await hash(study.candidate_diff) === study.candidate_diff_sha256 &&
    study.contract_sha256 === sourceHash(study,'register-contract.json') &&
    study.texts[header('bad')].replace('#define STATUS_ADDR 0x40000008u','#define STATUS_ADDR 0x40000004u') === study.texts[header('candidate')] &&
    study.texts[header('candidate')] === study.texts[header('control')])
}
async function checkProfile(p:Profile,scope:Scope) {
  requireMatch(p.workspace_id === scope.workspace_id && p.generation === scope.generation && validID(p.source_workspace_id) &&
    (p.source_workspace_id === scope.workspace_id || scope.capabilities.queue === 'disabled') &&
    p.release_id === scope.release_id && text(p.app_release) && typeof p.ready === 'boolean' &&
    uint(p.revision) && (p.reason === null || text(p.reason)) && uint(p.capacity.available_mib) &&
    uint(p.capacity.required_mib) && (p.capacity.reason === null || text(p.capacity.reason)))
  await verifySources(p.profile)
  return p
}
export async function profile(api:Client,scope:Scope,signal:AbortSignal) {
  return checkProfile(await api.read<Profile>('/firmware/profile',{signal}),scope)
}
export async function list(api:Client,source:string,signal:AbortSignal,before?:number) {
  requireMatch(before === undefined || (uint(before) && before > 0))
  const data = await api.read<Library>(jobs+'?'+(before ? 'before='+before+'&':'')+'limit=5',{signal})
  // A large publication may shorten a page. Ordinals remain dense and cursors are exclusive.
  const newest = before ? Math.min(before-1,data.revision):data.revision
  const oldest = newest-data.items.length+1
  requireMatch(uint(data.revision) && data.items.length <= 5 && oldest >= 1 &&
    (!!data.items.length === !!newest) && data.next_before === (oldest > 1 ? oldest:null) &&
    new Set(data.items.map(j => j.id)).size === data.items.length)
  data.items.forEach(j => checkJob(j,source))
  return data
}
export async function detail(api:Client,source:string,id:string,signal:AbortSignal) {
  requireMatch(validID(id))
  return checkJob(await api.read<Job>(jobs+'/'+id,{signal}),source,id)
}
function request(revision:number,parent:Preview['parent']) {
  return parent ? {operation:'validate',revision,parent_job_id:parent.job_id,parent_version_id:parent.version_id}
    : {operation:'reproduce',revision}
}
export function preview(api:Client,scope:Scope,p:Profile,original?:Job) {
  if (original) requireMatch(reproduced(original) && original.workspace_id === scope.workspace_id && original.release_id === p.release_id)
  const parent = original ? parentOf(original) : null
  const body = request(p.revision,parent)
  return api.submit<Preview>('/firmware/preview',body,async value => {
    await checkProfile(value,scope)
    const {preview_sha256,ready,reason,capacity,source_workspace_id,...bound} = value
    requireMatch(ready && source_workspace_id === p.workspace_id && capacity.available_mib >= capacity.required_mib &&
      value.operation === body.operation && same(value.parent,parent) && same(value.case_order,orders[value.operation]) &&
      value.job_seconds === (parent ? 960:420) && value.settle_seconds === 60 && same(value.profile,p.profile) &&
      value.app_release === p.app_release && value.revision === p.revision && digest(preview_sha256) &&
      preview_sha256 === await hash(canonical(bound)))
  })
}
export function approve(api:Client,p:Preview) {
  return api.submit<Job>(jobs,{...request(p.revision,p.parent),preview_sha256:p.preview_sha256},j => {
    checkJob(j,p.workspace_id)
    requireMatch(j.generation === p.generation && j.release_id === p.release_id && j.app_release === p.app_release &&
      j.preview_sha256 === p.preview_sha256 && j.operation === p.operation && same(j.parent,p.parent))
  })
}
export function cancel(api:Client,job:Job) {
  return api.submit<Job>(path(job)+'/cancel',{revision:job.revision,preview_sha256:job.preview_sha256},j => {
    checkJob(j,job.workspace_id,job.id)
    requireMatch(j.preview_sha256 === job.preview_sha256 && j.revision > job.revision)
  })
}
export function recordDecision(api:Client,job:Job,decision:Decision) {
  requireMatch(job.operation === 'validate' && job.integrity === 'verified' && (decision !== 'accept' || job.outcome === 'eligible'))
  return api.submit<Job>(path(job)+'/reviews',{revision:job.revision,version_id:job.version_id,decision},j => {
    checkJob(j,job.workspace_id,job.id)
    requireMatch(j.preview_sha256 === job.preview_sha256 && j.version_id === job.version_id &&
      j.revision > job.revision && same(j.reviews.slice(0,-1),job.reviews) && j.reviews.at(-1)?.decision === decision)
  })
}
export async function projection(api:Client,job:Job,slot:Slot,study:Study,signal:AbortSignal) {
  // Join one bounded window to the digest-checked observation for full RVFI and bus browsing.
  const endpoint = path(job)+'/cases/'+slot.case+'/projection'
  const [projected,raw] = await Promise.all([
    api.read<Projection>(endpoint+'?order=0&radius=16',{signal}),
    download(api,job,file(job,slot.case+'/observation.json'),signal).then(parse<Observation>),
  ])
  return assemble(projected,raw,job,slot,study)
}
export const filename = (a:Artifact) => a.path.replaceAll('/','__')
export function download(api:Client,j:Job,a:Artifact,signal:AbortSignal) {
  requireMatch(j.integrity === 'verified' && same(file(j,a.path),a))
  const endpoint = a.path === 'report.json' ? '/report' : a.path === 'export.zip' ? '/export' : '/artifacts/'+a.id+'/download'
  const type = a.path.endsWith('.json') ? 'application/json' : a.path.endsWith('.zip') ? 'application/zip':'application/octet-stream'
  return api.binary(path(j)+endpoint,type,{size_bytes:a.size,sha256:a.sha256},signal,filename(a))
}
type RecordSet = {schema_version:string;job_id:string;version_id:string;artifacts:Artifact[]}
type Report = RecordSet & Pick<Job,'operation'|'parent'|'workspace_id'|'generation'|'release_id'|'app_release'|
  'preview_sha256'|'created_at'|'deadline'|'cases'|'outcome'> & {profile:Study}
async function parse<T>(blob:Blob):Promise<T> {
  const raw = new TextDecoder('utf-8',{fatal:true}).decode(await blob.arrayBuffer())
  parseInvestigationJson(raw)
  return JSON.parse(raw) as T
}
export async function evidence(api:Client,j:Job,signal:AbortSignal) {
  const [report,manifest] = await Promise.all([
    download(api,j,file(j,'report.json'),signal).then(parse<Report>),
    download(api,j,file(j,'manifest.json'),signal).then(parse<RecordSet>),
  ])
  await verifySources(report.profile)
  const byPath = (a:Artifact,b:Artifact) => a.path.localeCompare(b.path)
  requireMatch(report.schema_version === 'firmware.study-report.v1' && report.job_id === j.id &&
    report.operation === j.operation && same(report.parent,j.parent) && report.version_id === j.version_id &&
    report.workspace_id === j.workspace_id && report.generation === j.generation && report.release_id === j.release_id &&
    report.app_release === j.app_release && report.preview_sha256 === j.preview_sha256 && report.created_at === j.created_at &&
    report.deadline === j.deadline && same(report.cases,j.cases) && report.outcome === j.outcome &&
    manifest.schema_version === 'firmware.study-manifest.v1' && manifest.job_id === j.id && manifest.version_id === j.version_id &&
    same(report.artifacts.sort(byPath),j.artifacts.filter(a => a.case !== null).sort(byPath)) &&
    same(manifest.artifacts.sort(byPath),j.artifacts.filter(a => !['manifest.json','export.zip'].includes(a.path)).sort(byPath)))
  for (const slot of j.cases) {
    if (!slot.summary?.accepted) continue
    const pin = (path:string) => file(j,slot.case+'/'+path)?.sha256
    const study = report.profile
    requireMatch(pin('registers.h') === sourceHash(study,header(slot.case)) && pin('original-bad-registers.h') === sourceHash(study,header('bad')) &&
      (!slot.case.startsWith('candidate') || pin('candidate.diff') === study.candidate_diff_sha256) &&
      Object.keys(study.texts).filter(k => !k.includes('/') && k !== 'harness.py').every(k => pin(k) === sourceHash(study,k)))
  }
  return report.profile
}
