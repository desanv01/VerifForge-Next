"""Single-thread fault injection. No Redis connections, service or simulator."""
from hashlib import sha256
import json
from types import SimpleNamespace
import time

import pytest
from sqlalchemy import select, text

from veriforge.core import firmware_profile as profile, firmware_runtime as runtime
from veriforge.core import firmware_store as store
from veriforge.core.database import identifier, make_engine, session_factory
from veriforge.rtl.runner import digest, encoded


@pytest.fixture
def desk(tmp_path, monkeypatch):
    engine = make_engine("sqlite:///" + (tmp_path / "dispatch.db").as_posix())
    store.metadata.create_all(engine)
    sessions = session_factory(engine)
    launch = dict(workspace_id="a"*32, generation="b"*32, profile="firmware", compute=True,
                  expires_at=int(time.time())+1200)
    monkeypatch.setattr(runtime, "current", lambda: launch)
    monkeypatch.setattr(runtime, "CONTROL", tmp_path / "session.json")
    monkeypatch.setenv("VF_FIRMWARE_RELEASE", "sha256:" + "c"*64)
    monkeypatch.setenv("VF_FIRMWARE_APP", "d"*40)
    with sessions.begin() as db:
        db.execute(store.slot.insert().values(id=1, version=1, workspace_id=launch["workspace_id"]))

    def approve(revision):
        body = dict(operation="reproduce", revision=revision, preview_sha256=digest(encoded(profile.reviewed(launch, revision))))
        with sessions.begin() as db:
            return store.authorize(db, launch, None, body, identifier(), lambda: None)

    def cancel(key):
        with sessions.begin() as db:
            db.execute(text("PRAGMA busy_timeout=5"))
            body = dict(revision=store.revision(db, key), preview_sha256=store.get(db, key)["preview_sha256"])
            store.authorize(db, launch, key, body, identifier(), lambda: None)

    def read(key):
        with sessions() as db:
            return store.get(db, key)

    yield SimpleNamespace(sessions=sessions, approve=approve, cancel=cancel, read=read)
    engine.dispose()


def test_dispatch_connection_has_short_read_timeout_and_no_retries():
    # Queue construction is lazy. Inspect the dedicated pool without connecting.
    queue = runtime._dispatch_queue()
    try:
        opts = queue.connection.connection_pool.connection_kwargs
        assert opts["socket_timeout"] == 2
        assert opts["retry"].get_retries() == 0
    finally:
        queue.connection.close()


@pytest.mark.parametrize("lost", [False, True])
def test_broker_stall_does_not_fence_cancellation_or_revive_job(desk, lost):
    key = desk.approve(0)
    accepted = []

    def enqueue(target, ident, **kw):
        # Broker accepted the payload. Before any acknowledgement, a second
        # connection must be able to take the fence, cancel and settle it.
        accepted.append(ident)
        desk.cancel(key)
        runtime.reconcile_once(desk.sessions)
        if lost:
            raise TimeoutError("broker stopped responding")

    runtime.reconcile_once(desk.sessions, SimpleNamespace(enqueue=enqueue))
    assert accepted == [key]
    row = desk.read(key)
    assert row["status"] == "cancelled"
    assert row["sent_at"] is row["dispatch_error"] is None


def test_lost_ack_cannot_overwrite_a_claim(desk):
    key, token = desk.approve(0), identifier()

    def enqueue(target, ident, **kw):
        with desk.sessions.begin() as db:
            db.execute(text("PRAGMA busy_timeout=5"))
            store.fence(db)
            now = store.clock(db)
            db.execute(store.jobs.update().where(store.jobs.c.id == ident).values(
                status="running", lease=token, heartbeat_at=now, sent_at=now))
        raise TimeoutError("worker received the job before the broker replied")

    runtime.reconcile_once(desk.sessions, SimpleNamespace(enqueue=enqueue))
    row = desk.read(key)
    assert row["status"] == "running" and row["lease"] == token
    assert row["dispatch_error"] is None


def test_cancel_waits_for_reap_then_fresh_approval_dispatches_once(desk):
    key, token = desk.approve(0), identifier()
    with desk.sessions.begin() as db:
        now = store.clock(db)
        db.execute(store.jobs.update().values(status="running", lease=token, heartbeat_at=now, sent_at=now))
    lease = runtime.Lease(desk.sessions, desk.read(key), token, now)
    desk.cancel(key)
    lease.fail(InterruptedError(), await_idle=True)
    assert desk.read(key)["lease"] is None

    runtime.reconcile_once(desk.sessions, idle=lambda: False)
    assert desk.read(key)["status"] == "cancelling"
    runtime.reconcile_once(desk.sessions, idle=lambda: True)
    assert desk.read(key)["status"] == "cancelled"
    fresh = desk.approve(1)
    enqueued = []
    queue = SimpleNamespace(enqueue=lambda *args, **kw: enqueued.append((args, kw["job_timeout"])))
    runtime.reconcile_once(desk.sessions, queue, idle=lambda: False)
    assert not enqueued and desk.read(fresh)["sent_at"] is None
    for _ in range(2):
        runtime.reconcile_once(desk.sessions, queue, idle=lambda: True)
    assert enqueued == [((runtime.TARGET, fresh), 480)]


@pytest.mark.parametrize("expiry", ["deadline", "stale", "withdrawn"])
def test_stale_or_expired_attempt_cannot_publish_or_run_again(desk, monkeypatch, expiry):
    key, token = desk.approve(0), identifier()
    with desk.sessions.begin() as db:
        now = store.clock(db)
        db.execute(store.jobs.update().values(status="running", lease=token, heartbeat_at=now, sent_at=now))
    job = desk.read(key)
    lease = runtime.Lease(desk.sessions, job, token, now)
    if expiry == "withdrawn":
        launch = dict(runtime.current(), generation="f"*32)
        monkeypatch.setattr(runtime, "current", lambda: launch)
    else:
        at = job["deadline"] if expiry == "deadline" else now + runtime.STALE
        monkeypatch.setattr(store, "clock", lambda db: at)
    runtime.reconcile_once(desk.sessions)
    assert lease.is_set()
    lease.fail(TimeoutError())
    row = desk.read(key)
    assert row["lease"] is None and row["heartbeat_at"] is None
    assert row["status"] == ("timed_out" if expiry == "deadline" else "interrupted")
    assert row["outcome"] == "inconclusive"
    assert not runtime.execute(key, sessions=desk.sessions, simulate=pytest.fail)["accepted"]


def test_drain_and_withdrawn_access_block_approval(desk, monkeypatch):
    from veriforge.core.service import Conflict

    runtime.CONTROL.with_name("drain").touch()
    with pytest.raises(Conflict, match="draining"):
        desk.approve(0)
    runtime.CONTROL.with_name("drain").unlink()
    monkeypatch.setattr(runtime, "current", lambda: {"compute": False})
    with pytest.raises(Conflict, match="workspace"):
        desk.approve(0)


@pytest.mark.parametrize("fault", [
    "absent", "kind", "key", "bad_key", "hash", "revision", "clock", "case", "reason", "duplicate", "attempt",
])
def test_claim_requires_the_exact_durable_approval(desk, tmp_path, fault):
    key = desk.approve(0)
    with desk.sessions.begin() as db:
        job = store.get(db, key)
        event = db.execute(select(store.events)).one()
        identities = [dict(name=c["name"], campaign_id=c["campaign_id"], attempt_id=c["attempt_id"],
                           parent_attempt_id=None) for c in store.ordered(db, key)]
        body = dict(operation="reproduce", revision=0, preview_sha256=job["preview_sha256"])
        expected = dict(kind="approved", revision=1, request_key=event.request_key, body=body, job_id=key,
                        created_at=job["created_at"], cases=identities, workspace_id="a"*32, generation="b"*32,
                        release_id="sha256:" + "c"*64, app_release="d"*40)
        assert event.request_hash == sha256(json.dumps(expected, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        if fault == "absent":
            db.execute(store.events.delete())
        elif fault == "duplicate":
            store.emit(db, key, "approved", request_key=identifier(), request_hash=event.request_hash)
        elif fault == "attempt":
            db.execute(store.cases.update().where(store.cases.c.name == "control").values(attempt_id=identifier()))
        else:
            change = {"kind": dict(kind="claimed"), "key": dict(request_key="alternate-key"),
                      "bad_key": dict(request_key=" "), "hash": dict(request_hash="0"*64),
                      "revision": dict(revision=2), "clock": dict(created_at=event.created_at+1),
                      "case": dict(name="bad"), "reason": dict(reason="forged")}[fault]
            db.execute(store.events.update().values(**change))

    calls = []
    for _ in range(2):
        assert not runtime.execute(key, sessions=desk.sessions, root=tmp_path,
                                   simulate=lambda name, **kw: calls.append(name))["accepted"]
    assert not calls
    with desk.sessions() as db:
        finished = store.get(db, key)
        assert finished["status"] == "failed" and finished["outcome"] == "inconclusive"
        assert finished["lease"] is finished["heartbeat_at"] is store.active_id(db) is None
        assert all(c["status"] == "skipped" for c in store.ordered(db, key))
        assert db.scalar(select(store.versions)) is None
        assert db.scalar(select(store.artifacts)) is None
        assert store.timeline(db, key)[-1]["kind"] == "failed"
