import { RequestError } from '../execution/api'
import type { Client } from '../execution/api'
import { requireMatch } from '../execution/model'
import type { Scope } from '../execution/model'
import { checkCase, checkReadiness, permitted, sameReview } from './model'
import type { Action, Readiness, RecoveryCase, Snapshot } from './model'

export const route = (id:string) => '/recovery/cases/' + id

export async function snapshot(api:Client,scope:Scope,signal:AbortSignal):Promise<Snapshot> {
  const readiness = await api.read<Readiness>('/recovery/readiness',{signal})
  checkReadiness(readiness,scope)
  const record = await api.read<RecoveryCase>(route(readiness.case_id),{signal})
  checkCase(record,readiness)
  return {readiness,record}
}

export async function decide(api:Client,scope:Scope,review:RecoveryCase,action:Action) {
  // A review stays bound to the exact case, input, version and attempt on screen.
  const current = await snapshot(api,scope,api.signal)
  if (!sameReview(review,current.record) || !permitted(current,action)) {
    throw new RequestError(409,'The case or readiness changed. Review the latest state before deciding.')
  }
  const {workspace_id,generation,version,id} = review
  return api.submit<{case_id:string;version:number;action:Action}>(route(id)+'/'+action,
    {workspace_id,generation,version}, response => {
      requireMatch(response.case_id === id && response.action === action &&
        Number.isSafeInteger(response.version) && response.version > version)
    })
}

export function problem(error:unknown) {
  if (error instanceof RequestError) {
    if (error.status === 404) return 'Case unavailable. Reopen the intended workspace from the launcher.'
    if (error.status === 409 || error.status === 412) return 'The case changed or conflicts with this tab. Check the current version and evidence integrity.'
    if (error.status === 422) return 'The service refused this request. Check the target and reviewed input.'
    if (error.status >= 500) return 'Service unavailable. Check the database, tools and observer in the Windows launcher.'
    return error.message
  }
  if (error instanceof Error && error.name === 'TimeoutError') return 'No response before the deadline. Check the launcher and reconnect.'
  return 'The case, workspace or evidence failed validation. Check the source and custody records in the launcher.'
}
