"""Offline arithmetic integration faults. SQLite, in-process HTTP and synthetic pins only."""
from datetime import datetime
from hashlib import sha256
import json
from unittest.mock import Mock

import pytest
from sqlalchemy import select

from tests.api.conftest import db
from tests.api.test_arithmetic_workbench import job, workspace
from tests.arithmetic import test_studies
from tests.arithmetic.test_studies import synthetic_runner
from veriforge.contracts import AttemptResult
from veriforge.core import arithmetic_execution as execution, arithmetic_runtime as runtime
from veriforge.core import repair_jobs, service
from veriforge.core.database import Attempt, Dispatch, ReplayLink, RunEvent
from veriforge.core.dispatch import dispatch_pending
from veriforge.rtl.runner import encoded


def _deliver(key, db, root, runner=synthetic_runner):
    return execution.execute_attempt(key, sessions=db[1], root=root, runner=runner)


def _dispatch(db, root, queue):
    return dispatch_pending(db[1], runtime.Dispatcher(queue), control=runtime.control,
                            repair_runtime=runtime.binding(root))


def _events(db, case):
    with db[1]() as session:
        return list(session.scalars(select(RunEvent.kind).where(
            RunEvent.campaign_id == case["campaign_id"]).order_by(RunEvent.sequence)))


def test_lost_broker_ack_reuses_claim_and_releases_only_one_successor(job, workspace, db, tmp_path):
    case = job["cases"][0]
    key = case["attempt_id"]
    queue = Mock()
    # First send reached the queue but the response was lost. Neither send runs a tool.
    queue.enqueue.side_effect = [TimeoutError("private broker details"), None]
    assert _dispatch(db, tmp_path, queue) == {"sent": 0, "failed": 1}
    with db[1]() as session:
        intent = session.get(Dispatch, key)
        assert intent.sent_at is None and intent.error == "TimeoutError"
    assert _dispatch(db, tmp_path, queue) == {"sent": 1, "failed": 0}
    assert [call.args for call in queue.enqueue.call_args_list] == [(runtime.TARGET, "attempt", key)] * 2

    duplicate = Mock()

    def overlap(*args, **kwargs):
        assert _deliver(key, db, tmp_path, duplicate) == {"accepted": False}
        return synthetic_runner(*args, **kwargs)

    assert _deliver(key, db, tmp_path, overlap) == {"accepted": True}
    for _ in range(2):
        runtime.advance(db[1], root=tmp_path)
    assert _deliver(key, db, tmp_path, duplicate) == {"accepted": False}
    duplicate.assert_not_called()
    events = _events(db, case)
    assert events.count("attempt.running") == events.count("arithmetic.published") == 1
    cases = workspace[0].get(f"/api/repairs/{job['job_id']}").json()["cases"]
    assert [row["status"] for row in cases] == ["completed", "queued", *(["planned"] * 4)]
    with db[1]() as session:
        pending = select(Dispatch.attempt_id).join(Attempt).where(
            Dispatch.sent_at.is_(None), Attempt.execution_status == "queued")
        assert list(session.scalars(pending)) == [cases[1]["attempt_id"]]


@pytest.mark.parametrize("drift", ["generation", "release"])
def test_previous_grant_cannot_dispatch_or_claim(job, workspace, db, tmp_path, monkeypatch, drift):
    client, _, _, control = workspace
    case = job["cases"][0]
    if drift == "generation":
        raw = json.dumps({**json.loads(control.read_bytes()), "generation": "next"}).encode()
        control.write_bytes(raw)
        monkeypatch.setenv("VF_SESSION_SHA256", sha256(raw).hexdigest())
    else:
        monkeypatch.setenv("VF_ARITHMETIC_RELEASE", "sha256:" + "f" * 64)
    assert runtime.enabled()
    assert client.get(f"/api/repairs/{job['job_id']}").status_code == 401
    queue, runner = Mock(), Mock()
    assert _dispatch(db, tmp_path, queue) == {"sent": 0, "failed": 0}
    queue.enqueue.assert_not_called()
    assert _deliver(case["attempt_id"], db, tmp_path, runner) == {"accepted": False}
    runner.assert_not_called()
    runtime.advance(db[1], root=tmp_path)
    with db[1]() as session:
        report = repair_jobs.report(session, job["job_id"])["report"]
        assert report["execution_status"] == "interrupted"
        assert all(row["attempt_id"] is None for row in report["cases"][1:])
        assert session.get(Dispatch, case["attempt_id"]).sent_at is None


def test_cancel_running_witness_keeps_original_and_blocks_late_success(job, workspace, db, tmp_path):
    client = workspace[0]
    url = f"/api/repairs/{job['job_id']}"
    assert _deliver(job["cases"][0]["attempt_id"], db, tmp_path) == {"accepted": True}
    runtime.advance(db[1], root=tmp_path)
    original, witness, *_ = client.get(url).json()["cases"]
    key = witness["attempt_id"]
    # An old tab cannot interrupt the running job, even with the active cookie.
    assert client.post(url + "/cancel", headers={"X-VF-Tab": "expired"}).status_code == 401
    assert client.post(url + "/cancel", headers={"X-CSRF-Token": "expired"}).status_code == 403
    assert client.post(url + "/cancel", json={"attempt_id": key}).status_code == 400
    assert client.get(url).json()["cases"][1] == witness
    cancelled = []

    def late(*args, **kwargs):
        result = synthetic_runner(*args, **kwargs)
        assert result.verdict == "pass_within_scope"
        cancelled.append(client.post(url + "/cancel").json())
        return result

    assert _deliver(key, db, tmp_path, late) == {"accepted": False}
    assert cancelled[0]["execution_status"] == "cancelled"
    runtime.advance(db[1], root=tmp_path)
    wrapped = client.get(url + "/report").json()
    assert wrapped["sha256"] == cancelled[0]["report_hash"] == service.digest(wrapped["report"])
    rows = wrapped["report"]["cases"]
    assert rows[0] == original and original["design_verdict"] == "design_mismatch"
    assert rows[1]["execution_status"] == "cancelled" and rows[1]["result"] is None
    assert all(row["execution_status"] == "not_run" for row in rows[2:])
    assert client.get(f"/api/attempts/{key}/samples.csv").status_code == 409
    assert "arithmetic.published" not in _events(db, witness)
    with db[1]() as session:
        assert session.get(Attempt, key).lease != witness["execution_lease"]


@pytest.mark.parametrize("expire_at", ["runner_return", "publication"])
def test_deadline_crossed_while_active_blocks_publication(job, workspace, db, tmp_path, monkeypatch, expire_at):
    case = job["cases"][0]
    key = case["attempt_id"]
    deadline = datetime.fromisoformat(job["deadline_at"])
    expired = []

    def expire():
        expired.append(True)
        monkeypatch.setattr(repair_jobs, "now", lambda: deadline)

    def runner(*args, **kwargs):
        result = synthetic_runner(*args, **kwargs)
        if expire_at == "runner_return":
            expire()
        return result

    emit = service.emit

    def emit_and_expire(session, row, kind, payload=None):
        emit(session, row, kind, payload)
        if kind == "arithmetic.published" and expire_at == "publication":
            expire()  # Still inside the transaction, before commit.

    monkeypatch.setattr(service, "emit", emit_and_expire)
    delivered = _deliver(key, db, tmp_path, runner)
    assert expired == [True]
    runtime.advance(db[1], root=tmp_path)
    report = workspace[0].get(f"/api/repairs/{job['job_id']}/report").json()["report"]
    assert report["execution_status"] == "interrupted"
    assert all(row["attempt_id"] is None for row in report["cases"][1:])
    assert delivered == {"accepted": False}
    assert "arithmetic.published" not in _events(db, case)
    with db[1]() as session:
        attempt = session.get(Attempt, key)
        assert attempt.result is None and attempt.verdict is None and attempt.lease != case["execution_lease"]


def test_replay_must_remain_bound_to_the_selected_original(job, workspace, db, tmp_path):
    client = workspace[0]
    source, reproduction = job["original_attempt_id"], job["cases"][0]["attempt_id"]
    assert _deliver(reproduction, db, tmp_path) == {"accepted": True}
    replay = client.post(f"/api/attempts/{source}/replay").json()
    key = replay["attempts"][0]["id"]
    assert _deliver(key, db, tmp_path) == {"accepted": True}
    compare = f"/api/attempts/{reproduction}/compare/{key}"
    assert not client.get(compare).json()["exact_replay"]
    # Both checked originals have the same input, measurements and failure signature.
    # A changed DB pointer cannot turn the reproduction into the replay's parent.
    with db[1].begin() as session:
        session.get(ReplayLink, replay["id"]).source_attempt_id = reproduction
    assert client.get(compare).status_code == 409
    assert client.get(f"/api/attempts/{key}/samples.csv").status_code == 409


def test_passing_witness_does_not_mask_a_checked_regression(job, workspace, db, tmp_path, monkeypatch):
    """Simulate truncation in case five only, including both copies of the VCD pins."""
    client = workspace[0]
    url = f"/api/repairs/{job['job_id']}"
    native = test_studies._native

    def fault(plan):
        files = native(plan)
        assert plan.cycle_count == 5
        trace = json.loads(files["arithmetic-trace.json"])
        observed = trace["observed"]
        assert observed[4] == {"cycle": 4, "valid": True, "product": 65025}
        observed[4]["product"] = 1
        files["arithmetic-trace.json"] = encoded(trace)
        files["observed.json"] = encoded(observed)
        files["dump.vcd"] = test_studies._vcd({"variant": 0, "stimulus": json.loads(files["stimulus.json"])},
                                             observed)
        result = json.loads(files["result.json"])
        result["verdict"] = "design_mismatch"
        result["failure_signature"] = {**job["cases"][0]["result"]["failure_signature"], "first_cycle": 4}
        for ref in result["artifacts"]:
            raw = files[ref["path"]]
            ref.update(size_bytes=len(raw), sha256=sha256(raw).hexdigest())
        result["usage"]["artifact_bytes"] = sum(ref["size_bytes"] for ref in result["artifacts"])
        files["result.json"] = AttemptResult.model_validate(result).model_dump_json(indent=2).encode()
        return files

    for index in range(6):
        case = job["cases"][index]
        assert case["status"] == "queued", job["reason"]
        with monkeypatch.context() as patch:
            if index == 4:
                patch.setattr(test_studies, "_native", fault)
            assert _deliver(case["attempt_id"], db, tmp_path) == {"accepted": True}
        runtime.advance(db[1], root=tmp_path)
        job = client.get(url).json()
    assert job["execution_status"] == "completed" and job["reason"] == "failed_under_checks"
    wrapped = client.get(url + "/report").json()
    validation = wrapped["report"]["family_candidate_report"]["validation"]
    assert validation["witness"]["verdict"] == "pass_within_scope"
    assert validation["status"] == "failed_under_checks"
    assert [r["verdict"] for r in validation["regressions"]] == ["design_mismatch", "pass_within_scope"]
    assert validation["regressions"][0]["failure_signature"]["first_cycle"] == 4
    decision = {"report_hash": wrapped["sha256"], "decision": "accept"}
    assert client.post(url + "/decision", json=decision).status_code == 409
    rejected = client.post(url + "/decision", json={**decision, "decision": "reject"}).json()
    assert [row["decision"] for row in rejected["decisions"]] == ["reject"]
