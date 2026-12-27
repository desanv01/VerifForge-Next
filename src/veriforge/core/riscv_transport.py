"""Single-flight fixed PicoRV32 simulator on a private, worker-only Unix socket."""
from __future__ import annotations

import base64
from contextlib import ExitStack
import hashlib
import importlib.metadata
import os
from pathlib import Path
import platform
import re
import select
import shutil
import signal
import socket
import stat
import struct
import subprocess
import tempfile
import threading
import time

from veriforge.riscv import study, validation
from veriforge.riscv.disassembly import listing
from veriforge.riscv.runner import _read_bounded, run_experiment
from veriforge.rtl.runner import _environment, digest, encoded, strict_json

SOCKET = "/rpc/simulator"
FRAME_LIMIT = 4 * ((study.MAX_BYTES + 2) // 3) + 16 * 1024
CACHE = Path("/tmp/veriforge-riscv-ccache")


def qualification():
    """Run once at isolated simulator startup, before any job is admitted."""
    from find_libpython import find_libpython

    if (platform.system() != "Linux" or platform.machine() != "x86_64" or os.getuid() == 0
            or not find_libpython() or tempfile.gettempdir() != "/tmp"):
        raise RuntimeError("A non-root Linux amd64 RV32I simulator with /tmp is required")
    binaries = {}
    for name in study.BINARIES:
        path = shutil.which(name)
        if not path:
            raise RuntimeError("Missing RISC-V simulator tool: " + name)
        with Path(path).open("rb") as stream:
            binaries[name] = hashlib.file_digest(stream, "sha256").hexdigest()

    def version(name):
        return subprocess.check_output([name, "--version"], env=_environment(),
                                       text=True, timeout=5).splitlines()[0]

    versions = study.TOOLS
    if (platform.python_version() != versions["python"]
            or any(importlib.metadata.version(k) != versions[k] for k in ("cocotb", "pydantic"))
            or version("verilator") != versions["verilator"]
            or version("riscv64-unknown-elf-gcc") != versions["riscv-gcc"]
            or version("g++").split()[-1] != versions["g++"]
            or version("make") != "GNU Make " + versions["make"]
            or any(version("riscv64-unknown-elf-" + k).split()[-1] != versions["binutils"]
                   for k in ("objdump", "objcopy"))
            or Path("/opt/spike/UPSTREAM_REVISION").read_text().strip() != versions["spike-revision"]
            or Path("/opt/spike/UPSTREAM_SUBMODULES").read_text() != study.SUBMODULES):
        raise RuntimeError("Unexpected installed RISC-V runtime")
    return study.tool_receipt(binaries, digest(Path("/opt/veriforge/PACKAGE_VERSIONS").read_bytes()))


def _capture(root):
    """Read only allowlisted regular files from the now-quiescent native runner."""
    remaining, files = study.MAX_BYTES, {}

    def visit(directory):
        nonlocal remaining
        if directory.is_symlink() or directory.is_junction() or not directory.is_dir():
            raise ValueError("Invalid native evidence directory")
        for path in directory.iterdir():
            name = path.relative_to(root).as_posix()
            if name in ("reference", "assembler", "compiler", "dut", "objcopy"):
                visit(path)
                continue
            info = path.lstat()
            if name not in study.NATIVE_FILES or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("Unexpected native evidence file")
            files[name] = _read_bounded(path, min(remaining, 16 * 1024 * 1024))
            remaining -= len(files[name])

    visit(root)
    return files


def _copy_control(control, destination):
    # Only native bytes. The old runner's CI sidecar is never synthesized.
    for name in control.keys() & study.NATIVE_FILES:
        target = destination / name
        target.parent.mkdir(exist_ok=True)
        with target.open("xb") as stream:
            stream.write(control[name])


def produce(case, *, workspace_id, job_id, attempt_id, release, cancel_event, tools, control=None):
    """In-container entry point shared by the simulator and isolated CI."""
    context = study.binding(case, workspace_id, job_id, attempt_id, release)
    validation.verify_control(control, context)
    if control and encoded(tools) != control["tools.json"]:
        raise ValueError("Control toolchain differs from simulator")
    if cancel_event.is_set():
        raise InterruptedError("Study revoked")
    with ExitStack() as stack:
        # Preserve deterministic native command bytes while refusing any stale
        # scratch path. Even the compiler cache is private to this execution.
        for path in (study.OUTPUT, CACHE):
            path.mkdir(mode=0o700)
            stack.callback(shutil.rmtree, path)
        parent = None
        if case == "control-saved-replay":
            parent = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="rv32-parent-")))
            _copy_control(control, parent)
        run_experiment(study.experiment(case), study.OUTPUT, cancel_event=cancel_event, saved_program=parent)
        if cancel_event.is_set():
            raise InterruptedError("Study revoked")
        files = _capture(study.OUTPUT)
        result = validation.inventory(files, case)
        if result.verdict in ("pass_within_scope", "design_mismatch"):
            files["disassembly.json"] = encoded(listing(files))
            if case == "control":
                files["objdump.txt"] = subprocess.check_output(
                    ["riscv64-unknown-elf-objdump", "-d", "-M", "numeric,no-aliases",
                     str(study.OUTPUT / "smoke.elf")], timeout=5, env=_environment())
                files["local-origin.json"] = study.origin(context, result, files)
        files.update({"sources/" + k: v for k, v in study.sources().items()})
        files["tools.json"] = encoded(tools)
        files["study-environment.json"] = study.envelope(context, result, files, control)
        validation.inventory(files, case)
        if cancel_event.is_set():
            raise InterruptedError("Study revoked")
        return files


def _release():
    value = os.environ.get("VF_RISCV_RELEASE", "")
    if not re.fullmatch("sha256:[0-9a-f]{64}", value):
        raise ValueError("Invalid installed simulator release")
    return value


def _probe():
    return dict(release=_release(), profile_sha256=digest(encoded(study.profile())),
                modules_sha256=digest(encoded(study.modules())), tools_sha256=study.installed_tools_sha256())


def _availability(busy, stopping):
    # The handler owns this lock until produce() has unwound the runner and
    # removed its private scratch, even when the worker closes the socket.
    return dict(**_probe(), idle=not busy.locked() and not stopping.is_set())


def _send(peer, record):
    data = encoded(record)
    if len(data) > FRAME_LIMIT:
        raise ValueError("Oversized RISC-V frame")
    peer.sendall(struct.pack("!I", len(data)) + data)


def _receive(peer, deadline, cancel=None, limit=FRAME_LIMIT):
    def take(count):
        data = bytearray()
        while len(data) < count:
            if cancel is not None and cancel.is_set():
                raise InterruptedError("Study revoked")
            if time.monotonic() >= deadline:
                raise TimeoutError("Simulator deadline expired")
            if not select.select([peer], [], [], .1)[0]:
                continue
            block = peer.recv(min(count - len(data), 65536))
            if not block:
                raise ConnectionError("Simulator connection closed")
            data.extend(block)
        return data

    size, = struct.unpack("!I", take(4))
    if not 0 < size <= limit:
        raise ValueError("Unexpected RISC-V frame length")
    record = strict_json(take(size))
    if type(record) is not dict:
        raise ValueError("Expected a RISC-V record")
    return record


def _encode(files):
    return {name: base64.b64encode(raw).decode("ascii") for name, raw in files.items()}


def _decode(values):
    if (type(values) is not dict or not values.keys() <= study.NATIVE_FILES | study.STUDY_FILES
            or any(type(v) is not str for v in values.values())):
        raise ValueError("Unexpected RISC-V file transmission")
    return {name: base64.b64decode(value, validate=True) for name, value in values.items()}


def ping():
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
        peer.settimeout(2)
        peer.connect(SOCKET)
        _send(peer, {"probe": True})
        reply = _receive(peer, time.monotonic() + 2, limit=1024)
        return reply.pop("idle", None) is True and reply == _probe()


def simulate(case, *, workspace_id, job_id, attempt_id, release, cancel_event, control=None):
    """The worker sends one typed request and validates the complete reply."""
    deadline = time.monotonic() + 180
    if release != _release():
        raise ValueError("Installed simulator release changed")
    context = study.binding(case, workspace_id, job_id, attempt_id, release)
    validation.verify_control(control, context)
    if cancel_event.is_set():
        raise InterruptedError("Study revoked")
    request = dict(context=context, control=_encode(control) if control else None,
                   tools_sha256=study.installed_tools_sha256())
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
        peer.settimeout(4)
        peer.connect(SOCKET)
        _send(peer, request)
        files = _decode(_receive(peer, deadline, cancel_event))
    validation.verify_case(files, case, workspace_id=workspace_id, job_id=job_id, attempt_id=attempt_id,
                           release=release, control=control)
    if cancel_event.is_set():
        raise InterruptedError("Study revoked")
    return files


def _run(peer, payload, stopping, tools):
    deadline = time.monotonic() + 180

    class Cancel:
        def is_set(self):
            return (stopping.is_set() or time.monotonic() >= deadline
                    or bool(select.select([peer], [], [], 0)[0]))

    if (set(payload) != {"context", "control", "tools_sha256"} or type(payload["context"]) is not dict
            or payload["tools_sha256"] != digest(encoded(tools))):
        raise ValueError("Unsupported simulator request")
    context = payload["context"]
    expected = study.binding(context["case"], context["workspace_id"], context["job_id"],
                             context["attempt_id"], _release())
    if expected != context:
        raise ValueError("Study request identity mismatch")
    control = _decode(payload["control"]) if payload["control"] is not None else None
    return _encode(produce(context["case"], workspace_id=context["workspace_id"], job_id=context["job_id"],
                           attempt_id=context["attempt_id"], release=context["release"],
                           cancel_event=Cancel(), tools=tools, control=control))


def serve():
    tools = qualification()
    if digest(encoded(tools)) != study.installed_tools_sha256():
        raise ValueError("Simulator toolchain differs from installed receipt")
    _probe()
    stopping = threading.Event()
    busy = threading.Lock()
    signal.signal(signal.SIGTERM, lambda *_: stopping.set())

    def handle(peer, payload):
        with peer:
            try:
                _send(peer, _run(peer, payload, stopping, tools))
            except Exception as exc:
                print("RISC-V attempt stopped", type(exc).__name__, flush=True)
            finally:
                busy.release()

    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
        server.bind(SOCKET)
        os.chmod(SOCKET, 0o660)
        server.listen(4)
        server.settimeout(.5)
        while not stopping.is_set():
            try:
                peer, _ = server.accept()
            except TimeoutError:
                continue
            try:
                peer.settimeout(4)
                payload = _receive(peer, time.monotonic() + 4)
                if payload.keys() == {"probe"} and payload["probe"] is True:
                    _send(peer, _availability(busy, stopping))
                elif busy.acquire(False):
                    threading.Thread(target=handle, args=(peer, payload)).start()
                    continue
            except (OSError, ValueError, OverflowError):
                pass
            peer.close()


if __name__ == "__main__":
    serve()
