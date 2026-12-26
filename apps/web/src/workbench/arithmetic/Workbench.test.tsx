// Synthetic API and runner records. No simulator, model or browser is started.
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { onlineManager } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import { webcrypto } from 'node:crypto'
import { ArithmeticWorkbench } from './Workbench'
import { checkDetail, checkMeasurements, checker, contract, corrected, cases, expand, hashText, original, plans, signature, sourceHash, sorted, suite } from './model'
import type { Detail, Plan } from './model'
import { checkJob, checkedReport } from './api'
import { path } from './Pipeline'
import type { Client } from '../execution/api'

const source = readFileSync('../../targets/arithmetic/multiplier.sv','utf8').replaceAll('\r\n','\n')
const h = 'a'.repeat(64)
const release = 'sha256:'+h
const now = new Date().toISOString()
const tab = 'z'.repeat(43)
const reset = {op:'reset',cycles:1} as const
const idle = (cycles:number) => ({op:'idle',cycles} as const)
const mul = (a:number,b:number) => ({op:'multiply',a,b} as const)
const operations:Plan['operations'] = [reset,mul(0,255),mul(1,255),idle(1),mul(255,255),idle(2),mul(255,2),
  {op:'cycle',reset:true,valid:true,a:255,b:255},idle(3),mul(255,1),idle(2)]
const allOperations:Plan['operations'][] = [
  operations,operations,operations.map(op => 'a' in op ? {...op,a:op.a^1}:op),[...operations,idle(1)],
  [reset,mul(0,255),mul(255,255),idle(2)],[reset,mul(255,1),reset,idle(3)],
]
const failure = {failure_class:'arithmetic.product',requirement_id:'ARITH_PRODUCT',first_cycle:6,
  expected:'65025',observed:'1',signature_hash:signature}

async function detail(ordinal=0):Promise<Detail> {
  const i = Math.max(0,ordinal-1), fixture = i ? corrected:original
  const plan:Plan = {budget:{max_cycles:10000,max_artifact_bytes:10485760,wall_time_seconds:30},seed:0,
    experiment_id:i < 2 ? 'arithmetic-directed':'repair-'+cases[i][1],fixture_id:fixture,
    objective_ids:['ARITH_PRODUCT','ARITH_LATENCY','ARITH_RESET'],adapter:'rtl.arithmetic.v1',
    schema_version:'arithmetic.v1',target:'arithmetic',contract_id:'unsigned-multiplier-v1',
    parameters:{latency:2,width:8},operations:allOperations[i]}
  const stimulus = expand(plan.operations)
  const expected = stimulus.map(({operation_index,reset},cycle) => {
    const input = stimulus[cycle-2]
    const valid = !!input?.valid && !input.reset && !stimulus[cycle-1].reset && !reset
    return {operation_index,cycle,valid,reset,product:valid ? input.a*input.b:reset ? 0:null}
  })
  const observed = expected.map(({cycle,valid,product}) => ({cycle,valid,product:cycle === 6 && !i ? 1 : product ?? 0}))
  const identity = {experiment_hash:plans[i],source_hash:sourceHash(fixture),checker_hash:checker,contract_hash:contract}
  const verdict = i ? 'pass_within_scope':'design_mismatch'
  const result = {identity:{...identity,environment_hash:h},attempt_id:'attempt-'+String(ordinal).repeat(32),
    execution_status:'completed',verdict,failure_signature:i ? null:failure,tool_versions:[],requirement_coverage:[],
    usage:{cycles:stimulus.length,wall_time_seconds:1,artifact_bytes:500},uncertainties:[]}
  return {source,source_file_hash:await hashText(source),variant:i ? 0:2,identity,cycle_count:stimulus.length,expected,observed,stimulus,
    stimulus_sha256:await hashText(sorted(stimulus)),stimulus_size:sorted(stimulus).length,applied_cycles_sha256:h,
    plan,plan_hash:plans[i],id:'campaign-'+ordinal,project_id:fixture,driver_hash:h,job_hash:h,runner_hash:h,
    execution_status:'completed',verdict,attempts:[{id:'db-'+ordinal,experiment_record_id:'record-'+ordinal,created_at:now,
      execution_status:'completed',verdict,result}],source_attempt_id:null,created_at:now,updated_at:now,
    release_id:release,evidence_unavailable:false,comparison:null,replay_ready:true,replay_reason:null,repair_ready:!ordinal,
    ordinal:ordinal || null,job_id:ordinal ? 'repair':null,original_attempt_id:ordinal ? 'db-0':null,contract_snapshot:{}}
}

beforeEach(() => {
  vi.stubGlobal('crypto',webcrypto)
  for (const [key,value] of Object.entries({workspace:'lab',generation:'1',profile:'arithmetic',release})) {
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

it('binds all six plans and 72 edge slots, ignores invalid bits, detects malformed observations and respects reset',async () => {
  const all = await Promise.all(cases.map((_,i) => detail(i+1)))
  expect(all.reduce((count,c) => count+c.cycle_count,0)).toBe(72)
  for (const c of all) await checkDetail(c)
  const c = all[0]
  expect(path(c,6)).toEqual({start:4,end:6,reset:undefined})
  expect(path(c,8)).toEqual({start:7,end:8,reset:8})
  expect(path(all[5],1)).toEqual({start:1,end:2,reset:2})
  c.observed![5].product = 65535
  checkMeasurements(c)
  for (const edit of [{cycle:2},{valid:1},{product:65536},{product:true},{valid:true}]) {
    const changed = structuredClone(c)
    Object.assign(changed.observed![5],edit)
    expect(() => checkMeasurements(changed)).toThrow()
  }
  c.observed!.pop()
  expect(() => checkMeasurements(c)).toThrow()
  await expect(checkDetail(all[1],undefined,'foreign')).rejects.toThrow()
  await expect(checkDetail({...all[1],source:'changed'})).rejects.toThrow()
})

async function observedJob() {
  const rows = await Promise.all(Array.from({length:7},(_,i) => detail(i)))
  const [parent,...checks] = rows
  const provenance = {schema_version:'candidate.provenance.v1',recommendation_origin:'curated_catalog',
    materialization:'curated_fixture_selection',authorship_claim:'curated_source_not_generated_patch',
    assertion_basis:'controller_supplied_record',proposal_id:null,proposal_sha256:null,external_reference_id:null,model_call:null}
  const job = {job_id:'repair',kind:'candidate',original_attempt_id:'db-0',original_result_hash:h,
    request_hash:h,policy_hash:h,suite_hash:suite,provenance,candidate_fixture_id:corrected,execution_status:'completed',
    reason:'validated_under_checks',cleanup_status:'worker_finalized_external_cleanup_unverified',
    limits:{max_cases:6,max_wall_seconds:1800,max_total_cycles:10000,max_reserved_artifact_bytes:60*1048576},
    max_attempts:6,version:8,best_case_id:null,active_case_id:null,reserved_cycles:72,reserved_artifact_bytes:60*1048576,
    created_at:now,updated_at:now,deadline_at:now,decisions:[],report_ready:true,report_hash:h,
    cases:checks.map((c,i) => ({case_id:'case-'+i,ordinal:i+1,role:cases[i][0],label:cases[i][1],plan:c.plan,
      plan_hash:c.plan_hash,result:c.attempts[0].result,result_hash:h,attempt_id:c.attempts[0].id,campaign_id:c.id,
      experiment_id:c.attempts[0].experiment_record_id,status:'completed',execution_status:'completed',
      execution_lease:'lease-'+i,design_verdict:c.verdict,accepted_progress:false}))}
  const [original_result,original_replay,witness,...others] = rows.map(r => r.attempts[0].result!)
  const reviewSource = (c:Detail) => ({fixture_id:c.project_id,file_sha256:c.source_file_hash,
    source_identity_sha256:c.identity.source_hash,size_bytes:source.length,curated_variant:c.variant})
  const source_review = {original_attempt_id:original_result.attempt_id,candidate_attempt_id:witness.attempt_id,
    checker_sha256:checker,contract_sha256:contract,provenance,original_source:reviewSource(parent),candidate_source:reviewSource(checks[1]),
    source_bytes_changed:false,configuration_changed:true,unified_source_diff:'',unified_configuration_diff:'MUTANT 2 → 0'}
  const validation = {original_result,original_replay,witness,neighbors:others.slice(0,2),regressions:others.slice(2),
    neighboring_plan_count:2,regression_plan_count:2,status:job.reason,provenance,candidate_fixture_id:corrected,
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

it.each([false,true])('pairs and opens the verified report after one authorization, lost acknowledgment = %s',{timeout:25000},async lost => {
  const {rows,job,wrapper} = await observedJob()
  const [parent,...children] = rows
  const draft = {...parent,attempts:[],execution_status:'draft',verdict:null,observed:null,repair_ready:false,replay_ready:false}
  let paired=false,saved=false,started=0,jobs=0,decision=false
  const scope = {workspace_id:'lab',display_name:'Arithmetic studies',generation:'1',release_id:release,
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
  const click = async (name:string|RegExp) => fireEvent.click(await screen.findByRole('button',{name},{timeout:4000}))
  render(<ArithmeticWorkbench/>)
  fireEvent.change(await screen.findByLabelText('Pairing code'),{target:{value:'12345678'}})
  await click('Pair browser')
  fireEvent.click((await screen.findAllByRole('button',{name:'New investigation'}))[0])
  const save = await screen.findByRole('button',{name:'Save draft'})
  await waitFor(() => expect(save).toBeEnabled(),{timeout:4000})
  fireEvent.click(save)
  await screen.findByRole('button',{name:'Run original'})
  expect(started).toBe(0)
  await click('Run original')
  const fault = await screen.findByRole('button',{name:/^Edge 6, mismatch/})
  expect(fault).toHaveAttribute('aria-pressed','true')
  fireEvent.keyDown(fault,{key:'ArrowLeft'})
  expect(screen.getByRole('button',{name:/^Edge 5,/})).toHaveAttribute('aria-pressed','true')
  await click('Review correction')
  expect(jobs).toBe(0)
  await click('Authorize six checks')
  await click('Open report')
  await click('Accept configuration')
  await click('Confirm acceptance')
  await screen.findByText(/^Accepted ·/)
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
  await screen.findByText(/^Accepted ·/,{},{timeout:4000})
  expect(location.hash).toContain('job=repair')
  expect(mutations).toHaveLength(4)
})
