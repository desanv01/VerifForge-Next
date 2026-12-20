import { identifier, investigationGet } from '../engineeringInvestigationApi'
import { openRecorded, ReviewRequired, writeRuntime } from '../recordedRuntime'
import type { Catalog, FifoData, FifoRecord, Preferences, Runtime, Saved, Workspace } from './types'
import { bounded, keys, validState } from './state'

function requireValid(condition: unknown): asserts condition {
  if (!condition) throw new ReviewRequired()
}
const sha = (s: unknown) => typeof s === 'string' && /^[a-f0-9]{64}$/.test(s)
const short = (s: unknown) => typeof s === 'string' && s.length > 0 && s.length <= 512

// Compare representations independently of the JSON encoder's object key order.
function canonical(value: unknown): string {
  return JSON.stringify(value, (_, v) => v && typeof v === 'object' && !Array.isArray(v)
    ? Object.fromEntries(Object.keys(v).sort().map(k => [k, v[k]])) : v)
}

export function catalogFor(runtime: Runtime, signal: AbortSignal) {
  return investigationGet('/runtime/catalog', value => {
    const c = value as Catalog
    requireValid(keys(c, { workspace_id: '', generation: '', catalog_sha256: '', status: null, fifo: null }) &&
      c.workspace_id === runtime.workspace_id && c.generation === runtime.generation &&
      sha(c.catalog_sha256) && canonical(c.status) === canonical(runtime.evidence ?? null))
    const f = c.fifo
    if (f !== null) {
      requireValid(c.status && keys(f, { project_id: '', record_key: '', stimulus_sha256: '', stimulus_bytes: 0 }) &&
        sha(f.record_key) && sha(f.stimulus_sha256) && bounded(f.stimulus_bytes, 1, 1048576))
      identifier(f.project_id)
    }
    return c
  }, signal)
}

export function parseTrace(raw: unknown, record: FifoRecord) {
  const f = raw as FifoData
  const ids = ['campaign_id', 'db_attempt_id', 'runner_attempt_id', 'experiment_record_id', 'experiment_id', 'contract_id'] as const
  const hashes = ['source_hash', 'checker_hash', 'contract_hash', 'experiment_hash', 'environment_hash'] as const
  requireValid(keys(f, { ...record, ...Object.fromEntries(ids.map(id => [id, ''])), execution_status: '', verdict: '',
    identity: {}, tool_versions: [], source: '', contract: '', source_sha256: '', result_sha256: '', trace: [] }) &&
    f.record_key === record.record_key && f.project_id === record.project_id &&
    f.stimulus_sha256 === record.stimulus_sha256 && f.stimulus_bytes === record.stimulus_bytes &&
    f.execution_status === 'completed' && f.verdict === 'pass_within_scope' && sha(f.result_sha256) &&
    sha(f.source_sha256) && keys(f.identity, Object.fromEntries(hashes.map(key => [key, '']))) &&
    hashes.every(key => sha(f.identity[key])) && ids.every(id => identifier(f[id])) &&
    [f.source, f.contract].every(s => typeof s === 'string' && s.length > 0 && s.length <= 1048576) &&
    Array.isArray(f.tool_versions) && f.tool_versions.length <= 64 &&
    f.tool_versions.every(t => keys(t, { name: '', version: '' }) && short(t.name) && short(t.version)))
  const flags = ['write','read','reset','write_accepted','read_accepted','expected_full','observed_full',
    'expected_empty','observed_empty'] as const
  const shape = { cycle: 0, operation_index: 0, value: 0, expected_data: 0, observed_data: 0,
    ...Object.fromEntries(flags.map(k => [k, false])) }
  requireValid(Array.isArray(f.trace) && f.trace.length === 18 && f.trace.every((row, i) =>
    keys(row, shape) && row.cycle === i && row.operation_index === i &&
    flags.every(key => typeof row[key] === 'boolean') &&
    [row.value, row.expected_data, row.observed_data].every(b => bounded(b, 0, 255)) &&
    row.expected_data === row.observed_data && row.expected_full === row.observed_full &&
    row.expected_empty === row.observed_empty))
  return f
}

function envelope(catalog: Catalog, revision: number, state: Preferences | null): Saved {
  const { workspace_id, generation, catalog_sha256 } = catalog
  return { workspace_id, generation, catalog_sha256, revision, state }
}

function readSaved(raw: unknown, catalog: Catalog): Saved {
  const row = raw as Saved
  const shape = envelope(catalog, 0, null)
  requireValid(row && keys(row, row.stale === true ? { ...shape, stale: true } : shape) &&
    row.catalog_sha256 === shape.catalog_sha256 && row.workspace_id === shape.workspace_id &&
    row.generation === shape.generation && bounded(row.revision, 0, Number.MAX_SAFE_INTEGER) &&
    (!row.stale || row.state === null))
  return row
}

export async function loadWorkspace(runtime: Runtime, signal: AbortSignal) {
  const catalog = await catalogFor(runtime, signal)
  const saved = await investigationGet('/runtime/workbench', raw => readSaved(raw, catalog), signal)
  const [data, fifo] = await Promise.all([
    catalog.status ? openRecorded(catalog.status, signal, !saved.state && !saved.stale) : null,
    catalog.fifo ? investigationGet('/recorded/fifo/' + catalog.fifo.record_key + '/trace',
      value => parseTrace(value, catalog.fifo!), signal) : null,
  ])
  signal.throwIfAborted()
  const workspace: Workspace = { runtime, catalog, data, fifo }
  if (saved.state !== null && !validState(saved.state, workspace)) {
    return { workspace, saved: { ...saved, stale: true, state: null } }
  }
  return { workspace, saved }
}

// At most one PUT is outstanding. Cursor bursts replace only pending snapshots.
// A failed or ambiguous acknowledgement stops the writer until an authenticated reload.
export class PreferenceWriter {
  private pending?: Preferences
  private writing = false
  private stopped = false
  constructor(private workspace: Workspace, private signal: AbortSignal, private revision: number,
    private notify: (saved: boolean, state: Preferences) => void, private fail: (cause: unknown) => void) {}

  save(state: Preferences) {
    if (this.stopped || this.signal.aborted) return
    this.pending = state
    this.notify(false, state)
    if (!this.writing) void this.flush()
  }

  private async flush() {
    this.writing = true
    const { runtime, catalog } = this.workspace
    try {
      while (this.pending && !this.signal.aborted) {
        const state = this.pending
        this.pending = undefined
        requireValid(runtime.csrf_token && runtime.expires_at * 1000 > Date.now() && validState(state, this.workspace))
        const intent = envelope(catalog, this.revision, state)
        const result = await writeRuntime('workbench', intent, this.signal, runtime.csrf_token)
        this.signal.throwIfAborted()
        const ack = readSaved(result, catalog)
        requireValid(ack.revision === this.revision + 1 && canonical(state) === canonical(ack.state))
        this.revision = ack.revision
        if (!this.pending) this.notify(true, state)
      }
    } catch (error) {
      this.stopped = true
      this.pending = undefined
      if (!this.signal.aborted) this.fail(error)
    } finally { this.writing = false }
  }
}
