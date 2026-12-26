"""Private grant lifecycle tests with isolated SQLite, no credentials or provider I/O."""
import pytest
from sqlalchemy import select

from veriforge.core import database, fifo_execution, fifo_runtime, guided, guided_owner, guided_store as db
from veriforge.planner import flash, guided_context


@pytest.fixture
def slot(monkeypatch):
    engine = database.make_engine("sqlite://")
    db.metadata.create_all(engine)
    sessions = database.session_factory(engine)
    with sessions.begin() as session:
        session.execute(db.slot.insert().values(id=1, version=1, mode="rehearsal"))
    clock = [1000]
    monkeypatch.setattr(db, "now", lambda: clock[0])
    monkeypatch.setattr(database, "make_engine", lambda: engine)
    monkeypatch.setenv("VF_GUIDED_MODE", "rehearsal")
    monkeypatch.setenv("VF_FIFO_RELEASE", "sha256:" + "c" * 64)
    launch = dict(compute=True, expires_at=5000, workspace_id="ws", generation="first")
    monkeypatch.setattr(fifo_runtime, "current", lambda: launch)
    binding = dict(mode="rehearsal", workspace_id="ws", generation="first", release=fifo_execution.release_id())

    def private(action, **fields):
        with sessions.begin() as session:
            return guided_owner.process(session, {**binding, "action": action, **fields})

    def status():
        with sessions() as session:
            call = session.execute(select(db.calls)).mappings().one()
            return {**db.status(session), **call}

    def approve(action, key, **body):
        with sessions.begin() as session:
            db.fence(session)
            return guided.change(session, launch, action, key, body, database.identifier(), ready=lambda: None)

    question = "Does reset clear a nonempty FIFO?"
    key = approve("create", None, project_id="fifo_reset_bug", revision=0, question=question)
    approve("calls", key, revision=1, round=1, sha256=guided_context.preview(question)["sha256"])
    call = private("pending")["call"]
    auth = dict(call_id=call["id"], sha256=call["sha256"])
    yield private, status, auth, clock
    engine.dispose()


@pytest.mark.parametrize("phase,expected", [("pending", "cancelled"), ("claimed", "cancelled"), ("invoked", "unknown")])
def test_seal_never_restores_grants(slot, phase, expected):
    private, status, auth, clock = slot
    if phase != "pending":
        auth["token"] = private("claim", **auth)["token"]
    if phase == "invoked":
        private("invoke", **auth)
    assert guided_owner.seal() == 1
    assert guided_owner.seal() == 0
    assert status()["state"] == expected
    assert status()["held"] is (expected == "unknown")
    assert private("pending")["call"] is None
    with pytest.raises(ValueError):
        private("claim" if phase == "pending" else "invoke", **auth)


def test_expiry_and_wrong_binding(slot):
    private, status, auth, clock = slot
    for field in ("generation", "workspace_id", "mode", "release", "sha256"):
        with pytest.raises(ValueError):
            private("claim", **{**auth, field: "other"})
    auth["token"] = private("claim", **auth)["token"]
    clock[0] += 300
    assert private("invoke", **auth) == {"ok": False, "error": "expired"}
    assert status()["state"] == "expired" and status()["remaining"] == 2


def test_private_receipt_and_late_reply(slot):
    private, status, auth, clock = slot
    auth["token"] = private("claim", **auth)["token"]
    private("invoke", **auth)
    receipt = flash.rehearsal_receipt(status()["preview"]["payload"])
    with pytest.raises(ValueError):
        private("complete", **auth, receipt={**receipt, "request_sha256": "0" * 64})
    clock[0] += 101
    assert not private("active", **auth)["active"]
    assert private("complete", **auth, receipt=receipt)["state"] == "unknown"
    assert status()["receipt"] == receipt and status()["held"]


def test_abort_and_unapproved_publication(slot):
    private, status, auth, clock = slot
    auth["token"] = private("claim", **auth)["token"]
    receipt = flash.rehearsal_receipt(status()["preview"]["payload"])
    with pytest.raises(ValueError):
        private("complete", **auth, receipt=receipt)
    assert private("abort", **auth)["state"] == "cancelled"
    assert status()["remaining"] == 2
    with pytest.raises(ValueError):
        private("invoke", **auth)


def test_mode_pin_and_deadline(slot, monkeypatch):
    private, status, auth, clock = slot
    monkeypatch.setenv("VF_GUIDED_MODE", "live")
    with pytest.raises(RuntimeError):
        private("pending")
    monkeypatch.setenv("VF_GUIDED_MODE", "rehearsal")
    clock[0] += 301
    assert private("pending")["call"] is None
    assert status()["state"] == "expired"


def test_failed_publication_rolls_back_and_cannot_invoke_again(slot, monkeypatch):
    private, status, auth, clock = slot
    auth["token"] = private("claim", **auth)["token"]
    private("invoke", **auth)
    receipt = flash.rehearsal_receipt(status()["preview"]["payload"])

    def interrupt(*args, **kwargs):
        raise RuntimeError("synthetic interruption")

    with monkeypatch.context() as scoped:
        scoped.setattr(guided, "propose", interrupt)
        with pytest.raises(RuntimeError, match="synthetic interruption"):
            private("complete", **auth, receipt=receipt)
    assert status()["state"] == "invoked" and status()["receipt"] is None
    with pytest.raises(ValueError):
        private("invoke", **auth)
    assert private("complete", **auth, receipt=receipt)["state"] == "accepted"
    assert status()["remaining"] == 1
