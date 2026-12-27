import { useLayoutEffect, useRef, useState } from 'react'
import { Facts } from '../views/shared'
import { Icon } from '../icons'
import type { Client } from '../execution/api'
import { FileFacts, PreviewBytes, PreviewText, Save } from './Evidence'
import { codes, file, header, hex, names, programFiles, sourceHash } from './model'
import type { Case, Job, Preview, Profile, Slot, Study } from './model'
import type { Trace } from './projection'

export function Tools({study}:{study:Study}) {
  return <Facts rows={study.tools.map(t => [t.name,t.version])}/>
}
export function Capacity({value}:{value:Profile['capacity']}) {
  return <p>Memory at launch · {value.available_mib.toLocaleString()} MiB available · {value.required_mib.toLocaleString()} MiB required
    {value.reason && ' · '+value.reason}</p>
}
export function Pins({study}:{study:Study}) {
  return <details className="fx-disclose"><summary>Source and checker identities · SHA-256</summary>
    <Facts rows={[...Object.entries(study.sources),['Checker',study.checker_sha256],['Register contract',study.contract_sha256],
      ['Validator',study.validator_sha256],['Cycle monitor',study.monitor_sha256]]}/></details>
}
type Context = {api:Client;job:Job;slot:Slot}
type Location = {path:string;line?:number}
export function Source({study,context,location}:{study:Study;context?:Context;location:Location}) {
  const [other,set] = useState<string>()
  const path = other ?? location.path
  const line = path === location.path ? location.line:undefined
  const ref = useRef<HTMLPreElement>(null)
  useLayoutEffect(() => {
    const pre = ref.current, mark = pre?.querySelector('mark')
    if (pre) pre.scrollTop = mark ? mark.offsetTop-pre.clientHeight/2:0
  },[path,line])
  const active = context && header(context.slot.case)
  const artifact = context && file(context.job,context.slot.case+'/'+(path === active ? 'registers.h' :
    path === header('bad') ? 'original-bad-registers.h':path))
  return <section className="fx-stack" aria-label="Source inspector">
    <div className="iv-row"><label className="fx-field">Source file
      <select value={path} onChange={e => set(e.target.value)}>
        {Object.keys(study.texts).map(k => <option key={k} value={k}>{k}{k === active && ' · active'}</option>)}
      </select></label>
      {line && <strong className="iv-warn">Line {line}</strong>}
    </div>
    <pre tabIndex={0} aria-label={path} className="fw-source" ref={ref}>{study.texts[path].split('\n').map((s,i) => {
      const Tag = i+1 === line ? 'mark':'span'
      return <Tag key={i}><i aria-hidden="true">{i+1}</i>{s}{'\n'}</Tag>
    })}</pre>
    <details className="fx-disclose"><summary>Verified source · {path}</summary>
      <Facts rows={[[context ? 'Source SHA-256':'Input SHA-256',sourceHash(study,path)]]}/>
      {artifact && context && <Save key={artifact.id} {...context} item={artifact}>{'Download '+artifact.path}</Save>}
    </details>
  </section>
}
function Boot({study,data}:{study:Study;data?:Trace}) {
  const p = study.platform
  const finish = data?.transfers.find(t => t.address === p.completion_mailbox && t.write_strobes)
  return <section className="fx-stack" aria-label="Boot and address map">
    <div><h2>Boot and address map</h2><p>One hart · RV32I / ILP32 · Little endian · 64 KiB RAM · Native valid/ready bus</p></div>
    <ol className="fw-boot">{[
      ['Reset','Cycles 0–4 held low',data ? 'Released at '+data.timing.release_cycle:'Release at cycle 5'],
      ['Fetch',hex(p.reset_vector),data ? 'Cycle '+data.timing.first_fetch_cycle:'ELF entry in RAM'],
      ['Startup','SP ← 0x8000fef0',data ? 'First retirement at '+data.timing.first_retirement_cycle:'Clear BSS'],
      ['fw_test','Native MMIO',data ? data.mmio.length+' operations':'Independent probe'],
      ['Mailbox',hex(p.completion_mailbox),finish ? 'Cycle '+finish.cycle+' · wrote '+finish.write_data:'1 pass · 2 failure'],
    ].map(([name,a,b]) => <li key={name}><strong>{name}</strong><code>{a}</code><small>{b}</small><Icon name="right"/></li>)}</ol>
    <div className="fw-map">{study.registers.map(r => <div key={r.address}><strong>{r.logical_name.toUpperCase()}</strong>
      <code>{hex(r.address)}</code><small>{r.header_macro} · {r.rtl_signal}</small></div>)}</div>
    <p>Each register holds a 32-bit word. Reads and writes have no side effects. All words reset to zero.
      Each write strobe enables one byte. The RAM image comes from the checked ELF.</p>
    <details className="fx-disclose"><summary>Core configuration and memory limits</summary>
      <Facts rows={[['PicoRV32',p.core_revision],['Extensions','M, C, IRQ, PCPI and counters disabled'],['Initial state','All integer registers zero'],
        ['RAM',hex(p.ram_start)+'–'+hex(p.ram_end_exclusive-1)],['Linker upper bound','0x8000e000'],
        ['MMIO',hex(p.mmio_start)+'–'+hex(p.mmio_end_exclusive-1)],['Stop','Retired mailbox store, trap or execution limit'],
        ['Compiler flags',study.flags.join(' ')]]}/></details>
  </section>
}
export function Plan({profile}:{profile:Profile}) {
  const study = profile.profile
  return <>
    <div className="fw-callout"><strong>Does the STATUS write reach the intended register?</strong>
      <p>The original header points STATUS at DATA. An assembly probe reads the reviewed STATUS address independently of the header.</p></div>
    <div className="fx-config">
      <div><strong>A · Reproduction</strong><p>Control and original · 420 s</p></div>
      <div><strong>B · Separate approval</strong><p>Correction and four replays · 960 s</p></div>
      <div><strong>Planned evidence</strong><p>ELF, binary, disassembly and bus timing</p></div>
    </div>
    <Capacity value={profile.capacity}/>
    <Boot study={study}/>
    <h2>Reviewed inputs</h2>
    <Source study={study} location={{path:'main.c',line:15}}/>
    <Pins study={study}/>
    <details className="fx-disclose"><summary>Tool requirements and release</summary>
      <Facts rows={[[ 'Producer',profile.release_id],['Application',profile.app_release]]}/><Tools study={study}/></details>
  </>
}
export function Diff({study}:{study:Study}) {
  return <div>
    <h3>registers.h · STATUS_ADDR</h3>
    <pre className="fw-diff" tabIndex={0}>{study.candidate_diff.split('\n').map((line,i) =>
      <span key={i} className={line.startsWith('-#') ? 'iv-bad':line.startsWith('+#') ? 'iv-good':''}>{line}{'\n'}</span>)}</pre>
    <p>Only the STATUS offset changes. The peripheral RTL, probe, register contract and independent checker stay fixed.</p>
  </div>
}
const purpose:Record<Case,string> = {
  control:'Compile the reviewed map. Check all nine operations and the success mailbox.',
  bad:'Compile the faulty header. Look for a STATUS write to DATA and zero from the independent probe.',
  'bad-recompile':'Recompile A2 in clean scratch. Require the same failure signature.',
  candidate:'Compile the corrected header against A2. Check the probe, CONTROL, DATA byte lanes, SCRATCH and completion against A1.',
  'bad-replay':'Run the saved A2 program without compiling firmware.',
  'candidate-recompile':'Recompile B2 and compare all eight program files and traces.',
  'candidate-replay':'Run the saved B2 program without compiling firmware.',
}
export function Approval({value:p}:{value:Preview}) {
  return <>
    <p>One job · {p.job_seconds} s plus {p.settle_seconds} s to settle · {p.profile.wall_time_seconds} s per producer.
      Each case allows {p.profile.max_cycles.toLocaleString()} cycles, {p.profile.max_retired.toLocaleString()} retirements and 65,536 transfers.</p>
    {p.parent && <><Diff study={p.profile}/>
      <Facts rows={[['Original job',p.parent.job_id],['Version',p.parent.version_id],['A2 attempt',p.parent.attempt_id],
        ['Parent report SHA-256',p.parent.report_sha256],['Diff SHA-256',p.profile.candidate_diff_sha256]]}/></>}
    <ol className="fw-cases">{p.case_order.map(k => <li key={k}>
      <strong>{codes[k]} · {names[k]}</strong><div>{purpose[k]}<p><code>{header(k)}</code></p></div></li>)}</ol>
    <Facts rows={[[ 'Application',p.app_release],['Producer',p.release_id],['Revision',p.revision],['Preview SHA-256',p.preview_sha256]]}/>
    <Pins study={p.profile}/>
    <p>Approval starts a real local run. Declining keeps all saved results. Project files stay unchanged.</p>
  </>
}
export function Program({data,study,index,choose,...ctx}:Context & {study:Study;data:Trace;index:number;choose:(i:number)=>void}) {
  const {slot,job} = ctx
  const [selected,set] = useState('firmware.elf')
  const [inspect,toggle] = useState(false)
  const item = file(job,slot.case+'/'+selected)
  const m = data.mmio[index]
  const rows = useRef<HTMLDivElement>(null)
  useLayoutEffect(() => {
    const el = rows.current, current = el?.querySelector<HTMLElement>('.iv-picked')
    if (el && current) el.scrollTop = current.offsetTop-el.clientHeight/2
  },[m])
  return <>
    <div className="iv-row"><div><h2>firmware.elf</h2><p>ELF32 · RISC-V ET_EXEC · Little endian · Entry {hex(data.elf.entry)} · Flags {hex(data.elf.flags)}</p></div>
      <strong className="iv-ok"><Icon name="check"/> Verified program</strong></div>
    <div className="fw-split">
      <section className="fx-stack"><h3>Disassembly</h3>
        <div className="iv-scroll fw-grid" role="region" aria-label="Disassembly" tabIndex={0} ref={rows}>
          <table className="iv-table"><thead><tr>{['PC','Encoding','Instruction','MMIO'].map(k => <th scope="col" key={k}>{k}</th>)}</tr></thead>
            <tbody>{data.disassembly.map(ins => {
              const transfer = data.mmio.find(t => t.pc === ins.address)
              return <tr key={ins.address} className={ins.address === m?.pc ? 'iv-picked':''}>
                <th scope="row">{hex(ins.address)}</th><td>{hex(ins.encoding)}</td><td>{ins.mnemonic} {ins.operands.split(' #')[0]}</td>
                <td>{transfer && <button className="iv-link" onClick={() => choose(transfer.mmio_sequence)}>MMIO {transfer.mmio_sequence}</button>}</td></tr>
            })}</tbody>
          </table>
        </div>
      </section>
      <div className="fx-stack"><h3>Sealed program files</h3>
        <select aria-label="Program file" value={selected} onChange={e => {set(e.target.value);toggle(false)}}>
          {programFiles.map(k => <option key={k}>{k}</option>)}</select>
        <FileFacts item={item}/>
        <Save key={item.id} {...ctx} item={item}>{'Download '+selected}</Save>
        <button onClick={() => toggle(!inspect)}>{inspect ? 'Close file':'Inspect selected file'}</button>
        <p>{slot.summary?.mode === 'saved_program' ? 'Reused all eight saved files. Firmware assembly, compilation and linking were skipped. RTL was rebuilt.' :
          'Fresh compilation and RTL simulation.'}</p>
      </div>
    </div>
    {inspect && (/\.(bin|elf|o)$/.test(selected) ? <PreviewBytes {...ctx} item={item}/> : <PreviewText {...ctx} item={item}/>)}
    <details className="fx-disclose"><summary>ELF load segments and recorded tools</summary>
      {data.elf.load_segments.map(x => <Facts key={x.offset} rows={[[ 'Virtual / physical',hex(x.virtual_address)+' / '+hex(x.physical_address)],
        ['Offset',hex(x.offset)],['File / memory',x.file_size+' B / '+x.memory_size+' B'],['Flags',x.flags],['SHA-256',x.file_sha256]]}/>)}
      <Facts rows={[...Object.entries(data.environment.versions),['Packages SHA-256',data.environment.packages_sha256]]}/>
      <Facts rows={Object.entries(data.environment.binary_hashes)}/></details>
    <Boot study={study} data={data}/>
    <Source study={study} context={ctx} location={{path:header(slot.case),line:m?.header_line ?? undefined}}/>
    <Pins study={study}/>
  </>
}
