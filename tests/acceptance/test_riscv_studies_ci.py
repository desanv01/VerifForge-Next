"""Offline checks of the hosted controller. Never invoke Git, Docker or a child process."""
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import ci_riscv_studies as ci
from veriforge.riscv import study


SHA = "a" * 40
IMAGE = "sha256:" + "b" * 64
NAME = "vf-riscv-123-2"
CASES = ("control", "mutant", "control-replay", "control-saved-replay")


@pytest.fixture
def runner(tmp_path, monkeypatch):
    """Replace module bindings, including Unix-only APIs, without changing pytest's process."""
    env = dict(GITHUB_ACTIONS="true", GITHUB_REPOSITORY="desanv01/VerifForge-Next",
               GITHUB_EVENT_NAME="pull_request", VF_RISCV_GATE="successor-four-case-v1",
               GITHUB_SHA=SHA, GITHUB_RUN_ID="123", GITHUB_RUN_ATTEMPT="2", RUNNER_TEMP=str(tmp_path),
               PATH="/test-only", PRIVATE_SENTINEL="never pass to Docker")
    state = SimpleNamespace(env=env, uid=1001, commands=[], started=[], reaped=[], signals={}, now=0,
                            capacity=dict(memory=10240, disk=10240, cpus=4), image=IMAGE,
                            limits=dict(Memory=8*1024**3, MemorySwap=8*1024**3, CpuPeriod=100000, CpuQuota=400000),
                            builder=False, lost_ack=False, builder_stuck=False, occupied=False, stuck=False,
                            during=None, emit=None, out=tmp_path / "ci-artifacts/riscv")

    def command(argv, **kwargs):
        if argv == ["git", "rev-parse", "HEAD"]:
            assert kwargs["cwd"] == tmp_path
            return SHA + "\n"
        assert argv[0] == "docker" and kwargs["env"] == {"PATH": "/test-only"}
        assert 0 < kwargs["timeout"] <= 60
        args = tuple(argv[1:])
        state.commands.append(args)
        if args[0] == "ps":
            assert args[-1] == f"name=^/{NAME}$"
            return "container-id" if state.occupied else ""
        if args == ("buildx", "ls", "--format", "{{.Name}}"):
            return NAME + "-other\n" + (NAME if state.builder else "")
        if args[:2] == ("buildx", "create"):
            assert args[args.index("--name") + 1] == NAME
            state.builder = True
            if state.lost_ack:
                raise TimeoutError("synthetic lost acknowledgement")
            return NAME
        if args == ("buildx", "rm", NAME):
            state.builder = state.builder_stuck
            return ""
        if args[:2] == ("inspect", f"buildx_buildkit_{NAME}0"):
            return json.dumps(state.limits)
        if args[:3] == ("image", "inspect", NAME):
            return state.image
        if args == ("rm", "-f", NAME):
            state.occupied = state.stuck
            return ""
        pytest.fail(f"Unexpected command {args!r}")

    @contextmanager
    def child(argv, *, env, start_new_session):
        assert argv[0] == "docker" and start_new_session and env == {"PATH": "/test-only"}
        phase = argv[1]
        state.started.append(phase)
        if phase == "buildx":
            assert argv[2] == "build" and argv[argv.index("--builder") + 1] == NAME
        else:
            assert phase == "run" and argv[-4:] == [IMAGE, "python", "-B", "/app/check.py"]
            assert "--read-only" in argv and "VF_RISCV_RELEASE=" + IMAGE in argv
            for flag, value in (("--network", "none"), ("--user", "1001:1001"), ("--cap-drop", "ALL"),
                                ("--pull", "never"), ("--memory", "2g"), ("--cpus", "2"), ("--pids-limit", "128")):
                assert argv[argv.index(flag) + 1] == value
            state.occupied = True
        proc = SimpleNamespace(pid=37, returncode=0)
        if state.during:
            state.during(phase, proc)
        if phase == "run" and proc.returncode == 0 and state.emit:
            mount = argv[argv.index("--mount") + 1]
            state.emit(Path(mount.split("src=", 1)[1].split(",dst=", 1)[0]))
        proc.poll = lambda: proc.returncode
        proc.wait = lambda timeout: state.reaped.append(("wait", timeout))
        yield proc

    monkeypatch.setattr(ci, "ROOT", tmp_path)
    monkeypatch.setattr(ci, "os", SimpleNamespace(environ=env, getuid=lambda: state.uid, getgid=lambda: 1001,
                        killpg=lambda pid, sig: state.reaped.append((pid, sig))))
    monkeypatch.setattr(ci, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(ci, "signal", SimpleNamespace(SIGINT=2, SIGTERM=15, SIGKILL=9, signal=state.signals.__setitem__))
    monkeypatch.setattr(ci, "subprocess", SimpleNamespace(check_output=command, Popen=child))
    monkeypatch.setattr(ci, "time", SimpleNamespace(monotonic=lambda: state.now,
                        sleep=lambda _: pytest.fail("Unexpected wait in fake controller")))
    monkeypatch.setattr(ci, "host", lambda: state.capacity)
    monkeypatch.setattr(ci, "stage", lambda dest: {"Dockerfile": "c" * 64})
    return state


@pytest.mark.parametrize(("field", "invalid"), [
    ("platform", "win32"), ("uid", 0), ("GITHUB_ACTIONS", "false"),
    ("GITHUB_REPOSITORY", "elsewhere/VerifForge-Next"), ("GITHUB_EVENT_NAME", "pull_request_target"),
    ("VF_RISCV_GATE", "legacy"), ("GITHUB_SHA", "d" * 40),
    ("GITHUB_RUN_ID", "../123"), ("GITHUB_RUN_ATTEMPT", "2a"),
    ("memory", 10239), ("disk", 10239), ("cpus", 3),
])
def test_reject_before_any_docker_command(runner, field, invalid):
    if field == "platform":
        ci.sys.platform = invalid
    elif field == "uid":
        runner.uid = invalid
    elif field in runner.capacity:
        runner.capacity[field] = invalid
    else:
        runner.env[field] = invalid
    with pytest.raises(RuntimeError):
        ci.main()
    assert not runner.commands and not runner.started and not runner.out.exists()


@pytest.mark.parametrize("owner", ["occupied", "builder"])
def test_occupied_name_is_never_removed(runner, owner):
    setattr(runner, owner, True)
    with pytest.raises(RuntimeError, match="Occupied"):
        ci.main()
    assert getattr(runner, owner) and not runner.started
    assert all(args[0] == "ps" or args[:2] == ("buildx", "ls") for args in runner.commands)


def test_lost_create_acknowledgement_removes_new_builder(runner):
    runner.lost_ack = True
    with pytest.raises(TimeoutError):
        ci.main()
    assert not runner.builder and not runner.started
    assert runner.commands.count(("buildx", "rm", NAME)) == 1


def test_unsettled_builder_blocks_dispatch(runner):
    runner.builder_stuck = True
    with pytest.raises(RuntimeError, match="Builder still present"):
        ci.main()
    assert runner.started == ["buildx"] and runner.builder
    assert runner.commands.count(("buildx", "rm", NAME)) == 1


@pytest.mark.parametrize("fault", ["builder_limits", "unbound_image", "nonzero_build"])
def test_invalid_build_settles_without_dispatch(runner, fault):
    if fault == "builder_limits":
        runner.limits["MemorySwap"] *= 2
    elif fault == "unbound_image":
        runner.image = "latest"
    else:
        runner.during = lambda phase, proc: setattr(proc, "returncode", 1)
    with pytest.raises(RuntimeError):
        ci.main()
    assert runner.started == ["buildx"]
    assert runner.commands.count(("buildx", "rm", NAME)) == 1
    assert not (runner.out / "receipt-sha256.json").exists()


@pytest.mark.parametrize(("phase", "fault"), [
    ("buildx", "deadline"), ("buildx", "disk"), ("run", "deadline"), ("run", "memory"), ("run", "cancel"),
])
def test_inflight_abort_reaps_group_and_settles_owned_resources(runner, phase, fault):
    def interrupt(current, proc):
        if current != phase:
            return
        proc.returncode = None
        if fault == "deadline":
            runner.now = 2100 if phase == "buildx" else 480
        elif fault == "cancel":
            # Deliver SIGTERM on the first host refresh inside the supervision try/finally.
            ci.host = lambda: runner.signals[15]()
        else:
            runner.capacity[fault] = 1023 if fault == "memory" else 2047

    runner.during = interrupt
    with pytest.raises(InterruptedError if fault == "cancel" else RuntimeError):
        ci.main()
    assert runner.reaped == [(37, 9), ("wait", 5)]
    assert runner.commands.count(("buildx", "rm", NAME)) == 1
    assert runner.commands.count(("rm", "-f", NAME)) == int(phase == "run")
    assert not runner.occupied and not (runner.out / "receipt-sha256.json").exists()


def test_unsettled_container_blocks_receipt(runner):
    runner.stuck = True
    with pytest.raises(RuntimeError, match="Container still running"):
        ci.main()
    assert runner.commands[-2] == ("rm", "-f", NAME) and runner.commands[-1][0] == "ps"
    assert not (runner.out / "receipt-sha256.json").exists()


def expected_members(case):
    mode = {"saved-program.json"} if case == "control-saved-replay" else study.COMPILE_LOGS
    extra = study.STUDY_FILES if case == "control" else study.STUDY_FILES - {"objdump.txt", "local-origin.json"}
    return study.COMMON | mode | extra


def test_host_inventory_matches_accepted_adapter_output():
    assert tuple(ci.CASES) == CASES
    for case in CASES:
        assert ci.members(case) == expected_members(case)


def test_upload_requires_successful_validation():
    workflow = (Path(__file__).resolve().parents[2] / ".github/workflows/riscv-acceptance.yml").read_text()
    upload = workflow.split("scripts/ci_riscv_studies.py", 1)[1].split("uses: actions/upload-artifact@", 1)[0]
    assert "if: success()" in upload and "if: always()" not in upload


def output(root):
    """Small invented host-check inputs. No ELF, compiler, simulator or current evidence."""
    proof = dict(schema_version="riscv.linux-studies.v1", release=IMAGE, cases={})
    for case in CASES:
        mutant = case == "mutant"
        proof["cases"][case] = dict(case=case, accepted=True,
                                    verdict="design_mismatch" if mutant else "pass_within_scope")
        rows = [dict(rvfi_order=i) for i in range(14 if mutant else 17)]
        rows[1].update(cycle=14, rvfi_pc_rdata=0x80000004, rvfi_rd_wdata=0x8000fef0 + int(mutant))
        base = root / case
        for leaf in expected_members(case):
            path = base / leaf
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"synthetic")
        (base / "dut/rvfi.json").write_text(json.dumps(dict(cycles=59 if mutant else 68, events=rows)))
    (root / "study.json").write_text(json.dumps(proof))


@pytest.mark.parametrize("fault", ["no_output", "malformed", "image", "missing_case", "verdict",
                                   "wrong_cycle", "missing_saved_elf", "different_object", "extra_file",
                                   "extra_directory", "missing_mutant", "wrong_mutant", "missing_saved_proof"])
def test_successful_child_cannot_certify_invalid_output(runner, fault):
    def invalid(root):
        if fault == "no_output":
            return
        output(root)
        summary = root / "study.json"
        proof = json.loads(summary.read_bytes())
        if fault == "malformed":
            summary.write_bytes(b"{")
            return
        if fault == "image":
            proof["release"] = "sha256:" + "f" * 64
        elif fault == "missing_case":
            del proof["cases"]["control-saved-replay"]
        elif fault == "verdict":
            proof["cases"]["mutant"]["verdict"] = "pass_within_scope"
        elif fault == "wrong_cycle":
            trace = root / "mutant/dut/rvfi.json"
            data = json.loads(trace.read_bytes())
            data["events"][1]["cycle"] = 15
            trace.write_text(json.dumps(data))
        elif fault == "missing_saved_elf":
            (root / "control-saved-replay/smoke.elf").unlink()
        elif fault == "extra_file":
            (root / "unreviewed.log").write_bytes(b"unexpected")
        elif fault == "extra_directory":
            (root / "empty").mkdir()
        elif fault == "missing_mutant":
            (root / "mutant/tools.json").unlink()
        elif fault == "wrong_mutant":
            (root / "mutant/reference/commit.log").write_bytes(b"other")
        elif fault == "missing_saved_proof":
            (root / "control-saved-replay/saved-program.json").unlink()
        else:
            (root / "control-replay/smoke.o").write_bytes(b"other")
        summary.write_text(json.dumps(proof))

    runner.emit = invalid
    with pytest.raises((RuntimeError, FileNotFoundError, json.JSONDecodeError)):
        ci.main()
    assert runner.started == ["buildx", "run"] and not runner.occupied
    assert not (runner.out / "receipt-sha256.json").exists()


def test_checked_output_receipt_binds_checkout_and_every_file(runner):
    runner.emit = output
    ci.main()
    assert runner.started == ["buildx", "run"] and not runner.occupied
    assert runner.commands.count(("buildx", "rm", NAME)) == 1
    meta = json.loads((runner.out / "host.json").read_bytes())
    assert (meta["sha"], meta["image"], meta["run"]) == (SHA, IMAGE, NAME)
    receipt = runner.out / "receipt-sha256.json"
    assert json.loads(receipt.read_bytes()) == {
        p.relative_to(runner.out).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in runner.out.rglob("*") if p.is_file() and p != receipt}
