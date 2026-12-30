"""Offline state-machine checks. No database, queue, simulator or vendor process."""
from contextlib import nullcontext
from hashlib import sha256
import json
from threading import Event
import time
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
import rq
from rq.serializers import JSONSerializer

from veriforge.core import service, vivado_runtime as runtime, vivado_store as store
from veriforge.core import vivado_transport as transport, vivado_worker as worker


LAUNCH = dict(profile="vivado", mode="rehearsal", restored=False, compute=True, workspace_id="1" * 32,
              source_workspace="1" * 32, generation="2" * 32, app_head="3" * 40)
RELEASE = "sha256:" + "4" * 64
STUDY, ATTEMPT, JOB, REQUEST = (str(uuid4()) for _ in range(4))
ROOT = dict(id=STUDY, workspace_id=LAUNCH["workspace_id"], version=0)
APPROVAL = dict(workspace_id=LAUNCH["workspace_id"], request_key=REQUEST, attempt_id=None,
                expected_version=0, stage="original")
FINGERPRINT = sha256(json.dumps(
    [STUDY, "approve", APPROVAL], sort_keys=True, separators=(",", ":")
).encode()).hexdigest()


@pytest.fixture(autouse=True)
def launch(monkeypatch):
    monkeypatch.setattr(runtime.fifo_runtime, "current", lambda: LAUNCH.copy())
    monkeypatch.setenv("VF_FIFO_RELEASE", RELEASE)
    monkeypatch.setattr(store, "study", lambda *args, **kwargs: ROOT)


def test_explicit_rehearsal_mode_typed_session_and_distinct_restore(monkeypatch):
    assert runtime.current() == LAUNCH
    missing_mode = {k: v for k, v in LAUNCH.items() if k != "mode"}
    for invalid in (missing_mode, dict(LAUNCH, mode="native"), dict(LAUNCH, profile="fifo"),
                    dict(LAUNCH, workspace_id=10**31), dict(LAUNCH, generation=10**31),
                    dict(LAUNCH, app_head=10**39), dict(LAUNCH, compute=1), dict(LAUNCH, restored=0),
                    dict(LAUNCH, source_workspace="7" * 32), dict(LAUNCH, restored=True, compute=False),
                    dict(LAUNCH, restored=True, workspace_id="7" * 32)):
        monkeypatch.setattr(runtime.fifo_runtime, "current", lambda: invalid)
        with pytest.raises(RuntimeError):
            runtime.current()
    restored = dict(LAUNCH, restored=True, compute=False, workspace_id="7" * 32)
    monkeypatch.setattr(runtime.fifo_runtime, "current", lambda: restored)
    assert runtime.current() == restored and not any(runtime.readiness().values())


def test_health_publication_ignores_crash_debris_and_cleans_failed_write(monkeypatch, tmp_path):
    health = tmp_path / ".fifo-ready"
    monkeypatch.setattr(runtime, "HEALTH", health)
    legacy = health.with_suffix(".pending")
    legacy.write_bytes(b"orphaned")
    record = dict(generation=LAUNCH["generation"], timestamp=1)
    runtime._publish_health(record)
    assert json.loads(health.read_bytes()) == record
    with pytest.raises(TypeError):
        runtime._publish_health(dict(record, timestamp=object()))
    assert set(tmp_path.iterdir()) == {health, legacy}
    assert json.loads(health.read_bytes()) == record
    assert legacy.read_bytes() == b"orphaned"

    # A collision must not truncate or remove a file this worker never created.
    token = uuid4()
    debris = tmp_path / f".fifo-ready.{LAUNCH['generation']}.{token.hex}.pending"
    debris.write_bytes(b"other writer")
    monkeypatch.setattr(runtime, "uuid4", Mock(side_effect=[token, uuid4()]))
    with pytest.raises(FileExistsError):
        runtime._publish_health(record)
    runtime._publish_health(dict(record, timestamp=2))
    assert json.loads(health.read_bytes())["timestamp"] == 2
    assert debris.read_bytes() == b"other writer"


@pytest.mark.parametrize("reserved", [False, True])
def test_expiry_runs_before_failed_readiness_even_with_pending_delivery(monkeypatch, reserved):
    db, queue, stop, finish = Mock(), Mock(), Mock(), Mock()
    sessions = SimpleNamespace(begin=lambda: nullcontext(db))
    dispatch = runtime.Dispatch(sessions, LAUNCH, queue, "worker")
    if reserved:
        dispatch.pending = dict(id=ATTEMPT, job_id=JOB)
    stop.is_set.side_effect = [False, True]
    queue.connection.ping.side_effect = ConnectionError
    study = Mock(return_value=ROOT)
    monkeypatch.setattr(store, "study", study)
    monkeypatch.setattr(store, "finish", finish)
    db.execute.return_value.mappings.return_value = [{"id": ATTEMPT}]
    runtime._poll(dispatch, Mock(), stop)
    study.assert_called_once_with(db, LAUNCH["workspace_id"], lock=True)
    query, params = db.execute.call_args.args
    assert params == dict(study=STUDY, generation=LAUNCH["generation"])
    assert "status='queued'" in str(query) and "job_id" not in str(query)
    assert "created_at <= clock_timestamp()-interval '120 seconds' FOR UPDATE" in str(query)
    finish.assert_called_once_with(db, ATTEMPT, "held")
    queue.enqueue.assert_not_called()
    queue.connection.ping.assert_called_once()


def test_same_request_returns_original_intent_changed_body_conflicts(monkeypatch):
    db = Mock()
    monkeypatch.setattr(store, "lookup", lambda *_: [dict(request_sha256=FINGERPRINT, attempt_id=ATTEMPT)])
    ready = Mock(side_effect=AssertionError("Replay must not re-admit an effect"))
    assert store.mutate(db, LAUNCH, STUDY, "approve", APPROVAL, ready) == ATTEMPT
    with pytest.raises(service.Conflict):
        store.mutate(db, LAUNCH, STUDY, "approve", dict(APPROVAL, stage="candidate"), ready)
    db.execute.assert_not_called()


def test_new_approval_needs_fresh_ready_matching_study_and_original_witness(monkeypatch):
    db = Mock()
    history = []
    monkeypatch.setattr(store, "lookup", lambda *_: [])
    monkeypatch.setattr(store, "attempts", lambda _: history)
    for changes in (dict(workspace_id="9" * 32), dict(expected_version=1), dict(attempt_id=ATTEMPT),
                    dict(stage="candidate")):
        with pytest.raises(service.Conflict):
            store.mutate(db, LAUNCH, STUDY, "approve", {**APPROVAL, **changes}, lambda: True)
    with pytest.raises(service.Conflict):
        store.mutate(db, LAUNCH, STUDY, "approve", APPROVAL, lambda: False)
    history.append(dict(id=ATTEMPT, stage="original", status="completed"))
    missing = {store.REPORT: b'{"public_control":{"original_witness":false}}'}
    monkeypatch.setattr(store, "verified", lambda *_: ({}, missing, {}))
    with pytest.raises(service.Conflict):
        store.mutate(db, LAUNCH, STUDY, "approve", dict(APPROVAL, stage="candidate", attempt_id=ATTEMPT), lambda: True)
    db.execute.assert_not_called()
    for status in (*store.BUSY, "held"):
        assert store.next_stage([*history, dict(stage="candidate", status=status)]) is None


@pytest.mark.parametrize("status,expected", [("queued", "cancelled"), ("running", "cancelling"),
                                              ("completed", None), ("held", None)])
def test_cancel_transitions_preserve_terminal_results(monkeypatch, status, expected):
    db = Mock()
    monkeypatch.setattr(store, "lookup", lambda *_: [])
    latest = dict(id=ATTEMPT, status=status, generation=LAUNCH["generation"])
    monkeypatch.setattr(store, "attempts", lambda _: [latest])
    record = Mock(return_value=1)
    monkeypatch.setattr(store, "record", record)
    cancel = dict(APPROVAL, attempt_id=ATTEMPT)
    cancel.pop("stage")
    if expected:
        assert store.mutate(db, LAUNCH, STUDY, "cancel", cancel, lambda: False) == ATTEMPT
        record.assert_called_once_with(db, ATTEMPT, expected)
        assert db.execute.call_args_list[0].args[1]["status"] == expected
    else:
        with pytest.raises(service.Conflict):
            store.mutate(db, LAUNCH, STUDY, "cancel", cancel, lambda: False)
        db.execute.assert_not_called()


def test_grant_session_ticket_and_lease_are_revalidated(monkeypatch):
    ticket = dict(id=ATTEMPT, job_id=JOB)
    row = dict(id=ATTEMPT, job_id=JOB, status="queued", lease=None, fresh=True, granted=True,
               study_id=STUDY, workspace_id=LAUNCH["workspace_id"], generation=LAUNCH["generation"],
               app_head=LAUNCH["app_head"], release=RELEASE, stage="original", previous_id=None,
               request_key=REQUEST, version=1, request_sha256=FINGERPRINT)
    read = Mock(return_value=row)
    monkeypatch.setattr(worker, "one", read)
    assert worker._bound(None, LAUNCH, ticket) == row
    for changed in (dict(granted=False), dict(fresh=False), dict(status="held"),
                    dict(generation="0" * 32), dict(lease="taken"),
                    dict(app_head="0" * 40), dict(release="other"), dict(study_id="other"),
                    dict(workspace_id="other"), dict(job_id="other"), dict(stage="candidate"),
                    dict(previous_id="other"), dict(version=2), dict(request_sha256="0" * 64)):
        read.return_value = {**row, **changed}
        with pytest.raises(service.Conflict):
            worker._bound(None, LAUNCH, ticket)
    row.update(status="running", lease="owned", within_budget=True, observed=True)
    ticket.update(lease="owned", until=time.monotonic() + 120)
    read.return_value = row
    assert worker._bound(None, LAUNCH, ticket, claimed=True) == row
    with pytest.raises(service.Conflict):
        worker._bound(None, LAUNCH, dict(ticket, until=time.monotonic() - 1), claimed=True)
    for changed in (dict(status="held"), dict(lease="stale"), dict(within_budget=False),
                    dict(observed=False), dict(granted=False)):
        read.return_value = {**row, **changed}
        with pytest.raises(service.Conflict):
            worker._bound(None, LAUNCH, ticket, claimed=True)


def job(**changes):
    values = dict(serializer=JSONSerializer, origin=runtime.QUEUE, func_name=runtime.TARGET, instance=None,
                  args=[ATTEMPT], kwargs={}, id=JOB, timeout=runtime.TIMEOUT, worker_name="worker",
                  _success_callback_name=None, _failure_callback_name=None, _stopped_callback_name=None,
                  retries_left=0, repeats_left=0, webhooks=[])
    return SimpleNamespace(**{**values, **changes})


def test_dispatch_consumes_one_matching_job(monkeypatch):
    ticket = dict(id=ATTEMPT, job_id=JOB)
    queue = Mock()
    queue.enqueue.return_value = job()
    sessions = SimpleNamespace(begin=lambda: nullcontext(Mock()))
    dispatch = runtime.Dispatch(sessions, LAUNCH, queue, "worker")
    reserve = Mock(return_value=ticket)
    monkeypatch.setattr(worker, "reserve", reserve)
    monkeypatch.setattr(worker, "_bound", Mock())
    dispatch.dispatch()
    dispatch.dispatch()
    reserve.assert_called_once()
    queue.enqueue.assert_called_once_with(runtime.TARGET, ATTEMPT, job_id=JOB,
                                          job_timeout=runtime.TIMEOUT, result_ttl=600, failure_ttl=600)
    for change in (dict(serializer=None), dict(args=[ATTEMPT, "extra"]), dict(kwargs={"side": "K"}),
                   dict(func_name="other"), dict(timeout=999), dict(origin="other"), dict(id=str(uuid4())),
                   dict(retries_left=1), dict(webhooks=["extra"]), dict(_failure_callback_name="other")):
        with pytest.raises(RuntimeError):
            dispatch.take(job(**change))
        assert dispatch.pending == ticket
    accepted = job()
    assert dispatch.take(accepted) == (accepted, ticket, dispatch)
    with pytest.raises(RuntimeError):
        dispatch.take(accepted)


def test_lost_enqueue_acknowledgement_holds_the_operation(monkeypatch):
    ticket = dict(id=ATTEMPT, job_id=JOB)
    sessions = SimpleNamespace(begin=lambda: nullcontext(Mock()))
    queue, hold = Mock(), Mock()
    dispatch = runtime.Dispatch(sessions, LAUNCH, queue, "worker")
    monkeypatch.setattr(worker, "reserve", Mock(side_effect=[ticket, None]))
    monkeypatch.setattr(worker, "_bound", Mock())
    monkeypatch.setattr(worker, "hold", hold)
    queue.enqueue.side_effect = TimeoutError
    with pytest.raises(TimeoutError):
        dispatch.dispatch()
    dispatch.dispatch()
    assert dispatch.pending is None
    queue.enqueue.assert_called_once()
    hold.assert_called_once_with(sessions, LAUNCH, ticket)


def test_hold_cannot_finish_a_different_lease_or_rewrite_completion(monkeypatch):
    db, finish = Mock(), Mock()
    sessions = SimpleNamespace(begin=lambda: nullcontext(db))
    ticket = dict(id=ATTEMPT, job_id=JOB, lease="owner")
    current = dict(ticket, generation=LAUNCH["generation"], status="running")
    read = Mock()
    monkeypatch.setattr(worker, "one", read)
    monkeypatch.setattr(store, "finish", finish)
    for change in (dict(lease="other"), dict(generation="other"), dict(status="completed"), dict(job_id="other")):
        read.return_value = {**current, **change}
        worker.hold(sessions, LAUNCH, ticket)
        finish.assert_not_called()
    read.return_value = current
    worker.hold(sessions, LAUNCH, ticket)
    finish.assert_called_once_with(db, ATTEMPT, "held")


def test_cancelling_retains_heartbeat_past_30_seconds_until_settlement(monkeypatch):
    db, stop, finish = Mock(), Mock(), Mock()
    sessions = SimpleNamespace(begin=lambda: nullcontext(db))
    ticket = dict(id=ATTEMPT, job_id=JOB, lease="owner", until=time.monotonic() + 120)
    row = dict(id=ATTEMPT, job_id=JOB, status="cancelling", lease="owner", granted=True,
               study_id=STUDY, workspace_id=LAUNCH["workspace_id"], generation=LAUNCH["generation"],
               app_head=LAUNCH["app_head"], release=RELEASE, stage="original", previous_id=None,
               request_key=REQUEST, version=1, request_sha256=FINGERPRINT, within_budget=True)
    elapsed = last_heartbeat = 0

    def wait(seconds):
        nonlocal elapsed
        elapsed += seconds
        return elapsed >= 40

    def heartbeat(query, params):
        nonlocal last_heartbeat
        assert "SET heartbeat_at=clock_timestamp()" in str(query)
        assert params == {"id": ATTEMPT}
        last_heartbeat = elapsed

    stop.wait.side_effect = wait
    db.execute.side_effect = heartbeat
    monkeypatch.setattr(worker, "one", lambda *a, **kw: dict(row, observed=elapsed - last_heartbeat < 30))
    monkeypatch.setattr(store, "finish", finish)
    interrupted = Event()
    worker._observe(sessions, LAUNCH, ticket, stop, interrupted)
    assert interrupted.is_set() and elapsed == 40 and last_heartbeat == 38
    finish.assert_not_called()
    with pytest.raises(service.Conflict):
        worker._checkpoint(db, LAUNCH, dict(ticket, lease="withdrawn"), interrupted)
    finish.assert_not_called()
    assert worker._checkpoint(db, LAUNCH, ticket, interrupted) is None
    finish.assert_called_once_with(db, ATTEMPT, "cancelled")


@pytest.mark.parametrize("failure", ["cancel", "timeout", "publication"])
def test_active_cancellation_waits_for_settlement_ambiguous_failure_held(monkeypatch, failure):
    db = Mock()
    sessions = SimpleNamespace(begin=lambda: nullcontext(db))
    ticket = dict(id=ATTEMPT, job_id=JOB)
    dispatch = runtime.Dispatch(sessions, LAUNCH, Mock(), "worker")
    row = dict(id=ATTEMPT, stage="original", parent_id=None, status="queued")
    monkeypatch.setattr(worker, "_bound", lambda *_, **kwargs: row)
    observer = Mock(is_alive=lambda: False)
    monkeypatch.setattr(worker, "threading", SimpleNamespace(Event=Event, Thread=Mock(return_value=observer)))
    finish, publish, hold = Mock(), Mock(), Mock()
    monkeypatch.setattr(store, "finish", finish)
    monkeypatch.setattr(store, "publish", publish)
    monkeypatch.setattr(store, "record", Mock())
    monkeypatch.setattr(worker, "hold", hold)
    from veriforge.vivado import rehearsal
    monkeypatch.setattr(rehearsal, "stage", lambda stage, _: {stage: b"double"})

    def settle(selection):
        assert selection == "original"
        finish.assert_not_called()
        if failure == "timeout":
            raise TimeoutError
        if failure == "cancel":
            row["status"] = "cancelling"
        return {}

    simulate = Mock(side_effect=settle)
    monkeypatch.setattr(transport, "simulate", simulate)
    if failure == "publication":
        publish.side_effect = OSError("persistence unavailable")
    accepted = job()
    monkeypatch.setattr(rq, "get_current_job", lambda: accepted)
    assert runtime.deliver(ATTEMPT) == {"accepted": False}
    simulate.assert_not_called()
    monkeypatch.setattr(runtime._delivery, "handoff", (accepted, ticket, dispatch), raising=False)
    assert runtime.deliver(ATTEMPT) == {"accepted": False}
    simulate.assert_called_once()
    observer.join.assert_called_once()
    assert publish.call_count == (1 if failure == "publication" else 0)
    if failure == "cancel":
        finish.assert_called_once_with(db, ATTEMPT, "cancelled")
        hold.assert_not_called()
    else:
        finish.assert_not_called()
        hold.assert_called_once_with(sessions, LAUNCH, ticket)
