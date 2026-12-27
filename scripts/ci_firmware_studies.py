"""Curated seven-case Linux firmware acceptance, including an outer raw trace check."""
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ci_riscv_studies import FIXED as SHARED, check, digest, run_studies, stage_inputs

CASES = ("control", "bad", "bad-recompile", "candidate", "bad-replay", "candidate-recompile", "candidate-replay")
PROGRAM = ("start.o", "independent_probe.o", "main.o", "firmware.elf", "firmware.bin",
           "firmware.map", "disassembly.txt", "elf_headers.txt")
FIXED = (
    "infra/firmware/Dockerfile.studies", "infra/app/Dockerfile.firmware",
    "scripts/check_firmware_linux.py", "scripts/ci_firmware_acceptance.py",
    "src/veriforge/core/firmware_transport.py",
    *(name for name in SHARED if name.startswith("src/") and not name.endswith("riscv_transport.py")),
    *("src/veriforge/firmware/" + name + ".py" for name in (
        "__init__", "contracts", "executable", "extract", "harness", "monitor", "sim_job",
        "sim_test", "study", "validation", "workflow", "investigation")),
    "targets/riscv/picorv32_top.sv", "targets/riscv/upstream/picorv32.v",
    *("targets/firmware/executable/" + name for name in (
        "control/registers.h", "candidate/registers.h", "offset_bug/registers.h", "main.c", "link.ld",
        "firmware_top.sv", "independent_probe.S", "register-contract.json", "native_registers.sv", "start.S")),
)


def stage(dest):
    return stage_inputs(dest, FIXED, "infra/firmware/Dockerfile.studies", "firmware")


def members(case):
    phases = ("simulator",) if case.endswith("-replay") else (
        "assemble_start", "assemble_probe", "compile_main", "compiler", "binary",
        "disassembly", "elf_headers", "simulator")
    return {
        *PROGRAM, "start.S", "independent_probe.S", "main.c", "link.ld", "native_registers.sv",
        "firmware_top.sv", "picorv32.v", "picorv32_top.sv", "registers.h", "original-bad-registers.h",
        "register-contract.json", "address-check.json", "preparation.json", "execution.json",
        "observation.json", "cycles.json", "simulation-job.json", "execution-identities.json",
        "results.xml", "tools.json", "study-environment.json", "local-origin.json", "check.json",
        *("logs/" + name + ".stderr.log" for name in phases),
        *("logs/" + name + ".stdout.log" for name in phases if name not in ("disassembly", "elf_headers")),
    } | ({"candidate.diff"} if case.startswith("candidate") else set())


def check_output(out, image):
    paths = sorted(out.rglob("*"))
    check(all(not p.is_symlink() and (p.is_dir() or p.is_file() and p.stat().st_nlink == 1
              and p.stat().st_size <= 4*1024**2) for p in paths), "Nonregular or oversized output")
    check(sum(p.stat().st_size for p in paths if p.is_file()) < 32*1024**2-65536, "Evidence limit")
    expected = {out / name / leaf for name in CASES for leaf in members(name)} | {out / "study.json"}
    dirs = {p for f in expected for p in f.parents if p != out and out in p.parents}
    check(set(paths) == expected | dirs, "Firmware evidence membership")
    summary = json.loads((out / "study.json").read_bytes())
    rows = summary["cases"]
    check(image == summary["image"] and tuple(r["case"] for r in rows) == CASES, "Firmware cases")
    jobs = [r["job_id"] for r in rows]
    check(len(set(jobs)) == 2 and jobs == [jobs[0]]*2 + [jobs[2]]*5 and
          len({r["attempt_id"] for r in rows}) == 7, "Distinct jobs and attempts")
    for index, row in enumerate(rows):
        name = CASES[index]
        root = out / name
        bad = name.startswith("bad")
        parent = (None, None, 1, 1, 1, 3, 3)[index]
        replay = index in (2, 4, 5, 6)
        check(row["accepted"] is True and row["execution_status"] == "completed"
              and row["provenance"] == "verified" and row["parent_attempt_id"] ==
              (None if parent is None else rows[parent]["attempt_id"])
              and row["verdict"] == ("design_mismatch" if bad else "pass_within_scope")
              and row["replay"] == ("exact" if replay else "not_applicable"), "Wrong firmware outcome")
        env = json.loads((root / "study-environment.json").read_bytes())
        check(env["release"] == image and env["workspace_id"] == summary["workspace_id"]
              and env["case"] == name and env["attempt_id"] == row["attempt_id"] and env["job_id"] == jobs[index]
              and env["artifacts"] == {n: digest(root / n) for n in members(name) - {"study-environment.json"}},
              "Firmware environment binding")
        check(row["study_environment_hash"] == digest(root / "study-environment.json")
              and row["program_hashes"] == {n: digest(root / n) for n in PROGRAM},
              "Summary differs from archived firmware bytes")
        if name == "candidate":
            check(all((root / n).read_bytes() == (out / "control" / n).read_bytes()
                      for n in (*PROGRAM, "observation.json", "cycles.json")), "Control and correction differ")
        trace = root / "observation.json"
        raw = json.loads(trace.read_bytes())
        check(digest(trace) == row["observation_sha256"] == (
            "24506c0abf61b50ea509e0782e5020cebf0d0f590c56c0f366bc8d6e250bd6da" if bad else
            "5774182fc3f9833af6c4ebe197e0494a8c31982c960b75087c455a0286d94e13"), "Raw trace mismatch")
        check(raw["cycles"] == (166 if bad else 218) and raw["transfers"][31 if bad else 29] == dict(
            sequence=31 if bad else 29, cycle=95 if bad else 90, address=0x40000008 if bad else 0x40000004, instruction=False,
            write_strobes=15, write_data=0x55667788, read_data=0), "STATUS transfer")
        if replay:
            check(all((root / n).read_bytes() == (out / CASES[parent] / n).read_bytes()
                      for n in (*PROGRAM, "observation.json", "cycles.json", "check.json")), "Inexact replay")


if __name__ == "__main__":
    run_studies("firmware", stage, check_output)
