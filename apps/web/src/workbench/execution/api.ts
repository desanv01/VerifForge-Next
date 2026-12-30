import { parseInvestigationJson } from '../../engineeringInvestigationApi'
import { checkCampaign, checkPreview, checkSummary, digest, requireMatch, validID } from './model'
import type { BlobRef, Campaign, Comparison, Events, Preview, Project, Scope, Summary } from './model'

const meta = (name: string) => document.querySelector<HTMLMetaElement>('meta[name="veriforge-' + name + '"]')?.content
const arithmetic = () => meta('profile') === 'arithmetic'
const axiLite = () => meta('profile') === 'axi_lite'
const guided = () => meta('profile') === 'guided'
const riscv = () => meta('profile') === 'riscv'
const firmware = () => meta('profile') === 'firmware'
const recovery = () => meta('profile') === 'recovery'
const vivado = () => meta('profile') === 'vivado'
const axiSession = () => JSON.stringify([meta('workspace'),meta('generation'),meta('release')])
const proofKey = () => vivado() ? 'veriforge.vivado.' + axiSession() :
  recovery() ? 'veriforge.recovery.' + axiSession() :
  firmware() ? 'veriforge.firmware.' + axiSession() :
  riscv() ? 'veriforge.riscv.' + axiSession() : guided() ? 'veriforge.guided.' + axiSession() :
  axiLite() ? 'veriforge.axi_lite.' + axiSession() : 'veriforge.' + (arithmetic() ? 'arithmetic.' : 'fifo.') + JSON.stringify([meta('workspace'),meta('generation')])
const preferenceKey = (key:string) => vivado() ? 'vf.vivado.1.' + meta('workspace') + '.' + key :
  recovery() ? 'vf.recovery.1.' + meta('workspace') + '.' + key :
  firmware() ? 'vf.firmware.1.' + meta('workspace') + '.' + key :
  riscv() ? 'vf.riscv.1.' + meta('workspace') + '.' + key :
  guided() ? 'vf.guided.1.' + meta('workspace') + '.' + key :
  axiLite() ? 'vf.axi_lite.1.' + meta('release') + '.' + meta('workspace') + '.' + key :
  (arithmetic() ? 'vf.arithmetic.1.' + meta('release') + '.' : 'vf.fifo.1.') + meta('workspace') + '.' + key
let memory: { key: string; value: string } | undefined
function proof() {
  if (memory?.key === proofKey()) return memory.value
  try { return sessionStorage.getItem(proofKey()) } catch { return null }
}
export function forgetPairing() {
  if (memory?.key === proofKey()) memory = undefined
  try { sessionStorage.removeItem(proofKey()) } catch { /* Storage unavailable. */ }
}

export function preference<T>(key: string, fallback: T, valid: (value: T) => boolean): T {
  try {
    const value = JSON.parse(localStorage.getItem(preferenceKey(key)) ?? 'null')
    if (value !== null && valid(value)) return value
  } catch { /* A stored view has no authority over an execution request. */ }
  return fallback
}
export function remember(key: string, value: unknown) {
  try { localStorage.setItem(preferenceKey(key), JSON.stringify(value)) } catch { /* Optional. */ }
}

export async function sha256(data: ArrayBuffer) {
  const hash = await crypto.subtle.digest('SHA-256', data)
  return Array.from(new Uint8Array(hash), x => x.toString(16).padStart(2,'0')).join('')
}
export class RequestError extends Error {
  constructor(public status: number, message: string) { super(message) }
}

type Options = { body?: object; key?: string; signal?: AbortSignal; confirmation?: string; expectedStatus?: number }
async function request(path: string, session: AbortSignal, csrf?: string, options: Options = {}) {
  const { body, key } = options
  const zip = body instanceof Blob
  // Verification can re-open multiple evidence sets on a Windows bind mount.
  // This only bounds the HTTP wait. The native and job clocks are independent.
  const evidence = (firmware() && path.startsWith('/firmware/')) || (riscv() && path.startsWith('/riscv/jobs')) ||
    (arithmetic() || axiLite() || guided()) && /^\/(attempts|campaigns|repairs|exports|guided)\//.test(path)
  const signal = AbortSignal.any([session, options.signal ?? session, AbortSignal.timeout(evidence ? 120000 : zip ? 30000 : 15000)])
  const tab = proof()
  const headers: Record<string,string> = {}
  if (tab && path !== '/runtime/pair') headers['X-VF-Tab'] = tab
  if (body) {
    headers['Content-Type'] = zip ? 'application/zip' : 'application/json'
    if (csrf) headers['X-CSRF-Token'] = csrf
    if (key) headers['Idempotency-Key'] = key
    if (options.confirmation) headers['X-VF-Confirmation'] = options.confirmation
  }
  const response = await fetch('/api' + path, {
    method: body ? 'POST' : 'GET', body: zip ? body : body && JSON.stringify(body), headers,
    redirect: 'error', credentials: 'same-origin', cache: 'no-store', referrerPolicy: 'same-origin', signal,
  })
  if (!response.ok) {
    const message = response.status === 404 ? 'This saved record is unavailable. No other attempt was opened.'
      : response.status === 409 ? 'The request conflicts with the current workspace state. Refresh before continuing.'
        : response.status === 422 ? 'The workspace rejected this input. Check the plan and budget.'
          : response.status === 429 ? 'Pairing locked. Restart this workspace from the Windows launcher.'
            : response.status >= 500 ? 'Service unavailable. Check the Windows launcher and reconnect.'
              : 'Request refused. Check the selected workspace and permissions.'
    await response.body?.cancel()
    throw new RequestError(response.status, message)
  }
  if (options.expectedStatus) requireMatch(response.status === options.expectedStatus)
  return response
}

async function json<T>(response: Response): Promise<T> {
  requireMatch(response.headers.get('content-type')?.split(';')[0] === 'application/json')
  const text = await response.text()
  requireMatch(text.length <= 8 * 1024 * 1024)
  parseInvestigationJson(text) // Includes duplicate-key and nesting checks.
  return JSON.parse(text) as T
}

export async function connect(signal: AbortSignal, code?: string) {
  const raw = await json<Scope & {tab_proof?: string}>(await request(code ? '/runtime/pair' : '/runtime/status',
    signal, undefined, { body: code ? { code } : undefined }))
  signal.throwIfAborted()
  const { tab_proof, ...s } = raw
  if (!s.workspace_id || s.workspace_id !== meta('workspace') || !s.generation || s.generation !== meta('generation') ||
      !s.release_id || s.release_id !== meta('release')) {
    if (recovery()) throw new Error('Workspace or release changed. Reopen Controlled recovery from the Windows launcher.')
    if (vivado()) throw new Error('Workspace or release changed. Reopen Vivado studies from the Windows launcher.')
    throw new Error('Workspace or release changed. Reopen ' + (firmware() ? 'Firmware MMIO' : axiLite() ? 'AXI-Lite' : arithmetic() ? 'Arithmetic' : 'FIFO') + ' studies from the Windows launcher.')
  }
  if (s.state === 'ready') {
    requireMatch(s.paired && s.csrf_token && s.expires_at * 1000 > Date.now() && s.capabilities?.data === 'ready')
    if (code) {
      requireMatch(tab_proof && /^[A-Za-z0-9_-]{43}$/.test(tab_proof))
      memory = { key: proofKey(), value: tab_proof }
      try { sessionStorage.setItem(proofKey(),tab_proof) } catch { /* Re-pair on reload. */ }
    }
    requireMatch(proof())
  }
  return s
}

export class Client {
  constructor(private session: Scope, public signal: AbortSignal, private block: () => void,
              private disconnect?: () => void, private canWrite?: () => boolean) {}

  private async fetch(path: string, options: Options) {
    this.signal.throwIfAborted()
    if (options.body && this.canWrite && !this.canWrite()) throw new Error('Reconnect and verify the workspace before writing.')
    if (this.session.expires_at * 1000 <= Date.now()) {
      this.block()
      throw new Error('Access expired.')
    }
    try {
      return await request(path, this.signal, this.session.csrf_token, options)
    } catch (e) {
      if (e instanceof RequestError && [401,403].includes(e.status)) this.block()
      if (e instanceof TypeError && !options.signal?.aborted) this.disconnect?.()
      throw e
    }
  }

  async read<T>(path: string, options: Options = {}): Promise<T> {
    const value = await json<T>(await this.fetch(path,options))
    this.signal.throwIfAborted()
    options.signal?.throwIfAborted()
    return value
  }

  // Retry only on another deliberate action. Keep the operation key if the
  // acknowledgement was lost. A subsequent confirmed action gets a fresh key.
  async submit<T>(path: string, body: object, validate: (value: T) => void|Promise<void>, confirmation?: string,
                  recoverTimeout?: () => Promise<T>) {
    const hash = await sha256(new TextEncoder().encode(JSON.stringify(confirmation ? [path,body,confirmation] : [path,body])).buffer)
    const keyName = vivado() ? 'vf.vivado.request.' + axiSession() + '.' + hash :
      recovery() ? 'vf.recovery.request.' + axiSession() + '.' + hash :
      firmware() ? 'vf.firmware.request.' + axiSession() + '.' + hash :
      riscv() ? 'vf.riscv.request.' + axiSession() + '.' + hash :
      guided() ? 'vf.guided.request.' + axiSession() + '.' + hash :
      axiLite() ? 'vf.axi_lite.request.' + axiSession() + '.' + hash :
      (arithmetic() ? 'vf.arithmetic.request.' : 'vf.request.') + this.session.workspace_id + '.' + hash
    let key = pending.get(keyName)
    try { key ??= sessionStorage.getItem(keyName) ?? undefined } catch { /* Optional. */ }
    if (!key || !/^[0-9a-f-]{36}$/.test(key)) key = crypto.randomUUID()
    pending.set(keyName,key)
    try { sessionStorage.setItem(keyName,key) } catch { /* Memory fallback. */ }
    let value: T
    try {
      value = await this.read<T>(path, { body, key, confirmation, expectedStatus:confirmation ? 202 : undefined })
    } catch (error) {
      if (this.signal.aborted || !recoverTimeout || !(error instanceof Error) || error.name !== 'TimeoutError') throw error
      value = await recoverTimeout()
    }
    await validate(value)
    pending.delete(keyName)
    try { sessionStorage.removeItem(keyName) } catch { /* Memory fallback. */ }
    return value
  }

  async projects(signal: AbortSignal) {
    const { items } = await this.read<{items: Project[]}>('/projects',{signal})
    requireMatch(items.length === 2 && new Set(items.map(x => x.id)).size === 2)
    for (const p of items) {
      requireMatch(p.adapter_id === 'rtl.fifo.v1')
      checkPreview(p,p.id)
    }
    return items.sort((a,b) => a.id.localeCompare(b.id))
  }

  async list(signal: AbortSignal) {
    const rows: Summary[] = []
    let total = 0
    do {
      const page = await this.read<{items: Summary[]; total: number}>('/campaigns?offset=' + rows.length + '&limit=50',{signal})
      total = page.total
      requireMatch(Number.isSafeInteger(total) && total >= 0 && (page.items.length || rows.length >= total))
      rows.push(...page.items.map(checkSummary))
    } while (rows.length < total)
    requireMatch(new Set(rows.map(x => x.id)).size === rows.length)
    return rows
  }

  async campaign(id: string, attempt: string | undefined, signal: AbortSignal) {
    requireMatch(validID(id))
    return checkCampaign(await this.read<Campaign>('/campaigns/' + id,{signal}),id,attempt)
  }

  async events(id: string, signal: AbortSignal) {
    const data = await this.read<Events>('/campaigns/' + id + '/events?after=0',{signal})
    requireMatch(data.campaign_id === id && data.items.every((x,i,list) => !i || x.sequence > list[i-1].sequence))
    return data.items
  }

  async compare(first: string, second: string, signal: AbortSignal) {
    requireMatch(validID(first) && validID(second) && first !== second)
    const c = await this.read<Comparison>('/attempts/' + first + '/compare/' + second,{signal})
    requireMatch(c.first_id === first && c.second_id === second)
    return c
  }

  async binary(path: string, mime: string, expected: BlobRef | null, signal: AbortSignal, filename?: string) {
    const response = await this.fetch(path,{signal})
    const h = response.headers, sha = h.get('X-Content-SHA256'), length = h.get('content-length')
    requireMatch(response.status === 200 && h.get('content-type')?.split(';')[0] === mime &&
      (!filename || h.get('content-disposition') === 'attachment; filename="' + filename + '"') &&
      digest(sha) && length && /^\d+$/.test(length) && Number(length) <= (riscv() || firmware() ? 40 : 20) * 1024 * 1024 &&
      (!expected || (expected.size_bytes === Number(length) && expected.sha256 === sha)))
    const raw = await response.arrayBuffer()
    requireMatch(raw.byteLength === Number(length) && await sha256(raw) === sha)
    this.signal.throwIfAborted()
    signal.throwIfAborted()
    return new Blob([raw],{type:mime})
  }
}
const pending = new Map<string,string>()
