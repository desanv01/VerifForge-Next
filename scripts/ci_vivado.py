"""Ordinary paired HTTP acceptance of a disposable public Vivado rehearsal."""
from hashlib import sha256
from http.cookiejar import CookieJar
from io import BytesIO
import json
from pathlib import Path
import secrets
import sys
import time
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, ProxyHandler, Request, build_opener
from uuid import uuid4
from zipfile import ZipFile


def launch(folder, head):
    owner = secrets.token_hex(16)
    data = dict(profile="vivado", mode="rehearsal", workspace_id=owner, source_workspace=owner,
                generation=secrets.token_hex(16), restored=False, compute=True, app_head=head,
                display_name="Public reset rehearsal", port=8000, pairing_code=f"{secrets.randbelow(100000000):08d}",
                expires_at=int(time.time()) + 1800, versions={}, capacity={})
    (Path(folder) / "session.json").write_text(json.dumps(data))
    print(owner)


def exercise(session):
    origin = "http://127.0.0.1:" + str(session["port"])
    headers = {"Origin": origin, "Content-Type": "application/json"}
    opener = build_opener(ProxyHandler({}), HTTPCookieProcessor(CookieJar()))

    def http(path, body=None, status=200, *, raw=False, extra=None):
        req = Request(origin + "/api/" + path, headers={**headers, **(extra or {})},
                      data=json.dumps(body).encode() if body is not None else None)
        try:
            res = opener.open(req, timeout=15)
        except HTTPError as exc:
            res = exc
        with res:
            assert res.status == status, (path, res.status, status)
            data = res.read()
            if status != 200:
                return None
            assert res.headers["Cache-Control"] == "no-store"
            if path.startswith("vivado/"):
                assert res.headers["X-Content-SHA256"] == sha256(data).hexdigest()
            return data if raw else json.loads(data)

    def wait(probe, seconds=90):
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            try:
                if result := probe():
                    return result
            except OSError:
                pass
            time.sleep(.6)
        raise TimeoutError("Study did not reach the required state")

    wait(lambda: http("runtime/status"))
    http("vivado/readiness", status=401)
    pair = http("runtime/pair", {"code": session["pairing_code"]})
    headers["X-VF-Tab"] = pair["tab_proof"]
    ready = http("vivado/readiness")
    study = ready["studies"][0]
    path = "vivado/studies/" + study["id"]
    http(path + "/approve", {}, 403)
    headers["X-CSRF-Token"] = pair["csrf_token"]
    wait(lambda: http("vivado/readiness")["ready"])
    http(path + "/approve", {"stage": "native"}, 422)

    def submit(action, **fields):
        key = str(uuid4())
        body = dict(workspace_id=session["workspace_id"], request_key=key, expected_version=study["version"],
                    attempt_id=study["attempt_id"], **fields)
        result = http(path + "/" + action, body, extra={"Idempotency-Key": key})
        assert http(path + "/requests/" + key)["attempt_id"] == result["attempt_id"]
        assert http(path + "/" + action, body)["attempt_id"] == result["attempt_id"]
        return result

    def completed():
        result = http(path)
        assert result["status"] in ("queued", "running", "completed"), result["status"]
        return result if result["status"] == "completed" else None

    def verify(count):
        files = {}
        for item in study["files"] + [study["export"]]:
            route = "/exports/" if item == study["export"] else "/files/"
            data = http(path + route + item["id"], raw=True)
            assert len(data) == item["size"] and sha256(data).hexdigest() == item["sha256"]
            files[item["name"]] = data
        archive = files.pop("rehearsal.zip")
        with ZipFile(BytesIO(archive)) as bundle:
            assert len(bundle.namelist()) == len(files) == count
            assert {name: bundle.read(name) for name in bundle.namelist()} == files
        assert http(path + "/report", raw=True) == files["report.json"]
        http(path + "/report", status=304, extra={"If-None-Match": '"' + sha256(files["report.json"]).hexdigest() + '"'})
        assert study["report"]["eligibility"]["native"] is False
        print("Verified published control members", count, sha256(archive).hexdigest(), flush=True)

    for stage, side, count in (("original", "O", 21), ("candidate", "K", 41)):
        submit("approve", stage=stage)
        study = wait(completed, 155)
        verify(count)
        trace = study["report"]["stages"]["F-" + side]
        assert trace["tool_version"].startswith("Verilator 5.042 ")
        assert [row["edge"] for row in trace["samples"]] == list(range(12))
        assert [r["edge"] for r in trace["samples"] if (0 if r["rst"] else r["d"]) != r["q"]] == (
            [1, 5] if side == "O" else [])
    assert study["report"]["public_control"]["candidate_verified"]
    study = submit("decision", outcome="accept", reason="Public reset exercise only.")
    verify(41)
    study = submit("verify")
    assert len(study["attempts"]) == 2


if __name__ == "__main__":
    if sys.argv[1] == "launch":
        launch(*sys.argv[2:])
    elif sys.argv[1] == "exercise":
        exercise(json.loads(Path("/control/session.json").read_bytes()))
    else:
        raise SystemExit("Unknown control")
