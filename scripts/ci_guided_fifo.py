"""Exercise actual paired HTTP + RQ using a local two-response fixture in a networkless API container."""
import asyncio
import base64
import hashlib
from http.client import HTTPConnection
from http.cookiejar import CookieJar
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
from threading import Thread
import time
from urllib.error import HTTPError
from urllib.request import Request, build_opener, ProxyHandler, HTTPCookieProcessor
from uuid import uuid4
from zipfile import ZipFile

ROOT = "guided/investigations"
QUESTION = "Does reset clear a nonempty FIFO when read and write are asserted together?"
OWNER = (sys.executable, "-B", "-m", "veriforge.core.guided_owner")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def wait_ready(probe, seconds):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        try:
            result = probe()
            if result:
                return result
        except OSError:
            pass
        time.sleep(1)
    raise TimeoutError("Guided acceptance deadline")


class Desk:
    def __init__(self, launch):
        self.origin = f"http://127.0.0.1:{launch['port']}"
        self.opener = build_opener(ProxyHandler({}), HTTPCookieProcessor(CookieJar()))
        self.headers = {"Origin": self.origin}
        wait_ready(lambda: self.http("runtime/status"), 45)
        self.http(ROOT, status=401)
        proofs = self.http("runtime/pair", {"code": launch["pairing_code"]})
        self.headers["X-VF-Tab"] = proofs["tab_proof"]
        self.http(ROOT, {}, 403)
        self.headers["X-CSRF-Token"] = proofs["csrf_token"]
        assert self.http(ROOT)["mode"] == "rehearsal"
        wait_ready(lambda: self.http("runtime/status")["capabilities"]["simulation"] == "ready", 45)

    def http(self, path, body=None, status=200, *, key=None, download=False, exact=False):
        binary = isinstance(body, bytes)
        data = body if binary or body is None else json.dumps(body).encode()
        headers = {**self.headers, "Idempotency-Key": key or str(uuid4()),
                   "Content-Type": "application/zip" if binary else "application/json"}
        try:
            response = self.opener.open(Request(f"{self.origin}/api/{path}", data=data, headers=headers),
                                        timeout=30)
        except HTTPError as exc:
            response = exc
        with response:
            raw = response.read()
            assert response.status == status, (path, response.status, status)
            assert response.headers["Cache-Control"] == "no-store"
            if exact:
                assert response.url == f"{self.origin}/api/{path}" and int(response.headers["Content-Length"]) == len(raw)
                if path.endswith(("/samples.csv", "/download", "/report")):
                    assert sha(raw) == response.headers["X-Content-SHA256"]
                return raw
            if download:
                assert sha(raw) == response.headers["X-Content-SHA256"]
                return raw
            return json.loads(raw) if status < 400 else None

    def settle(self, path, verdict):
        def completed():
            data = self.http(path)
            run = data["runs"][-1]
            if run["execution_status"] in ("queued", "running"):
                return None
            assert (run["execution_status"], run["verdict"], run["evidence_unavailable"]) == (
                "completed", verdict, False), (run["execution_status"], run["verdict"])
            return data
        return wait_ready(completed, 180)

    def evidence(self, run):
        base = "attempts/" + run["attempt_id"]
        events = self.http("campaigns/" + run["campaign_id"] + "/events")["items"]
        kinds = [row["kind"] for row in events]
        for event in ("guided.approved", "fifo.admitted", "attempt.running", "fifo.published", "attempt.completed"):
            assert kinds.count(event) == 1
        artifacts = {}
        for item in self.http(base + "/artifacts")["items"]:
            if item["downloadable"]:
                raw = self.http(base + "/artifacts/" + item["artifact_id"] + "/download", download=True)
                assert sha(raw) == item["sha256"] and len(raw) == item["size_bytes"]
                artifacts[item["path"]] = raw
        assert set(artifacts) == {"checker.py", "contract.json", "fifo.sv", "dump.vcd",
                                  "stimulus.json", "observed.json"}
        samples = self.http(base + "/samples.csv", download=True)
        assert len(samples.splitlines()) == 7
        job = self.http(base + "/exports", {}, 202)
        export = "exports/" + job["id"]
        wait_ready(lambda: self.http(export)["status"] == "completed", 60)
        raw = self.http(export + "/download", download=True)
        with ZipFile(BytesIO(raw)) as z:
            assert len(z.namelist()) == 8 and z.testzip() is None
            assert json.loads(z.read("manifest.json"))["lineage"]["attempt_id"] == run["attempt_id"]
        assert self.http(export + "/verify", raw)["status"] == "matches_selected_export"
        return {name: sha(data) for name, data in artifacts.items()} | {"samples": sha(samples)}


def scripted(call):
    from veriforge.planner import flash

    class Fixture(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            assert self.path == "/chat/completions" and not self.headers.get("Authorization")
            body = self.rfile.read(int(self.headers["Content-Length"]))
            assert sha(body) == call["sha256"]
            output = base64.b64decode(flash.rehearsal_receipt(body.decode())["entity_b64"], validate=True)
            self.send_response(200)
            self.send_header("Content-Length", str(len(output)))
            self.end_headers()
            self.wfile.write(output)

    with HTTPServer(("127.0.0.1", 0), Fixture) as server:
        thread = Thread(target=server.handle_request, daemon=True)
        thread.start()
        conn = HTTPConnection(*server.server_address, timeout=5)
        conn.request("POST", "/chat/completions", call["body"].encode(), {"Content-Type": "application/json"})
        with conn.getresponse() as response:
            data = response.read()
            assert response.status == 200
        conn.close()
        thread.join(5)
        assert not thread.is_alive()
        return flash.capture(call["sha256"], data, 200, mode="rehearsal", complete=True)


async def check_owner_channel(context, call):
    """Each committed read must flush before the next command, while stdin is still open."""
    frame = json.dumps(dict(context, action="pending"), allow_nan=False).encode() + b"\n"
    assert len(frame) <= 400000 and call is not None
    child = await asyncio.create_subprocess_exec(*OWNER, "--channel", stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        async with asyncio.timeout(20):
            for number in range(2):
                prefix = f"{number:032x} ".encode()
                assert child.returncode is None
                child.stdin.write(prefix + frame)
                await child.stdin.drain()
                line = await child.stdout.readline()
                assert line.startswith(prefix) and line.endswith(b"\n")
                assert json.loads(line[len(prefix):]) == {"ok": True, "call": call}
            child.stdin.close()
            extra = await child.stdout.read(1)
            assert not extra
            status = await child.wait()
            assert status == 0
    finally:
        if child.returncode is None:
            try:
                child.kill()
            except ProcessLookupError:
                pass
            await child.stdout.read()
            await child.wait()


def owner(launch, preview, number):
    context = dict(mode="rehearsal", app_release=os.environ["VF_GUIDED_APP"],
                   workspace_id=launch["workspace_id"], generation=launch["generation"],
                   release=os.environ["VF_FIFO_RELEASE"])

    def private(action, ok=True, **fields):
        request = dict(context, action=action, **fields)
        response = subprocess.run(OWNER, input=json.dumps(request).encode(), stdout=subprocess.PIPE,
                                  check=True, timeout=20)
        result = json.loads(response.stdout)
        assert result["ok"] is ok, action
        return result

    call = private("pending")["call"]
    assert call["round"] == number and call["body"] == preview["payload"]
    asyncio.run(check_owner_channel(context, call))
    binding = {"call_id": call["id"], "sha256": preview["sha256"]}
    token = private("claim", **binding)["token"]
    private("claim", False, **binding)
    private("invoke", False, **binding, token="invalid")
    binding["token"] = token
    private("invoke", **binding)
    private("invoke", False, **binding)
    receipt = scripted(call)
    for _ in range(2):
        assert private("complete", **binding, receipt=receipt)["state"] == "accepted"


def exercise(desk, send):
    request = desk.http
    key = str(uuid4())
    start = dict(project_id="fifo_reset_bug", revision=0, question=QUESTION)
    inv = request(ROOT, start, 201, key=key)
    assert request(ROOT, start, 201, key=key) == inv
    request(ROOT, dict(start, project_id="fifo_correct"), 409, key=key)
    path = ROOT + "/" + inv["id"]
    for number in (1, 2):
        args = dict(round=number, revision=inv["revision"])
        if number == 2:
            feedback = inv["feedback"]
            args.update(feedback_id=feedback["id"], feedback_sha256=feedback["sha256"])
        preview = request(path + "/preview", args)
        assert sha(preview["payload"].encode()) == preview["sha256"]
        request(path + "/calls", dict(args, sha256="0" * 64), 409)
        request(path + "/calls", dict(args, sha256=preview["sha256"]))
        send(preview, number)
        inv = request(path)
        assert inv["calls"][-1]["state"] == "accepted" and len(inv["proposals"]) == number
        if number == 1:
            first, = inv["proposals"]
            assert not inv["runs"] and first["origin"] == "model"
            approval = dict(revision=inv["revision"], proposal_id=first["id"], plan_sha256=first["plan_sha256"])
            key = str(uuid4())
            run, = request(path + "/run", approval, key=key)["runs"]
            assert request(path + "/run", approval, key=key)["runs"][0]["id"] == run["id"]
            inv = desk.settle(path, "design_mismatch")
            inv = request(path + "/feedback", dict(revision=inv["revision"], attempt_id=run["attempt_id"]))
            assert inv["feedback"]["data"]["first_difference"] == dict(cycle=3, requirement="fifo.empty",
                                                                         expected=True, observed=False)
    second = inv["proposals"][1]
    assert second["stimulus_sha256"] != first["stimulus_sha256"] and len(inv["runs"]) == 1
    request(path + "/run", dict(revision=inv["revision"], proposal_id=second["id"],
                                plan_sha256=second["plan_sha256"]), 409)
    request(path + "/replay", dict(revision=inv["revision"], attempt_id=run["attempt_id"],
                                   plan_sha256=first["plan_sha256"]))
    inv = desk.settle(path, "design_mismatch")
    original, replay = inv["runs"]
    assert original["attempt_id"] != replay["attempt_id"] and replay["kind"] == "replay"
    assert desk.evidence(original) == desk.evidence(replay)
    report = request(path + "/report", download=True)
    assert inv["report_sha256"] == sha(report) and len(json.loads(report)["checked"]) == 2
    assert b"entity_b64" not in report and b"owner_hash" not in report and b"messages" not in report
    correct = request(ROOT, dict(start, project_id="fifo_correct"), 201)
    control = ROOT + "/" + correct["id"]
    manual = request(control + "/revisions", dict(revision=correct["revision"], parent_id=None,
                                                   seed=1, operations=first["operations"]))
    selected, = manual["proposals"]
    request(control + "/run", dict(revision=manual["revision"], proposal_id=selected["id"],
                                    plan_sha256=selected["plan_sha256"]))
    passed = desk.settle(control, "pass_within_scope")
    assert not passed["calls"] and request(ROOT)["remaining"] == 0
    return inv, passed


if __name__ == "__main__":
    assert not sys.flags.optimize and os.environ["VF_GUIDED_MODE"] == "rehearsal" and os.getuid() == 4
    session = json.loads(Path("/control/session.json").read_bytes())
    if sys.argv[1:] == ["--audit"]:
        import check_guided_fifo
        snapshot = json.load(sys.stdin)
        original, = [r["id"] for r in snapshot["guided_investigations"] if r["project_id"] == "fifo_reset_bug"]
        control, = [r["id"] for r in snapshot["guided_investigations"] if r["project_id"] == "fifo_correct"]
        desk = Desk(session)
        check_guided_fifo.verify(snapshot, lambda path: desk.http(path, exact=True), original, control,
                                 mode="rehearsal", evidence=Path("/artifacts"))
        print("Independent SQL, HTTP, VCD, ZIP and artifact audit passed.")
    else:
        exercise(Desk(session), lambda preview, number: owner(session, preview, number))
        print("Verified real control, reset discrepancy, unexecuted follow-up, replay, reports and ZIPs.")
