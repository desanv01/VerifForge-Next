import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import type { Archive, Campaign, Download, Operation, Stage, State } from './api'
import { PreservationWorkbench } from './Workbench'

const sha = 'a'.repeat(64)
const expiresAt = new Date(Date.now()+600000).toISOString()
const startedAt = new Date().toISOString()

function operation(stage: Stage, execution: Operation['execution'] = 'completed'): Operation {
  return {stage, execution, operationId:'id-' + stage, phase:'Reading inventory', startedAt,
    finishedAt:execution === 'completed' ? startedAt : null, error:null, budgetSeconds:90}
}

function state(revision: State['revision']='13', steps = 0): State {
  const route: Stage[] = ['capture','restore','clone',revision === '15' ? 'verify' : 'migrate','recover','publish']
  return {
    release:'release-11', runId:'run-1', revision, generation:steps+1,
    operations:route.slice(0,steps).map(stage => operation(stage)), nextStage:route[steps] ?? null,
    integrity:'unknown', provenance:'synthetic', adoption:'inconclusive', decision:'defer',
    availability:{ready:true, reason:'Capacity available', source:'fixture', destination:'fresh', pin:sha},
    evidence:{},
  }
}
function preview(s: State) {
  const {source,destination,pin} = s.availability
  return {
    source,destination,pin,stage:s.nextStage,revision:s.revision,generation:s.generation,runId:s.runId,release:s.release,
    budgetSeconds:90,changes:['Write new data'],cleanup:'Retain A',expiresAt,digest:sha,previewId:'preview-1',
    operationId:crypto.randomUUID(),
  }
}

const request = vi.fn<typeof fetch>()
beforeEach(() => { request.mockReset(); vi.stubGlobal('fetch',request) })
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals() })

function answer(data: unknown,status = 200) {
  request.mockResolvedValueOnce(Response.json(data,{status}))
}
function button(name: string) { return screen.getByRole('button',{name}) }
function submit(label: string, name: string) {
  fireEvent.change(screen.getByLabelText(label),{target:{value:'private-example'}})
  fireEvent.click(button(name))
}

async function pair(s: State, writer = true) {
  answer({state:s,writer,token:'test-token',csrf:'test-proof',expiresAt})
  render(<PreservationWorkbench/>)
  submit('Pairing code','Pair')
  await screen.findByRole('heading',{name:s.provenance === 'historical' ? 'Historical archive' : 'Preservation and adoption'})
}

function archive(): Archive {
  const campaigns: Campaign[] = ['first','child','draft-id','cancelled-id','last'].map((id, i) => ({
    id, version:id, sha256:sha, parent:i === 1 ? 'first' : '', project:i === 4 ? 'second' : 'demo',
    adapter:'rtl.fifo.v1', experiment:'experiment-' + i, attempt:i === 2 ? '' : 'attempt-' + i,
    events:i, findings:i === 0 ? 1 : 0, artifacts:i === 2 || i === 3 ? [] : [id + '-log'],
    execution:i === 3 ? 'cancelled' : i === 2 ? 'draft' : 'completed',
    verdict:i === 0 ? 'design_mismatch' : i === 2 || i === 3 ? 'none' : 'pass_within_scope',
  }))
  return {
    ...state('15'), provenance:'historical', adoption:'accepted', decision:'read-only', integrity:'match', nextStage:null,
    evidence:{
      investigations:campaigns, quarantine:[{id:'unknown-id',reason:'Unlinked sample'}],
      checks:[{name:'Saved associations',expected:'2',observed:'2',match:true}],
      summary:{'Example digest':sha}, tables:[{name:'sample_table',rows:5,sha256:sha}],
      downloads:['first-log.txt','child-log.zip','verification.json','evidence.zip','last-log.json'].map(name => ({
        id:name.split('.')[0], name, size:3, sha256:'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad',
      })),
    },
  }
}

describe('private historical archive', () => {
  it('opens only the reader and follows campaign links across filtered results', async () => {
    await pair(archive(), false)
    expect(screen.getByText('Accepted')).toBeVisible()
    expect(screen.queryByText(/rehearsal|synthetic|not started/i)).toBeNull()
    expect(screen.queryByRole('button',{name:/Stages|Approve|Preview|Cancel at/})).toBeNull()
    const region = screen.getByRole('region',{name:'Selected campaign'})
    const selected = within(region)
    expect(selected.getByText('Completed')).toBeVisible()
    expect(selected.getByText('Design mismatch')).toBeVisible()
    expect(selected.getByText('Plan hash · SHA-256')).toBeVisible()
    const search = screen.getByLabelText('Search investigations')
    fireEvent.change(search,{target:{value:'attempt-1'}})
    fireEvent.keyDown(search,{key:'Enter'})
    expect(region).toHaveFocus()
    expect(selected.getByText('Pass within scope')).toBeVisible()
    fireEvent.click(selected.getByText('first'))
    expect(search).toHaveValue('')
    fireEvent.click(selected.getByText('child'))
    expect(selected.getByText('attempt-1')).toBeVisible()
    expect(request).toHaveBeenCalledTimes(1)
  })

  it('distinguishes drafts from completed campaigns and keeps selection across views', async () => {
    await pair(archive(),false)
    const selected = within(screen.getByRole('region',{name:'Selected campaign'}))
    fireEvent.click(screen.getByText('Campaign draft-id'))
    expect(selected.getByText('No attempt')).toBeVisible()
    expect(selected.queryByRole('button',{name:/Download/})).toBeNull()
    fireEvent.click(screen.getByText('Campaign cancelled-id'))
    expect(selected.getByText('Cancelled')).toBeVisible()
    expect(selected.getByText('No verdict')).toBeVisible()
    fireEvent.click(screen.getByText('Next'))
    expect(selected.getByText('Pass within scope')).toBeVisible()
    fireEvent.click(screen.getByText('Dark theme'))
    expect(screen.getByText('Light theme')).toBeVisible()
    fireEvent.click(screen.getByText('Comparison'))
    fireEvent.click(screen.getByText('Investigations',{selector:'button'}))
    expect(selected.getByText('last')).toBeVisible()
  })

  it('provides comparison and metadata-only quarantine without fetching files', async () => {
    await pair(archive(),false)
    fireEvent.click(screen.getByText('Comparison'))
    fireEvent.click(button('Saved associations'))
    expect(button('Copy Expected')).toBeVisible()
    expect(button('Copy Example digest')).toBeVisible()
    fireEvent.click(button('Quarantine'))
    expect(screen.getByText('Unlinked sample')).toBeVisible()
    expect(screen.getByText(/Metadata only/)).toBeVisible()
    expect(screen.queryByRole('button',{name:/Download /})).toBeNull()
    expect(request).toHaveBeenCalledTimes(1)
  })

  it('verifies campaign and archive downloads separately, then freezes if provenance changes', async () => {
    const s = archive()
    await pair(s,false)
    const save = vi.spyOn(HTMLAnchorElement.prototype,'click').mockImplementation(() => {})
    vi.stubGlobal('URL',class extends URL { static createObjectURL = () => 'blob:verified'; static revokeObjectURL = vi.fn() })
    async function download(i: number, path: string) {
      const file = s.evidence.downloads[i]
      request.mockResolvedValueOnce(new Response('abc',{headers:{
        ETag:'"'+file.sha256+'"','Content-Disposition':'attachment; filename="'+file.name+'"',
        'Content-Length':'3','Cache-Control':'no-store',
      }}))
      fireEvent.click(button('Download ' + file.name))
      await waitFor(() => expect(save).toHaveBeenCalledTimes(i))
      expect(request.mock.calls[i][0]).toBe('/api/preservation/' + path)
      expect(request.mock.calls[i][1]).toMatchObject({method:'GET',headers:{'If-Match':'"'+file.sha256+'"'}})
    }
    fireEvent.click(button('child'))
    fireEvent.change(screen.getByLabelText('Search campaign files'),{target:{value:'child-log'}})
    await download(1, 'versions/child/downloads/child-log')
    fireEvent.click(button('Downloads'))
    expect(screen.getAllByRole('button',{name:/Download /})).toHaveLength(2)
    await download(2, 'downloads/verification')
    await download(3, 'downloads/evidence')
    answer(state('15'))
    fireEvent.click(button('Refresh'))
    expect(await screen.findByRole('alert')).toHaveTextContent('Results are stale')
    expect(button('Download evidence.zip')).toBeDisabled()
    expect(screen.queryByRole('button',{name:'Stages'})).toBeNull()
  })

  it.each(['writer','stage','wrong owner','missing parent','exposed quarantine','extra download','wrong revision',
    'draft verdict','failed comparison'])(
    'rejects unsafe archive pairing for %s', async fault => {
      const s = archive()
      if (fault === 'stage') s.nextStage = 'capture'
      if (fault === 'wrong owner') s.evidence.investigations[1].artifacts = ['first-log']
      if (fault === 'missing parent') s.evidence.investigations[1].parent = 'missing'
      if (fault === 'exposed quarantine') s.evidence.quarantine![0].id = 'first-log'
      if (fault === 'extra download') s.evidence.downloads.push({...s.evidence.downloads[0],id:'extra',name:'extra.txt'})
      if (fault === 'draft verdict') s.evidence.investigations[2].verdict = 'design_mismatch'
      if (fault === 'failed comparison') s.evidence.checks![0].match = false
      if (fault === 'wrong revision') s.revision = '13'
      answer({state:s,writer:fault === 'writer',token:'test-token',csrf:'test-proof',expiresAt})
      render(<PreservationWorkbench/>)
      submit('Pairing code','Pair')
      expect(await screen.findByRole('alert')).toHaveTextContent('could not be verified')
      expect(screen.queryByRole('navigation')).toBeNull()
      expect(request).toHaveBeenCalledTimes(1)
    })
})

describe('local preservation rehearsal', () => {
  it.each(['13','14','15'] as const)('requires a fresh scoped preview for revision %s', async revision => {
    const s = state(revision,3)
    const stage = s.nextStage!
    await pair(s)
    const [,pairInit] = request.mock.calls[0]
    expect(pairInit).toMatchObject({method:'POST',credentials:'omit',cache:'no-store',headers:{'X-Tab':expect.any(String)}})
    expect(JSON.parse(String(pairInit?.body))).toEqual({code:'private-example'})
    expect(screen.getByText('Synthetic')).toBeVisible()
    expect(screen.getByText('Inconclusive')).toBeVisible()
    expect(screen.getByText(revision === '15' ? /without running a migration/ :
      revision === '14' ? /Expect one new empty/ : /Expect three new empty/)).toBeVisible()
    const grant = preview(s)
    answer(grant)
    fireEvent.click(button('Preview ' + stage))
    await screen.findByRole('dialog')
    const [,init] = request.mock.calls[1]
    expect(init?.headers).toMatchObject({
      'X-Tab':new Headers(pairInit?.headers).get('X-Tab'), Authorization:'Bearer test-token','X-CSRF':'test-proof',
    })
    expect(JSON.parse(String(init?.body))).toEqual({stage,generation:s.generation})
    request.mockImplementationOnce(async (_,opts) => {
      const input = JSON.parse(String(opts?.body))
      const approved = {...operation(stage,'running'),operationId:input.operationId}
      return Response.json({...s,operations:[...s.operations,approved],nextStage:null,generation:s.generation+1})
    })
    submit('Approval code','Approve ' + stage)
    await screen.findByText('In progress')
    expect(request.mock.calls[2][0]).toBe('/api/preservation/approve')
    const body = JSON.parse(String(request.mock.calls[2][1]?.body))
    expect(body).toEqual({approval:'private-example',previewId:'preview-1',operationId:grant.operationId})
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(screen.getByText(/remaining in the 90s budget/)).toBeVisible()
    expect(screen.queryByRole('progressbar')).toBeNull()
    expect(request).toHaveBeenCalledTimes(3)
  })

  it('hides write controls from readers and holds disabled operations at preflight', async () => {
    const s = state()
    await pair(s,false)
    expect(screen.queryByRole('button',{name:/Preview/})).toBeNull()
    fireEvent.click(screen.getByText('Other sources'))
    expect(screen.getByText(/Original location unknown/)).toBeVisible()
    fireEvent.click(button('Dark theme'))
    expect(button('Light theme')).toBeVisible()
    answer({})
    fireEvent.click(button('Unpair'))
    await screen.findByLabelText('Pairing code')
    expect(screen.queryByText('Run run-1')).toBeNull()
    answer({state:{...s,availability:{...s.availability,ready:false,reason:'Insufficient storage'}},
      writer:true,token:'token',csrf:'csrf',expiresAt})
    submit('Pairing code','Pair')
    expect(await screen.findByText('Insufficient storage')).toBeVisible()
    expect(button('Preview capture')).toBeDisabled()
  })

  it('rejects a preview for another destination and permits only reconciliation or re-pairing', async () => {
    const s = state()
    await pair(s)
    answer({...preview(s),destination:'different'})
    fireEvent.click(button('Preview capture'))
    await screen.findByRole('alert')
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(screen.queryByRole('button',{name:'Preview capture'})).toBeNull()
    answer(s)
    fireEvent.click(button('Reconcile run'))
    expect(await screen.findByRole('button',{name:'Preview capture'})).toBeEnabled()
  })

  it('requires all six independent approvals, then switches to read-only history', async () => {
    const s = state()
    await pair(s)
    for (let i = 0; i < 6; i++) {
      const stage = s.nextStage!
      answer(preview(s))
      fireEvent.click(await screen.findByRole('button',{name:'Preview ' + stage}))
      await screen.findByRole('dialog')
      request.mockImplementationOnce(async (_,opts) => {
        const {operationId} = JSON.parse(String(opts?.body))
        s.operations.push({...operation(stage),operationId})
        s.generation++
        s.nextStage = state('13',i+1).nextStage
        return Response.json(s)
      })
      submit('Approval code','Approve ' + stage)
    }
    await screen.findByText('History published')
    expect(request).toHaveBeenCalledTimes(13)
    expect(new Set(s.operations.map(op => op.operationId)).size).toBe(6)
    expect(screen.queryByRole('button',{name:/Preview/})).toBeNull()
    expect(screen.getByText('Read-only',{selector:'span'})).toBeVisible()
  })

  it('invalidates a draft when the generation advances and clears results on revocation', async () => {
    const s = state()
    await pair(s)
    answer(preview(s))
    // The dialog is visible before the passive focus listener is reinstalled.
    // Flush the resolved preview and its effects before simulating focus.
    await act(async () => { fireEvent.click(button('Preview capture')) })
    expect(screen.getByRole('dialog')).toBeVisible()
    answer({...s,generation:s.generation+1})
    fireEvent(window,new Event('focus'))
    expect(request).toHaveBeenCalledTimes(3)
    expect(request.mock.calls[2][0]).toBe('/api/preservation/state')
    expect(await screen.findByRole('alert')).toHaveTextContent('Run inputs changed')
    expect(screen.queryByRole('dialog')).toBeNull()
    answer({error:'Revoked'},401)
    fireEvent.click(button('Refresh'))
    expect(await screen.findByLabelText('Pairing code')).toBeVisible()
    expect(screen.queryByText('Run run-1')).toBeNull()
  })

  it('refuses migration for a revision 15 run and an altered journal on refresh', async () => {
    const s = state('15',3)
    await pair(s)
    answer({...s,nextStage:'migrate'})
    fireEvent.click(button('Refresh'))
    await screen.findByRole('alert')
    expect(screen.queryByRole('button',{name:'Preview migrate'})).toBeNull()
    answer({...s,operations:s.operations.map(op => ({...op,operationId:op.operationId+'-changed'}))})
    fireEvent.click(button('Reconcile run'))
    await screen.findByRole('alert')
    expect(screen.queryByRole('button',{name:'Preview verify'})).toBeNull()
  })

  it('discards a preview and its draft with Escape, and prevents submission after disconnect', async () => {
    const user = userEvent.setup()
    const s = state()
    await pair(s)
    answer(preview(s))
    const trigger = button('Preview capture')
    await user.click(trigger)
    await user.type(await screen.findByLabelText('Approval code'),'abc')
    await user.keyboard('{Escape}')
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(trigger).toHaveFocus()
    answer(preview(s))
    await user.click(trigger)
    expect(await screen.findByLabelText('Approval code')).toHaveValue('')
    fireEvent(window,new Event('offline'))
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(screen.getByRole('alert')).toHaveTextContent('Results are stale')
    expect(request).toHaveBeenCalledTimes(3)
  })

  it('does not retry an unacknowledged approval or claim cancellation before settlement', async () => {
    const s = state()
    await pair(s)
    answer(preview(s))
    fireEvent.click(button('Preview capture'))
    await screen.findByRole('dialog')
    request.mockRejectedValueOnce(new TypeError())
    submit('Approval code','Approve capture')
    await screen.findByRole('alert')
    const op = {...operation('capture','running'),operationId:JSON.parse(String(request.mock.calls[2][1]?.body)).operationId}
    answer({...s,operations:[op],nextStage:null,generation:2})
    fireEvent.click(button('Reconcile run'))
    const cancel = await screen.findByRole('button',{name:'Cancel at safe boundary'})
    answer({...s,operations:[{...op,execution:'cancelling'}],nextStage:null,generation:3})
    fireEvent.click(cancel)
    await screen.findByText(/Checking outcome/)
    expect(request.mock.calls.map(([path]) => path)).toEqual(['pair','preview','approve','state','cancel'].map(p => '/api/preservation/'+p))
    expect(JSON.parse(String(request.mock.calls[4][1]?.body))).toEqual({operationId:op.operationId})
    expect(screen.queryByRole('button',{name:/Cancel at/})).toBeNull()
  })

  it('shows the first failure, filters differences and keeps quarantine inert', async () => {
    const s = state('15',1)
    s.operations.push({...operation('restore','failed'),error:'Artifact list differs'})
    s.nextStage = null
    s.evidence = {
      checks:[{name:'Rows',expected:'42',observed:'42',match:true},
        {name:'Blob',expected:sha,observed:'missing',match:false}],
      quarantine:[{id:'quarantine-1',reason:'Retained EDA completion'}],
    }
    await pair(s)
    expect(screen.getByRole('alert')).toHaveTextContent('Artifact list differs')
    fireEvent.click(button('Comparison'))
    fireEvent.change(screen.getByLabelText('Filter checks'),{target:{value:'Missing'}})
    expect(screen.queryByRole('button',{name:'Rows'})).toBeNull()
    fireEvent.click(button('Blob'))
    expect(button('Copy Expected')).toBeVisible()
    expect(button('Copy Observed')).toBeVisible()
    fireEvent.click(button('Quarantine'))
    expect(screen.getByText('Retained EDA completion')).toBeVisible()
    expect(request).toHaveBeenCalledTimes(1)
  })

  it('selects the exact child association for matching bytes and rejects a changed payload', async () => {
    const s = state('15',6)
    const files: Download[] = ['a','b'].map(id => ({id,name:id+'.txt',size:3,
      sha256:'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad'}))
    const report = {...files[1],id:'report',name:'preservation.json'}
    s.evidence = {
      downloads:[...files,report],
      investigations:files.map(({id},i) => ({
        project:'project',id:'same-investigation',version:id,parent:i ? 'a':'',artifacts:[id],sha256:sha,
      })),
    }
    await pair(s,false)
    const search = screen.getByLabelText('Search investigations')
    fireEvent.change(search,{target:{value:'same-investigation'}})
    fireEvent.keyDown(search,{key:'Enter'})
    expect(screen.queryByRole('button',{name:/Download [ab]/})).toBeNull()
    fireEvent.click(screen.getByText('Version a'))
    fireEvent.click(within(screen.getByRole('region',{name:'Selected version'})).getByRole('button',{name:'b'}))
    expect(screen.getByText(/Same bytes as a.txt/)).toBeVisible()
    const save = vi.spyOn(HTMLAnchorElement.prototype,'click').mockImplementation(() => {})
    vi.stubGlobal('URL',class extends URL { static createObjectURL = () => 'blob:verified'; static revokeObjectURL = vi.fn() })
    function bytes(raw: string) {
      request.mockResolvedValueOnce(new Response(raw,{headers:{
        ETag:'"'+files[1].sha256+'"','Content-Disposition':'attachment; filename="b.txt"',
        'Content-Length':'3','Cache-Control':'no-store',
      }}))
      fireEvent.click(button('Download b.txt'))
    }
    bytes('abc')
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(request.mock.calls[1][0]).toBe('/api/preservation/versions/b/downloads/b')
    expect(request.mock.calls[1][1]?.headers).toMatchObject({'If-Match':'"'+files[1].sha256+'"'})
    bytes('bad')
    expect(await screen.findByRole('alert')).toHaveTextContent('Nothing was saved')
    expect(save).toHaveBeenCalledTimes(1)
    fireEvent.click(button('Downloads'))
    expect(screen.queryByRole('button',{name:/Download [ab]/})).toBeNull()
    request.mockResolvedValueOnce(new Response('abc',{headers:{
      ETag:'"'+report.sha256+'"','Content-Disposition':'attachment; filename="preservation.json"',
      'Content-Length':'3','Cache-Control':'no-store',
    }}))
    fireEvent.click(button('Download preservation.json'))
    await waitFor(() => expect(save).toHaveBeenCalledTimes(2))
    expect(request.mock.calls[3][0]).toBe('/api/preservation/downloads/report')
  })
})
