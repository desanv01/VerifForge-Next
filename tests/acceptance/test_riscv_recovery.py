"""Fault injection at the RISC-V application boundaries. No broker or real simulator."""
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
from time import time
from types import SimpleNamespace
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select

from veriforge.api.riscv_workbench import create_app
from veriforge.core import riscv_evidence as evidence, riscv_runtime as runtime, riscv_store as store
from veriforge.core.database import make_engine, session_factory
from veriforge.riscv import validation


BASE = "/api/riscv"
JOBS = BASE + "/jobs"
ORIGIN = "http://127.0.0.1:18009"
CASES = ("control", "mutant", "control-replay", "control-saved-replay")


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def sha(raw):
    return sha256(raw).hexdigest()


def post(client, path, body, *, status=200, key=None):
    response = client.post(path, json=body, headers={"Idempotency-Key": key or str(uuid4())})
    assert response.status_code == status, response.text
    return response.json()


@dataclass
class Workspace:
    root: Path
    sessions: object
    open: object
    client: TestClient

    def approve(self, revision=0, *, key=None):
        preview = post(self.client, BASE + "/preview", {"revision": revision})
        reviewed = {k: preview[k] for k in (
            "workspace_id", "generation", "release_id", "app_release", "revision", "profile")}
        body = dict(revision=revision, preview_sha256=sha(canonical(reviewed)))
        assert preview["preview_sha256"] == body["preview_sha256"]
        return post(self.client, JOBS, body, key=key, status=201), body

    def execute(self, job, producer):
        return runtime.execute(job["id"], sessions=self.sessions, simulate=producer, root=self.root)

    def snapshot(self):
        with self.sessions() as db:
            return {t.name: [dict(row) for row in db.execute(select(t)).mappings()]
                    for t in store.metadata.tables.values()}


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    """In-process ASGI and file SQLite. Each reopen rotates the actual session file."""
    engine = make_engine("sqlite:///" + (tmp_path / "study.db").as_posix())
    sessions = session_factory(engine)
    store.metadata.create_all(engine)
    owner = uuid4().hex
    with sessions.begin() as db:
        db.execute(store.slot.insert().values(id=1, version=1, workspace_id=owner))
    root = tmp_path / "evidence"
    root.mkdir()
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<html><head></head></html>")
    monkeypatch.setattr(runtime, "CONTROL", tmp_path / "session.json")
    monkeypatch.setenv("VF_RISCV_RELEASE", "sha256:" + "c" * 64)
    monkeypatch.setenv("VF_RISCV_APP", "d" * 40)
    monkeypatch.setattr(runtime, "readiness", lambda: dict(worker=True, queue=True, simulator=True, export=True))
    clients = []

    def start(*, compute=True, workspace_id=owner, available=5000):
        launch = dict(workspace_id=workspace_id, display_name="Test", generation=uuid4().hex,
                      profile="riscv", capacity=dict(available_mib=available, required_mib=4096, reason=None),
                      port=18009, pairing_code="87654321", compute=compute, expires_at=int(time()) + 3600)
        runtime.CONTROL.write_bytes(canonical(launch))
        monkeypatch.setenv("VF_SESSION_SHA256", sha(canonical(launch)))
        client = TestClient(create_app(engine, web_root=tmp_path, artifact_root=root), base_url=ORIGIN)
        clients.append(client)
        client.headers["Origin"] = ORIGIN
        paired = client.post("/api/runtime/pair", json={"code": launch["pairing_code"]})
        assert paired.status_code == 200
        pair = paired.json()
        client.headers.update({"X-VF-Tab": pair["tab_proof"], "X-CSRF-Token": pair["csrf_token"]})
        return client

    try:
        yield Workspace(root, sessions, start, start())
    finally:
        for client in clients:
            client.close()
        engine.dispose()


def never(*args, **kwargs):
    pytest.fail("Unexpected dispatch or execution")


def assert_unpublished(workspace, job, terminal):
    """No late delivery, repeated recovery or conditional request can expose a partial result."""
    state = workspace.snapshot()
    row, = state["riscv_jobs"]
    assert row["status"] == terminal and row["outcome"] == "inconclusive"
    assert row["finished_at"] is not None and row["lease"] is row["heartbeat_at"] is None
    assert not state["riscv_versions"] and not state["riscv_artifacts"]
    assert workspace.execute(job, never) == {"accepted": False}
    runtime.reconcile_once(workspace.sessions, SimpleNamespace(enqueue=never))
    path = JOBS + "/" + job["id"]
    view = workspace.client.get(path).json()
    assert view["status"] == terminal and view["integrity"] == "unavailable"
    assert not view["artifacts"] and all(c["summary"] is None for c in view["cases"])
    kinds = [ev["kind"] for ev in view["events"]]
    assert kinds[-1] == terminal and kinds.count(terminal) == 1 and "completed" not in kinds
    for suffix in ("/report", "/export", "/cases/control/projection"):
        assert workspace.client.get(path + suffix, headers={"If-None-Match": "*"}).status_code == 409
    assert workspace.snapshot() == state


def test_approval_and_cancellation_survive_lost_responses_without_new_intents(workspace, monkeypatch):
    client = workspace.client
    job, body = workspace.approve(key="new-job")
    path = JOBS + "/" + job["id"]
    cancel = dict(body, revision=job["revision"])
    monkeypatch.setattr(runtime, "readiness", lambda: {})
    assert post(client, JOBS, body, status=201, key="new-job") == job
    post(client, path + "/cancel", cancel, status=409, key="new-job")
    post(client, path + "/cancel", cancel, key="stop-job")
    runtime.reconcile_once(workspace.sessions, SimpleNamespace(enqueue=never))
    expected = client.get(path).json()
    before = workspace.snapshot()
    assert post(client, path + "/cancel", cancel, key="stop-job") == expected
    assert post(client, JOBS, body, status=201, key="new-job") == expected
    assert [e["kind"] for e in expected["events"]] == ["approved", "cancel_requested", "cancelled"]
    assert len(before["riscv_cases"]) == 4 and workspace.snapshot() == before
    assert_unpublished(workspace, job, "cancelled")


def test_admission_is_atomic_and_bound_to_live_pairing(workspace, monkeypatch):
    """Inject a failure after all four inserts, then a withdrawn grant just before commit."""
    client = workspace.client
    before = workspace.snapshot()
    preview = post(client, BASE + "/preview", {"revision": 0})
    body = dict(revision=0, preview_sha256=preview["preview_sha256"])
    original = store.emit
    slots_seen = []

    def interrupt(db, key, *args, **kwargs):
        original(db, key, *args, **kwargs)
        slots_seen.append(tuple(c["name"] for c in store.ordered(db, key)))
        if len(slots_seen) == 1:
            raise OSError("synthetic storage failure")
        runtime.CONTROL.write_bytes(b"{}")

    with monkeypatch.context() as patch:
        patch.setattr(store, "emit", interrupt)
        post(client, JOBS, body, status=503, key="same")
        assert workspace.snapshot() == before
        post(client, JOBS, body, status=401, key="same")
    assert slots_seen == [CASES, CASES] and workspace.snapshot() == before
    successor = workspace.open()
    post(successor, JOBS, body, status=409, key="same")
    assert workspace.snapshot() == before
    workspace.client = successor
    job, _ = workspace.approve(key="same")
    assert job["status"] == "queued" and job["generation"] != preview["generation"]


def test_grant_health_and_restore_denials_leave_the_outbox_unchanged(workspace, monkeypatch):
    before = workspace.snapshot()
    low = workspace.open(available=4095)
    assert low.get(BASE + "/profile").json()["ready"] is False
    post(low, BASE + "/preview", {"revision": 0}, status=503)
    workspace.client = workspace.open()
    preview = post(workspace.client, BASE + "/preview", {"revision": 0})
    body = dict(revision=0, preview_sha256=preview["preview_sha256"])
    with monkeypatch.context() as patch:
        patch.setattr(runtime, "readiness", lambda: dict(queue=True, simulator=False, worker=True, export=True))
        post(workspace.client, JOBS, body, status=503)
    drain = runtime.CONTROL.with_name("drain")
    drain.touch()
    post(workspace.client, JOBS, body, status=409)
    drain.unlink()
    assert workspace.snapshot() == before
    job, body = workspace.approve()
    pending = workspace.snapshot()
    history = workspace.open(compute=False, workspace_id=uuid4().hex)
    route = JOBS + "/" + job["id"] + "/cancel"
    cancel = dict(body, revision=job["revision"])
    for client, code in ((workspace.client, 401), (history, 403)):
        post(client, JOBS, body, status=code)
        post(client, route, cancel, status=code)
    assert history.get(JOBS).json()["items"] == [job]
    assert workspace.execute(job, never) == {"accepted": False}
    assert workspace.snapshot() == pending


def test_replaced_lease_fences_error_handler_and_prevents_automatic_retry(workspace, monkeypatch):
    job, _ = workspace.approve()
    replacement = str(uuid4())
    attempted = []

    def worker(case, *, cancel_event, **kwargs):
        attempted.append(case)
        with workspace.sessions.begin() as db:
            db.execute(store.jobs.update().values(lease=replacement))
        assert cancel_event.is_set()
        raise TimeoutError("A stale worker must not settle the new claim")

    assert workspace.execute(job, worker) == {"accepted": False}
    row, = workspace.snapshot()["riscv_jobs"]
    assert attempted == ["control"] and row["status"] == "running" and row["lease"] == replacement
    assert workspace.execute(job, never) == {"accepted": False}
    queue = SimpleNamespace(enqueue=never)
    monkeypatch.setattr(store, "clock", lambda db: row["heartbeat_at"] + runtime.STALE - 1)
    runtime.reconcile_once(workspace.sessions, queue)
    assert workspace.snapshot()["riscv_jobs"] == [row]
    monkeypatch.setattr(store, "clock", lambda db: row["heartbeat_at"] + runtime.STALE)
    runtime.reconcile_once(workspace.sessions, queue)
    assert_unpublished(workspace, job, "interrupted")


@pytest.mark.parametrize(("fault", "terminal"), [
    ("cancel_after_rename", "cancelled"),
    ("expired_inside_transaction", "timed_out"),
    ("database_failure", "failed"),
    ("worker_death", "interrupted"),
])
def test_rollback_between_file_seal_and_sql_commit(workspace, monkeypatch, fault, terminal):
    """Isolate the commit window with a tiny synthetic checker and four synthetic outputs."""
    job, body = workspace.approve()
    path = JOBS + "/" + job["id"]
    target = workspace.root / job["id"]
    called, registered = [], []
    seal, register = evidence.Publication.seal, store.register

    class WorkerDeath(BaseException):
        pass

    def simulate(case, *, attempt_id, **kwargs):
        called.append(case)
        return {"result.json": canonical({"id": attempt_id})}

    def verify(files, case, *, attempt_id, control, **kwargs):
        assert json.loads(files["result.json"])["id"] == attempt_id
        parent = json.loads(control["result.json"])["id"] if case in CASES[2:] else None
        return dict(case=case, attempt_id=attempt_id, native_attempt_id="synthetic-" + attempt_id,
                    parent_attempt_id=parent, accepted=True, reason="synthetic")

    def after_seal(publication, *args):
        result = seal(publication, *args)
        assert result == "accepted" and (target / "export.zip").is_file()
        if fault == "cancel_after_rename":
            view = workspace.client.get(path).json()
            assert view["status"] == "running" and view["integrity"] == "unavailable"
            post(workspace.client, path + "/cancel", dict(body, revision=view["revision"]))
        return result

    def before_commit(db, key, records):
        register(db, key, records)
        registered.append(len(db.execute(select(store.artifacts)).all()))
        if fault == "expired_inside_transaction":
            monkeypatch.setattr(store, "clock", lambda db: job["deadline"])
        elif fault == "database_failure":
            raise OSError("synthetic SQL write failure")
        else:
            raise WorkerDeath()

    monkeypatch.setattr(validation, "verify_case", verify)
    monkeypatch.setattr(evidence.Publication, "seal", after_seal)
    monkeypatch.setattr(store, "register", before_commit)
    if fault == "worker_death":
        with pytest.raises(WorkerDeath):
            workspace.execute(job, simulate)
        row, = workspace.snapshot()["riscv_jobs"]
        assert row["status"] == "running" and row["lease"]
        monkeypatch.setattr(store, "clock", lambda db: row["heartbeat_at"] + runtime.STALE)
        runtime.reconcile_once(workspace.sessions, SimpleNamespace(enqueue=never))
    else:
        assert workspace.execute(job, simulate) == {"accepted": False}
    assert tuple(called) == CASES and (target / "export.zip").exists()
    assert registered == ([] if fault == "cancel_after_rename" else [7])
    assert_unpublished(workspace, job, terminal)
