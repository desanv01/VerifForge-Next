import { parseInvestigationJson } from '../../engineeringInvestigationApi'
import { Client, sha256 } from '../execution/api'
import { digest, requireMatch, validID } from '../execution/model'
import type { Scope } from '../execution/model'
import { canonical, checkJob, checkStudy, same, text, uint } from './model'
import type { Artifact, Job, Library, Preview, Profile, Slot, Study } from './model'
import { checkProjection } from './projection'
import type { Projection } from './projection'

const jobs = '/riscv/jobs'
const path = (j:Job) => jobs+'/'+j.id
function checkProfile(p:Profile,scope:Scope) {
  requireMatch(p.workspace_id === scope.workspace_id && p.generation === scope.generation && validID(p.source_workspace_id) &&
    (p.source_workspace_id === scope.workspace_id || scope.capabilities.queue === 'disabled') &&
    p.release_id === scope.release_id && text(p.app_release) && typeof p.ready === 'boolean' &&
    uint(p.revision) && (p.reason === null || text(p.reason)) && uint(p.capacity.available_mib) &&
    uint(p.capacity.required_mib) && (p.capacity.reason === null || text(p.capacity.reason)))
  checkStudy(p.profile)
  return p
}
export async function profile(api:Client,scope:Scope,signal:AbortSignal) {
  return checkProfile(await api.read<Profile>('/riscv/profile',{signal}),scope)
}
export async function list(api:Client,source:string,signal:AbortSignal) {
  const data = await api.read<Library>(jobs,{signal})
  requireMatch(uint(data.revision) && data.revision === data.items.length &&
    new Set(data.items.map(j => j.id)).size === data.items.length)
  data.items.forEach(j => checkJob(j,source))
  return data
}
export async function detail(api:Client,source:string,id:string,signal:AbortSignal) {
  requireMatch(validID(id))
  return checkJob(await api.read<Job>(jobs+'/'+id,{signal}),source,id)
}
export function preview(api:Client,scope:Scope,p:Profile) {
  return api.submit<Preview>('/riscv/preview',{revision:p.revision},async value => {
    checkProfile(value,scope)
    const {preview_sha256,ready,reason,capacity,source_workspace_id,...bound} = value
    requireMatch(ready && capacity.available_mib >= capacity.required_mib && same(value.profile,p.profile) &&
      value.app_release === p.app_release && value.revision === p.revision && digest(preview_sha256) &&
      preview_sha256 === await sha256(new TextEncoder().encode(canonical(bound)).buffer))
  })
}
const approval = ({revision,preview_sha256}:Preview|Job) => ({revision,preview_sha256})
export function approve(api:Client,p:Preview) {
  return api.submit<Job>(jobs,approval(p),j => {
    checkJob(j,p.workspace_id)
    requireMatch(j.generation === p.generation && j.release_id === p.release_id && j.app_release === p.app_release &&
      j.preview_sha256 === p.preview_sha256)
  })
}
export function cancel(api:Client,job:Job) {
  return api.submit<Job>(path(job)+'/cancel',approval(job),j => {
    checkJob(j,job.workspace_id,job.id)
    requireMatch(j.preview_sha256 === job.preview_sha256 && j.revision >= job.revision)
  })
}
export async function projection(api:Client,job:Job,slot:Slot,order:number,signal:AbortSignal) {
  // The reviewed workload retires at most 17 instructions. A radius of 16
  // includes every row, even when inspecting an endpoint.
  const endpoint = path(job)+'/cases/'+slot.case+'/projection?order='+order+'&radius=16'
  const p = await api.read<Projection>(endpoint,{signal})
  return checkProjection(p,job,slot,order)
}
export const file = (j:Job,path:string) => j.artifacts.find(a => a.path === path)!
export const filename = (a:Artifact) => a.path.replaceAll('/','__')
export function download(api:Client,j:Job,a:Artifact,signal:AbortSignal) {
  const endpoint = a.path === 'report.json' ? '/report' : a.path === 'export.zip' ? '/export' : '/artifacts/'+a.id+'/download'
  const type = a.path.endsWith('.json') ? 'application/json' : a.path.endsWith('.zip') ? 'application/zip':'application/octet-stream'
  return api.binary(path(j)+endpoint,type,{size_bytes:a.size,sha256:a.sha256},signal,filename(a))
}
type RecordSet = {schema_version:string;job_id:string;artifacts:Artifact[]}
type Report = RecordSet & Pick<Job,'workspace_id'|'generation'|'release_id'|'app_release'|'preview_sha256'|'created_at'|'deadline'|'cases'|'outcome'> & {profile:Study}
async function parse<T>(blob:Blob):Promise<T> {
  const raw = new TextDecoder('utf-8',{fatal:true}).decode(await blob.arrayBuffer())
  parseInvestigationJson(raw)
  return JSON.parse(raw) as T
}
export async function evidence(api:Client,j:Job,signal:AbortSignal) {
  const report = await parse<Report>(await download(api,j,file(j,'report.json'),signal))
  const manifest = await parse<RecordSet>(await download(api,j,file(j,'manifest.json'),signal))
  checkStudy(report.profile)
  const byPath = (a:Artifact,b:Artifact) => a.path.localeCompare(b.path)
  requireMatch(report.schema_version === 'riscv.study-report.v1' && report.job_id === j.id &&
    report.workspace_id === j.workspace_id && report.generation === j.generation && report.release_id === j.release_id &&
    report.app_release === j.app_release && report.preview_sha256 === j.preview_sha256 && report.created_at === j.created_at &&
    report.deadline === j.deadline && same(report.cases,j.cases) && report.outcome === j.outcome &&
    manifest.schema_version === 'riscv.study-manifest.v1' && manifest.job_id === j.id &&
    same(report.artifacts.sort(byPath),j.artifacts.filter(a => !['manifest.json','report.json','export.zip'].includes(a.path)).sort(byPath)) &&
    same(manifest.artifacts.sort(byPath),j.artifacts.filter(a => !['manifest.json','export.zip'].includes(a.path)).sort(byPath)))
  return report
}
