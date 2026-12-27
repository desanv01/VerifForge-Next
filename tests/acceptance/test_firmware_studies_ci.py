"""Offline hosted-gate checks using retained traces and explicitly synthetic file inventories."""
from hashlib import sha256
import json
from pathlib import Path
import sys
from textwrap import dedent
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

import pytest

from scripts import check_firmware_linux as linux
from veriforge.firmware import study

with patch.object(sys, "path", sys.path.copy()):
    from scripts import ci_firmware_studies as ci


ROOT = Path(__file__).resolve().parents[2]
SAVED = ROOT / "docs/evidence/firmware/2026-10-30"
IMAGE = "sha256:" + "7"*64
CASES = ("control", "bad", "bad-recompile", "candidate", "bad-replay", "candidate-recompile", "candidate-replay")
PARENTS = (None, None, 1, 1, 1, 3, 3)


def test_required_gate_and_bounded_upload():
    workflow = (ROOT / ".github/workflows/ci.yml").read_text()
    selection = workflow.split("          def classify", 1)[1].split("          base =", 1)[0]
    scope = {}
    exec(dedent("          def classify" + selection), scope)
    for path in ("src/veriforge/core/firmware_runtime.py", "src/veriforge/api/firmware_workbench.py",
                 "src/veriforge/firmware/monitor.py", "tests/acceptance/test_firmware_studies_ci.py",
                 "scripts/check_firmware_linux.py", "scripts/ci_firmware_studies.py", "scripts/ci_riscv_studies.py",
                 "scripts/execution/firmware.py", "targets/firmware/executable/main.c", "targets/riscv/upstream/picorv32.v",
                 "infra/app/firmware/roles.sql", "infra/firmware/Dockerfile.studies", "infra/app/Dockerfile.firmware",
                 "apps/web/src/workbench/firmware/Workbench.tsx"):
        assert scope["classify"]([path])["firmware"], path
    assert not scope["classify"](["docs/project/FIRMWARE_STUDIES.md"])["firmware"]
    assert "uses: ./.github/workflows/firmware-studies.yml" in workflow
    gate = workflow.split("  gate:", 1)[1]
    assert "firmware" in gate.split("needs: [", 1)[1].split("]", 1)[0]
    assert "'firmware'" in gate.split("for name in (", 1)[1].split("):", 1)[0]
    hosted = (ROOT / ".github/workflows/firmware-studies.yml").read_text()
    for text in ("timeout-minutes: 65", "contents: read", "persist-credentials: false",
                 "VF_FIRMWARE_GATE: successor-seven-case-v1", "retention-days: 1",
                 "include-hidden-files: false", "if-no-files-found: error", "raise SystemExit(1)"):
        assert text in hosted
    assert "continue-on-error" not in hosted
    assert "if: success()" in hosted.split("scripts/ci_firmware_studies.py", 1)[1].split("uses: actions/upload", 1)[0]


def members(case):
    names = study.NATIVE_FILES | study.STUDY_FILES
    names -= {"test.result.xml", "logs/disassembly.stdout.log", "logs/elf_headers.stdout.log"}
    if not case.startswith("candidate"):
        names -= {"candidate.diff"}
    if case.endswith("-replay"):
        names = {n for n in names if not n.startswith("logs/") or n.startswith("logs/simulator.")}
    return names


def test_public_closure_and_saved_receipt_shape():
    assert tuple(ci.CASES) == CASES and tuple(ci.PROGRAM) == study.PROGRAM
    assert len(ci.FIXED) == len(set(ci.FIXED))
    assert set(study.modules()) <= set(ci.FIXED)
    assert all((ROOT / path).is_file() and ".coordination" not in path and not path.endswith(".env")
               for path in ci.FIXED)
    for case in CASES:
        assert ci.members(case) == members(case)


@pytest.mark.parametrize("stop", [None, "candidate", "candidate-replay"])
def test_installed_entry_point_uses_two_jobs_and_stops_at_first_unqualified_case(tmp_path, monkeypatch, stop):
    calls, timers = [], []
    monkeypatch.setattr(linux, "os", SimpleNamespace(environ={"VF_FIRMWARE_RELEASE": IMAGE}))
    monkeypatch.setattr(linux, "qualification", pytest.fail)
    with pytest.raises(RuntimeError):
        linux.main()
    linux.os.environ["VF_FIRMWARE_CI"] = "installed"
    monkeypatch.setattr(linux, "Path", lambda path: tmp_path if path == "/output" else pytest.fail(path))
    monkeypatch.setattr(linux, "time", SimpleNamespace(monotonic=lambda: 0))
    monkeypatch.setattr(linux, "qualification", lambda: {"synthetic": True})

    def timer(seconds, callback):
        assert seconds == 180
        timers.append(Mock())
        return timers[-1]

    monkeypatch.setattr(linux, "threading", SimpleNamespace(Timer=timer, Event=Mock))

    def produce(case, *, parent, tools, **context):
        index = len(calls)
        assert tools == {"synthetic": True} and context["release"] == IMAGE and case == CASES[index]
        p = PARENTS[index]
        assert parent == (None if p is None else {"synthetic": calls[p]["attempt_id"].encode()})
        calls.append(context)
        return {"synthetic": context["attempt_id"].encode()}

    def verify(files, case, **kwargs):
        assert files["synthetic"] == kwargs["attempt_id"].encode()
        return dict(case=case, accepted=case != stop, verdict="synthetic", replay="synthetic", cycles=0)

    monkeypatch.setattr(linux, "produce", produce)
    monkeypatch.setattr(linux, "validation", SimpleNamespace(verify_case=verify, projection=Mock()))
    if stop:
        with pytest.raises(RuntimeError, match="Unqualified"):
            linux.main()
        assert len(calls) == CASES.index(stop) + 1 and not (tmp_path / "study.json").exists()
    else:
        linux.main()
        assert len(calls) == len({c["attempt_id"] for c in calls}) == 7
        assert len({c["workspace_id"] for c in calls}) == 1
        jobs = [c["job_id"] for c in calls]
        assert jobs[0] != jobs[2] and jobs == [jobs[0]] * 2 + [jobs[2]] * 5
        assert tuple(c["case"] for c in json.loads((tmp_path / "study.json").read_bytes())["cases"]) == CASES
    assert len(timers) == len(calls)
    for timer in timers:
        timer.start.assert_called_once()
        timer.cancel.assert_called_once()
        timer.join.assert_called_once()


def sha(path):
    return sha256(path.read_bytes()).hexdigest()


def reseal(out, summary, index):
    """Refresh outer digests after a mutation, independently of the gate."""
    row = summary["cases"][index]
    folder = out / row["case"]
    env = folder / "study-environment.json"
    artifacts = {n: sha(folder / n) for n in members(row["case"]) - {env.name}}
    env.write_bytes(json.dumps(dict(release=IMAGE, workspace_id=summary["workspace_id"], case=row["case"],
                                    attempt_id=row["attempt_id"], job_id=row["job_id"], artifacts=artifacts)).encode())
    row.update(observation_sha256=artifacts["observation.json"], study_environment_hash=sha(env),
               program_hashes={p: artifacts[p] for p in study.PROGRAM})
    (out / "study.json").write_bytes(json.dumps(summary).encode())


def synthetic_output(out):
    # Only the traces are retained evidence. Dummy members exercise the outer inventory,
    # and cannot pass the independent in-image producer or verifier.
    summary = dict(image=IMAGE, workspace_id=uuid4().hex, cases=[])
    a, b = str(uuid4()), str(uuid4())
    for i, name in enumerate(CASES):
        parent = PARENTS[i]
        bad = name.startswith("bad")
        summary["cases"].append(dict(
            case=name, job_id=a if i < 2 else b, attempt_id=str(uuid4()), accepted=True,
            parent_attempt_id=None if parent is None else summary["cases"][parent]["attempt_id"],
            execution_status="completed", provenance="verified",
            verdict="design_mismatch" if bad else "pass_within_scope",
            replay="exact" if "-" in name else "not_applicable"))
        for leaf in members(name):
            path = out / name / leaf
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_bytes((SAVED / ("bad" if bad else "control") / leaf).read_bytes()
                             if leaf == "observation.json" else b"synthetic")
        reseal(out, summary, i)
    return summary


def test_rehashed_hosted_files_do_not_excuse_control_or_replay_drift(tmp_path):
    summary = synthetic_output(tmp_path)
    ci.check_output(tmp_path, IMAGE)
    for i, name, reason in ((0, "main.o", "Control and correction"), (4, "cycles.json", "Inexact replay"),
                            (5, "firmware.map", "Inexact replay"), (6, "check.json", "Inexact replay")):
        path = tmp_path / CASES[i] / name
        path.write_bytes(b"changed")
        reseal(tmp_path, summary, i)
        with pytest.raises(RuntimeError, match=reason):
            ci.check_output(tmp_path, IMAGE)
        path.write_bytes(b"synthetic")
        reseal(tmp_path, summary, i)
    for field, value in (("study_environment_hash", "a"*64), ("program_hashes", {}),
                         ("parent_attempt_id", summary["cases"][0]["attempt_id"]), ("replay", "semantic_only")):
        row = summary["cases"][6]
        before = row[field]
        row[field] = value
        (tmp_path / "study.json").write_bytes(json.dumps(summary).encode())
        with pytest.raises(RuntimeError):
            ci.check_output(tmp_path, IMAGE)
        row[field] = before
    reseal(tmp_path, summary, 6)
    (tmp_path / "bad-replay/logs/compiler.stderr.log").write_bytes(b"")
    with pytest.raises(RuntimeError, match="membership"):
        ci.check_output(tmp_path, IMAGE)
