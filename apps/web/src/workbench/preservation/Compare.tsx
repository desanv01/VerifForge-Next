import { useState } from 'react'
import type { Check, State } from './api'
import { Copy } from './Source'

function difference(c: Check) {
  if (c.match) return 'Match'
  const absent = /^(missing|absent|none|not present)$/i
  if (absent.test(c.observed)) return 'Missing'
  if (absent.test(c.expected)) return 'Extra'
  if ([c.observed,c.expected].some(v => !v || /^(unknown|unverifiable|unavailable)$/i.test(v))) return 'Unverifiable'
  return 'Changed'
}

export function Inventory({state}: {state: State}) {
  const entries = Object.entries(state.evidence.summary ?? {})
  return <section>
    <h2>Verification details</h2>
    {entries.length ? <dl className="pv-summary">{entries.map(([key,value]) =>
      <div key={key}><dt>{key}</dt><dd>{/^[a-f0-9]{64}$/.test(value)
        ? <Copy value={value} label={key}/> : value || 'Unavailable'}</dd></div>)}</dl>
      : <p className="vf-muted">Waiting for the controller’s first evidence record.</p>}
  </section>
}

function Value({name,value}: {name: string; value: string}) {
  return <div><dt>{name}</dt><dd>{value ? <Copy label={name} value={value}/> : 'Unavailable'}</dd></div>
}

export function Compare({state}: {state: State}) {
  const checks = state.evidence.checks ?? []
  const tables = state.evidence.tables ?? []
  const [filter,setFilter] = useState('All')
  const [selected,select] = useState<number>()
  const rows = checks.map((item,i) => ({item,i})).filter(({item}) =>
    filter === 'All' || (filter === 'Differences' ? !item.match : filter === difference(item)))
  const entry = rows.find(row => row.i === selected)?.item
  return <div className="pv-stack">
    <div className="pv-row">
      <h2>Comparison</h2>
      <select aria-label="Filter checks" value={filter} onChange={e => {setFilter(e.target.value);select(undefined)}}>
        {['All','Differences','Changed','Missing','Extra','Unverifiable','Match'].map(v => <option key={v}>{v}</option>)}
      </select>
    </div>
    {checks.length ? <div className="pv-inspect">
      <div className="pv-grid" role="region" aria-label="Expected and observed values" tabIndex={0}>
        <table>
          <caption>{rows.length} of {checks.length} checks · Select a check for full values</caption>
          <thead><tr><th>Check</th><th>Expected</th><th>Observed</th><th>Difference</th></tr></thead>
          <tbody>
            {!rows.length && <tr><td colSpan={4}>No checks match this filter.</td></tr>}
            {rows.map(({item:c,i}) => <tr key={i} data-selected={i === selected}>
              <td><button aria-pressed={i === selected} onClick={() => select(i)}>{c.name}</button></td>
              <td>{c.expected || 'Unavailable'}</td><td>{c.observed || 'Unavailable'}</td>
              <td className={c.match ? 'pv-ok' : 'pv-danger'}>{difference(c)}</td>
            </tr>)}
          </tbody>
        </table>
      </div>
      <section className="pv-detail" aria-live="polite">
        <h3>{entry?.name || 'Check details'}</h3>
        {entry ? <>
          <p className={entry.match ? 'pv-ok':'pv-danger'}>{difference(entry)}</p>
          <dl><Value name="Expected" value={entry.expected}/><Value name="Observed" value={entry.observed}/></dl>
        </> : <p>Select a row to inspect its exact values.</p>}
      </section>
    </div> : <p>Comparison results are unavailable until the controller records its checks.</p>}
    {tables.length > 0 && <details>
      <summary>Table census · {tables.length} tables</summary>
      <div className="pv-grid" role="region" aria-label="Table census" tabIndex={0}>
        <table><thead><tr><th>Table</th><th>Rows</th><th>SHA-256</th></tr></thead>
          <tbody>{tables.map(t => <tr key={t.name}>
            <td>{t.name}</td><td>{t.rows}</td><td><Copy value={t.sha256} label={t.name + ' digest'}/></td>
          </tr>)}</tbody>
        </table>
      </div>
    </details>}
    <Inventory state={state}/>
  </div>
}
