"""Offline checks only. Retained traces plus synthetic sidecars are never run evidence."""
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from veriforge.core import firmware_transport as transport
from veriforge.firmware import study, validation
from veriforge.firmware.harness import HarnessOutput
from veriforge.firmware.monitor import _Monitor
from veriforge.rtl.runner import digest, encoded, strict_json

SAVED = Path(__file__).resolve().parents[2] / "docs/evidence/firmware/2026-10-30"


def _samples(trace):
    accepted = {row.cycle: row for row in trace.transfers}
    committed = {row.cycle for row in trace.events}
    rows = []
    for i in range(trace.cycles):
        bus = accepted.get(i)
        rows.append(dict(cycle=i, resetn=i >= 5, retired=i in committed, ready=bool(bus), valid=bool(bus),
                         read_data=bus.read_data if bus else None,
                         request=bus.model_dump(exclude={"sequence", "cycle", "read_data"}) if bus else None))
    return dict(schema_version="firmware.cycles.v1", samples=rows)


def _trace(case):
    return HarnessOutput.model_validate_json((SAVED / case / "observation.json").read_bytes())


def _listing(case, monkeypatch):
    """Only check retained program files. The original objects/map aren't in this packet."""
    names = ("firmware.elf", "firmware.bin", "disassembly.txt", "elf_headers.txt")
    monkeypatch.setattr(study, "PROGRAM", names)
    return {k: (SAVED / case / k).read_bytes() for k in (*names, "observation.json", "preparation.json")}


def test_reviewed_profile():
    reviewed = study.profile()
    assert reviewed["checker_sha256"] == "e492402996430dd2a88478a040b98c7c976c4c42a8049b417055d57cfe6468c4"
    assert reviewed["candidate_diff_sha256"] == digest(reviewed["candidate_diff"].encode())
    assert tuple(i["case"] for i in reviewed["cases"]) == study.CASES
    assert [i["parent"] for i in reviewed["cases"]] == [None, None, "bad", "bad", "bad", "candidate", "candidate"]
    assert study.label("bad-recompile") == "bad" and study.label("candidate-replay") == "candidate-replay"
    assert all(digest(v.encode()) == reviewed["sources"][k] for k, v in reviewed["texts"].items())
    with pytest.raises(ValueError):
        study.plan("control-replay")


@pytest.mark.parametrize("case", ["bad", "control", "candidate"])
def test_retained_program_raw_join_and_literal_checker(case, monkeypatch):
    files = _listing(case, monkeypatch)
    files["cycles.json"] = encoded(_samples(_trace(case)))
    files["execution.json"] = encoded(dict(completed=True))
    files["local-origin.json"] = encoded(dict(case=case))
    files["tools.json"] = b"{}"
    checked = validation.check(files, case)
    assert checked["qualified"]
    files["check.json"] = encoded(checked)
    view = validation.projection(files)
    assert view["timing"] == dict(first_retirement_cycle=11, first_fetch_cycle=7, stall_cycles=[], release_cycle=5)
    mmio = view["mmio"]
    assert mmio[2]["source"] == "main.c" and mmio[2]["line"] == 15 and mmio[2]["header_line"] == 3
    assert mmio[3]["source"] == "independent_probe.S" and mmio[3]["line"] == 8
    if case == "bad":
        assert checked["failure_signature"] == strict_json((SAVED / "bad.check.json").read_bytes())["failure_signature"]
        assert (mmio[2]["sequence"], mmio[2]["cycle"], mmio[2]["order"], mmio[2]["pc"]) == (31, 95, 22, 0x800000A0)
        assert mmio[2]["rtl_line"] == 19 and mmio[3]["read_data"] == 0
    else:
        assert checked["failure_signature"] is None
        assert (mmio[2]["sequence"], mmio[2]["cycle"], mmio[2]["order"], mmio[2]["pc"]) == (29, 90, 21, 0x80000098)
        assert mmio[5]["effective_address"] == 0x40000009 and mmio[5]["width_bits"] == 8
        assert mmio[5]["model_before"] == 0xAABBCCDD and mmio[5]["model_after"] == 0xAABB11DD
    assert len(validation.projection(files, order=0, radius=0)["retirements"]["rows"]) == 1
    with pytest.raises(ValueError):
        validation.projection(files, order=checked["retired_count"])
    with pytest.raises(ValueError):
        validation.projection(files, radius=True)


@pytest.mark.parametrize("field,offset", [("firmware.elf", 18), ("firmware.elf", 24), ("firmware.elf", 36),
                                          ("firmware.elf", 66), ("firmware.bin", 0), ("elf_headers.txt", 0)])
def test_elf_and_flat_image_fail_closed(field, offset, monkeypatch):
    files = _listing("bad", monkeypatch)
    changed = bytearray(files[field])
    changed[offset] ^= 1
    files[field] = bytes(changed)
    with pytest.raises(ValueError):
        validation.program(files, "bad")


@pytest.mark.parametrize("cycle,key,value", [(0, "resetn", True), (4, "retired", True), (5, "cycle", 6),
                                             (7, "ready", False), (7, "read_data", 0), (7, "valid", 1),
                                             (11, "retired", False), (21, "ready", True)])
def test_reset_stability_and_handshake(cycle, key, value):
    trace = _trace("bad")
    samples = _samples(trace)
    samples["samples"][cycle][key] = value
    with pytest.raises(ValueError):
        validation.timing(encoded(samples), trace)


def test_request_does_not_change_while_stalled():
    trace = _trace("bad")
    samples = _samples(trace)
    row = samples["samples"][7]
    samples["samples"][6].update(valid=True, request=dict(row["request"], address=0x80000004), read_data=0)
    with pytest.raises(ValueError, match="Unstable"):
        validation.timing(encoded(samples), trace)


@pytest.mark.parametrize("mutation", ["missing", "duplicate", "trap", "fetch", "mask", "width", "probe", "completion"])
def test_invalid_raw_evidence_never_qualifies(mutation, monkeypatch):
    files = _listing("control", monkeypatch)
    data = strict_json(files["observation.json"])
    if mutation == "missing":
        data["transfers"].pop(34)
    elif mutation == "duplicate":
        data["transfers"].insert(29, data["transfers"][29])
    elif mutation == "trap":
        data["events"][4]["rvfi_trap"] = True
    elif mutation == "fetch":
        data["transfers"][0]["read_data"] ^= 1
    elif mutation == "mask":
        data["events"][34]["rvfi_mem_wmask"] = 15
        data["transfers"][45]["write_strobes"] = 15
    elif mutation == "width":
        data["events"][34]["rvfi_insn"] ^= 0x2000
    elif mutation == "probe":
        data["transfers"][34]["read_data"] = 0
        data["events"][25]["rvfi_mem_rdata"] = 0
    else:
        data["events"][-1]["rvfi_mem_wdata"] = 2
        data["transfers"][-1]["write_data"] = 2
    files.update({"cycles.json": encoded(_samples(HarnessOutput.model_validate(data))),
                  "observation.json": encoded(data), "execution.json": encoded(dict(completed=True))})
    if mutation in ("probe", "completion"):
        result = validation.check(files, "control")
        assert not result["qualified"] and result["verdict"] == "design_mismatch"
    else:
        with pytest.raises(ValueError):
            validation.check(files, "control")


def test_monitor_sample_order():
    dut = SimpleNamespace(**{k: SimpleNamespace(value=0) for k in (
        "clk", "resetn", "mem_ready", "mem_valid", "mem_instr", "mem_addr", "mem_wdata",
        "mem_rdata", "mem_wstrb", "rvfi_valid")})
    monitor = _Monitor(dut)
    monitor.clk.value = 0
    dut.mem_addr.value = 0x40000004
    dut.mem_valid.value = dut.mem_ready.value = dut.resetn.value = 1
    monitor.clk.value = 1
    dut.mem_addr.value = 0
    dut.rvfi_valid.value = 1
    monitor.clk.value = 0
    assert monitor.rows[0]["retired"] is True and monitor.rows[0]["request"]["address"] == 0x40000004


def test_ancestry_and_file_admission():
    context = study.binding("bad", uuid4().hex, str(uuid4()), str(uuid4()), "sha256:" + "a" * 64)
    with pytest.raises(ValueError):
        validation.verify_parent({}, context)
    with pytest.raises(ValueError):
        validation.verify_parent(None, dict(context, case="candidate"))
    with pytest.raises(ValueError):
        transport._decode({"../unknown": "AA=="})
    with pytest.raises(ValueError):
        validation.inventory({**dict.fromkeys(study.STUDY_FILES, b""), "cycles.json": b"x" * (study.MAX_FILE_BYTES + 1)})


@pytest.mark.parametrize("case", ["control", "bad", "candidate"])
def test_exact_preparation_and_protected_inputs(case):
    sources = study.sources()
    files = {name: sources[name] for name in study.controller.PREPARED if name in sources}
    files.update({name: (SAVED / case / name).read_bytes() for name in ("address-check.json", "preparation.json")})
    files["registers.h"] = sources[study.header(case)]
    files["original-bad-registers.h"] = sources[study.header("bad")]
    if case == "candidate":
        files["candidate.diff"] = study.profile()["candidate_diff"].encode()
    assert validation.preparation(files, case)["selected_header_hash"] == digest(files["registers.h"])
    for name in ("main.c", "registers.h", "original-bad-registers.h", "native_registers.sv", "preparation.json"):
        with pytest.raises(ValueError):
            validation.preparation({**files, name: files[name] + b" "}, case)


@pytest.mark.parametrize("case", ["bad-replay", "candidate-replay"])
def test_saved_program_refuses_foreign_execution_and_firmware_tool(case):
    native = strict_json((SAVED / case / "execution.json").read_bytes())
    parent = {"execution.json": b"synthetic parent"}
    preparation = strict_json((SAVED / case / "preparation.json").read_bytes())
    context = {"mode": "saved_program", "case": case}
    native.update(schema_version="firmware.execution.v1", files={})
    with pytest.raises(ValueError, match="execution reference"):
        validation._receipt({"execution.json": encoded(native)}, context, parent, preparation, study.HOSTED)
    native["replay_original_hash"] = digest(parent["execution.json"])
    native["commands"][0]["argv"] = preparation["recipes"]["compile_main"]
    with pytest.raises(ValueError, match="invocation"):
        validation._receipt({"execution.json": encoded(native)}, context, parent, preparation, study.HOSTED)
