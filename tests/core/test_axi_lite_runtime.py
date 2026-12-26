"""Synthetic local execution and recovery. No broker, containers or native tools."""
from datetime import timedelta
from hashlib import sha256
import json
import time
from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy import select

from veriforge.contracts import AttemptResult
from veriforge.core import axi_lite_execution as live, axi_lite_runtime as runtime
from veriforge.core import artifacts, axi_lite_profile as profile, axi_lite_transport, repair_jobs, service
from veriforge.core.catalog import seed_catalog
from veriforge.core.database import Attempt, Base, Dispatch, EvidenceExport, RunEvent, make_engine, now, session_factory


@pytest.fixture
def grant(monkeypatch, tmp_path):
    control, health = tmp_path / "session.json", tmp_path / ".axi_lite-ready"
    monkeypatch.setattr(runtime, "CONTROL", control)
    monkeypatch.setattr(runtime, "HEALTH", health)
    release = "sha256:" + "c" * 64
    monkeypatch.setenv("VF_AXI_LITE_RELEASE", release)
    launch = dict(profile="axi_lite", compute=True, generation="synthetic", workspace_id="workspace",
                  expires_at=int(time.time()) + 3000)

    def configure(**updates):
        raw = json.dumps({**launch, **updates}).encode()
        control.write_bytes(raw)
        monkeypatch.setenv("VF_SESSION_SHA256", sha256(raw).hexdigest())
        health.write_text(json.dumps(dict(timestamp=time.time(), generation=launch["generation"], release=release,
                                          worker=True, queue=True, simulator=True, export=True)))

    configure()
    return configure


def test_current_profile_heartbeat_generation_and_headroom(grant):
    assert runtime.control() == "RUNNING"
    policy = runtime.policy()
    assert policy.max_wall_seconds == 2100 and policy.max_total_cycles == 204
    assert policy.max_cases == 7 and policy.max_reserved_artifact_bytes == 28 * 2**20
    grant(generation="another")
    assert runtime.control() == "STOPPED"
    grant(profile="arithmetic")
    assert not runtime.enabled()
    grant(expires_at=int(time.time()) + 90)
    assert not runtime.headroom(runtime.current(), "attempt") and runtime.headroom(runtime.current(), "export")
    grant(expires_at=int(time.time()) - 1)
    assert not runtime.enabled()
    grant(compute=False)
    assert runtime.policy() == repair_jobs.RepairPolicy()
    grant()
    runtime.CONTROL.write_bytes(b"{}")
    assert not runtime.enabled()


@pytest.fixture
def pending(grant, tmp_path, monkeypatch):
    # A ready heartbeat is supplied offline. No native simulation is launched.
    monkeypatch.setattr(runtime, "readiness", lambda: dict(worker=True, queue=True, simulator=True, export=True))
    engine = make_engine("sqlite:///" + (tmp_path / "state.db").as_posix())
    Base.metadata.create_all(engine)
    sessions = session_factory(engine)
    with sessions.begin() as db:
        seed_catalog(db)
        plan = profile.preset()
        row = service.create_campaign(db, plan.fixture_id, plan.model_dump(mode="json"), str(uuid4()),
                                      adapter_id=plan.adapter)
        live.draft(db, row)
        service.start(db, row.id)
        live.admit(db, row, runtime.current(), root=tmp_path)
        db.flush()
        key = db.scalar(select(Attempt.id))
    yield sessions, key
    engine.dispose()


def test_only_unsent_intents_are_retried_and_expired_claim_is_fenced(pending, tmp_path):
    sessions, key = pending
    broker = Mock()
    broker.enqueue.side_effect = [OSError("private connection details"), None]
    runtime.dispatch_pending(sessions, broker)
    with sessions() as db:
        intent = db.get(Dispatch, key)
        assert intent.error == "OSError" and intent.sent_at is None
    runtime.dispatch_pending(sessions, broker)
    with sessions.begin() as db:
        intent = db.get(Dispatch, key)
        assert intent.sent_at and not intent.error
        intent.sent_at = now() - timedelta(seconds=90)
    runtime.dispatch_pending(sessions, broker)
    assert broker.enqueue.call_count == 2
    with sessions.begin() as db:
        service.claim(db, key)
        db.get(Attempt, key).heartbeat_at = now() - timedelta(seconds=60)
    with sessions.begin() as db:
        assert service.recover_stale(db, stale_seconds=45) == 1
    runner = Mock()
    assert live.execute_attempt(key, sessions=sessions, runner=runner, root=tmp_path) == {"accepted": False}
    runner.assert_not_called()
    with sessions() as db:
        assert db.get(Attempt, key).execution_status == "interrupted"


@pytest.mark.parametrize("kind", ["attempt", "export"])
@pytest.mark.parametrize("loss", ["readiness", "headroom"])
def test_consumed_delivery_fences_queued_lease_once(pending, monkeypatch, tmp_path, kind, loss):
    from tests.axi_lite.test_studies import synthetic_runner

    sessions, key = pending
    broker = Mock()
    monkeypatch.setattr(runtime, "worker_sessions", lambda: sessions)
    if kind == "export":
        assert live.execute_attempt(key, runner=synthetic_runner, sessions=sessions, root=tmp_path)["accepted"]
        with sessions.begin() as db:
            job = artifacts.request_export(db, key, str(uuid4()))
            live.admit_export(db, job, runtime.current(), root=tmp_path)
            key = job.id
    runtime.dispatch_pending(sessions, broker)
    enqueue = broker.enqueue if kind == "attempt" else broker.enqueue_export
    enqueue.assert_called_once_with(key)
    with sessions() as db:
        intent = db.get(Dispatch if kind == "attempt" else EvidenceExport, key)
        assert intent.sent_at
        lease = db.get(Attempt if kind == "attempt" else EvidenceExport, key).lease

    effect = Mock()
    monkeypatch.setattr(axi_lite_transport, "simulate", effect)
    monkeypatch.setattr(artifacts, "execute_export", effect)
    with monkeypatch.context() as outage:
        if loss == "readiness":
            flags = runtime.readiness()
            flags["simulator" if kind == "attempt" else "export"] = False
            outage.setattr(runtime, "readiness", lambda: flags)
        else:
            outage.setattr(runtime, "_worker_deadline", time.monotonic() + runtime.TIMEOUT[kind] - 1)
        assert runtime.deliver(kind, key) == {"accepted": False}
    runtime.dispatch_pending(sessions, broker)
    assert runtime.deliver(kind, key) == {"accepted": False}
    effect.assert_not_called()
    enqueue.assert_called_once_with(key)
    with sessions() as db:
        if kind == "attempt":
            result, campaign = live.attempt(db, key)
            assert result.execution_status == campaign.execution_status == "interrupted"
            assert result.result is None and campaign.verdict is None
            assert live.event(db, campaign, "attempt.interrupted")["attempt_id"] == key
            assert not live.event(db, campaign, "attempt.running")
        else:
            result = live.export(db, key)
            assert result.status == "failed" and result.error_type == "ClaimUnavailable"
            assert result.started_at is None and result.sha256 is None
        assert result.lease != lease and result.finished_at is not None


@pytest.mark.parametrize("failure", ["build_error", "timeout", "resource_limit", "revoked", "orphan"])
def test_failed_effect_never_becomes_a_checked_publication(pending, tmp_path, failure):
    sessions, key = pending
    directory = tmp_path / key
    if failure == "orphan":
        directory.mkdir()
        (directory / "result.json").write_bytes(b"orphan")

    def fail(plan, output, **kwargs):
        if failure == "revoked":
            runtime.CONTROL.write_bytes(b"{}")
            raise InterruptedError
        return AttemptResult(attempt_id="attempt-" + uuid4().hex, experiment_id=plan.experiment_id,
                             verdict=failure, execution_status="completed", uncertainties=("private paths",))

    runner = Mock(side_effect=fail)
    live.execute_attempt(key, sessions=sessions, runner=runner, root=tmp_path)
    with sessions() as db:
        row = db.get(Attempt, key)
        assert not db.scalar(select(RunEvent.id).where(RunEvent.kind == "axi_lite.published"))
        with pytest.raises(service.Conflict):
            live.published(db, key, root=tmp_path)
        if failure == "orphan":
            runner.assert_not_called()
            assert row.execution_status == "infrastructure_error"
            assert (directory / "result.json").read_bytes() == b"orphan"
        elif failure == "revoked":
            assert row.execution_status == "cancelled" and row.result is None
        else:
            assert row.verdict == failure and row.execution_status == "completed"
            assert "private paths" not in json.dumps(row.result)
