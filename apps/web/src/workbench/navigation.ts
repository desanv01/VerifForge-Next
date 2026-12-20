import { initialTab, migrate, reducer, validTab } from './state'
import type { CaseId, Preferences, Saved, Tab, Workspace } from './types'

export const activeTab = (state: Preferences) => state.tabs.find(tab => tab.kind === state.active) ?? null

// The workspace and catalog name the precise admission. Each side is also
// explicit so a locator can never resolve to a newer case or an equal-byte row.
export function fragment(workspace: Workspace, tab: Tab | null) {
  const { workspace_id, status, fifo, catalog_sha256 } = workspace.catalog
  const path = ['w', workspace_id, catalog_sha256]
  if (!tab) path.push('home')
  else {
    path.push(tab.kind)
    if (tab.kind !== 'fifo') path.push(status!.version_id, status!.version_sha256, tab.case_id, 'transfer', String(tab.transfer))
    if (tab.kind === 'compare') path.push(tab.right, tab.side, tab.swapped ? 'reverse' : 'forward')
    if (tab.kind === 'fifo' || tab.right === 'fifo') path.push(fifo!.record_key)
    path.push('cycle', String(tab.cycle), tab.panel)
    if (tab.row) path.push('row', tab.row, String(tab.offset))
  }
  return '#/' + path.map(encodeURIComponent).join('/')
}

export function resolveFragment(hash: string, workspace: Workspace): Tab | null | 'invalid' {
  if (!hash.startsWith('#/w/') || hash.length > 4096) return 'invalid'
  try {
    const [id, digest, kind, ...parts] = hash.slice(4).split('/').map(decodeURIComponent)
    const { catalog } = workspace
    if (id !== catalog.workspace_id) return 'invalid'
    // Short forms for the two immutable, single-record locators.
    if (digest === 'fifo' && kind === catalog.fifo?.record_key && parts.length === 2 && parts[0] === 'cycle' &&
        /^(0|[1-9]|1[0-7])$/.test(parts[1])) return { ...initialTab('fifo'), cycle: Number(parts[1]) }
    if (digest === 'status' && kind === catalog.status?.version_id && parts.length === 3 &&
        parts[1] === 'transfer' && /^[0-8]$/.test(parts[2])) {
      const tab = { ...initialTab('status'), case_id: parts[0] as CaseId, panel: 'transfers' as const, transfer: Number(parts[2]) }
      return validTab(tab, workspace) ? tab : 'invalid'
    }
    if (digest !== catalog.catalog_sha256) return 'invalid'
    if (kind === 'home') return hash === fragment(workspace, null) ? null : 'invalid'
    if (kind !== 'status' && kind !== 'compare' && kind !== 'fifo') return 'invalid'
    const tab = initialTab(kind)
    if (kind !== 'fifo') {
      const [, , label, , transfer] = parts.splice(0,5)
      tab.case_id = label as CaseId
      tab.transfer = Number(transfer)
    }
    if (kind === 'compare') {
      tab.right = parts.shift() as Tab['right']
      tab.side = parts.shift() as Tab['side']
      tab.swapped = parts.shift() === 'reverse'
    }
    if (kind === 'fifo' || tab.right === 'fifo') parts.shift()
    const [, cycle, panel, , row, offset] = parts
    tab.cycle = Number(cycle)
    tab.panel = panel as Tab['panel']
    if (row) { tab.row = row; tab.offset = Number(offset) }
    return validTab(tab, workspace) && hash === fragment(workspace, tab) ? tab : 'invalid'
  } catch { return 'invalid' }
}

export function startState(workspace: Workspace, saved: Saved, hash: string) {
  const base = saved.state ?? migrate(workspace)
  const stale = saved.stale || (!saved.state && workspace.data?.selection === 'unavailable')
  if (!hash) return { state: base, issue: stale ? 'stale' as const : null }
  const tab = resolveFragment(hash, workspace)
  if (tab === 'invalid') return { state: base, issue: 'invalid' as const }
  const previous = base.tabs.find(t => t.kind === tab?.kind)
  if (tab && previous && fragment(workspace, previous) === fragment(workspace, tab)) tab.scroll = previous.scroll
  return { state: reducer(base, { type: 'open', tab }), issue: stale ? 'stale' as const : null }
}
