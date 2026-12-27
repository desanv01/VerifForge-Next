"""Single-thread fault injection. No Redis connections, service or simulator."""
from types import SimpleNamespace
import time
from unittest.mock import MagicMock

import pytest
from sqlalchemy import text

from veriforge.core import riscv_profile as profile, riscv_runtime as runtime
from veriforge.core import riscv_store as store, riscv_transport as transport
from veriforge.core.database import identifier, make_engine, session_factory
from veriforge.rtl.runner import digest, encoded


@pytest.fixture
def desk(tmp_path, monkeypatch):
    engine = make_engine("sqlite:///" + (tmp_path / "dispatch.db").as_posix())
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

    def approve(revision):
        body = dict(revision=revision, preview_sha256=digest(encoded(profile.reviewed(launch, revision))))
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


def test_cancel_waits_for_reap_then_fresh_approval_dispatches_once(desk, monkeypatch):
    key, token = desk.approve(0), identifier()
    with desk.sessions.begin() as db:
        now = store.clock(db)
        db.execute(store.jobs.update().values(status="running", lease=token, heartbeat_at=now, sent_at=now))
    lease = runtime.Lease(desk.sessions, desk.read(key), token, now)
    desk.cancel(key)
    lease.fail(InterruptedError(), await_idle=True)
    assert desk.read(key)["lease"] is None

    # Stub only wire I/O. The production lock/stop and pinned-identity checks
    # must reject both an occupied handler and a different simulator.
    busy, stop = MagicMock(), MagicMock()
    busy.locked.return_value, stop.is_set.return_value = True, False
    identity = dict(release="release", tools_sha256="tools", modules_sha256="modules", profile_sha256="profile")
    monkeypatch.setattr(transport, "_probe", lambda: dict(identity))
    monkeypatch.setattr(transport, "socket", MagicMock())
    monkeypatch.setattr(transport, "_send", lambda *args: None)
    monkeypatch.setattr(transport, "_receive", lambda *a, **kw: transport._availability(busy, stop))
    enqueued = []
    queue = SimpleNamespace(enqueue=lambda target, ident, **kw: enqueued.append(ident))

    def tick():
        runtime.reconcile_once(desk.sessions, queue, idle=transport.ping)

    tick()
    assert not transport.ping() and desk.read(key)["status"] == "cancelling"
    busy.locked.return_value = False
    tick()
    assert desk.read(key)["status"] == "cancelled"
    fresh = desk.approve(1)
    with monkeypatch.context() as patch:
        patch.setattr(transport, "_receive", lambda *a, **kw: dict(identity, idle=True, release="other"))
        tick()
    busy.locked.return_value = True
    tick()
    assert runtime.deliver(fresh) == {"accepted": False}
    assert not enqueued and desk.read(fresh)["sent_at"] is None
    busy.locked.return_value = False
    tick()
    tick()
    assert enqueued == [fresh]
    stop.is_set.return_value = True
    assert not transport.ping()
