"""Reviewed, immutable RV32I firmware experiments. No input paths or commands."""
import difflib
import importlib.util
import os
from pathlib import Path
import re
from uuid import UUID

from veriforge.rtl.runner import digest, encoded
from .contracts import PlatformProfile, RegisterContract
from .executable import FLAGS, ROOT, FIXTURES, FirmwarePreparation

CASES = ("control", "bad", "bad-recompile", "candidate", "bad-replay",
         "candidate-recompile", "candidate-replay")
MODES = {name: "saved_program" if name.endswith("-replay") else
         "recompiled" if name.endswith("-recompile") else "compiled" for name in CASES}
PARENTS = dict(zip(CASES, (None, None, "bad", "bad", "bad", "candidate", "candidate"), strict=True))
MAX_BYTES = 6 * 1024**2
MAX_FILE_BYTES = 4 * 1024**2
OUTPUT = Path("/tmp/firmware-snapshot")
CONTROLLER = "scripts/ci_firmware_acceptance.py"
# Reviewed historical bytes, independent of the installed tree. The extra
# validator and cycle monitor are separately identified in each new release.
PINS = {
    "scripts/ci_firmware_acceptance.py": "6964522568b5e8de0bc109070e295066e25cdace42fc73bf945b65bef1104949",
    "src/veriforge/firmware/__init__.py": "656814c0c271faea9b1a85444523e7e2271678d1d69229e9f00bced24d9c4ba6",
    "src/veriforge/firmware/contracts.py": "2cc4d764b052714f8f8e698ca9750fd770f682a16cba8f00039d740fa245c489",
    "src/veriforge/firmware/executable.py": "3fe11f3767922297d5331b6a2a5be5e9a7bcd366f7b5188e46ee1181de0771ef",
    "src/veriforge/firmware/extract.py": "de06195d12a964a647becd19ed20a20b33c253d2d864fec06b3730047517e4b7",
    "src/veriforge/firmware/harness.py": "f9aaa9dce71af57ec6eb5bc4e93ec726e42d8ae27a028dee74ff3618359a4d78",
    "src/veriforge/firmware/sim_job.py": "bd484c8dde000b9f8445d916ac869f38d4e4966887994c9ad6c917c640d3f45d",
    "src/veriforge/firmware/sim_test.py": "1ea2e9087182cd2ca8c8218fa5303c5536e75d7efb55052455cd988433f6259c",
    "src/veriforge/firmware/workflow.py": "652beee5a6b043818cc262c1723c1e9596367f82b794213e76bd94a77827d380",
    "src/veriforge/riscv/__init__.py": "a308e9eef7c2b2b3fb9922a252ee9421df8dd5ec0e7fd11a0972637ec19ef87d",
    "src/veriforge/riscv/checker.py": "965a26a201ff8e881bd8ca0264463b3586bb68ad8b38553f6a56b136cd14a6bf",
    "src/veriforge/riscv/contracts.py": "a4cb03b72d3ac97cb5706079c769fc436f46bc43bba93b171351100bdf8ab3ef",
    "src/veriforge/riscv/memory.py": "5aabc7af95c3f6be622059f8c475bbd0f463466f729267ca699c93f8ed53d182",
    "src/veriforge/riscv/profile.py": "f2944d49eaf356bdc3078dd35cc9dc201f025159bcac3274a8bc6f12f5294680",
    "src/veriforge/riscv/trace.py": "7e95e537af546014f3c8a524b2d410639b5bace411d46703871151e1a6af5f71",
}
SOURCES = {
    "candidate/registers.h": "552749250f2edae188589e9c62d7ef6bcc203bbb310ac68756b327a38573a755",
    "control/registers.h": "552749250f2edae188589e9c62d7ef6bcc203bbb310ac68756b327a38573a755",
    "firmware_top.sv": "a0b1177f02f505eb23d08fdb2700b76682605ad3532f6143ac3c4cee7b127326",
    "independent_probe.S": "7a906f59907135fbc129c47e83137779e85b647de5566596bed2063ad8ade5a6",
    "link.ld": "cbfe225815b286b615f7439db2899665eb0b10f6a3ef5364dad37a075f87ae36",
    "main.c": "798ee2735f1e9099a3f854be9b38d97a1706b606f1a39cb7c541568d8c300a00",
    "native_registers.sv": "06d9c04c8beff2863e98a09428edbaa7a763b875ea946011a4f0972996b198eb",
    "offset_bug/registers.h": "89891862308d9069b94647c8bdc2a6605afbf6973c4e3383b727bad5de6788b8",
    "register-contract.json": "ef88127351533f39e46fb924a58443b486ba03f07f6f605fe83bc7e1fbce5759",
    "start.S": "b80dfbf24304a6f4a34e13d73cb34f13c7d89ee55b7220a909d846c0bbb374ea",
    "picorv32_top.sv": "7cf8a728f22ed45aec2cca2c09f6927e1697736e35b0e36b833b97b894f42ed3",
    "picorv32.v": "0836050971b3c6cdd28ac3b1e5719a67fb645161912bef1e472e63995ceb0622",
}
DIFF = "32e638c4879824d757900a95439f126cdc517bca3a71abbabc80568cec7cb070"
CHECKER = "e492402996430dd2a88478a040b98c7c976c4c42a8049b417055d57cfe6468c4"
CONTRACT = "440bd77896cb3ad3bc1450116759a5bb2aa5db3079e3fef3e52ef44aa71573e3"
PREPARATIONS = {
    "control": "b03e453a152738d342897f4f6314545d97af70212f2e6d086fbd9d73f6298bae",
    "bad": "ba027c55f10a4a555fc01745748a853d3f367a63ccbdf6529bf7578c47f6e515",
    "candidate": "7e96f7237fe937f6fc9ca6d4228ee3e4715b65ff00e7725c712f6358113690c9",
}
PROGRAM_HASHES = {
    "control": {
        "disassembly.txt": "6e8fad34af3cc55768b725ef6e249465c4380f8bd3fd8832d0d7f88dd710eab3",
        "elf_headers.txt": "4d3896c36799de84aad866fb22149da058a6688cd07dfb86b4dba3b65426ed7c",
        "firmware.bin": "46eb7d20bf166bae4acd64938989d09cb5ec33ffab92e1ba2e2b91c7bb259666",
        "firmware.elf": "199eb65c18cd2798b197bc34289a4208c5da3be99a6cd988d24af328251ea9d5",
        "firmware.map": "0759f1255dfe4dc10b8f7ae9dc5e0fa9ca57566e4101978cab11d440f66d7a0c",
        "independent_probe.o": "2693729a459e5311b8811dac5931da4ac9a3396f70829c26193f62ab497c1e6b",
        "main.o": "991555eb5c137a336e9bb0cd5352d8b60c781a93f0ee66805df2109fed957916",
        "start.o": "d7b340c5e016cffc0821823bcaf156f1b582e9703708a5263193e9568c159876",
    },
    "bad": {
        "disassembly.txt": "f266a0bf22d88bdb3bdbbff17af51ab283d8903a0fc0b6072fa053b725b098f1",
        "elf_headers.txt": "5e219fcefae4a0c6eeace0936f09056cc1613492513fd3f3164e57f48351eaa1",
        "firmware.bin": "26108391b15f93e12691da1c6116bb81ae0ebd6e96d9d1064fc67722a50c1da4",
        "firmware.elf": "9e969a9e5480e20135930f30b2fac8dbd348907c1282a33e71f51ffb7f19bbf0",
        "firmware.map": "81688d9d5073d45a18ee61908ae2a7f80cf0ab21023e8cc09c6f091d4d8fc0e1",
        "independent_probe.o": "2693729a459e5311b8811dac5931da4ac9a3396f70829c26193f62ab497c1e6b",
        "main.o": "3055269b7d9763310d8e268472a8f6da9e37e9ab1829d5683dbb429e6c1b63ce",
        "start.o": "d7b340c5e016cffc0821823bcaf156f1b582e9703708a5263193e9568c159876",
    },
}
OBSERVATIONS = {
    "control": "5774182fc3f9833af6c4ebe197e0494a8c31982c960b75087c455a0286d94e13",
    "bad": "24506c0abf61b50ea509e0782e5020cebf0d0f590c56c0f366bc8d6e250bd6da",
}
LOCAL = "/opt/app-venv/bin/python"
HOSTED = "/opt/venv/bin/python"
TOOLS = {
    "verilator": "Verilator 5.042 2025-11-02 rev v5.042",
    "riscv-gcc": "riscv64-unknown-elf-gcc (13.2.0-11ubuntu1+12) 13.2.0",
    "cocotb": "2.0.1", "python": "3.12.3", "binutils": "2.42", "g++": "13.3.0", "make": "4.3",
}
BINARIES = ("verilator", "g++", "make", "riscv64-unknown-elf-gcc", "riscv64-unknown-elf-objcopy",
            "riscv64-unknown-elf-objdump", "riscv64-unknown-elf-readelf", "riscv64-unknown-elf-as",
            "riscv64-unknown-elf-ld")


def installed(path):
    data = path.read_bytes()
    # Only the development checkout may use CRLF. Never normalize evidence.
    return data.replace(b"\r\n", b"\n") if os.name == "nt" else data


def _controller():
    path = ROOT / CONTROLLER
    if digest(installed(path)) != PINS[CONTROLLER]:
        raise ValueError("Unexpected installed firmware controller")
    spec = importlib.util.spec_from_file_location("ci_firmware_acceptance", path)
    native = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(native)
    return native


controller = _controller()
PROGRAM = controller.PROGRAM
NATIVE_FILES = frozenset((*controller.CASE_FILES, *controller.LOG_FILES, "cycles.json"))
STUDY_FILES = frozenset(("tools.json", "study-environment.json", "local-origin.json", "check.json"))


def sources():
    root = ROOT / "targets"
    paths = {"picorv32.v": root / "riscv/upstream/picorv32.v",
             "picorv32_top.sv": root / "riscv/picorv32_top.sv"}
    files = {k: installed(paths.get(k, root / "firmware/executable" / k)) for k in SOURCES}
    if {k: digest(v) for k, v in files.items()} != SOURCES:
        raise ValueError("Firmware source differs from reviewed fixture")
    return files


def modules():
    names = ("__init__.py", "contracts/__init__.py", "contracts/engineering.py", "contracts/native_tools.py",
             "rtl/__init__.py", "rtl/container.py", "rtl/oracle.py", "rtl/runner.py",
             "core/__init__.py", "core/firmware_transport.py", "firmware/study.py",
             "firmware/validation.py", "firmware/monitor.py")
    paths = (*PINS, *("src/veriforge/" + name for name in names))
    result = {name: digest(installed(ROOT / name)) for name in paths}
    if any(result[name] != value for name, value in PINS.items()):
        raise ValueError("Pinned firmware controller, checker or shared module changed")
    return result


def label(case):
    if case not in CASES:
        raise ValueError("Unknown firmware case")
    return case.removesuffix("-recompile")


def plan(case):
    return FirmwarePreparation(fixture_id=controller.FIXTURES[label(case)])


def header(case):
    return FIXTURES[plan(case).fixture_id] + "/registers.h"


def profile():
    components = modules()
    targets = sources()
    texts = {k: v.decode() for k, v in targets.items() if k != "picorv32.v"}
    texts["harness.py"] = installed(ROOT / "src/veriforge/firmware/harness.py").decode()
    diff = "".join(difflib.unified_diff(
        texts[header("bad")].splitlines(True), texts[header("candidate")].splitlines(True),
        fromfile=header("bad"), tofile=header("candidate")))
    checker = digest(encoded({k: v for k, v in PINS.items() if k == CONTROLLER or "/firmware/" in k}))
    if digest(diff.encode()) != DIFF or checker != CHECKER:
        raise ValueError("Unreviewed candidate or checker")
    recipe = plan("control")
    return dict(schema_version="firmware.study.v1", platform=PlatformProfile().model_dump(mode="json"),
                registers=RegisterContract.model_validate_json(targets["register-contract.json"]).model_dump(
                    mode="json")["registers"],
                cases=[dict(case=c, mode=MODES[c], parent=PARENTS[c], fixture_id=plan(c).fixture_id,
                            header=header(c)) for c in CASES],
                texts=texts, sources={**SOURCES, "harness.py": digest(texts["harness.py"].encode())},
                candidate_diff=diff, candidate_diff_sha256=DIFF, checker_sha256=checker,
                validator_sha256=components["src/veriforge/firmware/validation.py"],
                monitor_sha256=components["src/veriforge/firmware/monitor.py"],
                contract_sha256=SOURCES["register-contract.json"],
                tools=[dict(name=k, version=v) for k, v in {**TOOLS, "pydantic": "2.14.1 local / 2.12.3 hosted"}.items()],
                flags=list(FLAGS), max_cycles=recipe.max_cycles, max_retired=recipe.max_retired,
                wall_time_seconds=int(recipe.wall_time_seconds))


def binding(case, workspace_id, job_id, attempt_id, release):
    if (case not in CASES or type(workspace_id) is not str or not re.fullmatch("[0-9a-f]{32}", workspace_id)
            or type(release) is not str or not re.fullmatch("sha256:[0-9a-f]{64}", release)
            or any(type(v) is not str or str(UUID(v, version=4)) != v for v in (job_id, attempt_id))
            or job_id == attempt_id):
        raise ValueError("Invalid firmware execution binding")
    return dict(workspace_id=workspace_id, job_id=job_id, attempt_id=attempt_id, release=release,
                case=case, mode=MODES[case], profile_sha256=digest(encoded(profile())))


def versions(interpreter):
    if interpreter not in (LOCAL, HOSTED):
        raise ValueError("Unqualified firmware interpreter")
    return dict(TOOLS, interpreter=interpreter, pydantic="2.14.1" if interpreter == LOCAL else "2.12.3")


def tool_receipt(interpreter, binary_hashes, packages_hash):
    if (type(binary_hashes) is not dict
            or binary_hashes.keys() != set(BINARIES) | {"python", "libpython", "verilator_bin", "cc1"}
            or any(type(v) is not str or not re.fullmatch("[a-f0-9]{64}", v)
                   for v in (*binary_hashes.values(), packages_hash))):
        raise ValueError("Incomplete firmware simulator tool qualification")
    return dict(schema_version="firmware.tools.v1", versions=versions(interpreter),
                binary_hashes=binary_hashes, packages_sha256=packages_hash)


def installed_tools_sha256():
    value = os.environ.get("VF_FIRMWARE_TOOLS_SHA256", "")
    if not re.fullmatch("[0-9a-f]{64}", value):
        raise ValueError("Missing installed firmware tool pin")
    return value


def origin(context, files, parent):
    return encoded(dict(schema_version="firmware.local-origin.v1", **context,
                        execution_sha256=digest(files["execution.json"]),
                        parent_origin_sha256=digest(parent["local-origin.json"]) if parent else None,
                        parent_version_sha256=digest(parent["study-environment.json"]) if parent else None))


def envelope(context, files):
    return encoded(dict(schema_version="firmware.study-environment.v1", **context,
                        modules=modules(), artifacts={k: digest(v) for k, v in files.items()
                                                      if k != "study-environment.json"}))
