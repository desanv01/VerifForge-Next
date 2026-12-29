"""Host-controller boundaries. No real process, database or signal in this module."""
from pathlib import Path
from types import SimpleNamespace
import sys
from unittest.mock import Mock
from uuid import UUID, uuid5

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
try:
    from daily.support import Hold, digest
    from execution import recovery as control, recovery_decisions as operations, recovery_observer as observer
finally:
    sys.path.pop(0)

WORKER = "a" * 64
GEN = "b" * 32
ATTEMPT = "cc2803b3-8402-4a4d-b23f-173de49300ba"
JOB = str(uuid5(UUID(ATTEMPT), "vf-recovery-A-v1"))


@pytest.fixture()
def study(tmp_path, monkeypatch):
    ws = SimpleNamespace(root=tmp_path, control=tmp_path / "control", owner="d" * 32,
                         release=dict(head="f" * 40, engine="linux test", simulator="sha256:test"),
                         state=dict(mode="drill", generation=GEN, compute=True, snapshot=None, cluster="123",
                                    services={"worker": {"id": WORKER, "operation": "e"*32}}))
    ws.control.mkdir()
    (ws.control / "session.json").write_bytes(b"launch")
    (tmp_path / "Receipts").mkdir()
    ws.state["session_pin"] = digest(b"launch")
    ws.persist = lambda **fields: ws.state.update(fields)
    ws.stop_role = lambda role: ws.state["services"].pop(role)
    ws.service = lambda role: {"State": {"Running": False}}
    monkeypatch.setattr(operations, "local_path", lambda p: p)
    monkeypatch.setattr(operations, "files", lambda root: {p.name: digest(p.read_bytes()) for p in root.iterdir()})
    monkeypatch.setattr(observer, "identity", lambda ws, role: dict(
        Id=WORKER, Image="app", Name="/test-worker", State=dict(Pid=401, StartedAt="start")))
    monkeypatch.setattr(observer, "cli", Mock(side_effect=AssertionError("unexpected Docker access")))
    monkeypatch.setattr(operations, "cli", Mock(side_effect=AssertionError("unexpected host effect")))
    monkeypatch.setattr(operations, "host", Mock(side_effect=AssertionError("unexpected database access")))
    return ws


def selection():
    return dict(id="one", original=dict(id=ATTEMPT, lease_sha256="f"*64), receipt_sha256=None, version=1,
                state="held", generation=GEN)


def test_preview_no_authority_and_refusal(study, monkeypatch):
    case = selection()
    preview = operations.decision(study, case, "F1", preview=True)
    target = preview["target"]
    assert target["worker"] == WORKER and target["job_id"] == JOB and target["queue"] == "vf-live-fifo"
    monkeypatch.setattr("builtins.input", lambda text: "decline")
    with pytest.raises(Hold, match="declined"):
        operations.decision(study, case, "F1")
    for stage in ("R1", "R2"):
        with pytest.raises(Hold):
            operations.decision(study, case, stage)
    study.state["generation"] = "1"*32
    with pytest.raises(Hold):
        operations.decision(study, case, "F1", preview=True)
    assert not list((study.root / "Receipts").iterdir())
    assert not operations.cli.called and not operations.host.called


def test_receipt_never_overwritten(study):
    first = operations.receipt(study, "F1", {"scope": "test"})
    operations.receipt(study, "baseline", {"scope": "expected"})
    assert operations.read(study.root / "Receipts/baseline.json")["previous"] == {"F1.json": first}
    with pytest.raises(FileExistsError):
        operations.receipt(study, "F1", {"scope": "changed"})


def test_broker_must_match_the_started_execution(study, monkeypatch):
    name = "vf-recovery-" + GEN
    fields = ["0", "1", "0", "0", "1", "1", JOB+":"+GEN, "started", "vf-live-fifo", name, name]
    monkeypatch.setattr(observer, "cli", lambda *args, **kwargs: "\n".join(fields))
    assert observer.broker(study, JOB)["execution"] == JOB+":"+GEN
    for index, bad in enumerate(["1", "2", "1", "1", "2", "0", JOB, "finished", "other", "other", "other"]):
        before, fields[index] = fields[index], bad
        with pytest.raises(Hold):
            observer.broker(study, JOB)
        fields[index] = before


def test_worker_tree_and_session_are_bound(study, monkeypatch):
    target = operations.binding(study, selection(), "F1")
    rows = [dict(pid=401, ppid=400, name="docker-init"), dict(pid=402, ppid=401, name="python")]
    monkeypatch.setattr(observer, "processes", lambda _: rows)
    assert operations._worker(study, target) == rows
    rows.append(rows[1])
    with pytest.raises(Hold):
        operations._worker(study, target)
    rows.pop()
    (study.control / "drain").touch()
    with pytest.raises(Hold):
        operations._worker(study, target)


def test_intersection_includes_vm_alias_ancestor_and_descendant():
    from pathlib import PureWindowsPath
    root = PureWindowsPath("C:/Data/Control")
    assert observer._intersects("/run/desktop/mnt/host/c/data", root)
    assert observer._intersects("/host_mnt/c/data/control/log", root)
    assert not observer._intersects("C:/Data/Control2", root)


@pytest.mark.parametrize("status,oom,stamp,signal", [(0, False, 4, "9"), (137, True, 4, "9"),
                                                        (137, False, 5, "9"), (137, False, 3, "15")])
def test_no_causal_credit_for_conflicting_events(study, status, oom, stamp, signal, monkeypatch):
    target = operations.binding(study, selection(), "F1")
    study._check = lambda *args: None
    monkeypatch.setattr(operations, "inspection", lambda _: dict(RestartCount=0, State=dict(
        Status="exited", Pid=0, ExitCode=status, OOMKilled=oom, StartedAt="start")))
    monkeypatch.setattr(observer, "events", lambda *_: [
        dict(action="create"), dict(action="start"), dict(action="kill", signal=signal, at=stamp),
        dict(action="die", exit="137", at=5)])
    with pytest.raises(Hold):
        operations._causal_exit(study, target, 2, 5)
    assert not operations.cli.called


def test_withdraw_preserves_unknown_case_and_never_retries(study, monkeypatch):
    diagnostics = Mock()
    monkeypatch.setattr(control, "_uncertain", diagnostics)
    monkeypatch.setattr(observer, "end", lambda ws: None)
    (study.root / "Receipts/signal-intent.json").touch()
    monkeypatch.setattr(operations, "host", lambda _: dict(state="signaling"))
    answer = control._stop(study)
    diagnostics.assert_called_once_with(study)
    assert answer["outcome"] == "inconclusive" and not study.state["services"]
    assert not (study.control / "session.json").exists()
    assert (study.root / "Receipts/signal-intent.json").exists() and not operations.cli.called


def test_stopped_interruption_cannot_retire_channels_by_backup(study, monkeypatch):
    backup = Mock(side_effect=AssertionError("must not start a snapshot"))
    monkeypatch.setattr(control, "snapshot", backup)
    study.state.update(phase="ready", services={}, compute=False, volumes={"data": {}, "broker": {}, "rpc": {}})
    with pytest.raises(Hold, match="Retain interrupted channels"):
        control._run(study, "backup")
    assert set(study.state["volumes"]) == {"data", "broker", "rpc"} and not backup.called
