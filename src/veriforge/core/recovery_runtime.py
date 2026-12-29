"""Dedicated JSON-only FIFO worker. No generic dispatch or stale reconciliation."""
from __future__ import annotations

import json
import os
import re
import threading
import time

from . import fifo_execution, fifo_runtime, fifo_transport
from .database import make_engine, session_factory

QUEUE = fifo_runtime.QUEUE
TARGET = "veriforge.core.recovery_runtime.deliver"
TIMEOUT = fifo_runtime.TIMEOUT
HEALTH = fifo_runtime.HEALTH
_delivery = threading.local()


def current():
    launch = fifo_runtime.current()
    if (launch.get("profile") != "recovery" or launch.get("mode") not in ("control", "drill")
            or type(launch.get("restored")) is not bool or type(launch.get("compute")) is not bool
            or not re.fullmatch("[0-9a-f]{40}", str(launch.get("app_head")))
            or not all(re.fullmatch("[0-9a-f]{32}", str(launch.get(key)))
                       for key in ("workspace_id", "generation", "source_workspace"))
            or launch["restored"] and launch["compute"]
            or not launch["restored"] and launch["workspace_id"] != launch["source_workspace"]):
        raise RuntimeError("Invalid recovery session")
    return launch


def enabled():
    try:
        return current()["compute"]
    except RuntimeError:
        return False


def readiness():
    if enabled():
        return fifo_runtime.readiness()
    return dict(worker=False, queue=False, simulator=False, export=False)


def valid_job(job):
    """Inspect the typed envelope without resolving a caller-supplied function."""
    from rq.serializers import JSONSerializer
    return (job.serializer is JSONSerializer and job.origin == QUEUE and job.func_name == TARGET
            and job.instance is None and len(job.args) == 2 and fifo_runtime.valid_job(*job.args)
            and fifo_runtime.valid_job(job.args[0], job.id) and not job.kwargs
            and job.timeout == TIMEOUT[job.args[0]] and not job._success_callback_name
            and not job._failure_callback_name and not job._stopped_callback_name
            and not job.retries_left and not job.repeats_left and not getattr(job, "webhooks", ()))


def deliver(kind, ident):
    from rq import get_current_job
    from . import recovery_worker

    binding = getattr(_delivery, "execution", None)
    job = get_current_job()
    if (binding is None or job is not binding.job or not valid_job(job)
            or list(job.args) != [kind, ident] or not enabled() or current() != binding.launch):
        return {"accepted": False}
    try:
        if kind == "attempt":
            outcome = fifo_execution.execute_attempt(
                ident, runner=fifo_transport.simulate, sessions=binding.sessions, recovery=binding)
        else:
            outcome = fifo_execution.execute_export(ident, sessions=binding.sessions, recovery=binding)
        if outcome == {"accepted": True}:
            return outcome
        reason = "delivery_refused"
    except Exception:
        reason = "checkpoint_or_execution_failed"
    # An unreadable DB leaves the durable reservation spent. Do not expose
    # diagnostics, lease material or SQL parameters through a failed RQ job.
    try:
        recovery_worker.hold(binding.sessions, binding.launch, binding.receipt, reason)
    except Exception:
        print("Recovery hold unconfirmed. Inspect before settlement.", flush=True)
    return {"accepted": False}


class Dispatch:
    """An in-memory handoff complements the durable reservation.

    A blocking dequeue can win the race with the SQL acknowledgment. It must
    wait for the same process to commit, and may spend that acknowledgment once.
    """

    def __init__(self, sessions, launch, queue, worker):
        self.sessions, self.launch, self.queue, self.worker = sessions, launch, queue, worker
        self.lock = threading.Lock()
        self.pending = None

    def _enqueue(self, receipt):
        kind = receipt["kind"]
        return self.queue.enqueue(TARGET, kind, receipt["ident"], job_id=receipt["job_id"],
                                  job_timeout=TIMEOUT[kind], result_ttl=600, failure_ttl=600)

    def dispatch(self):
        from . import recovery_worker

        with self.lock:
            if self.pending is not None:
                return
            with self.sessions.begin() as session:
                receipt = recovery_worker.reserve(session, self.launch, self.worker)
            if receipt is None:
                return
            try:
                with self.sessions.begin() as session:
                    ack = recovery_worker.send_reserved(session, self.launch, receipt, self._enqueue)
            except Exception:
                recovery_worker.hold(self.sessions, self.launch, receipt, "enqueue_unconfirmed")
                raise
            self.pending = ack

    def take(self, job):
        from . import recovery_worker

        with self.lock:
            receipt = self.pending
            if (not receipt or not valid_job(job) or job.id != receipt["job_id"]
                    or list(job.args) != [receipt["kind"], receipt["ident"]]
                    or current() != self.launch):
                raise RuntimeError("Unreserved recovery delivery")
            self.pending = None
            return recovery_worker.Execution(self.sessions, self.launch, receipt, job)


def _poll(dispatch, worker, stop):
    stage = HEALTH.with_suffix(".pending")
    while not stop.is_set() and enabled():
        try:
            queue = dispatch.queue
            registered = bool(queue.connection.ping() and queue.connection.exists(worker.key))
            simulator = fifo_transport.ping()
            if registered and simulator:
                dispatch.dispatch()
            record = dict(timestamp=time.time(), generation=current()["generation"],
                          release=fifo_execution.release_id(), worker=registered, queue=registered,
                          simulator=simulator, export=registered)
            with stage.open("x") as stream:
                json.dump(record, stream)
            stage.replace(HEALTH)
        except Exception as error:
            print("Recovery dispatch held:", type(error).__name__, flush=True)
        stop.wait(1)


def work():
    from redis import Redis
    from redis.backoff import NoBackoff
    from redis.retry import Retry
    from rq import Queue, SimpleWorker
    from rq.serializers import JSONSerializer

    class RecoveryWorker(SimpleWorker):
        def execute_job(self, job, queue):
            if queue.name != QUEUE:
                raise RuntimeError("Unexpected recovery queue")
            _delivery.execution = dispatch.take(job)
            try:
                return super().execute_job(job, queue)
            finally:
                del _delivery.execution

    launch = current()
    if (not launch["compute"] or os.environ.get("VERIFORGE_ARTIFACT_ROOT") != "/artifacts"
            or not os.environ.get("VERIFORGE_DATABASE_URL")):
        raise RuntimeError("No isolated worker grant")
    fifo_runtime._worker_deadline = time.monotonic() + min(28800, launch["expires_at"] - time.time())
    connection = Redis(unix_socket_path="/broker/valkey", socket_connect_timeout=3, retry=Retry(NoBackoff(), 0))
    if connection.dbsize():
        raise RuntimeError("Recovery requires a fresh empty broker")
    queue = Queue(QUEUE, connection=connection, serializer=JSONSerializer)
    worker = RecoveryWorker([queue], name="vf-recovery-" + launch["generation"], connection=connection,
                            serializer=JSONSerializer, worker_ttl=180)
    dispatch = Dispatch(session_factory(make_engine()), launch, queue, worker.name)
    stop = threading.Event()
    thread = threading.Thread(target=_poll, args=(dispatch, worker, stop), daemon=True)
    thread.start()
    try:
        worker.work(logging_level="WARNING")
    finally:
        stop.set()
        thread.join(5)
        HEALTH.unlink(missing_ok=True)


if __name__ == "__main__":
    # RQ resolves TARGET by its import name. Keep the handoff on that module.
    from veriforge.core import recovery_runtime
    recovery_runtime.work()
