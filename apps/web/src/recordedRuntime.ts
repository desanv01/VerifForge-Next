import {
  identifier, investigationGet, InvestigationError, localStatusLabels, parseArtifacts, parseInvestigationCapabilities,
  parseInvestigationJson, parseInvestigations, parseLocalStatusDetail, parseLocalStatusInvestigation, parseVersions,
  referenceKey, versionPath,
} from './engineeringInvestigationApi'
import type { LocalStatusRun, VersionSummary } from './engineeringInvestigationApi'
import { parseLocalStatusProjection } from './investigationProjectionApi'
import { rememberTab, tabHeaders } from './recordedTab'

export type CaseId = LocalStatusRun['label']
type Evidence = {
  project_id: string
  investigation_id: string
  version_id: string
  version_sha256: string
  artifact_count: number
  replay_id: string
  parent_id: string
}
export type Runtime = {
  workspace_id: string
  generation: string
  release_id: string
  display_name: string
  checked_at: number
  expires_at: number
  state: 'ready' | 'unpaired' | 'locked' | 'expired' | 'withdrawn' | 'unavailable'
  paired: boolean
  csrf_token?: string
  capabilities?: Record<string, string>
  empty?: boolean
  evidence?: Evidence
}

export class ReaderChanged extends Error {}
export class WorkspaceChanged extends Error {}
export class ReviewRequired extends Error {}

function requireMatch(ok: unknown): asserts ok {
  if (!ok) throw new Error('Recorded workspace identity unavailable.')
}

export function readRuntime(raw: unknown): Runtime {
  const value = raw as Runtime
  const meta = (name: string) => document.querySelector<HTMLMetaElement>(`meta[name="veriforge-${name}"]`)?.content
  if (!value?.workspace_id || value.workspace_id !== meta('workspace')) throw new WorkspaceChanged()
  if (!value.generation || value.generation !== meta('generation') ||
      !value.release_id || value.release_id !== meta('release')) throw new ReaderChanged()
  requireMatch(typeof value.display_name === 'string' && value.display_name.length > 0 && value.display_name.length <= 128 &&
    Number.isSafeInteger(value.checked_at) && Number.isSafeInteger(value.expires_at) &&
    value.checked_at > 0 && value.checked_at <= 8640000000000 && value.expires_at > 0 && value.expires_at <= 8640000000000 &&
    typeof value.paired === 'boolean' &&
    ['ready', 'unpaired', 'locked', 'expired', 'withdrawn', 'unavailable'].includes(value.state))
  if (value.state !== 'ready') return value
  requireMatch(value.paired && typeof value.csrf_token === 'string' && value.csrf_token.length > 0)
  if (value.expires_at * 1000 <= Date.now()) throw new ReviewRequired()
  if (value.empty === true) {
    requireMatch(!value.evidence)
    return value
  }
  const evidence = value.evidence
  requireMatch(evidence && Number.isSafeInteger(evidence.artifact_count) && evidence.artifact_count > 0 &&
    typeof evidence.version_sha256 === 'string' && /^[a-f0-9]{64}$/.test(evidence.version_sha256) &&
    identifier(evidence.replay_id) !== identifier(evidence.parent_id))
  identifier(evidence.project_id)
  identifier(evidence.investigation_id)
  identifier(evidence.version_id)
  return value
}

export function sameReview(a: Runtime, b: Runtime) {
  const old = a.evidence, next = b.evidence
  return a.paired && b.paired && b.state === 'ready' && a.csrf_token === b.csrf_token &&
    a.empty === b.empty && old?.project_id === next?.project_id &&
    old?.investigation_id === next?.investigation_id && old?.version_id === next?.version_id &&
    old?.version_sha256 === next?.version_sha256 && old?.artifact_count === next?.artifact_count &&
    old?.replay_id === next?.replay_id && old?.parent_id === next?.parent_id
}

// Pairing and navigation preferences are the only writes on this profile.
// The session cookie stays HttpOnly. Neither code nor CSRF value enters a URL or cache.
async function writeRuntime(path: 'pair' | 'selection', body: object, signal: AbortSignal, csrf?: string) {
  const response = await fetch(`/api/runtime/${path}`, {
    method: path === 'pair' ? 'POST' : 'PUT', cache: 'no-store', redirect: 'error', referrerPolicy: 'same-origin',
    headers: { 'Content-Type': 'application/json', ...(csrf ? { 'X-CSRF-Token': csrf, ...tabHeaders() } : {}) },
    body: JSON.stringify(body), signal: AbortSignal.any([signal, AbortSignal.timeout(8000)]),
  })
  if (!response.ok) {
    await response.body?.cancel()
    throw new InvestigationError(response.status, 'Workspace request declined.')
  }
  return parseInvestigationJson(await response.text())
}

export async function checkRuntime(signal: AbortSignal, code?: string) {
  const bounded = AbortSignal.any([signal, AbortSignal.timeout(5000)])
  const raw = code === undefined ? await investigationGet('/runtime/status', v => v, bounded)
    : await writeRuntime('pair', { code }, bounded)
  const { tab_proof, ...state } = readRuntime(raw) as Runtime & { tab_proof?: unknown }
  bounded.throwIfAborted()
  if (code !== undefined && state.state === 'ready') rememberTab(tab_proof)
  if (state.state === 'ready' && state.evidence) {
    const health = await investigationGet('/health', parseInvestigationCapabilities, bounded)
    if (!health.localStatusEnabled) throw new ReviewRequired()
  }
  return state
}

export function savedCase(raw: unknown, evidence: Evidence): CaseId | null | 'unavailable' {
  const row = raw as { selection?: Partial<Evidence> & { case_id: CaseId } | null; stale?: boolean }
  if (row?.stale === true) return 'unavailable'
  const value = row?.selection
  if (value === null) return null
  if (!value || value.project_id !== evidence.project_id || value.investigation_id !== evidence.investigation_id ||
      value.version_id !== evidence.version_id || !localStatusLabels.includes(value.case_id)) return 'unavailable'
  return value.case_id
}

export async function saveCase(runtime: Runtime, case_id: CaseId, signal: AbortSignal) {
  requireMatch(runtime.csrf_token && runtime.evidence && runtime.expires_at * 1000 > Date.now())
  const { project_id, investigation_id, version_id } = runtime.evidence
  const result = await writeRuntime('selection', { project_id, investigation_id, version_id, case_id }, signal, runtime.csrf_token)
  requireMatch(savedCase(result, runtime.evidence) === case_id)
}

const selector = 'admission_schema=local_status'

async function resolveVersion(evidence: Evidence, signal: AbortSignal) {
  const { project_id, investigation_id, version_id, version_sha256 } = evidence
  const list = await investigationGet(`/projects/${encodeURIComponent(project_id)}/investigations?${selector}`,
    v => parseInvestigations(v, project_id, 'local_status'), signal)
  const base = `/investigations/${encodeURIComponent(investigation_id)}`
  const parent = await investigationGet(`${base}?${selector}`,
    v => parseLocalStatusInvestigation(v, project_id, investigation_id), signal)
  const listed = list.items.find(item => item.id === investigation_id)
  requireMatch(listed ? listed.latest.id === parent.latest.id && listed.latest.contentHash === parent.latest.contentHash
    : list.next && investigation_id > list.next)
  // The saved key can lie outside page one. Never infer the selection from "latest".
  let after = 0
  let selected: VersionSummary | undefined
  do {
    const page = await investigationGet(`${base}/versions?${selector}&after=${after}&limit=50`,
      v => parseVersions(v, project_id, investigation_id, 'local_status'), signal)
    requireMatch(page.items.every(row => row.ordinal > after && row.ordinal <= parent.latest.ordinal))
    selected = page.items.find(row => row.id === version_id)
    if (selected || page.next === null) break
    after = page.next
  } while (after < parent.latest.ordinal)
  requireMatch(selected?.contentHash === version_sha256 &&
    (selected.ordinal !== parent.latest.ordinal || (parent.latest.id === selected.id && parent.latest.contentHash === version_sha256)))
  return selected
}

export async function openRecorded(evidence: Evidence, session: AbortSignal) {
  const signal = AbortSignal.any([session, AbortSignal.timeout(30000)])
  const project = await investigationGet('/projects', raw => {
    const { items } = raw as { items: { id: string; name: string; kind: string; domains: string[] }[] }
    const matches = items.filter(item => item.id === evidence.project_id)
    requireMatch(matches.length === 1 && matches[0].kind === 'engineering_recorded' &&
      typeof matches[0].name === 'string' && matches[0].domains.includes('firmware'))
    return matches[0].name
  }, signal)
  const selection = await investigationGet('/runtime/selection', value => savedCase(value, evidence), signal)
  const version = await resolveVersion(evidence, signal)
  const path = versionPath(version.investigationId, version.id)
  const detail = await investigationGet(path, v => parseLocalStatusDetail(v, version), signal)
  const artifacts = await investigationGet(`${path}/artifacts`, v => parseArtifacts(v, detail), signal)
  requireMatch(artifacts.length === evidence.artifact_count)
  // Byte equality alone does not identify a replay. Both attempts must resolve
  // independently to their reviewed firmware association in this exact version.
  for (const [label, rowId] of [['candidate', evidence.parent_id], ['candidate-replay', evidence.replay_id]] as const) {
    const run = detail.runs.find(r => r.label === label)
    const row = artifacts.find(a => a.id === rowId)
    requireMatch(row && run && row.attemptId === run.externalRunId &&
      referenceKey(row) === referenceKey(run.artifacts['firmware.bin']) && row.sha256 === run.artifacts['firmware.bin'].sha256)
  }
  const projection = await investigationGet(`${path}/projection`, raw => parseLocalStatusProjection(raw, detail), signal)
  signal.throwIfAborted()
  return { project, selection, detail, artifacts, projection }
}

export type RecordedData = Awaited<ReturnType<typeof openRecorded>>
