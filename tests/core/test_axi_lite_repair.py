"""Synthetic job-level negative cases. These checks exercise neither RQ nor Verilator."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier, Event
import time
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from tests.axi_lite import test_studies as pins
from veriforge.contracts import AttemptResult, FailureSignature
from veriforge.core import axi_lite_execution as live, axi_lite_profile as profile
from veriforge.core import axi_lite_repair as repair, axi_lite_runtime as runtime, repair_jobs, service
from veriforge.core.catalog import seed_catalog
from veriforge.core.database import Attempt, Base, Dispatch, make_engine, now, session_factory
from veriforge.core.repair_models import RepairCase, RepairJob
from veriforge.rtl.runner import strict_json


@pytest.fixture
def original(tmp_path, monkeypatch):
    launch = dict(profile="axi_lite", generation="synthetic", compute=True, workspace_id="synthetic",
                  expires_at=int(time.time()) + 3600)
    monkeypatch.setattr(runtime, "current", lambda: launch)
    monkeypatch.setattr(runtime, "readiness", lambda: dict(worker=True, queue=True, simulator=True, export=True))
    monkeypatch.setenv("VF_AXI_LITE_RELEASE", pins.RELEASE)
    engine = make_engine("sqlite:///" + (tmp_path / "state.db").as_posix())
    Base.metadata.create_all(engine)
    sessions = session_factory(engine)
    binding = runtime.binding(tmp_path)
    with sessions.begin() as db:
        seed_catalog(db)
        plan = profile.preset()
        row = service.create_campaign(db, plan.fixture_id, plan.model_dump(mode="json"), str(uuid4()),
                                      adapter_id=plan.adapter)
        live.draft(db, row)
        service.start(db, row.id)
        live.admit(db, row, launch, root=tmp_path)
        db.flush()
        key = db.scalar(select(Attempt.id))
    assert live.execute_attempt(key, sessions=sessions, runner=pins.synthetic_runner,
                                root=tmp_path) == {"accepted": True}
    with sessions() as db:
        confirmation = repair.preview(db, key, binding)["confirmation"]
    yield sessions, key, confirmation, binding, launch
    engine.dispose()


def test_short_grant_then_equal_key_race_and_running_revocation(original):
    sessions, key, confirmation, binding, launch = original
    request = str(uuid4())
    launch["expires_at"] = int(time.time()) + 2100
    with pytest.raises(repair_jobs.RepairDisabled), sessions.begin() as db:
        repair.admit(db, key, request, confirmation, binding)
    launch["expires_at"] += 900
    start = Barrier(2)

    def authorize():
        with sessions.begin() as db:
            start.wait(timeout=20)
            return repair.admit(db, key, request, confirmation, binding).id

    with ThreadPoolExecutor(2) as pool:
        a, b = [pool.submit(authorize) for _ in range(2)]
        job = a.result()
        assert b.result() == job
    with sessions() as db:
        assert db.scalar(select(func.count(RepairJob.id))) == 1
        assert db.scalar(select(func.count(RepairCase.id))) == 7
        assert db.scalar(select(func.count(Dispatch.attempt_id))) == 2  # parent plus only one child
        child = repair.status(db, job)["cases"][0]["attempt_id"]
    with pytest.raises(service.Conflict), sessions.begin() as db:
        repair.admit(db, key, str(uuid4()), confirmation, binding)

    def cancel(plan, output, **kwargs):
        with sessions.begin() as db:
            repair_jobs.cancel(db, job)
        # A late, uncooperative runner still cannot publish its valid output.
        return pins.synthetic_runner(plan, output, **{**kwargs, "cancel_event": Event()})

    assert live.execute_attempt(child, sessions=sessions, runner=cancel, root=binding.root) == {"accepted": False}
    with sessions() as db:
        status = repair.status(db, job)
        assert status["execution_status"] == "cancelled"
        assert not any(case["result"] for case in status["cases"])
        assert db.get(Attempt, child).result is None
        assert repair.report(db, job, binding.root)["report"]["reason"] == "cancel_requested_no_automatic_retry"


def test_job_deadline_after_reproduction_stops_successor(original, monkeypatch):
    sessions, key, confirmation, binding, _ = original
    with sessions.begin() as db:
        job = repair.admit(db, key, str(uuid4()), confirmation, binding)
        child = repair.status(db, job.id)["cases"][0]["attempt_id"]
    assert live.execute_attempt(child, sessions=sessions, runner=pins.synthetic_runner,
                                root=binding.root) == {"accepted": True}
    deadline = now() + timedelta(seconds=3000)
    monkeypatch.setattr(repair_jobs, "now", lambda: deadline)
    runtime.advance(sessions, root=binding.root)
    with sessions() as db:
        status = repair.status(db, job.id)
        assert status["execution_status"] == "interrupted"
        assert status["reason"] == "control_policy_or_deadline_fenced"
        assert all(case["attempt_id"] is None for case in status["cases"][1:])


def test_one_checked_regression_failure_outweighs_the_witness(original, monkeypatch):
    sessions, key, confirmation, binding, _ = original
    native, observations = pins._native, pins._observed

    def incorrect_read(plan):
        rows = observations(plan)
        rows[9]["r_data"] ^= 1
        return rows

    def regression(plan):
        if plan.cycle_count != 11:
            return native(plan)
        with monkeypatch.context() as patch:
            patch.setattr(pins, "_observed", incorrect_read)
            files = native(plan)
        check = strict_json(files["check.json"])
        failure = dict(check["failure"])
        first = failure.pop("cycle")
        signature = FailureSignature(**failure, first_cycle=first,
                                     signature_hash=pins.evidence.SIGNATURE["signature_hash"])
        result = AttemptResult.model_validate_json(files["result.json"])
        failed = AttemptResult.model_validate({**result.model_dump(), "verdict": check["verdict"],
                                               "failure_signature": signature})
        files["result.json"] = failed.model_dump_json(indent=2).encode()
        return files

    monkeypatch.setattr(pins, "_native", regression)
    with sessions.begin() as db:
        job = repair.admit(db, key, str(uuid4()), confirmation, binding)
    for ordinal in range(7):
        with sessions() as db:
            case = repair.status(db, job.id)["cases"][ordinal]
        assert case["status"] == "queued"
        assert live.execute_attempt(case["attempt_id"], sessions=sessions, runner=pins.synthetic_runner,
                                    root=binding.root) == {"accepted": True}
        runtime.advance(sessions, root=binding.root)
    with sessions() as db:
        saved = repair.report(db, job.id, binding.root)
        report = saved["report"]
        assert report["execution_status"] == "completed" and report["reason"] == "failed_under_checks"
        assert report["cases"][1]["design_verdict"] == "pass_within_scope"
        assert report["cases"][4]["design_verdict"] == "design_mismatch"
        assert report["cases"][6]["design_verdict"] == "pass_within_scope"
    with pytest.raises(service.Conflict), sessions.begin() as db:
        repair.decide(db, job.id, str(uuid4()), {"decision": "accept", "report_hash": saved["sha256"]}, binding.root)
