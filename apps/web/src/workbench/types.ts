import type { CaseId, RecordedData, Runtime } from '../recordedRuntime'

export type { CaseId, RecordedData, Runtime }

export type FifoRecord = {
  record_key: string
  project_id: string
  stimulus_sha256: string
  stimulus_bytes: number
}

export type Sample = {
  cycle: number
  operation_index: number
  write: boolean
  read: boolean
  reset: boolean
  value: number
  write_accepted: boolean
  read_accepted: boolean
  expected_data: number
  observed_data: number
  expected_full: boolean
  observed_full: boolean
  expected_empty: boolean
  observed_empty: boolean
}

export type FifoData = FifoRecord & {
  campaign_id: string
  db_attempt_id: string
  runner_attempt_id: string
  experiment_record_id: string
  experiment_id: string
  contract_id: string
  execution_status: 'completed'
  verdict: 'pass_within_scope'
  identity: {
    source_hash: string
    checker_hash: string
    contract_hash: string
    experiment_hash: string
    environment_hash: string
  }
  tool_versions: { name: string; version: string }[]
  source: string
  contract: string
  source_sha256: string
  result_sha256: string
  trace: Sample[]
}

export type Tab = {
  kind: 'status' | 'fifo' | 'compare'
  case_id: CaseId
  right: CaseId | 'fifo'
  swapped: boolean
  side: 'left' | 'right'
  panel: 'overview' | 'transfers' | 'source' | 'evidence' | 'identity'
  transfer: number
  cycle: number
  row: string | null
  offset: number
  scroll: number
}

export type ViewProps = {
  checking?: boolean
  catalog_sha256?: string
  runtime: Runtime
  session: AbortSignal
  data: RecordedData
  fifo: FifoData | null
  tab: Tab
  navigate: (tab: Tab, replace?: boolean) => void
  showInspector: () => void
  onAccessLost: () => void
}

export type Filter = {
  source: 'all' | 'status' | 'fifo'
  cases: CaseId[]
  result: 'all' | 'mismatch' | 'pass'
  type: 'all' | 'case' | 'transfer' | 'artifact' | 'cycle'
  sort: 'relevance' | 'name'
}

export type Preferences = {
  tabs: Tab[]
  active: 'home' | Tab['kind']
  recent: { kind: Tab['kind']; at: number }[]
  rail: number
  inspector: number
  expanded: boolean
  theme: 'system' | 'light' | 'dark'
  filter: Filter
  saved: Filter[]
}

export type Catalog = {
  workspace_id: string
  generation: string
  catalog_sha256: string
  status: NonNullable<Runtime['evidence']> | null
  fifo: FifoRecord | null
}

export type Saved = Pick<Catalog, 'workspace_id' | 'generation' | 'catalog_sha256'> & {
  revision: number
  state: Preferences | null
  stale?: boolean
}

export type Workspace = {
  runtime: Runtime
  catalog: Catalog
  data: RecordedData | null
  fifo: FifoData | null
}
