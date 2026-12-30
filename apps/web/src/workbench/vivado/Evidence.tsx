import { useQuery } from '@tanstack/react-query'
import { Overlay } from '../Controls'
import type { Client } from '../execution/api'
import { Download } from '../execution/common'
import { binary } from './api'
import type { FileRef, Study } from './model'

export type Reference = {file:string;line?:number}
type Props = { api:Client; study:Study; current:boolean }

function Save({api,study,current,file:f}:{file:FileRef} & Props) {
  return <Download name={f.name} load={signal => binary(api,study,f,signal,current)}>
    {f === study.export ? 'Download ZIP' : f.name === 'report.json' ? 'Download report' : 'Download '+f.name}
  </Download>
}

export function Evidence({open,...props}:Props & {open:(file:string)=>void}) {
  const {files,export:zip} = props.study
  if (!files.length) return <p>No files have been published for this attempt.</p>
  const members = [...files].sort((a,b) => a.name.localeCompare(b.name))
  const report = members.find(f => f.name === 'report.json')
  return <>
    <h2>Registered evidence · {files.length} files</h2>
    <p>Each download checks the filename, size and SHA-256 before saving. Synthetic vendor files are for rehearsal only.</p>
    {[zip,report,...members.filter(f => f !== report)].map(f => f &&
      <div className="vv-file" key={f.id}>
        <div>{f === zip ? <strong>{f.name}</strong> : <button className="iv-link" onClick={() => open(f.name)}>{f.name}</button>}
          <small> · {f.size.toLocaleString()} B</small><br/><code>{f.sha256}</code></div>
        <Save {...props} file={f}/>
      </div>)}
  </>
}

export function Reader({reference:refFile,dismiss,...props}:Props & {reference:Reference;dismiss:()=>void}) {
  const {api,study,current} = props
  const f = study.files.find(x => x.name === refFile.file)
  const read = useQuery({
    queryKey:['vivado-file',study.id,study.attempt_id,f?.id,f?.sha256],enabled:!!f,
    queryFn:async ({signal}) => {
      const content = await binary(api,study,f!,signal,current)
      return new TextDecoder('utf-8',{fatal:true}).decode(await content.arrayBuffer())
    },
  })
  const line = refFile.line
  const lines = read.data?.split(/\r?\n/)
  return <Overlay label={refFile.file} mode="decision" dismiss={dismiss}>
    <div className="fx-stack vv-sheet">
      {!f || read.error ? <p role="alert">Reference unavailable or integrity check failed.</p> :
        !lines ? <p role="status">Verifying bytes…</p> : <>
          {line && <><h3>Line {line}</h3><pre>{lines[line-1] ?? 'Line unavailable'}</pre></>}
          <pre tabIndex={0}>{read.data}</pre>
          <small>Verified SHA-256 · {f.sha256}</small><Save {...props} file={f}/>
        </>}
    </div>
  </Overlay>
}
