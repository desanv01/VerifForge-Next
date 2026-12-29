"""Disposable Linux control only. Host preflight and isolated paired HTTP checks."""
from __future__ import annotations

import csv
from hashlib import sha256
from http.cookiejar import CookieJar
import json
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import time
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, ProxyHandler, Request, build_opener
from uuid import uuid4


def available():
    line = next(s for s in Path("/proc/meminfo").read_text().splitlines() if s.startswith("MemAvailable:"))
    return int(line.split()[1]) * 1024


def launch(folder, head):
    owner = secrets.token_hex(16)
    session = dict(profile="recovery", mode="control", workspace_id=owner, source_workspace=owner,
                   generation=secrets.token_hex(16), restored=False, compute=True, app_head=head,
                   display_name="Linux CI control", port=8000, pairing_code=f"{secrets.randbelow(100000000):08d}",
                   expires_at=int(time.time()) + 3600, versions={"app": head},
                   capacity={"disk_free_bytes": shutil.disk_usage(folder).free, "memory_available_bytes": available()})
    (Path(folder) / "session.json").write_text(json.dumps(session))
    print(owner)


def observe(folder, database, broker, simulator, worker, api):
    def docker(*args):
        return subprocess.check_output(["docker", *args], timeout=8, text=True).strip()

    def query(*args):
        return docker("exec", broker, "valkey-cli", "--raw", "-s", "/broker/valkey", *args)

    control = Path(folder)
    session = json.loads((control / "session.json").read_bytes())
    roles = {}
    for role, key in zip(("db", "broker", "simulator", "worker", "api"), (database, broker, simulator, worker, api)):
        result = docker("inspect", "--format", "{{.Id}} {{.State.Status}} {{.HostConfig.NetworkMode}}", key)
        assert result == f"{key} running none"
        roles[role] = dict(id=key[:12], status="running")
    versions = dict(postgres=docker("exec", database, "postgres", "--version"),
                    broker=docker("exec", broker, "valkey-server", "--version"),
                    simulator=docker("exec", simulator, "verilator", "--version"),
                    rq=docker("exec", worker, "python", "-c", "import rq; print(rq.__version__)"))
    assert "16." in versions["postgres"] and "8.1.4" in versions["broker"]
    assert versions["simulator"].startswith("Verilator 5.042 ") and versions["rq"].startswith("2.")
    assert query("LLEN", "rq:queue:vf-live-fifo") == query("ZCARD", "rq:wip:vf-live-fifo") == "0"
    assert query("SMEMBERS", "rq:workers") == "rq:worker:vf-recovery-" + session["generation"]
    observation = dict(workspace_id=session["workspace_id"], generation=session["generation"], ready=True,
                       checked_at=time.time(), roles=roles, broker={"queued": 0, "started": 0}, versions=versions,
                       disk_free_bytes=shutil.disk_usage(folder).free, memory_available_bytes=available(), reason=None)
    (control / "observer.json").write_text(json.dumps(observation))


def wait_ready(probe, seconds):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        try:
            if result := probe():
                return result
        except OSError:
            pass
        time.sleep(.5)
    raise TimeoutError("Linux control did not reach the expected state")


def client(action, digest=None):
    session = json.loads(Path("/control/session.json").read_bytes())
    origin = "http://127.0.0.1:8000"
    headers = {"Origin": origin, "Content-Type": "application/json"}
    opener = build_opener(ProxyHandler({}), HTTPCookieProcessor(CookieJar()))

    def http(path, body=None, status=200, *, key=None, binary=False, extra=None):
        data = None if body is None else json.dumps(body).encode()
        request = Request(origin + "/api/" + path, data=data,
                          headers={**headers, "Idempotency-Key": key or str(uuid4()), **(extra or {})})
        try:
            response = opener.open(request, timeout=15)
        except HTTPError as exc:
            response = exc
        with response:
            raw = response.read()
            assert response.status == status, (path, response.status, status)
            if status != 200:
                return None
            assert response.headers["Cache-Control"] == "no-store"
            if binary:
                assert sha256(raw).hexdigest() == response.headers["X-Content-SHA256"]
                return raw
            return json.loads(raw)

    wait_ready(lambda: http("runtime/status"), 50)
    http("recovery/readiness", status=401)
    pair = http("runtime/pair", {"code": session["pairing_code"]})
    headers["X-VF-Tab"] = pair["tab_proof"]
    ready = http("recovery/readiness")
    assert ready["mode"] == "control" and ready["generation"] == session["generation"]
    path = "recovery/cases/" + ready["case_id"]
    body = dict(workspace_id=session["workspace_id"], generation=session["generation"], version=0)
    http(path + "/submit", body, 403)
    headers["X-CSRF-Token"] = pair["csrf_token"]
    if action == "deny":
        wait_ready(lambda: all(http("recovery/readiness")["health"].values()), 60)
        http("campaigns", {}, 404)
        http(path + "/arm", body, 404)
        http(path + "/replacement", body, 409)
        http(path + "/submit", {**body, "version": True}, 422)
        http(path + "/submit", {**body, "generation": secrets.token_hex(16)}, 409)
        http(path + "/submit", body, 503)  # No observer yet.
        case = http(path)
        assert case["state"] == "fresh" and not case["events"] and case["original"] is None
    elif action == "run":
        assert ready["observed"]["ready"]
        key = str(uuid4())
        first = http(path + "/submit", body, key=key)
        assert first == http(path + "/submit", body, key=key) and first["version"] == 1
        http(path + "/submit", {**body, "version": 1}, 409, key=key)
        http(path + "/submit", body, 409)
        http(path + "/report", status=409)

        def completed():
            case = http(path)
            row = case["original"]
            assert case["state"] == "control"
            if row["execution_status"] in {"queued", "running"}:
                return None
            assert (row["execution_status"], row["verdict"]) == ("completed", "design_mismatch")
            return row

        row = wait_ready(completed, 185)
        assert row["publication"] and len(row["findings"]) == len(row["attempts"]) == 1
        attempt = row["attempts"][0]
        assert attempt["result"]["failure_signature"]["first_cycle"] == 14
        assert not row["evidence_unavailable"] and not row["replay_ready"]
        http("attempts/" + attempt["id"] + "/replay", {}, 404)
        assert [e["action"] for e in http(path + "/events")["items"]] == [
            "submit", "reserve_attempt", "ack_attempt"]
    elif action == "report":
        case = http(path)
        assert case["state"] == "sealed" and case["report_ready"] and case["report_sha256"] == digest
        assert case["actions"] == [] and case["outcome"] == "control_matched"
        raw = http(path + "/report", binary=True)
        assert sha256(raw).hexdigest() == digest
        http(path + "/report", status=304, extra={"If-None-Match": f'"{digest}"'})
        http(path + "/report", status=412, extra={"If-Match": '"stale"'})
        report = json.loads(raw)
        assert report["case_id"] == case["id"] and report["mode"] == "control"
        assert report["replacement"] is report["quarantine"] is report["export"] is None
        base = "attempts/" + report["original"]["id"]
        files = {}
        for item in http(base + "/artifacts")["items"]:
            if item["downloadable"]:
                data = http(base + "/artifacts/" + item["artifact_id"] + "/download", binary=True)
                assert len(data) == item["size_bytes"] and sha256(data).hexdigest() == item["sha256"]
                files[item["path"]] = data
        assert set(files) == {"contract.json", "checker.py", "fifo.sv", "stimulus.json", "observed.json", "dump.vcd"}
        csv_rows = list(csv.DictReader(http(base + "/samples.csv", binary=True).decode().splitlines()))
        observed = json.loads(files["observed.json"])
        assert len(csv_rows) == len(report["trace"]) == len(observed) == 18
        assert [r["cycle"] for r in observed] == list(range(18))
        assert [r["data"] for r in observed] == [0, 0, 0, 11, 11, 11, 11, 11, 17, 42, 63, 84, 84, 84, 0, 84, 84, 111]
        assert [i for i, r in enumerate(observed) if r["empty"]] == [0, 1, 3, 11, 12, 15, 17]
        assert [i for i, r in enumerate(observed) if r["full"]] == [7]
        for trace, pins, sample in zip(report["trace"], observed, csv_rows, strict=True):
            assert trace["cycle"] == pins["cycle"] == int(sample["cycle"])
            assert all(trace["observed_" + k] == pins[k] for k in ("data", "empty", "full"))
        assert report["trace"][14]["expected_empty"] is True and observed[14]["empty"] is False
        assert report["failure_signature"]["failure_class"] == "fifo.empty"
        assert report["failure_signature"]["first_cycle"] == 14
    else:
        raise ValueError("Unsupported CI check")


if __name__ == "__main__":
    {"launch": launch, "observe": observe}.get(sys.argv[1], client)(
        *(sys.argv[2:] if sys.argv[1] in ("launch", "observe") else sys.argv[1:]))
