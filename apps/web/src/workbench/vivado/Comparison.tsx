import { useState } from 'react'
import type { ReactNode } from 'react'
import { Overlay } from '../Controls'
import { Facts } from '../views/shared'
import { label } from '../execution/model'
import { metrics } from './model'
import type { Finding,Functional,Path,Phase,Project,Report,Timing,Vendor } from './model'

type OpenFile = (file:string,line?:number) => void
type Row = [string,ReactNode,ReactNode]

function Table({title,rows}:{title:string;rows:Row[]}) {
  return <div className="iv-scroll" tabIndex={0} role="region" aria-label={title}>
    <table className="iv-table">
      <thead><tr><th scope="col">{title}</th><th scope="col">Original</th><th scope="col">Candidate</th></tr></thead>
      <tbody>{rows.map(([name,a,b]) => <tr key={name}>
        <th scope="row">{name}</th><td>{a ?? 'Unknown'}</td><td>{b ?? 'Unknown'}</td>
      </tr>)}</tbody>
    </table>
  </div>
}

export function Inputs({project:p}:{project:Project}) {
  const lines = p.diff.split('\n').filter(line => !line.startsWith('--- ') && !line.startsWith('+++ '))
  const original = lines.filter(line => line.startsWith('-')).map(line => line.slice(1)).join('\n')
  const candidate = lines.filter(line => line.startsWith('+')).map(line => line.slice(1)).join('\n')
  return <div className="fx-stack">
    <div className="vv-pair">
      <section><h3>Original · vf_reset.v</h3><pre tabIndex={0}>{original}</pre></section>
      <section><h3>Candidate · vf_reset.v</h3><pre tabIndex={0}>{candidate}</pre></section>
    </div>
    <details><summary>Unified diff</summary><pre tabIndex={0}>{p.diff}</pre></details>
    <Facts rows={[
      ['Functional top',p.functional_top],['Synthetic target',p.part],['Report alias',p.top],['Clock',p.clock+' · '+p.clock_period_ns+' ns'],['Synthetic header',p.tool],
      ['Original RTL',p.original_sha256],['Candidate RTL',p.candidate_sha256],
      ['XDC marker',p.xdc_sha256],['Requirements',p.requirements_sha256],['Checker',p.checker_sha256],['Diff',p.diff_sha256],
    ]}/>
  </div>
}

function Trace({f,title,open}:{f:Functional;title:string;open:OpenFile}) {
  const first = f.samples.find(s => f.first_mismatch === s.edge)
  return <section className="fx-stack">
    <div className="iv-row"><h3>{title} · {f.verdict === 'fail' ? 'Mismatch':'Pass within scope'}</h3>
      <code>{f.tool_version}</code></div>
    {first && <div className="vv-warning">
      <strong>First mismatch · Edge {first.edge}</strong>
      <p>Reset {first.rst}, data {first.d}. Expected Q = {first.expected}, observed Q = {first.q}.</p>
    </div>}
    <div className="iv-scroll" tabIndex={0} role="region" aria-label={title+' sampled waveform'}>
      <table className="iv-table vv-wave">
        <thead><tr><th scope="col">Edge</th>{f.samples.map(s => <th key={s.edge} scope="col">{s.edge}</th>)}</tr></thead>
        <tbody>{(['rst','d','expected','q'] as const).map(k => <tr key={k}>
          <th scope="row">{{rst:'Reset',d:'Data',expected:'Expected Q',q:'Actual Q'}[k]}</th>
          {f.samples.map(s => <td key={s.edge} className={k === 'q' && s.q !== s.expected ? 'iv-bad':''}>
            <span data-bit={s[k]}>{s[k]}</span></td>)}
        </tr>)}</tbody>
      </table>
    </div>
    <details><summary>Trace and source identities</summary>
      <Facts rows={[['RTL',f.rtl_sha256],['Testbench',f.testbench_sha256]]}/>
      <button className="iv-link" onClick={() => open(f.trace_file)}>{f.trace_file}</button>
    </details>
  </section>
}

export function FunctionalChecks({report:r,open}:{report:Report;open:OpenFile}) {
  return <>
    <div><h2>Verilator control</h2><p>Sampled outputs from the public reset fixture. Each column represents one rising edge.</p></div>
    <Trace title="Original" f={r.stages['F-O']} open={open}/>
    {r.stages['F-K'] ? <Trace title="Candidate" f={r.stages['F-K']} open={open}/> : <p>Candidate samples unavailable.</p>}
  </>
}

const signed = (x:number) => (x > 0 ? '+' : '') + x.toFixed(3)
function slack(value:number|undefined,max:number) {
  if (value === undefined) return
  const width = 50 * Math.abs(value) / max
  return <span className={'vv-slack '+(value < 0 ? 'iv-warn':'iv-ok')}>{signed(value)}
    <span aria-hidden="true"><i style={{left:(value < 0 ? 50-width : 50)+'%',width:width+'%'}}/></span>
  </span>
}

function pairRows(a:Vendor,b?:Vendor) {
  const rows:Row[] = [
    ['Failing setup',a.setup_failing,b?.setup_failing],['Failing hold',a.hold_failing,b?.hold_failing],
    ['Failing pulse',a.pulse_failing,b?.pulse_failing],
  ]
  const coverage = {
    missing_inputs:'Inputs missing delay',missing_outputs:'Outputs missing delay',timing18:'TIMING-18',
    unconstrained:'Unconstrained',cdc:'CDC',reset:'Reset',exceptions:'Exceptions',clock_interactions:'Clock interaction',
  }
  for (const key of Object.keys(coverage) as (keyof typeof coverage)[]) {
    rows.push([coverage[key],a.coverage[key],b?.coverage[key]])
  }
  for (const [i,entry] of a.coverage.endpoints.entries()) rows.push(['Endpoint '+(i+1),entry,b?.coverage.endpoints[i]])
  if (a.route) rows.push(['Routed nets',a.route.routed+' / '+a.route.routable,
    b?.route && b.route.routed+' / '+b.route.routable],['Route errors',a.route.errors,b?.route?.errors],
    ['DRC findings',a.route.drc,b?.route?.drc])
  return rows
}

function utilization(a:Vendor,b?:Vendor):Row[] {
  const resources = new Set([...a.utilization,...b?.utilization ?? []].map(u => u.resource))
  const used = (resource:string,v?:Vendor) => {
    const u = v?.utilization.find(x => x.resource === resource)
    return u && u.used+' / '+u.capacity+' ('+u.percent+'%)'
  }
  return Array.from(resources,name => [name,used(name,a),used(name,b)])
}

type Selection = {title:string;item:Finding|Path}
export function Comparison({report:r,phase,open}:{report:Report;phase:Phase;open:OpenFile}) {
  const [selected,select] = useState<Selection>()
  const title = phase === 'routed' ? 'Routed':'Synthesis'
  const [a,b] = phase === 'routed' ? [r.stages['R-O'],r.stages['R-K']] : [r.stages['S-O'],r.stages['S-K']]
  const c = r.comparison[phase]
  const item = selected?.item
  const keys = Object.keys(metrics) as Timing[]
  return <>
    <div><h2>{title} · Synthetic reports</h2>
      <p>{phase === 'synthesis' ? 'Estimated timing before placement.' : 'Timing after modeled routing.'} {c ?
        label(c.status)+' · Requirements '+(c.unchanged_requirements ? 'unchanged':'changed')+'.' :
        'Candidate results unavailable.'}</p></div>
    {c && <p>Changed public file · vf_reset.v (report alias {c.changed_sources.join(', ')}).</p>}
    {c?.blockers.map(x => <strong key={x} className="iv-warn">{label(x)}</strong>)}
    <Table title="Slack (ns)" rows={keys.map(k => {
      const max = Math.max(Math.abs(a.timing[k]),Math.abs(b?.timing[k] ?? 0)) || 1
      return [k.split('_')[0].toUpperCase()+' · '+metrics[k],slack(a.timing[k],max),slack(b?.timing[k],max)]
    })}/>
    <small>Each row shares a scale. The center marks zero slack.</small>
    <h3>Critical paths and findings</h3>
    <div className="vv-pair">{[a,b].map((v,i) => {
      const name = i ? 'Candidate' : 'Original'
      return v && <section key={name}><h3>{name}</h3>
        {[...v.paths,...v.findings].map((entry,index) =>
          <button key={index} className="iv-link" onClick={() => select({item:entry,title:name+' · '+title})}>
            {'code' in entry ? entry.code+' · '+entry.detail : label(entry.kind)+' · '+entry.startpoint+' → '+entry.endpoint+' · '+signed(entry.slack_ns)+' ns'}
          </button>)}
        {!v.findings.length && <p>No listed findings.</p>}
        <details><summary>{v.reports.length} report references</summary>
          {v.reports.map(file => <button key={file} className="iv-link" onClick={() => open(file)}>{file}</button>)}
          <p>Investigation SHA-256</p><code>{v.investigation_sha256}</code>
        </details>
      </section>
    })}</div>
    <Table title="Coverage" rows={pairRows(a,b)}/>
    <Table title="Utilization" rows={utilization(a,b)}/>
    {selected && item && <Overlay label={selected.title} mode="decision" dismiss={() => select(undefined)}>
      <div className="fx-stack vv-sheet">
        {'code' in item ? <><h3>{item.code}</h3><p>{item.detail}</p></> :
          <Facts rows={[['Check',label(item.kind)],['Startpoint',item.startpoint],['Endpoint',item.endpoint],
            ['Clock',item.clock],['Requirement',item.requirement_ns+' ns'],['Arrival',item.arrival_ns+' ns'],
            ['Slack',signed(item.slack_ns)+' ns']]}/>}
        <button onClick={() => {select(undefined);open(item.file,item.line)}}>{item.file} · Line {item.line}</button>
      </div>
    </Overlay>}
  </>
}
