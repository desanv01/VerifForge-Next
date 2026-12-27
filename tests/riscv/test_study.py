"""Pure tests using archived traces and deliberately synthetic local envelopes.

No tool, simulator, socket service or current execution evidence is produced.
"""
import struct
import threading
from uuid import uuid4

import pytest

from veriforge.contracts import ArtifactReference, AttemptResult
from veriforge.core import riscv_transport as transport
from veriforge.riscv import disassembly, study, validation
from veriforge.riscv.profile import ROOT, assemble_command, compile_command, reference_command
from veriforge.rtl.runner import digest, encoded, strict_json

ARCHIVE = ROOT / "docs/evidence/riscv/2026-10-30"
JOB = dict(workspace_id="a" * 32, job_id=str(uuid4()), release="sha256:" + "b" * 64)
TOOLS = study.tool_receipt({k: digest(k.encode()) for k in study.BINARIES}, "c" * 64)


def _reseal(files, case, args, result, control=None):
    """Recompute every outer digest so a refusal exercises the underlying checks."""
    names = sorted(files.keys() & study.NATIVE_FILES - {"result.json"})
    refs = tuple(ArtifactReference(artifact_id=f"artifact-{i}", path=k, sha256=digest(files[k]),
                                   size_bytes=len(files[k]), media_type="application/json" if k.endswith(".json")
                                   else "application/octet-stream") for i, k in enumerate(names))
    usage = result.usage.model_copy(update={"artifact_bytes": sum(ref.size_bytes for ref in refs)})
    result = result.model_copy(update={"artifacts": refs, "usage": usage})
    files["result.json"] = result.model_dump_json(indent=2).encode()
    context = study.binding(case, **args)
    if case == "control" and result.identity:
        files["local-origin.json"] = study.origin(context, result, files)
    files["study-environment.json"] = study.envelope(context, result, files, control)
    return files


def synthetic(case, args, control=None):
    source = ARCHIVE / ("mutant" if case == "mutant" else "control")
    files = {p.relative_to(source).as_posix(): p.read_bytes().replace(b"\r\n", b"\n")
             for p in source.rglob("*") if p.is_file()}
    for name in study.PROGRAM:
        files[name] = (source / name).read_bytes()
    result = AttemptResult.model_validate_json(files["result.json"])
    result = result.model_copy(update={"attempt_id": "attempt-" + uuid4().hex})
    files.update({"sources/" + k: v for k, v in study.sources().items()})
    files["tools.json"] = encoded(TOOLS)
    files["dut/results.xml"] = (
        b'<testsuites><testsuite><testcase name="observe" classname="veriforge.riscv.sim_test"/>'
        b'</testsuite></testsuites>')
    files["dut/built.marker"] = b"RTL build settled; no functional verdict yet"
    files["reference/execution.log"] = files["dut/execution.log"] = b"synthetic"
    out = study.OUTPUT
    plan = study.experiment(case)
    files["job.json"] = encoded(dict(
        fixture_id=plan.fixture_id, build="/tmp/veriforge-riscv-12345678/build", output=str(out / "dut"),
        binary=str(out / "smoke.bin"), trace=str(out / "dut/rvfi.json"), max_cycles=100000, max_retired=256))
    listing = disassembly.listing(files)
    files["disassembly.json"] = encoded(listing)
    if case == "control":
        files["objdump.txt"] = "".join(
            f"{r['pc']:08x}: {r['instruction']:08x} {r['text']}\n" for r in listing["disassembly"]).encode()
    environment = strict_json(files["environment.json"])
    environment.update(spike_binary_hash=TOOLS["binary_hashes"]["spike"], image_package_hash=TOOLS["packages_sha256"],
                       reference_command=list(reference_command(out / "smoke.elf", out / "reference/commit.log")))
    if case == "control-saved-replay":
        parent = strict_json(control["result.json"])
        files["saved-program.json"] = encoded(dict(
            schema_version="riscv.saved-program.v1", original_attempt_id=parent["attempt_id"],
            original_experiment_id=parent["experiment_id"], original_identity=parent["identity"],
            original_run_identity=None, original_result_sha256=digest(control["result.json"]), program_hashes=study.PROGRAM))
        versions = tuple(t for t in result.tool_versions if t.name != "riscv-gcc")
        result = result.model_copy(update={"tool_versions": versions})
        environment.update(tools=[t.model_dump() for t in versions], program_mode="saved_program_no_compilation",
                           assembly_command=[], compiler_command=[], saved_program_sha256=digest(files["saved-program.json"]))
    else:
        environment.update(assembly_command=list(assemble_command(out)), compiler_command=list(compile_command(out)))
        files.update(dict.fromkeys(study.COMPILE_LOGS, b""))
    files["environment.json"] = encoded(environment)
    result = result.model_copy(update={
        "identity": result.identity.model_copy(update={"environment_hash": digest(files["environment.json"])})})
    return _reseal(files, case, args, result, control)


@pytest.fixture
def root():
    args = dict(**JOB, attempt_id=str(uuid4()))
    return args, synthetic("control", args)


def test_four_case_contract_and_projection(root):
    args, control = root
    profile = study.profile()
    assert [c["parent"] for c in profile["cases"]] == [None, None, "control", "control"]
    summaries = [validation.verify_case(control, "control", **args)]
    for case in study.CASES[1:]:
        params = dict(**JOB, attempt_id=str(uuid4()))
        files = synthetic(case, params, control)
        current = validation.verify_case(files, case, **params, control=control)
        summaries.append(current)
        if case == "mutant":
            view = validation.projection(files)
            assert view["registers"]["at_order"] == 1
            assert view["registers"]["observed"][0] == dict(register=0, value=0, last_order=None)
            assert view["registers"]["observed"][3]["value"] is None
            assert view["registers"]["reference"][2]["value"] == 0x8000fef0
            assert view["registers"]["observed"][2] == dict(register=2, value=0x8000fef1, last_order=1)
            assert view["disassembly"][1] == dict(pc=0x80000004, instruction=0xef010113, text="addi x2,x2,-272")
            assert view["elf"] == dict(entry=0x80000000, text_address=0x80000000, text_size=76)
            assert view["first_divergence"] == current["first_divergence"] == dict(
                order=1, cycle=14, field="rd_value", expected=0x8000fef0, observed=0x8000fef1,
                requirement_id="RISCV_ARCH_RETIREMENT")
            rows = validation.projection(files, order=8, radius=16)["retirements"]["rows"]
            assert len(rows) == 17 and rows[14]["observed"] is None
            assert rows[13]["observed"]["memory"]["value"] == 3
        else:
            assert current["parent_attempt_id"] == args["attempt_id"] and current["replay"] == "exact"
    assert all(s["accepted"] and s["provenance"] == "verified" for s in summaries)
    assert [s["retired_count"] for s in summaries] == [17, 14, 17, 17]
    assert [s["compared_count"] for s in summaries] == [17, 2, 17, 17]
    assert [s["cycles"] for s in summaries] == [68, 59, 68, 68]
    assert summaries[0]["identity"] == summaries[2]["identity"]
    assert summaries[0]["identity"]["environment_hash"] != summaries[3]["identity"]["environment_hash"]
    assert len({s["native_attempt_id"] for s in summaries}) == 4


@pytest.mark.parametrize("kwargs", [{"order": 17}, {"order": -1}, {"order": True}, {"radius": 17}, {"radius": False}])
def test_projection_bounds(root, kwargs):
    with pytest.raises(ValueError):
        validation.projection(root[1], **kwargs)


@pytest.mark.parametrize("mutation", [
    lambda r: r["events"][1].update(rvfi_order=0),
    lambda r: r["events"][1].update(cycle=11),
    lambda r: r["events"][0].update(cycle=4),
    lambda r: r["events"][9].update(rvfi_rd_wdata=1),
    lambda r: r["events"][7].update(rvfi_mem_wmask=3),
    lambda r: r["events"][7].update(rvfi_mem_rmask=15),
    lambda r: r["events"][8].update(rvfi_mem_addr=0x80000104),
    lambda r: r["events"][8].update(rvfi_trap=True),
    lambda r: r["events"][-1].update(rvfi_mem_wdata=2),
    lambda r: r["events"].append(r["events"][-1]),
    lambda r: r["events"].pop(4),
    lambda r: r.update(cycles=69),
])
def test_raw_dut_validation_even_with_rehashed_inventory(root, mutation):
    args, files = root
    rvfi = strict_json(files["dut/rvfi.json"])
    mutation(rvfi)
    files["dut/rvfi.json"] = encoded(rvfi)
    _reseal(files, "control", args, AttemptResult.model_validate_json(files["result.json"]))
    with pytest.raises(ValueError):
        validation.verify_case(files, "control", **args)


@pytest.mark.parametrize("name,change", [
    ("reference/commit.log", lambda b: b.replace(b"80010137", b"ffffffff", 1)),
    ("reference/commit.log", lambda b: b.replace(b"80000048", b"80000044", 1)),
    ("reference/commit.log", lambda b: b.replace(b"x2  ", b"x0 0x00000001 x2  ", 1)),
    ("reference/commit.log", lambda b: b + b"core 0: 3 0x80000048 (0x0000006f)\n"),
    ("dut/rvfi.json", lambda b: b.replace(b"{", b'{"cycles":68,', 1)),
    ("smoke.elf", lambda b: b[:-1] + b"x"),
    ("smoke.o", lambda b: b + b"x"),
    ("smoke.bin", lambda b: b[4:]),
    ("dut/results.xml", lambda b: b.replace(b"</testsuite>", b"<failure/></testsuite>")),
    ("disassembly.json", lambda b: b.replace(b"addi", b"subi")),
    ("objdump.txt", lambda b: b.replace(b"addi", b"subi")),
    ("checker-manifest.json", lambda b: b + b" "),
    ("environment.json", lambda b: b.replace(b"RV32I", b"RV64I")),
    ("tools.json", lambda b: b.replace(b"13.2.0", b"13.3.0")),
    ("sources/smoke.S", lambda b: b + b" "),
])
def test_changed_evidence(root, name, change):
    args, files = root
    files[name] = change(files[name])
    _reseal(files, "control", args, AttemptResult.model_validate_json(files["result.json"]))
    with pytest.raises(ValueError):
        validation.verify_case(files, "control", **args)


def test_qualification_timing_is_independent_of_architecture(root):
    args, files = root
    rvfi = strict_json(files["dut/rvfi.json"])
    rvfi["events"][1]["cycle"] = 15
    files["dut/rvfi.json"] = encoded(rvfi)
    pair = strict_json(files["retirement.json"])
    pair["observed"][1]["source_cycle"] = 15
    files["retirement.json"] = encoded(pair)
    _reseal(files, "control", args, AttemptResult.model_validate_json(files["result.json"]))
    summary = validation.verify_case(files, "control", **args)
    assert not summary["accepted"] and summary["verdict"] == "pass_within_scope"


def test_installed_tool_pin_and_previous_release(root, monkeypatch):
    args, files = root
    monkeypatch.setenv("VF_RISCV_RELEASE", JOB["release"])
    monkeypatch.delenv("VF_RISCV_TOOLS_SHA256", raising=False)
    with pytest.raises(ValueError, match="receipt pin"):
        validation.verify_case(files, "control", **args)
    monkeypatch.setenv("VF_RISCV_TOOLS_SHA256", "0" * 64)
    with pytest.raises(ValueError, match="installed qualification"):
        validation.verify_case(files, "control", **args)
    monkeypatch.setenv("VF_RISCV_TOOLS_SHA256", digest(files["tools.json"]))
    assert validation.verify_case(files, "control", **args)["accepted"]
    monkeypatch.setenv("VF_RISCV_RELEASE", "sha256:" + "1" * 64)
    monkeypatch.setenv("VF_RISCV_TOOLS_SHA256", "0" * 64)
    assert validation.verify_case(files, "control", **args)["accepted"]


def test_saved_exact_binding_and_no_compilation(root):
    parent, control = root
    case, args = "control-saved-replay", dict(**JOB, attempt_id=str(uuid4()))
    files = synthetic(case, args, control)
    with pytest.raises(ValueError):
        validation.verify_case(files, case, **args, control=None)
    for key, value in (("job_id", str(uuid4())), ("attempt_id", parent["attempt_id"]),
                       ("release", "sha256:" + "d" * 64), ("workspace_id", "1" * 32)):
        with pytest.raises(ValueError):
            validation.verify_case(files, case, **{**args, key: value}, control=control)
    other = synthetic("control", dict(**JOB, attempt_id=str(uuid4())))
    with pytest.raises(ValueError):
        validation.verify_case(files, case, **args, control=other)
    for name, raw in (("saved-origin.json", b"{}"), ("compiler/execution.log", b""),
                      ("saved-program.json", files["saved-program.json"].replace(b"null", b"{}")),
                      ("environment.json", files["environment.json"].replace(b'"compiler_command":[]',
                                                                             b'"compiler_command":["gcc"]'))):
        changed = {**files, name: raw}
        _reseal(changed, case, args, AttemptResult.model_validate_json(files["result.json"]), control)
        with pytest.raises(ValueError):
            validation.verify_case(changed, case, **args, control=control)


def test_failure_never_becomes_design_result(root):
    args, files = root
    failed = {k: v for k, v in files.items() if k.startswith("sources/") or k in (
        "experiment.json", "profile.json", "tools.json", "assembler/execution.log")}
    result = AttemptResult(attempt_id="attempt-" + uuid4().hex, experiment_id="rv32i-control-v1",
                           execution_status="completed", verdict="build_error")
    _reseal(failed, "control", args, result)
    summary = validation.verify_case(failed, "control", **args)
    assert not summary["accepted"] and summary["verdict"] == "build_error"
    assert summary["provenance"] == "incomplete" and summary["identity"] is None


def test_transport_bounds_and_exclusive_control_copy(root, tmp_path, monkeypatch):
    args, files = root
    transport._copy_control(files, tmp_path)
    captured = transport._capture(tmp_path)
    assert captured == {k: v for k, v in files.items() if k in study.NATIVE_FILES}
    assert "local-origin.json" not in captured and "saved-origin.json" not in captured
    with pytest.raises(FileExistsError):
        transport._copy_control(files, tmp_path)
    (tmp_path / "unreviewed").write_text("extra")
    with pytest.raises(ValueError):
        transport._capture(tmp_path)
    assert transport._decode(transport._encode(files)) == files
    for bad in ({"../outside": ""}, {"result.json": "%%"}, {"smoke.o": False}):
        with pytest.raises(ValueError):
            transport._decode(bad)
    event = threading.Event()
    event.set()
    monkeypatch.setenv("VF_RISCV_RELEASE", JOB["release"])
    with pytest.raises(InterruptedError):
        transport.simulate("control", **args, cancel_event=event)
    with pytest.raises(InterruptedError):
        transport.produce("control", **args, cancel_event=event, tools=TOOLS)


def test_frame_rejects_oversize_or_duplicate_keys(monkeypatch):
    class Peer:
        def __init__(self, raw):
            self.raw = raw

        def recv(self, n):
            block, self.raw = self.raw[:n], self.raw[n:]
            return block

    monkeypatch.setattr(transport.select, "select", lambda *args: ([True], [], []))
    for data in (struct.pack("!I", transport.FRAME_LIMIT + 1), struct.pack("!I", 13) + b'{"k":0,"k":1}'):
        with pytest.raises(ValueError):
            transport._receive(Peer(data), float("inf"))


def test_saved_producer_only_materializes_native_files(monkeypatch, tmp_path):
    monkeypatch.setattr(study, "OUTPUT", tmp_path / "output")
    monkeypatch.setattr(transport, "CACHE", tmp_path / "cache")
    control = synthetic("control", dict(**JOB, attempt_id=str(uuid4())))
    case, args = "control-saved-replay", dict(**JOB, attempt_id=str(uuid4()))
    replay = synthetic(case, args, control)
    calls = []

    def capture(plan, output, *, cancel_event, saved_program):
        calls.append(plan)
        assert transport._capture(saved_program) == {
            k: v for k, v in control.items() if k in study.NATIVE_FILES}
        transport._copy_control(replay, output)

    def forbidden(*a, **kw):
        pytest.fail("Saved wrapper attempted tool qualification or compiler inspection")

    monkeypatch.setattr(transport, "run_experiment", capture)
    monkeypatch.setattr(transport.subprocess, "check_output", forbidden)
    monkeypatch.setattr(transport, "qualification", forbidden)
    files = transport.produce(case, **args, tools=TOOLS, control=control, cancel_event=threading.Event())
    assert calls == [study.experiment(case)]
    assert not study.OUTPUT.exists() and not transport.CACHE.exists()
    assert validation.verify_case(files, case, **args, control=control)["replay"] == "exact"
