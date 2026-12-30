import { webcrypto } from 'node:crypto'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { forgetPairing } from '../execution/api'
import { VivadoWorkbench } from './Workbench'
import { checkReport, permitted } from './model'
import type { Report, Snapshot, Study, Vendor } from './model'
import { Comparison } from './Comparison'
import { History } from './History'

const sha = 'a'.repeat(64)
const workspace = '1'.repeat(32)
const generation = '2'.repeat(32)
const release = 'sha256:'+sha
const id = '10000000-0000-4000-8000-123456789012'
const attempt = '20000000-0000-4000-8000-123456789012'
const project:Snapshot['project'] = {
  profile:'public_reset_synthetic_reports.v1',functional_top:'vf_reset',tool:'synthetic',part:'xc7a200tsbg484-1',
  top:'exercise3_nexys_video_top',clock:'sys_clk_pin',clock_period_ns:10,diff:'public diff',
  checker_sha256:sha,diff_sha256:sha,original_sha256:sha,candidate_sha256:sha,xdc_sha256:sha,requirements_sha256:sha,
}
function initial(writable=true):Snapshot {
  return {workspace_id:workspace,ready:writable,writable,blocked:['Missing authority'],project,studies:[{
    id,version:0,status:'idle',attempt_id:null,attempts:[],events:[],files:[],export:null,report:null,decision:null,next_stage:'original',
  }]}
}

function queue(s:Study) {
  s.status = 'queued'
  s.next_stage = null
  s.attempt_id = attempt
  s.version = 1
  s.events = [{action:'approve',at:new Date().toISOString(),attempt_id:attempt,seq:1}]
  s.attempts = [{id:attempt,stage:'original',status:'queued',started_at:null,heartbeat_at:null,finished_at:null}]
}

async function open(r:Snapshot,lost=false) {
  vi.stubGlobal('crypto',webcrypto)
  for (const [key,value] of Object.entries({workspace,generation,release,profile:'vivado'})) {
    const tag = document.createElement('meta')
    tag.name = 'veriforge-'+key
    tag.content = value
    document.head.appendChild(tag)
  }
  const now = Math.floor(Date.now()/1000)
  const scope = {
    workspace_id:workspace,generation,release_id:release,display_name:'Public control',checked_at:now,
    expires_at:now+600,capabilities:{data:'ready',queue:'ready',simulation:'ready',export:'ready'},
  }
  let paired = false
  const writes:RequestInit[] = []
  const tab = 'b'.repeat(43)
  vi.stubGlobal('fetch',vi.fn(async (url:string,init:RequestInit) => {
    const ready = {...scope,state:'ready',paired:true,csrf_token:'test'}
    if (url.endsWith('/runtime/status')) return Response.json(paired ? ready : {...scope,state:'unpaired',paired:false})
    if (url.endsWith('/runtime/pair')) { paired = true;return Response.json({...ready,tab_proof:tab}) }
    expect(new Headers(init.headers).get('X-VF-Tab')).toBe(tab)
    if (url === '/api/vivado/readiness') return Response.json(r)
    if (init.method === 'POST') writes.push(init)
    if (url.endsWith('/approve')) {
      queue(r.studies[0])
      return lost ? new Response(null,{status:503}) : Response.json(r.studies[0])
    }
    if (url.includes('/requests/')) {
      expect(url.endsWith(JSON.parse(String(writes[0].body)).request_key)).toBe(true)
      return Response.json({attempt_id:attempt,action:'approve',version:1})
    }
    throw new Error('Unexpected request')
  }))
  render(<VivadoWorkbench/>)
  fireEvent.change(await screen.findByLabelText('Pairing code'),{target:{value:'01234567'}})
  fireEvent.click(screen.getByRole('button',{name:'Pair browser'}))
  await screen.findByRole('heading',{name:'Live Vivado unavailable'})
  expect(screen.queryByRole('button',{name:'Approve original'})).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button',{name:/Public rehearsal/}))
  return writes
}
afterEach(() => {
  cleanup()
  forgetPairing()
  document.head.querySelectorAll('meta[name^="veriforge-"]').forEach(e => e.remove())
  localStorage.clear()
  sessionStorage.clear()
  vi.unstubAllGlobals()
})

it('keeps the audit and read-only rehearsal free of approval controls',async () => {
  const writes = await open(initial(false))
  expect(screen.getByText(/Read-only history/)).toBeVisible()
  expect(screen.queryByText('Approve original')).not.toBeInTheDocument()
  expect(writes).toHaveLength(0)
})
it('keeps locally verified historical packets separate from licensed repair',() => {
  render(<History discovery={{history:'local_summary',query:'verified',launcher:true,executable:true,package:true}}/>)
  expect(screen.getByText(/Local review summary · 6 synthesis \/ 10 routed reports/)).toBeVisible()
  expect(screen.getByText('Verified on this host')).toBeVisible()
  expect(screen.getByText('Blocked')).toBeVisible()
  expect(screen.queryByRole('button')).not.toBeInTheDocument()
})
it('defaults to decline and refuses a changed review before writing',async () => {
  const r = initial()
  const writes = await open(r)
  const button = screen.getByRole('button',{name:'Approve original'})
  button.focus()
  fireEvent.click(button)
  const dialog = screen.getByRole('dialog')
  expect(within(dialog).getByText('Decline')).toHaveFocus()
  fireEvent.keyDown(dialog,{key:'Escape'})
  expect(button).toHaveFocus()
  fireEvent.click(button)
  queue(r.studies[0])
  fireEvent.click(screen.getByText('Confirm original run'))
  await screen.findByText(/Request refused/)
  expect(writes).toHaveLength(0)
})
it('recovers a lost acknowledgment by request key and never repeats the approval',async () => {
  const writes = await open(initial(),true)
  fireEvent.click(screen.getByText('Approve original'))
  fireEvent.click(screen.getByText('Confirm original run'))
  await screen.findByText(/Acknowledgment uncertain/)
  expect(screen.getByText('Approve original')).toBeDisabled()
  const body = JSON.parse(String(writes[0].body))
  expect(body).toEqual({stage:'original',workspace_id:workspace,expected_version:0,attempt_id:null,request_key:expect.any(String)})
  expect(new Headers(writes[0].headers).get('X-CSRF-Token')).toBe('test')
  expect(new Headers(writes[0].headers).get('Idempotency-Key')).toBe(body.request_key)
  fireEvent.click(screen.getByText('Refresh'))
  await waitFor(() => expect(screen.getByText('Cancel attempt')).toBeEnabled())
  expect(writes).toHaveLength(1)
})
it('requires a fresh explicit approval after cancellation and disallows writes in history',() => {
  const r = initial()
  const s = r.studies[0]
  queue(s)
  s.status = 'cancelled'
  s.next_stage = 'original'
  expect(permitted(r,s,{action:'approve',stage:'original'})).toBe(true)
  expect(permitted(r,s,{action:'approve',stage:'candidate'})).toBe(false)
  r.writable = false
  expect(permitted(r,s,{action:'approve',stage:'original'})).toBe(false)
})

function vendor(phase:Vendor['phase']):Vendor {
  return {
    phase,timing:{wns_ns:1.25,tns_ns:0,whs_ns:0.25,ths_ns:0,wpws_ns:4,tpws_ns:0},
    setup_failing:0,hold_failing:0,pulse_failing:0,paths:[],utilization:[],
    route:phase === 'routed' ? {routed:1,routable:1,errors:0,drc:0}:null,
    coverage:{missing_inputs:0,missing_outputs:0,timing18:0,unconstrained:0,endpoints:[],cdc:'single clock',reset:'synchronous',
      exceptions:'not_reported',clock_interactions:'not_reported'},
    reports:['S-O-cdc.rpt'],investigation_sha256:sha,
    findings:[{file:'S-O-cdc.rpt',line:7,code:'BOARD_CDC_UNASSESSED',detail:'Synthetic finding'}],
  }
}
it('links synthetic findings to their source and rejects a mixed-phase report',() => {
  const r:Report = {schema_version:'vivado.rehearsal.v1',provenance:'synthetic_rehearsal',project,
    stages:{'S-O':vendor('synthesis'),'R-O':vendor('routed'),'F-O':{phase:'functional',variant:'O',rtl_sha256:sha,
      testbench_sha256:sha,tool_version:'Verilator',samples:Array.from({length:12},(_,edge)=>({edge,rst:1,d:1,q:1,expected:0})),first_mismatch:0,
      verdict:'fail',trace_file:'F-O-trace.json'}},comparison:{},eligibility:{native:false,disposition:'inconclusive',blockers:[]}}
  checkReport(r)
  const select = vi.fn()
  render(<Comparison report={r} phase="synthesis" open={select}/>)
  expect(screen.getByText('+1.250')).toBeVisible()
  fireEvent.click(screen.getByText(/Synthetic finding/))
  fireEvent.click(screen.getByText('S-O-cdc.rpt · Line 7'))
  expect(select).toHaveBeenCalledWith('S-O-cdc.rpt',7)
  r.stages['S-O'].phase = 'routed'
  expect(() => checkReport(r)).toThrow()
})

it('distinguishes a held host query from a verified tool or a new grant',() => {
  render(<History discovery={{query:'held_image'}}/>)
  expect(screen.getByText(/child process did not match/)).toBeVisible()
  expect(screen.queryByText('Verified on this host')).not.toBeInTheDocument()
  expect(screen.getByText('Blocked')).toBeVisible()
})
