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

// Synthetic admitted metadata and mock HTTP. The projection parser and UI run unchanged.
const hash = (digit: string) => digit.repeat(64)
const ref = (artifactId: string, attemptId: string, sha256 = hash('a')): Reference =>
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

const runs = ['bad', 'candidate', 'bad-replay', 'candidate-replay'].map((label, index) => {
  const restored = label.startsWith('candidate')
  const attempt = `attempt-${index}`
  const names = ['independent-checker-result', 'observation.json', 'firmware.elf', 'firmware.bin', 'registers.h']
  const artifacts = Object.fromEntries(names.map(name => [name, ref(name, attempt, hash(restored ? 'b' : 'c'))]))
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

const parent = { ...runs[1].artifacts['firmware.bin'], id: 'parent-row', size: 16, roles: ['local_program'] }
const replay = { ...runs[3].artifacts['firmware.bin'], id: 'replay-row', size: 16, roles: ['local_program'] }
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

function dailyReader() {
  const identity = { profile: 'recorded', workspace: 'workspace', generation: 'first', release: 'reviewed' }
  for (const [name, content] of Object.entries(identity)) {
    const tag = document.createElement('meta')
    tag.name = 'veriforge-' + name
    tag.content = content
    document.head.appendChild(tag)
  }
  const baseline = {
    project_id: 'project', investigation_id: 'status', version_id: 'v2', version_sha256: hash('f'),
    artifact_count: 2, parent_id: parent.id, replay_id: replay.id,
  }
  const now = Math.floor(Date.now() / 1000)
  const state = {
    workspace_id: identity.workspace, generation: identity.generation, release_id: identity.release,
    display_name: 'Firmware studies', checked_at: now, expires_at: now + 300,
    paired: true, state: 'ready', csrf_token: 'csrf', evidence: baseline, empty: false,
  }
  let selection: runtime.CaseId | null = 'candidate-replay'
  const open = vi.spyOn(runtime, 'openRecorded').mockImplementation(async () => ({
    project: 'Firmware STATUS', selection, detail, artifacts: [parent, replay],
    projection: parseLocalStatusProjection(projection, detail),
  }))
  const request = vi.spyOn(globalThis, 'fetch').mockImplementation(async (url, init) => {
    if (url === '/api/runtime/status') return Response.json(state)
    if (url === '/api/health') return Response.json({ status: 'ok', investigation_api: '1', investigation_local_status_enabled: true })
    if (url === '/api/runtime/selection' && init?.method === 'PUT') {
      const saved = JSON.parse(String(init.body))
      selection = saved.case_id
      return Response.json({ selection: saved })
    }
    return new Response(null, { status: 403 })
  })
  return { request, state, open }
}

it('pairs only on submit and saves the selected case in the active workspace across a clean mount', async () => {
  const { request, state, open } = dailyReader()
  const proof = 'a'.repeat(43)
  request.mockResolvedValueOnce(Response.json({ ...state, state: 'unpaired', paired: false, csrf_token: undefined, evidence: undefined }))
    .mockResolvedValueOnce(Response.json({ ...state, tab_proof: proof }))
  const first = render(<RecordedWorkbench />)
  const field = await screen.findByLabelText('Pairing code')
  expect(open).not.toHaveBeenCalled()
  await userEvent.type(field, '01234567{enter}')
  const choice = await screen.findByRole('combobox')
  expect(choice).toHaveValue('candidate-replay')
  expect(request).toHaveBeenCalledWith('/api/runtime/pair', expect.objectContaining({
    method: 'POST', body: '{"code":"01234567"}', redirect: 'error',
  }))
  expect(screen.queryByText('Bounded planner')).not.toBeInTheDocument()
  expect(request).toHaveBeenCalledWith('/api/health', expect.objectContaining({
    headers: expect.objectContaining({ 'X-VF-Tab': proof }),
  }))
  expect(JSON.stringify(localStorage)).not.toContain(proof)
  expect(JSON.stringify(sessionStorage)).toContain(proof)
  await userEvent.selectOptions(choice, 'candidate')
  await screen.findByText('Selection saved in this workspace.')
  expect(request).toHaveBeenCalledWith('/api/runtime/selection', expect.objectContaining({
    method: 'PUT', headers: expect.objectContaining({ 'X-CSRF-Token': 'csrf', 'X-VF-Tab': proof }),
    body: JSON.stringify({ project_id: 'project', investigation_id: 'status', version_id: 'v2', case_id: 'candidate' }),
  }))
  first.unmount()
  render(<RecordedWorkbench />)
  expect(await screen.findByRole('combobox')).toHaveValue('candidate')
  expect(request).toHaveBeenCalledWith('/api/runtime/status', expect.objectContaining({
    headers: expect.objectContaining({ 'X-VF-Tab': proof }),
  }))
  document.querySelector<HTMLMetaElement>('meta[name=veriforge-generation]')!.content = 'another'
  expect(tabHeaders()).toEqual({})
  expect(request.mock.calls.some(([url]) => String(url).includes('campaign') || String(url).includes('download'))).toBe(false)
})

it('retires stale case links on connection loss, ignores a late poll and refuses a different reader generation', async () => {
  const { request, state } = dailyReader()
  render(<RecordedWorkbench />)
  await userEvent.click(await screen.findByText('Exact case evidence'))
  expect(screen.getByRole('link', { name: binary })).toHaveAttribute('href', `${version}/artifacts/replay-row/download`)
  let answer!: (response: Response) => void
  request.mockImplementationOnce(() => new Promise(resolve => { answer = resolve }))
  act(() => { window.dispatchEvent(new Event('focus')) })
  expect(screen.getByText(binary).closest('[inert]')).not.toBeNull()
  expect(screen.getByRole('button', { name: 'Refresh recorded evidence' })).toBeDisabled()
  act(() => { window.dispatchEvent(new Event('offline')) })
  expect(screen.queryByText(binary)).not.toBeInTheDocument()
  await userEvent.click(screen.getByRole('button', { name: 'Reconnect' }))
  expect(await screen.findByRole('combobox')).toHaveValue('candidate-replay')
  await act(async () => answer(Response.json({ ...state, generation: 'expired' })))
  expect(screen.getByRole('combobox')).toHaveValue('candidate-replay')
  state.generation = 'new'
  act(() => { window.dispatchEvent(new Event('focus')) })
  await screen.findByText('Reader restarted')
  expect(screen.queryByRole('combobox')).not.toBeInTheDocument()
})

it('requires an explicit choice on stale preferences and closes all links on a partial replay download', async () => {
  const { state, request, open } = dailyReader()
  rememberTab('b'.repeat(43))
  expect(runtime.savedCase({ selection: null, stale: true }, state.evidence)).toBe('unavailable')
  expect(runtime.savedCase({ selection: { ...state.evidence, version_id: 'v1', case_id: 'candidate' } }, state.evidence)).toBe('unavailable')
  open.mockResolvedValueOnce({
    project: 'Firmware STATUS', detail, artifacts: [parent, replay], selection: 'unavailable',
    projection: parseLocalStatusProjection(projection, detail),
  })
  render(<RecordedWorkbench />)
  await userEvent.click(await screen.findByText('Open restored STATUS replay'))
  await userEvent.click(await screen.findByText('Exact case evidence'))
  request.mockResolvedValueOnce(new Response(new Uint8Array(5), { headers: {
    'Content-Type': 'application/octet-stream', 'Content-Disposition': `attachment; filename="${replay.sha256}.bin"`,
  } }))
  await userEvent.click(screen.getByRole('link', { name: binary }))
  await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('Download incomplete'))
  expect(request.mock.calls.filter(([url]) => String(url).endsWith('/download')).map(([url]) => url))
    .toEqual([`${version}/artifacts/replay-row/download`])
  expect(request).toHaveBeenCalledWith(`${version}/artifacts/replay-row/download`, expect.objectContaining({
    headers: { 'X-VF-Tab': 'b'.repeat(43) },
  }))
  expect(screen.queryByText(binary)).not.toBeInTheDocument()
})
