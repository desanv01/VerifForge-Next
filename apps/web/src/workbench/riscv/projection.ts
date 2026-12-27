import { requireMatch } from '../execution/model'
import { same, text, uint } from './model'
import type { CaseName, Conflict, Job, Slot } from './model'

type Memory = {kind:'read'|'write';address:number;width:number;byte_mask:number;value:number}
export type Retirement = {
  schema_version:string;order:number;hart:number;pc:number;instruction:number;rd:number;rd_value:number;trap:boolean;interrupt:boolean
  memory:Memory|null;source_line:number|null;source_cycle:number|null
}
export type Row = {order:number;reference:Retirement|null;observed:Retirement|null}
type Register = {register:number;value:number|null;last_order:number|null}
export type Projection = {
  schema_version:string;job_id:string;attempt_id:string;report_sha256:string;case:CaseName;first_divergence:Conflict|null
  retirements:{start_order:number;end_order:number;total_reference:number;total_observed:number;rows:Row[]}
  registers:{at_order:number;reference:Register[];observed:Register[]}
  disassembly:{pc:number;instruction:number;text:string}[]
  elf:{entry:number;text_address:number;text_size:number}
  environment:{assembly_command:string[];compiler_command:string[];reference_command:string[];elf_hash:string;object_hash:string;binary_hash:string}
}
function checkRetirement(r:Retirement,order:number,observed:boolean) {
  const m = r.memory
  requireMatch(r.schema_version === 'riscv.retirement.v1' && r.hart === 0 && r.order === order &&
    [r.pc,r.instruction,r.rd,r.rd_value].every(uint) && r.rd < 32 && (r.rd || !r.rd_value) &&
    typeof r.trap === 'boolean' && typeof r.interrupt === 'boolean' &&
    (observed ? uint(r.source_cycle) && r.source_line === null : uint(r.source_line) && r.source_line > 0 && r.source_cycle === null) &&
    (m === null || (['read','write'].includes(m.kind) && [m.value,m.byte_mask,m.address].every(uint) &&
      [1,2,4].includes(m.width) && m.byte_mask < 16 && m.value < 2**(8*m.width))))
}
export function checkProjection(p:Projection,j:Job,c:Slot,order:number) {
  const s = c.summary!, t = p.retirements, env = p.environment, d = p.first_divergence
  requireMatch(p.schema_version === 'riscv.study-projection.v1' && p.job_id === j.id &&
    p.report_sha256 === j.artifacts.find(a => a.path === 'report.json')?.sha256 && p.case === c.case && p.attempt_id === c.attempt_id &&
    same(d,s.first_divergence) && p.registers.at_order === order && t.start_order === 0 &&
    t.total_reference === s.reference_count && t.total_observed === s.retired_count &&
    t.end_order === Math.max(t.total_reference,t.total_observed) && t.rows.length === t.end_order && order < t.end_order &&
    p.elf.entry === 0x80000000 && p.elf.text_address === p.elf.entry && p.elf.text_size === p.disassembly.length*4 &&
    p.disassembly.every((ins,i) => ins.pc === p.elf.text_address+i*4 && uint(ins.instruction) && text(ins.text)) &&
    env.elf_hash === s.program_hashes['smoke.elf'] && env.object_hash === s.program_hashes['smoke.o'] &&
    env.binary_hash === s.program_hashes['smoke.bin'] && env.reference_command.length && env.reference_command.every(text) &&
    [env.assembly_command,env.compiler_command].every(cmd => Array.isArray(cmd) && cmd.every(text) &&
      (s.mode === 'saved_program' ? !cmd.length : cmd.length > 0)))
  for (const side of ['reference','observed'] as const) {
    const observed = side === 'observed'
    const last = new Map<number,number>()
    let previous = -1
    t.rows.forEach((row,i) => {
      const r = row[side]
      requireMatch(row.order === i && (i < (observed ? t.total_observed:t.total_reference) ? r : r === null))
      if (!r) return
      checkRetirement(r,i,observed)
      const index = observed ? r.source_cycle! : r.source_line!
      requireMatch(index > previous && (!observed || index < s.cycles) &&
        p.disassembly.some(ins => ins.pc === r.pc && ins.instruction === r.instruction))
      previous = index
      if (i <= order && r.rd && !r.trap) last.set(r.rd,i)
    })
    const registers = p.registers[side]
    requireMatch(registers.length === 32)
    registers.forEach((r,i) => {
      const writer = last.get(i)
      requireMatch(r.register === i && r.last_order === (writer ?? null) &&
        r.value === (writer !== undefined ? t.rows[writer][side]!.rd_value : i === 0 ? 0 : null))
    })
  }
  if (d) {
    const row = t.rows[d.order]
    const field = d.field as keyof Retirement
    requireMatch(row.reference && row.observed && same(row.reference[field],d.expected) && same(row.observed[field],d.observed) &&
      row.observed.source_cycle === d.cycle && (j.outcome !== 'accepted' || (row.reference.rd === 2 && row.observed.rd === 2)))
  }
  return p
}
