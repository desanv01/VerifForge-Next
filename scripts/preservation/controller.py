"""Installed single-run controller. Keep engine access out of the HTTP process."""
import json
import multiprocessing
import os
import signal
import sys
import threading
import time

from .authority import Authority, MigrationInterrupted
from .journal import digest, encoded, read_file, require, unique


def receive(pipe):
    return json.loads(pipe.recv_bytes(1024*1024),object_pairs_hook=unique)


class Remote:
    """Browser-side transport only. No approval secret, private custody data or engine."""

    def __init__(self, pipe, stop):
        self.pipe, self.stop = pipe, stop
        self.admitted = None

    def request(self, message):
        self.pipe.send_bytes(encoded(message))
        return receive(self.pipe)

    def available(self):
        return self.request("inventory")

    def preview(self, stage, generation):
        return self.request(dict(preview=stage, generation=generation))

    def revoke(self):
        if not self.stop.is_set():
            self.request("revoke")

    def approve(self, operation, fingerprint, supplied):
        accepted = self.request(dict(approve=operation, fingerprint=fingerprint, proof=supplied))
        if accepted is True:
            self.admitted = dict(operation=operation, fingerprint=fingerprint)
            return True
        return False

    def operate(self, stage, progress, cancelled):
        admission, self.admitted = self.admitted, None
        self.pipe.send_bytes(encoded(dict(execute=stage, **admission)))
        try:
            while True:
                message = receive(self.pipe)
                if "progress" in message:
                    progress(message["progress"])
                elif "poll" in message:
                    self.pipe.send_bytes(encoded(bool(self.stop.is_set() or cancelled())))
                elif "result" in message:
                    return message["result"]
                elif "interrupted" in message:
                    raise MigrationInterrupted(message["interrupted"], message["checks"])
                else:
                    raise RuntimeError("Unconfirmed action")
        except (EOFError, OSError):
            if stage == "migrate":
                raise MigrationInterrupted("unknown", []) from None
            raise


def window(pipe, stop, ready, review, dist, identity, writer):
    # Only the private review directory, compiled frontend and a small JSON
    # protocol are supplied. Never inherit Docker configuration or a DB handle.
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    os.chdir(review)
    for key in list(os.environ):
        if key.upper() not in ("SYSTEMROOT","WINDIR","TEMP","TMP"):
            del os.environ[key]
    from .server import serve

    def commands():
        stop.wait()
        yield "stop"

    try:
        sys.stdin = commands()
        remote = Remote(pipe, stop)
        ready.set()
        serve(review, dist, *identity, writer, remote.operate, remote.available, remote)
    finally:
        pipe.close()


def migration_outcome(folder):
    """A submission can commit before either the acknowledgment or the final checks."""
    submission = folder / "migration-submission.json"
    if not os.path.lexists(submission) or os.path.lexists(folder / "migration.json"):
        return None
    try:
        request = json.loads(read_file(submission, 16384), object_pairs_hook=unique)
        reply = json.loads(read_file(folder / "migration-return.json", 16384), object_pairs_hook=unique)
        if reply["outcome"] == "acknowledged" and reply["request"] == digest(request):
            return "acknowledged"
    except (KeyError, OSError, TypeError, ValueError):
        pass
    return "unknown"


def announce(message):
    print(message, flush=True)


def broker(host, stop, identity, flow, issues):
    """Own the only engine admission path and close the channel on protocol errors."""
    authority = Authority(identity, flow, announce)

    def send(obj):
        host.send_bytes(encoded(obj))

    def cancel():
        if stop.is_set() or time.monotonic() >= authority.deadline:
            return True
        send({"poll":True})
        if not host.poll(10):
            stop.set()
            issues.append("Child unavailable")
            return True
        return receive(host) is not False or stop.is_set() or time.monotonic() >= authority.deadline

    def progress(text):
        authority.progress()
        print("Phase",text,flush=True)
        send({"progress":text})

    try:
        while not stop.is_set():
            if not host.poll(.25):
                continue
            item = receive(host)
            if item == "inventory":
                send(flow.availability() if flow else
                     dict(ready=False, source="Saved rehearsal", destination="Read-only history",
                          pin=identity[2], reason="Archived run. New actions unavailable."))
                continue
            require(flow and not stop.is_set())
            if item == "revoke":
                authority.revoke()
                send(True)
                continue
            require(isinstance(item, dict))
            if item.keys() == {"preview", "generation"}:
                send(authority.preview(item["preview"], item["generation"]))
                continue
            if item.keys() == {"approve", "fingerprint", "proof"}:
                send(authority.approve(item["approve"], item["fingerprint"], item["proof"]))
                continue
            require(item.keys() == {"execute", "operation", "fingerprint"})
            stage = item["execute"]
            authority.start(stage, item["operation"], item["fingerprint"])
            try:
                result = flow.operate(stage, progress, cancel)
            except Exception:
                flow.engine = None
                announce(f"Hold {stage}. Retain this run for reconciliation.")
                checks = flow.checks if flow.checks and flow.checks[-1]["match"] is False else []
                outcome = migration_outcome(flow.private) if stage == "migrate" else None
                if outcome:
                    send({"interrupted": outcome, "checks": checks})
                elif checks:
                    send({"result": {"checks": checks}})
                else:
                    send({"failed": True})
            else:
                authority.complete()
                send({"result": result})
    except EOFError:
        if not stop.is_set():
            issues.append("Child disconnected")
    except Exception:
        issues.append("Channel lost")
    finally:
        host.close()
        stop.set()


def console(stop):
    # Avoid holding a buffered stdin lock during interpreter shutdown if the
    # browser process exits before the operator enters a command.
    try:
        pending = b""
        while not stop.is_set():
            chunk = os.read(sys.stdin.fileno(), 1024)
            if not chunk:
                break
            *lines, pending = (pending + chunk).split(b"\n")
            if any(line.strip().lower() == b"stop" for line in lines) or len(pending) > 1024:
                break
    finally:
        stop.set()


def launch(root, base, identity, writer, flow):
    run_id, revision, release = identity
    ctx = multiprocessing.get_context("spawn")
    host, client = ctx.Pipe()
    stop = ctx.Event()
    ready = ctx.Event()
    child = ctx.Process(target=window, args=(client, stop, ready, root/"review", base/"web", identity, writer))
    issues = []

    print("Run",run_id,flush=True)
    print("Revision",revision,"Release",release,flush=True)
    print("Use the private codes in this window. Enter stop to end the session.",flush=True)
    thread = threading.Thread(target=broker, args=(host, stop, identity, flow, issues))
    try:
        child.start()
        client.close()
        thread.start()
        # Windows spawn closes inherited stdin. Reading from the console before
        # this point can block that close when both processes share a pipe.
        deadline = time.monotonic() + 30
        while not ready.wait(.1):
            require(child.is_alive() and not stop.is_set() and time.monotonic() < deadline)
        threading.Thread(target=console, args=(stop,), daemon=True).start()
        while child.is_alive() and not stop.wait(.25):
            pass
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        client.close()
        if thread.ident is not None:
            thread.join()
        host.close()
        if child.pid is not None:
            if not ready.is_set() and child.is_alive():
                child.terminate()  # No request or engine access before readiness.
            child.join()
    require(child.exitcode == 0 and not issues)


def session(root, base, identity, writer):
    from .engine import Engine
    from .workflow import Workflow

    run_id, revision, release = identity
    flow = Workflow(root, revision, release, Engine(run_id, base)) if writer else None
    try:
        if flow:
            try:
                flow.precheck()
            except Exception:
                flow.engine = None
                announce("Preflight held. Check local tools, engine and capacity. No capture approved.")
        launch(root, base, identity, writer, flow)
    finally:
        if flow and flow.preflight:
            flow.e.settle()
    print("Session closed",flush=True)
