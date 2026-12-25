"""In-process FIFO HTTP and lease checks using synthetic inputs. No simulator or queue."""
from hashlib import sha256
import json
import time
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select

from veriforge.api.execution_workbench import create_app
from veriforge.core import fifo_evidence, fifo_execution, fifo_runtime
from veriforge.core.database import Dispatch
from veriforge.rtl import oracle, runner

ORIGIN = "http://127.0.0.1:49122"


@pytest.fixture
def workspace(db, tmp_path, monkeypatch):
    launch = dict(workspace_id="test-fifo", generation="first", display_name="FIFO studies",
                  port=49122, expires_at=int(time.time()) + 3600, pairing_code="12345678", compute=True)
    ready = dict(queue=True, worker=True, simulator=True, export=True)
    control = tmp_path / "session.json"
    raw = json.dumps(launch).encode()
    control.write_bytes(raw)
    monkeypatch.setenv("VF_SESSION_SHA256", sha256(raw).hexdigest())
    monkeypatch.setenv("VF_FIFO_RELEASE", "sha256:" + "c" * 64)
    monkeypatch.setattr(fifo_runtime, "CONTROL", control)
    monkeypatch.setattr(fifo_runtime, "readiness", lambda: ready)
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_bytes(b"<html><head></head></html>")
    app = create_app(db[0], web_root=tmp_path, artifact_root=tmp_path)
    with TestClient(app, base_url=ORIGIN) as client:
        assert 'name="veriforge-profile" content="fifo"' in client.get("/").text
        assert client.get("/api/projects").status_code == 401
        client.headers["Origin"] = ORIGIN
        paired = client.post("/api/runtime/pair", json={"code": launch["pairing_code"]}).json()
        assert client.get("/api/projects").status_code == 401
        client.headers.update({"X-VF-Tab": paired["tab_proof"], "X-CSRF-Token": paired["csrf_token"],
                               "Idempotency-Key": "sample"})
        projects = client.get("/api/projects").json()["items"]
        assert [row["id"] for row in projects] == ["fifo_correct", "fifo_reset_bug"]
        body = {"project_id": projects[1]["id"], "plan": projects[1]["plan"]}
        yield client, body, ready, control


def test_scope_draft_and_queued_cancellation(workspace, db):
    client, body, ready, control = workspace
    path = "/api/campaigns"
    assert client.post(path, json=body, headers={"Origin": "http://localhost"}).status_code == 403
    assert client.post(path, json=body, headers={"X-CSRF-Token": "wrong"}).status_code == 403
    assert client.get("/api/projects/multiplier_correct").status_code == 404
    assert client.get("/api/investigations").status_code == 404
    assert client.post(path, json={**body, "project_id": "fifo_correct"}).status_code == 422
    assert client.post(path, json={**body, "plan": {**body["plan"], "operations": [{"op": "idle"}]}}).status_code == 422
    preview = client.post(path + "/preview", json=body).json()
    assert len(preview["expected"]) == 18
    response = client.post(path, json=body)
    assert response.status_code == 201, response.text
    draft = response.json()
    assert draft["attempts"] == [] and draft["stimulus_sha256"] == preview["stimulus_sha256"]
    assert client.post(path, json=body).json()["id"] == draft["id"]
    with db[1]() as session:
        assert session.scalar(select(Dispatch)) is None
    campaign = path + "/" + draft["id"]
    ready["worker"] = False
    assert client.post(campaign + "/start").status_code == 503
    assert client.get(campaign).json()["execution_status"] == "draft"
    ready["worker"] = True
    queued = client.post(campaign + "/start").json()
    assert queued["execution_status"] == "queued"
    assert client.post(campaign + "/start").json() == queued
    assert client.get(path).json()["items"][0]["attempts"][0]["id"] == queued["attempts"][0]["id"]
    assert client.post(campaign + "/cancel").json()["verdict"] is None
    key = queued["attempts"][0]["id"]
    assert not fifo_execution.execute_attempt(key, runner=None, sessions=db[1])["accepted"]
    assert client.post(f"/api/attempts/{key}/replay").status_code == 409
    control.write_bytes(b"{}")
    assert client.get(campaign).status_code == 401
    assert client.get("/api/runtime/status").json()["state"] == "withdrawn"


def test_claim_interruption_and_no_late_publication(workspace, db, tmp_path):
    client, body, _, _ = workspace
    draft = client.post("/api/campaigns", json=body).json()
    path = "/api/campaigns/" + draft["id"]
    key = client.post(path + "/start").json()["attempts"][0]["id"]
    observations = []

    def interrupt(experiment, output, *, cancel_event, stimulus_bytes):
        duplicate = fifo_execution.execute_attempt(key, runner=None, sessions=db[1], root=tmp_path)
        observations.append((duplicate, sha256(stimulus_bytes).hexdigest(),
                             client.post(path + "/cancel").json()["execution_status"]))
        raise InterruptedError

    assert fifo_execution.execute_attempt(key, runner=interrupt, sessions=db[1], root=tmp_path) == {"accepted": False}
    assert observations == [({"accepted": False}, draft["stimulus_sha256"], "cancelled")]
    assert client.get(path).json()["attempts"][0]["result"] is None
    events = client.get(path + "/events?after=1").json()["items"]
    assert [event["kind"] for event in events].count("attempt.running") == 1
    assert events[-1]["kind"] == "campaign.cancelled"


def _synthetic(experiment, output, *, cancel_event, stimulus_bytes):
    """Prepare deterministic file formats for custody tests without any hardware claim."""
    def synthetic(command, folder, *args):
        for name in ("dump.vcd", "results.xml", "execution.log"):
            (folder / name).write_bytes(b"synthetic")
        (folder / "built.marker").write_bytes(b"build completed; functional verdict pending")
        raw = (folder / "stimulus.json").read_bytes()
        rows = [{k: row[k] for k in ("cycle", "data", "empty", "full")}
                for row in oracle.expected_trace(runner.strict_json(raw), 4)]
        rows[14]["empty"] = False
        (folder / "observed.json").write_bytes(runner.encoded(rows))
        (folder / "consumed.json").write_bytes(runner.encoded({
            "stimulus_size": len(raw), "stimulus_sha256": runner.digest(raw), "sample_count": len(rows),
        }))
        return 0, None

    with (patch.object(runner, "_bounded", synthetic),
          patch.object(runner.platform, "system", return_value="Linux"),
          patch.object(runner.platform, "platform", return_value="Linux-synthetic"),
          patch.object(runner.shutil, "which", return_value="mock"),
          patch.object(runner.subprocess, "run", return_value=SimpleNamespace(stdout="Verilator 5.042 synthetic")),
          patch.object(runner.importlib.metadata, "version", return_value="2.0.1")):
        return runner.run_experiment(experiment, output, cancel_event=cancel_event, stimulus_bytes=stimulus_bytes)


def test_synthetic_replay_export_and_source_recheck(workspace, db, tmp_path):
    client, body, _, _ = workspace

    def checked_get(url, *attempts):
        with patch.object(fifo_evidence, "_verified_files", wraps=fifo_evidence._verified_files) as verify:
            response = client.get(url)
        assert sorted(call.args[0].name for call in verify.call_args_list) == sorted(attempts)
        return response

    options = dict(sessions=db[1], root=tmp_path)
    draft = client.post("/api/campaigns", json=body).json()
    parent = client.post(f"/api/campaigns/{draft['id']}/start").json()["attempts"][0]["id"]
    assert fifo_execution.execute_attempt(parent, runner=_synthetic, **options) == {"accepted": True}
    path = f"/api/attempts/{parent}"
    source = client.get(path).json()
    assert source["replay_ready"] and source["verdict"] == "design_mismatch"
    response = client.post(path + "/replay")
    assert response.status_code == 202, response.text
    replay = response.json()
    assert client.post(path + "/replay").json() == replay
    child = replay["attempts"][0]["id"]
    assert parent != child and replay["source_attempt_id"] == parent
    assert fifo_execution.execute_attempt(child, runner=_synthetic, **options) == {"accepted": True}
    child_path = f"/api/attempts/{child}"
    assert client.get(child_path).json()["comparison"]["status"] == "defect_reproduced"
    assert client.get(path).json() == source
    comparison = checked_get(path + "/compare/" + child, parent, child)
    assert comparison.json()["status"] == "defect_reproduced"
    files = checked_get(child_path + "/artifacts", child).json()["items"]
    ref = next(r for r in files if r["path"] == "stimulus.json")
    download = checked_get(child_path + "/artifacts/" + ref["artifact_id"] + "/download", child)
    assert download.status_code == 200 and sha256(download.content).hexdigest() == source["stimulus_sha256"]
    assert checked_get(child_path + "/samples.csv", child).content.count(b"\n") == 19
    assert client.get(child_path + "/exports").json() == {"attempt_id": child, "items": []}
    job = client.post(child_path + "/exports").json()
    assert client.post(child_path + "/exports").json()["id"] == job["id"]
    assert client.get(child_path + "/exports").json()["items"] == [job]
    assert fifo_execution.execute_export(job["id"], **options) == {"accepted": True}
    export = "/api/exports/" + job["id"]
    raw = client.get(export + "/download")
    assert raw.status_code == 200
    assert client.get(export).json()["sha256"] == sha256(raw.content).hexdigest()
    assert client.get(child_path + "/exports").json()["items"] == [client.get(export).json()]
    assert client.get(path + "/exports").json()["items"] == []
    verify = client.post(export + "/verify", headers={"Content-Type": "application/zip"}, content=raw.content)
    assert verify.json()["status"] == "matches_selected_export"
    assert verify.json()["manifest"]["lineage"]["parent_attempt_id"] == parent
    assert not fifo_execution.execute_export(job["id"], **options)["accepted"]

    wave = next(r for r in files if r["path"] == "dump.vcd")
    wave_url = child_path + "/artifacts/" + wave["artifact_id"] + "/download"
    original = checked_get(wave_url, child)
    assert original.status_code == 200 and original.content == b"synthetic"
    saved = tmp_path / child / "dump.vcd"
    saved.write_bytes(b"Synthetic")
    assert checked_get(wave_url, child).status_code == 409
    replacement = tmp_path / "replacement.vcd"
    replacement.write_bytes(original.content)
    saved.unlink()
    saved.hardlink_to(replacement)
    assert checked_get(wave_url, child).status_code == 409

    child2 = client.post(path + "/replay", headers={"Idempotency-Key": "new"}).json()["attempts"][0]["id"]
    (tmp_path / parent / "stimulus.json").write_bytes(b"[]")
    assert client.post(path + "/replay", headers={"Idempotency-Key": "again"}).status_code == 409
    assert fifo_execution.execute_attempt(child2, runner=_synthetic, **options)["infrastructure_error"]
    assert not (tmp_path / child2).exists()
