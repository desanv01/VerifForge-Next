import { parseInvestigationJson } from '../../engineeringInvestigationApi'
import { Client, sha256 } from '../execution/api'
import { digest, requireMatch } from '../execution/model'
import { checkInvestigation, unique } from './model'
import type { Draft, Investigation, Library, Preview } from './model'

const path = '/guided/investigations'
export const endpoint = (s:Investigation) => path + '/' + s.id
const bytes = (text:string) => new TextEncoder().encode(text)
export async function historyList(api:Client,signal:AbortSignal) {
  const data = await api.read<Library>(path,{signal})
  requireMatch(['live','rehearsal'].includes(data.mode) && typeof data.held === 'boolean' &&
    Number.isInteger(data.remaining) && data.remaining >= 0 && data.remaining <= 2 && unique(data.items))
  for (const s of data.items) requireMatch(checkInvestigation(s).mode === data.mode)
  return data
}

export function create(api:Client,draft:Draft,mode:Library['mode']) {
  return api.submit<Investigation>(path,{revision:0,...draft},s => {
    checkInvestigation(s)
    requireMatch(s.question === draft.question && s.project_id === draft.project_id && s.mode === mode)
  })
}

export type Action = 'calls'|'cancel'|'revisions'|'run'|'feedback'|'replay'
export type Change = (action:Action,body:object,check:(saved:Investigation)=>void)=>void
export function change(api:Client,s:Investigation,action:Action,body:object,check:(saved:Investigation)=>void) {
  return api.submit<Investigation>(endpoint(s)+'/'+action,{...body,revision:s.revision},next => {
    checkInvestigation(next,s.id)
    requireMatch(next.project_id === s.project_id && next.question === s.question && next.revision > s.revision &&
      next.release_id === s.release_id && next.workspace_id === s.workspace_id && next.mode === s.mode)
    check(next)
  })
}

export const contextFor = (s:Investigation) => s.feedback ?
  {round:2,feedback_id:s.feedback.id,feedback_sha256:s.feedback.sha256} : {round:1}
export async function checkPreview(p:Preview,s?:Investigation) {
  const body = bytes(p.payload)
  requireMatch(p.destination === 'https://api.deepseek.com/chat/completions' && p.model === 'deepseek-flash' &&
    body.byteLength === p.bytes && p.bytes <= 7168 && await sha256(body.buffer) === p.sha256 &&
    [p.context_sha256,p.prompt_sha256,p.schema_sha256].every(digest) &&
    p.reservation.prompt_tokens === 8192 && p.reservation.completion_tokens === 1536 &&
    p.reservation.peak_usd === '0.0043008')
  parseInvestigationJson(p.payload)
  const payload = JSON.parse(p.payload)
  requireMatch(payload.model === p.model && payload.max_tokens === 1536 && payload.stream === false &&
    payload.thinking?.type === 'disabled' && payload.response_format?.type === 'json_object' && !payload.tools &&
    payload.messages?.length === 2 && payload.messages[0].role === 'system' && payload.messages[1].role === 'user')
  const [system,user] = payload.messages
  requireMatch(await sha256(bytes(system.content).buffer) === p.prompt_sha256 &&
    await sha256(bytes(user.content).buffer) === p.context_sha256)
  parseInvestigationJson(user.content)
  const context = JSON.parse(user.content)
  if (s) {
    requireMatch(context.question === s.question)
    if (s.feedback) {
      requireMatch(Object.keys(context).length === 3 && context.evidence?.length === 1 && context.evidence[0] === 'E1' &&
        canonical(context.checked) === canonical(s.feedback.data))
    } else requireMatch(Object.keys(context).length === 1)
  }
}

// The SQL projection and provider wire object may have different property order.
function canonical(value:unknown):string {
  return JSON.stringify(value,(_,v) => v && typeof v === 'object' && !Array.isArray(v) ?
    Object.fromEntries(Object.keys(v).sort().map(k => [k,v[k]])) : v)
}

export function preview(api:Client,s:Investigation) {
  return api.submit<Preview>(endpoint(s)+'/preview',{revision:s.revision,...contextFor(s)},p => checkPreview(p,s))
}

export async function report(api:Client,s:Investigation,signal:AbortSignal) {
  requireMatch(digest(s.report_sha256) && s.report_size && s.report_size > 0)
  const blob = await api.binary(endpoint(s)+'/report','application/json',{sha256:s.report_sha256,size_bytes:s.report_size},signal,'guided-'+s.id+'.json')
  const raw = new TextDecoder('utf-8',{fatal:true}).decode(await blob.arrayBuffer())
  parseInvestigationJson(raw)
  const {schema,investigation,checked} = JSON.parse(raw)
  requireMatch(schema === 'guided-report.v1' && investigation.id === s.id && investigation.revision === s.revision &&
    investigation.workspace_id === s.workspace_id && investigation.release_id === s.release_id &&
    investigation.project_id === s.project_id && checked.length === s.runs.length && s.runs.length &&
    canonical(investigation.runs) === canonical(s.runs) && canonical(investigation.proposals) === canonical(s.proposals))
  api.signal.throwIfAborted()
  return blob
}

type Sources = {source:string;checker:string;source_sha256:string;checker_sha256:string}
export async function inputs(api:Client,signal:AbortSignal) {
  const sources = await api.read<Sources>('/guided/sources',{signal})
  requireMatch(await sha256(bytes(sources.source).buffer) === sources.source_sha256 &&
    await sha256(bytes(sources.checker).buffer) === sources.checker_sha256)
  const contract = await api.read<object>('/contracts/fifo-v1',{signal})
  return {...sources,contract}
}
