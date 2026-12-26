"""Private grant lifecycle tests with isolated SQLite, no credentials or provider I/O."""
import json

import pytest
from sqlalchemy import select

from veriforge.core import database, fifo_execution, fifo_runtime, guided, guided_owner, guided_store as db, service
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
    monkeypatch.setenv("VF_GUIDED_APP", "d" * 40)
    launch = dict(compute=True, expires_at=5000, workspace_id="ws", generation="first")
    monkeypatch.setattr(fifo_runtime, "current", lambda: launch)
    binding = dict(mode="rehearsal", workspace_id="ws", generation="first", release=fifo_execution.release_id(),
                   app_release=db.app_release())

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
    for field in ("generation", "workspace_id", "mode", "release", "sha256", "app_release"):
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


@pytest.mark.parametrize("committed", [False, True])
def test_recovery_is_completion_only_across_session_change(slot, committed):
    private, status, auth, clock = slot
    auth["token"] = private("claim", **auth)["token"]
    private("invoke", **auth)
    receipt = flash.rehearsal_receipt(status()["preview"]["payload"])
    if committed:
        private("complete", **auth, receipt=receipt)
    guided_owner.seal()
    fifo_runtime.current()["generation"] = "second"
    with pytest.raises(ValueError):
        private("complete", **auth, generation="second", receipt=receipt)
    with pytest.raises(ValueError):
        private("recover", **auth, generation="second", receipt=receipt, original_generation="wrong")
    for _ in range(2):
        result = private("recover", **auth, generation="second", receipt=receipt, original_generation="first")
        assert result["state"] == ("accepted" if committed else "unknown")
    assert status()["receipt"] == receipt
    assert private("pending", generation="second")["call"] is None
    with pytest.raises(ValueError):
        private("invoke", **auth, generation="second")


def test_future_grant_and_silent_owner_loss(slot):
    private, status, auth, clock = slot
    clock[0] -= 1
    assert private("pending")["call"] is None and status()["state"] == "expired"
    clock[0] += 1
    with pytest.raises(ValueError):
        private("claim", **auth)


def test_invocation_timeout_projects_and_settles_unknown(slot):
    private, status, auth, clock = slot
    auth["token"] = private("claim", **auth)["token"]
    private("invoke", **auth)
    clock[0] += 100
    assert status()["held"] and status()["remaining"] == 0
    assert private("pending")["call"] is None and status()["state"] == "unknown"


def test_live_host_fence_and_d1_without_transport(slot, tmp_path, monkeypatch):
    """Only database admissions. No sender, credential, network or provider response."""
    monkeypatch.setattr(db, "AUTHORITY", tmp_path)
    monkeypatch.setenv("VF_GUIDED_MODE", "live")
    launch = fifo_runtime.current()
    sessions = database.session_factory(database.make_engine())
    with sessions.begin() as session:
        session.execute(db.slot.update().values(mode="live"))
        session.execute(db.calls.update().values(state="cancelled"))

    def apply(action, key, **body):
        with sessions.begin() as session:
            db.fence(session)
            return guided.change(session, launch, action, key, body, database.identifier(), ready=lambda: None)

    def reserve(question):
        key = apply("create", None, project_id="fifo_reset_bug", revision=0, question=question)
        preview = apply("preview", key, revision=1, round=1)
        return apply("calls", key, revision=1, round=1, sha256=preview["sha256"])

    with pytest.raises(ValueError):
        reserve("Does the reset work?")
    first = tmp_path / "1.json"
    first.write_text('{"workspace":"foreign"}')
    with pytest.raises(service.Conflict):
        reserve(guided_context.D1_QUESTION)
    with sessions() as session:
        assert db.status(session) == {"mode": "live", "remaining": 0, "held": True}
    empty = tmp_path / "unreserved"
    empty.mkdir()
    monkeypatch.setattr(db, "AUTHORITY", empty)
    reserve(guided_context.D1_QUESTION)
    private = slot[0]
    current = private("pending", mode="live")["call"]
    (empty / "1.json").write_bytes(b"{")
    with pytest.raises(ValueError):
        private("claim", mode="live", call_id=current["id"], sha256=current["sha256"])
    with pytest.raises(ValueError):
        private("pending", mode="live")


def test_host_ledger_requires_exact_acknowledgment(slot, tmp_path, monkeypatch):
    """Exercise only the read projection, with synthetic local fixture files."""
    monkeypatch.setattr(db, "AUTHORITY", tmp_path)
    launch = fifo_runtime.current()
    inv = dict(id="study", workspace_id="ws", app_release=db.app_release(), release_id=fifo_execution.release_id())
    call = dict(id="test1", state="invoked", generation="first", sha256="a" * 64)
    record = dict(workspace="ws", release=db.app_release(), generation="first", investigation="study",
                  call="test1", round=1, sha256=call["sha256"])
    invoked = {1: (call, inv)}
    assert not db._aligned(invoked, launch)
    (tmp_path / "1.json").write_text(json.dumps(record))
    assert db._aligned(invoked, launch)
    call["state"] = "accepted"
    assert not db._aligned(invoked, launch)
    (tmp_path / "accepted.json").write_text(json.dumps(record))
    assert db._aligned(invoked, launch)
    assert not db._aligned(invoked, {**launch, "workspace_id": "elsewhere"})
    launch["generation"] = "second"
    assert db._aligned(invoked, launch)
    followup = dict(id="test2", state="invoked", generation="second", sha256="b" * 64)
    invoked[2] = (followup, inv)
    assert not db._aligned(invoked, launch)
    (tmp_path / "2.json").write_text(json.dumps({**record, "round": 2, "call": "test2",
                                               "generation": "second", "sha256": followup["sha256"]}))
    assert db._aligned(invoked, launch)
    with monkeypatch.context() as wrong_app:
        wrong_app.setenv("VF_GUIDED_APP", "e" * 40)
        assert not db._aligned(invoked, launch)
