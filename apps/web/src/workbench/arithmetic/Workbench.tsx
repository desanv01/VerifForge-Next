import { PairedWorkbench } from '../execution/Workbench'
import { createRepairDesk } from '../execution/RepairDesk'
import { address, jobPage, locationFor, Workspace } from './context'
import { historyList } from './api'
import { attempt, title } from './model'
import { Investigation, Outcome } from './Investigation'
import { NewStudy } from './Candidate'
import './arithmetic.css'

const Desk = createRepairDesk({
  name:'Arithmetic studies', checks:'Six checks', heading:'Investigate an unsigned multiplier',
  description:'Start with the truncated product, then check the full-width configuration against the same inputs.',
  address, jobPage, locationFor, Workspace, historyList, attempt, title, Investigation, Outcome, NewStudy,
})

export function ArithmeticWorkbench() {
  return <PairedWorkbench Profile={Desk} title="Arithmetic studies"/>
}
