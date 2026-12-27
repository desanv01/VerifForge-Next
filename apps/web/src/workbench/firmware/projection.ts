import { digest, requireMatch } from '../execution/model'
import { file, header, register, same, text, uint } from './model'
import type { Case, Conflict, Job, Slot, Study } from './model'

export type Bus = {sequence:number;cycle:number;address:number;instruction:boolean;write_strobes:number;write_data:number;read_data:number}
export type Retirement = {cycle:number;rvfi_order:number;rvfi_pc_rdata:number;rvfi_insn:number;rvfi_mem_addr:number;rvfi_mem_rmask:number
  rvfi_mem_wmask:number;rvfi_mem_rdata:number;rvfi_mem_wdata:number;rvfi_rd_addr:number;rvfi_rd_wdata:number
  rvfi_rs1_rdata:number;rvfi_trap:boolean;rvfi_intr:boolean}
export type MMIO = Bus & {mmio_sequence:number;order:number;retirement_cycle:number;pc:number;encoding:number;effective_address:number
  width_bits:number;expected_address:number;expected_strobes:number;expected_data:number;model_before:number;model_after:number
  source:string;line:number;header_line:number|null;rtl_line:number}
export type Observation = {schema_version:string;termination:string;cycles:number;transfers:Bus[];events:Retirement[]}
type Source = {source_sha256:string;location:string}
export type Projection = {
  schema_version:string;job_id:string;attempt_id:string;case:Case;report_sha256:string;first_conflict:Conflict|null
  elf:{schema_version:string;machine:number;elf_type:number;byte_order:string;entry:number;flags:number;provenance:Source
    load_segments:{offset:number;virtual_address:number;physical_address:number;file_size:number;memory_size:number;flags:number;file_sha256:string}[]}
  disassembly:{address:number;encoding:number;width_bits:number;mnemonic:string;operands:string;provenance:Source}[]
  transfers:Bus[];mmio:MMIO[];retirements:{start_order:number;end_order:number;total:number;rows:Retirement[]}
  timing:{release_cycle:number;first_fetch_cycle:number;first_retirement_cycle:number;stall_cycles:number[]}
  environment:{versions:Record<string,string>;binary_hashes:Record<string,string>;packages_sha256:string}
}
export type Trace = Projection & {events:Retirement[];byBus:Map<number,Retirement>}
export const operations = ['CONTROL write','CONTROL read','STATUS write','STATUS probe','DATA write','DATA byte write','DATA read','SCRATCH write','SCRATCH read']
export const strobes = (n:number) => '0b'+n.toString(2).padStart(4,'0')
export const word = (t:Bus) => t.write_strobes ? t.write_data : t.read_data
export function mask(bits:number) {
  return [0,1,2,3].reduce((m,lane) => bits & (1<<lane) ? m | (255<<(8*lane)):m,0) >>> 0
}
export const value = (t:Bus) => t.write_strobes ? (t.write_data & mask(t.write_strobes)) >>> 0:t.read_data
export const differs = (m:MMIO) => m.address !== m.expected_address || m.write_strobes !== m.expected_strobes || value(m) !== m.expected_data

export function assemble(p:Projection,raw:Observation,job:Job,c:Slot,study:Study):Trace {
  const s = c.summary!
  const {elf,retirements:r,environment,timing} = p
  const {events,transfers} = raw
  requireMatch(p.schema_version === 'firmware.study-projection.v1' && p.job_id === job.id && p.case === c.case &&
    p.attempt_id === c.attempt_id && p.report_sha256 === file(job,'report.json').sha256 &&
    same(p.first_conflict,s.first_conflict) && raw.schema_version === 'firmware.native-observation.v1' &&
    raw.termination === s.termination && raw.cycles === s.cycles && transfers.length === s.transfer_count &&
    same(p.transfers,transfers) && p.mmio.length === s.mmio_count && events.length === s.retired_count &&
    r.total === events.length && r.start_order === 0 && r.end_order === Math.min(17,r.total) && same(r.rows,events.slice(0,r.end_order)) &&
    elf.schema_version === 'firmware.elf32.v1' && elf.machine === 243 && elf.elf_type === 2 && elf.entry === 0x80000000 &&
    elf.byte_order === 'little' && elf.flags === 0 && elf.provenance.source_sha256 === s.program_hashes['firmware.elf'] &&
    elf.load_segments.length > 0 && elf.load_segments.every(x => digest(x.file_sha256) &&
      [x.offset,x.flags,x.physical_address,x.virtual_address,x.file_size,x.memory_size].every(uint) &&
      x.file_size <= x.memory_size && x.virtual_address === x.physical_address && x.virtual_address >= elf.entry &&
      x.virtual_address + x.memory_size <= 0x8000e000) &&
    digest(environment.packages_sha256) && Object.values(environment.binary_hashes).every(digest) &&
    Object.values(environment.versions).every(text) && timing.release_cycle === 5 &&
    timing.first_fetch_cycle === transfers.find(t => t.instruction)?.cycle && timing.first_retirement_cycle === events[0].cycle &&
    timing.stall_cycles.every((n,i) => uint(n) && n < s.cycles && (!i || n > timing.stall_cycles[i-1]) && !transfers.some(t => t.cycle === n)))
  const code = new Map(p.disassembly.map(ins => [ins.address,ins.encoding]))
  requireMatch(code.size === p.disassembly.length && p.disassembly.every(ins => ins.width_bits === 32 && uint(ins.encoding) &&
    uint(ins.address) && ins.provenance.source_sha256 === s.program_hashes['disassembly.txt'] && text(ins.mnemonic) && typeof ins.operands === 'string'))
  const data = transfers.filter(t => !t.instruction)
  const mmio = data.filter(t => register(t.address))
  requireMatch(mmio.length === p.mmio.length && transfers.every((t,i) =>
    t.sequence === i && uint(t.cycle) && t.cycle < s.cycles && t.cycle > (i ? transfers[i-1].cycle : 4) &&
    [t.address,t.write_data,t.read_data,t.write_strobes].every(uint) && t.write_strobes < 16 && !(t.address % 4) &&
    typeof t.instruction === 'boolean' && (!t.instruction || !t.write_strobes)))
  // Accepted data transactions pair in order with memory retirements. Fetches never consume a retirement.
  const byBus = new Map<number,Retirement>()
  for (const [order,e] of events.entries()) {
    requireMatch(e.rvfi_order === order && uint(e.cycle) && e.cycle < s.cycles && e.cycle > (order ? events[order-1].cycle : 4) &&
      !e.rvfi_intr && !e.rvfi_trap && code.get(e.rvfi_pc_rdata) === e.rvfi_insn &&
      [e.rvfi_mem_addr,e.rvfi_mem_wmask,e.rvfi_mem_rmask,e.rvfi_mem_rdata,e.rvfi_mem_wdata,e.rvfi_rd_addr,e.rvfi_rd_wdata].every(uint))
    const lanes = e.rvfi_mem_wmask || e.rvfi_mem_rmask
    if (!lanes) continue
    const bus = data[byBus.size]
    requireMatch(bus && e.cycle >= bus.cycle && lanes < 16 && !(e.rvfi_mem_rmask && e.rvfi_mem_wmask) &&
      e.rvfi_mem_addr === bus.address && e.rvfi_mem_wmask === bus.write_strobes &&
      !((word(bus) ^ (bus.write_strobes ? e.rvfi_mem_wdata : e.rvfi_mem_rdata)) & mask(lanes)))
    byBus.set(bus.sequence,e)
  }
  requireMatch(byBus.size === data.length)
  const words = new Map<number,number>()
  p.mmio.forEach((m,i) => {
    const bus = mmio[i], e = byBus.get(bus.sequence)!
    const before = words.get(bus.address) ?? 0
    const after = bus.write_strobes ? ((before & ~mask(bus.write_strobes)) | value(bus)) >>> 0 : before
    const line = (name:string,n:number) => study.texts[name]?.split('\n')[n-1]
    requireMatch(m.mmio_sequence === i && Object.entries(bus).every(([k,v]) => m[k as keyof Bus] === v) &&
      m.pc === e.rvfi_pc_rdata && m.order === e.rvfi_order && m.retirement_cycle === e.cycle && m.encoding === e.rvfi_insn &&
      m.model_before === before && m.model_after === after && [m.effective_address,m.expected_address,m.expected_data,m.expected_strobes].every(uint) &&
      m.effective_address - m.effective_address%4 === bus.address && m.width_bits === (i === 5 ? 8:32) &&
      m.source === (i === 3 ? 'independent_probe.S':'main.c') && text(line(m.source,m.line)) &&
      (i === 3 ? m.header_line === null : m.header_line && line(header(c.case),m.header_line)?.includes(register(m.expected_address)+'_ADDR')) &&
      line('native_registers.sv',m.rtl_line)?.toLowerCase().includes(bus.address.toString(16)))
    words.set(bus.address,after)
  })
  if (s.accepted) {
    const conflict = p.mmio.find(differs)
    requireMatch(events.at(-1)?.rvfi_order === byBus.get(data.at(-1)!.sequence)?.rvfi_order &&
      data.at(-1)?.address === study.platform.completion_mailbox && data.at(-1)?.write_data === s.mailbox &&
      (s.first_conflict ? conflict?.mmio_sequence === s.first_conflict.mmio_sequence && conflict.sequence === s.first_conflict.bus_sequence &&
        conflict.cycle === s.first_conflict.cycle && conflict.expected_address === s.first_conflict.expected_address &&
        conflict.address === s.first_conflict.observed_address && p.mmio[3].read_data === s.first_conflict.observed_probe : !conflict))
  }
  return {...p,events,byBus}
}
