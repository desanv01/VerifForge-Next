import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, it, vi } from 'vitest'
import type { Artifact, LocalStatusInvestigationDetail, Reference } from './engineeringInvestigationApi'
import { LocalStatusInvestigation } from './LocalStatusInvestigation'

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
afterEach(() => { cleanup(); vi.restoreAllMocks() })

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
