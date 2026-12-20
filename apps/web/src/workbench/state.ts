import { localStatusLabels } from '../engineeringInvestigationApi'
import type { Filter, Preferences, Tab, Workspace } from './types'

export const clearFilter: Filter = { source: 'all', cases: [], type: 'all', result: 'all', sort: 'relevance' }
export const defaults: Preferences = {
  tabs: [], active: 'home', recent: [], theme: 'system', expanded: true, rail: 224,
  inspector: 320, filter: clearFilter, saved: [],
}

export function initialTab(kind: Tab['kind']): Tab {
  return {
    kind, case_id: kind === 'status' || kind === 'compare' ? 'bad' : 'candidate-replay',
    right: kind === 'compare' ? 'candidate-replay' : 'candidate', side: 'left', swapped: false,
    panel: kind === 'status' ? 'overview' : 'transfers', transfer: kind === 'fifo' ? 0 : 2,
    cycle: kind === 'fifo' ? 8 : 0, row: null, offset: 0, scroll: 0,
  }
}

export function keys(value: unknown, shape: object) {
  return !!value && typeof value === 'object' && !Array.isArray(value) &&
    Object.keys(value).length === Object.keys(shape).length &&
    Object.keys(shape).every(key => Object.hasOwn(value, key))
}
export const bounded = (value: number, low: number, high: number) =>
  Number.isSafeInteger(value) && value >= low && value <= high
const unique = (list: unknown[], cap: number) =>
  Array.isArray(list) && list.length <= cap && new Set(list).size === list.length

export function validFilter(f: Filter): boolean {
  return keys(f, clearFilter) && ['all', 'status', 'fifo'].includes(f.source) &&
    unique(f.cases, 4) && f.cases.every(label => localStatusLabels.includes(label)) &&
    ['all', 'mismatch', 'pass'].includes(f.result) && ['all', 'case', 'transfer', 'artifact', 'cycle'].includes(f.type) &&
    ['relevance', 'name'].includes(f.sort)
}
export function filterId(f: Filter) {
  return [f.source, [...f.cases].sort().join('.'), f.result, f.type, f.sort].join('/')
}

export function validTab(tab: Tab, { data, fifo }: Workspace) {
  if (!data || !keys(tab, initialTab('status')) || !['status','fifo','compare'].includes(tab.kind) ||
      !['overview','transfers','source','evidence','identity'].includes(tab.panel) ||
      !['left','right'].includes(tab.side) || typeof tab.swapped !== 'boolean' ||
      !bounded(tab.scroll, 0, 1000000) || !bounded(tab.offset, 0, 16777215) || !bounded(tab.cycle, 0, 17) ||
      !localStatusLabels.includes(tab.case_id)) return false
  if (tab.kind !== 'compare' && (tab.right !== 'candidate' || tab.swapped || tab.side !== 'left')) return false
  if (tab.kind === 'fifo') return !!fifo && tab.row === null && tab.offset === 0 &&
    tab.transfer === 0 && tab.case_id === 'candidate-replay'
  if (tab.kind === 'compare' && (tab.case_id === tab.right ||
      !(tab.right === 'fifo' ? fifo : localStatusLabels.includes(tab.right)))) return false
  const selected = data.projection.runs.filter(r => r.label === tab.case_id ||
    tab.kind === 'compare' && r.label === tab.right)
  if (!bounded(tab.transfer, 0, Math.max(...selected.map(run => run.mmio.length)) - 1)) return false
  if (tab.row === null) return tab.offset === 0
  if (tab.kind !== 'status' || tab.panel !== 'evidence') return false
  const row = data.artifacts.find(item => item.id === tab.row)
  return !!row && (row.attemptId === null || selected.some(run => run.externalRunId === row.attemptId)) &&
    tab.offset < Math.max(1, row.size)
}

export function validState(s: Preferences, workspace: Workspace) {
  return keys(s, defaults) && Array.isArray(s.tabs) && s.tabs.every(tab => validTab(tab, workspace)) &&
    unique(s.tabs.map(tab => tab.kind), 8) && (s.active === 'home' || s.tabs.some(tab => tab.kind === s.active)) &&
    ['system', 'light', 'dark'].includes(s.theme) && typeof s.expanded === 'boolean' &&
    bounded(s.rail, 184, 360) && bounded(s.inspector, 260, 480) &&
    validFilter(s.filter) && Array.isArray(s.saved) && s.saved.every(validFilter) && unique(s.saved.map(filterId), 10) &&
    Array.isArray(s.recent) && s.recent.length <= 20 && s.recent.every(item =>
      keys(item, { kind: '', at: 0 }) && bounded(item.at, 1, 8640000000000) &&
      !!workspace.data && (item.kind === 'fifo' ? !!workspace.fifo : ['status','compare'].includes(item.kind)))
}

export type Action =
  | { type: 'open'; tab: Tab | null; at?: number }
  | { type: 'close'; kind: Tab['kind'] }
  | { type: 'patch'; values: Partial<Pick<Preferences, 'theme'|'rail'|'inspector'|'expanded'|'filter'|'saved'>> }

export function reducer(state: Preferences, action: Action): Preferences {
  if (action.type === 'patch') return { ...state, ...action.values }
  if (action.type === 'close') {
    const tabs = state.tabs.filter(t => t.kind !== action.kind)
    const active = state.active === action.kind ? tabs.at(-1)?.kind ?? 'home' : state.active
    return { ...state, tabs, active }
  }
  const { tab, at } = action
  if (!tab) return { ...state, active: 'home' }
  const tabs = state.tabs.some(t => t.kind === tab.kind)
    ? state.tabs.map(t => t.kind === tab.kind ? tab : t) : [...state.tabs, tab]
  const recent = at ? [{ kind: tab.kind, at }, ...state.recent.filter(r => r.kind !== tab.kind)].slice(0,20) : state.recent
  return { ...state, tabs, active: tab.kind, recent }
}

export function migrate(workspace: Workspace): Preferences {
  const label = workspace.data?.selection
  return !label || label === 'unavailable' ? defaults :
    reducer(defaults, { type: 'open', tab: { ...initialTab('status'), case_id: label } })
}
