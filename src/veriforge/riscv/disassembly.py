"""Strict ELF and instruction listing for the one reviewed RV32I smoke program."""
import re
import struct

from veriforge.rtl.runner import digest
from .profile import PLATFORM
from .runner import _program_layout
from .study import PROGRAM
from .trace import signed


def decode(pc, word):
    """The supported encodings only, numeric registers and no pseudo instructions."""
    opcode, function = word & 127, (word >> 12) & 7
    rd, a, b = (word >> 7) & 31, (word >> 15) & 31, (word >> 20) & 31
    immediate = signed(word >> 20, 12)
    if opcode == 0x37:
        return f"lui x{rd},0x{word >> 12:x}"
    if opcode == 0x13 and function in (0, 2):
        name = "addi" if function == 0 else "slti"
        return f"{name} x{rd},x{a},{immediate}"
    if opcode == 0x33 and function == 0 and word >> 25 == 32:
        return f"sub x{rd},x{a},x{b}"
    if opcode == 0x23 and function == 2:
        offset = signed((word >> 25) << 5 | rd, 12)
        return f"sw x{b},{offset}(x{a})"
    if opcode == 3 and function == 2:
        return f"lw x{rd},{immediate}(x{a})"
    if opcode == 0x63 and function in (0, 1):
        offset = ((word >> 31) << 12 | (rd & 1) << 11 | ((word >> 25) & 63) << 5 | (rd & 30))
        name = "beq" if function == 0 else "bne"
        return f"{name} x{a},x{b},0x{(pc + signed(offset, 13)) & 0xffffffff:08x}"
    if word == 0x6f:
        return f"jal x0,0x{pc:08x}"
    raise ValueError("Unsupported instruction in fixed smoke program")


def listing(files):
    obj, elf, binary = (files[name] for name in ("smoke.o", "smoke.elf", "smoke.bin"))
    _program_layout(obj, elf, binary)
    if any(digest(files[name]) != expected for name, expected in PROGRAM.items()):
        raise ValueError("Program differs from the qualified object, ELF or binary")
    # The registered ELF has a single read/execute load, with no BSS or data.
    header = struct.unpack_from("<16sHHIIIIIHHHHHH", elf)
    segments = [struct.unpack_from("<8I", elf, header[5] + i * 32) for i in range(header[10])]
    loads = [segment for segment in segments if segment[0] == 1]
    if len(loads) != 1 or loads[0][2:7] != (PLATFORM.entry, PLATFORM.entry, len(binary), len(binary), 5):
        raise ValueError("Unexpected load mapping")
    sections = [struct.unpack_from("<10I", elf, header[6] + i * 40) for i in range(header[12])]
    _, _, _, _, start, size, *_ = sections[header[13]]
    names = elf[start:start + size]
    text = [s for s in sections if names[s[0]:].split(b"\0", 1)[0] == b".text"]
    if len(text) != 1 or text[0][1:6] != (1, 6, PLATFORM.entry, loads[0][1], len(binary)):
        raise ValueError("Unexpected ELF text section")
    rows = []
    for offset in range(0, len(binary), 4):
        pc = PLATFORM.entry + offset
        word, = struct.unpack_from("<I", binary, offset)
        rows.append(dict(pc=pc, instruction=word, text=decode(pc, word)))
    return dict(elf=dict(entry=header[4], text_address=text[0][3], text_size=text[0][5]), disassembly=rows)


def check_objdump(raw, rows):
    """Compare numeric, non-aliased GNU disassembly, ignoring symbol annotations."""
    if len(raw) > 16 * 1024:
        raise ValueError("Unexpected objdump size")
    actual = []
    for line in raw.decode("ascii").splitlines():
        match = re.fullmatch(r"\s*([0-9a-f]+):\s+([0-9a-f]{8})\s+(\w+)\s+(\S+)(?:\s+.*)?", line)
        if not match:
            if re.match(r"\s*[0-9a-f]+:", line):
                raise ValueError("Unknown objdump instruction line")
            continue
        pc, word, name, args = match.groups()
        if name in ("beq", "bne", "jal"):
            registers, address = args.rsplit(",", 1)
            args = f"{registers},0x{int(address, 16):08x}"
        actual.append(dict(pc=int(pc, 16), instruction=int(word, 16), text=f"{name} {args}"))
    if actual != rows:
        raise ValueError("Disassembly differs from GNU objdump")
