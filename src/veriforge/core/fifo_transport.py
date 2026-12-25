"""Single-flight FIFO simulator. Only typed inputs and bounded flat files cross the socket."""
from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import select
import signal
import socket
import struct
import subprocess
import tempfile
import threading
import time

from veriforge.contracts import AttemptResult, Experiment
from veriforge.rtl.runner import OUTPUT_FILES, run_experiment

SOCKET = "/rpc/simulator"
LIMIT = 10 * 1024 * 1024
REQUEST = 256 * 1024
REPLY = 15 * 1024 * 1024


def _send(peer, value, limit):
    raw = json.dumps(value, separators=(",", ":"), allow_nan=False).encode()
    if len(raw) > limit:
        raise ValueError("Frame exceeds profile limit")
    peer.sendall(struct.pack("!I", len(raw)) + raw)


def _receive(peer, limit, cancel=None):
    deadline = time.monotonic() + (140 if cancel is not None else 4)

    def take(n):
        buf = bytearray()
        while len(buf) < n:
            if time.monotonic() >= deadline:
                raise TimeoutError("No simulator response")
            if cancel is not None and cancel.is_set():
                raise InterruptedError("Run revoked")
            if not select.select([peer], [], [], .15)[0]:
                continue
            chunk = peer.recv(min(65536, n - len(buf)))
            if not chunk:
                raise ConnectionError("Simulator disconnected")
            buf.extend(chunk)
        return buf

    size, = struct.unpack("!I", take(4))
    if not 0 < size <= limit:
        raise ValueError("Invalid frame size")
    value = json.loads(take(size))
    if type(value) is not dict:
        raise ValueError("Invalid simulator frame")
    return value


def _connect():
    peer = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        peer.settimeout(2)
        peer.connect(SOCKET)
        return peer
    except BaseException:
        peer.close()
        raise


def ping():
    with _connect() as peer:
        _send(peer, {"probe": True}, REQUEST)
        return _receive(peer, REQUEST) == {"release": os.environ["VF_FIFO_RELEASE"]}


def simulate(experiment, output, *, cancel_event, stimulus_bytes=None):
    """Worker end. The simulator never sees the destination, a credential or the database."""
    with _connect() as peer:
        _send(peer, {"experiment": experiment.model_dump(mode="json"),
                     "stimulus": base64.b64encode(stimulus_bytes).decode() if stimulus_bytes is not None else None,
                     "release": os.environ["VF_FIFO_RELEASE"]}, REQUEST)
        response = _receive(peer, REPLY, cancel_event)
    if (not response.keys() <= OUTPUT_FILES or "result.json" not in response
            or cancel_event.is_set()):
        raise ValueError("Simulator returned no admissible files")
    files = {name: base64.b64decode(encoded, validate=True) for name, encoded in response.items()}
    if sum(map(len, files.values())) > LIMIT:
        raise ValueError("Evidence exceeds the reviewed budget")
    result = AttemptResult.model_validate_json(files["result.json"])
    if set(files) != {"result.json", *(r.path for r in result.artifacts)}:
        raise ValueError("Simulator inventory differs")
    directory = Path(output)
    directory.mkdir(exist_ok=False)
    for name, raw in files.items():
        with (directory / name).open("xb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
    return result


def _run(peer, payload, stopping):
    class Disconnected:
        def is_set(self):
            # Once the single request has arrived, EOF or any new input cancels it.
            return stopping.is_set() or bool(select.select([peer], [], [], 0)[0])

    if set(payload) != {"release", "experiment", "stimulus"} or payload["release"] != os.environ["VF_FIFO_RELEASE"]:
        raise ValueError("Wrong simulator release")
    plan = Experiment.model_validate(payload["experiment"])
    if (plan.fixture_id not in {"fifo_correct", "fifo_reset_bug"} or
            (plan.parameters.width, plan.parameters.depth) != (8, 4) or
            plan.budget.max_cycles != 100 or plan.budget.max_artifact_bytes != LIMIT
            or plan.budget.wall_time_seconds != 120 or plan.objective_ids != ("FIFO_BEHAVIOR",)
            or not (plan.operations[0].op == "reset" or getattr(plan.operations[0], "reset", False))):
        raise ValueError("Unsupported run")
    raw = payload["stimulus"]
    if raw is not None:
        raw = base64.b64decode(raw, validate=True)
    with tempfile.TemporaryDirectory(prefix="run-") as tmp:
        target = Path(tmp)
        run_experiment(plan, target, cancel_event=Disconnected(), stimulus_bytes=raw, release=payload["release"])
        bundle = {}
        total = 0
        for path in target.iterdir():
            if path.name not in OUTPUT_FILES or path.is_symlink() or not path.is_file():
                raise ValueError("Unexpected output")
            total += path.stat().st_size
            if total > LIMIT:
                raise ValueError("Run exceeded its evidence budget")
            bundle[path.name] = base64.b64encode(path.read_bytes()).decode()
        return bundle


def serve():
    import cocotb
    from find_libpython import find_libpython
    if (os.getuid() == 0 or not find_libpython() or cocotb.__version__ != "2.0.1" or
            not subprocess.check_output(["verilator", "--version"], timeout=5).startswith(b"Verilator 5.042 ")):
        raise RuntimeError("Incompatible simulator installation")
    for tool in ("make", "g++"):
        subprocess.check_output([tool, "--version"], timeout=5)
    stopping = threading.Event()
    busy = threading.Lock()
    signal.signal(signal.SIGTERM, lambda *_: stopping.set())

    def handle(peer, payload):
        with peer:
            try:
                _send(peer, _run(peer, payload, stopping), REPLY)
            except Exception as exc:
                print("FIFO run ended:", type(exc).__name__, flush=True)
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
                if payload == {"probe": True}:
                    _send(peer, {"release": os.environ["VF_FIFO_RELEASE"]}, REQUEST)
                elif busy.acquire(False):
                    threading.Thread(target=handle, args=(peer, payload)).start()
                    continue
            except (OSError, ValueError):
                pass
            peer.close()


if __name__ == "__main__":
    serve()
