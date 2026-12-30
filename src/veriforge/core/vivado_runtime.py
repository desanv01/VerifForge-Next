"""Dedicated, generation-bound RQ transport for the public simulator only."""
from __future__ import annotations

import json
import os
import re
import threading
import time
from uuid import uuid4

from . import fifo_execution, fifo_runtime
from .database import make_engine, session_factory

QUEUE = "vf-vivado-rehearsal"
TARGET = "veriforge.core.vivado_runtime.deliver"
TIMEOUT = 165
HEALTH = fifo_runtime.HEALTH
_delivery = threading.local()


def current():
    launch = fifo_runtime.current()
    if (type(launch) is not dict or launch.get("profile") != "vivado" or launch.get("mode") != "rehearsal"
            or type(launch.get("restored")) is not bool or type(launch.get("compute")) is not bool
            or type(launch.get("app_head")) is not str or not re.fullmatch("[0-9a-f]{40}", launch["app_head"])
            or not all(type(launch.get(key)) is str and re.fullmatch("[0-9a-f]{32}", launch[key])
                       for key in ("workspace_id", "generation", "source_workspace"))
            or launch["restored"] and (launch["compute"] or launch["workspace_id"] == launch["source_workspace"])
            or not launch["restored"] and launch["workspace_id"] != launch["source_workspace"]):
        raise RuntimeError("Invalid Vivado rehearsal session")
    return launch


def readiness():
    if current()["compute"]:
        return fifo_runtime.readiness()
    return dict(worker=False, queue=False, simulator=False, export=False)


def valid_job(job):
    from rq.serializers import JSONSerializer
    return (job.serializer is JSONSerializer and job.origin == QUEUE and job.func_name == TARGET
            and job.instance is None and len(job.args) == 1 and fifo_runtime.valid_job("attempt", job.args[0])
            and fifo_runtime.valid_job("attempt", job.id) and not job.kwargs and job.timeout == TIMEOUT
            and not job._success_callback_name and not job._failure_callback_name and not job._stopped_callback_name
            and not job.retries_left and not job.repeats_left and not getattr(job, "webhooks", ()))


def deliver(ident):
    from rq import get_current_job
    from . import vivado_worker

    handoff = getattr(_delivery, "handoff", None)
    job = get_current_job()
    if not handoff or handoff[0] is not job or not valid_job(job):
        return {"accepted": False}
    _, ticket, dispatch = handoff
    if (ident != ticket["id"] or job.id != ticket["job_id"] or job.worker_name != dispatch.worker
            or job.args[0] != ident):
        return {"accepted": False}
    try:
        return {"accepted": vivado_worker.execute(dispatch.sessions, dispatch.launch, ticket)}
    except Exception:
        try:
            vivado_worker.hold(dispatch.sessions, dispatch.launch, ticket)
        except Exception:
            print("Unconfirmed rehearsal settlement. Operator review required.", flush=True)
        return {"accepted": False}


class Dispatch:
    """The durable job ID commits before send. A local gate consumes exactly one acknowledgment."""

    def __init__(self, sessions, launch, queue, worker):
        self.sessions, self.launch, self.queue, self.worker = sessions, launch, queue, worker
        self.lock, self.pending = threading.Lock(), None

    def dispatch(self):
        from . import vivado_worker
        with self.lock:
            if self.pending:
                return
            with self.sessions.begin() as db:
                ticket = vivado_worker.reserve(db, self.launch)
            if not ticket:
                return
            try:
                with self.sessions.begin() as db:
                    vivado_worker._bound(db, self.launch, ticket)
                    job = self.queue.enqueue(TARGET, ticket["id"], job_id=ticket["job_id"],
                                             job_timeout=TIMEOUT, result_ttl=600, failure_ttl=600)
                    if job.id != ticket["job_id"]:
                        raise RuntimeError("Unconfirmed rehearsal send")
                self.pending = ticket
            except Exception:
                vivado_worker.hold(self.sessions, self.launch, ticket)
                raise

    def take(self, job):
        with self.lock:
            ticket = self.pending
            if (not ticket or not valid_job(job) or job.id != ticket["job_id"]
                    or list(job.args) != [ticket["id"]] or current() != self.launch):
                raise RuntimeError("Unreserved rehearsal delivery")
            self.pending = None
            return job, ticket, self


def _publish_health(record):
    stage = HEALTH.with_name(f"{HEALTH.name}.{record['generation']}.{uuid4().hex}.pending")
    stream = stage.open("x")
    try:
        with stream:
            json.dump(record, stream)
        stage.replace(HEALTH)
    except BaseException:
        stage.unlink(missing_ok=True)
        raise


def _poll(dispatch, worker, stop):
    from .vivado_transport import ping
    from .vivado_worker import expire_queued

    while not stop.is_set():
        try:
            if current() != dispatch.launch:
                return
            with dispatch.sessions.begin() as db:
                expire_queued(db, dispatch.launch)
            connection = dispatch.queue.connection
            registered = bool(connection.ping() and connection.exists(worker.key))
            simulator = ping()
            if registered and simulator:
                dispatch.dispatch()
            record = dict(timestamp=time.time(), generation=dispatch.launch["generation"],
                          release=fifo_execution.release_id(), worker=registered, queue=registered,
                          simulator=simulator, export=registered)
            _publish_health(record)
        except Exception as error:
            print("Rehearsal dispatch held:", type(error).__name__, flush=True)
        stop.wait(1)


def work():
    from redis import Redis
    from redis.backoff import NoBackoff
    from redis.retry import Retry
    from rq import Queue, SimpleWorker
    from rq.serializers import JSONSerializer

    class RehearsalWorker(SimpleWorker):
        def execute_job(self, job, queue):
            if queue.name != QUEUE:
                raise RuntimeError("Unexpected rehearsal queue")
            _delivery.handoff = dispatch.take(job)
            try:
                return super().execute_job(job, queue)
            finally:
                del _delivery.handoff

    launch = current()
    if (not launch["compute"] or os.environ.get("VERIFORGE_ARTIFACT_ROOT") != "/artifacts"
            or not os.environ.get("VERIFORGE_DATABASE_URL")):
        raise RuntimeError("No isolated rehearsal worker grant")
    fifo_runtime._worker_deadline = time.monotonic() + min(28800, launch["expires_at"] - time.time())
    connection = Redis(unix_socket_path="/broker/valkey", socket_connect_timeout=3, retry=Retry(NoBackoff(), 0))
    if connection.dbsize():
        raise RuntimeError("Rehearsal requires a fresh empty broker")
    queue = Queue(QUEUE, connection=connection, serializer=JSONSerializer)
    worker = RehearsalWorker([queue], name="vf-vivado-" + launch["generation"], connection=connection,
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
    from veriforge.core import vivado_runtime
    vivado_runtime.work()
