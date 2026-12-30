"""A closed public HDL control. The transport accepts a side, never source or a command."""
from __future__ import annotations

from hashlib import sha256
import os
from pathlib import Path
import re
import select
import signal
import socket
import subprocess
import tempfile
import threading
import time

from veriforge.vivado.functional import VECTORS, check, rtl
from .fifo_transport import SOCKET, _connect, _receive, _send, ping as ping

MAX_FRAME = 8192


def bench() -> bytes:
    lines = [
        "module tb;",
        "  bit clk, rst, d; wire q;",
        "  vf_reset dut(.clk(clk), .rst(rst), .d(d), .q(q));",
        "  initial begin",
    ]
    for edge, (rst, data) in enumerate(VECTORS):
        lines.extend([
            f"    clk=0; rst={rst}; d={data}; #5; clk=1; #1;",
            f'    $display("VF {edge} %b %b %b", rst, d, q); #4;',
        ])
    return ("\n".join(lines + ["    $finish;", "  end", "endmodule", ""])).encode("ascii")


def simulate(variant, *, cancel_event=None):
    side = {"original": "O", "candidate": "K", "O": "O", "K": "K"}[variant]
    with _connect() as peer:
        _send(peer, {"variant": side, "release": os.environ["VF_FIFO_RELEASE"]}, MAX_FRAME)
        result = _receive(peer, MAX_FRAME, cancel_event if cancel_event is not None else threading.Event())
    if result.get("testbench_sha256") != sha256(bench()).hexdigest():
        raise ValueError("Unexpected stimulus")
    check(side, result)
    if not result["tool_version"].startswith("Verilator 5.042 "):
        raise ValueError("Unexpected simulator tool")
    return result


def _command(command, folder, stopped, deadline):
    with tempfile.TemporaryFile(dir=folder) as log:
        process = subprocess.Popen(command, cwd=folder, start_new_session=True, stdin=subprocess.DEVNULL,
                                   stdout=log, stderr=subprocess.STDOUT)
        try:
            while process.poll() is None:
                if stopped() or time.monotonic() >= deadline or os.fstat(log.fileno()).st_size > 2**20:
                    raise InterruptedError("Simulator stopped or out of budget")
                time.sleep(.1)
            if process.returncode or os.fstat(log.fileno()).st_size > 2**20:
                raise RuntimeError("Public simulator failed")
            log.seek(0)
            return log.read().decode("utf-8")
        finally:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait(timeout=5)


def run_control(side, stopped):
    source, stimulus = rtl(side), bench()
    deadline = time.monotonic() + 120
    with tempfile.TemporaryDirectory(prefix="reset-") as temp:
        folder = Path(temp)
        (folder / "vf_reset.sv").write_bytes(source)
        (folder / "tb.sv").write_bytes(stimulus)
        version = _command(["verilator", "--version"], folder, stopped, deadline).strip()
        if not version.startswith("Verilator 5.042 "):
            raise RuntimeError("Unreviewed tool version")
        _command(["verilator", "--binary", "--timing", "--top-module", "tb", "-j", "2",
                  "vf_reset.sv", "tb.sv"], folder, stopped, deadline)
        output = _command(["./obj_dir/Vtb"], folder, stopped, deadline)
        samples = []
        for line in output.splitlines():
            if line.startswith("VF"):
                match = re.fullmatch(r"VF (\d+) ([01]) ([01]) ([01])", line)
                if not match:
                    raise ValueError("Malformed HDL sample")
                samples.append(dict(zip(("edge", "rst", "d", "q"), map(int, match.groups()), strict=True)))
        result = dict(variant=side, rtl_sha256=sha256(source).hexdigest(),
                      testbench_sha256=sha256(stimulus).hexdigest(), tool_version=version, samples=samples)
        check(side, result)
        return result


def serve():
    if os.getuid() == 0:
        raise RuntimeError("Unprivileged simulator required")
    stopping = threading.Event()
    lock = threading.Lock()
    signal.signal(signal.SIGTERM, lambda *_: stopping.set())
    release = os.environ["VF_FIFO_RELEASE"]

    def handle(peer, side):
        with peer:
            try:
                def stopped():
                    return stopping.is_set() or bool(select.select([peer], [], [], 0)[0])
                _send(peer, run_control(side, stopped), MAX_FRAME)
            except Exception as exc:
                print("Control stopped", type(exc).__name__, flush=True)
            finally:
                lock.release()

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
                payload = _receive(peer, MAX_FRAME)
                if payload == {"probe": True}:
                    _send(peer, {"release": release}, MAX_FRAME)
                elif (set(payload) == {"variant", "release"} and payload["release"] == release
                      and payload["variant"] in ("O", "K") and lock.acquire(False)):
                    threading.Thread(target=handle, args=(peer, payload["variant"])).start()
                    continue
            except (OSError, ValueError):
                pass
            peer.close()


if __name__ == "__main__":
    serve()
