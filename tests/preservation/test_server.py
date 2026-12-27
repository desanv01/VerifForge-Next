"""Real loopback HTTP against an isolated fake engine. No PostgreSQL or Docker."""

import hashlib
import http.client
import json
import os
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest

from scripts.preservation import journal, server


def uid():
    return str(uuid.uuid4())


class Rehearsal:
    def __init__(self, tmp_path, revision):
        self.root = tmp_path / "journal"
        self.root.mkdir()
        self.dist = tmp_path / "dist"
        (self.dist / "assets").mkdir(parents=True)
        (self.dist / "index.html").write_text('<head></head><script src="/assets/index-x.js"></script>')
        (self.dist / "assets/index-x.js").write_text("console.log(1)")
        (self.dist / "assets/extra.js").write_text("not referenced")
        self.events = []
        self.calls = []
        self.inputs = dict(source="fixture", destination="rehearsal", pin="a" * 64, ready=True, reason="")
        self.identity = ("run-abc", revision, "b" * 40)
        self.open(True)

    def open(self, writer):
        self.tab = uid()
        self.auth = {}
        log = journal.Journal(self.root, *self.identity, writer)
        self.c = server.Controller(log, writer, self.run, lambda: self.inputs, self.events.append)
        self.api = server.Server(self.c, self.dist)
        self.thread = threading.Thread(target=self.api.serve_forever, args=(0.01,))
        self.thread.start()

    def close(self):
        self.api.shutdown()
        self.api.server_close()
        self.thread.join(timeout=3)
        assert not self.thread.is_alive()

    def run(self, stage, progress, cancelled):
        self.calls.append(stage)
        progress("Inspecting fixture")
        assert not cancelled()
        if stage == "publish":
            (self.root / "files").mkdir()
            content = b'{"ok":true}'
            downloads, investigations = [], []
            for slug in ("report", "parent", "child"):
                (self.root / "files" / slug).write_bytes(content)
                name = "run.json" if slug == "report" else f"{slug}.json"
                downloads.append(dict(id=slug, name=name, size=len(content),
                                      sha256=hashlib.sha256(content).hexdigest()))
                if slug != "report":
                    investigations.append(dict(id="one", version=slug, project="study",
                                               parent="parent" if slug == "child" else "",
                                               artifacts=[slug], sha256="e" * 64))
            return dict(downloads=downloads, investigations=investigations)
        return dict(checks=[dict(name="artifacts", expected="3", observed="3", match=True)])

    def request(self, path, body=None, *, headers=None, status=200, static=False, raw=False):
        conn = http.client.HTTPConnection("127.0.0.1", self.api.server_port, timeout=4)
        request_headers = {"X-Tab": self.tab, **self.auth}
        if body is not None:
            request_headers.update({"Origin": f"http://{self.api.authority}", "Content-Type": "application/json"})
            if not isinstance(body, bytes):
                body = json.dumps(body)
        target = path if static else server.BASE + path
        try:
            conn.request("GET" if body is None else "POST", target, body, {**request_headers, **(headers or {})})
            response = conn.getresponse()
            data = response.read()
            assert response.status == status, data
            assert response.getheader("Cache-Control") == "no-store"
            assert response.getheader("Access-Control-Allow-Origin") is None
            return (response.headers, data) if raw else json.loads(data)
        finally:
            conn.close()

    def pair(self):
        code = self.events[-1].split(" ")[1]
        session = self.request("/pair", {"code": code})
        self.auth = {"Authorization": "Bearer " + session["token"], "X-CSRF": session["csrf"]}
        return session

    def preview(self):
        state = self.request("/state")
        grant = self.request("/preview", dict(stage=state["nextStage"], generation=state["generation"]))
        assert grant.pop("digest") == journal.digest(grant)
        label, stage, approval = self.events[-1].split()
        assert label == "Approve" and stage == grant["stage"]
        return dict(operationId=uid(), previewId=grant["previewId"], approval=approval)

    def settle(self):
        self.c.worker.join(timeout=3)
        assert not self.c.worker.is_alive()
        return self.request("/state")


@pytest.fixture
def app(tmp_path, request):
    instance = Rehearsal(tmp_path, getattr(request, "param", "13"))
    try:
        yield instance
    finally:
        instance.close()


def test_origin_tab_and_credential_lifetime(app):
    headers, page = app.request("/preservation", static=True, raw=True)
    assert b'name="veriforge-profile" content="preservation"' in page
    assert "frame-ancestors 'none'" in headers["Content-Security-Policy"]
    assert app.request("/assets/index-x.js", static=True, raw=True)[1] == b"console.log(1)"
    for path in ("/assets/extra.js", "/assets/../journal.json", "/index.html"):
        app.request(path, static=True, status=404)
    code = app.events[-1].split()[1]
    for bad in ({"Host": "localhost"}, {"Origin": "null"}, {"Origin": "https://example.org"},
                {"Sec-Fetch-Site": "same-site"}):
        app.request("/pair", {"code": code}, headers=bad, status=403)
    app.request("/pair", b'{"code":"x","code":"y"}', status=400)
    app.request("/pair", {"code": code}, headers={"Content-Type": "text/plain"}, status=400)
    app.request("/pair?code=x", {"code": code}, status=400)
    app.request("/state", status=401)
    app.pair()
    app.request("/pair", {"code": code}, status=401)
    app.request("/state", headers={"X-Tab": uid()}, status=401)
    app.request("/state", headers={"X-CSRF": "invalid"}, status=403)
    app.request("/state", headers={"Authorization": "Bearer bad"}, status=401)
    app.request("/unpair", {})
    app.request("/state", status=401)
    app.pair()
    app.c.session["until"] = 0
    app.request("/state", status=401)
    assert not app.calls


@pytest.mark.parametrize("app", ["13", "14", "15"], indirect=True)
def test_separate_grants_publication_and_reopen(app):
    session = app.pair()
    assert session["writer"]
    app.request("/downloads/report", status=404)
    for stage in app.c.log.stages:
        body = app.preview()
        started = app.request("/approve", body)
        assert started["operations"][-1]["execution"] == "running"
        state = app.settle()
        assert state["operations"][-1]["execution"] == "completed"
        assert state["operations"][-1]["stage"] == stage
        assert app.request("/approve", body) == state
        app.request("/approve", {**body, "approval": "wrong"}, status=409)
        app.request("/approve", {**body, "operationId": uid()}, status=409)
        saved = (app.root / "journal.json").read_text()
        for secret in (session["token"], session["csrf"], body["approval"]):
            assert secret not in saved and secret not in str(state)
    assert tuple(app.calls) == app.c.log.stages
    assert ("verify" in app.calls) == (app.identity[1] == "15")
    assert state["integrity"] == "match" and state["nextStage"] is None
    app.close()
    app.open(False)
    readonly = app.pair()
    assert not readonly["writer"] and readonly["state"] == state
    for route in ("/approve", "/cancel", "/preview"):
        app.request(route, {}, status=403)
    headers, data = app.request("/downloads/report", raw=True)
    assert data == b'{"ok":true}'
    assert headers["Content-Disposition"] == 'attachment; filename="run.json"'
    assert headers["ETag"] == '"' + hashlib.sha256(data).hexdigest() + '"'
    app.request("/downloads/report", headers={"If-Match": '"wrong"'}, status=412)
    app.request("/downloads/report", headers={"If-None-Match": headers["ETag"]}, status=304, raw=True)
    app.request("/downloads/../journal.json", status=404)
    app.request("/downloads/REPORT", status=404)
    for slug in ("parent", "child"):
        assert app.request(f"/versions/{slug}/downloads/{slug}", raw=True)[1] == data
        app.request(f"/downloads/{slug}", status=404)
        app.request(f"/versions/{slug}/downloads/report", status=404)
    app.request("/versions/parent/downloads/child", status=404)
    app.request("/versions/child/downloads/parent", status=404)
    app.request("/unpair", {})
    app.request("/downloads/report", status=401)
    app.pair()
    (app.root / "files/report").write_bytes(b'{"ok":null}')
    app.request("/downloads/report", status=409)
    app.request("/state", status=401)


def test_preview_replacement_and_change_of_source(app):
    app.pair()
    action = dict(stage="capture", generation=0)
    app.request("/preview", {**action, "stage": "migrate"}, status=409)
    app.request("/preview", {**action, "generation": False}, status=400)
    app.request("/preview", {**action, "generation": 42}, status=409)
    app.request("/preview", {**action, "path": "override"}, status=400)
    old = app.preview()
    new = app.preview()
    app.request("/approve", old, status=409)
    app.request("/approve", {**new, "approval": old["approval"]}, status=403)
    app.c.preview = (*app.c.preview[:2], 0)
    app.request("/approve", new, status=409)
    new = app.preview()
    app.inputs["pin"] = "c" * 64
    app.request("/approve", new, status=401)
    app.request("/state", status=401)
    assert not app.calls


def test_duplicate_delivery_cancel_and_no_retry(app):
    entered = threading.Event()

    def operate(stage, progress, cancelled):
        app.calls.append(stage)
        entered.set()
        limit = time.monotonic() + 3
        while not cancelled() and time.monotonic() < limit:
            time.sleep(0.01)
        raise RuntimeError("private controller detail")

    app.c.operate = operate
    app.pair()
    body = app.preview()
    with ThreadPoolExecutor(4) as pool:
        replies = list(pool.map(lambda _: app.request("/approve", body), range(4)))
    assert entered.wait(2) and app.calls == ["capture"]
    assert all(len(response["operations"]) == 1 for response in replies)
    app.request("/cancel", {"operationId": uid()}, status=409)
    app.request("/cancel", {"operationId": body["operationId"]})
    final = app.settle()
    assert "private controller detail" not in str(final)
    assert final["operations"][0]["execution"] == "cancelled" and final["nextStage"] is None
    app.request("/preview", dict(stage="capture", generation=final["generation"]), status=409)


def test_committed_result_survives_cancellation(app):
    entered = threading.Event()
    finish = threading.Event()

    def commit(stage, progress, cancelled):
        progress("Checking outcome")
        entered.set()
        assert finish.wait(3) and cancelled()
        return dict(summary={"commit": "observed"})

    app.c.operate = commit
    app.pair()
    body = app.preview()
    app.request("/approve", body)
    assert entered.wait(2)
    reply = app.request("/cancel", {"operationId": body["operationId"]})
    assert reply["operations"][0]["execution"] == "cancelling"
    finish.set()
    final = app.settle()
    assert final["operations"][0]["execution"] == "completed"
    assert final["evidence"]["summary"]["commit"] == "observed"


@pytest.mark.parametrize("mode", ["mismatch", "failed", "timeout", "unreviewed"])
def test_unsafe_results_block_admission(app, mode):
    def operation(stage, progress, cancelled):
        if mode == "mismatch":
            return dict(checks=[dict(name="row", expected="2", observed="1", match=False)])
        if mode == "unreviewed":
            return dict(password="private")
        if mode == "timeout":
            app.c.deadline = 0
            assert cancelled()
        raise RuntimeError("private")

    app.c.operate = operation
    app.pair()
    app.request("/approve", app.preview())
    state = app.settle()
    assert state["nextStage"] is None and "private" not in str(state)
    expected = {"timeout": "timed_out", "unreviewed": "interrupted"}.get(mode, "failed")
    assert state["operations"][0]["execution"] == expected
    if mode == "mismatch":
        assert state["integrity"] == "mismatch" and state["adoption"] == "rejected"


def test_restart_never_resumes_uncertain_outcome(app):
    app.pair()
    body = app.preview()
    app.c.run = lambda stage: None  # Simulate exit after admission, without settlement.
    app.request("/approve", body)
    app.settle()
    app.close()  # Release the old owner before reopening its unresolved operation.
    restored = journal.Journal(app.root, *app.identity, True)
    assert restored.state["operations"][0]["execution"] == "interrupted"
    assert restored.next_stage is None and not app.calls
    with pytest.raises(ValueError):
        journal.Journal(app.root, "different", "13", app.identity[2], True)
    path = app.root / "journal.json"
    path.write_text(path.read_text().replace("interrupted", "completed"))
    with pytest.raises(ValueError):
        journal.Journal(app.root, *app.identity, False)


def test_journal_write_failure_prevents_execution(app, monkeypatch):
    app.pair()
    body = app.preview()
    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", lambda *_: (_ for _ in ()).throw(OSError("disk full")))
        app.request("/approve", body, status=503)
    app.request("/approve", body, status=503)
    assert not app.calls and list(app.root.glob(".journal-*"))


def test_changed_journal_blocks_live_approval(app):
    app.pair()
    body = app.preview()
    (app.root / "journal.json").write_bytes(b"{}")
    app.request("/approve", body, status=503)
    assert not app.calls


def test_partial_publication_hidden(app):
    app.pair()
    for _ in app.c.log.stages[:-1]:
        app.request("/approve", app.preview())
        app.settle()
    app.c.operate = lambda *_: dict(downloads=[
        dict(id="missing", name="report.json", size=4, sha256="d" * 64)])
    app.request("/approve", app.preview())
    state = app.settle()
    assert state["operations"][-1]["execution"] == "interrupted"
    assert not state["evidence"].get("downloads")
    app.request("/downloads/missing", status=404)


def test_reject_alias(tmp_path):
    target = tmp_path / "target"
    target.write_bytes(b"test")
    linked = tmp_path / "alias"
    try:
        os.link(target, linked)
    except PermissionError:
        pytest.skip("Hard link fixtures require permission on the temporary filesystem")
    with pytest.raises(ValueError):
        journal.read_file(linked, 4)


def test_reject_unsafe_export():
    item = dict(id="safe", size=4, name="report.json", sha256="a" * 64)
    for change in (dict(id="../outside"), dict(id="archive:stream"), dict(name="raw.dump"),
                   dict(name='evil\r\n.txt'), dict(size=journal.MAX_DOWNLOAD + 1)):
        with pytest.raises(ValueError):
            journal.check_evidence(dict(downloads=[{**item, **change}]), True)
