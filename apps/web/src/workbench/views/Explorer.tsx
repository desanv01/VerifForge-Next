import { useState } from 'react'
import type { KeyboardEvent } from 'react'
import { TEXT_PREVIEW_LIMIT } from '../../RecordedArtifactPreview'
import { Overlay } from '../Controls'
import type { CaseId, ViewProps } from '../types'
import { cases, caseTab, evidenceFiles, family, fileTab, hex, program, short, statusPair } from './evidence'
import type { EvidenceFile, Run } from './evidence'
import { Copy, Facts, Icon } from './shared'
import { decode, Download, useBytes } from './bytes'

const pageSize = 96
const groupOrder: (CaseId | null)[] = ['bad', 'bad-replay', 'candidate', 'candidate-replay', null]
const favorites = ['firmware.bin', 'firmware.elf', 'registers.h', 'candidate.diff', 'observation.json', 'main.c']
const ascii = (n: number) => n >= 32 && n <= 126 ? String.fromCharCode(n) : '.'
const digits = (n: number, width = 2) => hex(n, width).slice(2)

export function currentFile({ tab, data }: ViewProps) {
  return evidenceFiles(data).find(f => f.artifact.id === tab.row && (!f.caseId || f.caseId === tab.case_id))
}

export function EvidenceActions({ view, file }: { view: ViewProps; file: EvidenceFile }) {
  const { data, tab, navigate } = view
  const { selected } = statusPair(data, tab)
  const related = family(data, selected)
  return <>
    {related && file.name === 'firmware.bin' && <button onClick={() => navigate({
      ...caseTab(tab, selected), kind: 'compare', right: related.label,
    })}><Icon name="swap" />Compare {selected.replayOfExecution ? 'parent' : 'replay'}</button>}
    <Download view={view} file={file} />
  </>
}

function QuickPreview({ view, file }: { view: ViewProps; file: EvidenceFile }) {
  const bytes = useBytes(view, file)
  if (file.artifact.size > TEXT_PREVIEW_LIMIT) return <p>Preview limited to 64 KiB. Open the file for download.</p>
  if (!bytes) return <p role="status">Verifying original bytes…</p>
  const text = decode(bytes)
  const hexRows = Array.from({ length: Math.ceil(Math.min(pageSize, bytes.length) / 8) }, (_, i) =>
    digits(i * 8, 8) + '  ' + Array.from(bytes.subarray(i * 8, i * 8 + 8), b => digits(b)).join(' '))
  return <>
    <p>{file.caseId ? cases[file.caseId] : 'Shared'} · {bytes.length} bytes · Row {short(file.artifact.id)}</p>
    {text === undefined && bytes.length > pageSize && <p>First {pageSize} bytes shown.</p>}
    <pre tabIndex={0} aria-label="Verified quick preview">{text ?? hexRows.join('\n')}</pre>
  </>
}

function FileTree({ view, files, selected }: { view: ViewProps; files: EvidenceFile[]; selected?: EvidenceFile }) {
  const { data, tab, navigate } = view
  const [filter, setFilter] = useState('')
  const needle = filter.trim().toLowerCase()
  const [all, setAll] = useState(false)
  const [preview, setPreview] = useState<EvidenceFile | null>(null)
  const groups = groupOrder.map(id => ({
    id, label: id ? cases[id] : 'Shared evidence',
    rows: files.filter(f => f.caseId === id && [f.name, f.artifact.id, ...f.artifact.roles,
      f.artifact.sha256, f.artifact.attemptId].join(' ').toLowerCase().includes(needle))
      .sort((a, b) => (favorites.indexOf(a.name) + 1 || 99) - (favorites.indexOf(b.name) + 1 || 99)),
  })).filter(group => group.rows.length > 0)
  return <aside className="iv-tree" aria-label="Artifact browser">
    <h2>Case evidence</h2>
    <p>{files.length} in the investigation</p>
    <label className="iv-filter"><Icon name="find" />
      <input type="search" aria-label="Filter artifacts" placeholder="Filter artifacts" value={filter}
        onChange={e => setFilter(e.target.value)} /></label>
    {groups.length === 0 && <p role="status">No matching artifacts. <button className="iv-link"
      onClick={() => setFilter('')}>Clear filter</button></p>}
    {groups.map(({ id, label, rows }) => {
      const current = selected ? selected.caseId === id : tab.case_id === id
      return <details key={label + String(current) + String(!!needle)} open={!!needle || current}>
        <summary><Icon name="folder" />{label}</summary>
        <div>{rows.map((file, i) => {
          const active = file.artifact.id === selected?.artifact.id
          if (i >= 6 && !active && !needle && !all) return null
          return <button key={file.artifact.id} className="iv-link" aria-current={active ? 'true' : undefined}
            title={file.name + ' · Space to preview'} aria-keyshortcuts="Space"
            onKeyDown={event => {
              if (event.key !== ' ' || event.altKey || event.metaKey || event.ctrlKey || event.shiftKey) return
              event.preventDefault()
              if (!event.repeat) setPreview(file)
            }}
            onClick={() => navigate(fileTab(data, tab, file))}>
            <Icon name={/\.(h|c|sv|S|v)$/.test(file.name) ? 'code' : 'file'} />{file.name}</button>
        })}
          {rows.length > 6 && !needle && <button className="iv-link" aria-expanded={all}
            onClick={() => setAll(v => !v)}>{all ? 'Show fewer files ↑' : 'Show all files ↓'}</button>}
        </div>
      </details>
    })}
    <p>Space to preview · Esc to return</p>
    {preview && <Overlay mode="quick" label={'Preview · ' + preview.name} dismiss={() => setPreview(null)}>
      <QuickPreview view={view} file={preview} />
    </Overlay>}
  </aside>
}

function HexPreview({ bytes, view, file }: { bytes: Uint8Array; view: ViewProps; file: EvidenceFile }) {
  const { tab, navigate } = view
  const start = Math.floor(tab.offset / pageSize) * pageSize
  const end = Math.min(start + pageSize, bytes.length)
  const selected = bytes[tab.offset]
  const [textMode, setTextMode] = useState(!/\.(elf|bin|o)$/.test(file.name))
  const text = textMode && decode(bytes)
  function move(offset: number, focus = false) {
    if (offset < 0 || offset >= bytes.length) return
    navigate({ ...tab, offset }, true)
    if (focus) requestAnimationFrame(() => document.querySelector<HTMLButtonElement>('.iv-hex [aria-pressed=true]')?.focus())
  }
  function key(e: KeyboardEvent, offset: number) {
    if (e.altKey || e.metaKey || e.ctrlKey || e.shiftKey) return
    const positions: Record<string, number> = { ArrowRight: offset + 1, ArrowLeft: offset - 1, ArrowDown: offset + 8,
      ArrowUp: offset - 8, Home: 0, End: bytes.length - 1, PageDown: Math.min(bytes.length - 1, offset + pageSize),
      PageUp: Math.max(0, offset - pageSize) }
    if (positions[e.key] !== undefined) { e.preventDefault(); move(positions[e.key], true) }
  }
  return <section className="iv-preview" aria-label="Verified artifact preview">
    <div className="iv-modes">
      <button className="iv-link" aria-pressed={!textMode} onClick={() => setTextMode(false)}>Hex</button>
      <button className="iv-link" aria-pressed={textMode} onClick={() => setTextMode(true)}>Text</button>
      <code>{textMode || !bytes.length ? bytes.length + ' bytes' : hex(start, 2) + ' – ' + hex(end - 1, 2)}</code>
    </div>
    {!bytes.length ? <p>Verified empty file.</p> : textMode ?
      text === undefined ? <p>This file has no plain UTF-8 preview. Choose Hex or download the verified file.</p> :
        <pre tabIndex={0} aria-label="Verified recorded text">{text}</pre> :
      <>
        <div className="iv-scroll" role="region" aria-label="Hexadecimal bytes" tabIndex={0}>
          <table className="iv-hex">
            <caption className="iv-sr">Verified file bytes. Use arrows to select, Home or End for the first or last byte.</caption>
            <thead><tr><th scope="col">Offset</th>
              {Array.from({ length: 8 }, (_, n) => <th scope="col" key={n}>{digits(n)}</th>)}
              <th scope="col">ASCII</th></tr></thead>
            <tbody>{Array.from({ length: Math.ceil((end - start) / 8) }, (_, i) => {
              const pos = start + i * 8
              const group = Array.from(bytes.subarray(pos, pos + 8))
              return <tr key={pos} className={tab.offset >= pos && tab.offset < pos + 8 ? 'iv-picked' : ''}>
                <th scope="row">{digits(pos, 8)}</th>
                {group.map((n, j) => <td key={j}><button className="iv-link" aria-pressed={tab.offset === pos + j}
                  aria-label={'Offset ' + hex(pos + j, 2) + ', byte ' + hex(n, 2)} tabIndex={tab.offset === pos + j ? 0 : -1}
                  onClick={() => move(pos + j)} onKeyDown={e => key(e, pos + j)}>{digits(n)}</button></td>)}
                {group.length < 8 && <td colSpan={8 - group.length} />}
                <td>{group.map(ascii).join('')}</td>
              </tr>
            })}</tbody>
          </table>
        </div>
        <div className="iv-row iv-pages">
          {start > 0 && <button className="iv-link" onClick={() => move(start - pageSize)}>← Previous</button>}
          <span>{start + 1}–{end} of {bytes.length} bytes</span>
          {end < bytes.length && <button className="iv-link" onClick={() => move(end)}>Next page →</button>}
        </div>
        <button className="iv-link iv-mobile" onClick={view.showInspector}>Inspect byte {hex(selected, 2)} at {hex(tab.offset, 2)}</button>
      </>}
  </section>
}

function Preview({ view, file }: { view: ViewProps; file: EvidenceFile }) {
  const bytes = useBytes(view, file)
  if (file.artifact.size > TEXT_PREVIEW_LIMIT) return <p>Preview limited to 64 KiB. Download the verified file to view all bytes.</p>
  if (!bytes) return <p role="status">Verifying file length and SHA-256…</p>
  return <HexPreview bytes={bytes} view={view} file={file} />
}

export function Explorer({ view }: { view: ViewProps }) {
  const files = evidenceFiles(view.data), file = currentFile(view)
  if (view.tab.row && !file) return <p role="alert">This association is unavailable. Select another case.</p>
  return <div className="iv-explorer">
    <FileTree view={view} files={files} selected={file} />
    <div data-vf-focus="selected" tabIndex={-1} className="iv-file">
      {file ? <Preview key={file.artifact.id} file={file} view={view} /> :
        <><h2>Exact case evidence</h2><p>Select a file to verify its contents.</p>
          <Lineage view={view} run={statusPair(view.data, view.tab).selected} /></>}
    </div>
  </div>
}

export function Lineage({ view, run }: { view: ViewProps; run: Run }) {
  const { data, tab, navigate } = view
  const peer = family(data, run)
  const runs = peer ? run.replayOfExecution ? [peer, run] : [run, peer] : [run]
  return <section className="iv-lineage"><h3>Program lineage</h3>
    {runs.map(item => {
      const file = program(data, item)
      return <button className="iv-link" key={item.label} aria-current={item === run ? 'true' : undefined}
        onClick={() => navigate(fileTab(data, tab, file))}>
        <strong>{cases[item.label]}</strong>
        <code title={file.artifact.id}>Row {short(file.artifact.id)}</code>
        <code title={item.externalRunId}>Attempt {short(item.externalRunId)}</code>
      </button>
    })}
  </section>
}
export function FileInspector({ view }: { view: ViewProps }) {
  const { tab, data } = view
  const { selected } = statusPair(data, tab)
  const file = currentFile(view), bytes = useBytes(view, file)
  if (!file) return <><h2>Investigation evidence</h2><Facts rows={[
    ['Project', data.project], ['Investigation', data.detail.investigationId], ['Version', data.detail.id],
    ['Associations', data.artifacts.length], ['Total bytes', data.detail.totalBytes.toLocaleString()],
  ]} /></>
  const row = file.artifact, value = bytes?.[tab.offset], peer = family(data, selected)
  const sibling = file.name === 'firmware.bin' && peer ? program(data, peer).artifact : undefined
  const shared = sibling && sibling.sha256 === row.sha256 && sibling.size === row.size &&
    sibling.id !== row.id && sibling.attemptId !== row.attemptId
  return <>
    {value !== undefined && <section>
      <div className="iv-row"><h2>Byte inspector</h2><Copy value={hex(value, 2)} label="selected byte" /></div>
      <div className="iv-row iv-byte" aria-live="polite"><strong>{hex(value, 2)}</strong><code>Offset {hex(tab.offset, 2)}</code></div>
      <div className="iv-bits">{value.toString(2).padStart(8, '0').split('').map((bit, i) =>
        <span key={i} className={bit === '1' ? 'iv-one' : ''} title={'Bit ' + (7 - i)}><span className="iv-sr">Bit {7 - i} </span>{bit}</span>)}</div>
      <div className="iv-row">Unsigned value <code>{value}</code></div>
    </section>}
    {file.name === 'firmware.bin' && <Lineage view={view} run={selected} />}
    <section>
      <h3 className="iv-kicker">{shared && 'Shared '}SHA-256</h3>
      <div className="iv-row"><code title={row.sha256}>{short(row.sha256)}</code><Copy value={row.sha256} label="SHA-256" /></div>
      {shared && <p className="iv-ok"><Icon name="check" />Matches both {row.size}-byte files</p>}
      <details><summary>Exact association</summary>
        <Facts rows={[['Project', data.detail.projectId], ['Investigation', data.detail.investigationId],
          ['Version', data.detail.id], ['Revision', row.revisionId], ['Attempt', row.attemptId ?? 'Shared evidence'],
          ['Logical file', file.name], ['Artifact', row.artifactId], ['Row', row.id], ['Role', row.roles.join(', ')],
          ['File SHA-256', row.sha256], ['Bytes', row.size]]} />
      </details>
      <button className="iv-link" onClick={() => view.navigate(caseTab(tab, selected))}>Return to {cases[selected.label]}</button>
    </section>
  </>
}
