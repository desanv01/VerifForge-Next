"""Single-flight axi_lite simulator. The worker alone owns the evidence store."""
from __future__ import annotations

import base64
import errno
import os
from pathlib import Path
import re
import select
import signal
import socket
import struct
import subprocess
import tempfile
import threading
import time
from uuid import UUID

from veriforge.axi_lite.runner import run_experiment
from veriforge.contracts import ArtifactReference, AttemptResult, Verdict
from veriforge.rtl.runner import digest, encoded, strict_json
from .axi_lite_profile import MAX_BYTES, expand, harness_identity, preset, validate_plan

SOCKET = "/rpc/simulator"
REQUEST = 96 * 1024
REPLY = 6 * 1024 * 1024
RELEASE = re.compile("sha256:[0-9a-f]{64}")
OUTPUT_FILES = frozenset((
    "result.json", "binding.json", "check.json", "checker-contracts.py", "built.marker", "checker.py",
    "contract.json", "dump.vcd", "environment.json", "execution.log", "experiment.json",
    "job.json", "registers.sv", "observed.json", "results.xml", "stimulus.json",
))


def _release():
    release = os.environ["VF_AXI_LITE_RELEASE"]
    if not RELEASE.fullmatch(release):
        raise ValueError("Invalid simulator release")
    return release


def _send(peer, value, limit):
    raw = encoded(value)
    if len(raw) > limit:
        raise ValueError("Oversized simulator frame")
    peer.sendall(struct.pack("!I", len(raw)) + raw)


def _receive(peer, limit, cancel=None):
    deadline = time.monotonic() + (160 if cancel is not None else 4)

    def take(n):
        data = bytearray()
        while len(data) < n:
            if cancel is not None and cancel.is_set():
                raise InterruptedError("Run revoked")
            if time.monotonic() >= deadline:
                raise TimeoutError("Simulator connection timed out")
            if not select.select([peer], [], [], .15)[0]:
                continue
            chunk = peer.recv(min(65536, n - len(data)))
            if not chunk:
                raise ConnectionError("Simulator disconnected")
            data.extend(chunk)
        return data

    size, = struct.unpack("!I", take(4))
    if not 0 < size <= limit:
        raise ValueError("Invalid simulator frame length")
    value = strict_json(take(size))
    if type(value) is not dict:
        raise ValueError("Expected one simulator record")
    return value


def _exchange(payload, limit, cancel=None):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
        peer.settimeout(2)
        peer.connect(SOCKET)
        _send(peer, payload, REQUEST)
        return _receive(peer, limit, cancel)


def _probe():
    preset()
    return {"release": _release(), **harness_identity()}


def ping():
    return _exchange({"probe": True}, REQUEST) == _probe()


def binding(attempt_id, result, release):
    if (type(attempt_id) is not str or str(UUID(attempt_id)) != attempt_id
            or not RELEASE.fullmatch(release)):
        raise ValueError("Invalid axi_lite execution binding")
    return encoded({"attempt_id": attempt_id, "runner_attempt_id": result.attempt_id,
                    "release": release, "experiment_id": result.experiment_id})


def _check_inventory(files):
    if (not files.keys() <= OUTPUT_FILES or "result.json" not in files
            or sum(map(len, files.values())) > MAX_BYTES):
        raise ValueError("Unexpected axi_lite output")
    result = AttemptResult.model_validate(strict_json(files["result.json"]))
    if (files["result.json"] != result.model_dump_json(indent=2).encode()
            or len(result.artifacts) + 1 != len(files)
            or files.keys() != {"result.json", *(ref.path for ref in result.artifacts)}
            or len({ref.artifact_id for ref in result.artifacts}) != len(result.artifacts)
            or result.usage.artifact_bytes != sum(ref.size_bytes for ref in result.artifacts)
            or any(len(files[r.path]) != r.size_bytes or digest(files[r.path]) != r.sha256
                   for r in result.artifacts)):
        raise ValueError("Simulator inventory differs from its result")
    return result


def simulate(experiment, output, *, cancel_event, attempt_id, stimulus_bytes=None):
    """Send only fixed-profile inputs. The simulator never receives a lease, path or credential."""
    experiment = validate_plan(experiment)
    raw = encoded(expand(experiment))
    if stimulus_bytes is not None and raw != stimulus_bytes:
        raise ValueError("Replay stimulus changed")
    if cancel_event.is_set():
        raise InterruptedError("Run revoked")
    release = _release()
    response = _exchange({"experiment": experiment.model_dump(mode="json"), "attempt_id": attempt_id,
                          "stimulus": base64.b64encode(raw).decode(), "release": release}, REPLY, cancel_event)
    if not response.keys() <= OUTPUT_FILES or any(type(v) is not str for v in response.values()):
        raise ValueError("Unexpected simulator output")
    files = {name: base64.b64decode(value, validate=True) for name, value in response.items()}
    result = _check_inventory(files)
    if (files.get("binding.json") != binding(attempt_id, result, release)
            or files.get("stimulus.json") != raw or result.experiment_id != experiment.experiment_id):
        raise ValueError("Simulator response does not belong to this execution")
    final = Path(output).absolute()
    # Failed or abandoned staging directories stay outside the readable ID namespace.
    directory = Path(tempfile.mkdtemp(prefix=f".pending-{attempt_id}-", dir=final.parent))
    for name, data in files.items():
        if cancel_event.is_set():
            raise InterruptedError("Run revoked")
        with (directory / name).open("xb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    if result.verdict in {"pass_within_scope", "design_mismatch", "property_failure"}:
        from .axi_lite_evidence import verify_attempt
        verify_attempt(directory, experiment, result, attempt_id=attempt_id, release=release, stimulus_bytes=raw)
    if cancel_event.is_set():
        raise InterruptedError("Run revoked")
    if os.name == "posix":
        # The installed API has a separate UID and a read-only evidence mount.
        directory.chmod(0o755)
        _sync(directory)
        import ctypes
        rename = ctypes.CDLL(None, use_errno=True).renameat2
        rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
        # AT_FDCWD, RENAME_NOREPLACE. Docker Desktop Windows shares may
        # reject the flag. Never substitute an overwriting rename.
        if rename(-100, os.fsencode(directory), -100, os.fsencode(final), 1):
            error = ctypes.get_errno()
            if error not in {errno.EINVAL, errno.ENOSYS, errno.EOPNOTSUPP}:
                raise OSError(error, os.strerror(error))
            _reserve_and_copy(directory, final, files, cancel_event)
        _sync(final.parent)
    else:
        directory.rename(final)
    return result


def _reserve_and_copy(staged, final, files, cancel):
    """An exclusive directory claim precedes writes. The verified DB
    publication is the visibility boundary, even after interrupted copies.
    """
    final.mkdir(mode=0o755)
    for name, data in files.items():
        if cancel.is_set():
            raise InterruptedError("Run revoked")
        with (final / name).open("xb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    _sync(final)
    for name in files:
        (staged / name).unlink()
    staged.rmdir()


def _sync(directory):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _package(target, attempt_id, release):
    """Bind native outputs to one DB execution without changing the native environment."""
    files = {}
    remaining = MAX_BYTES
    for path in target.iterdir():
        if (path.name not in OUTPUT_FILES or path.name == "binding.json" or path.is_symlink()
                or not path.is_file() or path.stat().st_nlink != 1 or path.stat().st_size > remaining):
            raise ValueError("Unsafe native result file")
        with path.open("rb") as stream:
            files[path.name] = stream.read(remaining + 1)
        remaining -= len(files[path.name])
    result = _check_inventory(files)
    data = binding(attempt_id, result, release)
    ref = ArtifactReference(artifact_id="execution-binding", path="binding.json", sha256=digest(data),
                            size_bytes=len(data), media_type="application/json")
    usage = result.usage.model_copy(update={"artifact_bytes": result.usage.artifact_bytes + len(data)})
    bound = result.model_copy(update={"artifacts": (*result.artifacts, ref), "usage": usage})
    files[ref.path] = data
    files["result.json"] = bound.model_dump_json(indent=2).encode()
    if sum(map(len, files.values())) > MAX_BYTES:
        # The native inventory was intact, but its DB binding and expanded
        # result count against the same cap. Keep only the exact execution
        # inputs and provenance. Never present a partial check as a finding.
        retain = {"binding.json", "experiment.json", "stimulus.json", "environment.json"}
        refs = tuple(item for item in bound.artifacts if item.path in retain)
        files = {item.path: files[item.path] for item in refs}
        limited = bound.model_copy(update={
            "verdict": Verdict.RESOURCE_LIMIT, "failure_signature": None, "artifacts": refs,
            "trace": (), "requirement_coverage": (),
            "usage": usage.model_copy(update={"artifact_bytes": sum(map(len, files.values()))}),
            "uncertainties": ("Bound evidence exceeded the artifact budget. Simulation outputs omitted.",),
        })
        files["result.json"] = limited.model_dump_json(indent=2).encode()
    _check_inventory(files)
    return {name: base64.b64encode(raw).decode() for name, raw in files.items()}


def _run(peer, payload, stopping):
    class Disconnected:
        def is_set(self):
            return stopping.is_set() or bool(select.select([peer], [], [], 0)[0])

    if (set(payload) != {"experiment", "stimulus", "release", "attempt_id"}
            or payload["release"] != _release() or type(payload["attempt_id"]) is not str
            or str(UUID(payload["attempt_id"])) != payload["attempt_id"]):
        raise ValueError("Wrong simulator request or release")
    plan = validate_plan(payload["experiment"])
    raw = encoded(expand(plan))
    if payload["stimulus"] != base64.b64encode(raw).decode():
        raise ValueError("Expected the exact reviewed stimulus")
    token = Disconnected()
    with tempfile.TemporaryDirectory(prefix="run-") as tmp:
        target = Path(tmp)
        if token.is_set():
            raise InterruptedError("Run revoked")
        run_experiment(plan, target, cancel_event=token, waves=True)
        if token.is_set() or (target / "stimulus.json").read_bytes() != raw:
            raise ValueError("Run revoked or native stimulus changed")
        return _package(target, payload["attempt_id"], payload["release"])


def serve():
    import cocotb
    from find_libpython import find_libpython

    _probe()
    if (os.getuid() == 0 or not find_libpython() or cocotb.__version__ != "2.0.1"
            or not subprocess.check_output(["verilator", "--version"], timeout=5).startswith(b"Verilator 5.042 ")
            or not subprocess.check_output(["g++", "--version"], timeout=5).splitlines()[0].endswith(b" 13.3.0")
            or subprocess.check_output(["make", "--version"], timeout=5).splitlines()[0] != b"GNU Make 4.3"):
        raise RuntimeError("Incompatible axi_lite simulator installation")
    stopping = threading.Event()
    busy = threading.Lock()
    signal.signal(signal.SIGTERM, lambda *_: stopping.set())

    def handle(peer, payload):
        with peer:
            try:
                _send(peer, _run(peer, payload, stopping), REPLY)
            except Exception as exc:
                print("AXI-Lite run ended", type(exc).__name__, flush=True)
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
                payload = _receive(peer, REQUEST)
                if payload.keys() == {"probe"} and payload["probe"] is True:
                    _send(peer, _probe(), REQUEST)
                elif busy.acquire(False):
                    threading.Thread(target=handle, args=(peer, payload)).start()
                    continue
            except (OSError, ValueError, RecursionError, OverflowError):
                pass
            peer.close()


if __name__ == "__main__":
    serve()
