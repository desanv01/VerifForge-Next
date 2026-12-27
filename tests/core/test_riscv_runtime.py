"""Synthetic SQL outbox, fault and publication checks. No broker or engineering tools."""
import time
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from veriforge.core import riscv_runtime as runtime, riscv_store as store, riscv_profile as profile
from veriforge.core.database import identifier, make_engine, session_factory
from veriforge.riscv import validation
from veriforge.rtl.runner import encoded, digest


@pytest.fixture
def job(tmp_path, monkeypatch):
    engine = make_engine("sqlite:///" + (tmp_path / "state.db").as_posix())
    store.metadata.create_all(engine)
    sessions = session_factory(engine)
    launch = dict(workspace_id="a"*32, generation="b"*32, profile="riscv", compute=True,
                  expires_at=int(time.time())+1200)
    monkeypatch.setattr(runtime, "current", lambda: launch)
    monkeypatch.setattr(runtime, "CONTROL", tmp_path / "session.json")
    monkeypatch.setenv("VF_RISCV_RELEASE", "sha256:" + "c"*64)
    monkeypatch.setenv("VF_RISCV_APP", "d"*40)
    with sessions.begin() as db:
        db.execute(store.slot.insert().values(id=1, version=1, workspace_id=launch["workspace_id"]))
    body = dict(revision=0, preview_sha256=digest(encoded(profile.reviewed(launch, 0))))
    with sessions.begin() as db:
        key = store.authorize(db, launch, None, body, identifier(), lambda: None)
    yield SimpleNamespace(key=key, sessions=sessions, root=tmp_path, launch=launch, body=body)
    engine.dispose()


def _read(job):
    with job.sessions() as db:
        return store.get(db, job.key), store.ordered(db, job.key)


def _execute(job, simulate):
    return runtime.execute(job.key, sessions=job.sessions, simulate=simulate, root=job.root)


def test_outbox_lost_ack_and_no_redispatch_after_claim(job):
    calls = []

    def enqueue(target, key, **options):
        assert target == runtime.TARGET and options["job_timeout"] == 660
        calls.append(key)
        if len(calls) == 1:
            raise ConnectionError("acknowledgement lost")
    queue = SimpleNamespace(enqueue=enqueue)
    runtime.reconcile_once(job.sessions, queue)
    assert _read(job)[0]["dispatch_error"] == "ConnectionError"
    runtime.reconcile_once(job.sessions, queue)
    assert _read(job)[0]["dispatch_error"] is None

    def timeout(case, **kw):
        assert case == "control"
        assert not _execute(job, timeout)["accepted"]
        runtime.reconcile_once(job.sessions, queue)
        raise TimeoutError("synthetic")
    assert not _execute(job, timeout)["accepted"]
    assert not _execute(job, timeout)["accepted"]
    assert calls == [job.key, job.key]
    row, slots = _read(job)
    assert row["status"] == "timed_out" and row["outcome"] == "inconclusive"
    assert row["lease"] is None and slots[0]["status"] == "failed"
    assert all(item["status"] == "skipped" for item in slots[1:])


@pytest.mark.parametrize("failure", ["cancel", "stale", "revoked"])
def test_late_or_lost_lease_never_publishes(job, failure):
    def simulate(case, *, cancel_event, **kw):
        if failure == "cancel":
            with job.sessions.begin() as db:
                store.authorize(db, job.launch, job.key, {**job.body, "revision": 3}, identifier(), lambda: None)
        elif failure == "stale":
            with job.sessions.begin() as db:
                db.execute(store.jobs.update().values(heartbeat_at=store.clock(db)-60))
            runtime.reconcile_once(job.sessions)
        else:
            job.launch["generation"] = "f"*32
        assert cancel_event.is_set()
        raise InterruptedError()
    assert not _execute(job, simulate)["accepted"]
    row, _ = _read(job)
    assert row["status"] == ("cancelled" if failure == "cancel" else "interrupted")
    assert row["outcome"] == "inconclusive"
    with job.sessions() as db:
        assert db.scalar(select(store.versions)) is None
        assert db.scalar(select(store.artifacts)) is None


def test_failure_diagnostics_and_interrupted_publication(job, monkeypatch):
    from veriforge.core import riscv_evidence as evidence

    def failed(files, case, *, attempt_id, **kw):
        return dict(case=case, attempt_id=attempt_id, native_attempt_id="synthetic",
                    accepted=False, reason="build failure", verdict="build_error", parent_attempt_id=None)
    monkeypatch.setattr(validation, "verify_case", failed)
    assert not _execute(job, lambda *a, **kw: {"result.json": b"{}"})["accepted"]
    with job.sessions() as db:
        view, data = evidence.read(db, job.key, job.root, required=True)
        assert view["status"] == "failed" and view["outcome"] == "inconclusive"
        assert view["reason"] == "build failure"
        assert set(data) == {"control/result.json", "report.json", "manifest.json", "export.zip"}


def test_failure_after_rename_cannot_expose_partial_version(job, monkeypatch):
    def failed(files, case, *, attempt_id, **kw):
        return dict(case=case, attempt_id=attempt_id, native_attempt_id="synthetic",
                    accepted=False, reason="build failure", verdict="build_error", parent_attempt_id=None)

    def interrupt(*args):
        raise OSError("synthetic publication interruption")

    monkeypatch.setattr(validation, "verify_case", failed)
    monkeypatch.setattr(store, "register", interrupt)
    assert not _execute(job, lambda *a, **kw: {"result.json": b"{}"})["accepted"]
    assert (job.root / job.key / "export.zip").exists()
    row, _ = _read(job)
    assert row["status"] == "failed" and row["outcome"] == "inconclusive"
    with job.sessions() as db:
        assert db.scalar(select(store.versions)) is None
        assert db.scalar(select(store.artifacts)) is None


def test_wrong_generation_and_invalid_delivery(job):
    assert not any(runtime.valid_job(v) for v in ([], None, True, "job", "../", "0"*32, identifier().upper()))
    job.launch["generation"] = "f"*32
    assert not _execute(job, None)["accepted"]
    runtime.reconcile_once(job.sessions)
    assert _read(job)[0]["status"] == "interrupted"
