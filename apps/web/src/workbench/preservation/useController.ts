import { useEffect, useRef, useState } from 'react'
import { active, Controller, pair, Refusal } from './api'
import type { Download, Preview, Session } from './api'

const lost = 'Connection lost. Results are stale. Check the controller, then reconcile the run or pair again.'
const expired = 'Access ended. Request a fresh pairing code from the Windows controller.'

export function useController() {
  const [tab] = useState(() => crypto.randomUUID())
  const [session, setSession] = useState<Session>()
  const [preview, setPreview] = useState<Preview>()
  const [busy, setBusy] = useState(false)
  const [stale, setStale] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const pending = useRef<{controller: AbortController; background: boolean} | null>(null)
  const s = session?.state
  const last = s?.operations.at(-1)

  function stop() {
    pending.current?.controller.abort()
    pending.current = null
    setBusy(false)
    setPreview(undefined)
    setNotice('')
  }
  function end(message: string) {
    stop()
    setSession(undefined)
    setStale(false)
    setError(message)
  }
  function freeze(message: string) {
    stop()
    setStale(true)
    setError(message)
  }

  useEffect(() => () => pending.current?.controller.abort(), [])
  useEffect(() => {
    if (!session) return
    const remaining = Date.parse(session.expiresAt) - Date.now()
    const timer = window.setTimeout(() => end(expired), remaining)
    const offline = () => freeze(lost)
    const hide = () => end(expired)
    window.addEventListener('offline',offline)
    window.addEventListener('pagehide',hide)
    return () => {
      window.clearTimeout(timer)
      window.removeEventListener('offline',offline)
      window.removeEventListener('pagehide',hide)
    }
  }, [session?.expiresAt])

  async function run<T>(read: (signal: AbortSignal) => Promise<T>, accept: (value: T) => void,
                        background = false) {
    if (pending.current && (background || !pending.current.background)) return
    pending.current?.controller.abort()
    const controller = new AbortController()
    pending.current = {controller,background}
    if (!background) {
      setBusy(true)
      setError('')
      setNotice('')
    }
    try {
      const result = await read(controller.signal)
      if (!controller.signal.aborted) accept(result)
    } catch (err) {
      if (controller.signal.aborted) return
      const refusal = err instanceof Refusal ? err : null
      if (!session) {
        setError(refusal?.message ?? 'Could not pair. Check the controller and request a new code.')
      } else if (refusal?.status === 401) {
        end(expired)
      } else if (refusal && [400,403,404,412].includes(refusal.status)) {
        setPreview(undefined)
        setError(refusal.message)
      } else {
        freeze(refusal ? refusal.message + ' Results are stale. Reconcile before continuing.' : lost)
      }
    } finally {
      if (pending.current?.controller === controller) {
        pending.current = null
        setBusy(false)
      }
    }
  }

  function api(signal: AbortSignal) { return new Controller(tab, signal, session!) }

  function reconcile(background = false) {
    void run(signal => api(signal).state(), next => {
      const source = next.state.availability
      if (preview && (preview.generation !== next.state.generation || preview.stage !== next.state.nextStage ||
          !source.ready || source.pin !== preview.pin || source.destination !== preview.destination ||
          source.source !== preview.source || active(next.state.operations.at(-1)))) {
        setPreview(undefined)
        setError('Run inputs changed. Review a new preview before approving.')
      }
      setSession(next)
      setStale(false)
      if (!background) setNotice('Run reconciled with the controller.')
    }, background)
  }
  useEffect(() => {
    if (!session || stale || busy) return
    const timer = window.setInterval(() => reconcile(true),active(last) ? 1500 : preview ? 4000 : 15000)
    const refresh = () => reconcile(true)
    window.addEventListener('focus',refresh)
    return () => {
      window.clearInterval(timer)
      window.removeEventListener('focus',refresh)
    }
  }, [session, stale, busy, preview])
  useEffect(() => {
    if (!preview) return
    const timer = window.setTimeout(() => {
      setPreview(undefined)
      setError('Preview expired. Request a new preview and console code.')
    }, Date.parse(preview.expiresAt) - Date.now())
    return () => window.clearTimeout(timer)
  }, [preview])

  function approve(approval: string) {
    if (!session?.writer || stale || busy || !preview || preview.generation !== session.state.generation ||
        preview.stage !== session.state.nextStage || Date.parse(preview.expiresAt) <= Date.now()) return
    const operationId = crypto.randomUUID()
    const previewId = preview.previewId
    setPreview(undefined)
    void run(signal => api(signal).state('approve',{previewId,operationId,approval}), next => {
      if (!next.state.operations.some(op => op.operationId === operationId && op.stage === preview.stage))
        return freeze('Acknowledgment missing. Reconcile the operation in the journal before taking any further action.')
      setSession(next)
    })
  }
  function cancel() {
    if (!last || last.execution !== 'running' || !session?.writer || stale || busy) return
    void run(signal => api(signal).state('cancel',{operationId:last.operationId}), setSession)
  }

  return {
    session, preview, busy, stale, error, notice, approve, cancel,
    connect(code: string) { void run(signal => pair(tab, signal, code), setSession) },
    disconnect() {
      if (stale) end('Local access cleared. Check session revocation in the Windows controller before pairing again.')
      else void run(signal => api(signal).unpair(), () => end(''))
    },
    refresh() { reconcile() },
    review() {
      if (!stale && session?.writer && !preview) void run(signal => api(signal).preview(), setPreview)
    },
    dismiss() { setPreview(undefined) },
    download(file: Download, version?: string) {
      if (!stale) void run(signal => api(signal).download(file,version), () => setNotice('Verified size and SHA-256 for ' + file.name + '. Download started.'))
    },
  }
}
export type Controls = ReturnType<typeof useController>
