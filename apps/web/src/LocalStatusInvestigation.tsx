import { useId, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { artifactHref, investigationGet, referenceKey, versionPath } from './engineeringInvestigationApi'
import type { Artifact, LocalStatusInvestigationDetail, Reference } from './engineeringInvestigationApi'
import { parseLocalStatusProjection } from './investigationProjectionApi'
import type { LocalStatusProjection } from './investigationProjectionApi'
import { ArtifactPreview } from './RecordedArtifactPreview'
import './localStatusInvestigation.css'

type Props = {
  detail: Readonly<LocalStatusInvestigationDetail>
  artifacts: readonly Readonly<Artifact>[]
}
type Run = LocalStatusProjection['runs'][number]
type EvidenceLink = readonly [label: string, reference: Reference]

export const caseLabels: Record<Run['label'], string> = {
  bad: 'Seeded STATUS offset',
  candidate: 'Restored STATUS header',
  'bad-replay': 'Saved replay of seeded offset',
  'candidate-replay': 'Saved replay of restored header',
}
const hex = (value: number) => `0x${value.toString(16).padStart(8, '0')}`
const lanes = (strobes: number) => `0b${strobes.toString(2).padStart(4, '0')}`

function resolveArtifact(artifacts: Props['artifacts'], ref: Reference) {
  const matches = artifacts.filter(row => referenceKey(row) === referenceKey(ref))
  if (matches.length !== 1 || matches[0].sha256 !== ref.sha256) return null
  const artifact = matches[0]
  return artifacts.some(row => row !== artifact && row.id === artifact.id) ? null : artifact
}

function EvidenceLinks({ detail, artifacts, links }: Props & { links: readonly EvidenceLink[] }) {
  return <ul className="ei-links">{links.map(([label, ref]) => {
    const artifact = resolveArtifact(artifacts, ref)
    return <li key={label}>{artifact
      ? <a className="ei-download" href={artifactHref(detail, artifact)} download={`${artifact.sha256}.bin`}>Download {label}</a>
      : <span className="muted">{label} unavailable</span>}</li>
  })}</ul>
}

function Intervention({ projection, detail, artifacts, onPreviewFailure }: Props & { projection: LocalStatusProjection; onPreviewFailure?: () => void }) {
  const { beforeHeader, restoredHeader, diff } = projection.correction
  const preview = resolveArtifact(artifacts, diff)
  const [seeded, restored] = projection.runs
  return <div className="ls-intervention">
    <h4>Recorded STATUS intervention</h4>
    <div className="ls-change" aria-label="Recorded STATUS write addresses" role="group">
      <div><span>Seeded header</span><del>{hex(seeded.mmio[2].address)}</del></div>
      <div><span>Restored header</span><ins>{hex(restored.mmio[2].address)}</ins></div>
    </div>
    <div className="ls-header-files">
      <EvidenceLinks detail={detail} artifacts={artifacts} links={[
        ['seeded header', beforeHeader], ['restored header', restoredHeader], ['recorded header diff', diff],
      ]} />
      {preview && <ArtifactPreview label="Preview recorded header diff" detail={detail} artifact={preview} onFailure={onPreviewFailure} />}
    </div>
  </div>
}

function Digest({ label, value }: { label: string; value: string }) {
  return <div><dt>{label}</dt><dd><code>{value}</code></dd></div>
}

function ByteLanes({ run }: { run: Run }) {
  const [prior, write, read] = run.mmio.slice(4, 7)
  if (!read || prior.address !== write.address || read.address !== write.address ||
      prior.writeStrobes !== 15 || write.writeStrobes !== 0b0010 || read.writeStrobes !== 0) return null
  const order = [3, 2, 1, 0]
  const byte = (value: number, lane: number) => ((value >>> (lane * 8)) & 255).toString(16).padStart(2, '0').toUpperCase()
  function word(label: string, value: number) {
    return <div>
      <span>{label}</span>
      {order.map(lane => <code key={lane} className={write.writeStrobes & (1 << lane) ? 'ls-active' : undefined}>
        {byte(value, lane)}
      </code>)}
    </div>
  }
  return <figure className="ls-lanes">
    <figcaption>Only lane 1 is enabled for the write in cycle {write.cycle}.</figcaption>
    <div><span>Byte lane</span>{order.map(lane => <span key={lane}>{lane}</span>)}</div>
    {word('Prior write', prior.writeData)}
    {word('Bus write data', write.writeData)}
    {word('Readback', read.readData)}
  </figure>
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
    <ByteLanes run={run} />
  </>
}

function MmioTransfers({ run }: { run: Run }) {
  return <details className="ls-transfers">
    <summary>Recorded MMIO transfers ({run.mmio.length})</summary>
    <div className="table-scroll" tabIndex={0} role="region" aria-label="Recorded MMIO transfer table">
      <table>
        <caption>{caseLabels[run.label]} MMIO</caption>
        <thead><tr><th scope="col">Index</th><th scope="col">Cycle</th><th scope="col">Bus sequence</th>
          <th scope="col">Address</th><th scope="col">Write strobes</th><th scope="col">Bus write data</th>
          <th scope="col">Bus read data</th><th scope="col">Direction</th></tr></thead>
        <tbody>{run.mmio.map(row => <tr key={row.index} className={
          row.index === run.firstConflict?.mmioIndex ? 'ls-conflict' :
          row.writeStrobes > 0 && row.writeStrobes < 15 ? 'ls-partial' : undefined
        }>
          <th scope="row">{row.index}</th><td>{row.cycle}</td><td>{row.busSequence}</td>
          <td>{hex(row.address)}</td><td>{lanes(row.writeStrobes)}</td>
          <td className={row.writeStrobes ? 'ls-data' : undefined}>{hex(row.writeData)}</td>
          <td className={row.writeStrobes ? undefined : 'ls-data'}>{hex(row.readData)}</td>
          <td>{row.writeStrobes === 0 ? 'Read' : row.writeStrobes === 15 ? 'Write' : 'Masked write'}</td>
        </tr>)}</tbody>
      </table>
    </div>
  </details>
}

function ProgramDigest({ sha256 }: { sha256: string }) {
  const [notice, setNotice] = useState('')
  const code = useRef<HTMLElement>(null)
  async function copy() {
    try {
      await navigator.clipboard.writeText(sha256)
      setNotice('SHA-256 copied.')
    } catch {
      const selection = window.getSelection()
      if (code.current && selection) {
        selection.selectAllChildren(code.current)
        setNotice('Digest selected. Use your device’s copy command.')
      } else setNotice('Copy unavailable. Select the digest manually.')
    }
  }
  return <div className="ls-digest">
    <div>Firmware SHA-256 <button type="button" onClick={() => void copy()}>Copy SHA-256</button></div>
    <code ref={code}>{sha256}</code>
    <span role="status">{notice}</span>
  </div>
}

function SelectedFirmware({ detail, artifacts, run, projection, selectParent }: Props & {
  run: Run
  projection: LocalStatusProjection
  selectParent: (parent: Run) => void
}) {
  const found = resolveArtifact(artifacts, run.artifacts['firmware.bin'])
  const binary = found?.attemptId === run.externalRunId ? found : null
  const parentRef = run.replayOfExecution
  const parent = parentRef && projection.runs.find(item => {
    const execution = item.artifacts['execution.json']
    return !item.replayOfExecution && referenceKey(execution) === referenceKey(parentRef) &&
      execution.sha256 === parentRef.sha256
  })
  const original = parent && resolveArtifact(artifacts, parent.artifacts['firmware.bin'])
  const equal = binary && parent && original && original.attemptId === parent.externalRunId &&
    binary.attemptId !== original.attemptId && binary.id !== original.id &&
    binary.sha256 === original.sha256 && binary.size === original.size
  const runLinks: EvidenceLink[] = [
    ['execution record', run.artifacts['execution.json']],
    ['independent checker result', run.artifacts['independent-checker-result']],
    ['observation', run.artifacts['observation.json']],
    ['firmware ELF', run.artifacts['firmware.elf']],
  ]
  if (parentRef) runLinks.push(['parent execution record', parentRef])
  const attempt = run.externalRunId
  return <section className="ls-program" aria-label="Selected firmware">
    <h4>{caseLabels[run.label]}</h4>
    <p className="ls-meta">Version {detail.ordinal}{binary && <> · <strong>{binary.size} bytes</strong></>} · Attempt{' '}
      <code title={attempt}>{attempt.length > 14 ? `${attempt.slice(0, 6)}…${attempt.slice(-6)}` : attempt}</code>
    </p>
    {parent && <>
      <p>{equal ? `Same program bytes as ${caseLabels[parent.label]}. This replay has its own attempt and artifact row.`
        : 'Parent program comparison unavailable.'}</p>
      <button className="ls-parent" type="button" onClick={() => selectParent(parent)}>
        View parent case · {caseLabels[parent.label]}
      </button>
    </>}
    <details>
      <summary>Exact case evidence</summary>
      {binary ? <>
        <dl>
          <Digest label="Attempt ID" value={run.externalRunId} />
          <Digest label="Artifact row ID" value={binary.id} />
        </dl>
        <ProgramDigest key={binary.id} sha256={binary.sha256} />
        <a className="ei-download button-link primary" href={artifactHref(detail, binary)} download={`${binary.sha256}.bin`}>
          Download firmware binary
        </a>
      </> : <p className="muted">firmware binary unavailable</p>}
      <EvidenceLinks detail={detail} artifacts={artifacts} links={runLinks} />
    </details>
  </section>
}

export function StatusEvidence({ projection, detail, artifacts, label, setLabel, uid, saving = false, onPreviewFailure }: Props & {
  projection: LocalStatusProjection
  label: Run['label']
  setLabel: (label: Run['label']) => void
  uid: string
  saving?: boolean
  onPreviewFailure?: () => void
}) {
  const run = projection.runs.find(item => item.label === label) ?? projection.runs[0]
  const choice = useRef<HTMLSelectElement>(null)
  return <>
    <div className="ls-case">
      <div>
        <label htmlFor={`${uid}-case`}>Recorded STATUS case</label>
        <select ref={choice} id={`${uid}-case`} value={run.label} aria-disabled={saving} onChange={event => {
          const selected = projection.runs.find(item => item.label === event.target.value)
          if (selected && !saving) setLabel(selected.label)
        }}>
          {projection.runs.map(item => <option key={item.label} value={item.label}>{caseLabels[item.label]}</option>)}
        </select>
      </div>
      <div className="status-strip" aria-live="polite" aria-atomic="true">
        <div className="status-cell"><span className="eyebrow">Producer execution</span>
          <strong>{run.producerExecutionStatus}</strong></div>
        <div className="status-cell"><span className="eyebrow">Independent checker verdict</span>
          <strong className={run.firstConflict ? 'ls-mismatch' : 'ls-pass'}>
            {run.designVerdict === 'design_mismatch' ? 'Design mismatch' : 'Pass within scope'}
          </strong></div>
      </div>
    </div>
    <div className="ls-review">
      <div className="ls-observation">
        <RunWitness run={run} />
        <MmioTransfers key={run.label} run={run} />
      </div>
      <div key={run.label}>
        <SelectedFirmware detail={detail} artifacts={artifacts} run={run} projection={projection}
          selectParent={parent => {
            setLabel(parent.label)
            choice.current?.focus()
          }} />
        <Identities detail={detail} projection={projection} run={run} />
      </div>
    </div>
    <Intervention projection={projection} detail={detail} artifacts={artifacts} onPreviewFailure={onPreviewFailure} />
  </>
}

function Identities({ detail, projection, run }: { detail: Props['detail']; projection: LocalStatusProjection; run: Run }) {
  return (
    <details>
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
  )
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
  return <section className="panel local-status" aria-labelledby={`${uid}-status-title`}>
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
