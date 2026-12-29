"""Offline state-machine exercises. Disposable SQLite, synthetic pins, no broker or signal."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import time
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

import pytest
from rq.serializers import JSONSerializer
from sqlalchemy import select

from tests.api.conftest import db
from tests.api.test_execution_workbench import _synthetic
from veriforge.core import (
    fifo_execution, fifo_runtime, recovery_runtime as runtime, recovery_store as store,
    recovery_worker as worker, service,
)
from veriforge.core.database import Attempt, Dispatch, Finding, RunEvent


class Study:
    """Model a disposable launch. All decisions are local transactions on a test DB."""

    def __init__(self, db, folder, monkeypatch, mode="drill"):
        self.engine, self.sessions = db
        assert self.engine.dialect.name == "sqlite"
        self.root = folder / "output"
        self.root.mkdir(parents=True)
        self.control = folder / "session.json"
        self.monkeypatch = monkeypatch
        monkeypatch.setenv("VF_FIFO_RELEASE", "sha256:" + "c" * 64)
        self.workspace = uuid4().hex
        store.RecoveryBase.metadata.create_all(self.engine)
        with self.sessions.begin() as session:
            case = store.RecoveryCase(workspace_id=self.workspace, mode=mode)
            session.add(case)
            session.flush()
            self.id = case.id
        self.launch = dict(profile="recovery", workspace_id=self.workspace, source_workspace=self.workspace,
                           mode=mode, app_head="a" * 40, port=49122, compute=True, restored=False,
                           expires_at=int(time.time()) + 3600, pairing_code="12345678",
                           display_name="Synthetic recovery", versions={}, capacity={})
        self.reopen(generation=uuid4().hex)

    def reopen(self, **changes):
        self.launch = {**self.launch, **changes}
        raw = json.dumps(self.launch).encode()
        self.control.write_bytes(raw)
        self.monkeypatch.setenv("VERIFORGE_ARTIFACT_ROOT", str(self.root))
        self.monkeypatch.setattr(fifo_runtime, "CONTROL", self.control)
        self.monkeypatch.setattr(fifo_runtime, "HEALTH", self.control.with_name("health"))
        self.monkeypatch.setenv("VF_SESSION_SHA256", sha256(raw).hexdigest())
        assert runtime.current() == self.launch

    def inspect(self):
        with self.sessions() as session:
            return store.host_action(session, "inspect", {"workspace_id": self.workspace}, root=self.root)

    def request(self, action):
        with self.sessions.begin() as session:
            case = store.lock_case(session, self.launch)
            body = dict(workspace_id=self.workspace, generation=self.launch["generation"], version=case.version)
            return store.apply_request(session, case, self.launch, action, str(uuid4()), body,
                                       root=self.root, ready=lambda capability: None)

    def decision(self, action, **overrides):
        state = self.inspect()
        body = dict(workspace_id=self.workspace, case_id=self.id, version=state["version"],
                    generation=state["generation"], expires_at=int(time.time()) + 270,
                    receipt_sha256=sha256(action.encode()).hexdigest())
        if action in {"arm", "intent", "interrupt", "reconcile", "authorize"}:
            body["attempt_id"] = state["original_id"]
            if action != "authorize":
                body["lease_sha256"] = state["original"]["lease_sha256"]
        if action in {"intent", "interrupt", "reconcile"}:
            body["job_id"] = state["delivery"]["job_id"]
        if action == "intent":
            body["verified_sha256"] = state["checkpoint"]["verified_sha256"]
        if action == "quarantine":
            body["files"] = state["checkpoint"]["files"]
        with self.sessions.begin() as session:
            return store.host_action(session, action, {**body, **overrides}, root=self.root)

    def dispatcher(self, queue):
        return runtime.Dispatch(self.sessions, self.launch, queue, "vf-recovery-" + self.launch["generation"])

    def delivery(self):
        queue = Mock()
        queue.enqueue.side_effect = lambda *args, **kwargs: SimpleNamespace(id=kwargs["job_id"])
        dispatch = self.dispatcher(queue)
        dispatch.dispatch()
        dispatch.dispatch()
        queue.enqueue.assert_called_once()
        args, options = queue.enqueue.call_args
        assert options["job_timeout"] == (165 if args[1] == "attempt" else 60)
        assert options["result_ttl"] == options["failure_ttl"] == 600
        job = SimpleNamespace(id=options["job_id"], args=args[1:], func_name=args[0], kwargs={},
                              started_at=datetime.now(timezone.utc), worker_name=dispatch.worker,
                              origin="vf-live-fifo", serializer=JSONSerializer, instance=None,
                              timeout=options["job_timeout"], retries_left=None, repeats_left=None,
                              _success_callback_name=None, _failure_callback_name=None, _stopped_callback_name=None)
        execution = dispatch.take(job)
        with pytest.raises(RuntimeError):
            dispatch.take(job)
        return execution

    def run(self, execution, runner=_synthetic):
        return fifo_execution.execute_attempt(execution.receipt["ident"], runner=runner,
                                              sessions=self.sessions, root=self.root, recovery=execution)

    def checkpoint(self):
        self.decision("arm")
        execution = self.delivery()
        # Stop Python at the first simulated wait after the checkpoint transaction.
        # A real worker, socket, waiting period and process interruption are excluded.
        class SyntheticLoss(Exception):
            pass

        clock = SimpleNamespace(time=time.time, monotonic=time.monotonic, sleep=Mock(side_effect=SyntheticLoss))
        with patch.object(worker, "time", clock), pytest.raises(SyntheticLoss):
            self.run(execution)
        return execution

    def age(self, seconds):
        with self.sessions.begin() as session:
            row = session.get(Attempt, session.get(store.RecoveryCase, self.id).original_id)
            row.heartbeat_at = datetime.now(timezone.utc) - timedelta(seconds=seconds)


@pytest.fixture
def study(db, tmp_path, monkeypatch):
    return Study(db, tmp_path, monkeypatch)


def test_held_is_not_dispatchable_and_rejects_unbound_decisions(study, monkeypatch):
    study.request("submit")
    before = study.inspect()
    assert before["state"] == "held" and before["expires_at"] is None
    queue = Mock()
    study.dispatcher(queue).dispatch()
    key = before["original_id"]
    with pytest.raises(RuntimeError):
        fifo_runtime.Dispatcher(queue).enqueue(key)
    queue.enqueue.assert_not_called()
    assert fifo_runtime.deliver("attempt", key) == {"accepted": False}
    assert fifo_execution.execute_attempt(key, sessions=study.sessions, runner=None) == {"accepted": False}
    monkeypatch.setattr(fifo_runtime, "make_engine", lambda: study.engine)
    with pytest.raises(RuntimeError, match="explicit reconciliation"):
        fifo_runtime.revoke()
    for change in (dict(case_id=str(uuid4())), dict(workspace_id=uuid4().hex), dict(version=0),
                   dict(version=True), dict(generation=uuid4().hex), dict(attempt_id=str(uuid4())),
                   dict(lease_sha256="0" * 64), dict(receipt_sha256="bad"), dict(unexpected=True),
                   dict(expires_at=int(time.time())), dict(expires_at=int(time.time()) + 600)):
        with pytest.raises(service.Conflict):
            study.decision("arm", **change)
    with patch.object(store, "epoch_now", return_value=time.time() + 10), pytest.raises(service.Conflict):
        study.decision("arm")
    assert study.inspect()["version"] == 1
    assert not list(study.root.iterdir())


def test_uncertain_enqueue_never_resends_or_issues_a_second_claim(study):
    study.request("submit")
    study.decision("arm")
    queue = Mock()
    queue.enqueue.side_effect = TimeoutError("synthetic missing reply")
    with pytest.raises(TimeoutError):
        study.dispatcher(queue).dispatch()
    study.dispatcher(queue).dispatch()
    queue.enqueue.assert_called_once()
    state = study.inspect()
    assert state["state"] == "hold" and state["delivery"]["acknowledged"] is False
    with study.sessions() as session:
        assert session.get(Dispatch, state["original_id"]).sent_at is None
        assert [e.action for e in store.journal(session, session.get(store.RecoveryCase, study.id))] == [
            "submit", "arm", "reserve_attempt", "hold"]
    for action in ("submit", "replacement", "cancel", "export"):
        with pytest.raises(service.Conflict):
            study.request(action)


def test_cancel_after_ack_disarms_and_rejects_late_effects(study):
    study.request("submit")
    study.decision("arm")
    execution = study.delivery()
    with patch.object(execution.job, "worker_name", "another-worker"), pytest.raises(service.Conflict):
        study.run(execution)
    assert study.inspect()["original"]["execution_status"] == "queued"
    key = execution.receipt["ident"]

    def cancel(experiment, output, **kwargs):
        assert study.inspect()["original"]["execution_status"] == "running"
        study.request("cancel")
        token = kwargs["cancel_event"]
        with patch("veriforge.core.worker.time", SimpleNamespace(monotonic=lambda: token.last_check + 1)):
            assert token.is_set()
        raise InterruptedError

    with pytest.raises(InterruptedError):
        study.run(execution, cancel)
    worker.hold(study.sessions, study.launch, execution.receipt, "late")
    with pytest.raises(service.Conflict):
        study.run(execution)
    state = study.inspect()
    assert state["state"] == state["original"]["execution_status"] == "cancelled"
    assert state["original"]["lease_sha256"] != execution.receipt["lease_sha256"]
    assert not state["original"]["publication"] and state["original"]["verdict"] is None
    assert state["expires_at"] is None and not (study.root / key).exists()


def test_checkpoint_refuses_changed_receipts_stale_heartbeat_and_deadline(study):
    study.request("submit")
    execution = study.checkpoint()
    state = study.inspect()
    proof = state["checkpoint"]
    assert proof["deadline"] - proof["entered_at"] == 25
    assert proof["rq_deadline"] - proof["entered_at"] >= 35
    for field in ("lease_sha256", "job_id", "verified_sha256"):
        with pytest.raises(service.Conflict):
            study.decision("intent", **{field: "0" * 64})
    with study.sessions.begin() as session:
        session.get(Attempt, state["original_id"]).heartbeat_at = datetime.fromtimestamp(
            proof["deadline"] - 1, timezone.utc)
    with patch.object(store, "time", SimpleNamespace(time=lambda: proof["deadline"])), pytest.raises(service.Conflict):
        study.decision("intent")
    study.age(21)
    with pytest.raises(service.Conflict):
        study.decision("intent")
    for phase in ("claim", "finalize"):
        with study.sessions() as session, pytest.raises(service.Conflict):
            execution.guard(session, phase)
    worker.hold(study.sessions, study.launch, execution.receipt, "checkpoint_or_execution_failed")
    assert study.inspect()["state"] == "hold"
    with pytest.raises(service.Conflict):
        study.decision("intent")
    assert study.inspect()["original"]["verdict"] is None


def test_reconcile_strictly_after_300_seconds_and_refuse_a_second_rotation(study):
    study.request("submit")
    execution = study.checkpoint()
    key = execution.receipt["ident"]
    with study.sessions() as session:
        old = session.get(Attempt, key).lease
    signaling = study.decision("intent")
    with pytest.raises(service.Conflict):
        study.request("cancel")
    with study.sessions.begin() as session:
        execution.guard(session, "heartbeat")
        assert service.heartbeat(session, key, old)
    with study.sessions() as session, pytest.raises(service.Conflict):
        execution.guard(session, "finalize")
    deadline = signaling["checkpoint"]["deadline"]
    with study.sessions() as session, patch.object(store, "epoch_now", return_value=deadline), pytest.raises(service.Conflict):
        execution.guard(session, "heartbeat")
    interrupted = study.decision("interrupt")
    assert interrupted["original"]["execution_status"] == "running"
    with study.sessions() as session, pytest.raises(service.Conflict):
        execution.guard(session, "heartbeat")
    now = datetime.now(timezone.utc).replace(microsecond=0)
    with study.sessions.begin() as session:
        session.get(Attempt, key).heartbeat_at = now - timedelta(seconds=300)
    with patch.object(store, "epoch_now", return_value=now.timestamp()), pytest.raises(service.Conflict):
        study.decision("reconcile")
    assert study.inspect()["version"] == interrupted["version"]
    study.age(301)
    fenced = study.decision("reconcile")
    assert fenced["guards"] == {"claim": True, "heartbeat": True, "finalize": True}
    assert fenced["original"]["lease_sha256"] != execution.receipt["lease_sha256"]
    with pytest.raises(service.Conflict):
        study.decision("reconcile")
    with study.sessions.begin() as session:
        assert service.claim(session, key) is None
        assert not service.heartbeat(session, key, old)
        assert not service.finalize(session, key, old, {}, infrastructure_error=True)
        row = session.get(Attempt, key)
        assert row.execution_status == "interrupted" and row.result is row.verdict is None
        assert row.finished_at is not None and store.lease_hash(row) == fenced["original"]["lease_sha256"]
        assert list(session.scalars(select(RunEvent.kind))).count("attempt.interrupted") == 1
        assert session.scalar(select(Finding)) is None
    files = fenced["checkpoint"]["files"]
    for changed in (files[:-1], files[::-1], files[:1] + files[:-1],
                    [{**files[0], "sha256": "0"*64}, *files[1:]], [{**files[0], "size": True}, *files[1:]]):
        with pytest.raises(service.Conflict):
            study.decision("quarantine", files=changed)
    assert study.inspect()["state"] == "fenced"
