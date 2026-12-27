"""Fixed local RV32I study. No source paths or executable recipes are user inputs."""
from dataclasses import asdict
import os
from pathlib import Path
import re
from uuid import UUID

from veriforge.rtl.runner import digest, encoded, strict_json
from .contracts import RiscvExperiment
from .profile import PLATFORM, REFERENCE_REVISION, ROOT

CASES = ("control", "mutant", "control-replay", "control-saved-replay")
MODES = dict(zip(CASES, ("compiled", "compiled", "recompiled", "saved_program"), strict=True))
MAX_BYTES = 8 * 1024 * 1024  # four slots in the 32 MiB producer allowance
OUTPUT = Path("/tmp/veriforge-riscv-output")
SOFTFLOAT = "497c81c1f5016dc6ef5b3219ece2f3c261d4d8f1"
SUBMODULES = f" {SOFTFLOAT} berkeley-softfloat-3 ({SOFTFLOAT[:7]})\n"
SOURCES = {
    "control.json": "3508b5198f539aa0116bad0f4111df565967595a66b453f607b3cbc6e9bf2780",
    "link.ld": "3d5347079c47f1e914cacb58c95451dc6ea27f4f7de3b55fd230a7c6d27b601c",
    "mutant.json": "2c96dfaf722066a2ae8833de393e08d82842f0a37286bc9b8b8ff7b96e94d3b0",
    "picorv32_top.sv": "7cf8a728f22ed45aec2cca2c09f6927e1697736e35b0e36b833b97b894f42ed3",
    "smoke.S": "1ff4673cbaa387d94c60a2e6bcb403882a50e0321628fa6ebb17265e45f0642d",
    "upstream.json": "6f546c19290c53a1533ed67f7e13ba8d50cd83bf76173ccb241a782b1e18eb54",
    "upstream/picorv32.v": "0836050971b3c6cdd28ac3b1e5719a67fb645161912bef1e472e63995ceb0622",
    "upstream/SPIKE-LICENSE": "c65e436d18972c9c4bd192494fe4870bd2e158179474975b80a3559f27631632",
}
PROGRAM = {
    "smoke.o": "77b316af350edc3805d465db21d88d9678aa7fb9925e5dc41db346c94c3018f3",
    "smoke.elf": "d441470ea48605be9f29a95d503a4be492bcd8c5dcff0258b0ee571f33b22afc",
    "smoke.bin": "eb74f604790a38471fe7b65e2a2be2fc3e89f2aef0bf94f21fa5142213d1fcf3",
}
TOOLS = {
    "verilator": "Verilator 5.042 2025-11-02 rev v5.042",
    "riscv-gcc": "riscv64-unknown-elf-gcc (13.2.0-11ubuntu1+12) 13.2.0",
    "spike-revision": REFERENCE_REVISION,
    "cocotb": "2.0.1",
    "python": "3.12.3",
    "binutils": "2.42",
    "pydantic": "2.12.3",
    "softfloat": SOFTFLOAT,
    "g++": "13.3.0",
    "make": "4.3",
}
BINARIES = ("spike", "verilator", "g++", "make", "riscv64-unknown-elf-gcc",
            "riscv64-unknown-elf-objcopy", "riscv64-unknown-elf-objdump")
COMPILE_LOGS = frozenset(f"{phase}/execution.log" for phase in ("assembler", "compiler", "objcopy"))
COMMON = frozenset({
    "result.json", "experiment.json", "profile.json", "environment.json", "source-manifest.json",
    "checker-manifest.json", "comparison.json", "retirement.json", "job.json", *PROGRAM,
    "dut/rvfi.json", "dut/results.xml", "dut/built.marker", "dut/execution.log",
    "reference/commit.log", "reference/execution.log",
})
NATIVE_FILES = COMMON | COMPILE_LOGS | {"saved-program.json"}
STUDY_FILES = frozenset({"study-environment.json", "local-origin.json", "disassembly.json",
                        "objdump.txt", "tools.json", *("sources/" + name for name in SOURCES)})


def installed(path):
    data = path.read_bytes()
    # A development checkout can be CRLF. The Linux install must be LF on disk.
    return data.replace(b"\r\n", b"\n") if os.name == "nt" else data


def sources():
    files = {name: installed(ROOT / "targets/riscv" / name) for name in SOURCES}
    if {name: digest(data) for name, data in files.items()} != SOURCES:
        raise ValueError("Installed RV32I source differs from reviewed profile")
    return files


def modules():
    names = ("__init__.py", "contracts/__init__.py", "contracts/engineering.py", "contracts/native_tools.py",
             "rtl/__init__.py", "rtl/container.py", "rtl/oracle.py", "rtl/runner.py",
             "core/__init__.py", "core/riscv_transport.py",
             *("riscv/" + name + ".py" for name in (
                 "__init__", "study", "validation", "disassembly", "runner", "sim_job", "sim_test",
                 "profile", "contracts", "memory", "trace", "checker", "investigation")))
    return {name: digest(installed(ROOT / "src/veriforge" / name)) for name in names}


def experiment(case):
    if case not in CASES:
        raise ValueError("Unknown study case")
    name = "mutant.json" if case == "mutant" else "control.json"
    data = installed(ROOT / "targets/riscv" / name)
    if digest(data) != SOURCES[name]:
        raise ValueError("Changed study plan")
    return RiscvExperiment.model_validate(strict_json(data))


def profile():
    targets, components = sources(), modules()
    cases = []
    for case in CASES:
        plan = experiment(case)
        cases.append(dict(case=case, mode=MODES[case], experiment_id=plan.experiment_id,
                          fixture_id=plan.fixture_id, parent="control" if case in CASES[2:] else None))
    return dict(schema_version="riscv.study.v1", platform=asdict(PLATFORM), cases=cases,
                sources=dict(SOURCES), tools=[dict(name=k, version=v) for k, v in TOOLS.items()],
                program=targets["smoke.S"].decode(), decoder_sha256=components["riscv/disassembly.py"],
                validator_sha256=components["riscv/validation.py"])


def binding(case, workspace_id, job_id, attempt_id, release):
    if (case not in CASES or type(workspace_id) is not str or not re.fullmatch("[0-9a-f]{32}", workspace_id)
            or type(release) is not str or not re.fullmatch("sha256:[0-9a-f]{64}", release)
            or any(type(v) is not str or str(UUID(v, version=4)) != v for v in (job_id, attempt_id))
            or job_id == attempt_id):
        raise ValueError("Invalid study execution binding")
    return dict(workspace_id=workspace_id, job_id=job_id, attempt_id=attempt_id, release=release,
                case=case, mode=MODES[case], profile_sha256=digest(encoded(profile())))


def tool_receipt(binary_hashes, packages_hash):
    if (type(binary_hashes) is not dict or binary_hashes.keys() != set(BINARIES)
            or any(type(v) is not str or not re.fullmatch("[a-f0-9]{64}", v)
                   for v in (*binary_hashes.values(), packages_hash))):
        raise ValueError("Incomplete simulator tool qualification")
    return dict(schema_version="riscv.tools.v1", versions=dict(TOOLS), binary_hashes=binary_hashes,
                packages_sha256=packages_hash)


def installed_tools_sha256():
    value = os.environ.get("VF_RISCV_TOOLS_SHA256", "")
    if not re.fullmatch("[0-9a-f]{64}", value):
        raise ValueError("Missing installed RISC-V tool receipt pin")
    return value


def origin(context, result, files):
    return encoded(dict(schema_version="riscv.local-origin.v1", **context,
                        native_attempt_id=result.attempt_id, result_sha256=digest(files["result.json"]),
                        identity=result.identity.model_dump(mode="json"), program_hashes=PROGRAM))


def envelope(context, result, files, control):
    """Content-address the exact native version without modifying any native bytes."""
    parent = control if context["case"] in CASES[2:] else None
    return encoded(dict(
        schema_version="riscv.study-environment.v1", **context, native_attempt_id=result.attempt_id,
        native_environment_hash=result.identity.environment_hash if result.identity else None,
        modules=modules(), program_hashes={k: digest(files[k]) for k in PROGRAM if k in files},
        artifacts={k: digest(v) for k, v in files.items() if k != "study-environment.json"},
        control_origin_sha256=digest(parent["local-origin.json"]) if parent else None,
        control_version_sha256=digest(parent["study-environment.json"]) if parent else None,
    ))
