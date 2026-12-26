// Wire and rendering tests only. The saved hosted inputs and control samples
// feed synthetic API records. These tests never start a simulator.
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { onlineManager, QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import { webcrypto } from 'node:crypto'
import { AxiLiteWorkbench } from './Workbench'
import { Investigation } from './Investigation'
import { checkDetail, checkMeasurements, checker, contract, corrected, cases, harness, hashText, original, plans, sourceHash, sorted, suite } from './model'
import type { Detail, Pin, Plan } from './model'
import { checkJob, checkedReport } from './api'
import { ledger } from './ledger'
import { Compare, sampled } from './Evidence'
import { Workspace } from './context'
import type { Desk } from './context'
import type { Client } from '../execution/api'

const h = 'a'.repeat(64)
const release = 'sha256:'+h
const now = new Date().toISOString()
const tab = 'z'.repeat(43)
const recorded = (name:string,study='strobe') => JSON.parse(readFileSync(
  '../../docs/evidence/axi/2026-10-30/application/'+study+'-attempt/'+name+'.json','utf8'))

async function detail(ordinal=0):Promise<Detail> {
  const i = Math.max(0,ordinal-1), fixture = i ? corrected:original
  const source = readFileSync('../../targets/axi_lite/registers.sv','utf8').replaceAll('\r\n','\n')
  const parent:Plan = recorded('experiment')
  const inputs = parent.cycles
  const stimulus = [inputs,inputs,inputs.map(s => ({...s,w_data:(s.w_data^1)>>>0})),[...inputs,inputs[1]],
    ...['order','response','control'].map(study => (recorded('experiment',study) as Plan).cycles)][i]
  const plan:Plan = {...parent,fixture_id:fixture,experiment_id:i < 2 ? parent.experiment_id:'repair-'+cases[i][1],cycles:stimulus}
  const history:Pin[] = recorded('observed',i === 6 ? 'control':'strobe').observations
  const word = [0xAABBCCDD,0x11BB33DD,0x11BB33DC,0x11BB33DD,0x11223344,37,0][i]
  const observed = stimulus.map((_,k):Pin => {
    if (i === 6) return history[k]
    if (!i) return history[k]
    const read = i === 4 ? 9:7
    return {...history[1],cycle:k,b_valid:i === 4 ? k === 4:i === 5 ? k >= 3 && k <= 5:k === 3 || k === 5,
      r_valid:k === read,r_data:k === read ? word:0}
  })
  const identity = {experiment_hash:plans[i],source_hash:sourceHash(fixture),checker_hash:checker,contract_hash:contract}
  const verdict = i ? 'pass_within_scope':'design_mismatch'
  const check = !i ? recorded('check') : {schema_version:'axi_lite.check.v1',verdict,failure:null,
    checked_cycles:stimulus.length,registers:[word,0,0,0],uncertainties:[]}
  const result = {identity:{...identity,environment_hash:h},attempt_id:'attempt-'+String(ordinal).repeat(32),
    execution_status:'completed',verdict,failure_signature:i ? null:recorded('result').failure_signature,tool_versions:[],requirement_coverage:[],
    usage:{cycles:stimulus.length,wall_time_seconds:1,artifact_bytes:500},uncertainties:[]}
  const bytes = await hashText(sorted(stimulus))
  return {source,source_file_hash:await hashText(source),variant:i ? 0:2,identity,cycle_count:stimulus.length,check,observed,stimulus,
    stimulus_sha256:bytes,stimulus_size:sorted(stimulus).length,applied_cycles_sha256:bytes,
    plan,plan_hash:plans[i],id:'campaign-'+ordinal,project_id:fixture,...harness,
    execution_status:'completed',verdict,attempts:[{id:'db-'+ordinal,experiment_record_id:'record-'+ordinal,created_at:now,
      execution_status:'completed',verdict,result}],source_attempt_id:null,created_at:now,updated_at:now,
    release_id:release,evidence_state:'verified',evidence_unavailable:false,comparison:null,replay_ready:true,replay_reason:null,repair_ready:!ordinal,
    ordinal:ordinal || null,job_id:ordinal ? 'repair':null,original_attempt_id:ordinal ? 'db-0':null,contract_snapshot:recorded('contract')}
}

beforeEach(() => {
  vi.stubGlobal('crypto',webcrypto)
  for (const [key,value] of Object.entries({workspace:'lab',generation:'1',profile:'axi_lite',release})) {
    const tag = document.createElement('meta')
    tag.name = 'veriforge-'+key
    tag.content = value
    document.head.appendChild(tag)
  }
})
afterEach(() => {
  cleanup()
  onlineManager.setOnline(true)
  vi.unstubAllGlobals()
  document.head.querySelectorAll('meta[name^="veriforge-"]').forEach(x => x.remove())
  localStorage.clear()
  sessionStorage.clear()
  history.replaceState(null,'','/')
})


it.each([
  ['missing','Published evidence is missing'],
  ['damaged','Evidence verification failed'],
  ['unpublished','Partial output may be quarantined'],
] as const)('blocks stale evidence actions and explains %s output',{timeout:20000},async (state,advice) => {
  const c = await detail()
  const status = state === 'unpublished' ? 'interrupted':'completed'
  Object.assign(c,{evidence_state:state,evidence_unavailable:true,observed:null,check:null,repair_ready:false,replay_ready:false,
    execution_status:status,verdict:status === 'completed' ? c.verdict:null})
  Object.assign(c.attempts[0],{execution_status:status,verdict:c.verdict,result:null})
  expect(() => checkMeasurements({...c,replay_ready:true})).toThrow()
  expect(() => checkMeasurements({...c,evidence_unavailable:false})).toThrow()
  const client = new QueryClient({defaultOptions:{queries:{retry:false,gcTime:0}}})
  const api = {read:vi.fn(async () => c),events:async () => []}
  const scope = {release_id:release,capabilities:{queue:'ready',simulation:'ready'}}
  render(<QueryClientProvider client={client}>
    <Workspace.Provider value={{api,client,records:[c],scope} as unknown as Desk}>
      <Investigation page={{id:c.id,attempt:c.attempts[0].id,panel:'Evidence'}}/>
    </Workspace.Provider>
  </QueryClientProvider>)
  expect(await screen.findByRole('alert',{},{timeout:10000})).toHaveTextContent(advice)
  expect(screen.getByRole('tab',{name:'Events'})).toHaveAttribute('aria-selected','true')
  expect(screen.queryByRole('tab',{name:/Timing|Compare|Evidence/})).toBeNull()
  expect(screen.queryByRole('button',{name:/Duplicate|Replay|Review correction|Download/})).toBeNull()
  expect(api.read).toHaveBeenCalledTimes(1)
})

it.each([false,true])('checks the simulator release even when native environment hashes match, claimed same environment = %s',
  {timeout:20000},async claimed => {
    const current = await detail()
    const previous = {...await detail(1),release_id:'sha256:'+'b'.repeat(64),ordinal:null,job_id:null,original_attempt_id:null}
    const api = {
      read:async () => previous,
      compare:async () => ({
        first_id:'db-0',second_id:'db-1',first_difference:null,status:'different',exact_replay:false,reproduced:false,
        same_check:true,same_vcd_samples:true,same_trace:true,same_signature:true,same_stimulus:true,
        same_release:false,same_environment:claimed,same_tools:true,same_plan:true,same_source:true,same_checker:true,same_contract:true,
      }),
    }
    const client = new QueryClient({defaultOptions:{queries:{retry:false,gcTime:0}}})
    render(<QueryClientProvider client={client}>
      <Workspace.Provider value={{api,records:[current,previous]} as unknown as Desk}>
        <Compare c={current}/>
      </Workspace.Provider>
    </QueryClientProvider>)
    fireEvent.change(screen.getByLabelText('Compare with'),{target:{value:'db-1'}})
    if (claimed) {
      expect(await screen.findByRole('alert',{},{timeout:10000})).toHaveTextContent('does not match the selected record')
    } else {
      await screen.findByRole('heading',{name:'Different'},{timeout:10000})
      expect(screen.getByText('Environment · Changed')).toBeInTheDocument()
      expect(screen.getByText('Release · Changed')).toBeInTheDocument()
      expect(screen.getByText('Tools · Same')).toBeInTheDocument()
    }
  })

it('binds the seven exact plans and explains both write orders, stalls, read-before-write and reset',async () => {
  const all = await Promise.all(cases.map((_,i) => detail(i+1)))
  for (const c of all) await checkDetail(c)
  expect(all.reduce((count,c) => count+c.cycle_count,0)).toBe(204)
  const {transactions,rows} = ledger(all[6])
  expect(transactions[0]).toMatchObject({aw:2,w:4,end:5})
  expect(transactions[1]).toMatchObject({aw:8,w:6,end:9})
  expect(rows[110].registers[3]).toBe(37)
  expect(rows[113].response).toMatchObject({data:0,request:{stalls:[111,112],end:113}})
  expect(rows[116].response?.data).toBe(37)
  expect(rows[139].active.map(t => t.reset)).toEqual([139,139])
  expect(rows[148].reads).toEqual([0,0,0,0])
  expect(ledger(all[5]).transactions[0]).toMatchObject({stalls:[3,4],end:5})
  expect(sampled(all[0]).trim().split('\r\n').at(-1)).toMatch(/^8,.*,0$/)
})

it('preserves the unchecked tail, rejects shifted and malformed rows, altered plans and changed signatures',async () => {
  const c = await detail()
  await checkDetail(c)
  for (const patch of [{cycle:4},{r_data:4294967296},{b_valid:0},{unknown:0}]) {
    const changed = structuredClone(c)
    Object.assign(changed.observed![8],patch)
    expect(() => checkMeasurements(changed)).toThrow()
  }
  const changed = structuredClone(c)
  changed.plan.cycles[2].w_strb = 0
  await expect(checkDetail(changed)).rejects.toThrow()
  await expect(checkDetail({...c,source:c.source+' '})).rejects.toThrow()
  c.attempts[0].result!.failure_signature!.first_cycle = 6
  expect(() => checkMeasurements(c)).toThrow()
})

async function observedJob() {
  const rows = await Promise.all(Array.from({length:8},(_,i) => detail(i)))
  const [parent,...checks] = rows
  const provenance = {schema_version:'candidate.provenance.v1',recommendation_origin:'curated_catalog',
    materialization:'curated_fixture_selection',authorship_claim:'curated_source_not_generated_patch',
    assertion_basis:'controller_supplied_record',proposal_id:null,proposal_sha256:null,external_reference_id:null,model_call:null}
  const job = {job_id:'repair',kind:'candidate',original_attempt_id:'db-0',original_result_hash:h,
    request_hash:h,policy_hash:h,suite_hash:suite,provenance,candidate_fixture_id:corrected,execution_status:'completed',
    reason:'validated_under_checks',cleanup_status:'worker_finalized_external_cleanup_unverified',
    limits:{max_cases:7,max_wall_seconds:2100,max_total_cycles:204,max_reserved_artifact_bytes:28*1048576},
    max_attempts:7,version:8,best_case_id:null,active_case_id:null,reserved_cycles:204,reserved_artifact_bytes:28*1048576,
    created_at:now,updated_at:now,deadline_at:now,decisions:[],report_ready:true,report_hash:h,
    cases:checks.map((c,i) => ({case_id:'case-'+i,ordinal:i+1,role:cases[i][0],label:cases[i][1],plan:c.plan,
      plan_hash:c.plan_hash,result:c.attempts[0].result,result_hash:h,attempt_id:c.attempts[0].id,campaign_id:c.id,
      experiment_id:c.attempts[0].experiment_record_id,status:'completed',execution_status:'completed',
      execution_lease:'lease-'+i,design_verdict:c.verdict,accepted_progress:false}))}
  const [original_result,original_replay,witness,...others] = rows.map(r => r.attempts[0].result!)
  const reviewSource = (c:Detail) => ({fixture_id:c.project_id,file_sha256:c.source_file_hash,
    source_identity_sha256:c.identity.source_hash,size_bytes:parent.source.length,curated_variant:c.variant})
  const source_review = {original_attempt_id:original_result.attempt_id,candidate_attempt_id:witness.attempt_id,
    checker_sha256:checker,contract_sha256:contract,provenance,original_source:reviewSource(parent),candidate_source:reviewSource(checks[1]),
    source_bytes_changed:false,configuration_changed:true,unified_source_diff:'',unified_configuration_diff:'MUTANT 2 → 0'}
  const validation = {original_result,original_replay,witness,neighbors:others.slice(0,2),regressions:others.slice(2),
    neighboring_plan_count:2,regression_plan_count:3,status:job.reason,provenance,candidate_fixture_id:corrected,
    candidate_experiments:checks.slice(1).map(c => c.plan),source_review,source_review_status:'available',source_review_sha256:h}
  const report = {...job,schema_version:'repair.report.v1',original_plan:parent.plan,original_result,
    original_identity:original_result.identity,claim:'validation_under_exact_recorded_checks',physical_cleanup_verified:false,
    operational_acceptance:false,family_candidate_report:{schema_version:'family.candidate-report.v1',suite_sha256:suite,
      suite:{schema_version:'family.validation-suite.v1',adapter_id:parent.plan.adapter,checker_sha256:checker,
        contract_sha256:contract,cases:job.cases.slice(1)},validation}}
  const canonical_json = sorted(report)
  job.report_hash = await hashText(canonical_json)
  return {rows,job,wrapper:{canonical_json,report,sha256:job.report_hash}}
}

it('validates canonical bytes and distinct runner and database identities before allowing a human decision',async () => {
  const {rows,job,wrapper} = await observedJob()
  const status = checkJob(job,'db-0','repair')
  const api = {read:async (url:string) => url.endsWith('/report') ? wrapper : rows.find(c => url.endsWith(c.attempts[0].id))} as unknown as Client
  const get = () => checkedReport(api,status,new AbortController().signal)
  expect((await get()).candidate?.status).toBe('validated_under_checks')
  wrapper.canonical_json += ' '
  await expect(get()).rejects.toThrow()
  wrapper.canonical_json = wrapper.canonical_json.trim()
  rows[2] = {...rows[2],original_attempt_id:'unrelated'}
  await expect(get()).rejects.toThrow()
  expect(() => checkJob({...job,cases:job.cases.slice(0,5)},'db-0')).toThrow()
})

it.each([false,true])('pairs and opens the verified report after one authorization, lost acknowledgment = %s',{timeout:50000},async lost => {
  const {rows,job,wrapper} = await observedJob()
  const [parent,...children] = rows
  const draft = {...parent,attempts:[],execution_status:'draft',verdict:null,observed:null,check:null,evidence_state:'none',repair_ready:false,replay_ready:false}
  let paired=false,saved=false,started=0,jobs=0,decision=false
  const scope = {workspace_id:'lab',display_name:'AXI-Lite studies',generation:'1',release_id:release,
    expires_at:Math.floor(Date.now()/1000)+3600,checked_at:Math.floor(Date.now()/1000),capabilities:{data:'ready',simulation:'ready',queue:'ready',export:'ready'}}
  const mutations:string[] = []
  const previews = children.map((c,i) => ({...c,role:cases[i][0],label:cases[i][1]}))
  const link = {job_id:job.job_id,execution_status:'completed',reason:job.reason,report_ready:true}
  const status = () => ({...job,decisions:decision ? [{created_at:now,decision:'accept',report_hash:job.report_hash}]:[]})
  vi.stubGlobal('fetch',vi.fn(async (url:string,init:RequestInit) => {
    const headers = new Headers(init.headers)
    const ready = {...scope,paired:true,csrf_token:'test-only',state:'ready'}
    if (url.endsWith('/runtime/status')) return Response.json(paired ? ready : {...scope,paired:false,state:'unpaired'})
    if (url.endsWith('/runtime/pair')) {paired=true;return Response.json({...ready,tab_proof:tab})}
    expect(headers.get('X-VF-Tab')).toBe(tab)
    if (init.method === 'POST') {
      expect(headers.get('X-CSRF-Token')).toBe('test-only')
      expect(headers.get('Idempotency-Key')).toMatch(/^[0-9a-f-]{36}$/)
      mutations.push(url)
    }
    if (url === '/api/contracts/axil-registers-v1') return Response.json(parent.contract_snapshot)
    if (url === '/api/projects') return Response.json({items:[parent,children[1]].map(c => ({...c,id:c.project_id,adapter_id:c.plan.adapter}))})
    if (url.startsWith('/api/campaigns?')) return Response.json({items:saved ? [started ? {...parent,jobs:jobs ? [link]:[]} : draft]:[],total:+saved})
    if (url === '/api/campaigns') {saved=true;return Response.json(draft,{status:201})}
    if (url === '/api/campaigns/campaign-0/start') {started++;return Response.json(parent)}
    if (url === '/api/attempts/db-0/repairs/preview') return Response.json({...job,confirmation:h,release_id:release,cases:previews})
    if (url === '/api/attempts/db-0/repairs') {
      if (init.method === 'GET') return Response.json({items:jobs ? [status()]:[]})
      expect(headers.get('X-VF-Confirmation')).toBe(h)
      expect(JSON.parse(String(init.body))).toEqual({kind:'candidate',candidate_fixture_id:corrected})
      jobs++
      if (lost) throw Object.assign(new Error('Lost acknowledgment'), {name:'TimeoutError'})
      return Response.json(status(),{status:202})
    }
    if (url === '/api/repairs/repair') return Response.json(status())
    if (url === '/api/repairs/repair/report') return Response.json(wrapper)
    if (url === '/api/repairs/repair/decision') {
      expect(JSON.parse(String(init.body))).toEqual({decision:'accept',report_hash:job.report_hash})
      decision=true
      return Response.json(status())
    }
    for (const c of rows) {
      if (url === '/api/campaigns/'+c.id || url === '/api/attempts/'+c.attempts[0].id) return Response.json(started ? c:draft)
    }
    throw new Error('Unexpected route '+url)
  }))
  const click = async (name:string|RegExp) => fireEvent.click(await screen.findByRole('button',{name},{timeout:10000}))
  render(<AxiLiteWorkbench/>)
  fireEvent.change(await screen.findByLabelText('Pairing code',{},{timeout:10000}),{target:{value:'12345678'}})
  await click('Pair browser')
  fireEvent.click((await screen.findAllByRole('button',{name:'New investigation'},{timeout:10000}))[0])
  const save = await screen.findByRole('button',{name:'Save draft'},{timeout:10000})
  await waitFor(() => expect(save).toBeEnabled(),{timeout:10000})
  fireEvent.click(save)
  await screen.findByRole('button',{name:'Run original'},{timeout:10000})
  expect(started).toBe(0)
  await click('Run original')
  const fault = await screen.findByRole('button',{name:/^Edge 7, Finding/},{timeout:10000})
  expect(fault).toHaveAttribute('aria-pressed','true')
  expect(screen.getByText('Bytes 3 and 1 changed with strobes clear.')).toBeInTheDocument()
  fireEvent.keyDown(fault,{key:'ArrowLeft'})
  expect(screen.getByRole('button',{name:/^Edge 6,/})).toHaveAttribute('aria-pressed','true')
  await click('Set cursor B')
  await click('Bookmark edge')
  await click('View transactions')
  await click('W 4')
  expect(screen.getByRole('button',{name:/^Edge 4,/})).toHaveAttribute('aria-pressed','true')
  await click('Review correction')
  expect(jobs).toBe(0)
  await click('Authorize seven checks')
  await click('Open report')
  await click('Accept configuration')
  await click('Confirm acceptance')
  await screen.findByText(/^Accepted ·/,{},{timeout:10000})
  expect(started).toBe(1)
  expect(jobs).toBe(1)
  expect(mutations).toHaveLength(4)
  expect(location.hash).toContain('job=repair')
  if (lost) return
  fireEvent(window,new Event('offline'))
  await screen.findByText('Reconnect required')
  expect(screen.queryByRole('button',{name:'Accept configuration'})).not.toBeInTheDocument()
  // The online event can occur between query provider mounts.
  onlineManager.setOnline(false)
  await click('Reconnect')
  await screen.findByText(/^Accepted ·/,{},{timeout:10000})
  expect(location.hash).toContain('job=repair')
  expect(mutations).toHaveLength(4)
})
