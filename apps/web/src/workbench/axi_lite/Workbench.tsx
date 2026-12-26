import { PairedWorkbench } from '../execution/Workbench'
import { createRepairDesk } from '../execution/RepairDesk'
import { address, jobPage, locationFor, Workspace } from './context'
import { historyList } from './api'
import { attempt, title } from './model'
import { Investigation, Outcome } from './Investigation'
import { NewStudy } from './Candidate'
import '../arithmetic/arithmetic.css'
import './axiLite.css'

const Desk = createRepairDesk({
  name:'AXI-Lite studies', className:'axil', checks:'Seven checks', heading:'Trace a partial register write',
  description:'Start with Ignored byte strobes. Follow the accepted write through the bus and check which bytes return on the read.',
  address, jobPage, locationFor, Workspace, historyList, attempt, title, Investigation, Outcome, NewStudy,
})

export function AxiLiteWorkbench() {
  return <PairedWorkbench Profile={Desk} title="AXI-Lite studies"/>
}
