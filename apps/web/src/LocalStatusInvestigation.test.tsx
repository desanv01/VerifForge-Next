import { createHash, webcrypto } from 'node:crypto'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, it, vi } from 'vitest'
import type { Artifact, LocalStatusInvestigationDetail, Reference } from './engineeringInvestigationApi'
import { LocalStatusInvestigation } from './LocalStatusInvestigation'
import { RecordedWorkbench } from './RecordedWorkbench'
import * as runtime from './recordedRuntime'
import { parseLocalStatusProjection } from './investigationProjectionApi'
import { rememberTab, tabHeaders } from './recordedTab'
import type { Catalog, Saved } from './workbench/types'

// Synthetic admitted metadata and mock HTTP. The projection parser and UI run unchanged.
const hash = (digit: string) => digit.repeat(64)
const ref = (artifactId: string, attemptId: string | null, sha256 = hash('a')): Reference =>
  ({ artifactId, revisionId: 'revision', attemptId, sha256 })
const wire = (r: Reference) => ({
  artifact_id: r.artifactId, revision_id: r.revisionId, attempt_id: r.attemptId, sha256: r.sha256,
})
const status = 0x40000004, data = 0x40000008, probe = 0x55667788
function transfers(restored: boolean) {
  const rows = [
    [status - 4, 15, 1, 0], [status - 4, 0, 0, 1],
    [restored ? status : data, 15, probe, 0], [status, 0, 0, restored ? probe : 0],
    [data, 15, 2, 0], [data, 2, 256, 0], [data, 0, 0, 258],
    [data + 4, 15, 3, 0], [data + 4, 0, 0, 3],
  ]
  return rows.slice(0, restored ? 9 : 4).map(([address, write_strobes, write_data, read_data], index) =>
    ({ index, cycle: 93 + index, bus_sequence: 29 + index, address, write_strobes, write_data, read_data }))
}

const program = Uint8Array.from({ length: 40 }, (_, i) => i + 1)
const programHash = createHash('sha256').update(program).digest('hex')
const runs = ['bad', 'candidate', 'bad-replay', 'candidate-replay'].map((label, index) => {
  const restored = label.startsWith('candidate')
  const attempt = `attempt-${index}`
  const names = ['independent-checker-result', 'observation.json', 'firmware.elf', 'firmware.bin', 'registers.h']
  const artifacts = Object.fromEntries(names.map(name => [name, ref(name, attempt, hash(restored ? 'b' : 'c'))]))
  if (restored) artifacts['firmware.bin'] = ref('firmware.bin', attempt, programHash)
  artifacts['execution.json'] = ref('execution.json', attempt, hash(String(index)))
  return {
    label, externalRunId: attempt, producerExecutionStatus: 'completed',
    designVerdict: restored ? 'pass_within_scope' : 'design_mismatch',
    replayOfExecution: index < 2 ? null : ref('execution.json', `attempt-${index - 2}`, hash(String(index - 2))),
    identity: { source: hash(restored ? 'b' : 'c'), checker: hash('d'), contract: hash('e'), experiment: hash('f'), environment: hash('0') },
    artifacts,
  }
})
const correction = { beforeHeader: runs[0].artifacts['registers.h'], restoredHeader: runs[1].artifacts['registers.h'],
  diff: ref('candidate.diff', 'attempt-1') }
// Only the already admitted fields consumed by the projection and view are needed here.
const detail = {
  kind: 'local-status', schemaVersion: 'engineering.admission.v4', projectId: 'project', investigationId: 'status',
  id: 'v2', ordinal: 2, contentHash: hash('f'), origin: 'successor_local_native', operation: 'admission_only',
  newExecution: 'not_run', sourceGenerationAncestry: 'unresolved', physicalAuthority: 'unresolved', runs, correction,
} as LocalStatusInvestigationDetail
const projection = {
  schema_version: 'engineering.projection.v1', project_id: 'project', investigation_id: 'status', version_id: 'v2',
  content_hash: detail.contentHash, scope: 'recorded_import', execution_status: 'not_run', gaps: [],
  projections: [{ domain: 'firmware', schema_version: 'firmware.local-status-investigation.v1', data: {
    origin: detail.origin, operation: detail.operation, new_execution: detail.newExecution,
    source_generation_ancestry: 'unresolved', physical_authority: 'unresolved',
    correction: { before_header: wire(correction.beforeHeader), restored_header: wire(correction.restoredHeader), diff: wire(correction.diff) },
    cases: runs.map(run => {
      const restored = run.designVerdict === 'pass_within_scope'
      const requirement_id = 'FIRMWARE_STATUS_ADDRESS'
      return {
        label: run.label, external_run_id: run.externalRunId, producer_execution_status: 'completed', design_verdict: run.designVerdict,
        identity: Object.fromEntries(Object.entries(run.identity).map(([key, value]) => [`${key}_hash`, value])),
        artifacts: Object.fromEntries(Object.entries(run.artifacts).map(([name, r]) => [name, wire(r)])),
        replay_of_execution: run.replayOfExecution && wire(run.replayOfExecution), mmio: transfers(restored),
        first_conflict: restored ? null : { requirement_id, cycle: 95, bus_sequence: 31, mmio_sequence: 2,
          expected_address: status, observed_address: data, expected_probe: probe, observed_probe: 0 },
        failure_signature: restored ? null : { requirement_id, failure_class: 'firmware.status_offset', first_cycle: 95,
          expected: `{"address": ${status}, "probe": ${probe}}`, observed: `{"address": ${data}, "probe": 0}`, signature_hash: hash('c') },
      }
    }),
  } }],
}

const parent = { ...runs[1].artifacts['firmware.bin'], id: 'parent-row', size: program.length, roles: ['local_program'] }
const replay = { ...runs[3].artifacts['firmware.bin'], id: 'replay-row', size: program.length, roles: ['local_program'] }
const binary = 'Download firmware binary'
const version = '/api/investigations/status/versions/v2'
async function selectReplay(...artifacts: Artifact[]) {
  const request = vi.spyOn(globalThis, 'fetch').mockImplementation(async () => Response.json(projection))
  render(<QueryClientProvider client={new QueryClient()}>
    <LocalStatusInvestigation detail={detail} artifacts={[parent, ...artifacts]} />
  </QueryClientProvider>)
  const choice = await screen.findByRole('combobox', { name: 'Recorded STATUS case' })
  await userEvent.selectOptions(choice, 'candidate-replay')
  await userEvent.click(screen.getByText('Exact case evidence'))
  return { choice, request }
}
afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  history.replaceState(null, '', '/')
  sessionStorage.clear()
  document.head.querySelectorAll('meta[name^=veriforge-]').forEach(tag => tag.remove())
})

it('selects the restored replay’s own row even when the parent has the same program bytes', async () => {
  const { choice, request } = await selectReplay(replay)
  expect(request).toHaveBeenCalledWith(`${version}/projection`, expect.objectContaining({ method: 'GET' }))
  expect(screen.getByText(/Same program bytes as Restored STATUS header/)).toBeVisible()
  expect(screen.getByText('replay-row')).toBeVisible()
  const link = screen.getByRole('link', { name: binary })
  expect(link).toHaveAttribute('href', `${version}/artifacts/replay-row/download`)
  expect(link).toHaveAttribute('download', `${replay.sha256}.bin`)
  await userEvent.click(screen.getByText('Recorded MMIO transfers (9)'))
  const table = screen.getByRole('table', { name: 'Saved replay of restored header MMIO' })
  expect(within(table).getAllByRole('rowheader')).toHaveLength(9)
  await userEvent.click(screen.getByRole('button', { name: /View parent case/ }))
  expect(choice).toHaveValue('candidate')
  expect(choice).toHaveFocus()
  await userEvent.click(screen.getByText('Exact case evidence'))
  expect(screen.getByRole('link', { name: binary })).toHaveAttribute('href', `${version}/artifacts/parent-row/download`)
  expect(request).toHaveBeenCalledTimes(1)
})

it.each([
  { reason: 'missing row', rows: [] },
  { reason: 'duplicate reference', rows: [replay, { ...replay, id: 'duplicate' }] },
  { reason: 'reused parent ID', rows: [{ ...replay, id: parent.id }] },
  { reason: 'wrong attempt', rows: [{ ...replay, attemptId: 'unrelated' }] },
  { reason: 'wrong digest', rows: [{ ...replay, sha256: hash('0') }] },
])('withholds the replay download for a $reason', async ({ rows }) => {
  await selectReplay(...rows)
  expect(screen.getByText('firmware binary unavailable')).toBeVisible()
  expect(screen.queryByRole('link', { name: binary })).not.toBeInTheDocument()
})

it('drops the replay link on a wrong-version refresh and recovers the selection on retry', async () => {
  const { request } = await selectReplay(replay)
  expect(screen.getByRole('link', { name: binary })).toBeVisible()
  request.mockResolvedValueOnce(Response.json({ ...projection, version_id: 'v1' }))
  await userEvent.click(screen.getByRole('button', { name: 'Refresh recorded evidence' }))
  expect(await screen.findByRole('alert')).toHaveTextContent(/failed validation/)
  expect(screen.queryByText(binary)).not.toBeInTheDocument()
  await userEvent.click(screen.getByRole('button', { name: 'Retry recorded evidence' }))
  expect(await screen.findByRole('combobox')).toHaveValue('candidate-replay')
})

const statusCase = () => screen.findByRole('combobox', { name: 'Recorded STATUS case' })
const replayPath = version + '/artifacts/replay-row/download'
const viewsPath = '/api/runtime/workbench'
const proof = 'z'.repeat(43)

function programResponse(bytes = program) {
  return new Response(bytes, { headers: {
    'Content-Type': 'application/octet-stream', 'Content-Disposition': `attachment; filename="${programHash}.bin"`,
  } })
}

function dailyReader(legacy: runtime.CaseId | null = 'candidate-replay') {
  vi.stubGlobal('crypto', webcrypto)
  const identity = { profile: 'recorded', workspace: 'workspace', generation: 'first', release: 'reviewed' }
  for (const [name, content] of Object.entries(identity)) {
    const tag = document.createElement('meta')
    tag.name = 'veriforge-' + name
    tag.content = content
    document.head.appendChild(tag)
  }
  const shared = {
    projectRevision: ref('revision', null), sourceManifest: ref('manifest', null),
    report: ref('report', null), toolMetadata: ref('tools', null),
  }
  const artifacts = [...runs.flatMap(run => Object.values(run.artifacts)), ...Object.values(shared)]
    .map((item, i) => {
      if (item === runs[1].artifacts['firmware.bin']) return parent
      if (item === runs[3].artifacts['firmware.bin']) return replay
      return { ...item, id: 'row-' + i, size: 16, roles: ['local_evidence'] }
    })
  const baseline = {
    project_id: 'project', investigation_id: 'status', version_id: 'v2', version_sha256: hash('f'),
    artifact_count: artifacts.length, parent_id: parent.id, replay_id: replay.id,
  }
  const now = Math.floor(Date.now() / 1000)
  const state = {
    workspace_id: identity.workspace, generation: identity.generation, release_id: identity.release,
    display_name: 'Firmware studies', checked_at: now, expires_at: now + 300,
    paired: true, state: 'ready', csrf_token: 'csrf', evidence: baseline, empty: false,
  }
  const scope = { workspace_id: identity.workspace, generation: identity.generation, catalog_sha256: hash('e') }
  const catalog: Catalog = { ...scope, status: baseline, fifo: null }
  let saved: Saved = { ...scope, revision: 0, state: null }
  const open = vi.spyOn(runtime, 'openRecorded').mockImplementation(async (_, _signal, readLegacy) => ({
    project: 'Firmware STATUS', selection: readLegacy ? legacy : null, artifacts,
    detail: { ...detail, ...shared, revisionId: 'revision', totalBytes: artifacts.reduce((n, a) => n + a.size, 0) },
    projection: parseLocalStatusProjection(projection, detail),
  }))
  const request = vi.spyOn(globalThis, 'fetch').mockImplementation(async (url, init) => {
    if (url === '/api/runtime/status') return Response.json(state)
    if (url === '/api/health') return Response.json({ status: 'ok', investigation_api: '1', investigation_local_status_enabled: true })
    if (url === '/api/runtime/catalog') return Response.json(catalog)
    if (url === viewsPath && init?.method === 'GET') return Response.json(saved)
    if (url === viewsPath && init?.method === 'PUT') {
      const intent: Saved = JSON.parse(String(init.body))
      if (intent.revision !== saved.revision) return new Response(null, { status: 409 })
      saved = { ...intent, revision: intent.revision + 1 }
      return Response.json(saved)
    }
    if (url === replayPath) return programResponse()
    return new Response(null, { status: 403 })
  })
  return { request, state, open, scope, saved: () => saved }
}

it('pairs only on submit and restores the acknowledged workspace view ahead of the legacy case', async () => {
  const { request, state, open, scope, saved } = dailyReader()
  request.mockResolvedValueOnce(Response.json({ ...state, state: 'unpaired', paired: false, csrf_token: undefined, evidence: undefined }))
    .mockResolvedValueOnce(Response.json({ ...state, tab_proof: proof }))
  const first = render(<RecordedWorkbench />)
  const field = await screen.findByLabelText('Pairing code')
  await userEvent.type(field, '01234567')
  expect(request.mock.calls.map(([url]) => url)).toEqual(['/api/runtime/status'])
  expect(open).not.toHaveBeenCalled()
  await userEvent.keyboard('{Enter}')
  const choice = await statusCase()
  expect(open).toHaveBeenCalledWith(state.evidence, expect.anything(), true)
  expect(choice).toHaveValue('candidate-replay')
  expect(request).toHaveBeenCalledWith('/api/runtime/pair', expect.objectContaining({
    method: 'POST', body: '{"code":"01234567"}', redirect: 'error',
  }))
  expect(screen.queryByText('Bounded planner')).not.toBeInTheDocument()
  for (const url of ['/api/health', '/api/runtime/catalog', viewsPath]) {
    expect(request).toHaveBeenCalledWith(url, expect.objectContaining({
      method: 'GET', headers: expect.objectContaining({ 'X-VF-Tab': proof }),
    }))
  }
  expect(JSON.stringify(localStorage)).not.toContain(proof)
  expect(JSON.stringify(sessionStorage)).toContain(proof)
  await userEvent.selectOptions(choice, 'candidate')
  await screen.findByText('View saved')
  expect(request).toHaveBeenCalledWith(viewsPath, expect.objectContaining({
    method: 'PUT', headers: expect.objectContaining({ 'X-CSRF-Token': 'csrf', 'X-VF-Tab': proof }),
  }))
  expect(saved()).toMatchObject({ ...scope, revision: 1, state: {
    active: 'status', tabs: [{ kind: 'status', case_id: 'candidate', panel: 'overview' }],
  } })
  expect(JSON.stringify(saved()) + location.href).not.toContain(proof)
  first.unmount()
  history.replaceState(null, '', '/')
  render(<RecordedWorkbench />)
  expect(await statusCase()).toHaveValue('candidate')
  expect(open).toHaveBeenLastCalledWith(state.evidence, expect.anything(), false)
  expect(request).toHaveBeenCalledWith('/api/runtime/status', expect.objectContaining({
    headers: expect.objectContaining({ 'X-VF-Tab': proof }),
  }))
  document.querySelector<HTMLMetaElement>('meta[name=veriforge-generation]')!.content = 'another'
  expect(tabHeaders()).toEqual({})
  expect(request.mock.calls.some(([url]) => /campaign|download|selection/.test(String(url)))).toBe(false)
})

it('retires stale actions on reader loss, ignores a late poll and refuses a different generation', async () => {
  const { request, state } = dailyReader()
  rememberTab(proof)
  render(<RecordedWorkbench />)
  const download = await screen.findByRole('button', { name: binary })
  await userEvent.click(screen.getByRole('button', { name: 'Reader details' }))
  const refresh = screen.getByRole('button', { name: 'Refresh recorded evidence' })
  let answer!: (response: Response) => void
  request.mockImplementationOnce(() => new Promise(resolve => { answer = resolve }))
    .mockRejectedValueOnce(new TypeError('Reader disconnected'))
  act(() => { window.dispatchEvent(new Event('focus')) })
  expect(download.closest('[inert]')).not.toBeNull()
  expect(refresh).toBeDisabled()
  act(() => { window.dispatchEvent(new Event('offline')) })
  const reconnect = await screen.findByRole('button', { name: 'Reconnect' })
  expect(download).not.toBeInTheDocument()
  await userEvent.click(reconnect)
  expect(await statusCase()).toHaveValue('candidate-replay')
  await act(async () => answer(Response.json({ ...state, generation: 'expired' })))
  expect(await statusCase()).toHaveValue('candidate-replay')
  state.generation = 'new'
  act(() => { window.dispatchEvent(new Event('focus')) })
  await screen.findByText('Reader restarted')
  expect(screen.queryByRole('combobox')).not.toBeInTheDocument()
  expect(screen.queryByText(binary)).not.toBeInTheDocument()
})

it('requires an explicit choice on stale preferences and closes all actions on a partial replay download', async () => {
  const { state, request, open, saved } = dailyReader()
  rememberTab(proof)
  expect(runtime.savedCase({ selection: null, stale: true }, state.evidence)).toBe('unavailable')
  expect(runtime.savedCase({ selection: { ...state.evidence, version_id: 'v1', case_id: 'candidate' } }, state.evidence)).toBe('unavailable')
  saved().stale = true
  render(<RecordedWorkbench />)
  await screen.findByText('Saved selection unavailable')
  expect(open).toHaveBeenCalledWith(state.evidence, expect.anything(), false)
  expect(screen.queryByText(binary)).not.toBeInTheDocument()
  expect(saved().revision).toBe(0)
  await userEvent.click(screen.getByRole('button', { name: 'Open restored STATUS replay' }))
  await screen.findByText('View saved')
  request.mockResolvedValueOnce(programResponse(program.slice(0, 5)))
  const createURL = vi.fn(() => 'blob:unexpected')
  vi.stubGlobal('URL', class extends URL { static createObjectURL = createURL; static revokeObjectURL = vi.fn() })
  await userEvent.click(screen.getByRole('button', { name: binary }))
  expect(await screen.findByRole('alert')).toHaveTextContent(/could not be verified/i)
  expect(createURL).not.toHaveBeenCalled()
  expect(request.mock.calls.filter(([url]) => String(url).endsWith('/download')).map(([url]) => url)).toEqual([replayPath])
  expect(request).toHaveBeenCalledWith(replayPath, expect.objectContaining({ headers: { 'X-VF-Tab': proof } }))
  expect(screen.queryByText(binary)).not.toBeInTheDocument()
})

it('binds the byte cursor to the exact replay and retires the verified preview on withdrawal', async () => {
  const { state, request, saved } = dailyReader()
  rememberTab(proof)
  render(<RecordedWorkbench />)
  await userEvent.click(await screen.findByRole('button', { name: 'Exact case evidence' }))
  const byte = await screen.findByRole('button', { name: 'Offset 0x20, byte 0x21' })
  expect(screen.getByText(/Same bytes as the corrected parent/)).toBeVisible()
  await userEvent.click(byte)
  expect(byte).toHaveAttribute('aria-pressed', 'true')
  await waitFor(() => expect(saved().state?.tabs[0]).toMatchObject({
    case_id: 'candidate-replay', panel: 'evidence', row: replay.id, offset: 32,
  }))
  expect(request).toHaveBeenCalledWith(replayPath, expect.objectContaining({
    method: 'GET', headers: { 'X-VF-Tab': proof }, cache: 'no-store',
  }))
  state.state = 'withdrawn'
  act(() => { window.dispatchEvent(new Event('focus')) })
  await screen.findByText('Review required')
  expect(byte).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: 'Download binary' })).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: 'Search recorded evidence' })).not.toBeInTheDocument()
})

it.each([
  ['another workspace', 'clone', replay.id],
  ['the equal-byte parent row', 'workspace', parent.id],
])('refuses a replay deep link to %s without silently opening the legacy selection', async (_, workspace, row) => {
  const { scope, request, saved } = dailyReader()
  rememberTab(proof)
  const path = `#/w/${workspace}/${scope.catalog_sha256}/status/v2/${detail.contentHash}`
  history.replaceState(null, '', path + '/candidate-replay/transfer/2/cycle/0/evidence/row/' + row + '/0')
  render(<RecordedWorkbench />)
  await screen.findByText('Link unavailable')
  expect(saved().revision).toBe(0)
  expect(screen.queryByText(binary)).not.toBeInTheDocument()
  expect(request.mock.calls.some(([url]) => String(url).endsWith('/download'))).toBe(false)
})

it('restores keyboard focus to the search trigger on Escape', async () => {
  dailyReader(null)
  rememberTab(proof)
  const user = userEvent.setup()
  render(<RecordedWorkbench />)
  const trigger = await screen.findByRole('button', { name: 'Search recorded evidence' })
  await user.click(trigger)
  expect(screen.getByRole('combobox', { name: 'Search recorded evidence' })).toHaveFocus()
  await user.keyboard('{Escape}')
  await waitFor(() => expect(trigger).toHaveFocus())
})

it('keeps the scoped address search transient and returns to the same hit on Back', async () => {
  const { saved, request } = dailyReader(null)
  rememberTab(proof)
  const user = userEvent.setup()
  render(<RecordedWorkbench />)
  await screen.findByText('Available recordings')
  await user.keyboard('{Control>}k{/Control}')
  const dialog = within(await screen.findByRole('dialog', { name: 'Search' }))
  const field = dialog.getByRole('combobox', { name: 'Search recorded evidence' })
  expect(field).toHaveFocus()
  await user.keyboard('0x40000008')
  await user.click(dialog.getByRole('button', { name: 'Filters' }))
  await user.selectOptions(dialog.getByLabelText('Type'), 'transfer')
  await user.click(dialog.getByLabelText('Original'))
  await user.click(dialog.getByLabelText('Restored replay'))
  const results = within(dialog.getByRole('listbox'))
  expect(results.getAllByRole('option')).toHaveLength(4)
  expect(results.getByRole('option', { name: /Original .*STATUS write reached DATA/ })).toHaveAttribute('aria-selected', 'true')
  expect(results.getAllByRole('option', { name: /Restored replay .*DATA/ })).toHaveLength(3)
  await user.click(field)
  await user.keyboard('{ArrowDown}')
  expect(saved().revision).toBe(0)
  expect(location.hash).toMatch(/\/home$/)
  await user.keyboard('{Enter}')
  await screen.findByText('View saved')
  expect(await statusCase()).toHaveValue('candidate-replay')
  expect(screen.getByRole('button', { name: 'DATA write' })).toHaveFocus()
  expect(saved().state).toMatchObject({
    filter: { type: 'transfer', cases: ['bad', 'candidate-replay'] },
    tabs: [{ case_id: 'candidate-replay', transfer: 4, panel: 'transfers' }],
  })
  expect(JSON.stringify(saved()) + location.href).not.toContain('0x40000008')
  await user.click(screen.getByRole('button', { name: 'Back' }))
  expect(await screen.findByRole('combobox', { name: 'Search recorded evidence' })).toHaveValue('0x40000008')
  expect(screen.getByRole('option', { name: /Restored replay .*DATA write,/, selected: true })).toBeVisible()
  await user.keyboard('{Escape}')
  await user.click(screen.getByRole('button', { name: 'Forward' }))
  expect(await statusCase()).toHaveValue('candidate-replay')
  expect(screen.getByRole('button', { name: 'DATA write' })).toHaveAttribute('aria-pressed', 'true')
  expect(request.mock.calls.some(([url]) => String(url).endsWith('/download'))).toBe(false)
})

it('restores the acknowledged view if the page reloads during an uncommitted navigation', async () => {
  const { request, saved } = dailyReader()
  rememberTab(proof)
  const first = render(<RecordedWorkbench />)
  await userEvent.selectOptions(await statusCase(), 'candidate')
  await screen.findByText('View saved')
  expect(history.state.pendingView).toBeUndefined()
  const original = request.getMockImplementation()!
  request.mockImplementation((url, init) => init?.method === 'PUT'
    ? new Promise<Response>((_, reject) => init.signal?.addEventListener('abort', () => reject(new Error('closed'))))
    : original(url, init))
  await userEvent.selectOptions(await statusCase(), 'bad')
  expect(history.state.pendingView).toBe(location.hash)
  expect(saved().state!.tabs[0].case_id).toBe('candidate')
  first.unmount()
  render(<RecordedWorkbench />)
  expect(await statusCase()).toHaveValue('candidate')
  expect(history.state.pendingView).toBeUndefined()
})

it('leaves a newer saved view intact and reads it on reconnect after a conflicting write', async () => {
  const { saved, request } = dailyReader()
  rememberTab(proof)
  render(<RecordedWorkbench />)
  await userEvent.selectOptions(await statusCase(), 'candidate')
  await screen.findByText('View saved')
  // Another tab acknowledged a different view since this reader's last save.
  saved().revision++
  saved().state!.tabs[0].case_id = 'bad-replay'
  await userEvent.selectOptions(await statusCase(), 'bad')
  await screen.findByText('Save conflict')
  await userEvent.click(screen.getByRole('button', { name: 'Reconnect' }))
  expect(await statusCase()).toHaveValue('bad-replay')
  expect(request.mock.calls.filter(([, init]) => init?.method === 'PUT')).toHaveLength(2)
})
