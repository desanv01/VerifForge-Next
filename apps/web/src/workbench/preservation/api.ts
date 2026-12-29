import { parseInvestigationJson } from '../../engineeringInvestigationApi'

export const stages = {
  capture: 'Capture rehearsal',
  restore: 'Restore verification copy A',
  clone: 'Create adoption copy B',
  migrate: 'Migrate copy B',
  verify: 'Verify existing schema',
  recover: 'Restore recovery copy C',
  publish: 'Publish read-only history',
}
export type Stage = keyof typeof stages
export type Preview = {
  previewId: string; operationId: string; stage: Stage; generation: number; runId: string; revision: string; release: string
  expiresAt: string; budgetSeconds: number; digest: string
  source: string; destination: string; pin: string; changes: string[]; cleanup: string
}
export type Operation = {
  operationId: string; stage: Stage; startedAt: string; finishedAt: string | null
  budgetSeconds: number; phase: string; error: string | null
  execution: 'running' | 'cancelling' | 'completed' | 'failed' | 'cancelled' | 'timed_out' | 'interrupted'
}
export type Download = {id: string; name: string; size: number; sha256: string}
export type Check = {name: string; expected: string; observed: string; match: boolean}
export type Investigation = {
  id: string; project: string; version: string; parent: string; sha256: string; artifacts: string[]
}
export type Campaign = Investigation & {
  adapter: string; experiment: string; attempt: string; events: number; findings: number
  execution: 'completed' | 'cancelled' | 'draft'
  verdict: 'design_mismatch' | 'pass_within_scope' | 'none'
}
type CommonState = {
  runId: string; revision: '13' | '14' | '15'; generation: number
  nextStage: Stage | null; operations: Operation[]
  release: string; availability: {ready: boolean; reason: string; source: string; destination: string; pin: string}
  evidence: {
    summary?: Record<string, string>
    tables?: {name: string; rows: number; sha256: string}[]
    investigations?: Investigation[]
    quarantine?: {id: string; reason: string}[]
    downloads?: Download[]
    checks?: Check[]
  }
}
export type Archive = CommonState & {
  integrity: 'match'; provenance: 'historical'; adoption: 'accepted'; decision: 'read-only'
  evidence: { investigations: Campaign[]; downloads: Download[] }
}
export type State = Archive | (CommonState & {
  integrity: 'match' | 'mismatch' | 'unknown'; provenance: 'synthetic'
  adoption: 'inconclusive' | 'rejected'; decision: 'defer'
})
export type Session = {token: string; csrf: string; writer: boolean; expiresAt: string; state: State}

export class Refusal extends Error {
  constructor(public status: number, message: string) { super(message) }
}
function requireValid(ok: unknown): asserts ok {
  if (!ok) throw new Refusal(409, 'The controller response could not be verified. Reconcile the run before continuing.')
}
const text = (v: unknown) => typeof v === 'string'
const present = (v: unknown) => text(v) && v.length > 0
const count = (n: number) => Number.isSafeInteger(n) && n >= 0
const digest = (v: string) => text(v) && /^[a-f0-9]{64}$/.test(v)
const slug = (v: string) => text(v) && /^[\w-]{1,128}$/.test(v)
const time = (v: string) => text(v) && Number.isFinite(Date.parse(v))
export function route(s: State): Stage[] {
  return ['capture','restore','clone',s.revision === '15' ? 'verify' : 'migrate','recover','publish']
}

export const active = (op?: Operation) => op?.execution === 'running' || op?.execution === 'cancelling'
export const published = (s: State) => s.provenance === 'historical' ||
  s.operations.some(op => op.stage === 'publish' && op.execution === 'completed')

function validateArchive(s: Archive) {
  requireValid(s.revision === '15' && s.generation === 1 && s.nextStage === null && s.operations.length === 0 &&
    s.integrity === 'match' && s.adoption === 'accepted' && s.decision === 'read-only')
  const {investigations, downloads, quarantine, checks} = s.evidence
  requireValid(Array.isArray(investigations) && investigations.length && Array.isArray(downloads) && Array.isArray(quarantine))
  requireValid(checks?.length && checks.every(check => check.match && check.expected === check.observed))
  const projects = new Map(investigations.map(r => [r.id, r.project]))
  const unclaimed = new Map(downloads.map(f => [f.id, f.name]))
  const ids = new Set(downloads.map(f => f.id.toLowerCase()))
  requireValid(quarantine.every(q => !ids.has(q.id.toLowerCase())))
  for (const r of investigations) {
    requireValid(r.id === r.version && (!r.parent || (r.parent !== r.id && projects.get(r.parent) === r.project)) &&
      present(r.adapter) && present(r.experiment) && count(r.events) && count(r.findings) &&
      (r.execution === 'completed' ? r.artifacts.length && ['design_mismatch','pass_within_scope'].includes(r.verdict)
        : ['cancelled','draft'].includes(r.execution) && !r.artifacts.length && r.verdict === 'none') &&
      (r.execution === 'draft' ? r.attempt === '' : present(r.attempt)))
    for (const id of r.artifacts) requireValid(unclaimed.delete(id))
  }
  const reports = [...unclaimed.values()]
  requireValid(reports.length === 2 && reports.includes('verification.json') && reports.includes('evidence.zip'))
}

function validate(s: State, previous?: State) {
  requireValid(present(s.runId) && present(s.release) && count(s.generation) && ['13','14','15'].includes(s.revision) &&
    Array.isArray(s.operations))
  if (s.provenance !== 'historical') requireValid(s.provenance === 'synthetic' && ['match','mismatch','unknown'].includes(s.integrity) &&
    ['inconclusive','rejected'].includes(s.adoption) && s.decision === 'defer')
  const a = s.availability
  requireValid(typeof a.ready === 'boolean' && [a.source,a.destination,a.pin,a.reason].every(text))
  if (previous) requireValid(s.provenance === previous.provenance && s.runId === previous.runId && s.revision === previous.revision &&
    s.release === previous.release && s.generation >= previous.generation)
  const ordered = route(s)
  requireValid(s.nextStage === null || (s.nextStage === ordered[s.operations.length] &&
    s.operations.every(op => op.execution === 'completed')))
  requireValid(s.operations.length <= ordered.length &&
    new Set(s.operations.map(op => op.operationId)).size === s.operations.length &&
    s.operations.every((op, i) => present(op.operationId) && op.stage === ordered[i] &&
    time(op.startedAt) && (op.finishedAt === null || time(op.finishedAt)) && count(op.budgetSeconds) &&
    text(op.phase) && (op.error === null || text(op.error)) &&
    (op.execution === 'completed' || (i === s.operations.length - 1 &&
      (active(op) || ['failed','cancelled','timed_out','interrupted'].includes(op.execution))))))
  if (previous) requireValid(previous.operations.every((op,i) =>
    s.operations[i]?.operationId === op.operationId && (active(op) || s.operations[i].execution === op.execution)))
  const e = s.evidence
  const files = e.downloads ?? []
  const records = e.investigations ?? []
  requireValid(Object.values(e.summary ?? {}).every(text) &&
    (e.tables ?? []).every(t => present(t.name) && count(t.rows) && digest(t.sha256)) &&
    (e.checks ?? []).every(c => present(c.name) && text(c.expected) && text(c.observed) && typeof c.match === 'boolean') &&
    (e.quarantine ?? []).every(q => present(q.id) && text(q.reason)) &&
    files.every(f => slug(f.id) && text(f.name) && /^[\w-][\w.-]{0,185}\.(json|txt|zip)$/.test(f.name) &&
      count(f.size) && f.size <= 17 * 1024 * 1024 && digest(f.sha256)) &&
    records.every(r => [r.id,r.project].every(present) && slug(r.version) && (r.parent === '' || slug(r.parent)) &&
      digest(r.sha256) && r.artifacts.every(slug) && new Set(r.artifacts).size === r.artifacts.length) &&
    new Set(files.map(f => f.id.toLowerCase())).size === files.length &&
    new Set(records.map(r => r.version)).size === records.length &&
    (published(s) || (!files.length && !records.length)))
  if (s.provenance === 'historical') validateArchive(s)
  return s
}

async function request(tab: string, signal: AbortSignal, path: string, session?: Session, body?: object, etag?: string) {
  const headers: Record<string,string> = {'X-Tab':tab}
  if (session) {
    if (Date.parse(session.expiresAt) <= Date.now()) throw new Refusal(401, 'Access expired. Pair again.')
    headers.Authorization = 'Bearer ' + session.token
    headers['X-CSRF'] = session.csrf
  }
  if (body) headers['Content-Type'] = 'application/json'
  if (etag) headers['If-Match'] = '"' + etag + '"'
  const response = await fetch('/api/preservation/' + path, {
    headers, method: body ? 'POST' : 'GET', body: body && JSON.stringify(body),
    credentials: 'omit', referrerPolicy: 'same-origin', redirect: 'error', cache: 'no-store',
    signal: AbortSignal.any([signal, AbortSignal.timeout(etag ? 30000 : 15000)]),
  })
  if (!response.ok) {
    const problem = await response.json().catch(() => null)
    throw new Refusal(response.status, present(problem?.error) ? problem.error : 'Request refused. Check the Windows controller.')
  }
  return response
}

async function read<T>(response: Response) {
  requireValid(response.headers.get('content-type')?.split(';')[0] === 'application/json')
  const raw = await response.text()
  requireValid(raw.length <= 8 * 1024 * 1024)
  parseInvestigationJson(raw)
  return JSON.parse(raw) as T
}

export async function pair(tab: string, signal: AbortSignal, code: string) {
  const session = await read<Session>(await request(tab, signal, 'pair', undefined, {code}))
  requireValid(present(session.token) && present(session.csrf) && typeof session.writer === 'boolean' &&
    time(session.expiresAt) && Date.parse(session.expiresAt) > Date.now())
  validate(session.state)
  requireValid(!session.writer || session.state.provenance === 'synthetic')
  return session
}

export class Controller {
  constructor(private tab: string, private signal: AbortSignal, private session: Session) {}
  private fetch(path: string, body?: object, sha?: string) {
    return request(this.tab, this.signal, path, this.session, body, sha)
  }
  async preview() {
    const s = this.session.state
    requireValid(s.provenance === 'synthetic' && this.session.writer && s.availability.ready && s.nextStage && !active(s.operations.at(-1)))
    const p = await read<Preview>(await this.fetch('preview', {stage:s.nextStage, generation:s.generation}))
    requireValid(p.stage === s.nextStage && p.generation === s.generation && p.runId === s.runId &&
      p.revision === s.revision && p.pin === s.availability.pin && p.source === s.availability.source &&
      p.destination === s.availability.destination && present(p.previewId) && digest(p.digest) &&
      text(p.operationId) && /^[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$/.test(p.operationId) &&
      !s.operations.some(op => op.operationId === p.operationId) &&
      count(p.budgetSeconds) && present(p.cleanup) && p.changes.length && p.changes.every(present) &&
      p.release === s.release && Date.parse(p.expiresAt) > Date.now())
    return p
  }
  async state(path: 'approve' | 'cancel' | 'state' = 'state', body?: object) {
    requireValid(path === 'state' ? !body : this.session.writer && this.session.state.provenance === 'synthetic' && body)
    const next = validate(await read<State>(await this.fetch(path, body)), this.session.state)
    return {...this.session, state:next}
  }
  async unpair() { await this.fetch('unpair', {}) }
  async download(file: Download, version?: string) {
    const s = this.session.state
    requireValid(published(s) && s.evidence.downloads?.includes(file))
    const owners = s.evidence.investigations?.filter(record => record.artifacts.includes(file.id)) ?? []
    requireValid(version ? owners.some(owner => owner.version === version) : !owners.length)
    const scope = version ? 'versions/' + encodeURIComponent(version) + '/' : ''
    const response = await this.fetch(scope + 'downloads/' + encodeURIComponent(file.id), undefined, file.sha256)
    const h = response.headers
    requireValid(response.status === 200 && h.get('etag') === '"' + file.sha256 + '"' &&
      h.get('content-length') === String(file.size) && h.get('cache-control')?.includes('no-store') &&
      h.get('content-disposition') === 'attachment; filename="' + file.name + '"')
    const raw = await response.arrayBuffer()
    const sha = new Uint8Array(await crypto.subtle.digest('SHA-256', raw))
    if (raw.byteLength !== file.size || Array.from(sha, b => b.toString(16).padStart(2,'0')).join('') !== file.sha256)
      throw new Refusal(412, 'The size or SHA-256 differs from the selected evidence. Nothing was saved.')
    this.signal.throwIfAborted()
    requireValid(Date.parse(this.session.expiresAt) > Date.now())
    const url = URL.createObjectURL(new Blob([raw], {type:'application/octet-stream'}))
    const link = document.createElement('a')
    link.href = url
    link.download = file.name
    link.click()
    window.setTimeout(() => URL.revokeObjectURL(url), 1000)
  }
}
