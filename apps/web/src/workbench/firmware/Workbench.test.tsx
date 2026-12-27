import { Blob as NodeBlob } from 'node:buffer'
import { createHash, webcrypto } from 'node:crypto'
import { readFileSync } from 'node:fs'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { FirmwareWorkbench } from './Workbench'
import { canonical, cases, checkJob, file, header, live, mode, orders, parentOf, programFiles, registers } from './model'
import type { Artifact, Case, Job, Profile, Slot, Study } from './model'
import { assemble } from './projection'
import type { Observation, Projection } from './projection'

// Synthetic paired HTTP only. The reviewed repository fixtures provide the raw bus and
// RVFI inputs. No native execution, publication, archive or human decision is implied.
const hash = (v:string) => createHash('sha256').update(v).digest('hex')
const sha = hash('synthetic')
const now = Math.floor(Date.now()/1000)
const read = (name:string) => readFileSync('../../'+name,'utf8').replaceAll('\r\n','\n')
const recorded = (name:string) => read('docs/evidence/firmware/2026-10-30/'+name)
const texts:Record<string,string> = Object.fromEntries(['start.S','main.c','link.ld','independent_probe.S','native_registers.sv',
  'firmware_top.sv','register-contract.json',...cases.map(header)].map(k => [k,read('targets/firmware/executable/'+k)]))
texts['harness.py'] = read('src/veriforge/firmware/harness.py')
const plan:Study = {
  schema_version:'firmware.study.v1',platform:{core_revision:'core',isa:'RV32I',abi:'ilp32',ram_start:0x80000000,
    ram_end_exclusive:0x80010000,reset_vector:0x80000000,completion_mailbox:0x8000ff00,byte_order:'little',
    mmio_start:0x40000000,mmio_end_exclusive:0x40000010},
  registers:registers.map((k,i) => ({logical_name:k.toLowerCase(),header_macro:k+'_ADDR',rtl_signal:'register_'+i,
    address:0x40000000+i*4,width_bits:32,access:'rw',reset_value:0,byte_strobes:'per_byte',side_effects:'none'})),
  cases:cases.map((c,i) => ({case:c,mode:mode(c),parent:i < 2 ? null:i < 5 ? 'bad':'candidate',header:header(c),fixture_id:'fixture'})),
  sources:Object.fromEntries(Object.entries(texts).map(([k,v]) => [k,hash(v)])),texts,flags:['-march=rv32i'],
  tools:[{name:'Compiler',version:'synthetic'}],candidate_diff:recorded('candidate/candidate.diff'),
  candidate_diff_sha256:hash(recorded('candidate/candidate.diff')),checker_sha256:sha,monitor_sha256:sha,validator_sha256:sha,
  contract_sha256:hash(texts['register-contract.json']),max_cycles:200000,max_retired:4096,wall_time_seconds:120,
}
const origin = {workspace_id:'workspace',generation:'1',release_id:'sha256:'+sha,app_release:'a'.repeat(40)}
const records = new Map<string,string>()
const bad = (name:Case) => name.startsWith('bad')
const raw = (name:Case):Observation => JSON.parse(recorded((bad(name) ? 'bad':'candidate')+'/observation.json'))
const conflict = {requirement_id:'FIRMWARE_STATUS_ADDRESS',mmio_sequence:2,bus_sequence:31,cycle:95,
  expected_address:0x40000004,observed_address:0x40000008,expected_probe:0x55667788,observed_probe:0}
const signature = {requirement_id:conflict.requirement_id,first_cycle:95,failure_class:'firmware.status_offset',
  expected:'expected',observed:'observed',signature_hash:sha}
function job(parent?:Job,complete = true,emptyProgram?:string):Job {
  const operation = parent ? 'validate':'reproduce'
  const id = parent ? 'job-b':'job-a'
  const j:Job = {...origin,id,operation,parent:parent ? parentOf(parent):null,revision:1,version_id:null,
    preview_sha256:sha,created_at:now,deadline:now+(parent ? 960:420),finished_at:null,
    status:'queued',outcome:'inconclusive',reason:null,integrity:'unavailable',artifacts:[],reviews:[],
    events:[{revision:1,created_at:now,kind:'approved',case:null,reason:null}],
    cases:orders[operation].map((name,i) => ({case:name,campaign_id:id+'-campaign-'+i,attempt_id:id+'-attempt-'+i,
      parent_attempt_id:parent ? i < 3 ? parent.cases[1].attempt_id:id+'-attempt-1':null,status:'queued',summary:null}))}
  if (!complete) return j
  function add(path:string,content:string,c?:Slot) {
    const a:Artifact = {id:id+'-artifact-'+j.artifacts.length,path,case:c?.case ?? null,
      size:Buffer.byteLength(content),sha256:hash(content)}
    records.set(a.id,content)
    j.artifacts.push(a)
  }
  Object.assign(j,{finished_at:now+15,status:'completed',version_id:id+'-version',integrity:'verified',outcome:parent ? 'eligible':'reproduced'})
  for (const c of j.cases) {
    const original = bad(c.case)
    c.status = 'completed'
    const observation = raw(c.case)
    c.summary = {case:c.case,attempt_id:c.attempt_id,parent_attempt_id:c.parent_attempt_id,mode:mode(c.case),
      accepted:true,execution_status:'completed',verdict:original ? 'design_mismatch':'pass_within_scope',reason:'Synthetic',
      identity:{checker_hash:sha,source_hash:sha,contract_hash:sha,experiment_hash:sha,environment_hash:sha},
      first_conflict:original ? conflict:null,failure_signature:original ? signature:null,mailbox:original ? 2:1,
      retired_count:observation.events.length,cycles:observation.cycles,transfer_count:observation.transfers.length,
      mmio_count:original ? 4:9,wall_time_seconds:1,termination:observation.termination,
      program_hashes:Object.fromEntries(programFiles.map(k => [k,sha])),replay:mode(c.case) === 'compiled' ? 'not_applicable':'exact',
      provenance:'verified',study_environment_hash:sha,observation_sha256:hash(JSON.stringify(observation)),execution_sha256:sha,
      original_bad_hash:plan.sources[header('bad')],selected_header_hash:plan.sources[header(c.case)],
      candidate_diff_sha256:c.case.startsWith('candidate') ? plan.candidate_diff_sha256:null}
    if (emptyProgram && c.case === 'bad') {
      Object.assign(j,{status:'failed',outcome:'inconclusive'})
      c.status = 'failed'
      Object.assign(c.summary,{accepted:false,execution_status:'failed',verdict:'inconclusive',reason:'Synthetic build failure',
        provenance:'incomplete',retired_count:0,transfer_count:0,mmio_count:0,cycles:0,termination:null,mailbox:null,
        first_conflict:null,failure_signature:null,observation_sha256:null,program_hashes:{[emptyProgram]:hash('')}})
      add(c.case+'/'+emptyProgram,'',c)
      continue
    }
    for (const k of programFiles) add(c.case+'/'+k,'synthetic',c)
    for (const [k,v] of Object.entries(texts)) if (!k.includes('/') && k !== 'harness.py') add(c.case+'/'+k,v,c)
    add(c.case+'/registers.h',texts[header(c.case)],c)
    add(c.case+'/original-bad-registers.h',texts[header('bad')],c)
    add(c.case+'/observation.json',JSON.stringify(observation),c)
    if (c.case.startsWith('candidate')) add(c.case+'/candidate.diff',plan.candidate_diff,c)
  }
  add('report.json',JSON.stringify({...j,schema_version:'firmware.study-report.v1',job_id:j.id,profile:plan}))
  add('manifest.json',JSON.stringify({schema_version:'firmware.study-manifest.v1',job_id:j.id,version_id:j.version_id,artifacts:j.artifacts}))
  add('export.zip','synthetic archive')
  return j
}
function projection(j:Job,c:Slot):Projection {
  const {events,transfers} = raw(c.case)
  const provenance = {source_sha256:sha,location:'bytes'}
  const memory = events.filter(e => e.rvfi_mem_rmask || e.rvfi_mem_wmask)
  const matched = transfers.filter(t => !t.instruction).map((t,i) => ({t,e:memory[i]})).filter(({t}) => t.address < 0x80000000)
  const disassembly = [...new Map(events.map(e => [e.rvfi_pc_rdata,e])).values()].map(e => ({
    address:e.rvfi_pc_rdata,encoding:e.rvfi_insn,width_bits:32,mnemonic:e.rvfi_mem_wmask ? 'sw':'insn',operands:'',provenance,
  }))
  return {schema_version:'firmware.study-projection.v1',job_id:j.id,case:c.case,attempt_id:c.attempt_id,
    report_sha256:file(j,'report.json').sha256,first_conflict:c.summary!.first_conflict,transfers,disassembly,
    elf:{schema_version:'firmware.elf32.v1',entry:0x80000000,machine:243,elf_type:2,byte_order:'little',flags:0,provenance,
      load_segments:[{offset:4096,virtual_address:0x80000000,physical_address:0x80000000,file_size:248,memory_size:248,flags:5,file_sha256:sha}]},
    timing:{release_cycle:5,first_fetch_cycle:7,first_retirement_cycle:11,stall_cycles:[]},
    environment:{versions:{compiler:'synthetic'},binary_hashes:{gcc:sha},packages_sha256:sha},
    retirements:{start_order:0,end_order:17,total:events.length,rows:events.slice(0,17)},
    mmio:matched.map(({t,e},i) => ({
      ...t,mmio_sequence:i,order:e.rvfi_order,retirement_cycle:e.cycle,pc:e.rvfi_pc_rdata,encoding:e.rvfi_insn,
      effective_address:t.address+Number(i === 5),width_bits:i === 5 ? 8:32,expected_address:0x40000000+[0,0,4,4,8,8,8,12,12][i],
      expected_strobes:[15,0,15,0,15,2,0,15,0][i],
      expected_data:[0x11223344,0x11223344,0x55667788,0x55667788,0xaabbccdd,0x1100,0xaabb11dd,0x13579bdf,0x13579bdf][i],
      model_before:i === 5 ? 0xaabbccdd:t.write_strobes ? 0:t.read_data,
      model_after:i === 5 ? 0xaabb11dd:t.write_strobes ? t.write_data:t.read_data,
      source:i === 3 ? 'independent_probe.S':'main.c',line:[13,14,15,8,18,19,20,21,22][i],
      header_line:[2,2,3,null,4,4,4,5,5][i],rtl_line:17+(t.address-0x40000000)/4,
    }))}
}
type Options = {jobs?:Job[];restored?:boolean;low?:boolean;corruptPreview?:boolean;lost?:boolean;revoked?:boolean;corruptFile?:string;selection?:string}
function setup(options:Options={}) {
  vi.stubGlobal('crypto',webcrypto)
  vi.stubGlobal('Blob',NodeBlob)
  const workspace = options.restored ? 'restored':origin.workspace_id
  const caps = options.restored ? 'disabled':'ready'
  const session = {...origin,workspace_id:workspace,state:'ready',paired:true,csrf_token:'test',display_name:'Firmware MMIO studies',
    checked_at:now,expires_at:now+1800,capabilities:{data:'ready',queue:caps,export:caps,simulation:caps}}
  const jobs = options.jobs ?? []
  const profile = ():Profile => ({...origin,workspace_id:workspace,profile:plan,source_workspace_id:origin.workspace_id,
    revision:jobs.length,ready:!options.restored && !options.low && !jobs.some(live),reason:null,
    capacity:{available_mib:options.low ? 500:5000,required_mib:4096,reason:options.low ? 'Insufficient memory':null}})
  for (const [key,value] of Object.entries({workspace,generation:'1',release:origin.release_id,profile:'firmware'})) {
    const meta = document.createElement('meta')
    meta.name = 'veriforge-'+key;meta.content = value;document.head.appendChild(meta)
  }
  let paired = false
  const writes:{url:string;body:unknown}[] = []
  const tab = 'f'.repeat(43)
  vi.stubGlobal('fetch',vi.fn(async (url:string,init:RequestInit) => {
    const headers = new Headers(init.headers)
    if (url === '/api/runtime/status') return Response.json(options.revoked ? {...session,state:'withdrawn'} :
      paired ? session : {...session,state:'unpaired',paired:false})
    if (url === '/api/runtime/pair') {paired = true;return Response.json({...session,tab_proof:tab})}
    expect(headers.get('X-VF-Tab')).toBe(tab)
    const j = jobs.find(j => url.includes('/jobs/'+j.id))!
    if (init.method === 'POST') {
      expect(headers.get('Idempotency-Key')).toMatch(/^[a-f0-9-]{36}$/)
      expect(headers.get('X-CSRF-Token')).toBe('test')
      const body = JSON.parse(String(init.body))
      writes.push({url,body})
      const parent = jobs.find(k => k.id === body.parent_job_id)
      if (url.endsWith('/preview')) {
        const bound = {...origin,revision:jobs.length,profile:plan,operation:body.operation,parent:parent ? parentOf(parent):null,
          case_order:parent ? orders.validate:orders.reproduce,job_seconds:parent ? 960:420,settle_seconds:60}
        return Response.json({...profile(),...bound,preview_sha256:options.corruptPreview ? sha:hash(canonical(bound))})
      }
      if (url.endsWith('/cancel')) {
        Object.assign(j,{status:'cancelled',finished_at:now})
        j.events.push({kind:'cancelled',revision:++j.revision,created_at:now,case:null,reason:null})
        return Response.json(j)
      }
      if (url.endsWith('/reviews')) {
        j.events.push({kind:'reviewed',revision:++j.revision,created_at:now,case:null,reason:body.decision})
        j.reviews.push({...body,id:'review-'+j.revision,revision:j.revision,created_at:now,generation:'1'})
        return Response.json(j)
      }
      const next = job(parent,false)
      next.preview_sha256 = body.preview_sha256
      jobs.unshift(next)
      if (options.lost) throw new DOMException('lost','TimeoutError')
      return Response.json(next)
    }
    if (url === '/api/firmware/profile') return Response.json(profile())
    const page = url.match(/^\/api\/firmware\/jobs\?(?:before=(\d+)&)?limit=5$/)
    if (page) {
      const start = page[1] ? Math.max(0,jobs.length-Number(page[1])+1):0
      const items = jobs.slice(start,start+5)
      const end = start+items.length
      return Response.json({revision:jobs.length,items,next_before:end < jobs.length ? jobs.length-end+1:null})
    }
    if (!j) return new Response(null,{status:404})
    if (url.endsWith(j.id)) return Response.json(j)
    const match = url.match(/cases\/([^/]+)\/projection\?order=0&radius=16/)
    if (match) return Response.json(projection(j,j.cases.find(c => c.case === match[1])!))
    const item = j.artifacts.find(a => url.endsWith('/report') ? a.path === 'report.json':url.endsWith('/export') ?
      a.path === 'export.zip':url.endsWith('/'+a.id+'/download'))!
    const mime = item.path.endsWith('.json') ? 'application/json':item.path.endsWith('.zip') ? 'application/zip':'application/octet-stream'
    return new Response(options.corruptFile === item.path ? 'changed':records.get(item.id),{headers:{
      'Content-Length':String(item.size),'Content-Type':mime,'Content-Disposition':'attachment; filename="'+item.path.replaceAll('/','__')+'"',
      'X-Content-SHA256':item.sha256}})
  }))
  if (jobs.length) history.replaceState(null,'','#workspace='+workspace+'&id='+jobs[0].id+(options.selection ?? ''))
  render(<FirmwareWorkbench/>)
  return writes
}
afterEach(() => {
  cleanup();vi.unstubAllGlobals();sessionStorage.clear();localStorage.clear();records.clear()
  document.head.querySelectorAll('meta[name^="veriforge-"]').forEach(n => n.remove())
  history.replaceState(null,'','/')
})
const wait = {timeout:7000}
async function click(name:string) {
  const button = await screen.findByRole('button',{name},wait)
  await waitFor(() => expect(button).toBeEnabled(),wait)
  button.focus()
  fireEvent.click(button)
}
async function pair() {
  fireEvent.change(await screen.findByLabelText('Pairing code',{},wait),{target:{value:'12345678'}})
  await click('Pair browser')
}
async function tab(name:string) {fireEvent.click(await screen.findByRole('tab',{name},wait))}
async function planA() {
  await pair()
  await click('PicoRV32 · RV32I · STATUS offset')
  await click('Review reproduction')
}
it('binds reproduction, supports decline and confirms cancellation separately',async () => {
  const writes = setup()
  await planA()
  await click('Decline')
  expect(screen.getByRole('button',{name:'Review reproduction'})).toHaveFocus()
  expect(writes).toEqual([{url:'/api/firmware/preview',body:{revision:0,operation:'reproduce'}}])
  await click('Review reproduction')
  await click('Approve reproduction')
  await click('Cancel job')
  fireEvent.keyDown(await screen.findByRole('dialog',{},wait),{key:'Escape'})
  expect(screen.getByRole('button',{name:'Cancel job'})).toHaveFocus()
  await click('Cancel job')
  await click('Confirm cancellation')
  expect(await screen.findByText(/Cancellation settled/,{},wait)).toBeInTheDocument()
  expect(writes).toHaveLength(4)
})
it.each(['corruptPreview','lost'] as const)('requires fresh history after %s and never retries approval',async kind => {
  const writes = setup({[kind]:true})
  await planA()
  if (kind === 'lost') await click('Approve reproduction')
  await screen.findByText(/acknowledgment could not be verified/,{},wait)
  await click('Reload history')
  expect(await screen.findByRole('heading',{name:'Investigations'},wait)).toBeInTheDocument()
  expect(writes).toHaveLength(kind === 'lost' ? 2:1)
})
it('retains stale content until reconciliation, closes a preview and removes all data on revocation',async () => {
  const options:Options = {}
  const writes = setup(options)
  await planA()
  await screen.findByRole('dialog',{},wait)
  fireEvent(window,new Event('offline'))
  await screen.findByText(/Cached data is stale/,{},wait)
  expect(screen.getByRole('button',{name:'Review reproduction'})).toBeDisabled()
  expect(screen.queryByRole('dialog')).toBeNull()
  await click('Reconnect')
  await waitFor(() => expect(screen.getByRole('button',{name:'Review reproduction'})).toBeEnabled(),wait)
  options.revoked = true
  fireEvent(window,new Event('focus'))
  await screen.findByText(/Access withdrawn/,{},wait)
  expect(document.body).not.toHaveTextContent('fw_test')
  expect(sessionStorage.getItem('veriforge.firmware.'+JSON.stringify([origin.workspace_id,'1',origin.release_id]))).toBeNull()
  expect(writes).toHaveLength(1)
})
it('pins validation to A2 and preserves the report on decline',async () => {
  const a = job()
  const writes = setup({jobs:[a]})
  await pair()
  await click('Review correction')
  await click('Decline')
  expect(writes).toHaveLength(1)
  await click('Review correction')
  await click('Approve validation')
  await screen.findByRole('heading',{name:'B · Validation'},wait)
  expect(writes[2].body).toEqual({revision:1,operation:'validate',parent_job_id:a.id,parent_version_id:a.version_id,preview_sha256:expect.any(String)})
})
function past(id:string):Job {
  return {...job(undefined,false),id,status:'cancelled',finished_at:now}
}
it('polls the active job without rereading history and refreshes admission at settlement',async () => {
  const active = job(undefined,false)
  const writes = setup({jobs:[active]})
  await pair()
  await screen.findByRole('button',{name:'Cancel job'},wait)
  await click('History')
  const count = (path:string) => vi.mocked(fetch).mock.calls.filter(([url]) => url === '/api/firmware/'+path).length
  await waitFor(() => expect(count('jobs/job-a')).toBeGreaterThan(1),wait)
  expect(count('jobs?limit=5')).toBe(1)
  Object.assign(active,{status:'cancelled',finished_at:now})
  await waitFor(() => expect(screen.getByRole('contentinfo')).toHaveTextContent('Execution enabled'),wait)
  expect(count('jobs?limit=5')).toBeGreaterThan(1)
  expect(writes).toHaveLength(0)
})
it('opens off-page parents, pages older jobs and resets to newest after changes',async () => {
  const a = job(), b = job(a)
  const jobs = [b,...Array.from({length:9},(_,i) => past('past-'+i)),a]
  const writes = setup({jobs})
  await pair()
  await tab('Repair')
  await screen.findByText(/5 cycles earlier/,{},wait)
  expect(fetch).toHaveBeenCalledWith('/api/firmware/jobs/job-a',expect.anything())
  await click('History')
  await click('Older studies')
  await screen.findByText(/6–10 of 11/,{},wait)
  await click('Older studies')
  await screen.findByText(/11–11 of 11/,{},wait)
  fireEvent.click(within(screen.getByRole('main')).getByRole('button',{name:/job-a/}))
  await screen.findByRole('heading',{name:'A · Reproduction'},wait)
  await tab('Evidence')
  await screen.findByRole('button',{name:'Download report'},wait)
  await click('History')
  await click('Older studies')
  await screen.findByText(/6–10 of 11/,{},wait)
  await click('Newer studies')
  await screen.findByText(/1–5 of 11/,{},wait)
  await click('Older studies')
  await screen.findByText(/6–10 of 11/,{},wait)
  jobs.unshift(past('newest'))
  await click('Refresh')
  await screen.findByText(/1–5 of 12/,{},wait)
  expect(writes).toHaveLength(0)
},30000)
it('uses measured coordinates, raw source and byte-lane comparison, switches replay parents and appends human reviews',async () => {
  const a = job(), b = job(a)
  const writes = setup({jobs:[b,a]})
  await pair()
  await tab('Repair')
  await screen.findByText(/5 cycles earlier/,{},wait)
  await click('Compare MMIO 5 DATA byte write')
  expect(screen.getAllByText('Not reached').length).toBeGreaterThan(0)
  expect(document.body).toHaveTextContent('0xaabb11dd')
  await click('Retirement order')
  expect(document.body).toHaveTextContent('34 / 142')
  await tab('Replays')
  await click('Corrected')
  expect(screen.getByRole('tabpanel')).toHaveTextContent('Saved correction')
  await click('Inspect saved correction')
  await click('STATUS_ADDR')
  expect(document.querySelector('mark')).toHaveTextContent('#define STATUS_ADDR 0x40000004u')
  await click('RTL decode')
  expect(document.querySelector('mark')).toHaveTextContent("32'h40000004")
  await tab('Overview')
  for (const name of ['Defer','Reject','Accept']) {
    await click(name)
    await click('Record '+name.toLowerCase())
    expect(await screen.findByText('Recorded · '+name,{},wait)).toBeInTheDocument()
  }
  expect(writes.map(w => w.body)).toEqual(['defer','reject','accept'].map((decision,i) => ({revision:i+1,version_id:b.version_id,decision})))
},30000)
it('opens recorded observations read-only, follows source links, cycles, retirement and sealed ELF bytes',async () => {
  const writes = setup({jobs:[job()],restored:true})
  await pair()
  await click('First wrong transfer')
  expect(location.hash).toContain('version=job-a-version')
  await click('main.c · line 15')
  expect(document.querySelector('mark')).toHaveTextContent('*status = 0x55667788u')
  await click('Raw cycles')
  expect(screen.getByRole('region',{name:'Raw cycles'})).toHaveTextContent('0x40000008')
  await click('Retirement order')
  expect(screen.getByRole('region',{name:'Retirement order'})).toHaveTextContent('0x800000a0')
  await click('MMIO')
  const selected = screen.getByRole('button',{name:/MMIO 2, cycle 95/})
  fireEvent.keyDown(selected,{key:'ArrowRight'})
  await click('independent_probe.S · line 8')
  expect(document.querySelector('mark')).toHaveTextContent('lw a0, 4(t0)')
  await click('Disassembly')
  await click('Inspect selected file')
  await screen.findByRole('region',{name:'Hexadecimal bytes'},wait)
  await tab('Evidence')
  expect(await screen.findByRole('button',{name:'Download ZIP'},wait)).toBeEnabled()
  expect(screen.queryByRole('button',{name:'Review correction'})).toBeNull()
  await click('Switch to dark theme')
  expect(document.querySelector('[data-theme=dark]')).toBeTruthy()
  expect(writes).toEqual([])
},30000)
it('preserves history when capacity is low and refuses a changed report',async () => {
  setup({jobs:[job()],low:true,corruptFile:'report.json'})
  await pair()
  await screen.findByText(/response does not match/,{},wait)
  expect(screen.getByRole('button',{name:'Review correction'})).toBeDisabled()
  await click('PicoRV32 profile')
  expect(screen.getByRole('button',{name:'Review reproduction'})).toBeDisabled()
  expect(document.body).toHaveTextContent('500 MiB available')
})
it.each(['&case=candidate','&version=other','&case=bad&case=control'])('rejects a crossed or ambiguous selection %s',async selection => {
  const writes = setup({jobs:[job()],selection})
  await pair()
  await screen.findByText(/link does not match/,{},wait)
  expect(screen.queryByRole('tab',{name:'Transfers'})).toBeNull()
  expect(writes).toHaveLength(0)
})
it('does not save changed artifact bytes or queue a replacement job',async () => {
  const writes = setup({jobs:[job()],selection:'&case=bad&panel=Program',corruptFile:'bad/firmware.elf'})
  await pair()
  await click('Download firmware.elf')
  await screen.findByText(/Download blocked/,{},wait)
  expect(writes).toHaveLength(0)
})
it.each(['main.o','firmware.elf','firmware.bin'])('shows a verified empty %s from a failed build without a byte cursor',async name => {
  const writes = setup({jobs:[job(undefined,true,name)],selection:'&case=bad&panel=Evidence'})
  await pair()
  await click('Inspect bytes')
  await screen.findByText(/SHA-256 verified · Empty file/,{},wait)
  expect(screen.queryByLabelText('Byte offset')).toBeNull()
  expect(screen.queryByRole('region',{name:'Hexadecimal bytes'})).toBeNull()
  expect(screen.getByRole('button',{name:'Download selected file'})).toBeEnabled()
  await click('Close preview')
  expect(writes).toHaveLength(0)
})
it('withholds verdicts for timeouts and damaged publications',async () => {
  const a = job(undefined,false)
  Object.assign(a,{status:'timed_out',finished_at:now})
  const writes = setup({jobs:[a]})
  await pair()
  await screen.findByText(/time limit expired/,{},wait)
  Object.assign(a,{status:'completed',integrity:'damaged'})
  await click('Refresh')
  await screen.findByText(/Evidence failed verification/,{},wait)
  expect(screen.queryByRole('tab',{name:'Evidence'})).toBeNull()
  expect(writes).toHaveLength(0)
})
it('refuses crossed versions, forged byte effects and mismatched retirement rows',() => {
  const a = job(), b = job(a)
  const candidate = b.cases[1]
  const p = projection(b,candidate)
  const assembleTrace = () => assemble(p,raw('candidate'),b,candidate,plan)
  expect(assembleTrace().mmio[5].model_after).toBe(0xaabb11dd)
  p.mmio[5].model_after = 0
  expect(assembleTrace).toThrow()
  p.mmio[5].model_after = 0xaabb11dd
  p.retirements.rows[0].rvfi_order = 1
  expect(assembleTrace).toThrow()
  b.cases[4].parent_attempt_id = a.cases[1].attempt_id
  expect(() => checkJob(b,origin.workspace_id)).toThrow()
})
