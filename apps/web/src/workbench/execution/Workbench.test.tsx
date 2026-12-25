import { afterEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { FifoWorkbench } from './Workbench'
import { checkCampaign, expand, samples } from './model'
import type { Campaign, Operation } from './model'
import { numberInput } from './Editor'
import { webcrypto } from 'node:crypto'

const sha = 'a'.repeat(64)
const id = '12345678-0000-4000-8000-123456789012'
const attempt = '12345678-0000-4000-8000-123456789013'
const release = 'sha256:' + sha
const reset:Operation[] = [{op:'reset',cycles:1},{op:'idle',cycles:2}]
function preview(fixture: string, operations = reset) {
  const stimulus = expand(operations)
  return {
    plan:{experiment_id:'synthetic',fixture_id:fixture,contract_id:'fifo-v1',parameters:{depth:4,width:8},
      budget:{max_cycles:100,max_artifact_bytes:10485760,wall_time_seconds:120},operations},
    identity:{source_hash:sha,checker_hash:sha,contract_hash:sha,experiment_hash:sha},
    stimulus_sha256:sha,stimulus_size:100,stimulus,
    expected:stimulus.map((s,cycle) => ({cycle,operation_index:s.operation_index,accepted_read:false,accepted_write:false,
      data:0,empty:true,full:false})),
  }
}
const draft = { ...preview('fifo_correct'),release_id:release,id,project_id:'fifo_correct',source_attempt_id:null,
  created_at:new Date().toISOString(),execution_status:'draft',attempts:[],verdict:null }
const result = {
  ...draft, execution_status:'completed',verdict:'design_mismatch',
  attempts:[{id:attempt,verdict:'design_mismatch',execution_status:'completed',result:{
    execution_status:'completed',verdict:'design_mismatch',failure_signature:{first_cycle:1,failure_class:'fifo.empty'},
    trace:draft.stimulus.map((s,cycle) => ({cycle,operation_index:s.operation_index,read_accepted:false,write_accepted:false,
      expected_data:0,observed_data:0,expected_empty:true,observed_empty:cycle !== 1,expected_full:false,observed_full:false})),
  }}],
} as unknown as Campaign

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  document.head.querySelectorAll('meta[name^="veriforge-"]').forEach(element => element.remove())
  sessionStorage.clear()
  localStorage.clear()
  history.replaceState(null,'','/')
})

it('keeps repeat indices, rejects malformed measurements and does not substitute another attempt', () => {
  expect(samples(result).map(s => s.operation_index)).toEqual([0,1,1])
  expect(() => checkCampaign(result,id,'foreign')).toThrow()
  const incomplete = structuredClone(result)
  incomplete.attempts[0].result!.trace.pop()
  expect(() => samples(incomplete)).toThrow()
  expect(samples({...incomplete,evidence_unavailable:true})).toEqual([])
  const invalid = structuredClone(result)
  invalid.attempts[0].result!.trace[1].observed_empty = 0 as unknown as boolean
  expect(() => samples(invalid)).toThrow()
  expect(['0','0xFF','037','255'].every(numberInput)).toBe(true)
  expect(['','1e2','-1','0x100','256',' 37','12.1'].some(numberInput)).toBe(false)
})

it('pairs, reviews a draft without execution, then follows one acknowledged run into the measured trace', async () => {
  vi.stubGlobal('crypto',webcrypto)
  for (const [key,value] of Object.entries({workspace:'local',generation:'1',profile:'fifo',release})) {
    const tag = document.createElement('meta')
    tag.name = 'veriforge-' + key
    tag.content = value
    document.head.appendChild(tag)
  }
  const scope = { workspace_id:'local',display_name:'FIFO studies',generation:'1',release_id:release,
    expires_at:Math.floor(Date.now()/1000)+600,checked_at:Math.floor(Date.now()/1000),capabilities:{data:'ready',simulation:'ready',queue:'ready',export:'ready'} }
  let paired = false, saved = false, started = 0
  const tab = 'x'.repeat(43)
  vi.stubGlobal('fetch',vi.fn(async (url:string,init:RequestInit) => {
    const headers = new Headers(init.headers)
    const ready = {...scope,paired:true,csrf_token:'test-only',state:'ready'}
    if (url.endsWith('/runtime/status')) return Response.json(paired ? ready : {...scope,paired:false,state:'unpaired'})
    if (url.endsWith('/runtime/pair')) {paired = true;return Response.json({...ready,tab_proof:tab})}
    expect(headers.get('X-VF-Tab')).toBe(tab)
    if (init.method === 'POST') expect(headers.get('X-CSRF-Token')).toBe('test-only')
    if (url === '/api/projects') return Response.json({items:['fifo_correct','fifo_reset_bug'].map(id => ({
      ...preview(id),id,adapter_id:'rtl.fifo.v1',
    }))})
    if (url.startsWith('/api/campaigns?')) return Response.json({items:saved ? [started ? result:draft]:[],total:+saved})
    if (url.endsWith('/preview')) return Response.json(preview('fifo_correct'))
    if (url.includes('/events?')) return Response.json({campaign_id:id,items:[]})
    if (url === '/api/campaigns/' + id) return Response.json(started ? result:draft)
    expect(headers.get('Idempotency-Key')).toMatch(/^[0-9a-f-]{36}$/)
    if (url === '/api/campaigns') {saved = true;return Response.json(draft,{status:201})}
    if (url === '/api/campaigns/' + id + '/start') {started++;return Response.json(result)}
    throw new Error('Unexpected path')
  }))
  render(<FifoWorkbench/>)
  fireEvent.change(await screen.findByLabelText('Pairing code'),{target:{value:'01234567'}})
  fireEvent.click(screen.getByRole('button',{name:'Pair browser'}))
  fireEvent.click((await screen.findAllByRole('button',{name:'New investigation'}))[0])
  const save = await screen.findByRole('button',{name:'Save draft'})
  await waitFor(() => expect(save).toBeEnabled())
  fireEvent.click(save)
  const run = await screen.findByRole('button',{name:'Run'})
  expect(started).toBe(0)
  fireEvent.click(run)
  const mismatch = await screen.findByRole('button',{name:/First mismatch/})
  expect(started).toBe(1)
  expect(location.hash).toContain(attempt)
  fireEvent.click(mismatch)
  const selected = screen.getByRole('button',{name:/Cycle 1, data out/})
  expect(selected).toHaveAttribute('aria-pressed','true')
  fireEvent.keyDown(selected,{key:'End'})
  expect(screen.getByRole('button',{name:/Cycle 2, data out/})).toHaveAttribute('aria-pressed','true')
})
