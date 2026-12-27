"""Recompute the fixed firmware study from immutable raw bytes.

This module never launches tools, imports the simulator driver, or opens paths
selected by an artifact. Readback works on a read-only worker filesystem.
"""
import json
import os
import re
from xml.etree import ElementTree

from veriforge.contracts import FailureSignature, canonical_hash
from veriforge.riscv.memory import Ram
from veriforge.rtl.runner import digest, encoded, strict_json
from . import study
from .contracts import PlatformProfile, RegisterContract
from .extract import corroborate_instruction_bytes, extract_disassembly, extract_elf
from .harness import EXPECTED, HarnessOutput, MMIO_BASE, check_observation, lane_mask, region
from .workflow import check_elf_layout

NATIVE = study.controller
RESULTS = {"observation.json", "cycles.json", "simulation-job.json", "execution-identities.json", "results.xml"}
EXACT = (*study.PROGRAM, "observation.json", "cycles.json", "check.json")
# Source lines for the reviewed, hash-bound macro use sites and assembly probe.
LINES = (13, 14, 15, 8, 18, 19, 20, 21, 22)


def inventory(files):
    if (type(files) is not dict or not study.STUDY_FILES <= files.keys() <= study.NATIVE_FILES | study.STUDY_FILES
            or any(type(v) is not bytes or len(v) > study.MAX_FILE_BYTES for v in files.values())
            or sum(map(len, files.values())) > study.MAX_BYTES):
        raise ValueError("Invalid firmware evidence inventory")


def _base(case):
    return case.split("-")[0]


def preparation(files, case):
    if digest(files["preparation.json"]) != study.PREPARATIONS[_base(case)]:
        raise ValueError("Changed firmware preparation, sources, recipe or bounds")
    manifest = strict_json(files["preparation.json"])
    for name, expected in manifest["source_files"].items():
        if expected != dict(sha256=digest(files[name]), size_bytes=len(files[name])):
            raise ValueError("Firmware source snapshot differs: " + name)
    if (study.plan(case).model_dump(mode="json") != manifest["preparation"]
            or study.SOURCES[study.header(case)] != digest(files["registers.h"])
            or study.SOURCES[study.header("bad")] != digest(files["original-bad-registers.h"])
            or ("candidate.diff" in files) != (_base(case) == "candidate")
            or "candidate.diff" in files and digest(files["candidate.diff"]) != study.DIFF):
        raise ValueError("Wrong fixture or unreviewed header change")
    contract = RegisterContract.model_validate_json(files["register-contract.json"])
    if digest(encoded([canonical_hash(contract), canonical_hash(PlatformProfile())])) != study.CONTRACT:
        raise ValueError("Firmware contract changed")
    return manifest


def program(files, case):
    """Verify the native executable before launch and independently on readback."""
    data = files["firmware.elf"]
    elf = extract_elf(data, "firmware.elf")
    if check_elf_layout(elf, PlatformProfile()).verdict != "layout_agrees":
        raise ValueError("Invalid ELF entry, flags or layout")
    binary = files["firmware.bin"]
    expected = bytearray(len(binary))
    for segment in elf.load_segments:
        offset = segment.physical_address - 0x80000000
        if (segment.physical_address != segment.virtual_address or offset < 0
                or offset + segment.memory_size > 0xE000 or offset + segment.file_size > len(binary)):
            raise ValueError("ELF segment outside reviewed image")
        expected[offset:offset + segment.file_size] = data[segment.offset:segment.offset + segment.file_size]
    if not binary or len(binary) > 0xE000 or expected != binary:
        raise ValueError("ELF and flat image differ")
    instructions = extract_disassembly(files["disassembly.txt"], "disassembly.txt")
    corroborate_instruction_bytes(data, elf, instructions)
    try:
        words = NATIVE.executable_words(data)
    except NATIVE.GateError as exc:
        raise ValueError("Invalid executable RV32I words") from exc
    if (len(instructions) != len(words) or {i.address: i.encoding for i in instructions} != words
            or any(i.width_bits != 32 for i in instructions)
            or re.findall(rb'Tag_RISCV_arch:\s*"([^"]+)"', files["elf_headers.txt"]) != [b"rv32i2p1"]
            or b"rv32i2p1\0" not in data):
        raise ValueError("ELF ISA or disassembly differs")
    expected_hashes = study.PROGRAM_HASHES["bad" if _base(case) == "bad" else "control"]
    for name in study.PROGRAM:
        if digest(files[name]) != expected_hashes[name]:
            raise ValueError("Unqualified firmware program: " + name)
    return elf, instructions, words


def timing(raw, observation):
    """A request is sampled at the settled pre-edge, RVFI at post-edge."""
    value = strict_json(raw)
    samples = value["samples"]
    if (set(value) != {"schema_version", "samples"} or value["schema_version"] != "firmware.cycles.v1"
            or type(samples) is not list or len(samples) != observation.cycles):
        raise ValueError("Missing firmware cycle samples")
    by_cycle = {row.cycle: row for row in observation.transfers}
    retirements = {row.cycle for row in observation.events}
    stalls, pending = [], None
    for cycle, sample in enumerate(samples):
        if (set(sample) != {"cycle", "resetn", "valid", "ready", "request", "read_data", "retired"}
                or type(sample["cycle"]) is not int or sample["cycle"] != cycle
                or sample["resetn"] is not (cycle >= 5) or sample["retired"] is not (cycle in retirements)
                or type(sample["valid"]) is not bool or type(sample["ready"]) is not bool):
            raise ValueError("Inconsistent reset, cycle or retirement sample")
        valid, ready, request = sample["valid"], sample["ready"], sample["request"]
        if pending is not None and encoded(request) != pending:
            raise ValueError("Unstable firmware request while stalled")
        if (cycle < 5 and (ready or valid or sample["retired"])) or ready and not valid:
            raise ValueError("Invalid reset or ready during idle")
        if valid:
            if (type(request) is not dict or set(request) != {"address", "instruction", "write_strobes", "write_data"}
                    or type(request["instruction"]) is not bool or type(request["address"]) is not int
                    or request["address"] % 4 or type(request["write_strobes"]) is not int
                    or not 0 <= request["write_strobes"] <= 15
                    or any(type(v) is not int or not 0 <= v < 2**32
                           for v in (request["write_data"], sample["read_data"]))):
                raise ValueError("Invalid bus sample")
            space = region(request["address"])
            if request["instruction"] and (space != "ram" or request["write_strobes"]):
                raise ValueError("Invalid instruction request")
        elif request is not None or sample["read_data"] is not None:
            raise ValueError("Unexpected request during idle")
        pending = encoded(request) if valid and not ready else None
        if pending:
            stalls.append(cycle)
        transfer = by_cycle.get(cycle)
        if (valid and ready) != (transfer is not None):
            raise ValueError("Handshake and accepted transfer differ")
        if transfer is not None:
            wanted = transfer.model_dump(exclude={"cycle", "sequence"})
            if encoded(wanted) != encoded(dict(request, read_data=sample["read_data"])):
                raise ValueError("Accepted transfer payload differs from settled bus")
    if pending is not None or stalls:
        # Both RAM and reviewed MMIO are zero-wait-state under this driver.
        raise ValueError("Unexpected stalls in the reviewed zero-wait-state profile")
    return dict(release_cycle=5, first_fetch_cycle=observation.transfers[0].cycle,
                first_retirement_cycle=observation.events[0].cycle, stall_cycles=stalls)


def _effective(row, bus):
    """Decode RV32I I/S immediates and widths, independently of the bus byte enables."""
    word = row.rvfi_insn
    store = bool(row.rvfi_mem_wmask)
    funct3 = word >> 12 & 7
    if word & 127 != (0x23 if store else 3) or funct3 not in ((0, 2) if store else (2,)):
        raise ValueError("Unexpected memory opcode or width")
    immediate = ((word >> 25 << 5) | (word >> 7 & 31)) if store else word >> 20
    address = (row.rvfi_rs1_rdata + (immediate ^ 2048) - 2048) & 0xffffffff
    size = 1 << funct3
    mask = ((1 << size) - 1) << (address & 3)
    if (address % size or (address & ~3) != bus.address or mask != (row.rvfi_mem_wmask or row.rvfi_mem_rmask)
            or row.cycle != bus.cycle + 1):
        raise ValueError("Instruction address, lane, width or memory retirement timing differs")
    return address, 8 * size


def transactions(observation, binary, words):
    """Join committed data operations in order. A fetch does not consume a retirement."""
    memory = []
    for row in observation.events:
        if words.get(row.rvfi_pc_rdata) != row.rvfi_insn or row.rvfi_trap or row.rvfi_intr:
            raise ValueError("Retired instruction or exception outside the reviewed ELF")
        if (row.rvfi_insn & 127 in (3, 0x23)) != bool(row.rvfi_mem_rmask or row.rvfi_mem_wmask):
            raise ValueError("Inconsistent memory retirement")
        if row.rvfi_mem_rmask or row.rvfi_mem_wmask:
            memory.append(row)
    ram, model, mmio = Ram(binary), [0] * 4, []
    data = [t for t in observation.transfers if not t.instruction]
    pairs = {bus.sequence: row for bus, row in zip(data, memory, strict=True)}
    for bus in observation.transfers:
        kind = region(bus.address)
        if kind == "ram":
            if bus.read_data != ram.read_word(bus.address):
                raise ValueError("RAM or fetch data differs at transfer " + str(bus.sequence))
            ram.write_word(bus.address, bus.write_data, bus.write_strobes)
        if bus.instruction:
            continue
        row = pairs[bus.sequence]
        address, width = _effective(row, bus)
        if kind == "ram":
            continue
        n = len(mmio)
        if n >= len(EXPECTED):
            raise ValueError("Unexpected additional MMIO operation")
        index = (bus.address - MMIO_BASE) // 4
        before = model[index]
        mask = lane_mask(bus.write_strobes)
        model[index] = (before & ~mask) | (bus.write_data & mask)
        target, strobes, data = EXPECTED[n]
        mmio.append(dict(**bus.model_dump(), mmio_sequence=n, order=row.rvfi_order,
                         retirement_cycle=row.cycle, pc=row.rvfi_pc_rdata, encoding=row.rvfi_insn,
                         effective_address=address, width_bits=width, expected_address=target,
                         expected_strobes=strobes, expected_data=data, model_before=before, model_after=model[index],
                         source="independent_probe.S" if n == 3 else "main.c", line=LINES[n],
                         header_line=None if n == 3 else 2 + (target - MMIO_BASE) // 4, rtl_line=17 + index))
    return mmio


def _conflict(checked, mmio):
    if checked.first_mmio_sequence != 2 or len(mmio) < 4:
        return None, None
    third, probe = mmio[2:4]
    if (third["address"] != 0x40000008 or third["write_strobes"] != 15 or third["write_data"] != EXPECTED[2][2]
            or probe["address"] != 0x40000004 or probe["write_strobes"] != 0 or probe["read_data"] != 0):
        return None, None
    first = dict(requirement_id="FIRMWARE_STATUS_ADDRESS", mmio_sequence=2, bus_sequence=third["sequence"],
                 cycle=third["cycle"], expected_address=EXPECTED[2][0], observed_address=third["address"],
                 expected_probe=EXPECTED[3][2], observed_probe=probe["read_data"])
    signature = FailureSignature(
        requirement_id=first["requirement_id"], failure_class="firmware.status_offset", first_cycle=first["cycle"],
        expected=json.dumps(dict(address=first["expected_address"], probe=first["expected_probe"]), sort_keys=True),
        observed=json.dumps(dict(address=first["observed_address"], probe=first["observed_probe"]), sort_keys=True),
        signature_hash=digest(encoded(dict(checker=study.CHECKER, contract=study.CONTRACT,
                                           requirement=first["requirement_id"]))))
    return first, signature.model_dump(mode="json")


def check(files, case):
    """The frozen literal checker decides the verdict. New tests gate qualification separately."""
    result = strict_json(files["execution.json"])
    if not result["completed"]:
        return dict(execution_status="failed", verdict="inconclusive", reason=result["error"])
    _, _, words = program(files, case)
    output = HarnessOutput.model_validate(strict_json(files["observation.json"]))
    checked = check_observation(output, study.plan(case))
    if checked.execution_status == "invalid_evidence":
        raise ValueError(checked.reason)
    if checked.execution_status != "completed":
        return checked.model_dump(mode="json")
    timing(files["cycles.json"], output)
    mmio = transactions(output, files["firmware.bin"], words)
    first, signature = _conflict(checked, mmio)
    bad = _base(case) == "bad"
    expected = "bad" if bad else "control"
    qualified = (checked.verdict == ("design_mismatch" if bad else "pass_within_scope")
                 and (first is not None) == bad
                 and digest(files["observation.json"]) == study.OBSERVATIONS[expected]
                 and (output.cycles, len(output.events), len(output.transfers), len(mmio),
                      output.events[-1].rvfi_mem_wdata) == ((166, 39, 54, 4, 2) if bad else (218, 55, 72, 9, 1)))
    return dict(**checked.model_dump(mode="json"), qualified=qualified, first_conflict=first,
                failure_signature=signature, cycles=output.cycles, retired_count=len(output.events),
                transfer_count=len(output.transfers), mmio_count=len(mmio), mailbox=output.events[-1].rvfi_mem_wdata,
                termination=output.termination, semantic_hash=digest(encoded(output.model_dump(mode="json"))))


def _duration(seconds):
    return type(seconds) in (float, int) and 0 <= seconds <= NATIVE.CASE_SECONDS


def _receipt(files, context, parent, preparation, interpreter):
    case = context["case"]
    record = strict_json(files["execution.json"])
    replay = context["mode"] == "saved_program"
    phases = ("simulator",) if replay else (*NATIVE.PHASES, "simulator")
    keys = {"schema_version", "fixture_id", "completed", "replay", "commands", "wall_seconds", "files"}
    if replay:
        keys.add("replay_original_hash")
        if not parent or record["replay_original_hash"] != digest(parent["execution.json"]):
            raise ValueError("Wrong replay execution reference")
    if record["completed"] is False:
        keys.add("error")
        if type(record["error"]) is not str or not 0 < len(record["error"]) <= 512:
            raise ValueError("Invalid firmware diagnostic")
    if (record.keys() != keys or record["schema_version"] != "firmware.execution.v1"
            or record["fixture_id"] != study.plan(case).fixture_id or record["replay"] is not replay
            or type(record["completed"]) is not bool or not _duration(record["wall_seconds"])
            or type(record["commands"]) is not list or not 1 <= len(record["commands"]) <= len(phases)
            or record["files"] != {k: digest(v) for k, v in files.items()
                                   if k in study.NATIVE_FILES and k != "execution.json"}
            or encoded(record) != files["execution.json"]):
        raise ValueError("Invalid native firmware execution receipt")
    expected = set(NATIVE.PREPARED) | study.STUDY_FILES | {"execution.json"}
    if _base(case) == "candidate":
        expected.add("candidate.diff")
    if replay:
        expected.update(study.PROGRAM)
    wall = 0
    for index, row in enumerate(record["commands"]):
        phase = phases[index]
        command = ([interpreter, "-m", "veriforge.firmware.monitor", "/tmp/firmware-snapshot"]
                   if phase == "simulator" else preparation["recipes"][phase])
        if row["phase"] != phase or row["argv"] != command:
            raise ValueError("Unexpected firmware phase or invocation")
        if row["returncode"] is None and not record["completed"] and index == len(record["commands"]) - 1:
            if (set(row) != {"phase", "argv", "returncode", "error"} or type(row["error"]) is not str
                    or record["error"] != (phase + ": " + row["error"])[:512]):
                raise ValueError("Inconsistent failure diagnostic")
        else:
            if (set(row) != {"phase", "argv", "returncode", "wall_seconds"}
                    or type(row["returncode"]) is not int or row["returncode"] != 0
                    or not _duration(row["wall_seconds"])):
                raise ValueError("Missing successful tool completion")
            wall += row["wall_seconds"]
        expected.add("logs/" + phase + ".stderr.log")
        if phase not in ("disassembly", "elf_headers"):
            expected.add("logs/" + phase + ".stdout.log")
    if wall > record["wall_seconds"]:
        raise ValueError("Inconsistent firmware run duration")
    if not record["completed"]:
        if (record["commands"][-1]["returncode"] is not None or not expected <= files.keys()
                or not files.keys() <= expected | set(study.PROGRAM) | RESULTS
                or phases[len(record["commands"]) - 1] != "simulator" and files.keys() & RESULTS):
            raise ValueError("Inconsistent partial firmware evidence")
        return record
    if len(record["commands"]) != len(phases) or files.keys() != expected | set(study.PROGRAM) | RESULTS:
        raise ValueError("Incomplete firmware phase or artifact set")
    identities = dict(elf_sha256=digest(files["firmware.elf"]), binary_sha256=digest(files["firmware.bin"]),
                      preparation_sha256=digest(files["preparation.json"]))
    job = dict(preparation=study.plan(case).model_dump(mode="json"),
               binary="/tmp/firmware-snapshot/firmware.bin", trace="/tmp/firmware-snapshot/observation.json")
    if (files["execution-identities.json"] != json.dumps(identities, indent=2).encode()
            or files["simulation-job.json"] != json.dumps(job, indent=2).encode()):
        raise ValueError("Simulator launch does not match firmware or ELF")
    raw = files["results.xml"]
    if len(raw) > 16384 or b"<!" in raw:
        raise ValueError("Invalid simulator results")
    report = ElementTree.fromstring(raw)
    cases = list(report.iter("testcase"))
    if (report.tag != "testsuites" or len(report) != 1 or report[0].tag != "testsuite"
            or any(child.tag not in ("property", "testcase") for child in report[0])
            or len(cases) != 1 or cases[0] not in report[0] or len(cases[0]) or cases[0].get("name") != "observe"
            or cases[0].get("classname") != "veriforge.firmware.monitor"
            or float(cases[0].get("sim_time_ns")) != 10 * strict_json(files["observation.json"])["cycles"]
            or b"veriforge.firmware.monitor.observe passed" not in files["logs/simulator.stdout.log"]):
        raise ValueError("Simulator result is not a completed observation")
    return record


def _local(files, context, parent, *, checkpoint=False):
    """Recheck all bytes of one case, including a candidate used as a checkpoint."""
    inventory(files)
    tools = strict_json(files["tools.json"])
    interpreter = tools["versions"]["interpreter"]
    if (encoded(study.tool_receipt(interpreter, tools["binary_hashes"], tools["packages_sha256"])) != files["tools.json"]
            or parent and files["tools.json"] != parent["tools.json"]
            or os.getenv("VF_FIRMWARE_RELEASE") == context["release"]
            and digest(files["tools.json"]) != study.installed_tools_sha256()):
        raise ValueError("Simulator qualification differs")
    origin = strict_json(files["local-origin.json"])
    expected = strict_json(study.origin(context, files, parent))
    # The enclosing backend revalidates B2 against sealed A2 before supplying
    # it to B4/B5. Neither child receives any grandparent program bytes.
    if checkpoint:
        for field in ("parent_origin_sha256", "parent_version_sha256"):
            if not re.fullmatch("[a-f0-9]{64}", origin[field]):
                raise ValueError("Unbound candidate checkpoint")
            expected[field] = origin[field]
    if (files["local-origin.json"] != encoded(expected)
            or files["study-environment.json"] != study.envelope(context, files)):
        raise ValueError("Incorrect firmware origin or study environment")
    case = context["case"]
    manifest = preparation(files, case)
    execution = _receipt(files, context, parent, manifest, interpreter)
    checked = check(files, case)
    if files["check.json"] != encoded(checked):
        raise ValueError("Saved firmware verdict differs from recomputation")
    return manifest, execution, checked


def verify_parent(parent, context):
    expected = study.PARENTS[context["case"]]
    if expected is None:
        if parent is not None:
            raise ValueError("Unexpected parent in reproduction")
        return None
    inventory(parent)
    origin = strict_json(parent["local-origin.json"])
    binding = study.binding(expected, context["workspace_id"], origin["job_id"], origin["attempt_id"],
                            context["release"])
    if ((context["job_id"] == binding["job_id"]) != (expected == "candidate")
            or context["attempt_id"] in (binding["attempt_id"], binding["job_id"])
            or context["job_id"] == binding["attempt_id"]):
        raise ValueError("Unexpected firmware parent job or attempt")
    _, _, result = _local(parent, binding, None, checkpoint=expected == "candidate")
    if result.get("qualified") is not True:
        raise ValueError("Firmware parent not qualified")
    return binding


def _difference(files, parent, name):
    message = "Replay differs in " + name
    if name == "observation.json":
        current, previous = (strict_json(data[name]) for data in (files, parent))
        for key, index in (("transfers", "bus sequence"), ("events", "retirement order")):
            a, b = current[key], previous[key]
            row = next((i for i, pair in enumerate(zip(a, b)) if pair[0] != pair[1]), None)
            if row is not None or len(a) != len(b):
                message += f", {index} {row if row is not None else min(len(a), len(b))}"
    return message


def _verify(files, context, parent):
    ancestor = verify_parent(parent, context)
    prep, execution, checked = _local(files, context, parent)
    complete = checked["execution_status"] == "completed"
    accepted = checked.get("qualified", False)
    replay = "not_applicable"
    reason = checked["reason"]
    if complete and not accepted:
        reason = "Observed firmware differs from the exact reviewed trace"
    if context["mode"] != "compiled":
        replay = "inconclusive"
        if complete:
            differing = next((name for name in EXACT if files[name] != parent[name]), None)
            if differing:
                replay = ("semantic_only" if checked["semantic_hash"] == strict_json(parent["check.json"])["semantic_hash"]
                          else "different")
                accepted, reason = False, _difference(files, parent, differing)
            elif accepted:
                replay = "exact"
    identity = dict(source_hash=digest(encoded(prep)), checker_hash=study.CHECKER, contract_hash=study.CONTRACT,
                    experiment_hash=canonical_hash(study.plan(context["case"])),
                    environment_hash=digest(files["tools.json"]))
    return dict(case=context["case"], attempt_id=context["attempt_id"], mode=context["mode"], accepted=accepted,
                parent_attempt_id=ancestor["attempt_id"] if ancestor else None,
                replay=replay, provenance="verified" if complete else "incomplete",
                verdict=checked["verdict"], execution_status=checked["execution_status"], reason=reason,
                identity=identity, program_hashes={k: digest(files[k]) for k in study.PROGRAM if k in files},
                observation_sha256=digest(files["observation.json"]) if "observation.json" in files else None,
                study_environment_hash=digest(files["study-environment.json"]),
                execution_sha256=digest(files["execution.json"]), wall_time_seconds=execution["wall_seconds"],
                selected_header_hash=prep["selected_header_hash"], original_bad_hash=prep["original_bad_hash"],
                candidate_diff_sha256=study.DIFF if "candidate.diff" in files else None,
                **{k: checked.get(k) for k in ("termination", "first_conflict", "failure_signature", "mailbox")},
                **{k: checked.get(k, 0) for k in ("cycles", "retired_count", "transfer_count", "mmio_count")})


def verify_case(files, case, *, workspace_id, job_id, attempt_id, release, parent=None):
    try:
        context = study.binding(case, workspace_id, job_id, attempt_id, release)
        return _verify(files, context, parent)
    except (KeyError, TypeError, AttributeError, IndexError, OverflowError, RecursionError,
            ElementTree.ParseError) as exc:
        raise ValueError("Invalid or incomplete firmware evidence") from exc


def projection(files, *, order=None, radius=5):
    """The caller verifies this case and its parent before projecting a window."""
    if type(radius) is not int or not 0 <= radius <= 16:
        raise ValueError("Radius must be in 0..16")
    case = strict_json(files["local-origin.json"])["case"]
    checked = strict_json(files["check.json"])
    if checked["execution_status"] != "completed":
        raise ValueError("No complete firmware observation")
    elf, instructions, words = program(files, case)
    output = HarnessOutput.model_validate(strict_json(files["observation.json"]))
    mmio = transactions(output, files["firmware.bin"], words)
    if order is None:
        order = mmio[2]["order"] if len(mmio) > 2 else 0
    count = len(output.events)
    if type(order) is not int or not 0 <= order < count:
        raise ValueError("Selected firmware retirement out of bounds")
    start, end = max(0, order - radius), min(count, order + radius + 1)
    return dict(schema_version="firmware.study-projection.v1", case=case, elf=elf.model_dump(mode="json"),
                disassembly=[i.model_dump(mode="json") for i in instructions], first_conflict=checked["first_conflict"],
                retirements=dict(start_order=start, end_order=end, total=count,
                                 rows=[r.model_dump() for r in output.events[start:end]]),
                transfers=[r.model_dump() for r in output.transfers], mmio=mmio,
                timing=timing(files["cycles.json"], output), environment=strict_json(files["tools.json"]))
