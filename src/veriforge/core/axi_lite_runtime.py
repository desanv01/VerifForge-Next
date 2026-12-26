"""Local AXI-Lite worker and transactional outbox. No development or planner queues."""
from __future__ import annotations

from functools import cache
import hashlib
import json
import os
import tempfile
from pathlib import Path
import threading
import time
from uuid import UUID

from sqlalchemy import create_engine, select

from veriforge.rtl.runner import strict_json

from . import artifacts, repair_jobs, repair_runtime, service
from .repair_models import RepairJob
from .database import Attempt, Campaign, Dispatch, EvidenceExport, database_url, make_engine, now, session_factory

CONTROL = Path("/control/session.json")
HEALTH = Path("/artifacts/.axi_lite-ready")
QUEUE = "vf-live-axi-lite"
TARGET = "veriforge.core.axi_lite_runtime.deliver"
TIMEOUT = {"attempt": 240, "export": 60}
_worker_deadline = None
_worker_probe = None


def current():
    """The launcher's read-only file and independently injected digest must still agree."""
    try:
        raw = CONTROL.read_bytes()
        session = strict_json(raw)
        if (isinstance(session, dict) and session.get("profile") == "axi_lite"
                and hashlib.sha256(raw).hexdigest() == os.environ["VF_SESSION_SHA256"]
                and type(session["expires_at"]) is int and type(session["compute"]) is bool
                and time.time() < session["expires_at"]
                and (_worker_deadline is None or time.monotonic() < _worker_deadline)):
            return session
    except (OSError, KeyError, TypeError, ValueError):
        pass
    raise RuntimeError("Session expired or withdrawn")


def enabled():
    try:
        return current()["compute"] is True
    except (RuntimeError, KeyError):
        return False


def headroom(launch, kind):
    """Reserve enough time to finish a single worker delivery within the grant."""
    return (launch["expires_at"] > time.time() + TIMEOUT[kind]
            and (_worker_deadline is None or _worker_deadline > time.monotonic() + TIMEOUT[kind]))


def readiness():
    flags = dict(worker=False, queue=False, simulator=False, export=False)
    try:
        session = current()
        if _worker_deadline is not None:
            # Do not poll an actively replaced cross-VM file from inside
            # the worker. A stalled monitor invalidates its grant within 8 s.
            probe = _worker_probe
            if probe and 0 <= time.monotonic() - probe[0] < 8:
                return dict(probe[1])
        elif session["compute"] and HEALTH.is_file() and not HEALTH.is_symlink():
            with HEALTH.open("rb") as stream:
                record = strict_json(stream.read(1024))
            if (record["generation"] == session["generation"] and record["release"] == os.environ["VF_AXI_LITE_RELEASE"]
                    and 0 <= time.time() - record["timestamp"] < 8):
                return {key: record[key] is True for key in flags}
    except (OSError, RuntimeError, ValueError, KeyError, TypeError):
        pass
    return flags


def policy():
    from .axi_lite_execution import binding
    if not enabled():
        return repair_jobs.RepairPolicy()
    return repair_jobs.RepairPolicy(
        enabled=True, runtime_configured=True, runtime_identity=service.digest(binding(current())),
        max_cases=7, max_wall_seconds=2100, max_total_cycles=204,
        max_reserved_artifact_bytes=28 * 1024 * 1024,
    )


def control():
    return "RUNNING" if enabled() and all(readiness().values()) else "STOPPED"


def binding(root=None):
    return repair_runtime.RepairRuntime(policy, control, artifacts.storage_root(root), TIMEOUT["attempt"])


def advance(sessions, *, root=None):
    """Each transition commits before any queue write. An unsent successor survives restart."""
    from .axi_lite_repair import advance_one
    with sessions() as db:
        ids = list(db.scalars(select(RepairJob.id).where(
            RepairJob.status == "active", RepairJob.kind == "candidate", RepairJob.owner == "local",
            RepairJob.candidate_fixture_id == "axil_registers_correct"
        ).order_by(RepairJob.updated_at, RepairJob.id).limit(100)))
    for key in ids:
        with sessions.begin() as db:
            advance_one(db, key, binding(root))


def valid_job(kind, ident):
    try:
        return type(kind) is str and kind in TIMEOUT and type(ident) is str and str(UUID(ident)) == ident
    except ValueError:
        return False


def application_engine():
    # This workspace has 13 ordinary PostgreSQL slots. API and worker each
    # use one process with at most five connections, including overflow.
    url = database_url()
    if url.startswith("sqlite"):
        return make_engine(url)
    return create_engine(url, pool_pre_ping=True, pool_size=4, max_overflow=1)


@cache
def worker_sessions():
    # SimpleWorker runs deliveries in-process. Share only the factory and
    # engine with the outbox, never a transaction or a Session.
    return session_factory(application_engine())


def deliver(kind, ident):
    from . import axi_lite_execution
    from .axi_lite_transport import simulate
    if not enabled() or not valid_job(kind, ident):
        return {"accepted": False}
    if kind == "attempt":
        return axi_lite_execution.execute_attempt(ident, runner=simulate, sessions=worker_sessions())
    return axi_lite_execution.execute_export(ident, sessions=worker_sessions())


class Dispatcher:
    def __init__(self, queue):
        self.queue = queue

    def send(self, kind, ident):
        if not enabled() or not valid_job(kind, ident):
            raise RuntimeError("Dispatch disabled")
        if kind == "attempt" and control() != "RUNNING":
            raise RuntimeError("Simulator not ready")
        self.queue.enqueue(TARGET, kind, ident, job_timeout=TIMEOUT[kind], result_ttl=0, failure_ttl=60)

    def enqueue(self, ident):
        self.send("attempt", ident)

    def enqueue_export(self, ident):
        self.send("export", ident)


def monitor(worker, stop):
    """Probe independently of evidence rechecks and of RQ's blocking pop."""
    global _worker_probe
    from redis import Redis
    from .axi_lite_transport import ping
    connection = Redis(unix_socket_path="/broker/valkey", socket_connect_timeout=2, socket_timeout=2)
    while not stop.is_set() and enabled():
        try:
            registered = bool(connection.ping() and connection.exists(worker.key))
            try:
                simulator = ping()
            except (OSError, ValueError):
                simulator = False
            flags = dict(worker=registered, queue=registered, simulator=simulator, export=registered)
            _worker_probe = time.monotonic(), flags
        except Exception as exc:
            _worker_probe = None
            print("AXI-Lite health unavailable:", type(exc).__name__, flush=True)
            stop.wait(1)
            continue
        try:
            with tempfile.NamedTemporaryFile(dir=HEALTH.parent, prefix=".health-", delete=False) as stage:
                stage.write(json.dumps(dict(
                    timestamp=time.time(), generation=current()["generation"], release=os.environ["VF_AXI_LITE_RELEASE"],
                    **flags)).encode())
                os.fchmod(stage.fileno(), 0o644)
            try:
                Path(stage.name).replace(HEALTH)
            except OSError:
                Path(stage.name).unlink(missing_ok=True)
                raise
        except OSError as exc:
            # API admission expires independently if its handoff cannot
            # refresh. Never infer worker loss from sharing violations.
            print("AXI-Lite handoff unavailable:", type(exc).__name__, flush=True)
        stop.wait(1)
    connection.close()


def dispatch_pending(sessions, dispatcher):
    """Single local outbox consumer. Retry unsent intents only, never running effects."""
    from . import axi_lite_execution as live

    with sessions() as db:
        attempts = list(db.scalars(select(Dispatch.attempt_id).join(Attempt).where(
            Dispatch.sent_at.is_(None), Attempt.execution_status == "queued",
        ).order_by(Attempt.created_at).limit(100)))
        exports = list(db.scalars(select(EvidenceExport.id).where(
            EvidenceExport.status == "queued", EvidenceExport.sent_at.is_(None),
        ).limit(100)))
    for key in attempts:
        with sessions.begin() as db:
            intent = db.get(Dispatch, key)
            if not intent or intent.sent_at or not live.dispatchable(db, key, current(), binding()):
                continue
            try:
                dispatcher.enqueue(key)
            except Exception as exc:
                intent.error = type(exc).__name__
            else:
                intent.sent_at, intent.error = now(), None
    for key in exports:
        with sessions.begin() as db:
            try:
                job = live.export(db, key)
            except service.NotFound:
                continue
            if job.sent_at or not live.export_authority(db, job, current()):
                continue
            try:
                dispatcher.enqueue_export(key)
            except Exception as exc:
                job.error_type = type(exc).__name__
            else:
                job.sent_at, job.error_type = now(), None


def reconcile(dispatcher, stop):
    sessions = worker_sessions()
    while not stop.is_set() and enabled():
        try:
            with sessions.begin() as db:
                service.recover_stale(db, stale_seconds=45)
                artifacts.recover_exports(db)
            advance(sessions)
            if readiness()["queue"]:
                dispatch_pending(sessions, dispatcher)
        except Exception as exc:
            print("AXI-Lite dispatch held:", type(exc).__name__, flush=True)
        stop.wait(1)


def revoke():
    """Controller only, with API and worker stopped. Never replay stale queue entries."""
    sessions = session_factory(make_engine())
    with sessions.begin() as db:
        for key in db.scalars(select(RepairJob.id).where(RepairJob.status == "active")):
            repair_jobs.advance(db, key)  # Default disabled policy interrupts pending children.
        service.recover_stale(db, stale_seconds=0)
        for ident in db.scalars(select(Campaign.id).where(Campaign.execution_status.in_(("queued", "running")))):
            service.cancel(db, ident)
        for ident in db.scalars(select(EvidenceExport.id).where(EvidenceExport.status.in_(("queued", "running")))):
            artifacts.cancel_export(db, ident)


def work():
    global _worker_deadline
    from redis import Redis
    from rq import Queue, SimpleWorker
    from rq.serializers import JSONSerializer

    class AxiLiteWorker(SimpleWorker):
        def execute_job(self, job, queue):
            if (queue.name != QUEUE or job.func_name != TARGET or job.instance is not None
                    or len(job.args) != 2 or not valid_job(*job.args) or job.kwargs
                    or job.timeout != TIMEOUT[job.args[0]] or job._success_callback_name
                    or job._failure_callback_name or job._stopped_callback_name):
                raise RuntimeError("Unexpected AXI-Lite job")
            return super().execute_job(job, queue)

    if not enabled():
        raise RuntimeError("No execution grant")
    _worker_deadline = time.monotonic() + min(28800, current()["expires_at"] - time.time())
    connection = Redis(unix_socket_path="/broker/valkey", socket_connect_timeout=3)
    queue = Queue(QUEUE, connection=connection, serializer=JSONSerializer)
    worker = AxiLiteWorker([queue], connection=connection, serializer=JSONSerializer, worker_ttl=300)
    worker_sessions()  # Initialize once before either consumer can run.
    stop = threading.Event()
    health = threading.Thread(target=monitor, args=(worker, stop), daemon=True)
    health.start()
    thread = threading.Thread(target=reconcile, args=(Dispatcher(queue), stop), daemon=True)
    thread.start()
    try:
        worker.work(logging_level="WARNING")
    finally:
        stop.set()
        thread.join(4)
        health.join(7)
        HEALTH.unlink(missing_ok=True)


if __name__ == "__main__":
    # RQ resolves jobs by import name. Keep the monotonic grant in that module.
    from veriforge.core import axi_lite_runtime
    axi_lite_runtime.work()
