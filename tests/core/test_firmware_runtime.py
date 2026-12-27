"""Offline lease and recovery tests. The simulator and case verifier are synthetic."""
import json
import time
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import select

from veriforge.core import firmware_evidence as evidence, firmware_runtime as runtime
from veriforge.core import firmware_store as store, firmware_transport as transport, service
from veriforge.core.database import make_engine, session_factory
from veriforge.firmware import study, validation
from veriforge.rtl.runner import digest, encoded


REPRODUCE = ("control", "bad")
VALIDATE = ("bad-recompile", "candidate", "bad-replay", "candidate-recompile", "candidate-replay")
PROGRAM = ("start.o", "independent_probe.o", "main.o", "firmware.elf", "firmware.bin", "firmware.map",
           "disassembly.txt", "elf_headers.txt")


def synthetic(case, *, cancel_event, parent, **context):
    assert not cancel_event.is_set()
    expected = None if case in REPRODUCE else "bad" if case in VALIDATE[:3] else "candidate"
    assert (json.loads(parent["local-origin.json"])["case"] if parent else None) == expected
    marker = b"synthetic bad" if case.startswith("bad") else b"synthetic control"
    return {"local-origin.json": encoded(dict(case=case, **context)),
            "logs/simulator.stderr.log": b"",
            **{name: marker + name.encode() for name in (*PROGRAM, "observation.json", "cycles.json")}}


def synthetic_summary(files, case, *, parent, **context):
    if files["local-origin.json"] != encoded(dict(case=case, **context)):
        raise ValueError("Synthetic origin mismatch")
    parent_id = json.loads(parent["local-origin.json"])["attempt_id"] if parent else None
    return dict(case=case, attempt_id=context["attempt_id"], parent_attempt_id=parent_id,
                accepted=True, execution_status="completed", provenance="verified", reason="synthetic",
                verdict="design_mismatch" if case.startswith("bad") else "pass_within_scope",
                identity=dict(checker_hash="1"*64, contract_hash="2"*64, environment_hash="3"*64),
                replay="exact" if "-" in case else "not_applicable")


class Workspace:
    def __init__(self, root, engine, launch):
        self.root, self.engine, self.launch = root, engine, launch
        self.sessions = session_factory(engine)

    def approve(self, parent=None):
        with self.sessions() as db:
            body = dict(operation="reproduce", revision=store.count(db))
            if parent:
                body.update(operation="validate", parent_job_id=parent["id"],
                            parent_version_id=parent["version_id"])
            plan = store.preview(db, self.launch, body, self.root)
        body["preview_sha256"] = digest(encoded(plan))
        with self.sessions.begin() as db:
            return store.authorize(db, self.launch, None, body, str(uuid4()), lambda: None, root=self.root)

    def execute(self, key, simulate=synthetic, **options):
        return runtime.execute(key, sessions=self.sessions, simulate=simulate, root=self.root, **options)["accepted"]

    def read(self, key, *, required=True):
        with self.sessions() as db:
            return evidence.read(db, key, self.root, required=required)

    def run(self, parent=None):
        key = self.approve(parent)
        assert self.execute(key)
        return self.read(key)[0]

    def assert_unpublished(self, key, status):
        with self.sessions() as db:
            job = store.get(db, key)
            assert job["status"] == status and job["outcome"] == "inconclusive"
            assert job["lease"] is job["heartbeat_at"] is None
            assert job["finished_at"] and store.active_id(db) is None
            for table in (store.versions, store.artifacts):
                assert not db.execute(select(table).where(table.c.job_id == key)).first()
            with pytest.raises(service.Conflict):
                evidence.read(db, key, self.root, required=True)
        assert not self.execute(key, pytest.fail)


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    engine = make_engine("sqlite:///" + (tmp_path / "state.db").as_posix())
    store.metadata.create_all(engine)
    launch = dict(workspace_id=uuid4().hex, generation=uuid4().hex, profile="firmware",
                  compute=True, expires_at=int(time.time()) + 3600)
    ws = Workspace(tmp_path / "artifacts", engine, launch)
    ws.root.mkdir()
    monkeypatch.setattr(runtime, "CONTROL", tmp_path / "session.json")
    runtime.CONTROL.write_bytes(encoded(launch))
    monkeypatch.setenv("VF_SESSION_SHA256", digest(encoded(launch)))
    monkeypatch.setenv("VF_FIRMWARE_RELEASE", "sha256:" + "c"*64)
    monkeypatch.setenv("VF_FIRMWARE_APP", "d"*40)
    monkeypatch.setattr(validation, "verify_case", synthetic_summary)
    installed = study.profile()
    monkeypatch.setattr(study, "profile", lambda: installed)
    with ws.sessions.begin() as db:
        db.execute(store.slot.insert().values(id=1, version=1, workspace_id=launch["workspace_id"]))
    try:
        yield ws
    finally:
        engine.dispose()


def test_lost_validation_ack_duplicate_delivery_and_private_checkpoint(workspace):
    ws = workspace
    a = ws.run()
    key = ws.approve(a)
    deliveries, attempts = [], []

    def enqueue(target, job_id, **kw):
        deliveries.append((target, job_id, kw))
        if len(deliveries) == 1:
            raise ConnectionError("lost acknowledgement")

    queue = SimpleNamespace(enqueue=enqueue)
    for _ in range(3):
        runtime.reconcile_once(ws.sessions, queue, idle=lambda: True)
    assert deliveries == [("veriforge.core.firmware_runtime.deliver", key,
                           dict(job_timeout=1020, result_ttl=0, failure_ttl=60))] * 2

    def simulate(case, **kwargs):
        attempts.append(case)
        assert not ws.execute(key, pytest.fail)
        runtime.reconcile_once(ws.sessions, queue)
        # A consumer mutating its copy must not affect later children or verification.
        files = synthetic(case, **kwargs)
        kwargs["parent"].clear()
        return files

    assert ws.execute(key, simulate)
    assert not ws.execute(key, pytest.fail)
    assert tuple(attempts) == VALIDATE and len(deliveries) == 2
    view, _ = ws.read(key)
    assert [e["kind"] for e in view["events"]].count("claimed") == 1
    assert view["outcome"] == "eligible" and not view["reviews"]


@pytest.mark.parametrize("fault", ["cancel", "withdrawn", "deadline", "register"])
def test_fence_survives_late_fault_and_preserves_original(workspace, monkeypatch, fault):
    ws = workspace
    a = ws.run()
    before = ws.read(a["id"])
    key = ws.approve(a)
    seal, register = evidence.Publication.seal, store.register
    injected = []

    def sealed(publication, *args):
        result = seal(publication, *args)
        if fault == "cancel":
            with ws.sessions.begin() as db:
                body = dict(revision=store.revision(db, key), preview_sha256=store.get(db, key)["preview_sha256"])
                store.authorize(db, ws.launch, key, body, str(uuid4()), lambda: None)
            injected.append("cancel")
        return result

    def registered(db, *args):
        register(db, *args)
        injected.append(fault)
        if fault == "withdrawn":
            runtime.CONTROL.write_bytes(b"{}")
        elif fault == "deadline":
            deadline = store.get(db, key)["deadline"]
            monkeypatch.setattr(store, "clock", lambda db: deadline)
        else:
            raise OSError("lost transaction after inserts")

    monkeypatch.setattr(evidence.Publication, "seal", sealed)
    monkeypatch.setattr(store, "register", registered)
    assert not ws.execute(key)
    assert injected == [fault] and (ws.root / key / "export.zip").is_file()
    status = dict(cancel="cancelled", withdrawn="interrupted", deadline="timed_out", register="failed")[fault]
    ws.assert_unpublished(key, status)
    assert ws.read(a["id"]) == before


def test_cold_revoke_does_not_resume_an_uncertain_case(workspace, monkeypatch):
    ws = workspace
    key = ws.approve()
    with ws.sessions.begin() as db:
        db.execute(store.jobs.update().values(status="running", lease=str(uuid4()), heartbeat_at=store.clock(db)))
        store.emit(db, key, "claimed")
        store.update_case(db, key, "control", "running")
    monkeypatch.setattr(runtime, "make_engine", lambda: ws.engine)
    runtime.revoke()
    runtime.revoke()
    ws.assert_unpublished(key, "interrupted")
    view, raw = ws.read(key, required=False)
    assert not raw and [c["status"] for c in view["cases"]] == ["failed", "skipped"]
    assert [e["kind"] for e in view["events"]].count("interrupted") == 1
    assert ws.run()["id"] != key


def test_busy_or_invalid_delivery_never_acquires_lease(workspace, monkeypatch):
    key = workspace.approve()
    monkeypatch.setattr(runtime, "worker_sessions", pytest.fail)
    monkeypatch.setattr(transport, "ping", pytest.fail)
    for invalid in (True, [], key.replace("-", ""), "../" + key):
        assert runtime.deliver(invalid) == {"accepted": False}
    monkeypatch.setattr(transport, "ping", lambda: False)
    assert runtime.deliver(key) == {"accepted": False}
    with workspace.sessions() as db:
        job = store.get(db, key)
        assert job["lease"] is None and job["status"] == "queued"
    assert workspace.execute(key)
