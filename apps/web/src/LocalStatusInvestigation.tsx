import { useId, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { artifactHref, investigationGet, referenceKey, versionPath } from './engineeringInvestigationApi'
import type { Artifact, LocalStatusInvestigationDetail, Reference } from './engineeringInvestigationApi'
import { parseLocalStatusProjection } from './investigationProjectionApi'
import type { LocalStatusProjection } from './investigationProjectionApi'

type Props = {
  detail: Readonly<LocalStatusInvestigationDetail>
  artifacts: readonly Readonly<Artifact>[]
}
type Run = LocalStatusProjection['runs'][number]
type EvidenceLink = readonly [label: string, reference: Reference]

const caseLabels: Record<Run['label'], string> = {
  bad: 'Seeded STATUS offset',
  candidate: 'Restored STATUS header',
  'bad-replay': 'Saved replay of seeded offset',
  'candidate-replay': 'Saved replay of restored header',
}
const hex = (value: number) => `0x${value.toString(16).padStart(8, '0')}`
const lanes = (strobes: number) => `0b${strobes.toString(2).padStart(4, '0')}`

function EvidenceLinks({ detail, artifacts, links }: Props & { links: readonly EvidenceLink[] }) {
  return <ul className="ei-links">{links.map(([label, ref]) => {
    const matches = artifacts.filter(row => referenceKey(row) === referenceKey(ref))
    const artifact = matches.length === 1 && matches[0].sha256 === ref.sha256 ? matches[0] : null
    return <li key={label}>{artifact
      ? <a className="ei-download" href={artifactHref(detail, artifact)} download={`${artifact.sha256}.bin`}>Download {label}</a>
      : <span className="muted">{label} unavailable</span>}</li>
  })}</ul>
}

function Digest({ label, value }: { label: string; value: string }) {
  return <div><dt>{label}</dt><dd><code>{value}</code></dd></div>
}

function RunWitness({ run }: { run: Run }) {
  const conflict = run.firstConflict
  if (conflict) {
    return <>
      <h4>First STATUS conflict</h4>
      <p>Cycle {conflict.cycle}, bus sequence {conflict.busSequence}, MMIO index {conflict.mmioIndex}.</p>
      <dl className="ei-grid">
        <Digest label="Expected STATUS address" value={hex(conflict.expectedAddress)} />
        <Digest label="Observed write address" value={hex(conflict.observedAddress)} />
        <Digest label="Expected probe value" value={hex(conflict.expectedProbe)} />
        <Digest label="Observed probe value" value={hex(conflict.observedProbe)} />
      </dl>
    </>
  }
  const statusWrite = run.mmio[2], statusRead = run.mmio[3], laneWrite = run.mmio[5]
  return <>
    <h4>Restored STATUS transfers</h4>
    <p>{run.mmio.length} recorded MMIO transfers. STATUS write at {hex(statusWrite.address)} in cycle {statusWrite.cycle}, bus sequence {statusWrite.busSequence}. The probe read {hex(statusRead.readData)}.</p>
    <p>Byte-strobe write at {hex(laneWrite.address)} in cycle {laneWrite.cycle}, bus sequence {laneWrite.busSequence}, with strobe {lanes(laneWrite.writeStrobes)}.</p>
  </>
}

function MmioTransfers({ run }: { run: Run }) {
  return <details>
    <summary>Recorded MMIO transfers ({run.mmio.length})</summary>
    <div className="table-scroll" tabIndex={0} role="region" aria-label="Recorded MMIO transfer table">
      <table>
        <caption>{caseLabels[run.label]} MMIO</caption>
        <thead><tr><th scope="col">Index</th><th scope="col">Cycle</th><th scope="col">Bus sequence</th>
          <th scope="col">Address</th><th scope="col">Write strobes</th><th scope="col">Bus write data</th>
          <th scope="col">Bus read data</th></tr></thead>
        <tbody>{run.mmio.map(row => <tr key={row.index}>
          <th scope="row">{row.index}</th><td>{row.cycle}</td><td>{row.busSequence}</td>
          <td>{hex(row.address)}</td><td>{lanes(row.writeStrobes)}</td>
          <td>{hex(row.writeData)}</td><td>{hex(row.readData)}</td>
        </tr>)}</tbody>
      </table>
    </div>
  </details>
}

function StatusEvidence({ projection, detail, artifacts, label, setLabel, uid }: Props & {
  projection: LocalStatusProjection
  label: Run['label']
  setLabel: (label: Run['label']) => void
  uid: string
}) {
  const run = projection.runs.find(item => item.label === label) ?? projection.runs[0]
  const runLinks: EvidenceLink[] = [
    ['execution record', run.artifacts['execution.json']],
    ['independent checker result', run.artifacts['independent-checker-result']],
    ['observation', run.artifacts['observation.json']],
    ['firmware ELF', run.artifacts['firmware.elf']],
    ['firmware binary', run.artifacts['firmware.bin']],
  ]
  if (run.replayOfExecution) runLinks.push(['parent execution record', run.replayOfExecution])
  return <>
    <div className="ei-record">
      <h4>Recorded STATUS intervention</h4>
      <p>The seeded header pointed STATUS at {hex(projection.runs[0].mmio[2].address)}. The restored header uses {hex(projection.runs[1].mmio[2].address)}. Each saved replay is linked to its own original execution.</p>
      <EvidenceLinks detail={detail} artifacts={artifacts} links={[
        ['seeded header', projection.correction.beforeHeader],
        ['restored header', projection.correction.restoredHeader],
        ['recorded header diff', projection.correction.diff],
      ]} />
    </div>
    <label htmlFor={`${uid}-case`}>Recorded STATUS case</label>
    <select id={`${uid}-case`} value={run.label} onChange={event => {
      const selected = projection.runs.find(item => item.label === event.target.value)
      if (selected) setLabel(selected.label)
    }}>
      {projection.runs.map(item => <option key={item.label} value={item.label}>{caseLabels[item.label]}</option>)}
    </select>
    <div className="status-strip">
      <div className="status-cell"><span className="eyebrow">Producer execution</span>
        <strong>{run.producerExecutionStatus}</strong></div>
      <div className="status-cell"><span className="eyebrow">Independent checker verdict</span>
        <strong>{run.designVerdict === 'design_mismatch' ? 'Design mismatch' : 'Pass within scope'}</strong></div>
    </div>
    <RunWitness run={run} />
    <MmioTransfers key={run.label} run={run} />
    <details key={`identities-${run.label}`}>
      <summary>Evidence identity and ancestry</summary>
      <dl className="ei-grid">
        <Digest label="Recorded run ID" value={run.externalRunId} />
        <Digest label="Source SHA-256" value={run.identity.source} />
        <Digest label="Checker SHA-256" value={run.identity.checker} />
        <Digest label="Contract SHA-256" value={run.identity.contract} />
        <Digest label="Experiment SHA-256" value={run.identity.experiment} />
        <Digest label="Environment SHA-256" value={run.identity.environment} />
        <Digest label="Admitted version SHA-256" value={detail.contentHash} />
        {run.firstConflict && <Digest label="Failure signature SHA-256" value={run.firstConflict.signatureHash} />}
        {run.replayOfExecution && <Digest label="Saved replay parent execution SHA-256" value={run.replayOfExecution.sha256} />}
        <div><dt>Source-generation ancestry</dt><dd>{projection.sourceGenerationAncestry}</dd></div>
        <div><dt>Physical authority</dt><dd>{projection.physicalAuthority}</dd></div>
      </dl>
    </details>
    <details key={`downloads-${run.label}`}>
      <summary>Exact case evidence</summary>
      <EvidenceLinks detail={detail} artifacts={artifacts} links={runLinks} />
    </details>
  </>
}

function LocalStatusVersion({ detail, artifacts }: Props) {
  const uid = useId()
  const [label, setLabel] = useState<Run['label']>('bad')
  const query = useQuery({
    queryKey: ['local-status-projection', detail.projectId, detail.investigationId, detail.id, detail.contentHash, uid],
    queryFn: ({ signal }) => investigationGet(`${versionPath(detail.investigationId, detail.id)}/projection`,
      raw => parseLocalStatusProjection(raw, detail), signal),
    retry: false,
    gcTime: 0,
    staleTime: 0,
    refetchOnMount: 'always',
  })
  const reading = query.fetchStatus !== 'idle' || query.isPending
  return <section className="panel" aria-labelledby={`${uid}-status-title`}>
    <div className="ei-heading">
      <h3 id={`${uid}-status-title`}>Firmware STATUS evidence</h3>
      <button type="button" disabled={reading} onClick={() => void query.refetch()}>
        {query.isError ? 'Retry recorded evidence' : 'Refresh recorded evidence'}
      </button>
    </div>
    <p className="muted">Workbench operation: Admission only. New execution: Not run.</p>
    {reading ? <p role="status">{query.fetchStatus === 'paused' ? 'Waiting to read recorded STATUS evidence…' : 'Validating recorded STATUS evidence…'}</p>
      : query.isError ? <p role="alert" className="notice">Recorded STATUS evidence is unavailable or failed validation.</p>
      : query.isSuccess && query.isFetchedAfterMount
        ? <StatusEvidence projection={query.data} detail={detail} artifacts={artifacts} label={label} setLabel={setLabel} uid={uid} />
        : null}
  </section>
}

export function LocalStatusInvestigation(props: Props) {
  const { projectId, investigationId, id, contentHash } = props.detail
  return <LocalStatusVersion key={JSON.stringify([projectId, investigationId, id, contentHash])} {...props} />
}
