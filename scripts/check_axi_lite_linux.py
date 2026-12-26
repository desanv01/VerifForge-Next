"""Mandatory Linux AXI-Lite controls, fault signatures, mapped-storage diagnostic and exact replay."""
from __future__ import annotations

import argparse
from pathlib import Path
import tempfile

from veriforge.axi_lite import AxiLiteExperiment, AxiLiteTrace, oracle, runner
from veriforge.axi_lite.waveform import check_vcd
from veriforge.contracts import AttemptResult, canonical_hash
from veriforge.core import axi_lite_profile as profile
from veriforge.rtl.runner import digest, encoded, strict_json

# Independent expected outcomes for the legal short witnesses only.
FAILURES = {
    "axil_aw_w_order_bug": (
        "property_failure", 7, "AXIL_PROGRESS", "axil.response_bound", "bVALID within 4 edges", "4",
        "61fdee04f2d08d1d2c5e997f61932ef5cce268bf39c08e3c3542e9813b6d220d"),
    "axil_strobe_bug": (
        "design_mismatch", 7, "AXIL_READ", "axil.read_value", "(0, 297481181)", "(0, 2864434397)",
        "94a92ca3c042d3481c194c6a1220017ac61df37eebdcc4428165d3a50789aa69"),
    "axil_response_stability_bug": (
        "property_failure", 4, "AXIL_HANDSHAKE", "axil.stalled_response", "stable VALID/payload", "b",
        "656ee4d1081da4e7ec2c8b3ef43ca33f9d5019fa2880eb5cd79ecbaf9cb3eac3"),
}


def diagnostic():
    """Read mapped storage after all invalid writes, before any further reset."""
    rows = [{"reset_n": False}, {}]
    for addr in (0, 1, 16, 255):
        rows.extend([dict(aw_valid=True, aw_addr=addr, w_valid=True,
                          w_data=0xFFFFFFFF if addr else 0x12345678), {}])
    for addr in (0, 4, 8, 12):
        rows.extend([dict(ar_valid=True, ar_addr=addr), {}])
    return AxiLiteExperiment(experiment_id="axil-invalid-write-readback", cycles=[*rows, {}])


def cases():
    yield "directed", runner.directed_experiment(), 149
    for name, length in (("order", 11), ("strobe", 9), ("response", 7)):
        yield name, runner.witness_experiment(name), length
    yield "ordering fault", runner.witness_experiment("order", "axil_aw_w_order_bug"), 11
    yield "strobe fault", profile.preset(), 9
    yield "stability fault", runner.witness_experiment("response", "axil_response_stability_bug"), 7
    yield "invalid write readback", diagnostic(), 19


def _require(condition, message):
    if not condition:
        raise SystemExit(message)


def _transfers(rows, plan, channel):
    for i, (drive, observed) in enumerate(zip(plan.cycles, rows, strict=True)):
        valid, ready = (drive, observed) if channel in ("aw", "w", "ar") else (observed, drive)
        if drive.reset_n and getattr(valid, channel + "_valid") and getattr(ready, channel + "_ready"):
            yield i


def _control(label, rows, plan):
    """Check the actual transfer schedule in addition to running the general ledger."""
    if label == "invalid write readback":
        _require([r.b_resp for r in rows if r.b_valid] == [0, 2, 2, 2]
                 and [(r.r_resp, r.r_data) for r in rows if r.r_valid] == [(0, 0x12345678), (0, 0), (0, 0), (0, 0)]
                 and not (rows[-1].r_valid or rows[-1].b_valid), "Invalid-write storage readback differs")
    if label == "directed":
        words = (
            0x11223344, 0x112233DD, 0x1122CC44, 0x1122CCDD, 0x11BB3344, 0x11BB33DD, 0x11BBCC44, 0x11BBCCDD,
            0xAA223344, 0xAA2233DD, 0xAA22CC44, 0xAA22CCDD, 0xAABB3344, 0xAABB33DD, 0xAABBCC44, 0xAABBCCDD)
        _require([rows[i].r_data for i in range(19, 110, 6)] == list(words)
                 and [rows[i].r_data for i in (11, 13, 111, 112, 113, 116)] == [0x11223344, 0x55667788, 0, 0, 0, 37]
                 and all(rows[i].b_valid and rows[i].r_valid for i in (111, 112, 113, 138))
                 and all(not rows[i].b_valid and not rows[i].r_valid for i in (131, 135, 139))
                 and all(rows[i].r_valid and rows[i].r_data == 0 for i in (142, 144, 146, 148)),
                 "Directed mask, split-write, collision, backpressure or reset evidence differs")
    if label == "response":
        _require([i for i, r in enumerate(rows) if r.b_valid] == [3, 4, 5], "Missing stable B response")
    if label in {"directed", "order", "strobe", "response", "invalid write readback"}:
        for channel in ("aw", "w", "ar"):
            offers = [i for i, drive in enumerate(plan.cycles) if getattr(drive, channel + "_valid")]
            _require(list(_transfers(rows, plan, channel)) == offers, "A planned request was not accepted")
        b, r = {
            "order": ([4], [9]), "strobe": ([3, 5], [7]), "response": ([5], []),
            "invalid write readback": ([3, 5, 7, 9], [11, 13, 15, 17]),
            "directed": ([5, 9, *(i for t in range(15, 111, 6) for i in (t, t + 2)), 113, 118, 122, 126],
                         [11, 13, *range(19, 110, 6), 113, 116, 120, 124, 128, 142, 144, 146, 148]),
        }[label]
        _require(list(_transfers(rows, plan, "b")) == b and list(_transfers(rows, plan, "r")) == r,
                 "Unexpected response handshake timing")


def _run(label, plan, size, installed):
    with tempfile.TemporaryDirectory(prefix="run-") as tmp:
        folder = Path(tmp)
        result = runner.run_experiment(plan, folder, waves=True)
        print(label, result.attempt_id, result.execution_status, result.verdict, result.usage,
              result.tool_versions, flush=True)
        expected = FAILURES.get(plan.fixture_id)
        _require(result.execution_status == "completed" and result.identity and not result.uncertainties
                 and not result.trace and result.usage.cycles == size == plan.cycle_count
                 and 0 < result.usage.wall_time_seconds <= 120
                 and result.verdict == (expected[0] if expected else "pass_within_scope")
                 and result == AttemptResult.model_validate_json((folder / "result.json").read_bytes()),
                 "Missing or unexpected real simulator result")
        files = {p.name: p.read_bytes() for p in folder.iterdir()}
        _require(sum(map(len, files.values())) <= profile.MAX_BYTES
                 and all(len(files[a.path]) == a.size_bytes and digest(files[a.path]) == a.sha256
                         for a in result.artifacts), "Invalid native artifact inventory")
        _require(files["stimulus.json"] == encoded(profile.expand(plan))
                 and digest(files["registers.sv"]) == profile.RTL_HASH
                 and result.identity.experiment_hash == canonical_hash(plan)
                 and result.identity.contract_hash == profile.CONTRACT_HASH
                 and result.identity.checker_hash == profile.CHECKER_HASH
                 and result.identity.environment_hash == digest(files["environment.json"])
                 and {t.name for t in result.tool_versions} == {"verilator", "gcc", "make", "cocotb", "python"},
                 "Control source, stimulus or tools changed")
        if installed:
            log = files["execution.log"]
            _require(b"Verilator runtime SHA256SUMS" in log and b"verilated.cpp" not in log
                     and all(t in log for t in (b"Vtop__ALL.cpp", b"verilator.cpp", b" -o axil_registers")),
                     "Expected fixed runtime, fresh model and link")
        observed = strict_json(files["observed.json"])
        trace = AxiLiteTrace.model_validate(observed)
        checked = oracle.check(plan, trace)
        _require(trace.model_dump(mode="json") == observed and checked.verdict == result.verdict
                 and files["check.json"] == checked.model_dump_json(indent=2).encode()
                 and checked.checked_cycles == (expected[1] + 1 if expected else size),
                 "Native envelope or independent verdict differs")
        sig = result.failure_signature
        actual = None if sig is None else (result.verdict, sig.first_cycle, sig.requirement_id, sig.failure_class,
                                            sig.expected, sig.observed, sig.signature_hash)
        _require(actual == expected, "Seeded failure signature changed")
        samples = check_vcd(files["dump.vcd"], profile.expand(plan), observed["observations"],
                            runner.FIXTURES[plan.fixture_id])
        _control(label, trace.observations, plan)
        print(label, "checked", checked.checked_cycles, actual, "VCD", digest(files["dump.vcd"]),
              "semantic", samples, "identity", result.identity, flush=True)
        return result.attempt_id, (result.identity, files["stimulus.json"], observed, checked, actual, samples)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--installed", action="store_true")
    options = parser.parse_args()
    attempts = set()
    for label, plan, size in cases():
        plan = plan.model_copy(update={"budget": plan.budget.model_copy(
            update={"wall_time_seconds": 120.0, "max_artifact_bytes": profile.MAX_BYTES})})
        ident, facts = _run(label, plan, size, options.installed)
        attempts.add(ident)
        if label == "strobe fault":
            source, saved = plan, facts
    ident, replay = _run("strobe replay", source, 9, options.installed)
    _require(len(attempts) == 8 and ident not in attempts and replay == saved, "Strobe replay differs")
    print("Nine independent simulator attempts checked and temporary output directories retired.", flush=True)


if __name__ == "__main__":
    main()
