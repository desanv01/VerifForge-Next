"""Private admission, settlement and Windows spawn tests with no engine access."""

import json
import multiprocessing
import queue
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from scripts.preservation import controller, journal
from scripts.preservation.authority import Authority, proof


IDENTITY = ("a" * 32, "13", "b" * 40)


class Flow:
    def __init__(self):
        self.done = []
        self.steps = ("capture", "restore")
        self.tip = "c" * 64
        self.pin = "d" * 64
        self.saved = {}

    def availability(self):
        return dict(ready=True, source="synthetic", destination="A", pin=self.pin)

    def save(self, key, value):
        assert key not in self.saved
        self.saved[key] = journal.encoded(value)


def test_parent_controls_exact_approval_and_generation():
    lines, flow = [], Flow()
    authority = Authority(IDENTITY, flow, lines.append)
    with pytest.raises(ValueError):
        authority.preview("restore", 0)
    with pytest.raises(ValueError):
        authority.preview("capture", 1)
    grant = authority.preview("capture", 0)
    operation = grant["operationId"]
    code = lines[-1].split()[-1]
    assert lines[-1] == f"Approve capture {code}" and code not in str(grant)
    fingerprint = journal.digest(grant)
    assert lines[-2] == f"Preview SHA-256 {fingerprint}"
    token = proof(grant, code)
    for field in ("runId", "release", "revision", "generation", "pin", "source", "destination",
                  "expiresAt", "operationId", "stage", "budgetSeconds", "previewId"):
        other = {**grant, field: "changed"}
        assert not authority.approve(operation, journal.digest(other), token)
        assert not authority.approve(operation, fingerprint, proof(other, code))
    assert not authority.approve(str(uuid4()), fingerprint, token)
    assert not flow.saved
    assert authority.approve(operation, fingerprint, token)
    assert not authority.approve(operation, fingerprint, token)
    raw = flow.saved["capture-approval"]
    assert code.encode() not in raw and token.encode() not in raw
    consumed = json.loads(raw)
    assert consumed["previous"] == flow.tip and consumed["grant"] == grant
    authority.start("capture", operation, fingerprint)
    with pytest.raises(ValueError):
        authority.start("capture", operation, fingerprint)
    authority.progress()
    flow.done.append("capture")
    authority.complete()
    assert authority.preview("restore", 3)["stage"] == "restore"


@pytest.mark.parametrize("event", ["renew", "expire", "revoke", "tip", "pin", "clock"])
def test_unused_grants_are_invalidated(event):
    lines, flow = [], Flow()
    authority = Authority(IDENTITY, flow, lines.append)
    grant = authority.preview("capture", 0)
    token = proof(grant, lines[-1].split()[-1])
    if event == "renew":
        authority.preview("capture", 0)
    if event == "expire":
        authority.until = 0
    if event == "clock":
        authority.expires = 0
    if event == "revoke":
        authority.revoke()
    if event == "tip":
        flow.tip = "e" * 64
    if event == "pin":
        flow.pin = "e" * 64
    assert not authority.approve(grant["operationId"], journal.digest(grant), token)
    assert not flow.saved


@pytest.mark.parametrize("event", ["expire", "pin", "stage", "operation", "digest"])
def test_no_use_of_consumed_approval_for_different_or_late_action(event):
    lines, flow = [], Flow()
    authority = Authority(IDENTITY, flow, lines.append)
    grant = authority.preview("capture", 0)
    token = proof(grant, lines[-1].split()[-1])
    args = ["capture", grant["operationId"], journal.digest(grant)]
    assert authority.approve(*args[1:], token)
    if event == "expire":
        authority.until = 0
    elif event == "pin":
        flow.pin = "changed"
    else:
        args[["stage", "operation", "digest"].index(event)] = "changed"
    with pytest.raises(ValueError):
        authority.start(*args)


@pytest.mark.parametrize("forgery", ["capture", {"execute": "capture", "operation": "x", "fingerprint": "z"}])
def test_forged_child_command_cannot_start_work_and_pipe_closes(forgery):
    host, client = multiprocessing.Pipe()
    flow = Flow()
    calls = []
    flow.operate = lambda *args: calls.append(args)
    stop, issues = threading.Event(), []
    thread = threading.Thread(target=controller.broker, args=(host, stop, IDENTITY, flow, issues))
    thread.start()
    with client:
        client.send_bytes(journal.encoded(forgery))
        # Windows can surface a closed pipe in PeekNamedPipe during poll,
        # before recv_bytes has a chance to observe the same closure.
        with pytest.raises((EOFError, BrokenPipeError)):
            assert client.poll(3)
            client.recv_bytes()
    thread.join(timeout=3)
    assert not thread.is_alive() and issues and stop.is_set() and not calls


@pytest.mark.parametrize("failure", ["none", "launch", "settlement", "precheck", "capacity"])
def test_settlement_before_success(tmp_path, monkeypatch, capsys, failure):
    from scripts.preservation import workflow, engine

    order = []

    def settle():
        order.append("settle")
        if failure == "settlement":
            raise RuntimeError

    def launch(*args):
        order.append("launch")
        if failure == "launch":
            raise RuntimeError

    def precheck():
        if failure in ("precheck","capacity"):
            raise RuntimeError

    flow = SimpleNamespace(precheck=precheck, owns_resources=failure != "precheck", e=SimpleNamespace(settle=settle))
    monkeypatch.setattr(workflow, "Workflow", lambda *_: flow)
    monkeypatch.setattr(engine, "Engine", lambda *_: None)
    monkeypatch.setattr(controller, "launch", launch)
    if failure in {"settlement", "launch"}:
        with pytest.raises(RuntimeError):
            controller.session(tmp_path, tmp_path, IDENTITY, True)
        assert "Session closed" not in capsys.readouterr().out
    else:
        controller.session(tmp_path, tmp_path, IDENTITY, True)
        assert "Session closed" in capsys.readouterr().out
    assert order == (["launch"] if failure == "precheck" else ["launch", "settle"])


@pytest.mark.parametrize("startup", ["normal", "child_error"])
def test_spawn_without_console_input(tmp_path, startup):
    """Exercise startup with piped stdin held open until the loopback URL arrives."""
    (tmp_path / "review").mkdir()
    journal.Journal(tmp_path / "review", *IDENTITY, True)
    if startup == "normal":
        web = tmp_path / "web"
        (web / "assets").mkdir(parents=True)
        (web / "assets/main.js").write_bytes(b"")
        (web / "index.html").write_bytes(b'<head></head><script src="/assets/main.js"></script>')
    code = (
        "import sys; from pathlib import Path; sys.path.insert(0,sys.argv[1]);"
        "from scripts.preservation.controller import session; p=Path(sys.argv[2]);"
        "session(p,p,sys.argv[3:],False)"
    )
    repo = Path(__file__).resolve().parents[2]
    with subprocess.Popen([sys.executable, "-I", "-B", "-c", code, str(repo), str(tmp_path), *IDENTITY],
                          cwd=tmp_path, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          text=True) as proc:
        ready = queue.Queue()

        def read_status():
            for line in proc.stdout:
                if line.startswith("URL http://127.0.0.1:"):
                    ready.put("url")
                if line.strip() == "Session closed":
                    ready.put("closed")
            ready.put("exit")

        reader = threading.Thread(target=read_status)
        reader.start()
        try:
            if startup == "normal":
                assert ready.get(timeout=15) == "url"
                proc.stdin.write("stop\n")
                proc.stdin.flush()
                assert ready.get(timeout=15) == "closed"
            assert ready.get(timeout=15) == "exit"
            assert (proc.wait(timeout=5) == 0) == (startup == "normal")
        finally:
            proc.stdin.close()
            reader.join(timeout=5)
            if proc.poll() is None:
                proc.kill()

def test_acknowledgement_survives_missing_final_stage_record(tmp_path):
    submission = {"guard":"a"*64}
    (tmp_path/"migration-submission.json").write_bytes(journal.encoded(submission))
    assert controller.migration_outcome(tmp_path)=="unknown"
    (tmp_path/"migration-return.json").write_bytes(journal.encoded({
        "outcome":"acknowledged","request":journal.digest(submission)
    }))
    (tmp_path/"migration.json").write_bytes(b"{}")
    assert controller.migration_outcome(tmp_path)=="acknowledged"
