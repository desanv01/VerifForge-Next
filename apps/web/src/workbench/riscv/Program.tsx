import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Facts } from '../views/shared'
import { Icon } from '../icons'
import { Download, Notice } from '../execution/common'
import { label } from '../execution/model'
import type { Client } from '../execution/api'
import { download, filename, file } from './api'
import { hex, names, programFiles } from './model'
import type { Artifact, Job, Profile, Slot, Study } from './model'
import type { Projection } from './projection'

export function Tools({study}:{study:Study}) {
  return <Facts rows={study.tools.map(t => [t.name,t.version])}/>
}
export function Capacity({value}:{value:Profile['capacity']}) {
  return <p>Memory at launch · {value.available_mib.toLocaleString()} MiB available · {value.required_mib.toLocaleString()} MiB required
    {value.reason && ' · '+value.reason}</p>
}
function Sources({study}:{study:Study}) {
  return <>
    <details className="fx-disclose"><summary>Program source · smoke.S</summary><pre>{study.program}</pre></details>
    <details className="fx-disclose"><summary>Source and checker identities · SHA-256</summary>
      <Facts rows={[...Object.entries(study.sources),['Decoder',study.decoder_sha256],['Validator',study.validator_sha256]]}/></details>
    <details className="fx-disclose"><summary>Tool versions</summary><Tools study={study}/></details>
  </>
}
export function Plan({profile}:{profile:Profile}) {
  const study = profile.profile
  const sequence = [
    ['Assemble, link and run the control. Seal its program for both replays.','17 retirements · 68 cycles'],
    ['Enable PICORV32_TESTBUG_002 on the same program.','Mismatch · order 1 · cycle 14'],
    ['Compile the control again. Compare its program bytes and both traces.','Exact replay of case 1'],
    ['Reuse the control object, ELF and binary. Rebuild RTL and rerun Spike.','Exact replay of case 1'],
  ]
  return <section className="fx-stack" aria-label="Study plan">
    <div className="fx-config"><div><strong>rv32i-smoke-v1</strong><p>RV32I / ILP32 · Hart 0 · Little endian</p></div>
      <div><strong>ELF and disassembly</strong><p>Will be generated</p></div>
      <div><strong>10 min job budget</strong><p>256 retirements · 100,000 cycles per case</p></div></div>
    <Capacity value={profile.capacity}/>
    <div><h2>Four linked cases</h2><p>Spike runs the ELF. PicoRV32 runs its flat binary. The checker compares architectural effects in retirement order.</p></div>
    <ol className="rv-sequence">{study.cases.map((c,i) => <li key={c.case}>
      <strong>{names[c.case]}</strong><span>{sequence[i][0]}</span><strong>{sequence[i][1]}</strong></li>)}</ol>
    <div className="rv-expected">
      <strong>Expected detection · riscv.rd_value</strong>
      <p>At <code>0x80000004</code>, the seeded register fault should change x2 / sp from <code>0x8000fef0</code> to <code>0x8000fef1</code>.
        The other three cases should pass within scope.</p>
    </div>
    <details className="fx-disclose"><summary>Core, memory map and stop conditions</summary>
      <Facts rows={[
        ['Profile',study.platform.profile_id],['RTL',study.cases[0].fixture_id],['Seeded RTL',study.cases[1].fixture_id],
        ['Control',study.cases[0].experiment_id],['Seeded plan',study.cases[1].experiment_id],
        ['Reset','Active for cycles 0–4 · entry 0x80000000'],['RAM','64 KiB · 0x80000000–0x8000ffff'],
        ['Scratch','0x80000100'],['Completion','32-bit store of 1 to 0x8000ff00 · mask 0xf'],
        ['Stop','Trap, first mailbox write or execution limit'],['Requirement','RISCV_ARCH_RETIREMENT'],
      ]}/></details>
    <Sources study={study}/>
  </section>
}

type Context = {api:Client;job:Job}
function Save({api,job,item,children}:{item:Artifact;children:string} & Context) {
  return <Download name={filename(item)} load={signal => download(api,job,item,signal)}>{children}</Download>
}
function FileFacts({item}:{item:Artifact}) {
  return <Facts rows={[['File',item.path],['Size',item.size.toLocaleString()+' bytes'],['SHA-256',item.sha256]]}/>
}
export function Program({api,job,slot,data,study,order,choose}:Context & {
  slot:Slot;data:Projection;study:Study;order:number;choose:(n:number)=>void
}) {
  const {elf,disassembly,environment} = data
  const rows = data.retirements.rows
  const selected = rows[order]
  return <div className="fx-stack">
    <div><h2>smoke.elf</h2>
      <p>ELF32 · RISC-V · Little endian · Entry {hex(elf.entry)} · .text {elf.text_size} bytes at {hex(elf.text_address)}</p></div>
    <div className="rv-inspect">
      <div className="fx-stack"><h3>Disassembly</h3>
        <p>Select a retirement to open its state. An empty order has no recorded execution.</p>
        <div className="iv-scroll" role="region" aria-label="Disassembly" tabIndex={0}>
          <table className="iv-table"><thead><tr>{['PC','Instruction','Assembly','Orders'].map(t => <th key={t} scope="col">{t}</th>)}</tr></thead>
            <tbody>{disassembly.map(ins => <tr key={ins.pc}
              className={selected.reference?.pc === ins.pc || selected.observed?.pc === ins.pc ? 'iv-picked':''}>
              <th scope="row">{hex(ins.pc)}</th><td>{hex(ins.instruction)}</td><td>{ins.text}</td>
              <td>{rows.filter(r => r.reference?.pc === ins.pc || r.observed?.pc === ins.pc).map(r =>
                <button className="iv-link" key={r.order} aria-pressed={r.order === order}
                  aria-label={'Inspect order '+r.order+' at '+hex(ins.pc)} onClick={() => choose(r.order)}>{r.order}</button>)}</td>
            </tr>)}</tbody>
          </table>
        </div>
      </div>
      <div className="fx-stack"><h3>Program files</h3>
        {programFiles.map(name => {
          const item = file(job,slot.case+'/'+name)
          return <div key={name} className="fx-stack iv-with-file"><FileFacts item={item}/><Save api={api} job={job} item={item}>{'Download '+name}</Save></div>
        })}
      </div>
    </div>
    <h3>Recorded build and reference steps</h3>
    {slot.summary?.mode === 'saved_program' ?
      <p>The saved replay reused the control files. Assembly, linking and binary conversion were skipped.</p> :
      <><pre>{environment.assembly_command.join(' ')}</pre><pre>{environment.compiler_command.join(' ')}</pre></>}
    <pre>{environment.reference_command.join(' ')}</pre>
    <Sources study={study}/>
  </div>
}

const compareFiles = [...programFiles,'dut/rvfi.json','reference/commit.log','retirement.json','comparison.json']
export function Replays({job,select}:{job:Job;select:(slot:Slot)=>void}) {
  const parent = job.cases[0]
  return <div className="fx-stack">
    <div><h2>Replay comparison</h2><p>Both replays use the same control attempt. Each runs Spike and a fresh RTL simulation.</p></div>
    <div className="iv-actions"><button onClick={() => select(parent)}>Open control<Icon name="right"/></button><code>{parent.attempt_id}</code></div>
    <div className="fx-two">{job.cases.slice(2).map(c => {
      const s = c.summary, saved = c.case === 'control-saved-replay'
      return <div className="iv-card fx-stack" key={c.case}>
        <h3>{names[c.case]}</h3>
        <p>{saved ? 'Uses sealed program bytes. The runtime and control origin produce a new environment identity.' :
          'Reassembles, links and converts the program. The native environment must match the control.'}</p>
        <Facts rows={[['Parent',c.parent_attempt_id],['Attempt',c.attempt_id],['Execution',label(c.status)],
          ['Architecture',s?.verdict && label(s.verdict)],['Replay',s && label(s.replay)],['Provenance',s && label(s.provenance)]]}/>
        {s && <button onClick={() => select(c)}>Inspect {names[c.case].toLowerCase()}<Icon name="right"/></button>}
      </div>
    })}</div>
    <div className="iv-scroll" role="region" tabIndex={0} aria-label="Exact replay checks">
      <table className="iv-table"><thead><tr><th scope="col">Compared to control</th><th scope="col">Recompiled</th><th scope="col">Saved program</th></tr></thead>
        <tbody>{[...compareFiles,'source_hash','checker_hash','contract_hash','experiment_hash','environment_hash'].map(key => {
          const value = (c:Slot) => key.endsWith('_hash') ? c.summary?.identity?.[key] : file(job,c.case+'/'+key)?.sha256
          const original = value(parent)
          return <tr key={key}><th scope="row">{key}</th>{job.cases.slice(2).map(c =>
            <td key={c.case}>{!original || !value(c) ? 'Unavailable' : original === value(c) ? 'Identical' : 'Different'}</td>)}</tr>
        })}</tbody>
      </table>
    </div>
  </div>
}
function PreviewText({api,job,item}:Context & {item:Artifact}) {
  const preview = useQuery({queryKey:['text',job.id,item.id,item.sha256],queryFn:async ({signal}) => {
    const blob = await download(api,job,item,signal)
    return new TextDecoder('utf-8',{fatal:true}).decode(await blob.arrayBuffer())
  }})
  return preview.error ? <Notice error={preview.error} retry={preview.refetch}/> :
    preview.data === undefined ? <p role="status">Verifying bytes…</p> : <pre tabIndex={0}>{preview.data || 'Empty file'}</pre>
}
export function Evidence({api,job,slot}:Context & {slot:Slot}) {
  const [scope,setScope] = useState<string>(slot.case)
  const [query,filter] = useState('')
  const [choice,pick] = useState('')
  const [inspect,show] = useState('')
  const [report,read] = useState(false)
  const members = job.artifacts.filter(a => a.path !== 'export.zip')
  const files = members.filter(a => (scope === 'all' || a.case === scope || (!a.case && scope === 'job')) &&
    a.path.toLowerCase().includes(query.toLowerCase().trim()))
  const selected = files.find(a => a.id === choice) ?? files[0]
  return <section className="fx-stack">
    <div><h2>Immutable report and archive</h2><p>{members.length} ZIP members · Includes the report and manifest.
      Each download checks its registered size and SHA-256 before saving.</p></div>
    <div className="fx-two">{['report.json','export.zip'].map(path => {
      const item = file(job,path)
      return <div className="iv-card fx-stack" key={path}><FileFacts item={item}/>
        <Save api={api} job={job} item={item}>{path === 'report.json' ? 'Download report':'Download ZIP'}</Save></div>
    })}</div>
    <details className="fx-disclose" onToggle={e => read(e.currentTarget.open)}><summary>Open immutable report</summary>
      {report && <PreviewText api={api} job={job} item={file(job,'report.json')}/>}</details>
    <h3>Archive members</h3>
    <div className="iv-actions"><select aria-label="Evidence scope" value={scope} onChange={e => {setScope(e.target.value);pick('')}}>
      <option value="all">All members</option><option value="job">Report and manifest</option>
      {job.cases.map(c => <option key={c.case} value={c.case}>{names[c.case]}</option>)}</select>
      <input type="search" placeholder="Filter by filename" aria-label="Filter by filename" value={query} onChange={e => filter(e.target.value)}/>
      <span>{files.length} files</span></div>
    {selected ? <>
      <select aria-label="Archive member" value={selected.id} onChange={e => pick(e.target.value)}>
        {files.map(a => <option key={a.id} value={a.id}>{a.path}</option>)}</select>
      <FileFacts item={selected}/>
      <div className="iv-actions"><Save api={api} job={job} item={selected} key={selected.id}>Download selected file</Save>
        {!/\.(elf|o|bin)$/.test(selected.path) && selected.size <= 1024*1024 &&
          <button onClick={() => show(inspect === selected.id ? '':selected.id)}>{inspect === selected.id ? 'Close preview':'Preview verified text'}</button>}</div>
      {inspect === selected.id && <PreviewText api={api} job={job} item={selected}/>}
    </> : <p>No matching files. <button onClick={() => {filter('');setScope('all')}}>Show all members</button></p>}
  </section>
}
