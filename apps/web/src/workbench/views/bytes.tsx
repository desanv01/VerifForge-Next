import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { readArtifactBytes, TEXT_PREVIEW_LIMIT } from '../../RecordedArtifactPreview'
import { tabHeaders } from '../../recordedTab'
import type { FifoData, ViewProps } from '../types'
import type { EvidenceFile } from './evidence'
import { Icon } from './shared'

function assertActive({ session, runtime }: ViewProps) {
  session.throwIfAborted()
  if (document.hidden || runtime.state !== 'ready' || runtime.expires_at * 1000 <= Date.now()) {
    throw new Error('Access requires verification.')
  }
}

export function useBytes(view: ViewProps, file?: EvidenceFile) {
  const { runtime, data, session, onAccessLost } = view
  const { detail } = data
  const a = file?.artifact
  const preview = useQuery({
    queryKey: ['workbench-preview', runtime.workspace_id, runtime.generation, view.catalog_sha256, detail.projectId,
      detail.investigationId, detail.revisionId, detail.id, detail.contentHash, file?.caseId, file?.name,
      a?.attemptId, a?.id, a?.sha256, a?.size],
    queryFn: async ({ signal }) => {
      assertActive(view)
      const bytes = await readArtifactBytes(detail, a!, AbortSignal.any([signal, session]), true)
      assertActive(view)
      return bytes
    },
    enabled: !!a && a.size <= TEXT_PREVIEW_LIMIT && !session.aborted,
    staleTime: Infinity, gcTime: 0, retry: false, networkMode: 'always',
  })
  useEffect(() => {
    if (preview.isError && !session.aborted) onAccessLost()
  }, [preview.isError, session, onAccessLost])
  return session.aborted || preview.isError ? undefined : preview.data
}

export function decode(bytes?: Uint8Array) {
  if (!bytes) return
  try {
    const text = new TextDecoder('utf-8', { fatal: true }).decode(bytes)
    if (!text.includes('\0')) return text
  } catch { /* Invalid UTF-8 can still be examined in hex. */ }
}

// One enrolled historical fixture. Do not treat the server response or file
// name as authority to change either the length or the retained SHA-256.
const stimulusDigest = '4dc7c1d7edd4197addfa6cbbec9b6936550db43389036918c9cd8c41025f0417'
export async function readStimulus(fifo: FifoData, signal: AbortSignal) {
  const size = fifo.stimulus_bytes
  if (size !== 1313 || fifo.stimulus_sha256 !== stimulusDigest || !/^[a-f0-9]{64}$/.test(fifo.record_key)) {
    throw new Error('Unrecognized recording.')
  }
  const res = await fetch('/api/recorded/fifo/' + fifo.record_key + '/stimulus', {
    headers: tabHeaders(), cache: 'no-store', redirect: 'error', signal: AbortSignal.any([signal, AbortSignal.timeout(10000)]),
  })
  if (res.status !== 200 || !res.body || res.headers.get('Content-Type') !== 'application/json' ||
      res.headers.get('Content-Disposition') !== 'attachment; filename="stimulus.json"' ||
      res.headers.get('X-Content-SHA256') !== stimulusDigest) {
    await res.body?.cancel()
    throw new Error('Stimulus unavailable.')
  }
  const bytes = new Uint8Array(size)
  const reader = res.body.getReader()
  let count = 0
  try {
    while (true) {
      const { value, done } = await reader.read()
      if (done) break
      if (count + value.length > size) { await reader.cancel(); throw new Error('Oversize stimulus.') }
      bytes.set(value, count)
      count += value.length
    }
  } finally { reader.releaseLock() }
  const digest = await crypto.subtle.digest('SHA-256', bytes)
  if (count !== size || Array.from(new Uint8Array(digest), x => x.toString(16).padStart(2, '0')).join('') !== stimulusDigest) {
    throw new Error('Stimulus identity changed.')
  }
  signal.throwIfAborted()
  return bytes
}

type Subject = { file: EvidenceFile; fifo?: never } | { fifo: FifoData; file?: never }
type DownloadProps = Subject & { view: ViewProps; label?: string; secondary?: boolean }

export function Download(props: DownloadProps) {
  const { tab, runtime } = props.view
  const key = [runtime.workspace_id, runtime.generation, props.view.catalog_sha256, props.file ? props.file.artifact.id : props.fifo.record_key, tab.kind,
    tab.panel, tab.row, tab.offset, tab.case_id, tab.right, tab.side, tab.swapped, tab.cycle, tab.transfer].join('/')
  return <VerifiedDownload key={key} {...props} />
}
function VerifiedDownload({ view, label, file, fifo, secondary }: DownloadProps) {
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState('')
  const active = useRef<AbortController | null>(null)
  const url = useRef<string | null>(null)
  const { session } = view
  useLayoutEffect(() => {
    if (!view.checking || !active.current) return
    active.current.abort()
    active.current = null
    setBusy(false)
    setNotice('Download paused for verification. Choose Download again when ready.')
  }, [view.checking])
  useLayoutEffect(() => {
    function stop() {
      active.current?.abort()
      if (url.current) URL.revokeObjectURL(url.current)
      url.current = null
    }
    session.addEventListener('abort', stop, { once: true })
    return () => { session.removeEventListener('abort', stop); stop() }
  }, [session])
  async function download() {
    if (view.checking || active.current || session.aborted) return
    const operation = new AbortController()
    active.current = operation
    const signal = AbortSignal.any([session, operation.signal])
    setBusy(true)
    setNotice('')
    try {
      assertActive(view)
      const bytes = file
        ? await readArtifactBytes(view.data.detail, file.artifact, signal, true)
        : await readStimulus(fifo, signal)
      signal.throwIfAborted()
      assertActive(view)
      const link = document.createElement('a')
      const href = URL.createObjectURL(new Blob([bytes], { type: 'application/octet-stream' }))
      url.current = href
      link.href = href
      link.download = file ? file.artifact.sha256 + '.bin' : 'stimulus.json'
      try { link.click() } finally {
        window.setTimeout(() => {
          URL.revokeObjectURL(href)
          if (url.current === href) url.current = null
        }, 1000)
      }
      setNotice(bytes.length.toLocaleString() + ' bytes verified. Check downloads.')
    } catch {
      if (!signal.aborted) view.onAccessLost()
    } finally {
      if (!signal.aborted) { setBusy(false); active.current = null }
    }
  }
  return <div className="iv-download">
    <button className={secondary ? '' : 'iv-primary'} disabled={busy || session.aborted || view.checking}
      onClick={() => void download()}><Icon name="download" />{busy ? 'Verifying…' : label ??
        (fifo ? 'Download stimulus' : file.name === 'firmware.bin' ? 'Download binary' : 'Download file')}</button>
    <span role="status">{notice}</span>
  </div>
}
