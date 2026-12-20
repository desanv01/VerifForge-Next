import { useEffect, useRef } from 'react'
import type { KeyboardEvent } from 'react'
import type { FifoData, Sample, ViewProps } from '../types'
import { Facts, Icon, Panels, Verdict } from './shared'
import { Download } from './bytes'
import { short } from './evidence'

type Props = { view: ViewProps; fifo: FifoData }
const lanes = [
  ['Reset', 'reset', 'reset'], ['Read request', 'read', 'request'], ['Read accepted', 'read_accepted', 'accept'],
  ['Write request', 'write', 'request'], ['Write accepted', 'write_accepted', 'accept'],
  ['Full', 'observed_full', 'boundary'], ['Empty', 'observed_empty', 'boundary'],
] as const

export function FifoHeader({ view, fifo }: Props) {
  return <>
    <div className="iv-row iv-title">
      <div>
        <p className="iv-kicker">RTL / FIFO / Recorded</p>
        <div className="iv-headline"><h1>FIFO boundary behavior</h1><Verdict mismatch={false} /></div>
        <p>{fifo.trace.length} cycles / 8-bit data / Depth 4 / {fifo.contract_id} · Manifest <code>{short(fifo.record_key)}</code></p>
      </div>
      <div className="iv-actions">
        <button onClick={() => view.navigate({ ...view.tab, panel: 'source' })}><Icon name="code" />View source</button>
        <Download view={view} fifo={fifo} />
      </div>
    </div>
    <Panels view={view} options={[['transfers', 'Trace'], ['overview', 'Stimulus'], ['source', 'Source'],
      ['evidence', 'Evidence'], ['identity', 'Provenance']]}>
      <span>Recorded execution / {fifo.execution_status}</span>
    </Panels>
  </>
}

function describe(sample: Sample, previous?: Sample) {
  if (sample.reset) return ['Reset takes priority',
    sample.read_accepted || sample.write_accepted ? 'Check acceptance flags' : 'Neither request accepted']
  if (previous?.observed_full && sample.read && sample.write) return ['Read at full',
    'Read ' + sample.observed_data + ' · write ' + (sample.write_accepted ? 'accepted' : 'declined')]
  return [sample.read_accepted ? 'Read accepted' : sample.write_accepted ? 'Write accepted' : 'Sampled state',
    'Output ' + sample.observed_data + (sample.observed_empty ? ' · empty' : sample.observed_full ? ' · full' : '')]
}

function TraceChart({ view, fifo }: Props) {
  const rows = fifo.trace, n = rows.length, { cycle } = view.tab
  const cursor = rows.findIndex(s => s.cycle === cycle)
  const scroll = useRef<HTMLDivElement>(null)
  const select = (i: number) => view.navigate({ ...view.tab, cycle: rows[i].cycle }, true)
  useEffect(() => {
    const area = scroll.current
    const button = area?.querySelector<HTMLButtonElement>('[aria-pressed=true]')
    if (!area || !button) return
    const x = button.offsetLeft + button.offsetWidth / 2 + 148
    if (x < area.scrollLeft + 165 || x > area.scrollLeft + area.clientWidth - 20) {
      area.scrollLeft = x - (area.clientWidth + 148) / 2
    }
  }, [cursor])
  function step(e: KeyboardEvent) {
    if (e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return
    const positions: Record<string, number> = { Home: 0, End: n - 1,
      ArrowLeft: Math.max(0, cursor - 1), ArrowRight: Math.min(n - 1, cursor + 1) }
    if (positions[e.key] === undefined) return
    e.preventDefault()
    select(positions[e.key])
    scroll.current?.querySelectorAll('button')[positions[e.key]].focus({ preventScroll: true })
  }
  return <>
    <div className="iv-axis iv-kicker"><span>Signals</span><span>Cycle</span><span>{rows[0].cycle} – {rows.at(-1)?.cycle}</span></div>
    <div ref={scroll} className="iv-signal-scroll" role="group" aria-label="FIFO cycle cursor. Use left and right arrows, Home or End.">
      <div className="iv-plot">
        <div className="iv-scale" aria-hidden="true">
          <div />
          {lanes.map(([name,, color]) => <div key={name} className={'iv-' + color}><i />{name}</div>)}
          <div>Data out</div>
        </div>
        <div className="iv-graph">
          <svg viewBox={'0 0 ' + n * 24 + ' 273'} preserveAspectRatio="none" aria-hidden="true">
            {lanes.map(([name, key, color], j) => {
              const y = j * 39
              const path = rows.map((s, i) => (i ? 'V' : 'M0 ') + (y + (s[key] ? 10 : 29)) + 'H' + (i + 1) * 24).join('')
              return <g key={key} className={'iv-' + color}>
                <path d={path + 'V' + (y + 29) + 'H0Z'} fill="currentColor" fillOpacity=".075" />
                <path d={path} stroke="currentColor" strokeWidth="2" fill="none" vectorEffect="non-scaling-stroke" />
                <path d={'M0 ' + (y + 39) + 'H' + n * 24} stroke="var(--line)" vectorEffect="non-scaling-stroke" />
              </g>
            })}
          </svg>
          {rows.map((s, i) => <button key={s.cycle} aria-label={'Cycle ' + s.cycle + ', data out ' + s.observed_data}
            aria-pressed={i === cursor} data-vf-focus={i === cursor ? 'selected' : undefined} tabIndex={i === cursor ? 0 : -1}
            onClick={() => select(i)} onKeyDown={step}>
            <span>{s.cycle}</span><strong>{s.observed_data ?? '?'}</strong>
          </button>)}
        </div>
      </div>
    </div>
    <button className="iv-mobile iv-link" onClick={view.showInspector}>Inspect cycle {cycle} <Icon name="next" /></button>
    <div className="iv-row iv-moment-title"><h2>Selected moments</h2><span>3 of {n} cycles</span></div>
    <div className="iv-moments">{[8, 14, 17].map(id => {
      const i = rows.findIndex(s => s.cycle === id), s = rows[i]
      if (!s) return null
      const [event, value] = describe(s, rows[i - 1])
      return <button key={id} aria-pressed={cycle === id} onClick={() => select(i)}>
        <span className="iv-row">Cycle {String(id).padStart(2, '0')} <Icon name="next" /></span>
        <strong>{i === n - 1 && s.read_accepted ? 'Final read' : event}</strong>
        <span>{value}</span>
      </button>
    })}</div>
    <p className="iv-note">Samples are recorded once per cycle. The steps show no timing within a cycle.</p>
  </>
}

const flag = (value: boolean) => value === true ? '1' : value === false ? '0' : '?'

function SampleTable({ view, fifo }: Props) {
  return <div className="iv-scroll" tabIndex={0} role="region" aria-label="Recorded FIFO samples">
    <table className="iv-table">
      <caption>{fifo.trace.length} recorded samples · Requests and acceptance show read / write. Data and flags show expected / observed.</caption>
      <thead><tr>{['Cycle', 'Operation', 'Reset', 'Input', 'Requested', 'Accepted', 'Data out', 'Full', 'Empty'].map(label =>
        <th key={label} scope="col">{label}</th>)}</tr></thead>
      <tbody>{fifo.trace.map(s => <tr key={s.cycle} className={s.cycle === view.tab.cycle ? 'iv-picked' : ''}>
        <th scope="row"><button className="iv-link" aria-label={'Select cycle ' + s.cycle}
          aria-pressed={s.cycle === view.tab.cycle} onClick={() => view.navigate({ ...view.tab, cycle: s.cycle }, true)}>{s.cycle}</button></th>
        <td>{s.operation_index}</td><td>{flag(s.reset)}</td><td>{s.value ?? '?'}</td>
        <td>{flag(s.read)} / {flag(s.write)}</td><td>{flag(s.read_accepted)} / {flag(s.write_accepted)}</td>
        <td>{s.expected_data ?? '?'} / {s.observed_data ?? '?'}</td>
        <td>{flag(s.expected_full)} / {flag(s.observed_full)}</td><td>{flag(s.expected_empty)} / {flag(s.observed_empty)}</td>
      </tr>)}</tbody>
    </table>
  </div>
}

export function FifoFacts({ fifo }: { fifo: FifoData }) {
  return <Facts rows={[
    ['Project', fifo.project_id], ['Manifest SHA-256', fifo.record_key], ['Campaign', fifo.campaign_id],
    ['Recorded execution', fifo.execution_status], ['Independent verdict', fifo.verdict], ['Contract', fifo.contract_id],
    ['Attempt', fifo.db_attempt_id], ['Runner attempt', fifo.runner_attempt_id], ['Experiment', fifo.experiment_id],
    ['Experiment record', fifo.experiment_record_id], ['Source set SHA-256', fifo.identity.source_hash],
    ['fifo.sv file SHA-256', fifo.source_sha256], ['Checker SHA-256', fifo.identity.checker_hash],
    ['Contract SHA-256', fifo.identity.contract_hash], ['Experiment SHA-256', fifo.identity.experiment_hash],
    ['Environment SHA-256', fifo.identity.environment_hash], ['Result SHA-256 (canonical JSON)', fifo.result_sha256],
    ['Stimulus SHA-256 (original bytes)', fifo.stimulus_sha256], ['Stimulus bytes', fifo.stimulus_bytes],
    ['Tools', fifo.tool_versions.map(t => t.name + ' ' + t.version).join(' · ') || 'Unknown'],
  ]} />
}
export function FifoView({ view, fifo }: Props) {
  switch (view.tab.panel) {
    case 'transfers': return <><TraceChart view={view} fifo={fifo} /><SampleTable view={view} fifo={fifo} /></>
    case 'overview': return <><h2>Stimulus and checker observations</h2><SampleTable view={view} fifo={fifo} /></>
    case 'source': return <><h2>fifo.sv</h2><p>Recorded source · Exact line for the selected cycle unavailable</p>
      <pre tabIndex={0} data-vf-focus="selected" aria-label="Recorded FIFO source">{fifo.source}</pre><h2>FIFO contract</h2>
      <pre tabIndex={0} aria-label="Recorded FIFO contract">{fifo.contract}</pre></>
    case 'evidence': return <><h2>Recorded evidence</h2><p>Stimulus and sampled output are linked by operation index.</p>
      <button onClick={() => view.navigate({ ...view.tab, panel: 'source' })}>View RTL and contract</button>
      <SampleTable view={view} fifo={fifo} /><FifoFacts fifo={fifo} /></>
    case 'identity': return <><h2>Recorded provenance</h2>
      <p>This read-only recording preserves the original run and its independent verdict.</p><FifoFacts fifo={fifo} /></>
  }
}

function acceptance(request: boolean, accepted: boolean) {
  return accepted ? 'Accepted' : request ? 'Declined' : 'No request'
}
export function CycleInspector({ view, fifo }: Props) {
  const rows = fifo.trace
  const i = rows.findIndex(s => s.cycle === view.tab.cycle), s = rows[i]
  if (!s) return <p role="alert">Cycle unavailable.</p>
  const go = (i: number) => view.navigate({ ...view.tab, cycle: rows[i].cycle }, true)
  const equal = s.expected_data === s.observed_data && s.expected_full === s.observed_full && s.expected_empty === s.observed_empty
  return <>
    <section>
      <div className="iv-row">
        <h2 className="iv-kicker">Cycle inspector</h2>
        <span>
          <button className="iv-link" aria-label="Previous cycle" disabled={!i} onClick={() => go(i - 1)}><Icon name="prev" /></button>
          <button className="iv-link" aria-label="Next cycle" disabled={i === rows.length - 1} onClick={() => go(i + 1)}><Icon name="next" /></button>
        </span>
      </div>
      <h3 className="iv-large" aria-live="polite">Cycle {s.cycle}</h3>
      <p>{rows[i - 1]?.observed_full && 'The FIFO was full at entry. '}{describe(s, rows[i - 1]).join(' · ')}</p>
    </section>
    <section>
      <div className="iv-row">Read <span className={s.read_accepted ? 'iv-ok' : s.read ? 'iv-warn' : ''}>{acceptance(s.read, s.read_accepted)}</span></div>
      <div className="iv-row">Write {s.write && s.value}<span className={s.write_accepted ? 'iv-ok' : s.write ? 'iv-warn' : ''}>{acceptance(s.write, s.write_accepted)}</span></div>
      <div className="iv-row">Reset <strong>{s.reset ? 'High' : 'Low'}</strong></div>
    </section>
    <section>
      <h3 className="iv-kicker">Read data</h3>
      <div className="iv-output">
        <div>Expected<strong>{s.expected_data ?? '?'}</strong></div>
        <span>{s.expected_data === s.observed_data ? '=' : '≠'}</span>
        <div>Observed<strong className={equal ? 'iv-ok' : 'iv-warn'}>{s.observed_data ?? '?'}</strong></div>
      </div>
      <p className={equal ? 'iv-ok' : 'iv-warn'}><Icon name={equal ? 'check' : 'warn'} />{equal ? 'Matches the recorded checker' : 'Recorded difference'}</p>
      <p>Operation {s.operation_index} · Full {flag(s.observed_full)} · Empty {flag(s.observed_empty)}</p>
    </section>
    <button className="iv-link" onClick={() => view.navigate({ ...view.tab, panel: 'overview' })}>
      <Icon name="file" />stimulus.json · {fifo.stimulus_bytes.toLocaleString()} B</button>
  </>
}
