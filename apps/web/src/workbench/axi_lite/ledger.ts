import type { Detail, Input, Pin } from './model'

export const hex = (n:number,digits=8) => n.toString(16).toUpperCase().padStart(digits,'0')
export const mask = (n:number) => n.toString(2).padStart(4,'0')
export const lanes = [3,2,1,0]
export const byteAt = (n:number,lane:number) => (n >>> (lane*8)) & 255
export const response = (n:number) => ['OKAY','EXOKAY','SLVERR','DECERR'][n]
export const offsets = [0,4,8,12]
export function channels(s:Input,m:Pin,base=16) {
  const show = (n:number,d=8) => base === 16 ? hex(n,d) : String(n)
  const lane = (name:string,valid:boolean,ready:boolean,data:string,detail='') =>
    ({name,valid,ready,data:valid ? data:'',detail:valid ? detail:'',transfer:valid && ready,stall:valid && !ready})
  return [
    lane('AW',s.aw_valid,m.aw_ready,show(s.aw_addr,2),'P'+s.aw_prot),
    lane('W',s.w_valid,m.w_ready,show(s.w_data),mask(s.w_strb)),
    lane('B',m.b_valid,s.b_ready,response(m.b_resp)),
    lane('AR',s.ar_valid,m.ar_ready,show(s.ar_addr,2),'P'+s.ar_prot),
    lane('R',m.r_valid,s.r_ready,show(m.r_data),response(m.r_resp)),
  ]
}

export type Transaction = {
  kind:'Write'|'Read'; start:number; address?:number; aw?:number; w?:number; data?:number; strobe?:number
  commit?:number; before?:number; after?:number; end?:number; reset?:number; stalls:number[]
  resp?:number; returned?:number; writes?:Transaction[]
}
export type Edge = {
  registers:number[]; reads:(number|undefined)[]; active:Transaction[]; difference:boolean
  response?:{resp:number;data:number;request:Transaction}
}

// Explain the pins using only accepted offers and the reviewed byte map. Never
// infer a transfer from the predicted schedule or use the fixture to infer a read.
export function ledger(c:Pick<Detail,'stimulus'|'observed'>) {
  let write:Transaction|undefined, read:Transaction|undefined
  const registers = [0,0,0,0]
  const reads:(number|undefined)[] = []
  const changes:Transaction[][] = offsets.map(() => [])
  const transactions:Transaction[] = []
  const rows:Edge[] = []
  const start = (kind:Transaction['kind'],i:number) => {
    const t:Transaction = {kind,start:i,stalls:[]}
    transactions.push(t)
    return t
  }
  c.observed?.forEach((m,i) => {
    const s = c.stimulus[i]
    const active = new Set<Transaction>()
    let difference = false
    let expected:Edge['response']
    if (!s.reset_n) {
      for (const t of [write,read]) if (t) { t.reset = i; active.add(t) }
      write = read = undefined
      registers.fill(0)
      reads.length = 0
      changes.forEach(x => x.length = 0)
      difference = m.b_valid || m.r_valid
    } else {
      // Consume earlier responses before accepting new requests.
      if (m.b_valid) {
        if (!write || write.commit == null) difference = true
        else {
          active.add(write)
          write.resp = m.b_resp
          difference ||= m.b_resp !== (offsets.includes(write.address!) ? 0:2)
          if (s.b_ready) { write.end = i; write = undefined }
          else write.stalls.push(i)
        }
      }
      if (m.r_valid) {
        if (!read) difference = true
        else {
          active.add(read)
          read.resp = m.r_resp
          read.returned = m.r_data
          const valid = offsets.includes(read.address!)
          expected = {request:read,resp:valid ? 0:2,data:read.before!}
          difference ||= m.r_data !== expected.data || m.r_resp !== expected.resp
          if (s.r_ready) {
            if (valid) reads[read.address!/4] = m.r_data
            read.end = i
            read = undefined
          } else read.stalls.push(i)
        }
      }
      if (s.ar_valid && m.ar_ready) {
        read = start('Read',i)
        read.address = s.ar_addr
        read.before = registers[s.ar_addr/4] ?? 0
        read.writes = changes[s.ar_addr/4]?.slice()
        active.add(read)
      }
      if (s.aw_valid && m.aw_ready) {
        write ??= start('Write',i)
        write.aw = i
        write.address = s.aw_addr
        active.add(write)
      }
      if (s.w_valid && m.w_ready) {
        write ??= start('Write',i)
        write.w = i
        write.data = s.w_data
        write.strobe = s.w_strb
        active.add(write)
      }
      if (write && write.commit == null && write.address != null && write.data != null) {
        write.commit = i
        if (offsets.includes(write.address)) {
          const k = write.address/4
          write.before = registers[k]
          let next = 0
          for (const lane of lanes) {
            next = next*256 + byteAt(write.strobe! & (1<<lane) ? write.data : registers[k],lane)
          }
          write.after = registers[k] = next
          changes[k].push(write)
        }
      }
    }
    rows.push({registers:[...registers],reads:[...reads],active:[...active],response:expected,difference})
  })
  return {rows,transactions}
}
