import { design, label, short } from '../execution/model'
import { Icon } from '../icons'
import { eventLabel, when } from './model'
import type { Detail, RecoveryCase } from './model'

export type Selection = 'original'|'replacement'
export function attemptName(c:RecoveryCase,key:Selection) {
  return key === 'replacement' ? 'Replacement' : c.mode === 'control' ? 'Control' : 'Original'
}

export function Timeline({record:c,selected,choose}:{
  record:RecoveryCase; selected:Selection; choose:(s:Selection)=>void
}) {
  return <aside className="rc-rail">
    <h2>Attempt timeline</h2>
    <ol className="rc-attempts">
      {(['original','replacement'] as const).map(key => {
        const d = c[key]
        const original = key === 'original'
        if (c.mode === 'control' && !original) return null
        const letter = c.mode === 'control' ? 'C' : original ? 'A' : 'B'
        return <li key={key}>
          <button aria-pressed={selected === key} disabled={!d}
            onClick={() => choose(key)}>
            <span className="rc-letter">{letter}</span>
            <strong>{attemptName(c,key)}{d && <Icon name="right" size={15}/>}</strong>
            {d ? <>
              <code>{short(d.attempts[0].id)}</code>
              <span>{label(d.execution_status)}</span>
              <span className={design(d) && d.verdict === 'design_mismatch' ? 'iv-warn':''}>
                {design(d) ? label(d.verdict!) : 'No design verdict'}
              </span>
              {original && c.quarantine && <span>{c.quarantine.files.length} files quarantined</span>}
            </> : <span>{original ? 'Awaiting submission' : 'No attempt'}</span>}
          </button>
        </li>
      })}
    </ol>
    <h3>Decision history</h3>
    {!c.events.length && <p>No recorded decisions.</p>}
    <ol className="rc-log">
      {c.events.map(e => <li key={e.sequence}>
        <strong>{e.sequence} · {eventLabel(e.action)}</strong>
        <small>{e.actor} · {when(e.created_at)}</small>
        <small>Generation <code title={e.generation}>{short(e.generation)}</code></small>
      </li>)}
    </ol>
  </aside>
}

export function Activity({record:c,detail:d}:{record:RecoveryCase;detail:Detail}) {
  const age = d.heartbeat_at ? c.epoch_now-Date.parse(d.heartbeat_at)/1000 : null
  const wait = age == null ? null : Math.max(0,Math.floor(300-age)+1)
  return <div className="fx-stack">
    <div className="iv-row"><h2>Execution events</h2>
      <small>Last heartbeat · {d.heartbeat_at ? when(d.heartbeat_at) : 'None recorded'}</small></div>
    {c.state === 'interrupted' && <p className="iv-warn">
      {wait == null ? 'Stale interval unknown.' : wait ? wait+' s until the heartbeat is over 300 s old.' :
        'Heartbeat is over 300 s old.'} Reconciliation requires a separate console decision.
    </p>}
    <div className="iv-actions">
      <strong>{d.publication ? 'Publication committed' : d.publication === false ? 'No committed publication' : 'Publication unknown'}</strong>
      {d === c.original && c.unpublished_count != null && <span>{c.unpublished_count} unpublished files</span>}
    </div>
    {!d.events.length && <p>No events yet.</p>}
    <ol className="rc-events">
      {d.events.map(e => <li key={e.sequence}><code>{e.sequence}</code><strong>{eventLabel(e.kind)}</strong>
        <time dateTime={e.created_at}>{when(e.created_at)}</time></li>)}
    </ol>
  </div>
}
