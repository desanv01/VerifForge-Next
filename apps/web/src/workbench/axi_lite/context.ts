import { createContext, useContext } from 'react'
import { preference } from '../execution/api'
import type { Session } from '../execution/Workbench'
import { validID } from '../execution/model'
import { attempt, corrected, original } from './model'
import type { Summary } from './model'
import type { Job } from './api'

export const panels = ['Timing','Transactions','Inputs','Source','Compare','Evidence','Events','Identity','Correction','Checks','Report'] as const
export type Panel = typeof panels[number]
export type Page = {id:string; attempt?:string; panel?:Panel; job?:string; copy?:string}
export const locationFor = (c:Summary,panel?:Panel,job?:string):Page => ({id:c.id,attempt:attempt(c),panel,job})
export const home:Page = {id:'history'}
export const jobPage = (parent:Summary,job:string,report=false) => locationFor(parent,report ? 'Report':'Checks',job)
export const casePage = (job:Job,index:number,panel?:Panel):Page => ({
  id:job.cases[index].campaign,attempt:job.cases[index].attempt ?? undefined,job:job.id,panel,
})
export type Desk = Session & {
  records:Summary[]; open:(page:Page)=>void; busy:boolean; mutate:(operation:()=>Promise<void>)=>void
}
export const Workspace = createContext<Desk|null>(null)
export const useDesk = () => useContext(Workspace)!

function valid(page:Page) {
  if (page.id === 'new' || page.id === 'history') return !page.attempt && !page.panel && !page.job &&
    (!page.copy || page.id === 'new' && [original,corrected].includes(page.copy))
  return !page.copy && validID(page.id) && (page.attempt === undefined || validID(page.attempt)) &&
    (page.panel === undefined || panels.includes(page.panel)) && (page.job === undefined || validID(page.job))
}
export function address({workspace_id,release_id}:Session['scope']):Page {
  if (!location.hash) return preference('selection',home,valid)
  const p = new URLSearchParams(location.hash.slice(1))
  const page = {id:p.get('campaign') ?? '',attempt:p.get('attempt') ?? undefined,job:p.get('job') ?? undefined,
    copy:p.get('copy') ?? undefined,
    panel:(p.get('view') ?? undefined) as Panel|undefined}
  return p.get('workspace') === workspace_id && p.get('release') === release_id && valid(page) ? page : {id:'missing'}
}
