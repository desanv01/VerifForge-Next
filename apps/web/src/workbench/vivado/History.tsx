import { Facts, Icon } from '../views/shared'
import type { Discovery } from './model'

// Public pins from vivado/readiness.py and the reviewed historical audit.
// This reference is intentionally independent of the current rehearsal project.
const pins = [
  ['exercise3_core.v',1546,'050a19942ce909f9b32a4e899e39f30408f9f7ac9df9cb0fe3c1f7748a98a76a'],
  ['exercise3_nexys_video_top.v',709,'b67dbc9ee84693b09e375c70dd014b50eacbf68a42a59717e1eb8d583730d81f'],
  ['nexys_video_exercise3.xdc',2282,'f446fcd9f2056f2c47872ba74f94d79f02e30d3c1abdf27599f1c0e125a4763e'],
] as const

const presence = (flag?:boolean) => flag === true ? 'Present' : flag === false ? 'Not detected':'Unverified'
export function History({discovery:d={}}:{discovery?:Discovery}) {
  const local = d.history === 'local_summary'
  const query = d.query === 'held_image'
    ? 'Held · A child process did not match the approved executable. Review the local receipt before any new request.'
    : d.query === 'verified' ? 'Verified on this host' : 'Not verified. Discovery requires separate Q1 approval.'
  return <article className="vv-sheet">
    <div className="iv-row"><h2>Exercise3 · Nexys Video</h2>
      <strong className="iv-badge iv-bad"><Icon name="warn"/> Historical audit only</strong></div>
    <dl className="vv-summary">
      <div><dt>Import</dt><dd>{local ? 'Review summary':'Audit identities'}</dd></div>
      <div><dt>Execute</dt><dd>Blocked</dd></div>
      <div><dt>Repair</dt><dd>Unevaluated</dd></div>
    </dl>
    <strong className={local ? 'iv-ok':''}>{local ?
      'Local review summary · 6 synthesis / 10 routed reports' : 'Historical summaries · Local bytes unverified'}</strong>
    <div className="vv-warning">
      <h3>Live Vivado unavailable</h3>
      <p>Current source approval and independent requirements are still needed for a new comparison.
        The public rehearsal uses a different circuit. It cannot qualify a repair for Exercise3.</p>
    </div>
    <Facts rows={[
      ['Device','Artix-7 · xc7a200tsbg484-1'],['Top','exercise3_nexys_video_top'],
      ['Clock','sys_clk_pin · 10.000 ns'],['Board revision','Unknown'],
      ['Custody',local ? 'Summary only · Raw files not rechecked':'Summary only'],
    ]}/>
    <h3>Readiness for a licensed study</h3>
    <Facts rows={[
      ['Source review','Approve the exact original and common constraints for the new study.'],
      ['Requirements','Obtain independent approval for function, pins, I/O delays, reset, crossings and test vectors.'],
      ['Launcher',presence(d.launcher)],['Executable',presence(d.executable)],['Device package',presence(d.package)],
      ['Device query',query],
      ['License','Entitlement for synthesis and routing remains unverified.'],
      ['Host and queue','Native controller, capacity, exclusive ownership and checker readiness remain unverified.'],
      ['Execution','Original (O1) and candidate (K1) need separate permission and confirmation at each launch.'],
    ]}/>
    <details><summary>Reviewed source identities · SHA-256</summary>
      {pins.map(([name,size,sha]) => <div key={name} className="vv-file">
        <div><strong>{name}</strong> · {size.toLocaleString()} B<br/><code>{sha}</code></div>
      </div>)}
    </details>
    <details><summary>Earlier timing and coverage</summary>
      <p>The 1 November route audit lists ten report identities. Reported internal slack was
        +7.074 ns setup and +0.216 ns hold. These values apply only to that historical run.</p>
      <p>Twelve inputs and six outputs lacked delays. The twenty TIMING-18 findings include LED 0 and LED 7 as well as the six timed outputs and twelve inputs.
        External timing and functional behavior remain unverified.</p>
    </details>
  </article>
}
