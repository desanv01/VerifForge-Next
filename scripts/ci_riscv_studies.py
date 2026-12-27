"""Run the installed adapter inside a bounded public GitHub runner."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
BUILDKIT = "moby/buildkit:buildx-stable-1@sha256:cec9f139f45e93c5c69c60f8b07cfad9f43f4ef6b6a6cd917527fea5ff2e3dea"
CASES = ("control", "mutant", "control-replay", "control-saved-replay")
FIXED = (
    "infra/riscv/Dockerfile", "infra/app/Dockerfile.riscv", "scripts/check_riscv_linux.py",
    "src/veriforge/__init__.py", "src/veriforge/core/__init__.py", "src/veriforge/core/riscv_transport.py",
    *("src/veriforge/contracts/" + n + ".py" for n in ("__init__", "engineering", "native_tools")),
    *("src/veriforge/rtl/" + n + ".py" for n in ("__init__", "oracle", "container", "runner")),
    *("src/veriforge/riscv/" + n + ".py" for n in (
        "__init__", "__main__", "checker", "contracts", "disassembly", "investigation", "memory",
        "profile", "runner", "sim_job", "sim_test", "study", "trace", "validation")),
    *("targets/riscv/" + n for n in ("smoke.S", "link.ld", "picorv32_top.sv", "control.json",
      "mutant.json", "upstream.json", "upstream/SPIKE-LICENSE", "upstream/picorv32.v")),
)


def check(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def host():
    kib = int(next(line.split()[1] for line in Path("/proc/meminfo").read_text().splitlines()
                   if line.startswith("MemAvailable:")))
    return dict(memory=kib // 1024, cpus=os.cpu_count(), disk=shutil.disk_usage(ROOT).free // 1048576)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def stage(dest):
    return stage_inputs(dest, FIXED, "infra/riscv/Dockerfile", "riscv")


def stage_inputs(dest, inputs, base, family):
    pins = {}
    for name in inputs:
        source = ROOT / name
        check(source.is_file() and source.resolve() == source, "Invalid build input")
        target = dest / name
        target.parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(source, target)
        pins[name] = digest(target)
    check(pins["targets/riscv/upstream/picorv32.v"] ==
          "0836050971b3c6cdd28ac3b1e5719a67fb645161912bef1e472e63995ceb0622", "PicoRV32 pin")
    # Use the same installation instructions after the hosted public toolchain layers.
    recipe = (dest / base).read_text()
    app = (dest / f"infra/app/Dockerfile.{family}").read_text()
    marker = "ARG BASE\nFROM ${BASE}\n"
    check(app.count(marker) == 1, "Review the simulator stage")
    (dest / "Dockerfile").write_text(recipe.rstrip() + "\nUSER root\n" + app.split(marker)[1] +
                                     f"\nCOPY scripts/check_{family}_linux.py /app/check.py\n")
    pins["Dockerfile"] = digest(dest / "Dockerfile")
    return pins


COMMON = {
    "result.json", "experiment.json", "profile.json", "environment.json", "source-manifest.json",
    "checker-manifest.json", "comparison.json", "retirement.json", "job.json", "smoke.o", "smoke.elf",
    "smoke.bin", "dut/rvfi.json", "dut/results.xml", "dut/built.marker", "dut/execution.log",
    "reference/commit.log", "reference/execution.log",
}
COMPILE_LOGS = {f"{p}/execution.log" for p in ("assembler", "compiler", "objcopy")}
EXTRA = {"study-environment.json", "disassembly.json", "tools.json",
         *("sources/" + n.removeprefix("targets/riscv/") for n in FIXED if n.startswith("targets/riscv/"))}


def members(name):
    owner = {"local-origin.json", "objdump.txt"} if name == "control" else set()
    return COMMON | EXTRA | owner | ({"saved-program.json"} if name == "control-saved-replay" else COMPILE_LOGS)


def check_output(out, image):
    paths = sorted(out.rglob("*"))
    check(all(not p.is_symlink() and (p.is_dir() or p.is_file() and p.stat().st_nlink == 1)
              for p in paths), "Nonregular output")
    check(sum(p.stat().st_size for p in paths if p.is_file()) < 32*1024**2-65536, "Evidence limit")
    expected = {out / name / leaf for name in CASES for leaf in members(name)} | {out / "study.json"}
    directories = {p for f in expected for p in f.parents if p != out and out in p.parents}
    check({p for p in paths if p.is_file()} == expected and {p for p in paths if p.is_dir()} == directories,
          "Unexpected evidence membership")
    proof = json.loads((out / "study.json").read_bytes())
    check(set(proof["cases"]) == set(CASES) and proof["release"] == image, "Case or release")
    for name in CASES:
        case = proof["cases"][name]
        check(case["accepted"] is True and case["case"] == name, "Rejected case")
        mutant = name == "mutant"
        check(case["verdict"] == ("design_mismatch" if mutant else "pass_within_scope"), "Verdict")
        rvfi = json.loads((out / name / "dut/rvfi.json").read_bytes())
        check((len(rvfi["events"]), rvfi["cycles"]) == ((14, 59) if mutant else (17, 68)), "Retirements")
        row = rvfi["events"][1]
        check((row["rvfi_order"], row["cycle"], row["rvfi_pc_rdata"], row["rvfi_rd_wdata"]) ==
              (1, 14, 0x80000004, 0x8000fef0 + int(mutant)), "First architectural conflict")
    for name in CASES[1:]:
        equal = ("smoke.o", "smoke.elf", "smoke.bin", "reference/commit.log", "disassembly.json")
        if name != "mutant":
            equal += ("dut/rvfi.json", "retirement.json", "comparison.json")
        for leaf in equal:
            check(digest(out / name / leaf) == digest(out / "control" / leaf), "Replay bytes")


def main():
    run_studies("riscv", stage, check_output)


def run_studies(family, stage, check_output):
    """Shared bounded builder, execution and cleanup for the two fixed Linux profiles."""
    gate, window, count = {
        "riscv": ("successor-four-case-v1", 480, "four"),
        "firmware": ("successor-seven-case-v1", 1440, "seven"),
    }[family]
    prefix = "VF_" + family.upper()
    check(sys.platform == "linux" and os.environ.get("GITHUB_ACTIONS") == "true"
          and os.environ.get("GITHUB_REPOSITORY") == "desanv01/VerifForge-Next"
          and os.environ.get("GITHUB_EVENT_NAME") in {"workflow_dispatch", "pull_request", "push"}
          and os.environ.get(prefix + "_GATE") == gate and os.getuid() != 0,
          "Only the fixed hosted successor workflow can start this check")
    sha = os.environ["GITHUB_SHA"]
    check(subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip() == sha,
          "Wrong checkout")
    started = time.monotonic()
    capacity = host()
    print("Public runner capacity", capacity, flush=True)
    check(capacity["memory"] >= 10240 and capacity["disk"] >= 10240 and capacity["cpus"] >= 4,
          "Insufficient public runner capacity")
    name = f"vf-{family}-" + os.environ["GITHUB_RUN_ID"] + "-" + os.environ["GITHUB_RUN_ATTEMPT"]
    check(re.fullmatch(f"vf-{family}-[0-9]+-[0-9]+", name), "Invalid run identity")
    out = ROOT / "ci-artifacts" / family
    out.mkdir(parents=True)
    env = {key: os.environ[key] for key in ("PATH", "HOME", "LANG", "TMPDIR") if key in os.environ}

    def docker(*args, limit=30):
        return subprocess.check_output(["docker", *args], text=True, timeout=limit, env=env).strip()

    def run(args, end):
        with subprocess.Popen(["docker", *args], env=env, start_new_session=True) as proc:
            try:
                while proc.poll() is None:
                    now = host()
                    check(time.monotonic() < end and now["memory"] >= 1024 and now["disk"] >= 2048,
                          "Resource limit")
                    time.sleep(1)
                check(proc.returncode == 0 and time.monotonic() < end, "Docker operation failed")
            finally:
                if proc.poll() is None:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait(timeout=5)

    def cancelled(*_):
        raise InterruptedError("CI cancelled")

    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, cancelled)
    with tempfile.TemporaryDirectory(dir=os.environ["RUNNER_TEMP"]) as temp:
        pins = stage(Path(temp))
        check(not docker("ps", "-aq", "--filter", "name=^/"+name+"$"), "Occupied run name")
        check(name not in docker("buildx", "ls", "--format", "{{.Name}}").splitlines(), "Occupied builder")
        try:
            docker("buildx", "create", "--name", name, "--driver", "docker-container", "--platform", "linux/amd64",
                   "--driver-opt", f"image={BUILDKIT},memory=8g,memory-swap=8g,cpu-period=100000,cpu-quota=400000,restart-policy=no")
            run(["buildx", "build", "--builder", name, "--load", "--platform", "linux/amd64",
                 "--provenance=false", "--progress", "plain", "--tag", name, temp], started+2100)
            limits = json.loads(docker("inspect", "buildx_buildkit_"+name+"0", "--format", "{{json .HostConfig}}"))
            check(all(limits[k] == v for k,v in dict(Memory=8*1024**3, MemorySwap=8*1024**3,
                                                      CpuPeriod=100000, CpuQuota=400000).items()), "Builder limits")
            image = docker("image", "inspect", name, "--format", "{{.Id}}")
            check(re.fullmatch("sha256:[a-f0-9]{64}", image), "Image identity")
        finally:
            if name in docker("buildx", "ls", "--format", "{{.Name}}").splitlines():
                docker("buildx", "rm", name, limit=50)
            check(name not in docker("buildx", "ls", "--format", "{{.Name}}").splitlines(), "Builder still present")
        end = min(time.monotonic()+window, started+2100+window)
        try:
            run(["run", "--rm", "--pull", "never", "--network", "none", "--read-only", "--name", name,
                 "--user", f"{os.getuid()}:{os.getgid()}", "--cpus", "2", "--memory", "2g", "--pids-limit", "128",
                 "--tmpfs", "/tmp:rw,exec,nosuid,nodev,size=128m", "--cap-drop", "ALL", "--security-opt",
                 "no-new-privileges", "--mount", f"type=bind,src={out},dst=/output", "-e", prefix + "_CI=installed",
                 "-e", prefix + "_RELEASE="+image, image, "python", "-B", "/app/check.py"], end)
        finally:
            if docker("ps", "-aq", "--filter", "name=^/"+name+"$"):
                docker("rm", "-f", name)
            check(not docker("ps", "-aq", "--filter", "name=^/"+name+"$"), "Container still running")
        check_output(out, image)
        meta = dict(sha=sha, image=image, run=name, source=pins, capacity=capacity,
                    wall_seconds=time.monotonic()-started)
        (out / "host.json").write_text(json.dumps(meta, sort_keys=True))
        hashes = {p.relative_to(out).as_posix():digest(p) for p in out.rglob("*") if p.is_file()}
        (out / "receipt-sha256.json").write_text(json.dumps(hashes, sort_keys=True))
        print(f"Verified {count} cases", sha, len(hashes)+1, digest(out / "receipt-sha256.json"))


if __name__ == "__main__":
    main()
