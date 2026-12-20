import { useState } from 'react'
import { useMedia } from '../Controls'
import { initialTab } from '../state'
import type { CaseId, ViewProps } from '../types'
import { cases, caseTab, evidenceFiles, family, fileTab, hex, intents, laneChange, program, register,
  short, statusPair, strobe, word } from './evidence'
import type { Run, Transfer } from './evidence'
import { Facts, Icon, Panels, Stepper, Verdict } from './shared'
import { currentFile, EvidenceActions, Explorer, FileInspector, Lineage } from './Explorer'
import { decode, Download, useBytes } from './bytes'
import { FifoFacts } from './Fifo'

type Props = { view: ViewProps }
type RunProps = Props & { run: Run }
const selectedRow = (view: ViewProps, i: number, run?: Run) => {
  const { tab, data, navigate } = view
  const { first, other, selected } = statusPair(data, tab)
  const target = run ?? (selected.mmio[i] ? selected : first.mmio[i] ? first : other)
  navigate({ ...tab, side: target === first ? 'left' : 'right', transfer: i }, true)
}

function PairPicker({ view }: Props) {
  const { tab, data, fifo, navigate } = view
  function choose(left: CaseId, right: CaseId | 'fifo') {
    const valid = data.projection.runs.some(run =>
      (run.label === left || run.label === right) && run.mmio[tab.transfer])
    navigate({ ...tab, case_id: left, right, side: 'left', transfer: valid ? tab.transfer : 2,
      panel: right === 'fifo' ? 'identity' : 'transfers', row: null, offset: 0 })
  }
  const pair = [<select key="first" aria-label="First case" value={tab.case_id}
    onChange={e => choose(e.target.value as CaseId, tab.right)}>
    {data.projection.runs.map(run => <option key={run.label} value={run.label} disabled={run.label === tab.right}>
      {cases[run.label]}</option>)}
  </select>, <select key="second" aria-label="Second case" value={tab.right}
    onChange={e => choose(tab.case_id, e.target.value as CaseId | 'fifo')}>
    {data.projection.runs.map(run => <option key={run.label} value={run.label} disabled={run.label === tab.case_id}>
      {cases[run.label]}</option>)}
    <option value="fifo" disabled={!fifo}>FIFO{!fifo && ' (unavailable)'}</option>
  </select>]
  if (tab.swapped) pair.reverse()
  return <div className="iv-pair">{pair[0]}<button className="iv-link" aria-label="Swap sides"
    onClick={() => navigate({ ...tab, swapped: !tab.swapped })}><Icon name="swap" /></button>{pair[1]}</div>
}

function CasePicker({ view }: Props) {
  const { tab, data, navigate } = view
  return <select aria-label="Recorded STATUS case" value={tab.case_id} onChange={e => {
    const next = data.projection.runs.find(r => r.label === e.target.value)!
    navigate(caseTab(tab, next, tab.panel))
  }}>{data.projection.runs.map(run => <option key={run.label} value={run.label}>{cases[run.label]}</option>)}</select>
}

function CaseAction({ view, run }: RunProps) {
  const { data, navigate, tab } = view
  if (run.firstConflict) return <button className="iv-primary" onClick={() => navigate({
    ...caseTab(tab, run), kind: 'compare', right: 'candidate-replay', transfer: run.firstConflict!.mmioIndex,
  })}><Icon name="swap" />Compare correction</button>
  return <Download view={view} file={program(data, run)} label="Download firmware binary" />
}
function finding(view: ViewProps) {
  const { tab, data } = view
  const { runs, selected } = statusPair(data, tab)
  const mismatch = runs.find(r => r.firstConflict)
  const row = selected.mmio[tab.transfer]
  const changed = tab.transfer === 5 && laneChange(selected)
  if (mismatch && (tab.kind === 'compare' || tab.transfer === 2 || tab.panel !== 'transfers')) {
    return ['STATUS written to DATA', 'The write reached DATA. The following STATUS read returned zero.']
  }
  if (changed && changed.changed.length === 1) return ['Only lane ' + changed.changed[0] + ' changed',
    'Write to ' + register(row) + ' · Cycle ' + row.cycle + ' · Bus ' + row.busSequence]
  if (tab.kind === 'compare') return ['Program comparison', 'Each case has its own attempt and evidence rows.']
  if (tab.panel === 'transfers' && row) return [intents[row.index], 'Cycle ' + row.cycle + ' · Bus ' + row.busSequence]
  return ['STATUS restored', 'The STATUS probe returned ' + hex(selected.mmio[3].readData) + '.']
}

export function FirmwareHeader({ view }: Props) {
  const { data, tab, navigate } = view
  const { selected, runs } = statusPair(data, tab)
  const compare = tab.kind === 'compare', mixed = compare && tab.right === 'fifo'
  const file = tab.panel === 'evidence' ? currentFile(view) : undefined
  const peer = family(data, selected)
  const sibling = file?.name === 'firmware.bin' && peer ? program(data, peer) : undefined
  const [title, subtitle] = finding(view)
  if (file) return <div className="iv-row iv-title iv-with-file">
    <div>
      <p className="iv-kicker">STATUS / {file.caseId ? cases[file.caseId] : 'Shared'} / Evidence</p>
      <div className="iv-headline"><h1><Icon name="file" />{file.name}</h1>
        <span>{file.artifact.size.toLocaleString()} bytes</span><span className="iv-badge iv-good">
          {file.caseId ? cases[file.caseId] : 'Shared'}</span></div>
      <p>{sibling && sibling.artifact.sha256 === file.artifact.sha256 && sibling.artifact.size === file.artifact.size
        ? 'Same bytes as the ' + cases[sibling.caseId!].toLowerCase() + '. The replay has its own attempt and artifact row.'
        : 'Version ' + data.detail.ordinal + ' · Row ' + short(file.artifact.id)}</p>
      <button className="iv-link" onClick={() => navigate(caseTab(tab, selected))}>← Return to transfers</button>
    </div>
    <div className="iv-actions"><EvidenceActions view={view} file={file} /></div>
  </div>
  const replay = selected.replayOfExecution ? selected : runs.find(r => r.replayOfExecution)
  const detailed = !compare && (tab.panel === 'overview' || tab.panel === 'transfers')
  return <>
    <div className={'iv-row iv-title' + (detailed ? ' iv-detailed' : '')}>
      <div>
        <p className="iv-kicker">{mixed ? 'Firmware / RTL' : 'Firmware / STATUS'} / {compare ? 'Compare' : cases[selected.label]} · Recorded v{data.detail.ordinal}</p>
        <div className="iv-headline"><h1>{mixed ? 'Recording provenance' : title}</h1>
          {!mixed && <Verdict mismatch={runs.some(r => r.firstConflict)} />}</div>
        <p>{mixed ? 'Different domains. Compare origins and evidence only.' : subtitle}</p>
      </div>
      {!mixed && <div className="iv-actions">
        <button onClick={() => navigate(fileTab(data, tab, program(data, selected)))}><Icon name="file" />{compare ? 'Evidence' : 'Exact case evidence'}</button>
        {compare ? <button className="iv-primary" onClick={() => navigate(caseTab(tab, replay ?? selected))}>
          <Icon name="arrow" />{replay ? 'Open replay' : 'Open case'}</button> :
          <CaseAction view={view} run={selected} />}
      </div>}
    </div>
    <Panels view={view} options={mixed ? [[tab.panel, 'Provenance']] : [['overview', 'Overview'], ['transfers', 'Transfers'],
      ['source', 'Source'], ['evidence', 'Evidence'], ['identity', 'Identity']]}>
      {compare ? <PairPicker view={view} /> : <CasePicker view={view} />}
    </Panels>
  </>
}

function HeaderDiff({ view }: Props) {
  const { data, navigate, tab } = view
  const files = evidenceFiles(data)
  const file = files.find(f => f.name === 'candidate.diff' && f.caseId === 'candidate')
  const bytes = useBytes(view, file)
  const lines = decode(bytes)?.split('\n')
  const old = lines?.find(line => line.startsWith('-#define STATUS_ADDR '))
  const changed = lines?.find(line => line.startsWith('+#define STATUS_ADDR '))
  const hunk = lines?.findIndex(line => line.startsWith('@@')) ?? -1
  const first = hunk >= 0 && lines?.[hunk].match(/@@ -(\d+)/)
  const line = lines && first && old ? Number(first[1]) + lines.indexOf(old) - hunk - 1 : null
  return <div className="iv-summary">
    <h2 className="iv-kicker">Verified header change</h2>
    {file && <button className="iv-card iv-diff" onClick={() => navigate(fileTab(data, tab, file))}>
      <span className="iv-row"><Icon name="code" /><code>registers.h</code><span>{line ? 'Line ' + line : 'Line unavailable'}</span></span>
      {old && changed ? <><code className="iv-bad">− {old.slice(1)}</code><code className="iv-good">+ {changed.slice(1)}</code></>
        : bytes ? 'Open recorded diff' : 'Checking the original diff…'}
    </button>}
  </div>
}

function Address({ run }: { run: Run }) {
  const write = run.mmio[2]
  return <div className="iv-summary">
    <h2 className="iv-kicker">Register address</h2>
    <div className="iv-card iv-address">
      <div className="iv-ok"><span className="iv-kicker">Expected</span>
        <code>{hex(run.firstConflict?.expectedAddress ?? run.mmio[3].address)}</code><b>STATUS</b></div>
      <Icon name="arrow" />
      <div className={run.firstConflict ? 'iv-warn' : 'iv-ok'}><span className="iv-kicker">Observed</span>
        <code>{hex(write.address)}</code><b>{register(write)}</b></div>
    </div>
  </div>
}

function LaneGrid({ run }: { run: Run }) {
  const lanes = laneChange(run)
  if (!lanes) return null
  return <div className="iv-summary">
    <h2 className="iv-kicker">DATA byte lanes</h2>
    <div className="iv-card iv-lanes">
      {Object.entries({ Lane: lanes.lanes, Before: lanes.before, Strobe: lanes.mask.split(''), After: lanes.after })
        .map(([label, values]) => <div key={label}><span>{label}</span>
          {values.map((n, i) => <code key={i} className={lanes.mask[i] === '1' ? 'iv-good' : ''}>{n}</code>)}</div>)}
    </div>
  </div>
}

function Readback({ run, index }: { run: Run; index: number }) {
  const probe = run.mmio[index]
  if (!probe) return null
  return <div className="iv-probe">
    <div className="iv-row">{cases[run.label]}<code className={run.firstConflict && index === 3 ? 'iv-warn' : 'iv-ok'}>{hex(probe.readData)}</code></div>
    <p>Cycle {probe.cycle} / Bus {probe.busSequence}</p>
  </div>
}

function TransferSummary({ view, run }: RunProps) {
  const row = run.mmio[view.tab.transfer]
  if (!row) return <p>No corresponding transfer.</p>
  const actual = register(row)
  return <div>
    <h3>{row.writeStrobes ? 'Write to ' : 'Read from '}{actual}</h3>
    <div className="iv-tags"><span className="iv-bad">Cycle {row.cycle}</span><span>Bus {row.busSequence}</span></div>
    <p>{row.writeStrobes ? 'Write data' : 'Read data'}</p>
    <code className="iv-value">{hex(word(row))}</code>
  </div>
}

function Compact({ view }: Props) {
  const narrow = useMedia('(max-width: 767px)')
  const { tab, data, navigate } = view
  if (!narrow) return null
  const { selected, runs, other } = statusPair(data, tab)
  const row = selected.mmio[tab.transfer]
  const probe = [1, 1, 3, 3, 6, 6, 6, 8, 8][tab.transfer]
  return <div className="iv-compact" data-vf-focus="selected" tabIndex={-1}>
    {other ? runs.map(run => <div className="iv-card" key={run.label}>
      <button className="iv-link" disabled={!run.mmio[tab.transfer]} aria-pressed={run === selected}
        onClick={() => selectedRow(view, tab.transfer, run)}>{cases[run.label]}</button>
      <TransferSummary view={view} run={run} />
    </div>) : row && <>
      <p>{row.writeStrobes ? 'Write' : 'Read'} {tab.transfer === 5 && 'to ' + register(row)} · Cycle {row.cycle} · Bus {row.busSequence}</p>
      {tab.transfer === 2 ? <Address run={selected} /> :
        tab.transfer === 5 ? <LaneGrid run={selected} /> : <TransferSummary view={view} run={selected} />}
    </>}
    {row && <><h3 className="iv-kicker">{register(selected.mmio[probe])} readback</h3>
      <Readback run={selected} index={probe} /></>}
    {!other && (selected.firstConflict ? <CaseAction view={view} run={selected} /> :
      <button className="iv-primary" onClick={() => navigate(fileTab(data, tab, program(data, selected)))}>Open exact evidence</button>)}
    <Stepper index={tab.transfer} total={Math.max(...runs.map(r => r.mmio.length))}
      select={i => selectedRow(view, i)} label="Transfer" />
  </div>
}

function Transaction({ row, mismatch }: { row: Transfer; mismatch: boolean }) {
  return <span className={mismatch ? 'iv-warn' : row.index === 2 || row.index === 3 ? 'iv-ok' : ''}>
    {row.index === 2 && register(row) + ' · '}{hex(word(row))}</span>
}

function Transfers({ view }: Props) {
  const { tab, data } = view
  const { selected, runs, other } = statusPair(data, tab)
  const [all, setAll] = useState(false)
  const count = Math.max(...runs.map(r => r.mmio.length))
  const visible = other && !all && tab.transfer < 6 ? Math.min(count, 6) : count
  const [showTable, setShowTable] = useState(false)
  return <>
    <Compact view={view} />
    <button className="iv-mobile iv-link" aria-expanded={showTable}
      onClick={() => setShowTable(v => !v)}>{showTable ? 'Hide full table' : 'Show full table'}</button>
    <div className={'iv-transfer-content' + (showTable ? ' iv-show' : '')}>
      <div className="iv-summaries">
        {tab.transfer === 5 && laneChange(selected) ? <LaneGrid run={selected} /> :
          <Address run={runs.find(r => r.firstConflict) ?? selected} />}
        {other && (!!runs[0].firstConflict === !!runs[1].firstConflict) ?
          <ProgramComparison view={view} /> : <HeaderDiff view={view} />}
      </div>
      <div className="iv-row iv-transfer-title"><h2>MMIO transfers</h2><span>{other ? 'Aligned by operation' : cases[selected.label]}</span></div>
      <div className="iv-scroll" tabIndex={0} role="region" aria-label="Recorded MMIO transfers">
        <table className="iv-table iv-mmio">
          <caption className="iv-sr">Recorded MMIO transfer table by intended operation. Select a value for bus index and evidence.</caption>
          <thead><tr><th scope="col">Operation</th>
            {other ? runs.flatMap(run => [<th key={run.label + '-cycle'} scope="col">Cycle</th>,
              <th key={run.label} scope="col">{cases[run.label]}</th>]) :
              ['Cycle', 'Bus', 'Address', 'Strobe', 'Data'].map(k => <th key={k} scope="col">{k}</th>)}
          </tr></thead>
          <tbody>{intents.slice(0, visible).map((intent, i) =>
            <tr key={i} className={i === tab.transfer ? 'iv-picked' : ''}>
              <th scope="row"><button className="iv-link" aria-pressed={i === tab.transfer}
                data-vf-focus={i === tab.transfer ? 'selected' : undefined} onClick={() => selectedRow(view, i)}>{intent}</button></th>
              {runs.map(run => {
                const row = run.mmio[i]
                if (!row) return <td key={run.label} colSpan={2} aria-label="No corresponding transfer">—</td>
                return <TransferCells key={run.label} run={run} view={view} row={row} />
              })}
            </tr>)}</tbody>
        </table>
      </div>
      <div className="iv-row iv-pages"><span>{visible} of {count} {other ? 'aligned rows' : 'transfers'}</span>
        {visible < count && <button className="iv-link" onClick={() => setAll(true)}>Show all transfers ↓</button>}
        <button className="iv-link iv-mobile" onClick={view.showInspector}>Inspect transfer</button>
      </div>
      {other && <IndependentTables view={view} />}
    </div>
  </>
}

function TransferCells({ run, row, view }: RunProps & { row: Transfer }) {
  const { tab } = view
  const mismatch = !!run.firstConflict && (row.index === 2 || row.index === 3)
  return <>
    <td>{row.cycle}</td>
    {tab.kind !== 'compare' && <><td>{row.busSequence}</td><td>{hex(row.address)}</td><td>{strobe(row)}</td></>}
    <td><button className="iv-link" aria-label={cases[run.label] + ' ' + intents[row.index] + ', cycle ' + row.cycle +
      ', bus ' + row.busSequence + ', ' + register(row) + ' ' + hex(word(row))}
      aria-pressed={tab.transfer === row.index && (tab.side === 'left' ? tab.case_id : tab.right) === run.label}
      onClick={() => selectedRow(view, row.index, run)}><Transaction row={row} mismatch={mismatch} /></button></td>
  </>
}

function IndependentTables({ view }: Props) {
  const { runs } = statusPair(view.data, view.tab)
  return <details>
    <summary>Independent bus details</summary>
    <div className="iv-columns">{runs.map(run =>
      <div key={run.label} className="iv-scroll" role="region" tabIndex={0} aria-label={cases[run.label] + ' bus records'}>
        <table className="iv-table">
          <caption>{cases[run.label]}</caption>
          <thead><tr>{['Intent', 'Cycle', 'Bus', 'Direction', 'Address', 'Strobe', 'Write data', 'Read data'].map(k =>
            <th key={k} scope="col">{k}</th>)}</tr></thead>
          <tbody>{run.mmio.map(r => <tr key={r.index} className={view.tab.transfer === r.index ? 'iv-picked' : ''}>
            <th scope="row"><button className="iv-link" onClick={() => selectedRow(view, r.index, run)}>{intents[r.index]}</button></th>
            <td>{r.cycle}</td><td>{r.busSequence}</td><td>{r.writeStrobes ? 'Write' : 'Read'}</td><td>{hex(r.address)}</td>
            <td>{strobe(r)}</td><td>{hex(r.writeData)}</td><td>{hex(r.readData)}</td>
          </tr>)}</tbody>
        </table>
      </div>)}</div>
  </details>
}

function ProgramComparison({ view }: Props) {
  const { runs } = statusPair(view.data, view.tab)
  const [a, b] = runs.map(r => program(view.data, r).artifact)
  const equal = a.size === b.size && a.sha256 === b.sha256
  return <div className="iv-summary">
    <h2 className="iv-kicker">Recorded programs</h2>
    <div className="iv-card iv-stack">
      <strong>{equal ? 'Same bytes, distinct records' : 'Different program bytes'}</strong>
      <span>{a.size} / {b.size} bytes</span>
      <span>Observations {runs[0].artifacts['observation.json'].sha256 === runs[1].artifacts['observation.json'].sha256 ? 'match' : 'differ'}</span>
    </div>
  </div>
}

const links = [
  ['Register contract', 'register-contract.json'], ['Independent checker', 'independent-checker-result'],
  ['Observation record', 'observation.json'], ['Header', 'registers.h'], ['RTL', 'native_registers.sv'],
  ['Disassembly', 'disassembly.txt'], ['Execution record', 'execution.json'], ['Tool metadata', 'Tool metadata'],
]
function Links({ view, run }: RunProps) {
  const files = evidenceFiles(view.data)
  return <div className="iv-links">
    {links.map(([label, name]) => {
      const file = files.find(f => f.name === name && (!f.caseId || f.caseId === run.label))
      return file && <button className="iv-link" key={name} onClick={() => view.navigate(fileTab(view.data, view.tab, file))}>
        <Icon name={name === 'independent-checker-result' ? 'check' : 'file'} />{label}<Icon name="next" /></button>
    })}
  </div>
}

function Source({ view, run }: RunProps) {
  const { data, tab, navigate } = view
  const files = evidenceFiles(data)
  const header = files.find(f => f.caseId === run.label && f.name === 'registers.h')
  const bytes = useBytes(view, header)
  const code = decode(bytes)?.split('\n')
  return <section className="iv-stack">
    <h2>{cases[run.label]}</h2>
    <h3>registers.h</h3>
    {code ? <pre tabIndex={0} aria-label={cases[run.label] + ' registers.h'}>{code.map((line, i) =>
      <span key={i} className={line.startsWith('#define STATUS_ADDR ') ? run.firstConflict ? 'iv-bad' : 'iv-good' : ''}>
        {i + 1}  {line}{'\n'}</span>)}</pre> : <p>{bytes ? 'Text preview unavailable.' : 'Verifying header…'}</p>}
    <p>Other files have no recorded line link for this transfer.</p>
    {files.filter(f => f.caseId === run.label && /\.(h|diff|c|S|sv|v|ld)$/.test(f.name))
      .map(file => <button className="iv-link" key={file.artifact.id} onClick={() => navigate(fileTab(data, tab, file))}>
        <Icon name="code" />{file.name}</button>)}
  </section>
}

function Identity({ view, run }: RunProps) {
  const { data } = view, { detail, projection } = data
  const file = program(data, run)
  return <section className="iv-stack">
    <h2>{cases[run.label]}</h2>
    <Verdict mismatch={!!run.firstConflict} />
    <Facts rows={[
      ['Recorded origin', projection.origin], ['New local execution', projection.newExecution],
      ['Producer execution', run.producerExecutionStatus], ['Independent verdict', run.designVerdict],
      ['Project', data.project], ['Project ID', detail.projectId], ['Investigation', detail.investigationId],
      ['Version', detail.id], ['Version SHA-256', detail.contentHash], ['Revision', detail.revisionId],
      ['Attempt', run.externalRunId], ['Program row', file.artifact.id], ['Program bytes', file.artifact.size],
      ['Program SHA-256', file.artifact.sha256], ['Source SHA-256', run.identity.source],
      ['Checker SHA-256', run.identity.checker], ['Contract SHA-256', run.identity.contract],
      ['Experiment SHA-256', run.identity.experiment], ['Environment SHA-256', run.identity.environment],
      ['Image manifest SHA-256', detail.imageManifestHash], ['Tools record SHA-256', detail.toolMetadata.sha256],
      ['Observation SHA-256', run.artifacts['observation.json'].sha256],
      ['Source generation ancestry', projection.sourceGenerationAncestry], ['Physical authority', projection.physicalAuthority],
    ]} />
    {run.firstConflict && <Facts rows={[['Failure class', run.firstConflict.failureClass],
      ['Requirement', run.firstConflict.requirement], ['Failure signature', run.firstConflict.signatureHash]]} />}
    <Links view={view} run={run} />
  </section>
}

function Overview({ view, run }: RunProps) {
  const { data, tab, navigate } = view
  const file = program(data, run)
  return <section className="iv-stack">
    <h2>{cases[run.label]}</h2>
    <Verdict mismatch={!!run.firstConflict} />
    <Address run={run} />
    <h3>STATUS readback</h3>
    <Readback run={run} index={3} />
    <button onClick={() => navigate(caseTab({ ...tab, transfer: 2 }, run))}>Inspect {run.mmio.length} MMIO transfers</button>
    <Facts rows={[['Origin', data.projection.origin], ['Producer execution', run.producerExecutionStatus],
      ['New local execution', data.projection.newExecution], ['Independent verdict', run.designVerdict],
      ['Attempt', run.externalRunId], ['Firmware row', file.artifact.id], ['SHA-256', file.artifact.sha256]]} />
    <button onClick={() => navigate(fileTab(data, tab, file))}>Inspect {file.artifact.size}-byte program</button>
    <Lineage view={view} run={run} />
  </section>
}

export function Mixed({ view }: Props) {
  const { fifo, tab, data } = view
  if (!fifo) return <p role="alert">The FIFO side is unavailable. Select another recording.</p>
  const run = statusPair(data, tab).first
  const sides = [<Identity key={run.label} view={view} run={run} />,
    <section key="fifo" className="iv-stack"><h2>FIFO · Historical recording</h2><FifoFacts fifo={fifo} /></section>]
  return <div className="iv-columns">{tab.swapped ? sides.reverse() : sides}</div>
}

export function FirmwareView({ view }: Props) {
  const { tab, data } = view
  const { runs, other } = statusPair(data, tab)
  if (tab.kind === 'compare' && tab.right === 'fifo') return <Mixed view={view} />
  if (tab.panel === 'transfers') return <Transfers view={view} />
  if (tab.panel === 'evidence' && !other) return <Explorer view={view} />
  return <>
    {tab.panel === 'overview' && !other && <Compact view={view} />}
    {tab.panel === 'source' && <HeaderDiff view={view} />}
    <div className="iv-columns">{runs.map(run => {
      switch (tab.panel) {
        case 'overview': return <Overview key={run.label} run={run} view={view} />
        case 'identity': return <Identity key={run.label} run={run} view={view} />
        case 'source': return <Source key={run.label} run={run} view={view} />
        case 'evidence': {
          const file = program(data, run)
          return <section className="iv-stack" key={run.label}>
            <h2>{cases[run.label]}</h2>
            <Facts rows={[['Attempt', run.externalRunId], ['Row', file.artifact.id], ['Bytes', file.artifact.size], ['Program SHA-256', file.artifact.sha256],
              ['Observation SHA-256', run.artifacts['observation.json'].sha256]]} />
            <button onClick={() => view.navigate(fileTab(data, tab, file))}>Inspect firmware.bin</button>
            <Download view={view} file={file} label={'Download ' + cases[run.label]} />
            <Links view={view} run={run} />
          </section>
        }
      }
    })}</div>
  </>
}

export function FirmwareInspector({ view }: Props) {
  const { data, tab, navigate } = view
  if (tab.panel === 'evidence' && tab.kind === 'status') return <FileInspector view={view} />
  const { selected, runs } = statusPair(data, tab)
  if (tab.kind === 'compare' && tab.right === 'fifo') return <>
    <section><h2>Comparison scope</h2><p>Cycle alignment and causal comparisons are unavailable across firmware and RTL.</p></section>
    <button onClick={() => navigate(caseTab(tab, selected))}>Open {cases[selected.label]}</button>
    <button onClick={() => navigate(initialTab('fifo'))}>Open FIFO</button>
  </>
  const row = selected.mmio[tab.transfer]
  const probe = [1, 1, 3, 3, 6, 6, 6, 8, 8][tab.transfer]
  return <>
    <section aria-live="polite">
      <h2 className="iv-kicker">Selected transfer / {cases[selected.label]}</h2>
      <TransferSummary view={view} run={selected} />
    </section>
    <section>
      <h3 className="iv-kicker">Readback at {intents[probe].split(' ')[0]}</h3>
      {runs.map(run => <Readback key={run.label} run={run} index={probe} />)}
    </section>
    <section>
      <h3 className="iv-kicker">Linked evidence</h3>
      <Links view={view} run={selected} />
    </section>
    {row && <section><h3>Bus observation</h3>
      <Facts rows={[['MMIO index', row.index], ['Cycle', row.cycle], ['Bus index', row.busSequence],
        ['Intended operation', intents[row.index]], ['Address', hex(row.address)], ['Strobe', strobe(row)],
        ['Write data', hex(row.writeData)], ['Read data', hex(row.readData)]]} />
      {tab.transfer === 5 && <LaneGrid run={selected} />}
    </section>}
    <button className="iv-link" onClick={() => navigate({ ...tab, panel: 'identity' })}>View record identity</button>
  </>
}
