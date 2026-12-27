"""Single-flight firmware simulator on the private worker Unix socket."""
import base64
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
import sys
import tempfile
import threading
import time

from veriforge.firmware import study, validation
from veriforge.firmware.executable import prepare_executable_case
from veriforge.rtl.runner import _environment, digest, encoded, strict_json

SOCKET = "/rpc/simulator"
FRAME_LIMIT = 4 * ((study.MAX_BYTES + 2) // 3) + 16 * 1024


def qualification():
    """Probe once, on the simulator side. Saved cases launch no firmware tools."""
    from find_libpython import find_libpython

    if (platform.system() != "Linux" or platform.machine() != "x86_64" or os.getuid() == 0
            or tempfile.gettempdir() != "/tmp"):
        raise RuntimeError("A non-root Linux amd64 firmware simulator with /tmp is required")
    versions = study.versions(sys.executable)
    study.profile()

    def first(*command):
        return subprocess.check_output(command, env=_environment(), text=True, timeout=5).splitlines()[0]

    binaries = {k: shutil.which(k) for k in (*study.BINARIES, "verilator_bin")}
    binaries.update(python=sys.executable, libpython=find_libpython(),
                    cc1=first("riscv64-unknown-elf-gcc", "-print-prog-name=cc1"))
    hashes = {}
    for name, path in binaries.items():
        if not path or not Path(path).is_absolute():
            raise RuntimeError("Missing firmware simulator tool: " + name)
        with Path(path).open("rb") as stream:
            hashes[name] = hashlib.file_digest(stream, "sha256").hexdigest()
    if (platform.python_version() != versions["python"]
            or any(importlib.metadata.version(k) != versions[k] for k in ("cocotb", "pydantic"))
            or first("verilator", "--version") != versions["verilator"]
            or first("riscv64-unknown-elf-gcc", "--version") != versions["riscv-gcc"]
            or first("g++", "--version").split()[-1] != versions["g++"]
            or first("make", "--version") != "GNU Make " + versions["make"]
            or any(first("riscv64-unknown-elf-" + k, "--version").split()[-1] != versions["binutils"]
                   for k in ("objdump", "objcopy", "readelf", "as", "ld"))):
        raise RuntimeError("Unexpected installed firmware runtime")
    packages = sorted((d.name, d.version) for d in importlib.metadata.distributions())
    native = subprocess.check_output(["dpkg-query", "-W"], env=_environment(), timeout=5)
    return study.tool_receipt(sys.executable, hashes, digest(encoded(packages) + native))


def _capture(root):
    """Exclude Verilator intermediates. Refuse unknown files, links and overflows."""
    remaining, files = study.MAX_BYTES, {}

    def visit(directory):
        nonlocal remaining
        for path in directory.iterdir():
            name = path.relative_to(root).as_posix()
            info = path.lstat()
            if name in ("logs", "build") and stat.S_ISDIR(info.st_mode):
                if name == "logs":
                    visit(path)
                continue
            if (name not in study.NATIVE_FILES or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                    or info.st_size > min(remaining, study.MAX_FILE_BYTES)):
                raise ValueError("Unexpected firmware output")
            files[name] = path.read_bytes()
            remaining -= len(files[name])

    visit(root)
    return files


def _invoke(cancel, command, stdout, stderr, deadline, *, root, cap):
    """Supervise the whole process group, including a nested Verilator build."""
    if cancel.is_set():
        raise InterruptedError("Firmware run revoked")
    if time.monotonic() >= deadline:
        raise TimeoutError("Firmware producer deadline expired")
    stdout.parent.mkdir(exist_ok=True)
    started = time.monotonic()
    env = dict(study.controller.environment(worker=True), PYTHONNOUSERSITE="1", LANG="C.UTF-8")
    with stdout.open("xb") as out, stderr.open("xb") as err:
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                                   env=env, cwd=root, start_new_session=True)
        try:
            while True:
                if cancel.is_set():
                    raise InterruptedError("Firmware run revoked")
                if time.monotonic() >= deadline:
                    raise TimeoutError("Firmware producer deadline expired")
                if study.controller.bytes_under(root) > cap:
                    raise ValueError("Firmware evidence allowance exceeded")
                if process.poll() is not None:
                    break
                time.sleep(.1)
            if process.returncode:
                raise study.controller.GateError("process exit " + str(process.returncode))
        finally:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait(timeout=5)
    return dict(argv=list(command), returncode=0, wall_seconds=time.monotonic() - started)


def produce(case, *, workspace_id, job_id, attempt_id, release, cancel_event, tools, parent=None):
    """No mutable workspace inputs. Fresh HDL build for every invocation."""
    context = study.binding(case, workspace_id, job_id, attempt_id, release)
    validation.verify_parent(parent, context)
    if parent and encoded(tools) != parent["tools.json"]:
        raise ValueError("Firmware parent differs from qualified runtime")
    if tools["versions"]["interpreter"] != sys.executable:
        raise ValueError("Unexpected simulator interpreter")
    if cancel_event.is_set():
        raise InterruptedError("Firmware run revoked")
    plan = study.plan(case)
    saved = context["mode"] == "saved_program"
    started = time.monotonic()
    deadline = started + plan.wall_time_seconds
    root = study.OUTPUT
    native = study.controller
    record = dict(schema_version="firmware.execution.v1", completed=False, fixture_id=plan.fixture_id,
                  replay=saved, commands=[])
    root.mkdir(mode=0o700)  # Refuse stale scratch. Remove only the directory we created.
    try:
        if saved:
            for name in (*native.PREPARED, *study.PROGRAM, "candidate.diff"):
                if name in parent:
                    (root / name).write_bytes(parent[name])
            record["replay_original_hash"] = digest(parent["execution.json"])
        else:
            prepare_executable_case(plan, root)

        def invoke(command, *args, **kwargs):
            # Keep the native seven-step recipe. Record our extra monitor
            # entry point before launching so failed receipts are truthful.
            if command == (sys.executable, "-m", "veriforge.firmware.sim_job", str(root)):
                command = (sys.executable, "-m", "veriforge.firmware.monitor", str(root))
                record["commands"][-1]["argv"] = list(command)
            return _invoke(cancel_event, command, *args, **kwargs)

        def validate(path):
            native.validate_program(path)
            snapshot = _capture(path)
            validation.preparation(snapshot, case)
            validation.program(snapshot, case)

        try:
            native.execute_steps(root, deadline, saved, invoke=invoke, validate=validate, records=record["commands"])
            record["completed"] = True
        except native.GateError as exc:
            if cancel_event.is_set():
                raise InterruptedError("Firmware run revoked") from exc
            record["error"] = str(exc)[:512]
        record["wall_seconds"] = time.monotonic() - started
        if record["wall_seconds"] >= plan.wall_time_seconds:
            raise TimeoutError("Firmware producer deadline expired")
        files = _capture(root)
        record["files"] = {name: digest(raw) for name, raw in files.items()}
        files["execution.json"] = encoded(record)
    finally:
        shutil.rmtree(root)
    if cancel_event.is_set():
        raise InterruptedError("Firmware run revoked")
    files["tools.json"] = encoded(tools)
    files["local-origin.json"] = study.origin(context, files, parent)
    files["check.json"] = encoded(validation.check(files, case))
    files["study-environment.json"] = study.envelope(context, files)
    validation.inventory(files)
    return files


def _release():
    value = os.environ.get("VF_FIRMWARE_RELEASE", "")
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
        raise ValueError("Oversized firmware frame")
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
        raise ValueError("Unexpected firmware frame length")
    record = strict_json(take(size))
    if type(record) is not dict:
        raise ValueError("Expected a firmware record")
    return record


def _encode(files):
    return {name: base64.b64encode(raw).decode("ascii") for name, raw in files.items()}


def _decode(values):
    if (type(values) is not dict or not values.keys() <= study.NATIVE_FILES | study.STUDY_FILES
            or any(type(v) is not str for v in values.values())):
        raise ValueError("Unexpected firmware file transmission")
    return {name: base64.b64decode(value, validate=True) for name, value in values.items()}


def ping():
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
        peer.settimeout(2)
        peer.connect(SOCKET)
        _send(peer, {"probe": True})
        reply = _receive(peer, time.monotonic() + 2, limit=1024)
        return reply.pop("idle", None) is True and reply == _probe()


def simulate(case, *, workspace_id, job_id, attempt_id, release, cancel_event, parent=None):
    """The worker sends one typed request and validates the complete reply."""
    deadline = time.monotonic() + 180
    if release != _release():
        raise ValueError("Installed simulator release changed")
    context = study.binding(case, workspace_id, job_id, attempt_id, release)
    validation.verify_parent(parent, context)
    if cancel_event.is_set():
        raise InterruptedError("Study revoked")
    request = dict(context=context, parent=_encode(parent) if parent else None,
                   tools_sha256=study.installed_tools_sha256())
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
        peer.settimeout(4)
        peer.connect(SOCKET)
        _send(peer, request)
        response = _receive(peer, deadline, cancel_event)
        if response == {"error": "producer_timeout"}:
            raise TimeoutError("Firmware producer reached its deadline")
        files = _decode(response)
    validation.verify_case(files, case, workspace_id=workspace_id, job_id=job_id, attempt_id=attempt_id,
                           release=release, parent=parent)
    if cancel_event.is_set():
        raise InterruptedError("Study revoked")
    return files


def _run(peer, payload, stopping, tools):
    deadline = time.monotonic() + 180

    class Cancel:
        def is_set(self):
            return (stopping.is_set() or time.monotonic() >= deadline
                    or bool(select.select([peer], [], [], 0)[0]))

    if (set(payload) != {"context", "parent", "tools_sha256"} or type(payload["context"]) is not dict
            or payload["tools_sha256"] != digest(encoded(tools))):
        raise ValueError("Unsupported simulator request")
    context = payload["context"]
    expected = study.binding(context["case"], context["workspace_id"], context["job_id"],
                             context["attempt_id"], _release())
    if expected != context:
        raise ValueError("Study request identity mismatch")
    parent = _decode(payload["parent"]) if payload["parent"] is not None else None
    return _encode(produce(context["case"], workspace_id=context["workspace_id"], job_id=context["job_id"],
                           attempt_id=context["attempt_id"], release=context["release"],
                           cancel_event=Cancel(), tools=tools, parent=parent))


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
                try:
                    response = _run(peer, payload, stopping, tools)
                except TimeoutError:
                    response = {"error": "producer_timeout"}
                _send(peer, response)
            except Exception as exc:
                print("firmware attempt stopped", type(exc).__name__, flush=True)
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
