import { useEffect, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Facts } from '../views/shared'
import { Notice, useDesk } from '../execution/common'
import { requireMatch } from '../execution/model'
import type { Fixture } from '../execution/model'
import { contextFor, inputs, preview } from './api'
import type { Change } from './api'
import { projectName, question, time } from './model'
import type { Draft, Investigation, Preview } from './model'

export function Sources({fixture}:{fixture:Fixture}) {
  const {api,projects} = useDesk()
  const [open,set] = useState(false)
  const sources = useQuery({queryKey:['guided-sources'],enabled:open,queryFn:({signal}) => inputs(api,signal)})
  const p = projects.find(row => row.id === fixture)
  return <section className="fx-stack g-inspector">
    <h2>Reviewed fixture</h2>
    <Facts rows={[[projectName(fixture),'RESET_BUG = '+Number(fixture === 'fifo_reset_bug')],
      ['Data','8-bit unsigned · depth 4'],['Contract','fifo-v1 · rising edge'],['Oracle','FIFO_BEHAVIOR']]}/>
    <p>Reset clears the queue and output before either request. Reads take the oldest item. A full queue rejects writes and an empty one rejects reads, even when both are requested.</p>
    <p>Acceptance uses pre-edge occupancy. Sample output and flags after each edge. Output holds between accepted reads.</p>
    <details onToggle={e => set(e.currentTarget.open)}>
      <summary>Inspect RTL, contract and checker</summary>
      {p && <Facts rows={[
        ['Source set SHA-256',p.identity.source_hash],['fifo.sv SHA-256',p.source_file_hash],
        ['Checker SHA-256',p.identity.checker_hash],['Contract SHA-256',p.identity.contract_hash],
        ['Driver SHA-256',p.driver_hash],['Runner SHA-256',p.runner_hash],
      ]}/>}
      {sources.error ? <Notice error={sources.error} retry={sources.refetch}/> : sources.data ?
        sources.data.source_sha256 !== p?.source_file_hash ?
          <p role="alert">The installed RTL could not be matched to this project.</p> : <div className="fx-stack">
          <h3>fifo.sv</h3><pre tabIndex={0}>{sources.data.source}</pre>
          <h3>fifo-v1</h3><pre tabIndex={0}>{JSON.stringify(sources.data.contract,null,2)}</pre>
          <h3>Independent checker</h3><pre tabIndex={0}>{sources.data.checker}</pre>
        </div> : <p>Checking installed source…</p>}
    </details>
  </section>
}

export function NewStudy({draft,update,save}:{draft?:Draft;update:(d:Draft)=>void;save:(d:Draft)=>void}) {
  const {busy} = useDesk()
  const d:Draft = draft ?? {question,project_id:'fifo_reset_bug'}
  const valid = d.question.trim() === d.question && /^[A-Za-z0-9 ,.'?()!+\-]{1,240}$/.test(d.question)
  return <div className="g-layout">
    <section className="fx-stack">
      <div><p className="iv-kicker">RTL / Guided FIFO</p><h1>Investigate reset behavior</h1></div>
      <label className="g-field">Reviewed project
        <select disabled={busy} value={d.project_id} onChange={e => update({...d,project_id:e.target.value as Fixture})}>
          <option value="fifo_reset_bug">FIFO · Reset while occupied</option>
          <option value="fifo_correct">Correct FIFO · Manual control</option>
        </select>
      </label>
      <label className="g-field">Investigation question
        <textarea rows={3} maxLength={240} spellCheck={false} autoComplete="off" disabled={busy} value={d.question}
          aria-invalid={!valid} aria-describedby="question-help" onChange={e => update({...d,question:e.target.value})}/>
      </label>
      <p id="question-help">{d.question.length} / 240 · Use one line of plain English without private details, links, paths or credentials.</p>
      <div className="g-note">
        <h2>{d.project_id === 'fifo_correct' ? 'Manual control' : 'Choose a plan after saving'}</h2>
        <p>{d.project_id === 'fifo_correct' ? 'Enter cycles locally to check the reference implementation.' :
          'Enter cycles manually or preview a DeepSeek Flash request. The launcher requires separate confirmation for each request.'}</p>
        <p>Saving starts a 30-minute review window. Nothing is sent to a provider or run by the simulator.</p>
      </div>
      <div className="iv-actions"><button className="iv-primary" disabled={!valid || busy} onClick={() => save(d)}>Save investigation</button></div>
    </section>
    <Sources fixture={d.project_id}/>
  </div>
}

export function Context({study:s,change,blocked}:{study:Investigation;change:Change;blocked:string}) {
  const {api,busy,mutate} = useDesk()
  const [approved,choose] = useState(false)
  const [body,set] = useState<Preview>()
  const [declined,decline] = useState(false)
  useEffect(() => {
    if (blocked) {choose(false);set(undefined)}
  },[blocked])
  const round = contextFor(s).round
  const live = s.mode === 'live'
  function clear() { choose(false); set(undefined); decline(true) }
  function send() {
    if (!body || !approved || blocked || busy) return
    change('calls',{...contextFor(s),sha256:body.sha256},saved => {
      requireMatch(saved.calls.some(c => c.round === round && c.sha256 === body.sha256))
    })
  }
  return <section className="fx-stack g-context">
    <h2>{round === 1 ? 'Ask DeepSeek Flash' : 'Request a different experiment'}</h2>
    <p>{round === 1 ? 'Share the question, FIFO rules, limits and response format.' :
      'Add the checked cycles, verdict, coverage and first difference. Request a change in occupancy before reset. Proposal 2 can only be inspected.'}</p>
    <p>Source, fixture names, local IDs, files, raw logs and keys stay private. {live ?
      'DeepSeek may cache the request. Only share nonconfidential text.' : 'This rehearsal uses synthetic responses. No provider contact.'}</p>
    {blocked ? <p className="fx-strip">{blocked}</p> : <>
      <label className="g-consent"><input type="checkbox" checked={approved} disabled={busy} onChange={e => {
        choose(e.target.checked); set(undefined); decline(false)
      }}/>I reviewed this context and removed any personal or confidential details.</label>
      {body ? <>
        <div className="g-note fx-stack">
          <h3>{live ? 'Exact outbound request' : 'Simulated request'} · {body.bytes.toLocaleString()} bytes</h3>
          <Facts rows={[[body.model,body.destination],['SHA-256',body.sha256],['Context',body.context_sha256],
            ['Prompt',body.prompt_sha256],['Schema',body.schema_sha256],['Review by',time(s.expires_at)]]}/>
          <pre tabIndex={0} aria-label="Exact UTF-8 request">{body.payload}</pre>
          <p>Reserved for one request · 8,192 input and 1,536 output tokens · ${body.reservation.peak_usd} peak USD.</p>
          <p>{live ? 'This creates one pending request for final approval in G → M. The $0.01 local ceiling cannot guarantee an invoice limit.' :
            'Confirm the matching synthetic request in G → M. No charge.'} One use within five minutes. No retries.</p>
        </div>
        <div className="iv-actions"><button disabled={busy} onClick={clear}>Decline</button>
          <button className="iv-primary" disabled={busy || !approved} onClick={send}>Request proposal {round}</button></div>
      </> : <div className="iv-actions">
        <button disabled={!approved || busy} onClick={() => mutate(async () => set(await preview(api,s)))}>
          {round === 1 ? 'Preview request' : 'Preview checked feedback'}</button>
        {approved && <button disabled={busy} onClick={clear}>Decline</button>}
      </div>}
      {declined && <p role="status">Declined. No provider request was created.</p>}
    </>}
  </section>
}
