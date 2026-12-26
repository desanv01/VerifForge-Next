"""Single foreground Guided request. The launcher owns the durable external fence.

A synchronous, kill-on-close Windows job bounds even DNS, TLS and slow trickle
responses. The private child receives nothing until containment and final grant.
No credential, response or exception text travels on command lines or stderr.
"""
import ctypes
import hashlib
import http.client
import os
from pathlib import Path
import re
import ssl
import subprocess
import sys
import threading
import time
from types import ModuleType
from typing import Callable


def _load_sources():
    # Never import planner/__init__.py (third-party deps), or trust .pyc files
    # in the host checkout. Only the launcher's three pinned source files run.
    root = Path(__file__).resolve().parents[2] / "src" / "veriforge" / "planner"
    sources = {}
    package = "_vf_guided_owner"
    sys.modules[package] = ModuleType(package)
    for name in ("usage", "guided_context", "flash"):
        path = root / (name + ".py")
        raw = path.read_bytes()
        sources[name] = hashlib.sha256(raw).hexdigest()
        if __name__ == "__main__" and sources[name] != _expected[name]:
            raise RuntimeError("sender_changed")
        module = ModuleType(package + "." + name)
        module.__package__ = package
        sys.modules[module.__name__] = module
        exec(compile(raw, str(path), "exec"), vars(module))
    return sys.modules[package + ".guided_context"], sys.modules[package + ".flash"], sources


if __name__ == "__main__" and "_expected" not in globals():
    raise SystemExit(1)
context, flash, _pins = _load_sources()
_pins["owner"] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
# Pin the reopened code before it can access the private pipe, even across
# a long interactive review. Only path, digests and deadline travel in argv.
_BOOTSTRAP = """
import hashlib, json, pathlib, sys
__file__ = sys.argv[1]
_expected = json.loads(sys.argv[2])
raw = pathlib.Path(__file__).read_bytes()
if hashlib.sha256(raw).hexdigest() != _expected["owner"]:
    raise SystemExit(1)
exec(compile(raw, __file__, "exec"))
"""
CONNECT_SECONDS = 10
TOTAL_SECONDS = 90
MAX_PIPE = 360_000
_SECRET = re.compile(r"[A-Za-z0-9._~-]{12,256}")
_TLS_READY = b"+"


def _prompt() -> str:
    if (sys.platform != "win32" or sys.stdin is not sys.__stdin__ or sys.stderr is not sys.__stderr__
            or sys.stdout is not sys.__stdout__ or not all(
                stream is not None and stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr))):
        raise ValueError("interactive_console_required")
    import msvcrt

    # getwch disables echo unconditionally. Never fall back to input/getpass.
    secret = bytearray()
    invalid = False
    sys.stderr.write("DeepSeek key for this request only (hidden, Enter to decline): ")
    sys.stderr.flush()
    deadline = time.monotonic() + 300
    try:
        while time.monotonic() < deadline:
            if not msvcrt.kbhit():
                time.sleep(0.025)
                continue
            char = msvcrt.getwch()
            if char == "\r":
                key = secret.decode("ascii")
                if not invalid and _SECRET.fullmatch(key):
                    return key
                break
            if char == "\b":
                if secret:
                    secret.pop()
            elif not char.isascii() or not char.isprintable() or len(secret) >= 256:
                # Drain the entire line under no-echo, including invalid pastes.
                invalid = True
            else:
                secret.append(ord(char))
    finally:
        secret[:] = b"\x00" * len(secret)
        sys.stderr.write("\n")
        sys.stderr.flush()
    raise ValueError("credential_declined")


def _deadline(seconds: float):
    # This watchdog only lives in the contained child. No abandoned connect or
    # blocking DNS thread survives a timeout. The host records unknown effects.
    timer = threading.Timer(seconds, os._exit, args=(124,))
    timer.daemon = True
    timer.start()
    return timer


def _exchange(body: str, sha256: str, release: Callable[[], str | None]) -> dict:
    """Exactly one HTTPS POST, no redirect, proxy, ambient client cert or retry."""
    conn = http.client.HTTPSConnection(context.HOST, port=443, timeout=CONNECT_SECONDS,
                                       context=ssl.create_default_context())
    conn.auto_open = False  # Never reconnect after the explicitly verified TLS connection.
    key = None
    status, reason, complete = None, "", False
    entity = bytearray()
    try:
        timer = _deadline(CONNECT_SECONDS)
        try:
            conn.connect()
        finally:
            timer.cancel()
        conn.sock.settimeout(TOTAL_SECONDS)
        key = release()
        if type(key) is not str or not _SECRET.fullmatch(key):
            return flash.capture(sha256, b"", None, complete=False, mode="live", reason="cancelled")
        conn.request("POST", context.PATH, body=body.encode("utf-8"),
                     headers={"Content-Type": "application/json", "Accept": "application/json",
                              "Connection": "close", "Authorization": "Bearer " + key})
        with conn.getresponse() as response:
            status = response.status
            length = response.getheader("Content-Length")
            transfer = response.getheader("Transfer-Encoding")
            if (response.getheader("Content-Encoding", "identity").lower() != "identity"
                    or (transfer and (transfer.lower() != "chunked" or length is not None))
                    or (length is not None and not re.fullmatch(r"[0-9]{1,16}", length))):
                reason = "unsupported_encoding"
            else:
                while len(entity) <= flash.ENTITY_LIMIT:
                    chunk = response.read1(min(8192, flash.ENTITY_LIMIT + 1 - len(entity)))
                    if not chunk:
                        complete = length is None or len(entity) == int(length)
                        break
                    entity.extend(chunk)
    except TimeoutError:
        reason = "timeout"
    except (OSError, http.client.HTTPException, ValueError):
        reason = "transport_failure"
    finally:
        conn.close()
    return flash.capture(sha256, bytes(entity), status, complete=complete, mode="live",
                         reason=reason, secret=key)


def _job(process):
    """Attach the still-empty child to an unnamed kill-on-close Windows Job."""
    from ctypes import wintypes

    class Basic(ctypes.Structure):
        _fields_ = [("process_time", ctypes.c_int64), ("job_time", ctypes.c_int64),
                    ("flags", wintypes.DWORD), ("min_ws", ctypes.c_size_t),
                    ("max_ws", ctypes.c_size_t), ("active", wintypes.DWORD),
                    ("affinity", ctypes.c_size_t), ("priority", wintypes.DWORD),
                    ("scheduling", wintypes.DWORD)]

    class Extended(ctypes.Structure):
        _fields_ = [("basic", Basic), ("io", ctypes.c_uint64 * 6), ("memory", ctypes.c_size_t * 4)]

    win = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = wintypes.HANDLE
    win.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
    win.CreateJobObjectW.restype = handle
    win.CloseHandle.argtypes = (handle,)
    win.AssignProcessToJobObject.argtypes = (handle, handle)
    win.SetInformationJobObject.argtypes = (handle, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
    job = win.CreateJobObjectW(None, None)
    if not job:
        raise OSError("containment_failed")
    limits = Extended()
    limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if (not win.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits))
            or not win.AssignProcessToJobObject(job, int(process._handle))):
        win.CloseHandle(job)
        raise OSError("containment_failed")
    return lambda: win.CloseHandle(job)


def _release() -> str | None:
    """Child waits after TLS. EOF, a partial line or a rejected grant cannot POST."""
    sys.stdout.buffer.write(_TLS_READY)
    sys.stdout.buffer.flush()
    frame = sys.stdin.buffer.readline(258)
    return frame[:-1].decode("ascii") if frame.endswith(b"\n") else None


def _child() -> int:
    if (sys.platform != "win32" or not sys.flags.isolated or not sys.flags.no_site
            or not sys.dont_write_bytecode or sys.stdin.isatty() or sys.stdout.isatty()):
        return 1
    # Windows uses the same monotonic clock across processes. Keep the original
    # deadline even if Python startup or the parent's active check is slow.
    remaining = float(sys.argv[3]) - time.monotonic()
    if not 0 < remaining <= TOTAL_SECONDS:
        return 124
    _deadline(remaining)
    # No credential in this first frame. Only a reviewed live body may connect.
    frame = sys.stdin.buffer.readline(context.BODY_LIMIT + 2)
    if not frame.endswith(b"\n"):
        return 1
    body = frame[:-1].decode("utf-8")
    sha256 = context.digest(body)
    user = context.parse(context.parse(body)["messages"][1]["content"])
    context.validate_body(body, sha256, 2 if "checked" in user else 1, live=True)
    receipt = _exchange(body, sha256, _release)
    sys.stdout.buffer.write(context.canonical(receipt).encode("ascii"))
    return 0


def _pipe(process, body, ready, output):
    try:
        process.stdin.write(body.encode() + b"\n")
        process.stdin.flush()
        prefix = process.stdout.read(1)
        if prefix == _TLS_READY:
            ready.set()
            prefix = b""
        # TLS faults return a receipt directly, without a credential request.
        output.append(prefix + process.stdout.read(MAX_PIPE + 1))
    except (OSError, ValueError):
        pass


def _live(body, sha256, key, cancelled):
    """One attempt, even on disconnect. Bound transfer and collect owned process."""
    def unknown(reason):
        return flash.capture(sha256, b"", None, complete=False, mode="live", reason=reason)

    deadline = time.monotonic() + TOTAL_SECONDS
    process = subprocess.Popen(
        # A venv redirector can start a grandchild before job assignment.
        [sys._base_executable, "-I", "-B", "-S", "-c", _BOOTSTRAP,
         str(Path(__file__).resolve()), context.canonical(_pins), str(deadline)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        env={"SystemRoot": os.environ["SystemRoot"]}, close_fds=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    close_job = thread = None
    try:
        close_job = _job(process)
        if cancelled() is not False:
            return unknown("cancelled")
        if time.monotonic() >= deadline:
            return unknown("timeout")
        ready = threading.Event()
        released = False
        output = []
        thread = threading.Thread(target=_pipe, args=(process, body, ready, output))
        thread.start()
        while thread.is_alive():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return unknown("timeout")
            thread.join(min(1.0 if released else 0.025, remaining))
            if not thread.is_alive() or not ready.is_set():
                continue
            # A fresh authoritative check after TLS gates the only credential
            # handoff. No truthy/falsy coercion and no stale pre-connect check.
            try:
                revoked = cancelled() is not False
            except (Exception, KeyboardInterrupt):
                # A failed control poll may race with a completed provider
                # response. Never release a key on a missing authorization.
                if released and output:
                    break
                raise
            if revoked:
                if released and output:
                    # Preserve an already collected late receipt. Only the
                    # durable owner can settle it under the current fence.
                    break
                return unknown("cancelled")
            if not released:
                if time.monotonic() >= deadline:
                    return unknown("timeout")
                process.stdin.write(key.encode("ascii") + b"\n")
                process.stdin.flush()
                released = True
        result = process.wait(timeout=max(0, deadline - time.monotonic()))
        if result == 124:
            return unknown("timeout")
        if result or not output or len(output[0]) > MAX_PIPE:
            return unknown("transport_failure")
        receipt = context.parse(output[0].decode("ascii"))
        if (receipt["mode"] != "live" or receipt["request_sha256"] != sha256
                or (not released and receipt["http_status"] is not None)):
            return unknown("transport_failure")
        flash.decode(receipt)
        return receipt
    finally:
        if close_job:
            close_job()
        if process.poll() is None:
            process.kill()
        process.wait(timeout=5)
        if thread and thread.ident is not None:
            thread.join(5)
        process.stdin.close()
        process.stdout.close()


def send(body: str, sha256: str, round_number: int, authorize: Callable[[], bool],
         mode: str, *, cancelled: Callable[[], bool] | None = None) -> dict:
    """Authorize once after local validation and prompt. No retries, ever."""
    context.validate_body(body, sha256, round_number, live=mode == "live")
    if mode not in ("live", "rehearsal"):
        raise ValueError("invalid_mode")
    if mode == "live" and not callable(cancelled):
        raise ValueError("active_check_required")
    key = _prompt() if mode == "live" else None
    if authorize() is not True:
        raise ValueError("grant_unavailable")
    if mode == "rehearsal":
        return flash.rehearsal_receipt(body)
    try:
        return _live(body, sha256, key, cancelled)
    except (Exception, KeyboardInterrupt):
        return flash.capture(sha256, b"", None, complete=False, reason="transport_failure", mode="live")


if __name__ == "__main__":
    try:
        outcome = _child()
    except BaseException:
        outcome = 1
    raise SystemExit(outcome)
