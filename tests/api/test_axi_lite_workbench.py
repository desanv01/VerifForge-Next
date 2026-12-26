"""In-process AxiLite HTTP and lease checks using synthetic inputs. No simulator or queue."""
from datetime import timedelta
from hashlib import sha256
import json
import time
from unittest.mock import Mock
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select

from veriforge.api.axi_lite_workbench import create_app
from veriforge.core import axi_lite_evidence, axi_lite_execution, axi_lite_runtime, service
from veriforge.core.database import Attempt, Dispatch, now
from veriforge.core.axi_lite_repair import REQUEST

ORIGIN = "http://127.0.0.1:49122"


@pytest.fixture
def workspace(db, tmp_path, monkeypatch):
    launch = dict(profile="axi_lite", workspace_id="test-axi_lite", generation="first", display_name="AXI-Lite studies",
                  port=49122, expires_at=int(time.time()) + 3600, pairing_code="12345678", compute=True)
    ready = dict(queue=True, worker=True, simulator=True, export=True)
    control = tmp_path / "session.json"
    raw = json.dumps(launch).encode()
    control.write_bytes(raw)
    monkeypatch.setenv("VF_SESSION_SHA256", sha256(raw).hexdigest())
    monkeypatch.setenv("VF_AXI_LITE_RELEASE", "sha256:" + "c" * 64)
    monkeypatch.setattr(axi_lite_runtime, "CONTROL", control)
    monkeypatch.setattr(axi_lite_runtime, "readiness", lambda: ready)
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_bytes(b"<html><head></head></html>")
    app = create_app(db[0], web_root=tmp_path, artifact_root=tmp_path)
    with TestClient(app, base_url=ORIGIN) as client:
        assert 'name="veriforge-profile" content="axi_lite"' in client.get("/").text
        assert client.get("/api/projects").status_code == 401
        client.headers["Origin"] = ORIGIN
        paired = client.post("/api/runtime/pair", json={"code": launch["pairing_code"]}).json()
        assert client.get("/api/projects").status_code == 401
        client.headers.update({"X-VF-Tab": paired["tab_proof"], "X-CSRF-Token": paired["csrf_token"],
                               "Idempotency-Key": str(uuid4())})
        projects = client.get("/api/projects").json()["items"]
        assert [row["id"] for row in projects] == ["axil_strobe_bug", "axil_registers_correct"]
        body = {"project_id": projects[0]["id"]}
        yield client, body, ready, control


def test_scope_draft_and_queued_cancellation(workspace, db):
    client, body, ready, control = workspace
    path = "/api/campaigns"
    assert client.post(path, json=body, headers={"Origin": "http://localhost"}).status_code == 403
    assert client.post(path, json=body, headers={"X-CSRF-Token": "wrong"}).status_code == 403
    for project in ("multiplier_correct", "axil_aw_w_order_bug", "axil_response_stability_bug"):
        assert client.get("/api/projects/" + project).status_code == 404
        assert client.post(path, json={"project_id": project}).status_code == 422
    assert client.get("/api/investigations").status_code == 404
    assert client.post(path, json={**body, "project_id": "fifo_correct"}).status_code == 422
    assert client.post(path, json={**body, "plan": {"operations": [{"op": "idle"}]}}).status_code == 422
    preview = client.post(path + "/preview", json=body).json()
    assert preview["stimulus"] == preview["plan"]["cycles"] and len(preview["stimulus"]) == 9
    assert preview["plan_hash"] == "a9549965bf3c0edadde2c93aa887c433d20697eaf8fc15875446edd6bb455ccf"
    assert client.post(path, json=body, headers={"Idempotency-Key": "bad"}).status_code == 422
    response = client.post(path, json=body)
    assert response.status_code == 201, response.text
    draft = response.json()
    assert draft["attempts"] == [] and draft["stimulus_sha256"] == preview["stimulus_sha256"]
    assert client.post(path, json=body).json()["id"] == draft["id"]
    assert client.post(path, json={"project_id": "axil_registers_correct"}).status_code == 409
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
    assert not axi_lite_execution.execute_attempt(key, runner=None, sessions=db[1])["accepted"]
    assert client.post(f"/api/attempts/{key}/replay").status_code == 409
    control.write_bytes(b"{}")
    assert client.get(campaign).status_code == 401
    assert client.get("/api/runtime/status").json()["state"] == "withdrawn"


def test_new_pair_fences_tab_and_missing_capabilities_do_not_hide_history(workspace):
    client, body, ready, _ = workspace
    path = "/api/campaigns"
    draft = client.post(path, json=body).json()
    paired = client.post("/api/runtime/pair", json={"code": "12345678"}).json()
    assert client.get(path).status_code == 401
    assert client.post(path, json=body).status_code == 401
    client.headers["X-VF-Tab"] = paired["tab_proof"]
    assert client.post(path, json=body).status_code == 403
    client.headers["X-CSRF-Token"] = paired["csrf_token"]
    ready["simulator"] = False
    assert client.get(path).json()["items"][0]["id"] == draft["id"]
    assert client.post(f"{path}/{draft['id']}/start").status_code == 503
    assert client.post(path, content=b'{"project_id":"x","project_id":"axil_strobe_bug"}',
                       headers={"Content-Type": "application/json"}).status_code == 400
    assert client.get("/api/contracts/axil-registers-v1").json()["sampling"] == "settled_pre_rising_edge"
    assert client.get("/api/contracts/unsigned-multiplier-v1").status_code == 404


def test_claim_interruption_and_no_late_publication(workspace, db, tmp_path):
    client, body, _, _ = workspace
    draft = client.post("/api/campaigns", json=body).json()
    path = "/api/campaigns/" + draft["id"]
    key = client.post(path + "/start").json()["attempts"][0]["id"]
    observations = []

    def interrupt(experiment, output, *, cancel_event, stimulus_bytes, attempt_id):
        duplicate = axi_lite_execution.execute_attempt(key, runner=None, sessions=db[1], root=tmp_path)
        observations.append((duplicate, sha256(stimulus_bytes).hexdigest(),
                             client.post(path + "/cancel").json()["execution_status"]))
        raise InterruptedError

    assert axi_lite_execution.execute_attempt(key, runner=interrupt, sessions=db[1], root=tmp_path) == {"accepted": False}
    assert observations == [({"accepted": False}, draft["stimulus_sha256"], "cancelled")]
    assert client.get(path).json()["attempts"][0]["result"] is None
    events = client.get(path + "/events?after=1").json()["items"]
    assert [event["kind"] for event in events].count("attempt.running") == 1
    assert events[-1]["kind"] == "campaign.cancelled"


def _run(db, root, attempt_id, runner=None):
    from tests.axi_lite.test_studies import synthetic_runner

    result = axi_lite_execution.execute_attempt(attempt_id, sessions=db[1], root=root,
                                                  runner=runner or synthetic_runner)
    assert result == {"accepted": True}, result
    assert not axi_lite_execution.execute_attempt(attempt_id, sessions=db[1], root=root, runner=None)["accepted"]


def _assert_blocked(client, key, state, root):
    url = f"/api/attempts/{key}"
    response = client.get(url)
    assert response.status_code == 200
    detail = response.json()
    assert detail["evidence_state"] == state and detail["evidence_unavailable"]
    assert not detail["repair_ready"] and not detail["replay_ready"]
    assert detail["attempts"][0]["result"] is None and not detail["findings"]
    assert detail["observed"] is detail["check"] is detail["comparison"] is None
    assert root.name not in response.text and "private-output" not in response.text
    for suffix in ("/artifacts", "/samples.csv", "/repairs/preview"):
        assert client.get(url + suffix).status_code == 409
    for suffix in ("/replay", "/exports"):
        assert client.post(url + suffix, headers={"Idempotency-Key": str(uuid4())}).status_code == 409
    return detail


def test_evidence_readback_distinguishes_missing_and_damaged(workspace, db, tmp_path):
    client, body, _, _ = workspace
    draft = client.post("/api/campaigns", json=body).json()
    assert draft["evidence_state"] == "none" and not draft["evidence_unavailable"]
    key = client.post(f"/api/campaigns/{draft['id']}/start").json()["attempts"][0]["id"]
    _run(db, tmp_path, key)
    url = f"/api/attempts/{key}"
    assert client.get(url).json()["evidence_state"] == "verified"
    replay = client.post(url + "/replay", headers={"Idempotency-Key": str(uuid4())})
    child = replay.json()["attempts"][0]["id"]
    _run(db, tmp_path, child)
    directory = tmp_path / key
    path = directory / "dump.vcd"
    original = path.read_bytes()
    path.write_bytes(b"private-output")
    assert _assert_blocked(client, key, "damaged", tmp_path)["verdict"] == "design_mismatch"
    path.unlink()
    _assert_blocked(client, key, "missing", tmp_path)
    assert client.get(f"/api/attempts/{child}").json()["evidence_state"] == "missing"
    path.write_bytes(original)
    moved = directory.rename(tmp_path / "private-output")
    _assert_blocked(client, key, "missing", tmp_path)
    moved.rename(directory)
    assert client.get(url).json()["evidence_state"] == "verified"


def test_interrupted_attempt_is_unpublished_even_with_partial_files(workspace, db, tmp_path):
    client, body, _, _ = workspace
    draft = client.post("/api/campaigns", json=body).json()
    key = client.post(f"/api/campaigns/{draft['id']}/start").json()["attempts"][0]["id"]
    with db[1].begin() as session:
        service.claim(session, key)
        session.get(Attempt, key).heartbeat_at = now() - timedelta(seconds=60)
    with db[1].begin() as session:
        assert service.recover_stale(session, stale_seconds=45) == 1
    (tmp_path / key).mkdir()
    (tmp_path / key / "private-output").write_bytes(b"partial")
    assert _assert_blocked(client, key, "unpublished", tmp_path)["execution_status"] == "interrupted"


@pytest.fixture
def job(workspace, db, tmp_path):
    client, body, ready, _ = workspace
    draft = client.post("/api/campaigns", json=body).json()
    started = client.post(f"/api/campaigns/{draft['id']}/start").json()
    key = started["attempts"][0]["id"]
    _run(db, tmp_path, key)
    base = f"/api/attempts/{key}"
    detail = client.get(base).json()
    assert detail["repair_ready"] and detail["observed"][7]["r_data"] == 0xAABBCCDD
    assert detail["check"]["checked_cycles"] == 8 and len(detail["observed"]) == 9
    assert not detail["attempts"][0]["result"]["trace"]
    url = base + "/repairs"
    preview = client.get(url + "/preview")
    assert preview.status_code == 200, preview.text
    plans = preview.json()
    assert [case["cycle_count"] for case in plans["cases"]] == [9, 9, 9, 10, 11, 7, 149]
    assert plans["reserved_cycles"] == 204 and plans["limits"]["max_wall_seconds"] == 2100
    assert plans["reserved_artifact_bytes"] == 28 * 1024**2
    assert client.post(url, json=REQUEST).status_code == 422
    headers = {"X-VF-Confirmation": plans["confirmation"], "Idempotency-Key": str(uuid4())}
    assert client.post(url, headers={**headers, "X-VF-Confirmation": "bad"}, json=REQUEST).status_code == 409
    assert client.post(url, headers=headers, json={**REQUEST, "max_attempts": 7}).status_code == 422
    ready["worker"] = False
    assert client.post(url, headers=headers, json=REQUEST).status_code == 503
    ready["worker"] = True
    accepted = client.post(url, headers=headers, json=REQUEST)
    assert accepted.status_code == 202, accepted.text
    result = accepted.json()
    assert client.post(url, headers=headers, json=REQUEST).json()["job_id"] == result["job_id"]
    assert client.get(url).json()["items"] == [result]
    assert client.get("/api/campaigns").json()["items"][0]["jobs"][0]["job_id"] == result["job_id"]
    assert [case["status"] for case in result["cases"]] == ["queued", *(["planned"] * 6)]
    assert client.get(f"/api/repairs/{result['job_id']}/report").status_code == 409
    return result


def test_synthetic_seven_checks_decision_replay_exports(job, workspace, db, tmp_path, monkeypatch):
    client = workspace[0]
    url = f"/api/repairs/{job['job_id']}"
    for n in range(7):
        case = job["cases"][n]
        assert case["status"] == "queued", job["reason"]
        assert client.post(f"/api/campaigns/{case['campaign_id']}/start").status_code == 409
        assert client.post(f"/api/campaigns/{case['campaign_id']}/cancel").status_code == 409
        _run(db, tmp_path, case["attempt_id"])
        axi_lite_runtime.advance(db[1], root=tmp_path)
        job = client.get(url).json()
        assert job["cases"][n]["status"] == "completed", job["reason"]
    assert job["reason"] == "validated_under_checks"
    assert job["cases"][0]["result"]["failure_signature"]["first_cycle"] == 7
    assert all(case["result"]["verdict"] == "pass_within_scope" for case in job["cases"][1:])
    second = client.get(f"/api/attempts/{job['cases'][1]['attempt_id']}").json()
    assert second["observed"][7]["r_data"] == 0x11BB33DD and second["check"]["checked_cycles"] == 9
    assert second["source_attempt_id"] is None
    report = client.get(url + "/report")
    assert report.status_code == 200, report.text
    wire = report.json()
    digest = sha256(wire["canonical_json"].encode()).hexdigest()
    assert digest == wire["sha256"] == job["report_hash"]
    assert not wire["report"]["physical_cleanup_verified"] and not wire["report"]["operational_acceptance"]
    assert json.loads(wire["canonical_json"]) == wire["report"]
    decision = {"report_hash": digest, "decision": "accept"}
    with monkeypatch.context() as drift:
        drift.setenv("VF_AXI_LITE_RELEASE", "sha256:" + "d" * 64)
        # A fresh session on the new image may read but cannot decide an old study.
        with TestClient(create_app(db[0], web_root=tmp_path, artifact_root=tmp_path), base_url=ORIGIN) as other:
            other.headers.update({"Origin": ORIGIN, "Idempotency-Key": str(uuid4())})
            pair = other.post("/api/runtime/pair", json={"code": "12345678"}).json()
            other.headers.update({"X-VF-Tab": pair["tab_proof"], "X-CSRF-Token": pair["csrf_token"]})
            assert other.get(url + "/report").status_code == 200
            assert other.post(url + "/decision", json=decision).status_code == 409
    with monkeypatch.context() as outage:
        outage.setitem(workspace[2], "simulator", False)
        assert client.post(url + "/decision", json=decision).status_code == 409
    assert client.get(url).json()["decisions"] == []
    assert client.post(url + "/decision", json={**decision, "report_hash": "wrong"}).status_code == 409
    for _ in range(2):
        assert len(client.post(url + "/decision", json=decision).json()["decisions"]) == 1
    assert client.post(url + "/decision", json={**decision, "decision": "reject"}).status_code == 409
    assert client.get(url + "/report").json() == wire
    files = []
    for key in (job["original_attempt_id"], job["cases"][1]["attempt_id"]):
        base = f"/api/attempts/{key}"
        client.headers["Idempotency-Key"] = key
        replay = client.post(base + "/replay")
        assert replay.status_code == 202, replay.text
        fresh = replay.json()["attempts"][0]["id"]
        assert client.post(base + "/replay").json()["attempts"][0]["id"] == fresh
        _run(db, tmp_path, fresh)
        comparison = client.get(f"{base}/compare/{fresh}").json()
        assert comparison["exact_replay"] and comparison["reproduced"]
        assert client.get(f"/api/attempts/{fresh}").json()["comparison"] == comparison
        samples = client.get(base + "/samples.csv")
        assert samples.status_code == 200 and len(samples.content.splitlines()) == 10
        assert "no-store" in samples.headers["cache-control"]
        artifacts = client.get(base + "/artifacts").json()["items"]
        waveform = next(ref for ref in artifacts if ref["path"] == "dump.vcd")
        vcd = client.get(f"{base}/artifacts/{waveform['artifact_id']}/download")
        assert vcd.status_code == 200 and sha256(vcd.content).hexdigest() == waveform["sha256"]
        assert "attachment" in vcd.headers["content-disposition"] and "no-store" in vcd.headers["cache-control"]
        assert client.get(base + "/artifacts/foreign/download").status_code == 404
        export_id = client.post(base + "/exports").json()["id"]
        assert client.post(base + "/exports").json()["id"] == export_id
        export = f"/api/exports/{export_id}"
        assert axi_lite_execution.execute_export(export_id, sessions=db[1], root=tmp_path) == {"accepted": True}
        download = client.get(export + "/download")
        assert download.status_code == 200
        files.append(download.content)
        headers = {"Content-Type": "application/zip"}
        assert client.post(export + "/verify", content=files[-1], headers=headers).json()["status"] == "matches_selected_export"
    assert client.post(export + "/verify", content=files[0], headers=headers).json()["status"] == "different_attempt"
    path = tmp_path / job["cases"][2]["attempt_id"] / "dump.vcd"
    path.write_bytes(b"changed")
    assert client.get(url + "/report").status_code == 409
    assert client.post(url + "/decision", json=decision).status_code == 409


def test_reproduction_gate(job, workspace, db, tmp_path, monkeypatch):
    def different(parent, study):
        raise ValueError("Shifted sample")

    monkeypatch.setattr(axi_lite_evidence, "require_reproduction", different)
    _run(db, tmp_path, job["cases"][0]["attempt_id"])
    axi_lite_runtime.advance(db[1], root=tmp_path)
    status = workspace[0].get(f"/api/repairs/{job['job_id']}").json()
    assert status["reason"] == "original_not_reproduced"
    assert all(case["attempt_id"] is None for case in status["cases"][1:])


def test_cancel_job_fences_delivery(job, workspace, db, tmp_path):
    url = f"/api/repairs/{job['job_id']}"
    client = workspace[0]
    assert client.post(url + "/cancel").json()["execution_status"] == "cancelled"
    key = job["cases"][0]["attempt_id"]
    assert not axi_lite_execution.execute_attempt(key, sessions=db[1], root=tmp_path, runner=None)["accepted"]
    report = client.get(url + "/report").json()
    assert report["report"]["execution_status"] == "cancelled"
    body = {"decision": "accept", "report_hash": report["sha256"]}
    assert client.post(url + "/decision", json=body).status_code == 409


def test_revoke_without_grant_and_reopen_history(job, workspace, db, tmp_path, monkeypatch):
    client, _, _, control = workspace
    url = f"/api/repairs/{job['job_id']}"
    launch = json.loads(control.read_bytes())
    monkeypatch.delenv("VF_SESSION_SHA256")
    monkeypatch.delenv("VF_AXI_LITE_RELEASE")
    monkeypatch.setattr(axi_lite_runtime, "make_engine", lambda: db[0])
    axi_lite_runtime.revoke()
    assert client.get(url).status_code == 401
    raw = json.dumps({**launch, "generation": "history", "compute": False}).encode()
    control.write_bytes(raw)
    monkeypatch.setenv("VF_SESSION_SHA256", sha256(raw).hexdigest())
    monkeypatch.setenv("VF_AXI_LITE_RELEASE", "sha256:" + "c" * 64)
    with TestClient(create_app(db[0], web_root=tmp_path, artifact_root=tmp_path), base_url=ORIGIN) as history:
        history.headers.update({"Origin": ORIGIN, "Idempotency-Key": str(uuid4())})
        paired = history.post("/api/runtime/pair", json={"code": launch["pairing_code"]}).json()
        history.headers.update({"X-VF-Tab": paired["tab_proof"], "X-CSRF-Token": paired["csrf_token"]})
        assert history.get(url).json()["execution_status"] == "interrupted"
        assert history.get(url + "/report").json()["report"]["execution_status"] == "interrupted"
        assert history.post(url + "/cancel").status_code == 403
        assert history.post("/api/campaigns", json=workspace[1]).status_code == 403
        assert history.get("/api/repairs/" + str(uuid4())).status_code == 404


def test_fixed_dispatch_targets_and_heartbeat(workspace, monkeypatch, tmp_path):
    queue = Mock()
    worker = axi_lite_runtime.Dispatcher(queue)
    key = str(uuid4())
    with pytest.raises(RuntimeError):
        worker.enqueue("unsafe")
    with pytest.raises(RuntimeError):
        worker.send("planner", key)
    worker.enqueue(key)
    queue.enqueue.assert_called_once_with("veriforge.core.axi_lite_runtime.deliver", "attempt", key,
                                          job_timeout=240, result_ttl=0, failure_ttl=60)
    assert axi_lite_runtime.deliver("attempt", key + "-extra") == {"accepted": False}


def test_worker_reuses_bounded_pool_for_attempts_and_exports(workspace, monkeypatch):
    engine = Mock()
    monkeypatch.setattr(axi_lite_runtime, "create_engine", engine)
    monkeypatch.setattr(axi_lite_runtime, "database_url", lambda: "postgresql://local")
    attempt, export = Mock(), Mock()
    monkeypatch.setattr(axi_lite_execution, "execute_attempt", attempt)
    monkeypatch.setattr(axi_lite_execution, "execute_export", export)
    axi_lite_runtime.worker_sessions.cache_clear()
    try:
        factory = axi_lite_runtime.worker_sessions()
        for _ in range(16):
            for kind, call in (("attempt", attempt), ("export", export)):
                key = str(uuid4())
                axi_lite_runtime.deliver(kind, key)
                assert call.call_args.args == (key,)
                assert call.call_args.kwargs["sessions"] is factory
        engine.assert_called_once_with("postgresql://local", pool_pre_ping=True, pool_size=4, max_overflow=1)
    finally:
        axi_lite_runtime.worker_sessions.cache_clear()
