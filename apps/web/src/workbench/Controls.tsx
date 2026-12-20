import { useLayoutEffect, useRef, useState, useEffect } from 'react'
import type { KeyboardEvent, ReactNode } from 'react'
import { labels, title } from './Home'
import { Icon } from './icons'
import type { Preferences, Tab } from './types'

export function useMedia(query: string) {
  const [matches, set] = useState(() => window.matchMedia?.(query).matches ?? false)
  useEffect(() => {
    const media = window.matchMedia?.(query)
    if (!media) return
    const update = () => set(media.matches)
    media.addEventListener?.('change', update)
    return () => media.removeEventListener?.('change', update)
  }, [query])
  return matches
}

export function Overlay({ label, mode, dismiss, children }: {
  label: string
  mode: string
  dismiss: () => void
  children: ReactNode
}) {
  const ref = useRef<HTMLDialogElement>(null)
  useLayoutEffect(() => {
    const node = ref.current!
    const previous = document.activeElement
    if (node.showModal) node.showModal()
    else node.setAttribute('open','')
    node.querySelector<HTMLElement>('input,button')?.focus()
    return () => {
      node.close?.()
      if (previous instanceof HTMLElement && previous.isConnected) previous.focus({ preventScroll: true })
    }
  }, [])
  return <dialog ref={ref} aria-label={label} aria-modal="true" className={'vf-dialog vf-' + mode}
    onKeyDown={event => {
      if (event.key === 'Escape' && !event.defaultPrevented) { event.preventDefault(); dismiss() }
    }}
    onCancel={event => { event.preventDefault(); dismiss() }}
    onClick={event => {
      if (event.target !== event.currentTarget) return
      const rect = event.currentTarget.getBoundingClientRect()
      if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) dismiss()
    }}>
    {mode !== 'search' && <div className="vf-dialog-head"><h2>{label}</h2>
      <button aria-label={'Close ' + label} onClick={dismiss}><Icon name="close" /></button></div>}
    {children}
  </dialog>
}

export function Splitter({ value, min, max, right, resize }: {
  value: number
  min: number
  max: number
  right?: boolean
  resize: (size: number) => void
}) {
  const origin = useRef<{ x: number; size: number } | null>(null)
  const factor = right ? -1 : 1
  const update = (size: number) => resize(Math.round(Math.max(min, Math.min(size, max))))
  return <div role="separator" aria-orientation="vertical" aria-label={right ? 'Inspector width' : 'Explorer width'}
    aria-valuenow={value} aria-valuemin={min} aria-valuemax={max} aria-valuetext={value + ' pixels'} tabIndex={0}
    className={'vf-split' + (right ? ' vf-reverse' : '')}
    onPointerDown={e => {
      e.currentTarget.setPointerCapture(e.pointerId)
      origin.current = { x: e.clientX, size: value }
    }}
    onPointerMove={e => {
      if (origin.current && e.currentTarget.hasPointerCapture(e.pointerId)) {
        update(origin.current.size + (e.clientX - origin.current.x) * factor)
      }
    }}
    onLostPointerCapture={() => { origin.current = null }}
    onDoubleClick={() => update(right ? 320 : 224)}
    onKeyDown={e => {
      if (e.ctrlKey || e.altKey || e.metaKey) return
      const jump = e.shiftKey ? 32 : 8
      const next: Record<string,number> = { Home: min, End: max, ArrowLeft: value - jump * factor, ArrowRight: value + jump * factor }
      if (Object.hasOwn(next, e.key)) { e.preventDefault(); update(next[e.key]) }
    }} />
}

export function TabBar({ prefs, activate, close, search, narrow }: {
  prefs: Preferences
  activate: (tab: Tab) => void
  close: (tab: Tab) => void
  search: () => void
  narrow: boolean
}) {
  const { tabs, active } = prefs
  if (!tabs.length) return null
  const selected = tabs.find(t => t.kind === active)
  function key(event: KeyboardEvent<HTMLButtonElement>, i: number) {
    if (event.ctrlKey || event.altKey || event.metaKey || event.shiftKey) return
    if (event.key === 'Delete') { event.preventDefault(); close(tabs[i]); return }
    const n = tabs.length
    const next: Record<string, number> = { Home: 0, End: n-1, ArrowRight: (i+1)%n, ArrowLeft: (i+n-1)%n }
    if (!Object.hasOwn(next, event.key)) return
    event.preventDefault()
    document.getElementById('vf-tab-' + tabs[next[event.key]].kind)?.focus()
  }
  return <div className="vf-tabs">
    {narrow ? <>
      <select aria-label="Open investigations" value={active} onChange={e => {
        const next = tabs.find(tab => tab.kind === e.target.value)
        if (next) activate(next)
      }}>
        {!selected && <option value="home" disabled>Switch investigation</option>}
        {tabs.map(t => <option key={t.kind} value={t.kind}>{title(t)}</option>)}
      </select>
      {selected && <button aria-label={'Close ' + labels[selected.kind]} onClick={() => close(selected)}><Icon name="close" /></button>}
    </> : <div role="tablist" aria-label="Open investigations">
      {tabs.map((tab, index) => <div role="presentation" key={tab.kind} className={tab.kind === active ? 'vf-active' : ''}>
        <button id={'vf-tab-' + tab.kind} role="tab" aria-selected={tab.kind === active}
          tabIndex={tab.kind === active || !selected && !index ? 0 : -1}
          aria-controls={'vf-panel-' + tab.kind} title={title(tab)}
          onKeyDown={event => key(event, index)} onClick={() => activate(tab)}>
          <Icon name={tab.kind} size={16} />{labels[tab.kind]}
        </button>
        <button aria-label={'Close ' + labels[tab.kind]} onClick={() => close(tab)}><Icon name="close" size={14} /></button>
      </div>)}
    </div>}
    <button aria-label="Open an investigation" onClick={search}><Icon name="plus" /></button>
  </div>
}
