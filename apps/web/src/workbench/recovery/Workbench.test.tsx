import { webcrypto } from 'node:crypto'
import { afterEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { forgetPairing } from '../execution/api'
import { expand } from '../execution/model'
import type { Operation, Project } from '../execution/model'
import { RecoveryWorkbench } from './Workbench'
import { checkCase, permitted } from './model'
import type { Detail, RecoveryCase, Snapshot } from './model'

const sha = 'a'.repeat(64)
const release = 'sha256:' + sha
const id = '12345678-0000-4000-8000-123456789012'
const binding = {workspace_id:'1'.repeat(32),generation:'2'.repeat(32),mode:'drill' as const}
const operations:Operation[] = [{op:'reset',cycles:1},{op:'idle',cycles:17}]
const stimulus = expand(operations)
const preview:Project = {
  id:'fifo_reset_bug', name:'Reset defect', adapter_id:'rtl.fifo.v1',
  plan:{experiment_id:'fifo-directed-v1',fixture_id:'fifo_reset_bug',contract_id:'fifo-v1',
    parameters:{depth:4,width:8}, budget:{max_cycles:100,max_artifact_bytes:10485760,wall_time_seconds:120},operations},
  identity:{source_hash:sha,checker_hash:sha,contract_hash:sha,experiment_hash:sha},
  stimulus_sha256:sha,stimulus_size:100,canonical_sha256:sha,source_file_hash:sha,driver_hash:sha,runner_hash:sha,stimulus,
  expected:stimulus.map((s,cycle) => ({cycle,operation_index:s.operation_index,accepted_read:false,accepted_write:false,
    data:0,empty:true,full:false})),
}

function initial():Snapshot {
  const now = Math.floor(Date.now()/1000)
  const roles = Object.fromEntries(['db','api','worker','simulator','broker'].map((name,i) => [name,{
    id:String(i+1).padStart(12,'0'),status:'running',cpu_percent:0.5,memory_bytes:4096,
    processes:[{pid:100+i,ppid:1,name}],
  }]))
  const broker = {queued:0,started:0,workers:1,finished:0,failed:0}
  return {
    readiness:{...binding,case_id:id,compute:true,restored:false,checked_at:now,
      health:{worker:true,simulator:true,queue:true,export:true},capacity:{},versions:{},
      observed:{...binding,checked_at:now,ready:true,reason:null,roles,disk_free_bytes:12*2**30,
        memory_available_bytes:4*2**30,versions:{app:'synthetic'},broker}},
    record:{...binding,id,version:0,state:'fresh',preview,original:null,replacement:null,export:null,
      quarantine:null,report_ready:false,actions:['submit'],events:[],epoch_now:now,expires_at:null,
      comparison:null,outcome:'inconclusive'},
  }
}

function original(status:string):Detail {
  const stamp = new Date().toISOString()
  return {...preview,id:'campaign-a',project_id:preview.id,execution_status:status,verdict:null,
    source_attempt_id:null,created_at:stamp,updated_at:stamp,heartbeat_at:null,publication:false,
    attempts:[{id:'attempt-a',execution_status:status,experiment_record_id:'experiment-a',verdict:null,result:null}],
    release_id:release,events:[],comparison:null,replay_ready:false,replay_reason:null,contract_snapshot:{}}
}

function held(record:RecoveryCase) {
  Object.assign(record,{state:'held',version:1,original:original('queued'),actions:['cancel'],
    events:[{sequence:1,actor:'api',action:'submit',generation:binding.generation,created_at:new Date().toISOString()}]})
}

function quarantined() {
  const data = initial()
  held(data.record)
  Object.assign(data.record,{state:'reconciled',original:original('interrupted'),actions:[],
    quarantine:{receipt_sha256:sha,files:Array.from({length:14},(_,i) => ({path:'synthetic-'+i,size:i,sha256:sha}))}})
  return data
}

async function open(data:Snapshot, loseReply=false) {
  vi.stubGlobal('crypto',webcrypto)
  for (const [key,value] of Object.entries({workspace:binding.workspace_id,generation:binding.generation,profile:'recovery',release})) {
    const tag = document.createElement('meta')
    tag.name = 'veriforge-' + key
    tag.content = value
    document.head.appendChild(tag)
  }
  const scope = {...binding,display_name:'Synthetic recovery',release_id:release,checked_at:data.record.epoch_now,
    expires_at:data.record.epoch_now+600,capabilities:{data:'ready',simulation:'ready',queue:'ready',export:'ready'}}
  let paired = false
  const writes:RequestInit[] = []
  const tab = 'x'.repeat(43)
  vi.stubGlobal('fetch',vi.fn(async (url:string,init:RequestInit) => {
    const ready = {...scope,paired:true,csrf_token:'test-only',state:'ready'}
    if (url.endsWith('/runtime/status')) return Response.json(paired ? ready : {...scope,paired:false,state:'unpaired'})
    if (url.endsWith('/runtime/pair')) {paired = true;return Response.json({...ready,tab_proof:tab})}
    const headers = new Headers(init.headers)
    expect(headers.get('X-VF-Tab')).toBe(tab)
    if (url === '/api/recovery/readiness') return Response.json(data.readiness)
    const path = '/api/recovery/cases/' + id
    if (url === path) return Response.json(data.record)
    if (init.method === 'POST') writes.push(init)
    if (url === path + '/submit') {
      held(data.record)
      return loseReply ? new Response(null,{status:503}) : Response.json({case_id:id,action:'submit',version:1})
    }
    throw new Error('Unexpected route')
  }))
  render(<RecoveryWorkbench/>)
  fireEvent.change(await screen.findByLabelText('Pairing code'),{target:{value:'01234567'}})
  fireEvent.click(screen.getByRole('button',{name:'Pair browser'}))
  await screen.findByRole('heading',{name:'Attempt timeline'})
  return writes
}

afterEach(() => {
  cleanup()
  forgetPairing()
  vi.unstubAllGlobals()
  document.head.querySelectorAll('meta[name^="veriforge-"]').forEach(element => element.remove())
  sessionStorage.clear()
  localStorage.clear()
})

it('defaults to decline, confirms only the reviewed version and holds dispatch for the console', async () => {
  const writes = await open(initial())
  const queue = screen.getByRole('button',{name:'Queue original'})
  fireEvent.click(queue)
  const decline = screen.getByRole('button',{name:'Decline'})
  expect(decline).toHaveFocus()
  fireEvent.click(decline)
  expect(writes).toHaveLength(0)
  fireEvent.click(queue)
  fireEvent.click(screen.getByRole('button',{name:'Confirm queue original'}))
  await screen.findByRole('heading',{name:'Waiting for interruption approval'})
  expect(writes).toHaveLength(1)
  const headers = new Headers(writes[0].headers)
  expect(headers.get('X-CSRF-Token')).toBe('test-only')
  expect(headers.get('Idempotency-Key')).toMatch(/^[0-9a-f-]{36}$/)
  expect(JSON.parse(String(writes[0].body))).toEqual({workspace_id:binding.workspace_id,generation:binding.generation,version:0})
  expect(screen.getByRole('button',{name:'Cancel queued study'})).toBeEnabled()
  expect(screen.queryByRole('button',{name:/Interrupt|Run replacement|Prepare evidence ZIP/})).toBeNull()
})

it('reads the case again at confirmation and refuses a change in another tab', async () => {
  const data = initial()
  const writes = await open(data)
  fireEvent.click(screen.getByRole('button',{name:'Queue original'}))
  held(data.record)
  fireEvent.click(screen.getByRole('button',{name:'Confirm queue original'}))
  expect(await screen.findByRole('alert')).toHaveTextContent('The case changed')
  expect(writes).toHaveLength(0)
})

it('never automatically resubmits after a lost acknowledgement or reconnect', async () => {
  const writes = await open(initial(),true)
  fireEvent.click(screen.getByRole('button',{name:'Queue original'}))
  fireEvent.click(screen.getByRole('button',{name:'Confirm queue original'}))
  expect(await screen.findByRole('alert')).toHaveTextContent('Acknowledgement uncertain')
  fireEvent(window,new Event('offline'))
  expect(await screen.findByRole('heading',{name:'Reconnect required'})).toBeInTheDocument()
  expect(screen.getByText(/Last verified/)).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button',{name:'Reconnect'}))
  await screen.findByRole('heading',{name:'Waiting for interruption approval'})
  expect(writes).toHaveLength(1)
})

it('keeps restored quarantine metadata visible with no possible action on the original', async () => {
  const data = quarantined()
  Object.assign(data.readiness,{compute:false,restored:true,observed:null})
  const writes = await open(data)
  const inventory = screen.getByRole('region',{name:'Quarantine inventory'})
  expect(within(inventory).getAllByRole('rowheader')).toHaveLength(14)
  expect(screen.getByText('Restored · Read-only')).toBeInTheDocument()
  expect(screen.queryByRole('button',{name:/Download|Replay|Queue original|Cancel|Run replacement|Prepare evidence ZIP/})).toBeNull()
  fireEvent.click(screen.getByRole('button',{name:'Trace'}))
  expect(screen.getByText(/No published samples/)).toBeInTheDocument()
  expect(writes).toHaveLength(0)
})

it('holds admission with stale health, an expired grant or contradictory lineage', () => {
  const data = initial()
  data.readiness.observed!.checked_at -= 31
  expect(permitted(data,'submit')).toBe(false)
  const next = quarantined()
  Object.assign(next.record,{state:'authorized',actions:['replacement'],expires_at:next.record.epoch_now+60})
  expect(permitted(next,'replacement')).toBe(true)
  next.record.expires_at = next.record.epoch_now
  expect(permitted(next,'replacement')).toBe(false)
  const {record,readiness} = next
  expect(() => checkCase({...record,replacement:original('queued')},readiness)).toThrow()
  expect(() => checkCase({...record,generation:'wrong'},readiness)).toThrow()
  expect(() => checkCase({...record,outcome:'verified'},readiness)).toThrow()
  record.original!.publication = true
  expect(() => checkCase(record,readiness)).toThrow()
})
