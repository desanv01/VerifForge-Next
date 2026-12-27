"""Read-only local study admission. No files from the producer are executed."""
from dataclasses import asdict
import os
import re
import xml.etree.ElementTree as ET

from veriforge.contracts import AttemptResult, FailureSignature, canonical_hash
from veriforge.rtl.runner import digest, encoded, strict_json
from . import study
from .checker import compare_retirements
from .contracts import Retirement, RVFIEvent
from .disassembly import check_objdump, listing
from .investigation import _registers, bounded_projection
from .profile import (PLATFORM, CORE_REVISION, REFERENCE_REVISION, assemble_command,
                      compile_command, reference_command)
from .runner import _simulation_output
from .trace import normalize_rvfi, parse_spike_commits

CONTROL_CYCLES = (11, 14, 17, 20, 23, 26, 29, 34, 39, 42, 45, 48, 51, 56, 59, 62, 67)
MUTANT_CYCLES = (11, 14, 17, 20, 23, 26, 29, 34, 39, 44, 47, 50, 53, 58)
CONTROL_PATH = (*range(14), 15, 16, 17)
MUTANT_PATH = (*range(10), 14, 15, 16, 17)
EXACT_FILES = (*study.PROGRAM, "dut/rvfi.json", "reference/commit.log", "retirement.json",
               "comparison.json", "disassembly.json")


def inventory(files, case):
    """Bound all untrusted data and establish one exact native inventory."""
    if (type(files) is not dict or not files.keys() <= study.NATIVE_FILES | study.STUDY_FILES
            or not {"experiment.json", "profile.json", "result.json"} <= files.keys()
            or any(type(v) is not bytes for v in files.values())
            or sum(map(len, files.values())) > study.MAX_BYTES or len(files["result.json"]) > 128 * 1024):
        raise ValueError("Invalid study file set or byte limit")
    result = AttemptResult.model_validate(strict_json(files["result.json"]))
    native = files.keys() & study.NATIVE_FILES
    saved = case == "control-saved-replay"
    allowed = study.COMMON | ({"saved-program.json"} if saved else study.COMPILE_LOGS)
    plan = study.experiment(case)
    if (not native <= allowed or files["result.json"] != result.model_dump_json(indent=2).encode()
            or not re.fullmatch("attempt-[0-9a-f]{32}", result.attempt_id)
            or result.execution_status not in ("completed", "cancelled", "infrastructure_error")
            or result.verdict in (None, "property_failure") or result.trace or result.requirement_coverage
            or result.experiment_id != plan.experiment_id
            or files["experiment.json"] != plan.model_dump_json(indent=2).encode()
            or files["profile.json"] != encoded(asdict(PLATFORM))
            or len(result.artifacts) + 1 != len(native)
            or native != {"result.json", *(ref.path for ref in result.artifacts)}
            or result.usage.artifact_bytes != sum(ref.size_bytes for ref in result.artifacts)
            or any(ref.artifact_id != f"artifact-{i}" or ref.size_bytes != len(files[ref.path])
                   or ref.sha256 != digest(files[ref.path])
                   or ref.media_type != ("application/json" if ref.path.endswith(".json") else "application/octet-stream")
                   for i, ref in enumerate(result.artifacts))):
        raise ValueError("Native inventory or plan differs")
    if saved and any(t.name == "riscv-gcc" for t in result.tool_versions):
        raise ValueError("Saved execution queried the compiler")
    if result.verdict in ("pass_within_scope", "design_mismatch"):
        if native != allowed or not 0 < result.usage.wall_time_seconds < plan.wall_time_seconds:
            raise ValueError("Incomplete or over-budget design result")
    return result


def _validate_driver(files, plan):
    paths = study.OUTPUT
    job = strict_json(files["job.json"])
    if (not isinstance(job, dict) or type(job.get("build")) is not str
            or not re.fullmatch(r"/tmp/veriforge-riscv-[a-z0-9_]{8}/build", job["build"])
            or files["job.json"] != encoded(dict(
                fixture_id=plan.fixture_id, build=job["build"], output=str(paths / "dut"),
                trace=str(paths / "dut/rvfi.json"), binary=str(paths / "smoke.bin"),
                max_cycles=plan.max_cycles, max_retired=plan.max_retired))
            or files["dut/built.marker"] != b"RTL build settled; no functional verdict yet"):
        raise ValueError("Unexpected simulation inputs")
    xml = files["dut/results.xml"]
    if len(xml) > 16384 or b"<!" in xml or b"\x00" in xml:
        raise ValueError("Invalid simulation test receipt")
    try:
        root = ET.fromstring(xml)
    except (ET.ParseError, LookupError) as exc:
        raise ValueError("Malformed simulation test receipt") from exc
    cases = root.findall(".//testcase")
    if (len(cases) != 1 or cases[0].get("name") != "observe"
            or cases[0].get("classname") != "veriforge.riscv.sim_test"
            or any(e.tag in {"failure", "error", "skipped"} for e in root.iter())):
        raise ValueError("RVFI observer test did not complete")


def _identity(files, plan, result, tools, control):
    """Recompute all five native identities from installed inputs and sealed outputs."""
    _validate_driver(files, plan)
    components = study.modules()
    source = {name: study.SOURCES[name] for name in ("upstream/picorv32.v", "picorv32_top.sv", "smoke.S", "link.ld")}
    source.update(core_revision=CORE_REVISION, fixture_id=plan.fixture_id, profile_code_hash=components["riscv/profile.py"])
    checker = {name: components["riscv/" + name] for name in ("checker.py", "trace.py", "contracts.py")}
    saved = "saved-program.json" in files
    names = ("verilator", "spike-revision", "cocotb", "python") if saved else (
        "verilator", "riscv-gcc", "spike-revision", "cocotb", "python")
    versions = [dict(name=k, version=study.TOOLS[k]) for k in names]
    out = study.OUTPUT
    environment = dict(
        tools=versions, reference_revision=REFERENCE_REVISION, reference_submodules=study.SUBMODULES,
        elf_hash=digest(files["smoke.elf"]), object_hash=digest(files["smoke.o"]),
        binary_hash=digest(files["smoke.bin"]), assembly_command=[] if saved else list(assemble_command(out)),
        compiler_command=[] if saved else list(compile_command(out)),
        reference_command=list(reference_command(out / "smoke.elf", out / "reference/commit.log", plan.max_retired)),
        spike_binary_hash=tools["binary_hashes"]["spike"], image_package_hash=tools["packages_sha256"],
        driver_hash=components["riscv/sim_test.py"], memory_hash=components["riscv/memory.py"],
        job_hash=components["riscv/sim_job.py"])
    if saved:
        parent = strict_json(control["result.json"])
        proof = dict(schema_version="riscv.saved-program.v1", original_result_sha256=digest(control["result.json"]),
                     original_attempt_id=parent["attempt_id"], original_experiment_id=parent["experiment_id"],
                     original_identity=parent["identity"], original_run_identity=None,
                     program_hashes={k: digest(control[k]) for k in study.PROGRAM})
        if files["saved-program.json"] != encoded(proof):
            raise ValueError("Native saved proof differs from this control")
        environment.update(program_mode="saved_program_no_compilation", saved_program_sha256=digest(encoded(proof)))
    if (files["source-manifest.json"] != encoded(source) or files["checker-manifest.json"] != encoded(checker)
            or files["environment.json"] != encoded(environment)
            or [v.model_dump() for v in result.tool_versions] != versions
            or result.identity.model_dump() != dict(
                source_hash=digest(encoded(source)), checker_hash=digest(encoded(checker)),
                contract_hash=digest(files["profile.json"]), experiment_hash=canonical_hash(plan),
                environment_hash=digest(encoded(environment)))):
        raise ValueError("Native identities, runtime, or tool recipe differ")


def _reference(raw, rows):
    # Values derived from the fixed smoke.S operations. Check the entire Spike
    # log as the native normalizer intentionally stops at the first mailbox write.
    text = raw.decode("ascii")
    reference = parse_spike_commits(text, max_retired=256)
    lines = text.splitlines()
    if len(lines) != 256 or len(reference) != 17:
        raise ValueError("Wrong reference length")
    effects = {
        0: "x2 0x80010000", 1: "x2 0x8000fef0", 2: "x5 0x80000000", 3: "x5 0x80000100",
        4: "x6 0x00000007", 5: "x7 0x00000005", 6: "x28 0x00000002",
        7: "mem 0x80000100 0x00000002", 8: "x29 0x00000002 mem 0x80000100",
        10: "x30 0xffffffff", 11: "x31 0x00000001", 12: "x11 0x00000001",
        15: "x10 0x80010000", 16: "x10 0x8000ff00", 17: "mem 0x8000ff00 0x00000001",
    }
    for i, line in enumerate(lines):
        index = CONTROL_PATH[i] if i < 17 else 18
        row = rows[index]
        prefix = f"core 0: 3 0x{row['pc']:08x} (0x{row['instruction']:08x})"
        if line.split() != (prefix + " " + effects.get(index, "")).split():
            raise ValueError("Unexpected Spike path, write, or post-stop instruction")
    return reference


def _observed(raw, plan):
    record = strict_json(raw)
    output = _simulation_output(None, plan, raw_bytes=raw)
    if any(event.keys() != RVFIEvent.model_fields.keys() for event in record["events"]):
        raise ValueError("Missing RVFI capture fields")
    events = normalize_rvfi(output.events, max_retired=plan.max_retired)
    if len(events) != len(output.events):
        raise ValueError("Unconsumed RVFI rows")
    for row in output.events:
        if row.cycle < 5 or (not row.rvfi_rd_addr and row.rvfi_rd_wdata):
            raise ValueError("RVFI event during reset or invalid x0 result")
    return output, events


def _qualifies(output, rows, mutant):
    """Require this exact path, including diagnostic effects *after* a seeded mismatch."""
    path, cycles = (MUTANT_PATH, MUTANT_CYCLES) if mutant else (CONTROL_PATH, CONTROL_CYCLES)
    if (output.termination != "completion_store_retired" or tuple(e.cycle for e in output.events) != cycles):
        return False
    registers = [0] * 32
    # The seeded fixture flips physical writes, after the RVFI result. Check
    # dead writes as well, including x7 and the failure branch after order 1.
    diagnostic = {0: 0x80010000, 1: 0x8000fef1, 2: 0x80000000, 3: 0x80000101,
                  4: 7, 5: 5, 6: 2, 8: 3, 14: 2, 15: 0x80010000, 16: 0x8000ff01}
    for index, event in zip(path, output.events, strict=True):
        word = rows[index]["instruction"]
        opcode = word & 127
        rd = 0 if opcode in (0x23, 0x63) else (word >> 7) & 31
        source = 0 if opcode == 0x37 else registers[(word >> 15) & 31]
        if (event.rvfi_pc_rdata != rows[index]["pc"] or event.rvfi_insn != word
                or event.rvfi_trap or event.rvfi_intr or event.rvfi_rd_addr != rd
                or event.rvfi_rs1_rdata != source
                or (mutant and event.rvfi_rd_wdata != diagnostic.get(index, 0))):
            return False
        if opcode in (3, 0x23):
            # All three accesses are aligned zero-offset words. Check the
            # address independently of the bus fields used by normalize_rvfi.
            address = PLATFORM.completion if index == 17 else PLATFORM.entry + 256
            masks = (15, 0) if opcode == 3 else (0, 15)
            data = event.rvfi_mem_rdata if opcode == 3 else event.rvfi_mem_wdata
            expected = 3 if mutant else 1 if index == 17 else 2
            if (source != address or event.rvfi_mem_addr != address
                    or (event.rvfi_mem_rmask, event.rvfi_mem_wmask) != masks or data != expected
                    or (opcode == 3 and event.rvfi_rd_wdata != data)
                    or (opcode == 0x23 and registers[(word >> 20) & 31] != data)):
                return False
        elif event.rvfi_mem_rmask or event.rvfi_mem_wmask:
            return False
        if rd:
            registers[rd] = event.rvfi_rd_wdata ^ int(mutant)
    return True


def _divergence(checked, actual):
    first = checked.first_divergence
    if first:
        return dict(order=first.order, cycle=actual[first.order].source_cycle, field=first.field,
                    requirement_id=first.requirement_id, expected=strict_json(first.expected.encode()),
                    observed=strict_json(first.observed.encode()))


def _compare(files, result, plan, rows, mutant):
    expected = _reference(files["reference/commit.log"], rows)
    output, actual = _observed(files["dut/rvfi.json"], plan)
    checked = compare_retirements(expected, actual)
    pair = dict(schema_version="riscv.retirement-pair.v1", reference=[e.model_dump() for e in expected],
                observed=[e.model_dump() for e in actual])
    if (result.usage.cycles != output.cycles or result.verdict != checked.verdict
            or files["retirement.json"] != encoded(pair)
            or files["comparison.json"] != checked.model_dump_json(indent=2).encode()):
        raise ValueError("Stored result differs from raw comparison")
    first = _divergence(checked, actual)
    if first:
        difference = checked.first_divergence
        signature = FailureSignature(
            requirement_id=difference.requirement_id, failure_class="riscv." + difference.field,
            first_cycle=first["cycle"], expected=difference.expected, observed=difference.observed,
            signature_hash=digest(encoded(dict(checker=result.identity.checker_hash,
                                               contract=result.identity.contract_hash, field=difference.field))))
        if result.failure_signature != signature:
            raise ValueError("Unbound first conflict")
    expected_first = dict(order=1, cycle=14, field="rd_value", requirement_id="RISCV_ARCH_RETIREMENT",
                          expected=0x8000fef0, observed=0x8000fef1) if mutant else None
    qualified = (first == expected_first and checked.compared == (2 if mutant else 17)
                 and _qualifies(output, rows, mutant))
    return dict(accepted=qualified, reason=checked.reason if qualified else "Unexpected RV32I outcome or timing",
                reference_count=len(expected), retired_count=len(actual), compared_count=checked.compared,
                first_divergence=first)


def verify_control(control, context):
    """Before any replay, independently validate the supplied, same-job root."""
    if context["case"] == "control":
        if control is not None:
            raise ValueError("Control cannot have an ancestor")
        return None
    if type(control) is not dict or "local-origin.json" not in control:
        raise ValueError("A sealed passing control is required")
    inventory(control, "control")
    origin = strict_json(control["local-origin.json"])
    if type(origin) is not dict or origin.get("attempt_id") == context["attempt_id"]:
        raise ValueError("Invalid control identity")
    verified = verify_case(control, "control", workspace_id=context["workspace_id"], job_id=context["job_id"],
                           release=context["release"], attempt_id=origin.get("attempt_id"))
    if not verified["accepted"]:
        raise ValueError("Control is not qualified")
    return verified


def _evidence(files, context, result, control):
    tools = strict_json(files["tools.json"])
    if (type(tools) is not dict or files["tools.json"] != encoded(study.tool_receipt(
            tools.get("binary_hashes"), tools.get("packages_sha256")))):
        raise ValueError("Invalid tool receipt")
    if control is not None and files["tools.json"] != control["tools.json"]:
        raise ValueError("Runtime changed between cases")
    if (os.getenv("VF_RISCV_RELEASE") == context["release"]
            and digest(files["tools.json"]) != study.installed_tools_sha256()):
        raise ValueError("Runtime differs from the installed qualification")
    if files["study-environment.json"] != study.envelope(context, result, files, control):
        raise ValueError("Local study environment differs")
    derived = {"tools.json", "study-environment.json"}
    for name, raw in study.sources().items():
        if files["sources/" + name] != raw:
            raise ValueError("Unexpected source evidence")
        derived.add("sources/" + name)
    if result.verdict in ("pass_within_scope", "design_mismatch"):
        derived.add("disassembly.json")
        if not control:
            derived.update(("local-origin.json", "objdump.txt"))
            if files["local-origin.json"] != study.origin(context, result, files):
                raise ValueError("Control origin mismatch")
    if files.keys() & study.STUDY_FILES != derived:
        raise ValueError("Wrong study artifact inventory")
    return tools


def _verify_case(files, context, control):
    case = context["case"]
    plan = study.experiment(case)
    result = inventory(files, case)
    parent = verify_control(control, context)
    if parent and parent["native_attempt_id"] == result.attempt_id:
        raise ValueError("Native attempt reused")
    tools = _evidence(files, context, result, control)
    replay = case in study.CASES[2:]
    summary = dict(
        case=case, attempt_id=context["attempt_id"], native_attempt_id=result.attempt_id,
        mode=context["mode"], accepted=False, execution_status=str(result.execution_status),
        verdict=str(result.verdict), reason=str(result.verdict), identity=None, first_divergence=None,
        failure_signature=None, reference_count=0, retired_count=0, compared_count=0,
        cycles=result.usage.cycles, wall_time_seconds=result.usage.wall_time_seconds,
        program_hashes={}, parent_attempt_id=parent["attempt_id"] if replay else None,
        replay="inconclusive" if replay else "not_applicable", provenance="incomplete",
        study_environment_hash=digest(files["study-environment.json"]))
    if result.verdict not in ("pass_within_scope", "design_mismatch"):
        return summary
    program = listing(files)
    if files["disassembly.json"] != encoded(program):
        raise ValueError("Disassembly artifact differs")
    if case == "control":
        check_objdump(files["objdump.txt"], program["disassembly"])
    _identity(files, plan, result, tools, control)
    summary.update(_compare(files, result, plan, program["disassembly"], case == "mutant"))
    summary.update(provenance="verified", identity=result.identity.model_dump(mode="json"),
                   failure_signature=result.failure_signature.model_dump() if result.failure_signature else None,
                   program_hashes=dict(study.PROGRAM))
    if control:
        if files["reference/commit.log"] != control["reference/commit.log"]:
            raise ValueError("Reference execution differs from the control")
        if any(files[name] != control[name] for name in study.PROGRAM):
            raise ValueError("Program bytes differ from the control")
        if replay:
            same_runtime = files["environment.json"] == control["environment.json"]
            if (same_runtime != (case == "control-replay")
                    or any(files[name] != control[name] for name in EXACT_FILES)):
                summary.update(accepted=False, reason="Replay differs from control evidence")
            elif summary["accepted"]:
                summary.update(replay="exact")
    return summary


def verify_case(files, case, *, workspace_id, job_id, attempt_id, release, control=None):
    """Read immutable byte maps only. Invalid evidence cannot produce a verdict."""
    try:
        context = study.binding(case, workspace_id, job_id, attempt_id, release)
        return _verify_case(files, context, control)
    except (KeyError, TypeError, AttributeError, IndexError, OverflowError, RecursionError) as exc:
        raise ValueError("Invalid or incomplete RV32I study evidence") from exc


def projection(files, *, order=None, radius=5):
    """Caller has revalidated this version and its exact parent on readback."""
    if type(radius) is not int or not 0 <= radius <= 16:
        raise ValueError("Radius must be an integer in 0..16")
    context = strict_json(files["study-environment.json"])
    pair = strict_json(files["retirement.json"])
    expected, actual = (tuple(Retirement.model_validate(row) for row in pair[side])
                        for side in ("reference", "observed"))
    first = _divergence(compare_retirements(expected, actual), actual)
    if order is None:
        order = first["order"] if first else 0
    count = max(len(expected), len(actual))
    if type(order) is not int or not 0 <= order < count:
        raise ValueError("Selected order is outside the trace")
    start, end = max(0, order - radius), min(count, order + radius + 1)
    rows = [dict(order=i, reference=expected[i].model_dump() if i < len(expected) else None,
                 observed=actual[i].model_dump() if i < len(actual) else None) for i in range(start, end)]
    return bounded_projection(dict(
        schema_version="riscv.study-projection.v1", case=context["case"], first_divergence=first,
        retirements=dict(start_order=start, end_order=end, total_reference=len(expected),
                         total_observed=len(actual), rows=rows),
        registers=dict(at_order=order, reference=_registers(expected, order), observed=_registers(actual, order)),
        environment=strict_json(files["environment.json"]), **listing(files)))
