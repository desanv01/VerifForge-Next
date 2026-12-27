"""Private JSON queue for an isolated Firmware MMIO workspace. Only SQL can grant a lease."""
from __future__ import annotations

from functools import cache
import os
from pathlib import Path
import tempfile
import threading
import time

from sqlalchemy import create_engine

from veriforge.rtl.runner import digest, encoded, strict_json
from . import firmware_profile as profile, firmware_store as store
from .database import database_url, identifier, make_engine, session_factory

CONTROL = Path("/control/session.json")
HEALTH = Path("/artifacts/.firmware-ready")
QUEUE = "vf-local-firmware"
TARGET = "veriforge.core.firmware_runtime.deliver"
TIMEOUTS = {name: limit + profile.SETTLE_SECONDS for name, limit in profile.JOB_SECONDS.items()}
TIMEOUT = max(TIMEOUTS.values())
STALE = 45
CASE_SECONDS = 180
_worker_deadline = None


def current():
    try:
        raw = CONTROL.read_bytes()
        launch = strict_json(raw)
        if (digest(raw) == os.environ["VF_SESSION_SHA256"] and launch["profile"] == "firmware"
                and type(launch["compute"]) is bool and type(launch["expires_at"]) is int
                and time.time() < launch["expires_at"]
                and (_worker_deadline is None or time.monotonic() < _worker_deadline)):
            return launch
    except (OSError, KeyError, ValueError, TypeError):
        pass
    raise RuntimeError("Firmware MMIO grant expired or withdrawn")


def enabled():
    try:
        return current()["compute"]
    except RuntimeError:
        return False


def readiness():
    flags = dict(worker=False, queue=False, simulator=False, export=False)
    try:
        launch = current()
        if launch["compute"] and HEALTH.is_file() and not HEALTH.is_symlink():
            with HEALTH.open("rb") as stream:
                record = strict_json(stream.read(1024))
            if (record["generation"] == launch["generation"] and record["release"] == profile.release_id()
                    and 0 <= time.time() - record["timestamp"] < 8):
                return {key: record[key] is True for key in flags}
    except (OSError, RuntimeError, ValueError, KeyError, TypeError):
        pass
    return flags


def application_engine():
    url = database_url()
    if url.startswith("sqlite"):
        return make_engine(url)
    return create_engine(url, pool_pre_ping=True, pool_size=4, max_overflow=1)


@cache
def worker_sessions():
    return session_factory(application_engine())


def _active(job, at, launch):
    return (launch["compute"] and all(job[k] == v for k, v in profile.binding(launch).items())
            and job["created_at"] <= at < job["deadline"]
            and job["deadline"] + profile.SETTLE_SECONDS < launch["expires_at"]
            and (job["lease"] is None or 0 <= at-job["heartbeat_at"] < STALE))


def reconcile_once(sessions, queue=None, *, idle=None):
    """Snapshot an intent, then perform all external I/O outside the SQL fence."""
    with sessions.begin() as db:
        store.fence(db)
        key = store.active_id(db)
        if not key:
            return
        job, at = store.get(db, key), store.clock(db)
        if not _active(job, at, current()):
            if at >= job["deadline"]:
                store.finish(db, key, "timed_out", "The job deadline expired.")
            else:
                store.finish(db, key, "interrupted", "Execution grant or heartbeat lost.")
            return
        cancelling = job["status"] == "cancelling" and not job["lease"]
        if not cancelling and not (queue is not None and job["status"] == "queued" and profile.valid(key)
                                   and (job["sent_at"] is None or at-job["sent_at"] >= 15)):
            return

    # A health sample taken before reading the intent may predate a disconnect.
    # Probe again after observing the revoked lease, without holding a transaction.
    if idle is not None and not idle():
        return
    if not cancelling:
        try:
            queue.enqueue(TARGET, key, job_timeout=TIMEOUTS[job["operation"]], result_ttl=0, failure_ttl=60)
        except Exception as error:
            # Lost acknowledgements can cause duplicate deliveries. Only the
            # queued -> running transition permits an actual attempt.
            values = dict(dispatch_error=type(error).__name__)
        else:
            values = dict(sent_at=at, dispatch_error=None)
    with sessions.begin() as db:
        store.fence(db)
        if store.active_id(db) != key:
            return
        fresh = store.get(db, key)
        if (fresh["lease"] or fresh["status"] != job["status"] or fresh["sent_at"] != job["sent_at"]
                or not _active(fresh, store.clock(db), current())):
            return
        if cancelling:
            store.finish(db, key, "cancelled", "Cancellation requested.")
        else:
            db.execute(store.jobs.update().where(store.jobs.c.id == key).values(**values))


def revoke():
    """Cold controller only. It has already stopped both writers and the simulator."""
    with session_factory(make_engine()).begin() as db:
        store.fence(db)
        key = store.active_id(db)
        if key:
            store.finish(db, key, "interrupted", "The previous workspace session stopped.")


class Lease:
    """Fence simulator polling, each transition, and final publication independently."""
    def __init__(self, sessions, job, token, at):
        self.sessions, self.key, self.token = sessions, job["id"], token
        self.deadline = time.monotonic() + job["deadline"] - at
        self.case_deadline = None
        self.next_check = 0
        self.lost = False

    def check_case_time(self):
        deadline = self.case_deadline
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError("Firmware case reached its time limit")

    def check(self, db):
        self.check_case_time()
        job, at = store.get(db, self.key), store.clock(db)
        if (self.lost or job["status"] != "running" or job["lease"] != self.token
                or time.monotonic() >= self.deadline or not _active(job, at, current())):
            self.lost = True
            raise InterruptedError("Firmware MMIO lease lost")
        return job

    def is_set(self):
        self.check_case_time()
        if not self.lost and time.monotonic() >= self.next_check:
            try:
                with self.sessions() as db:
                    self.check(db)
                self.next_check = time.monotonic() + .2
            except Exception:
                self.lost = True
        return self.lost

    def heartbeat(self, stop):
        while not stop.wait(8):
            try:
                with self.sessions.begin() as db:
                    store.fence(db)
                    self.check(db)
                    db.execute(store.jobs.update().where(store.jobs.c.id == self.key)
                               .values(heartbeat_at=store.clock(db)))
            except Exception:
                self.lost = True
                return

    def fail(self, error, *, await_idle=False):
        with self.sessions.begin() as db:
            store.fence(db)
            job = store.get(db, self.key)
            if job["lease"] != self.token:
                return
            if job["status"] == "cancelling":
                if await_idle:
                    # A remote socket close requests cancellation. The monitor
                    # settles it once the simulator confirms the handler exited.
                    db.execute(store.jobs.update().where(store.jobs.c.id == self.key)
                               .values(lease=None, heartbeat_at=None))
                else:
                    store.finish(db, self.key, "cancelled", "Cancellation requested.")
            elif (store.clock(db) >= job["deadline"] or time.monotonic() >= self.deadline
                  or self.case_deadline is not None and time.monotonic() >= self.case_deadline
                  or isinstance(error, TimeoutError)):
                store.finish(db, self.key, "timed_out", "The simulator or job reached its time limit.")
            elif self.lost or isinstance(error, InterruptedError) or not enabled():
                store.finish(db, self.key, "interrupted", "Execution grant or heartbeat lost.")
            elif isinstance(error, ValueError):
                store.finish(db, self.key, "failed", "Evidence or input validation failed. Check original and staged files.")
            else:
                store.finish(db, self.key, "failed", "Execution or publication failed. Check launcher diagnostics.")


def execute(key, *, sessions, simulate, root=None, await_idle=False):
    from . import firmware_evidence as evidence

    if not profile.valid(key) or not enabled():
        return {"accepted": False}
    with sessions.begin() as db:
        store.fence(db)
        if store.active_id(db) != key:
            return {"accepted": False}
        job, at = store.get(db, key), store.clock(db)
        if job["status"] != "queued" or job["lease"] or not _active(job, at, current()):
            return {"accepted": False}
        slots = store.ordered(db, key)
        try:
            store.verify_approval(db, job, slots, installed=True)
        except (ValueError, TypeError, KeyError, OSError, OverflowError, RecursionError):
            store.finish(db, key, "failed", "Approval or installation does not match this study.")
            return {"accepted": False}
        token = identifier()
        db.execute(store.jobs.update().where(store.jobs.c.id == key)
                   .values(status="running", heartbeat_at=at, lease=token, sent_at=job["sent_at"] or at,
                           dispatch_error=None))
        store.emit(db, key, "claimed")
    lease = Lease(sessions, job, token, at)
    stop = threading.Event()
    pulse = threading.Thread(target=lease.heartbeat, args=(stop,), daemon=True)
    pulse.start()
    try:
        with sessions() as db:
            store.stable(db)
            original_data = evidence.ancestor(db, root, job)
        checkpoints = evidence.Checkpoints(original_data)
        publication = evidence.Publication(root, job)
        for item in slots:
            name = item["name"]
            lease.case_deadline = time.monotonic() + CASE_SECONDS
            with sessions.begin() as db:
                store.fence(db)
                store.verify_approval(db, lease.check(db), store.ordered(db, key))
                store.update_case(db, key, name, "running")
            lease.check_case_time()
            files = simulate(name, **evidence.context(job, item), cancel_event=lease, parent=checkpoints.parent(name))
            lease.check_case_time()
            publication.stage(name, files)
            lease.check_case_time()
            summary = checkpoints.verify(job, item, files)
            with sessions.begin() as db:
                store.fence(db)
                store.verify_approval(db, lease.check(db), store.ordered(db, key))
                store.update_case(db, key, name, "completed" if summary["accepted"] else "failed", summary)
                if not summary["accepted"]:
                    store.withhold(db, key)
                lease.check_case_time()
            lease.check_case_time()
            lease.case_deadline = None
            if not summary["accepted"]:
                break
        with sessions.begin() as db:
            store.fence(db)
            lease.check(db)
            completed = store.ordered(db, key)
            store.emit(db, key, "publishing")
        with sessions() as db:
            store.stable(db)
            original_data = evidence.ancestor(db, root, job)
        outcome = publication.seal(job, completed, original_data)
        accepted = outcome == profile.SUCCESS[job["operation"]]
        with sessions.begin() as db:
            store.fence(db)
            store.verify_approval(db, lease.check(db), completed)
            if store.ordered(db, key) != completed:
                raise ValueError("Study changed during publication")
            store.register(db, key, publication.version, publication.records)
            lease.check(db)
            if accepted:
                store.finish(db, key, "completed", outcome=outcome)
            else:
                store.finish(db, key, "failed", summary["reason"], outcome)
        return {"accepted": accepted}
    except Exception as error:
        lease.fail(error, await_idle=await_idle)
        print("Firmware MMIO study stopped:", key, type(error).__name__, flush=True)
        return {"accepted": False}
    finally:
        stop.set()
        pulse.join(2)


def deliver(key):
    from .firmware_transport import ping, simulate
    # A delayed or duplicate delivery must not consume a lease against a busy
    # simulator. A still-queued intent remains eligible for outbox delivery.
    if not profile.valid(key) or not enabled() or not ping():
        return {"accepted": False}
    return execute(key, sessions=worker_sessions(), simulate=simulate, await_idle=True)


def _dispatch_queue():
    # RQ's blocking worker dequeue needs a long read timeout. The monitor
    # must never borrow that pool for health checks or outbox writes.
    from redis import Redis
    from redis.backoff import NoBackoff
    from redis.retry import Retry
    from rq import Queue
    from rq.serializers import JSONSerializer

    connection = Redis(unix_socket_path="/broker/valkey", socket_connect_timeout=2,
                       socket_timeout=2, retry=Retry(NoBackoff(), 0))
    return Queue(QUEUE, connection=connection, serializer=JSONSerializer)


def _monitor(worker, queue, stop, sessions):
    from .firmware_transport import ping
    while not stop.is_set() and enabled():
        try:
            registered = bool(queue.connection.ping() and queue.connection.exists(worker.key))
        except Exception:
            registered = False
        try:
            simulator = ping()
        except Exception:
            simulator = False
        try:
            with tempfile.NamedTemporaryFile(dir=HEALTH.parent, prefix=".health-", delete=False) as stage:
                stage.write(encoded(dict(timestamp=time.time(), generation=current()["generation"],
                                         release=profile.release_id(), worker=registered, queue=registered,
                                         simulator=simulator, export=registered)))
                os.fchmod(stage.fileno(), 0o644)
            try:
                Path(stage.name).replace(HEALTH)
            except OSError:
                Path(stage.name).unlink(missing_ok=True)
                raise
        except Exception as exc:
            print("Firmware MMIO handoff unavailable:", type(exc).__name__, flush=True)
        # Preserve SQL expiry and cancellation even during broker or health
        # handoff faults. Do not turn a busy sample into immediate readiness.
        try:
            reconcile_once(sessions, queue if registered and simulator else None,
                           idle=lambda: simulator and ping())
        except Exception as exc:
            print("Firmware MMIO reconciliation held:", type(exc).__name__, flush=True)
        stop.wait(1)


def work():
    global _worker_deadline
    from redis import Redis
    from rq import Queue, SimpleWorker
    from rq.serializers import JSONSerializer

    class StudyWorker(SimpleWorker):
        def execute_job(self, job, queue):
            if (queue.name != QUEUE or job.func_name != TARGET or job.instance is not None
                    or len(job.args) != 1 or not profile.valid(job.args[0]) or job.kwargs
                    or job.timeout not in TIMEOUTS.values() or job._success_callback_name
                    or job._failure_callback_name or job._stopped_callback_name):
                raise RuntimeError("Unexpected Firmware MMIO delivery")
            return super().execute_job(job, queue)

    if not enabled():
        raise RuntimeError("No study grant")
    _worker_deadline = time.monotonic() + min(28800, current()["expires_at"] - time.time())
    connection = Redis(unix_socket_path="/broker/valkey", socket_connect_timeout=3)
    queue = Queue(QUEUE, connection=connection, serializer=JSONSerializer)
    worker = StudyWorker([queue], connection=connection, serializer=JSONSerializer, worker_ttl=TIMEOUT + 120)
    sessions = worker_sessions()
    with sessions() as db:
        store.verify_role(db, "vf_worker")
        if store.workspace(db) != current()["workspace_id"]:
            raise RuntimeError("Wrong Firmware MMIO workspace")
    stop = threading.Event()
    dispatch = _dispatch_queue()
    monitor = threading.Thread(target=_monitor, args=(worker, dispatch, stop, sessions), daemon=True)
    monitor.start()
    try:
        worker.work(logging_level="WARNING")
    finally:
        stop.set()
        monitor.join(7)
        dispatch.connection.close()
        HEALTH.unlink(missing_ok=True)


if __name__ == "__main__":
    from veriforge.core import firmware_runtime
    firmware_runtime.work()
