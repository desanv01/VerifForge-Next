import { referenceKey } from '../../engineeringInvestigationApi'
import type { Artifact, Reference } from '../../engineeringInvestigationApi'
import type { CaseId, RecordedData } from '../../recordedRuntime'
import type { Tab } from '../types'

export const cases: Record<CaseId, string> = {
  bad: 'Original',
  'bad-replay': 'Original replay',
  candidate: 'Corrected parent',
  'candidate-replay': 'Restored replay',
}

// This is the admitted STATUS program's sequence of intentions. In particular,
// index 2 still means STATUS when the observed transaction addressed DATA.
export const intents = [
  'CONTROL write', 'CONTROL read', 'STATUS write', 'STATUS read', 'DATA write',
  'DATA lane 1 write', 'DATA read', 'SCRATCH write', 'SCRATCH read',
]
export type Run = RecordedData['projection']['runs'][number]
export type Transfer = Run['mmio'][number]
export type EvidenceFile = { name: string; caseId: CaseId | null; artifact: Artifact }

export function evidenceFiles({ detail, artifacts }: RecordedData): EvidenceFile[] {
  const rows = new Map(artifacts.map(row => [referenceKey(row), row]))
  function resolve(name: string, ref: Reference, caseId: CaseId | null): EvidenceFile {
    const artifact = rows.get(referenceKey(ref))
    if (!artifact || artifact.sha256 !== ref.sha256) throw new Error('Evidence association unavailable.')
    return { name, caseId, artifact }
  }
  return [
    ...detail.runs.flatMap(run => Object.entries(run.artifacts).map(([name, ref]) => resolve(name, ref, run.label))),
    resolve('Local report', detail.report, null),
    resolve('Project revision', detail.projectRevision, null),
    resolve('Source manifest', detail.sourceManifest, null),
    resolve('Tool metadata', detail.toolMetadata, null),
  ]
}

export const hex = (v: number, width = 8) => '0x' + v.toString(16).toUpperCase().padStart(width, '0')
export const short = (id: string) => id.length > 18 ? id.slice(0, 8) + '…' + id.slice(-6) : id
export const strobe = (row: Transfer) => row.writeStrobes.toString(2).padStart(4, '0')
export const word = (row: Transfer) => row.writeStrobes ? row.writeData : row.readData
export function register(row: Transfer) {
  return ['CONTROL', 'STATUS', 'DATA', 'SCRATCH'][(row.address - 0x40000000) / 4] ?? 'Unknown'
}
export function laneChange(run: Run) {
  const [before, write, after] = run.mmio.slice(4, 7)
  if (!after || before.address !== write.address || after.address !== write.address ||
      before.writeStrobes !== 15 || write.writeStrobes !== 2 || after.writeStrobes !== 0) return
  const lanes = [3, 2, 1, 0]
  const split = (value: number) => lanes.map(n => hex(value >>> (8 * n) & 255, 2).slice(2))
  const a = split(before.writeData), b = split(after.readData)
  return { lanes, before: a, after: b, bus: split(write.writeData), mask: strobe(write),
    changed: lanes.filter((_, i) => a[i] !== b[i]) }
}
export function statusPair(data: RecordedData, tab: Tab) {
  const first = data.projection.runs.find(r => r.label === tab.case_id)!
  const other = tab.kind === 'compare' ? data.projection.runs.find(r => r.label === tab.right) : undefined
  const selected = other && tab.side === 'right' ? other : first
  const runs = other ? tab.swapped ? [other, first] : [first, other] : [first]
  return { first, other, selected, runs }
}
export function family(data: RecordedData, run: Run) {
  const parent = run.replayOfExecution
  const matches = (ref: Reference, p: Run) => referenceKey(ref) === referenceKey(p.artifacts['execution.json']) &&
    ref.sha256 === p.artifacts['execution.json'].sha256
  return parent ? data.projection.runs.find(r => matches(parent, r))
    : data.projection.runs.find(r => r.replayOfExecution && matches(r.replayOfExecution, run))
}
export function caseTab(tab: Tab, run: Run, panel: Tab['panel'] = 'transfers'): Tab {
  return { ...tab, kind: 'status', case_id: run.label, panel, transfer: run.mmio[tab.transfer] ? tab.transfer : 2,
    row: null, offset: 0, right: 'candidate', side: 'left', swapped: false }
}
export function fileTab(data: RecordedData, tab: Tab, file: EvidenceFile): Tab {
  const run = data.projection.runs.find(r => r.label === (file.caseId ?? statusPair(data, tab).selected.label))!
  return { ...caseTab(tab, run, 'evidence'), row: file.artifact.id }
}
export function program(data: RecordedData, run: Run) {
  return evidenceFiles(data).find(f => f.name === 'firmware.bin' && f.caseId === run.label)!
}
