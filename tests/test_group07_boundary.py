"""AXI-Lite boundary cases with hand-derived edges and in-process SQLite. No simulator."""
from datetime import datetime

import pytest
from sqlalchemy import select

from tests.api.conftest import db
from tests.api.test_axi_lite_workbench import job, workspace
from tests.axi_lite import test_studies as synthetic
from veriforge.axi_lite import AxiLiteExperiment, check
from veriforge.core import axi_lite_execution as execution, axi_lite_profile as profile
from veriforge.core import axi_lite_runtime as runtime, repair_jobs, service
from veriforge.core.database import Attempt, ReplayLink, RunEvent


def _trace(count, changes):
    return [dict(cycle=i, **{
        "aw_ready": False, "w_ready": False, "ar_ready": False,
        "b_valid": False, "r_valid": False, **changes.get(i, {}),
    }) for i in range(count)]


def test_directed_order_fault_hits_manager_hold_before_response_deadline():
    """The 149-row input cannot replace the legal, short ordering counterexample."""
    directed = profile.seven_plans()[-1]
    trace = _trace(149, {2: {"aw_ready": True}, 4: {"w_ready": True}})
    assert directed.cycles[6].w_valid and not directed.cycles[7].w_valid
    result = check(directed, trace)
    assert result.verdict == "harness_error" and result.failure is None
    assert result.checked_cycles == 8 and "stalled w" in result.uncertainties[0]

    short = profile.seven_plans()[4]
    result = check(short, _trace(11, {2: {"aw_ready": True}, 3: {"w_ready": True}}))
    assert result.verdict == "property_failure" and result.checked_cycles == 8
    assert (result.failure.cycle, result.failure.failure_class) == (7, "axil.response_bound")


@pytest.mark.parametrize("fixture", ["axil_strobe_bug", "axil_registers_correct"])
def test_split_write_collision_snapshots_old_word_and_preserves_unselected_lanes(fixture):
    # Data arrives first. AR and AW then transfer together. The outstanding
    # read stalls past B's transfer and must retain the pre-write value.
    plan = AxiLiteExperiment(experiment_id="split-collision", fixture_id=fixture, cycles=(
        {"reset_n": False}, {},
        {"aw_valid": True, "aw_addr": 4, "w_valid": True, "w_data": 0x01234567}, {},
        {"w_valid": True, "w_data": 0xFEDCBA98, "w_strb": 0b1010},
        {"aw_valid": True, "aw_addr": 4, "ar_valid": True, "ar_addr": 4},
        {"r_ready": False}, {"r_ready": False}, {},
        {"ar_valid": True, "ar_addr": 4}, {},
    ))
    old_read = {"r_valid": True, "r_data": 0x01234567}
    trace = _trace(11, {
        2: {"aw_ready": True, "w_ready": True}, 3: {"b_valid": True},
        4: {"w_ready": True}, 5: {"aw_ready": True, "ar_ready": True},
        6: {**old_read, "b_valid": True}, 7: old_read, 8: old_read,
        9: {"ar_ready": True}, 10: {"r_valid": True, "r_data": 0xFE23BA67},
    })
    outcome = check(plan, trace)
    assert outcome.verdict == "pass_within_scope" and outcome.registers == (0, 0xFE23BA67, 0, 0)
    trace[10]["r_data"] = 0xFEDCBA98
    fault = check(plan, trace)
    assert fault.verdict == "design_mismatch" and fault.failure.cycle == 10
    assert fault.failure.expected == str((0, 0xFE23BA67))
    trace[7]["r_data"] = 0xFE23BA67
    fault = check(plan, trace)
    assert fault.verdict == "property_failure" and fault.failure.cycle == 7
    assert fault.failure.failure_class == "axil.stalled_response"


@pytest.mark.parametrize("offset", [0, 4, 8, 12])
def test_invalid_write_diagnostic_detects_corruption_before_reset(offset):
    cycles = [{"reset_n": False}, {}]
    samples = {}
    for address in (0, 1, 16, 255):
        edge = len(cycles)
        cycles.extend(({"aw_valid": True, "aw_addr": address, "w_valid": True,
                        "w_data": 0xFFFFFFFF if address else 0x12345678}, {}))
        samples[edge] = {"aw_ready": True, "w_ready": True}
        samples[edge + 1] = {"b_valid": True, "b_resp": 2 if address else 0}
    for address in (0, 4, 8, 12):
        edge = len(cycles)
        cycles.extend(({"ar_valid": True, "ar_addr": address}, {}))
        samples[edge] = {"ar_ready": True}
        samples[edge + 1] = {"r_valid": True, "r_data": 0 if address else 0x12345678}
    plan = AxiLiteExperiment(experiment_id="invalid-write-probe", cycles=(*cycles, {}))
    trace = _trace(19, samples)
    assert check(plan, trace).verdict == "pass_within_scope"
    readback = 11 + offset // 2
    trace[readback]["r_data"] = 0xFFFFFFFF
    outcome = check(plan, trace)
    assert outcome.verdict == "design_mismatch" and outcome.failure.cycle == readback
    assert outcome.failure.failure_class == "axil.read_value"
    assert outcome.registers == (0x12345678, 0, 0, 0)


def _deliver(db, root, key):
    return execution.execute_attempt(key, sessions=db[1], root=root, runner=synthetic.synthetic_runner)


def test_matching_failure_with_different_unchecked_tail_blocks_repair(job, workspace, db, tmp_path, monkeypatch):
    # Keep a valid mismatch signature and all scored pins unchanged. Generate
    # a consistent new VCD, artifact inventory and result for the changed tail.
    original = synthetic._observed

    def altered(plan):
        rows = original(plan)
        assert len(rows) == 9 and not rows[8]["r_valid"]
        rows[8]["r_data"] ^= 1
        return rows

    monkeypatch.setattr(synthetic, "_observed", altered)
    key = job["cases"][0]["attempt_id"]
    assert _deliver(db, tmp_path, key) == {"accepted": True}
    runtime.advance(db[1], root=tmp_path)
    client = workspace[0]
    source, repeat = [client.get(f"/api/attempts/{k}").json() for k in (job["original_attempt_id"], key)]
    assert source["check"] == repeat["check"] and source["check"]["checked_cycles"] == 8
    assert source["observed"][:8] == repeat["observed"][:8]
    assert source["observed"][8] != repeat["observed"][8]
    report = client.get(f"/api/repairs/{job['job_id']}/report").json()["report"]
    assert report["execution_status"] == "incomplete" and report["reason"] == "original_not_reproduced"
    assert all(row["attempt_id"] is None for row in report["cases"][1:])
    assert "family_candidate_report" not in report


def test_reproduction_cannot_replace_linked_replay_source(job, workspace, db, tmp_path):
    client = workspace[0]
    source, repeat = job["original_attempt_id"], job["cases"][0]["attempt_id"]
    assert _deliver(db, tmp_path, repeat) == {"accepted": True}
    child = client.post(f"/api/attempts/{source}/replay").json()
    key = child["attempts"][0]["id"]
    assert _deliver(db, tmp_path, key) == {"accepted": True}
    assert client.get(f"/api/attempts/{source}/compare/{key}").json()["reproduced"]
    path = f"/api/attempts/{repeat}/compare/{key}"
    other = client.get(path).json()
    assert other["same_trace"] and other["same_signature"] and other["same_vcd_samples"]
    assert not other["exact_replay"] and not other["reproduced"]
    with db[1].begin() as session:
        session.get(ReplayLink, child["id"]).source_attempt_id = repeat
    assert client.get(path).status_code == 409
    assert client.get(f"/api/attempts/{key}/samples.csv").status_code == 409


def test_expiry_in_publication_transaction_rolls_back_verified_child(job, workspace, db, tmp_path, monkeypatch):
    case = job["cases"][0]
    deadline = datetime.fromisoformat(job["deadline_at"])
    emit = service.emit
    published = []

    def expire(session, campaign, kind, payload=None):
        emit(session, campaign, kind, payload)
        if kind == "axi_lite.published":
            published.append(payload["attempt_id"])
            monkeypatch.setattr(repair_jobs, "now", lambda: deadline)

    monkeypatch.setattr(service, "emit", expire)
    assert _deliver(db, tmp_path, case["attempt_id"]) == {"accepted": False}
    assert published == [case["attempt_id"]]
    runtime.advance(db[1], root=tmp_path)
    with db[1]() as session:
        attempt = session.get(Attempt, case["attempt_id"])
        assert attempt.result is None and attempt.verdict is None and attempt.lease != case["execution_lease"]
        assert not session.scalar(select(RunEvent.id).where(
            RunEvent.campaign_id == case["campaign_id"], RunEvent.kind == "axi_lite.published"))
    report = workspace[0].get(f"/api/repairs/{job['job_id']}/report").json()["report"]
    assert report["execution_status"] == "interrupted"
    assert all(row["attempt_id"] is None for row in report["cases"][1:])
