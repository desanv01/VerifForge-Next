import type { ViewProps } from '../types'
import { CycleInspector, FifoHeader, FifoView } from './Fifo'
import { FirmwareHeader, FirmwareInspector, FirmwareView } from './Firmware'
import './views.css'
import './records.css'

export function InvestigationHeader(view: ViewProps) {
  return <header className="iv iv-header">
    {view.tab.kind === 'fifo' ? view.fifo && <FifoHeader view={view} fifo={view.fifo} /> : <FirmwareHeader view={view} />}
  </header>
}

export function InvestigationView(view: ViewProps) {
  const { tab, fifo } = view
  const file = tab.kind === 'status' && tab.panel === 'evidence' && !!tab.row
  return <div className="iv iv-main" id="iv-panel" role={file ? 'region' : 'tabpanel'}
    aria-label={file ? 'Exact case evidence' : undefined} aria-labelledby={file ? undefined : 'iv-tab-' + tab.panel} tabIndex={0}>
    {tab.kind === 'fifo' ? fifo ? <FifoView view={view} fifo={fifo} /> : <p role="alert">FIFO recording unavailable.</p>
      : <FirmwareView view={view} />}
  </div>
}

export function Inspector(view: ViewProps) {
  return <div className="iv iv-inspector">
    {view.tab.kind === 'fifo' ? view.fifo && <CycleInspector view={view} fifo={view.fifo} /> : <FirmwareInspector view={view} />}
  </div>
}
