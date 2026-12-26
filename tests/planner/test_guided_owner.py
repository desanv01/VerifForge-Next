"""Exercise host gates without user input, DNS, sockets, workers or any provider."""
import base64
import hashlib
import http.client
import io
import os
from pathlib import Path
import runpy
import socket
import ssl
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from veriforge.planner import flash, guided_context as ctx

OWNER = Path(__file__).resolve().parents[2] / "scripts" / "guided" / "owner.py"
REQUEST = ctx.preview(ctx.D1_QUESTION)
BODY, PIN = REQUEST["payload"], REQUEST["sha256"]
DUMMY = "synthetic_noncredential"


@pytest.fixture(autouse=True)
def no_egress(monkeypatch):
    def denied(*args, **kwargs):
        pytest.fail("Network use forbidden")
    for method in ("create_connection", "getaddrinfo", "socket"):
        monkeypatch.setattr(socket, method, denied)


@pytest.fixture()
def owner():
    return runpy.run_path(str(OWNER))["send"].__globals__


def test_rehearsal_host_and_backend_pins_identical(owner, monkeypatch):
    for name in ("_prompt", "_live"):
        monkeypatch.setitem(owner, name, lambda *args: pytest.fail("Live access in rehearsal"))
    grants = []
    private = owner["send"](BODY, PIN, 1, lambda: grants.append(1) or True, "rehearsal")
    assert grants == [1] and private == flash.rehearsal_receipt(BODY)
    assert flash.decode(private)["status"] == "accepted"


def test_console_required_and_invalid_request_never_claimed(owner, monkeypatch):
    def denied():
        pytest.fail("Invalid grant")
    monkeypatch.setattr(sys, "stdin", io.StringIO("not a terminal"))
    with pytest.raises(ValueError, match="interactive_console_required"):
        owner["send"](BODY, PIN, 1, denied, "live", cancelled=lambda: False)
    monkeypatch.setitem(owner, "_prompt", denied)
    with pytest.raises(ValueError, match="active_check_required"):
        owner["send"](BODY, PIN, 1, denied, "live")
    edited = ctx.preview("Does reset clear the FIFO?")
    with pytest.raises(ValueError, match="invalid_request"):
        owner["send"](edited["payload"], edited["sha256"], 1, denied, "live", cancelled=lambda: False)
    for body, pin, number, mode in [(BODY, "a" * 64, 1, "live"), (BODY, PIN, 2, "live"),
                                    (BODY, PIN, 1, "other"), (BODY + " ", ctx.digest(BODY + " "), 1, "live")]:
        with pytest.raises(ValueError):
            owner["send"](body, pin, number, denied, mode)


def test_one_use_even_on_exception(owner, monkeypatch):
    calls = []
    monkeypatch.setitem(owner, "_prompt", lambda: DUMMY)

    def attempt(body, pin, key, cancelled):
        calls.append("attempt")
        raise OSError("sensitive " + key)

    monkeypatch.setitem(owner, "_live", attempt)
    with pytest.raises(ValueError):
        owner["send"](BODY, PIN, 1, lambda: 1, "live", cancelled=lambda: False)
    assert calls == []
    private = owner["send"](BODY, PIN, 1, lambda: calls.append("invoke") or True, "live", cancelled=lambda: False)
    assert calls == ["invoke", "attempt"] and DUMMY not in str(private)
    assert flash.decode(private)["status"] == "unknown"


class FakeSocket:
    def __init__(self, raw):
        self.raw = raw

    def settimeout(self, timeout):
        assert timeout == 90

    def makefile(self, *args):
        return io.BytesIO(self.raw)


def exchange(owner, monkeypatch, raw, *, failure=None, release_key=DUMMY):
    calls = []
    timers = []

    class Client:
        def __init__(self, hostname, port, timeout, context):
            assert (hostname, port, timeout) == ("api.deepseek.com", 443, 10)
            assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
            self.sock = FakeSocket(raw)

        def connect(self):
            calls.append("connect")
            if failure:
                raise failure

        def request(self, method, path, body, headers):
            assert self.auto_open is False
            assert (method, path, body) == ("POST", "/chat/completions", BODY.encode())
            assert headers["Authorization"] == "Bearer " + DUMMY
            calls.append("post")

        def getresponse(self):
            response = http.client.HTTPResponse(self.sock)
            response.begin()
            return response

        def close(self):
            calls.append("close")

    monkeypatch.setenv("HTTPS_PROXY", "http://invalid.test")
    monkeypatch.setattr(http.client, "HTTPSConnection", Client)
    monkeypatch.setitem(owner, "_deadline",
                        lambda seconds: timers.append(seconds) or SimpleNamespace(cancel=lambda: timers.append("stop")))
    def release():
        calls.append("active")
        return release_key

    private = owner["_exchange"](BODY, PIN, release)
    expected = ["connect"]
    if not failure:
        expected.append("active")
        if release_key == DUMMY:
            expected.append("post")
    assert calls == expected + ["close"]
    assert timers == [10, "stop"]
    return private


def test_single_json_request_bounded_transfer_no_proxy(owner, monkeypatch):
    raw = b"\r\n" + base64.b64decode(flash.rehearsal_receipt(BODY)["entity_b64"])
    raw = raw.replace(b"rehearsal-", b"synthetic-")
    chunked = f"{len(raw):X}\r\n".encode() + raw + b"\r\n0\r\n\r\n"
    private = exchange(owner, monkeypatch, b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n" + chunked)
    assert private["sha256"] == hashlib.sha256(raw).hexdigest()
    assert flash.decode(private)["status"] == "accepted"


@pytest.mark.parametrize("raw,reason", [
    (b"302 Moved\r\nLocation: https://example.test\r\n\r\n{}", "redirect_refused"),
    (b"200 OK\r\nContent-Length: 100\r\n\r\n{}", "truncated"),
    (b"200 OK\r\nContent-Length: 2\r\nContent-Length: 3\r\n\r\n{}", "unsupported_encoding"),
    (b"200 OK\r\nContent-Encoding: gzip\r\n\r\n{}", "unsupported_encoding"),
    (b"200 OK\r\n\r\n" + b"X" * (flash.ENTITY_LIMIT + 200), "response_too_large"),
    (b'200 OK\r\n\r\n{"key":"' + DUMMY.encode() + b'"}', "sensitive_entity"),
], ids=["redirect", "truncated", "ambiguous_headers", "compression", "overflow", "echo"])
def test_transport_fault_no_second_post(owner, monkeypatch, raw, reason):
    private = exchange(owner, monkeypatch, b"HTTP/1.1 " + raw)
    assert flash.decode(private)["reason"] == reason
    assert private["bytes"] <= flash.ENTITY_LIMIT + 1


@pytest.mark.parametrize("failure", [TimeoutError(), OSError(), ssl.SSLError()])
def test_connect_failure_no_retry(owner, monkeypatch, failure):
    receipt = exchange(owner, monkeypatch, b"", failure=failure)
    assert flash.decode(receipt)["status"] == "unknown"


@pytest.mark.parametrize("release_key", [None, "", "partial", True])
def test_revocation_or_missing_release_prevents_post_after_tls(owner, monkeypatch, release_key):
    receipt = exchange(owner, monkeypatch, b"", release_key=release_key)
    assert flash.decode(receipt)["reason"] == "cancelled"


@pytest.mark.parametrize("cancelled", [True, False])
def test_stall_kills_child_before_return(owner, monkeypatch, cancelled):
    calls = []

    class Process:
        stdin = io.BytesIO()
        stdout = io.BytesIO()

        def poll(self):
            return None

        def kill(self):
            calls.append("kill")

        def wait(self, timeout):
            calls.append("wait")

    class Stalled:
        ident = 1

        def __init__(self, **kwargs):
            pass

        def start(self):
            calls.append("handoff")

        def is_alive(self):
            return True

        def join(self, timeout):
            assert timeout <= 5

    def launch(args, **kwargs):
        assert DUMMY not in str(args) and DUMMY not in str(kwargs)
        assert args[1:4] == ["-I", "-B", "-S"] and set(kwargs["env"]) == {"SystemRoot"}
        return Process()

    monkeypatch.setenv("SystemRoot", "test")
    monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", 0, raising=False)
    monkeypatch.setattr(subprocess, "Popen", launch)
    monkeypatch.setitem(owner, "threading", SimpleNamespace(Thread=Stalled, Event=threading.Event))
    clock = iter([0, 1, 2, 91])
    monkeypatch.setitem(owner, "time", SimpleNamespace(monotonic=lambda: next(clock)))
    monkeypatch.setitem(owner, "_job", lambda _: calls.append("contain") or (lambda: calls.append("close")))
    private = owner["_live"](BODY, PIN, DUMMY, lambda: cancelled)
    assert flash.decode(private)["reason"] == ("cancelled" if cancelled else "timeout")
    assert calls == ["contain"] + ([] if cancelled else ["handoff"]) + ["close", "kill", "wait"]


@pytest.mark.parametrize("gate", ["active", "revoked", "missing", "expired", "error"])
def test_real_pipe_thread_only_releases_on_fresh_post_tls_check(owner, monkeypatch, gate):
    # The socket and process are synthetic. Exercise the actual two-phase pipe,
    # deadline and main-thread authorization ordering, including callback faults.
    transcript = []
    release = threading.Event()
    now = [0.]
    granted = []

    class Input(io.BytesIO):
        def write(self, value):
            transcript.append(value)
            if len(transcript) == 2:
                release.set()
            return len(value)

    class Output(io.BytesIO):
        def read(self, amount):
            if amount == 1:
                assert transcript == [BODY.encode() + b"\n"]
                return owner["_TLS_READY"]
            assert release.wait(timeout=5)
            result = flash.capture(PIN, b"{}", 429, complete=True, mode="live")
            return ctx.canonical(result).encode()

    def cancelled():
        granted.append(list(transcript))
        if len(granted) == 1:
            return False
        if gate == "expired":
            now[0] = 91
        if gate == "error":
            raise OSError("lost control channel")
        return None if gate == "missing" else gate == "revoked"

    process = SimpleNamespace(stdin=Input(), stdout=Output(), poll=lambda: 0, wait=lambda timeout: 0)
    monkeypatch.setenv("SystemRoot", "test")
    monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", 0, raising=False)
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kw: process)
    monkeypatch.setitem(owner, "_job", lambda _: release.set)
    monkeypatch.setitem(owner, "_prompt", lambda: DUMMY)
    monkeypatch.setitem(owner, "time", SimpleNamespace(monotonic=lambda: now[0]))
    receipt = owner["send"](BODY, PIN, 1, lambda: True, "live", cancelled=cancelled)
    first_frame = BODY.encode() + b"\n"
    assert granted == [[], [first_frame]]
    assert transcript == [first_frame] + ([DUMMY.encode() + b"\n"] if gate == "active" else [])
    expected = {"active": "rate_limited", "revoked": "cancelled", "missing": "cancelled",
                "expired": "timeout", "error": "transport_failure"}
    assert flash.decode(receipt)["reason"] == expected[gate]


@pytest.mark.skipif(os.name != "nt", reason="Windows job object")
def test_windows_job_can_bound_an_inert_interpreter(owner):
    # No credential, application, network or service. Verify actual host ABI.
    with subprocess.Popen([sys._base_executable, "-I", "-S", "-B", "-c",
                           "import sys;sys.stdin.buffer.read();sys.exit(17)"],
                          stdin=subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW) as child:
        close = owner["_job"](child)
        assert child.poll() is None
        close()
        # Kill-on-close may use zero. Normal EOF would produce the sentinel 17.
        assert child.wait(timeout=5) != 17


def test_private_child_bootstrap_verifies_source_before_any_pipe_input(owner):
    # Empty stdin cannot supply a credential or a request. Check real isolated
    # imports, the sender pin, and refusal to start by direct CLI invocation.
    flags = [sys._base_executable, "-I", "-B", "-S"]
    bootstrap = flags + ["-c", owner["_BOOTSTRAP"], str(OWNER)]
    deadline = str(time.monotonic() + 90)
    for command in (flags + [str(OWNER)], bootstrap + [ctx.canonical(owner["_pins"]), deadline],
                    bootstrap + [ctx.canonical(dict(owner["_pins"], owner="0" * 64)), deadline]):
        result = subprocess.run(command, input=b"", capture_output=True, timeout=15)
        assert result.returncode == 1 and not result.stdout and not result.stderr
    if sys.platform == "win32":
        result = subprocess.run(bootstrap + [ctx.canonical(owner["_pins"]), "0"], input=b"",
                                capture_output=True, timeout=15)
        assert result.returncode == 124 and not result.stdout and not result.stderr


def test_control_failure_after_receipt_retains_exact_bytes(owner, monkeypatch):
    """A late failed grant poll cannot erase the response already in custody."""
    output = []
    transcript = []
    captured = flash.capture(PIN, b'{"error":"limited"}', 429, complete=True, mode="live")

    class Input(io.BytesIO):
        def write(self, value):
            transcript.append(value)
            return super().write(value)

    class Transfer:
        ident = None

        def __init__(self, target, args):
            self.ready = args[2]
            self.results = args[3]

        def start(self):
            self.ready.set()

        def is_alive(self):
            return not output

        def join(self, seconds):
            pass

    def cancelled():
        if not transcript:
            return False
        output.append(True)
        transfer[0].results.append(ctx.canonical(captured).encode())
        raise OSError("lost owner acknowledgement")

    transfer = []

    def create(**args):
        transfer.append(Transfer(**args))
        return transfer[-1]

    process = SimpleNamespace(stdin=Input(), stdout=io.BytesIO(), poll=lambda: 0, wait=lambda timeout: 0)
    monkeypatch.setenv("SystemRoot", "test")
    monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", 0, raising=False)
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kw: process)
    monkeypatch.setitem(owner, "threading", SimpleNamespace(Event=threading.Event, Thread=create))
    monkeypatch.setitem(owner, "_job", lambda _: lambda: None)
    monkeypatch.setitem(owner, "_prompt", lambda: DUMMY)
    assert owner["send"](BODY, PIN, 1, lambda: True, "live", cancelled=cancelled) == captured
    assert len(transcript) == 1
