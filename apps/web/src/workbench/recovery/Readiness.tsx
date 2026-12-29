import { Icon } from '../icons'
import { Facts } from '../views/shared'
import { label } from '../execution/model'
import { fresh, when } from './model'
import type { Readiness as Status } from './model'

const size = (n:number) => Number.isFinite(n) ?
  (n >= 2**30 ? (n/2**30).toFixed(2)+' GiB' : (n/2**20).toFixed(1)+' MiB') : 'Unknown'

function values(data:Record<string,unknown>) {
  return Object.entries(data ?? {}).map(([k,v]):[string,string] =>
    [label(k), typeof v === 'object' ? JSON.stringify(v) : String(v)])
}

export function Readiness({data:r}:{data:Status}) {
  const o = r.observed
  const services = [
    ['API',true],['PostgreSQL',true],['Broker',r.health.queue],['Worker',r.health.worker],
    ['Simulator',r.health.simulator],['Export',r.health.export],
  ] as const
  return <details className="rc-readiness">
    <summary>
      <span>Readiness</span>
      {services.map(([name,ready],i) => <span key={name} className={ready ? 'iv-ok' : r.compute ? 'iv-warn' : ''}>
        <Icon size={15} name={ready ? 'check' : r.compute ? 'alert':'lock'}/>
        {name} <span className="iv-sr">{ready ? 'Ready' : r.compute ? 'Unavailable' : 'Disabled'}</span>
      </span>)}
      <small>Checked {when(r.checked_at)}</small>
    </summary>
    <div className="fx-stack rc-observer">
      <div className="iv-row"><h2>Host observations</h2>
        <small>{o ? 'Observed '+when(o.checked_at) : 'No observer sample'}</small>
      </div>
      {o ? <>
        {(!fresh(r) || !o.ready) && <p className="iv-warn">
          {!fresh(r) && 'Stale sample. '}{o.reason || 'Check the observer before admitting work.'}
        </p>}
        <Facts rows={[
          ['Free storage',size(o.disk_free_bytes)],['Available memory',size(o.memory_available_bytes)],
          ['Broker queue',o.broker ? JSON.stringify(o.broker.queued) : null],
          ['Started jobs',o.broker ? JSON.stringify(o.broker.started) : null],
        ]}/>
        <div className="iv-scroll" role="region" aria-label="Service process tree" tabIndex={0}>
          <table className="iv-table"><caption>Host processes · PID ← parent PID</caption>
            <thead><tr>{['Service','Container','State','CPU','Memory','Process tree'].map(k => <th scope="col" key={k}>{k}</th>)}</tr></thead>
            <tbody>{Object.entries(o.roles).map(([name,role]) => <tr key={name}>
              <th scope="row">{name}</th><td>{role.id}</td><td>{role.status}</td>
              <td>{Number.isFinite(role.cpu_percent) ? role.cpu_percent+'%' : 'Unknown'}</td>
              <td>{size(role.memory_bytes ?? NaN)}</td>
              <td>{role.processes.length ? role.processes.map(p => <div key={p.pid}>{p.pid} ← {p.ppid} · {p.name}</div>) : 'No process reported'}</td>
            </tr>)}</tbody>
          </table>
        </div>
        <details><summary>Broker and job diagnostics</summary><pre tabIndex={0}>{JSON.stringify(o.broker,null,2)}</pre></details>
      </> : <p>Check the Windows console for host and process information. Live resource use is unknown.</p>}
      <details><summary>Capacity and limits</summary><Facts rows={values(r.capacity)}/></details>
      <details><summary>Tool and service versions</summary><Facts rows={values({...r.versions,...o?.versions})}/></details>
    </div>
  </details>
}
