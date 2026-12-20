import { cases, evidenceFiles, hex, intents, register, word } from './views/evidence'
import { initialTab } from './state'
import type { CaseId, Filter, Tab, Workspace } from './types'

export type Hit = {
  title: string
  group: string
  description: string
  detail: string
  result: Filter['result']
  type: Exclude<Filter['type'], 'all'>
  label: CaseId | null
  target: Tab
  fields: string[]
}

const numbers = (v: number) => [String(v), '0x' + v.toString(16)]

export function buildIndex({ data, fifo }: Workspace): Hit[] {
  if (!data) return []
  const hits: Hit[] = []
  const { detail, projection } = data
  const status = [data.project, detail.projectId, detail.investigationId, detail.id, detail.contentHash,
    'Firmware', 'STATUS', detail.origin, 'version:' + detail.ordinal]
  for (const run of projection.runs) {
    const label = run.label
    const result = label.startsWith('bad') ? 'mismatch' : 'pass'
    const group = cases[label]
    const fields = [label, 'case:' + label, group, run.externalRunId, run.designVerdict, run.producerExecutionStatus, ...status]
    const target = { ...initialTab('status'), case_id: label }
    hits.push({ title: 'Firmware STATUS · ' + group, type: 'case', group: 'Investigations', label, result, target, fields,
      description: 'Version ' + detail.ordinal + ' · ' + run.mmio.length + ' transfers',
      detail: result === 'pass' ? 'Pass within scope' : 'Mismatch' })
    for (const row of run.mmio) {
      const mismatch = row.index === run.firstConflict?.mmioIndex
      const title = intents[row.index] + (mismatch ? ' reached ' + register(row) : '')
      const description = 'Cycle ' + row.cycle + ' / Bus ' + row.busSequence + ' · MMIO ' + row.index
      hits.push({ title, type: 'transfer', group: group + (mismatch ? ' / Address mismatch' : ' / Recorded transfers'),
        label, result, description, detail: hex(word(row)), target: { ...target, panel: 'transfers', transfer: row.index },
        fields: ['cycle:' + row.cycle, 'bus:' + row.busSequence, 'mmio:' + row.index, 'ordinal:' + (row.index + 1),
          String(row.cycle), register(row), ...numbers(row.address), ...numbers(word(row)), ...fields] })
    }
  }
  for (const { name, caseId, artifact } of evidenceFiles(data)) {
    hits.push({ title: name, type: 'artifact', label: caseId,
      group: (caseId ? cases[caseId] : 'Investigation') + ' / Evidence',
      description: artifact.roles.join(' · '), detail: artifact.size.toLocaleString() + ' B',
      result: !caseId ? 'all' : caseId.startsWith('bad') ? 'mismatch' : 'pass',
      target: { ...initialTab('status'), case_id: caseId ?? 'candidate-replay', panel: 'evidence', row: artifact.id },
      fields: [artifact.id, artifact.artifactId, artifact.sha256, artifact.revisionId, artifact.attemptId ?? '',
        ...artifact.roles, caseId ?? '', caseId ? 'case:' + caseId : '', ...status] })
  }
  if (fifo) {
    const fields = ['FIFO','RTL','historical','recorded',fifo.project_id,fifo.record_key,fifo.campaign_id,
      fifo.experiment_id,fifo.experiment_record_id,fifo.contract_id,fifo.db_attempt_id,fifo.runner_attempt_id,
      fifo.execution_status,fifo.verdict,...Object.values(fifo.identity)]
    const target = initialTab('fifo')
    const base = { group: 'FIFO / Recorded', label: null, result: 'pass' as const, target, fields }
    hits.push({ ...base, type: 'case', title: 'FIFO boundary behavior', detail: 'Pass within scope', description: '18 cycles · Historical recording' })
    for (const row of fifo.trace) {
      const ops = [row.reset && 'Reset', row.write && 'Write', row.read && 'Read'].filter(Boolean)
      hits.push({ ...base, title: 'Cycle ' + row.cycle + ' · ' + (ops.join(' + ') || 'Idle'), type: 'cycle',
        description: 'Operation ' + row.operation_index + ' · Output ' + row.observed_data, detail: hex(row.observed_data,2),
        target: { ...target, cycle: row.cycle }, fields: ['cycle:' + row.cycle, String(row.cycle), ...numbers(row.value),
          ...numbers(row.observed_data), ...fields] })
    }
    hits.push({ ...base, title: 'stimulus.json', type: 'artifact', description: 'Original FIFO stimulus',
      detail: fifo.stimulus_bytes.toLocaleString() + ' B', fields: [fifo.stimulus_sha256, ...fields],
      target: { ...target, panel: 'overview' } })
    hits.push({ ...base, title: 'fifo.sv', type: 'artifact', description: 'Recorded RTL source',
      detail: 'Source', fields: [fifo.source_sha256, ...fields], target: { ...target, panel: 'source' } })
  }
  return hits
}

export function search(index: Hit[], query: string, filter: Filter) {
  const terms = query.trim().toLowerCase().split(/\s+/).filter(Boolean)
    .map(term => term.replace(/^0x0+([0-9a-f]+)$/, '0x$1'))
  const ranked = index.flatMap(hit => {
    if ((filter.source !== 'all' && filter.source !== hit.target.kind) ||
        (filter.cases.length && (!hit.label || !filter.cases.includes(hit.label))) ||
        (filter.type !== 'all' && filter.type !== hit.type) ||
        (filter.result !== 'all' && filter.result !== hit.result)) return []
    const fields = [hit.title, ...hit.fields, hit.group, hit.description, hit.detail].map(v => v.toLowerCase())
    let score = 0
    for (const term of terms) {
      if (fields.includes(term)) continue
      if (/^(?:\d+|0x[\da-f]+|case:.*|(?:bus|mmio|ordinal|cycle|version):\d+)$/.test(term)) return []
      if (fields.some(v => v.startsWith(term))) score++
      else if (fields.some(v => v.includes(term))) score += 2
      else return []
    }
    return [{ hit, score }]
  })
  return ranked.sort((a,b) => filter.sort === 'name'
    ? a.hit.title.localeCompare(b.hit.title, 'en', { numeric: true }) : a.score - b.score).map(row => row.hit)
}
