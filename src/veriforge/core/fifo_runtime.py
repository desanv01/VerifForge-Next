"""Local FIFO worker and transactional outbox. No development or planner queues."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import threading
import time
from uuid import UUID

from sqlalchemy import inspect, select

from . import artifacts, service
from .database import Campaign, EvidenceExport, make_engine, session_factory

CONTROL = Path("/control/session.json")
HEALTH = Path("/artifacts/.fifo-ready")
QUEUE = "vf-live-fifo"
TARGET = "veriforge.core.fifo_runtime.deliver"
TIMEOUT = {"attempt": 165, "export": 60}
_worker_deadline = None


def current():
    """The launcher's read-only file and independently injected digest must still agree."""
    try:
        raw = CONTROL.read_bytes()
        session = json.loads(raw)
        if (hashlib.sha256(raw).hexdigest() == os.environ["VF_SESSION_SHA256"]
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


def _ordinary():
    # Recovery shares the simulator and session format, never this reconciler.
    try:
        return enabled() and current().get("profile") not in ("recovery", "vivado")
    except RuntimeError:
        return False


def readiness():
    flags = dict(worker=False, queue=False, simulator=False, export=False)
    try:
        session = current()
        if session["compute"] and HEALTH.is_file() and not HEALTH.is_symlink() and HEALTH.stat().st_size < 1024:
            record = json.loads(HEALTH.read_bytes())
            if (record["generation"] == session["generation"] and record["release"] == os.environ["VF_FIFO_RELEASE"]
                    and 0 <= time.time() - record["timestamp"] < 8):
                return {key: record[key] is True for key in flags}
    except (OSError, RuntimeError, ValueError, KeyError, TypeError):
        pass
    return flags


def valid_job(kind, ident):
    try:
        return type(kind) is str and kind in TIMEOUT and type(ident) is str and str(UUID(ident)) == ident
    except ValueError:
        return False


def deliver(kind, ident):
    from . import fifo_execution
    from .fifo_transport import simulate
    if not _ordinary() or not valid_job(kind, ident):
        return {"accepted": False}
    if kind == "attempt":
        return fifo_execution.execute_attempt(ident, runner=simulate)
    return fifo_execution.execute_export(ident)


class Dispatcher:
    def __init__(self, queue):
        self.queue = queue

    def send(self, kind, ident):
        if not _ordinary() or not valid_job(kind, ident):
            raise RuntimeError("Dispatch disabled")
        self.queue.enqueue(TARGET, kind, ident, job_timeout=TIMEOUT[kind], result_ttl=0, failure_ttl=60)

    def enqueue(self, ident):
        self.send("attempt", ident)

    def enqueue_export(self, ident):
        self.send("export", ident)


def reconcile(dispatcher, worker, stop):
    from .dispatch import dispatch_pending
    from .fifo_transport import ping
    sessions = session_factory(make_engine())
    stage = HEALTH.with_suffix(".pending")
    while not stop.is_set() and _ordinary():
        try:
            with sessions.begin() as db:
                service.recover_stale(db)
                artifacts.recover_exports(db)
            queue = dispatcher.queue
            registered = bool(queue.connection.ping() and queue.connection.exists(worker.key))
            if registered:
                dispatch_pending(sessions, dispatcher, control=lambda: "RUNNING" if enabled() else "STOPPED")
                artifacts.dispatch_exports(sessions, dispatcher)
            try:
                simulator = ping()
            except (OSError, ValueError):
                simulator = False
            stage.write_text(json.dumps(dict(
                timestamp=time.time(), generation=current()["generation"], release=os.environ["VF_FIFO_RELEASE"],
                worker=registered, queue=registered, simulator=simulator, export=registered)))
            stage.replace(HEALTH)
        except Exception as exc:
            print("FIFO dispatch held:", type(exc).__name__, flush=True)
        stop.wait(1)


def revoke():
    """Controller only, with API and worker stopped. Never replay stale queue entries."""
    sessions = session_factory(make_engine())
    with sessions.begin() as db:
        # This owner helper has only a database socket, no launcher mount.
        if inspect(db.connection()).has_table("recovery_cases"):
            raise RuntimeError("Controlled recovery requires explicit reconciliation")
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

    class FifoWorker(SimpleWorker):
        def execute_job(self, job, queue):
            if (queue.name != QUEUE or job.func_name != TARGET or job.instance is not None
                    or len(job.args) != 2 or not valid_job(*job.args) or job.kwargs
                    or job.timeout != TIMEOUT[job.args[0]] or job._success_callback_name
                    or job._failure_callback_name or job._stopped_callback_name):
                raise RuntimeError("Unexpected FIFO job")
            return super().execute_job(job, queue)

    if not _ordinary():
        raise RuntimeError("No execution grant")
    _worker_deadline = time.monotonic() + min(28800, current()["expires_at"] - time.time())
    connection = Redis(unix_socket_path="/broker/valkey", socket_connect_timeout=3)
    queue = Queue(QUEUE, connection=connection, serializer=JSONSerializer)
    worker = FifoWorker([queue], connection=connection, serializer=JSONSerializer, worker_ttl=180)
    stop = threading.Event()
    thread = threading.Thread(target=reconcile, args=(Dispatcher(queue), worker, stop), daemon=True)
    thread.start()
    try:
        worker.work(logging_level="WARNING")
    finally:
        stop.set()
        thread.join(4)
        HEALTH.unlink(missing_ok=True)


if __name__ == "__main__":
    # RQ resolves jobs by import name. Keep the monotonic grant in that module.
    from veriforge.core import fifo_runtime
    fifo_runtime.work()
