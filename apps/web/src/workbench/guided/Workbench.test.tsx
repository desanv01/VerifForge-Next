import { createHash, webcrypto } from 'node:crypto'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { GuidedWorkbench } from './Workbench'
import { checkPreview, report } from './api'
import { Client } from '../execution/api'
import { expand } from '../execution/model'
import type { Scope } from '../execution/model'
import { checkInvestigation, occupancy, question } from './model'
import type { Call, Cycle, Investigation, Preview, Proposal, Run, Usage } from './model'
import { metered } from './Usage'

const hash = (data:string) => createHash('sha256').update(data).digest('hex')
const sha = hash('synthetic only')
const id = 'aaaaaaaa-0000-4000-8000-000000000001'
const release = 'sha256:'+sha
const now = Math.floor(Date.now()/1000)
const scope:Scope = {
  state:'ready',workspace_id:'guided-test',generation:'1',display_name:'Guided FIFO studies',release_id:release,
  expires_at:now+600,checked_at:now,paired:true,csrf_token:'test-csrf',reason:null,
  capabilities:{data:'ready',simulation:'ready',queue:'ready',export:'ready'},
}
const blank:Investigation = {id,question,project_id:'fifo_reset_bug',mode:'rehearsal',revision:1,workspace_id:scope.workspace_id,
  release_id:release,generation:'1',created_at:now,expires_at:now+600,calls:[],proposals:[],feedback:null,runs:[],events:[],
  report_sha256:null,report_size:null}
const zero:Cycle = {op:'cycle',write:false,read:false,reset:false,value:0}
const rows = [{...zero,reset:true},{...zero,write:true,value:42},{...zero,reset:true,write:true,read:true},zero]
const p:Proposal = {id:'proposal',call_id:'call',round:1,operations:rows,origin:'model',seed:2,parent_id:null,
  plan_sha256:sha,stimulus_sha256:sha,created_at:now,occupancy:[0,1,0,0]}
const payload = JSON.stringify({model:'deepseek-flash',max_tokens:1536,stream:false,thinking:{type:'disabled'},
  response_format:{type:'json_object'},messages:[{role:'system',content:'synthetic'},{role:'user',content:JSON.stringify({question})}]})
const preview:Preview = {payload,model:'deepseek-flash',destination:'https://api.deepseek.com/chat/completions',
  bytes:payload.length,sha256:hash(payload),schema_sha256:sha,prompt_sha256:hash('synthetic'),context_sha256:hash(JSON.stringify({question})),
  reservation:{prompt_tokens:8192,completion_tokens:1536,peak_usd:'0.0043008',tariff:'synthetic'}}
const usage:Usage = {prompt_tokens:10,completion_tokens:10,total_tokens:20,prompt_cache_hit_tokens:3,prompt_cache_miss_tokens:7,
  known:true,overrun:false,peak_usd:'0.000014118',off_peak_usd:'0.000007059',invoice_usd:null,calculated_usd:null,
  period:'unknown',time_basis:'provider_created_utc',tariff:'synthetic'}
const call:Call = {id:'call',state:'accepted',preview,sha256:preview.sha256,round:1,identity:null,reason:null,usage,
  created_at:now,expires_at:now+300,feedback_id:null,feedback_sha256:null,response_sha256:sha}
const proposed = {...blank,calls:[call],proposals:[p],revision:3}
const run:Run = {id:'run',kind:'original',proposal_id:p.id,campaign_id:'campaign',attempt_id:'attempt',execution_status:'completed',
  verdict:'pass_within_scope',created_at:now,evidence_unavailable:false}
const checked:Investigation = {...proposed,revision:5,runs:[run],feedback:{id:'proof',sha256:sha,attempt_id:run.attempt_id,
  created_at:now,data:{operations:rows,execution_status:'completed',verdict:'pass_within_scope',
    coverage:{cycles:4,occupied_reset:1},first_difference:null}}}
const feedbackBody = JSON.stringify({question,checked:checked.feedback!.data,evidence:['E1']})
const followPayload = JSON.stringify({...JSON.parse(payload),messages:[
  {role:'system',content:'synthetic'},{role:'user',content:feedbackBody}]})
const followPreview = {...preview,payload:followPayload,bytes:followPayload.length,sha256:hash(followPayload),context_sha256:hash(feedbackBody)}
const second = {...p,id:'follow-up',round:2,call_id:'next',operations:rows.map((r,i) => i === 1 ? {...r,value:24} : r)}
const finished:Investigation = {...checked,calls:[call,{...call,id:'next',round:2,feedback_id:'proof',feedback_sha256:sha}],
  proposals:[p,second],revision:7,report_sha256:sha,report_size:10}
const stimulus = expand(rows)
const project = (fixture:string) => ({id:fixture,adapter_id:'rtl.fifo.v1',stimulus,stimulus_size:100,stimulus_sha256:sha,
  plan:{experiment_id:'test',fixture_id:fixture,contract_id:'fifo-v1',parameters:{depth:4,width:8},operations:rows},
  identity:{source_hash:sha,checker_hash:sha,contract_hash:sha,experiment_hash:sha},
  expected:rows.map((_,i) => ({cycle:i,operation_index:i,accepted_read:false,accepted_write:false,data:0,empty:true,full:false}))})
const base = '/api/guided/investigations'
function setup(study?:Investigation,readOnly=false) {
  vi.stubGlobal('crypto',webcrypto)
  for (const [key,value] of Object.entries({workspace:scope.workspace_id,generation:'1',profile:'guided',release})) {
    const tag = document.createElement('meta')
    tag.name = 'veriforge-'+key;tag.content = value;document.head.appendChild(tag)
  }
  let paired = false
  const writes:{url:string;body:Record<string,unknown>}[] = []
  const tab = 'x'.repeat(43)
  const db = {study,conflict:false}
  vi.stubGlobal('fetch',vi.fn(async (url:string,init:RequestInit) => {
    const headers = new Headers(init.headers)
    const ready = readOnly ? {...scope,capabilities:{data:'ready',queue:'disabled',simulation:'disabled',export:'disabled'}} : scope
    if (url === '/api/runtime/status') return Response.json(paired ? ready : {...scope,state:'unpaired',paired:false})
    if (url === '/api/runtime/pair') {paired = true; return Response.json({...ready,tab_proof:tab})}
    expect(headers.get('X-VF-Tab')).toBe(tab)
    if (url === '/api/projects') return Response.json({items:[project('fifo_correct'),project('fifo_reset_bug')]})
    if (url === base && init.method === 'GET') return Response.json({items:db.study ? [db.study] : [],mode:'rehearsal',
      remaining:2-(db.study?.calls.length ?? 0),held:false})
    if (url.startsWith('/api/campaigns?')) return Response.json({items:[],total:0})
    if (url.endsWith('/events?after=0')) return Response.json({campaign_id:'campaign',items:[]})
    if (url === '/api/campaigns/campaign') return Response.json({...project('fifo_reset_bug'),id:'campaign',project_id:'fifo_reset_bug',
      execution_status:'running',attempts:[{id:'attempt'}],source_attempt_id:null,release_id:release,
      replay_ready:db.study?.runs[0]?.execution_status === 'completed',updated_at:new Date().toISOString()})
    if (url === '/api/campaigns/child') return Response.json({...project('fifo_reset_bug'),id:'child',project_id:'fifo_reset_bug',
      execution_status:'queued',attempts:[{id:'child-attempt'}],source_attempt_id:'attempt',release_id:release,updated_at:new Date().toISOString()})
    expect(init.method).toBe('POST')
    expect(headers.get('X-CSRF-Token')).toBe(scope.csrf_token)
    expect(headers.get('Idempotency-Key')).toMatch(/^[a-f0-9-]{36}$/)
    const body = JSON.parse(String(init.body))
    writes.push({url,body})
    if (db.conflict) return new Response(null,{status:409})
    if (url === base) db.study = blank
    else if (url.endsWith('/preview')) return Response.json(body.round === 2 ? followPreview : preview)
    else if (url.endsWith('/calls') && body.round === 2) db.study = {...checked,revision:6,calls:[call,
      {...call,id:'next',round:2,state:'pending',feedback_id:'proof',feedback_sha256:sha,usage:null,preview:followPreview,sha256:followPreview.sha256}]}
    else if (url.endsWith('/calls')) db.study = {...blank,revision:2,calls:[{...call,state:'pending',usage:null}]}
    else if (url.endsWith('/run')) db.study = {...proposed,revision:4,runs:[{...run,execution_status:'running',verdict:null}]}
    else if (url.endsWith('/replay')) db.study = {...finished,revision:8,runs:[run,{...run,id:'replay',attempt_id:'child-attempt',
      campaign_id:'child',kind:'replay',execution_status:'queued',verdict:null}]}
    else throw new Error('Unexpected path')
    return Response.json(db.study)
  }))
  if (study) history.replaceState(null,'','#workspace=guided-test&investigation='+study.id)
  render(<GuidedWorkbench/>)
  return {db,writes}
}
const button = (name:string|RegExp) => screen.getByRole('button',{name})
async function click(name:string|RegExp) {
  const el = await screen.findByRole('button',{name})
  await waitFor(() => expect(el).toBeEnabled())
  fireEvent.click(el)
}
async function pair() {
  fireEvent.change(await screen.findByLabelText('Pairing code'),{target:{value:'12345678'}})
  await click('Pair browser')
  await screen.findByText('Rehearsal · Synthetic provider')
}
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  sessionStorage.clear()
  localStorage.clear()
  history.replaceState(null,'','/')
  document.head.querySelectorAll('meta[name^="veriforge-"]').forEach(tag => tag.remove())
})

it('pairs privately, creates a local question, declines a preview and reserves only the reviewed body',async () => {
  const {writes} = setup()
  await pair()
  fireEvent.click(screen.getAllByRole('button',{name:'New investigation'})[0])
  fireEvent.keyDown(screen.getByLabelText('Investigation question'),{key:'Enter'})
  expect(writes).toHaveLength(0)
  await click('Save investigation')
  const consent = await screen.findByRole('checkbox',{name:/reviewed this context/})
  await waitFor(() => expect(consent).toBeEnabled())
  fireEvent.click(consent)
  await click('Preview request')
  await screen.findByText(payload)
  await click('Decline')
  expect(writes.map(w => w.url)).toEqual([base,base+'/'+id+'/preview'])
  expect(screen.queryByText(payload)).toBeNull()
  fireEvent.click(consent)
  await click('Preview request')
  await click('Request proposal 1')
  await screen.findByText(/Match the request ID/)
  expect(writes.at(-1)).toEqual({url:base+'/'+id+'/calls',body:{round:1,revision:1,sha256:preview.sha256}})
  expect(JSON.stringify(localStorage)).not.toContain(question)
  expect(JSON.stringify(sessionStorage)).not.toContain(question)
})

it('preserves an invalid edit in memory across disconnect and refuses stale submissions',async () => {
  const {writes,db} = setup(proposed)
  await pair()
  await click('Edit cycles')
  fireEvent.change(screen.getByLabelText('Input cycle 1'),{target:{value:'256'}})
  expect(button('Validate and save revision')).toBeDisabled()
  fireEvent(window,new Event('offline'))
  expect(await screen.findByText(/Unsent edits are held/)).toBeInTheDocument()
  expect(screen.queryByLabelText('Input cycle 1')).toBeNull()
  await click('Reconnect')
  expect(await screen.findByLabelText('Input cycle 1')).toHaveValue('256')
  fireEvent.change(screen.getByLabelText('Input cycle 1'),{target:{value:'21'}})
  expect(screen.getByText(/1 changed cycle/)).toBeInTheDocument()
  db.conflict = true
  db.study = {...proposed,revision:4}
  await click('Validate and save revision')
  await screen.findByText(/older revision/)
  expect(button('Validate and save revision')).toBeDisabled()
  expect(writes).toHaveLength(1)
})

it('keeps confirmation reversible by keyboard and starts only the selected first-round plan',async () => {
  const {writes} = setup(proposed)
  await pair()
  const review = button('Review execution')
  review.focus()
  fireEvent.click(review)
  fireEvent.keyDown(screen.getByRole('dialog'),{key:'Escape'})
  expect(review).toHaveFocus()
  expect(writes).toHaveLength(0)
  await click('Review execution')
  await click('Approve this version and run')
  await screen.findByText('Execution history')
  expect(writes).toEqual([{url:base+'/'+id+'/run',body:{revision:3,proposal_id:p.id,plan_sha256:p.plan_sha256}}])
  expect(screen.queryByRole('button',{name:'Edit and run'})).toBeNull()
})

it('reopens both saved responses in history with no model or replay authority',async () => {
  const {writes} = setup(finished,true)
  await pair()
  await screen.findByText('Proposed · never run')
  expect(screen.getAllByText('Saved request and response receipt')).toHaveLength(2)
  expect(button('Replay exact stimulus')).toBeDisabled()
  expect(screen.queryByText('Review execution')).toBeNull()
  expect(screen.queryByText('Preview checked feedback')).toBeNull()
  await click('Switch to dark theme')
  expect(button('Switch to light theme')).toBeInTheDocument()
  expect(writes).toHaveLength(0)
})

it('binds request 2 to checked feedback with a fresh, separate decision',async () => {
  const {writes} = setup(checked)
  await pair()
  fireEvent.click(screen.getByRole('checkbox',{name:/reviewed this context/}))
  await click('Preview checked feedback')
  expect(await screen.findByText(followPayload)).toBeInTheDocument()
  expect(writes).toHaveLength(1)
  await click('Request proposal 2')
  await screen.findByText(/Match the request ID/)
  expect(writes.at(-1)?.body).toEqual({round:2,revision:5,feedback_id:'proof',feedback_sha256:sha,sha256:followPreview.sha256})
  await expect(checkPreview(followPreview,blank)).rejects.toThrow()
})

it('creates a replay only from the executed first proposal, with no model action',async () => {
  const {writes} = setup(finished)
  await pair()
  await click('Replay exact stimulus')
  expect(writes).toHaveLength(0)
  await click('Confirm replay')
  await screen.findByText('Execution history')
  expect(writes).toEqual([{url:base+'/'+id+'/replay',body:{revision:7,attempt_id:run.attempt_id,plan_sha256:p.plan_sha256}}])
})

it('rejects changed preview bytes, wrong links, contradictory usage and second-round attempts',async () => {
  vi.stubGlobal('crypto',webcrypto)
  await expect(checkPreview({...preview,payload:payload+' '})).rejects.toThrow()
  await expect(checkPreview({...preview,destination:'https://example.invalid/'})).rejects.toThrow()
  expect(() => checkInvestigation({...finished,runs:[{...run,proposal_id:second.id}]})).toThrow()
  expect(() => checkInvestigation({...checked,feedback:{...checked.feedback!,attempt_id:'other'}})).toThrow()
  expect(metered({...usage,prompt_cache_hit_tokens:2})).toBe(false)
  const inputOnly = {...usage,completion_tokens:0,total_tokens:10}
  expect(metered(inputOnly)).toBe(false)
  expect(metered(inputOnly,false)).toBe(true)
  expect(metered({...inputOnly,known:false},false)).toBe(false)
  expect(occupancy(rows)).toEqual(p.occupancy)
})

it('blocks tampered report bytes even if the response declares the selected digest',async () => {
  vi.stubGlobal('crypto',webcrypto)
  vi.stubGlobal('fetch',async () => new Response('0123456789',{headers:{
    'Content-Type':'application/json','Content-Length':'10','X-Content-SHA256':sha,'Content-Disposition':'attachment; filename="guided-'+id+'.json"',
  }}))
  const signal = new AbortController().signal
  const api = new Client(scope,signal,vi.fn())
  await expect(report(api,finished,signal)).rejects.toThrow()
})

it('checks the selected revision and lineage even for a self-consistent report digest',async () => {
  vi.stubGlobal('crypto',webcrypto)
  vi.stubGlobal('Blob',(await import('node:buffer')).Blob)
  const raw = JSON.stringify({schema:'guided-report.v1',investigation:finished,checked:[{}]})
  const selected = {...finished,report_sha256:hash(raw),report_size:raw.length}
  vi.stubGlobal('fetch',async () => new Response(raw,{headers:{
    'Content-Type':'application/json','Content-Length':String(raw.length),'X-Content-SHA256':hash(raw),'Content-Disposition':'attachment; filename="guided-'+id+'.json"',
  }}))
  const signal = new AbortController().signal
  const api = new Client(scope,signal,vi.fn())
  expect((await report(api,selected,signal)).size).toBe(raw.length)
  await expect(report(api,{...selected,revision:8},signal)).rejects.toThrow()
  await expect(report(api,{...selected,id:'other'},signal)).rejects.toThrow()
})
