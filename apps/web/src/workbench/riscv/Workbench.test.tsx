import { Blob as NodeBlob } from 'node:buffer'
import { createHash, webcrypto } from 'node:crypto'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { RiscvWorkbench } from './Workbench'
import { canonical, cases, checkJob, live, mode, programFiles } from './model'
import type { Artifact, Job, Profile, Slot, Study } from './model'
import { checkProjection } from './projection'
import type { Projection, Retirement } from './projection'

// Synthetic HTTP contract tests only. No compiler, simulator or launcher.
const hash = (value:string) => createHash('sha256').update(value).digest('hex')
const sha = hash('fixture')
const now = Math.floor(Date.now()/1000)
const entry = 0x80000000
const plan:Study = {
  schema_version:'riscv.study.v1',platform:{profile_id:'picorv32-rv32i-v1',isa:'RV32I',ram_base:entry,
    ram_bytes:65536,entry,completion:0x8000ff00,completion_value:1,stack_top:0x8000fef0,endian:'little'},
  cases:cases.map((name,i) => ({case:name,mode:mode(i),parent:i >= 2 ? 'control':null,
    fixture_id:i === 1 ? 'picorv32_reg_write_bug':'picorv32_rv32i',
    experiment_id:i === 1 ? 'rv32i-functional-register-mutant-v1':'rv32i-control-v1'})),
  sources:{'smoke.S':sha},tools:[{name:'spike',version:'synthetic'}],program:'fixture',decoder_sha256:sha,validator_sha256:sha,
}
const origin = {workspace_id:'studies',generation:'1',release_id:'sha256:'+sha,app_release:'a'.repeat(40)}
const bound = {...origin,revision:0,profile:plan}
const preview_sha256 = hash(canonical(bound))
const signed = {source_workspace_id:origin.workspace_id,ready:true,reason:null,capacity:{available_mib:5000,required_mib:4096,reason:null}}
const gap = {order:1,cycle:14,field:'rd_value',expected:0x8000fef0,observed:0x8000fef1,requirement_id:'RISCV_ARCH_RETIREMENT'}
const signature = {first_cycle:14,failure_class:'riscv.rd_value',expected:String(gap.expected),observed:String(gap.observed),
  requirement_id:gap.requirement_id,signature_hash:sha}
function job():Job {
  return {...origin,id:'test-job',revision:1,preview_sha256,created_at:now,deadline:now+600,finished_at:null,
    status:'queued',outcome:'inconclusive',reason:null,integrity:'unavailable',artifacts:[],
    events:[{revision:1,created_at:now,kind:'approved',case:null,reason:null}],
    cases:cases.map((name,i) => ({case:name,attempt_id:'attempt-'+i,campaign_id:'campaign-'+i,
      parent_attempt_id:i >= 2 ? 'attempt-0':null,status:'queued',summary:null}))}
}
function complete() {
  const j = job()
  const records:Record<string,string> = {}
  function add(path:string,content:string,slot?:Slot) {
    const a:Artifact = {id:'artifact-'+j.artifacts.length,path,case:slot?.case ?? null,size:content.length,sha256:hash(content)}
    records[a.id] = content
    j.artifacts.push(a)
  }
  Object.assign(j,{finished_at:now+15,status:'completed',outcome:'accepted',integrity:'verified'})
  j.cases.forEach((c,i) => {
    c.status = 'completed'
    const mutant = i === 1
    c.summary = {case:c.case,attempt_id:c.attempt_id,parent_attempt_id:c.parent_attempt_id,native_attempt_id:'native-'+i,
      mode:mode(i),accepted:true,execution_status:'completed',verdict:mutant ? 'design_mismatch':'pass_within_scope',
      reason:'Synthetic',identity:{checker_hash:sha,source_hash:sha,contract_hash:sha,experiment_hash:sha,environment_hash:sha},
      first_divergence:mutant ? gap:null,failure_signature:mutant ? signature:null,
      reference_count:17,retired_count:mutant ? 14:17,compared_count:mutant ? 2:17,cycles:mutant ? 59:68,wall_time_seconds:1,
      program_hashes:Object.fromEntries(programFiles.map(k => [k,sha])),replay:i >= 2 ? 'exact':'not_applicable',
      provenance:'verified',study_environment_hash:sha}
    for (const name of programFiles) add(c.case+'/'+name,'fixture',c)
  })
  add('report.json',JSON.stringify({...j,schema_version:'riscv.study-report.v1',job_id:j.id,profile:plan}))
  add('manifest.json',JSON.stringify({schema_version:'riscv.study-manifest.v1',job_id:j.id,artifacts:j.artifacts}))
  add('export.zip','synthetic')
  return {j,records}
}
function projection(j:Job,c:Slot,order:number):Projection {
  const mutant = c.case === 'mutant'
  const disassembly = Array.from({length:17},(_,i) => ({pc:entry+i*4,instruction:i,text:i === 1 ? 'addi x2,x2,-272':'insn '+i}))
  const retirement = (i:number,dut:boolean):Retirement => ({
    schema_version:'riscv.retirement.v1',order:i,hart:0,pc:entry+i*4,instruction:i,rd:i === 1 ? 2:0,
    rd_value:i === 1 ? (mutant && dut ? gap.observed:gap.expected):0,trap:false,interrupt:false,memory:null,
    source_line:dut ? null:i+1,source_cycle:dut ? 11+i*3:null,
  })
  const registers = (dut:boolean) => Array.from({length:32},(_,i) => ({register:i,
    value:!i ? 0 : i === 2 && order >= 1 ? retirement(1,dut).rd_value:null,last_order:i === 2 && order >= 1 ? 1:null}))
  return {schema_version:'riscv.study-projection.v1',case:c.case,attempt_id:c.attempt_id,job_id:j.id,
    report_sha256:j.artifacts.find(a => a.path === 'report.json')!.sha256,first_divergence:c.summary!.first_divergence,
    disassembly,elf:{entry,text_address:entry,text_size:68},registers:{at_order:order,reference:registers(false),observed:registers(true)},
    retirements:{start_order:0,end_order:17,total_reference:17,total_observed:mutant ? 14:17,
      rows:disassembly.map((_,i) => ({order:i,reference:retirement(i,false),observed:mutant && i >= 14 ? null:retirement(i,true)}))},
    environment:{assembly_command:c.case === cases[3] ? []:['assemble'],compiler_command:c.case === cases[3] ? []:['link'],
      reference_command:['spike'],object_hash:sha,binary_hash:sha,elf_hash:sha}}
}
function setup(options:{job?:Job;records?:Record<string,string>;restored?:boolean;low?:boolean;badPreview?:boolean;lost?:boolean;profileFails?:boolean} = {}) {
  vi.stubGlobal('crypto',webcrypto)
  vi.stubGlobal('Blob',NodeBlob)
  const workspace = options.restored ? 'restored':origin.workspace_id
  const caps = options.restored ? 'disabled':'ready'
  const session = {...origin,workspace_id:workspace,state:'ready',paired:true,csrf_token:'test',display_name:'RISC-V studies',
    checked_at:now,expires_at:now+1200,capabilities:{data:'ready',queue:caps,export:caps,simulation:caps}}
  const profile:Profile = {...bound,...signed,workspace_id:workspace,ready:!options.restored && !options.low}
  if (options.low) profile.capacity = {available_mib:500,required_mib:4096,reason:'Insufficient memory'}
  for (const [key,value] of Object.entries({workspace,generation:'1',release:origin.release_id,profile:'riscv'})) {
    const meta = document.createElement('meta')
    meta.name = 'veriforge-'+key;meta.content = value;document.head.appendChild(meta)
  }
  let paired = false
  let selected = options.job
  const writes:{url:string;body:unknown}[] = []
  const tab = 'r'.repeat(43)
  vi.stubGlobal('fetch',vi.fn(async (url:string,init:RequestInit) => {
    const headers = new Headers(init.headers)
    if (url === '/api/runtime/status') return Response.json(paired ? session : {...session,state:'unpaired',paired:false})
    if (url === '/api/runtime/pair') {paired = true;return Response.json({...session,tab_proof:tab})}
    expect(headers.get('X-VF-Tab')).toBe(tab)
    if (init.method === 'POST') {
      expect(headers.get('Idempotency-Key')).toMatch(/^[a-f0-9-]{36}$/)
      expect(headers.get('X-CSRF-Token')).toBe('test')
      writes.push({url,body:JSON.parse(String(init.body))})
      if (url.endsWith('/preview')) return Response.json({...profile,preview_sha256:options.badPreview ? sha:preview_sha256})
      if (url.endsWith('/cancel')) selected = {...selected!,status:'cancelled',finished_at:now}
      else selected = job()
      if (options.lost) throw new DOMException('lost','TimeoutError')
      return Response.json(selected)
    }
    if (url === '/api/riscv/profile') {
      if (options.profileFails) return new Response(null,{status:503})
      const hold = selected && live(selected) ? {ready:false,reason:'Wait for the active four-case job to settle.'} : {}
      return Response.json({...profile,...hold,revision:selected ? 1:0})
    }
    if (url === '/api/riscv/jobs') return Response.json({revision:selected ? 1:0,items:selected ? [selected]:[]})
    if (!selected) throw Error('Unexpected request')
    if (url === '/api/riscv/jobs/'+selected.id) return Response.json(selected)
    const match = url.match(/cases\/([^/]+)\/projection\?order=(\d+)&radius=16/)
    if (match) return Response.json(projection(selected,selected.cases.find(c => c.case === match[1])!,Number(match[2])))
    const a = selected.artifacts.find(x => url.endsWith('/report') ? x.path === 'report.json' : url.endsWith('/'+x.id+'/download'))!
    return new Response(options.records![a.id],{headers:{'Content-Length':String(a.size),'Content-Type':'application/json',
      'Content-Disposition':'attachment; filename="'+a.path+'"','X-Content-SHA256':a.sha256}})
  }))
  if (selected) history.replaceState(null,'','#workspace='+workspace+'&id='+selected.id)
  render(<RiscvWorkbench/>)
  return writes
}
afterEach(() => {
  cleanup();vi.unstubAllGlobals();sessionStorage.clear();localStorage.clear()
  document.head.querySelectorAll('meta[name^="veriforge-"]').forEach(n => n.remove())
  history.replaceState(null,'','/')
})
async function click(name:string) {
  const button = await screen.findByRole('button',{name},{timeout:7000})
  await waitFor(() => expect(button).toBeEnabled(),{timeout:7000})
  button.focus()
  fireEvent.click(button)
}
async function pair() {
  fireEvent.change(await screen.findByLabelText('Pairing code',{},{timeout:7000}),{target:{value:'12345678'}})
  await click('Pair browser')
}
async function review() {
  await pair()
  await click('PicoRV32 · RV32I · Spike')
  await click('Review four cases')
}
it('requires explicit approval, supports decline and confirms cancellation separately',async () => {
  const writes = setup()
  await review()
  await click('Decline')
  expect(writes).toEqual([{url:'/api/riscv/preview',body:{revision:0}}])
  await click('Review four cases')
  await click('Approve four cases')
  await click('Cancel job')
  fireEvent.keyDown(await screen.findByRole('dialog',{},{timeout:7000}),{key:'Escape'})
  expect(screen.getByRole('button',{name:'Cancel job'})).toHaveFocus()
  await click('Cancel job')
  await click('Confirm cancellation')
  expect(await screen.findByText(/Cancellation settled/)).toBeInTheDocument()
  expect(writes.slice(2)).toEqual([{url:'/api/riscv/jobs',body:{revision:0,preview_sha256}},
    {url:'/api/riscv/jobs/test-job/cancel',body:{revision:1,preview_sha256}}])
})
it('holds stale previews and never submits a changed review',async () => {
  const writes = setup({badPreview:true})
  await review()
  await screen.findByText(/acknowledgment could not be verified/)
  expect(writes).toHaveLength(1)
  expect(screen.queryByText('Approve four cases')).toBeNull()
})
it.each([false,true])('rechecks admission immediately on settlement, profile error %s',async profileFails => {
  const options = {job:job(),profileFails:false}
  const writes = setup(options)
  await pair()
  expect(await screen.findByRole('button',{name:'Cancel job'},{timeout:7000})).toBeEnabled()
  expect(screen.getByRole('main')).toHaveTextContent('Evidence pending')
  expect(screen.getByRole('contentinfo')).toHaveTextContent('Job queued')
  expect(document.body).not.toHaveTextContent(/Runs unavailable|Evidence unavailable/)
  options.profileFails = profileFails
  Object.assign(options.job,{status:'cancelled',finished_at:now})
  // The detail poll must trigger a new profile read before the 15 s profile interval.
  await waitFor(() => expect(screen.getByRole('contentinfo')).toHaveTextContent(
    profileFails ? 'Check connection' : 'Execution enabled'),{timeout:7000})
  expect(document.body).not.toHaveTextContent(/Wait for the active/)
  await click('PicoRV32 profile')
  const review = screen.getByRole('button',{name:'Review four cases'})
  if (profileFails) expect(review).toBeDisabled()
  else expect(review).toBeEnabled()
  expect(writes).toEqual([])
})
it('focuses the search input and returns to the trigger on close',async () => {
  setup()
  await pair()
  await click('Search studies')
  expect(document.querySelector('dialog input[type=search]')).toHaveFocus()
  await click('Close search')
  expect(screen.getByRole('button',{name:'Search studies'})).toHaveFocus()
})
it('recovers lost approval by reading history without retrying execution',async () => {
  const writes = setup({lost:true})
  await review()
  await click('Approve four cases')
  await click('Reload history')
  expect(await screen.findByRole('heading',{name:'Investigations'})).toBeInTheDocument()
  expect(writes).toHaveLength(2)
})
it('keeps history and installed memory measurements visible when runs are blocked',async () => {
  const writes = setup({low:true})
  await pair()
  await click('PicoRV32 · RV32I · Spike')
  expect(await screen.findByRole('button',{name:'Review four cases'})).toBeDisabled()
  expect(screen.getAllByText(/500 MiB available/).length).toBeGreaterThan(0)
  expect(writes).toEqual([])
})
it('reads the original source after restore, follows the divergence, keyboard, replay and evidence without writes',async () => {
  const {j,records} = complete()
  const writes = setup({job:j,records,restored:true})
  await pair()
  await click('First divergence')
  await waitFor(() => expect(screen.getByRole('main')).toHaveTextContent('addi x2,x2,-272'),{timeout:7000})
  const selected = screen.getByRole('button',{name:/Order 1, cycle 14/})
  expect(selected).toHaveAttribute('aria-pressed','true')
  fireEvent.keyDown(selected,{key:'ArrowRight'})
  expect(await screen.findByText('Registers after order 2')).toBeInTheDocument()
  await click('First divergence')
  expect(location.hash).toContain('order=1')
  fireEvent.click(screen.getByRole('tab',{name:'Replays'}))
  await click('Inspect saved-program replay')
  expect(await screen.findByText(/Assembly, linking and binary conversion were skipped/,{},{timeout:7000})).toBeInTheDocument()
  fireEvent.click(screen.getByRole('tab',{name:'Evidence'}))
  expect(await screen.findByRole('button',{name:'Download ZIP'})).toBeInTheDocument()
  await click('Switch to dark theme')
  expect(document.querySelector('[data-theme=dark]')).toBeTruthy()
  expect(writes).toEqual([])
})
it('withholds downloads and verdicts on damaged evidence',async () => {
  setup({job:{...job(),status:'completed',finished_at:now,integrity:'damaged'}})
  await pair()
  expect(await screen.findByText(/Evidence failed verification/,{},{timeout:7000})).toBeInTheDocument()
  expect(screen.queryByRole('tab',{name:'Evidence'})).toBeNull()
})
it('reports a timeout and disconnects on loss of access',async () => {
  const writes = setup({job:{...job(),status:'timed_out',finished_at:now}})
  await pair()
  expect(await screen.findByText(/time limit expired/,{},{timeout:7000})).toBeInTheDocument()
  fireEvent(window,new Event('offline'))
  expect(await screen.findByText(/Cached study data is stale/)).toBeInTheDocument()
  expect(writes).toEqual([])
})
it('rejects wrong links, crossed projections, malformed rows and invented register values',() => {
  const {j} = complete()
  expect(checkJob(j,'studies')).toBe(j)
  const c = j.cases[1]
  const p = projection(j,c,1)
  expect(checkProjection(p,j,c,1)).toBe(p)
  expect(() => checkProjection({...p,attempt_id:'another'},j,c,1)).toThrow()
  p.registers.observed[0].value = 1
  expect(() => checkProjection(p,j,c,1)).toThrow()
  p.registers.observed[0].value = 0
  p.retirements.rows[2].order = 1
  expect(() => checkProjection(p,j,c,1)).toThrow()
  j.cases[3].parent_attempt_id = c.attempt_id
  expect(() => checkJob(j,'studies')).toThrow()
})
