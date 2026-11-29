"""Synthetic original capture association tests. No native tool is involved."""
from dataclasses import replace
from hashlib import sha256
import json

import pytest

from veriforge.contracts.engineering import EvidenceReference
from veriforge.vivado import completed_original as v
from veriforge.vivado.investigation import VivadoProjectIdentity
from veriforge.vivado.readiness import SourceIdentity


def digest(raw):
    return sha256(raw).hexdigest()


def reference(name, sha, attempt=None):
    return EvidenceReference(artifact_id=name, revision_id="rev", attempt_id=attempt, sha256=sha)


def artifact(name, raw, attempt=None):
    return v.CaptureArtifact(name=name, reference=reference(name, digest(raw), attempt), bytes=len(raw))


def synthetic(monkeypatch, *, profile="synthesis", change=None):
    plan, recipe, provenance = b"synthetic plan", b"synthetic recipe", b"synthetic independent review"
    launcher = digest(b"synthetic launcher")
    controller = digest(b"synthetic controller")
    monkeypatch.setitem(v.PROFILES, profile, ("synthetic", controller, digest(recipe), 300))
    sources = tuple(artifact(name, name.encode()) for name in sorted(v.EXERCISE3_HASHES))
    source_hashes = {s.name: s.reference.sha256 for s in sources}
    monkeypatch.setattr(v, "EXERCISE3_HASHES", source_hashes)
    stage = "Synthesized" if profile == "synthesis" else "Routed"
    reports = {}
    for name in v.SYNTH_REPORTS if profile == "synthesis" else v.REPORTS:
        command = name if name == "check_timing" else "report_" + name
        report_stage = "Routed" if change == "cross_stage" and name == "cdc" else stage
        build = "2" if change == "mixed_tool" and name == "cdc" else "1"
        body = {"clocks": "sys_clk_pin 10.000 {0 5}\n",
                "check_timing": "checking no_input_delay (12)\nchecking no_output_delay (6)\n",
                "methodology": "| TIMING-18 | Warning | Missing I/O | 20 |\n"}.get(name, "")
        reports[name + ".rpt"] = (
            f"| Tool Version : Vivado v.2026.1 Build {build}\n| Design : {v.TOP}\n"
            f"| Device : {v.PART}\n| Design State : {report_stage}\n| Command : {command}\n{body}"
        ).encode()
    if change == "incomplete":
        reports.pop("utilization.rpt")
    report_items = tuple(artifact(name, raw, "attempt") for name, raw in sorted(reports.items()))
    raw_receipt = {
        "success": True, "receipt_persisted": True, "exit_code": 0, "limit_reason": None,
        "plan_sha256": digest(plan), "script_sha256": digest(recipe),
        "cleanup": {"active_owned_processes_after_cleanup": 0, "job_handle_closed": True,
                    "reader_settled": True, "pipe_closed": True, "errors": []},
        "artifacts": {item.name: {"bytes": item.bytes, "sha256": item.reference.sha256}
                      for item in sources + report_items},
    }
    if change == "receipt_cleanup":
        raw_receipt["cleanup"]["reader_settled"] = False
    if change == "receipt_manifest":
        raw_receipt["artifacts"].pop("cdc.rpt")
    receipt = json.dumps(raw_receipt).encode()
    if change == "duplicate_receipt":
        receipt = b'{"success":false,' + receipt[1:]

    association = v.OriginalAssociation(
        project_id="project", version_id="version", content_sha256="a"*64,
        revision_id="rev", revision_sha256="b"*64, attempt_id="attempt",
        configuration=reference("configuration", "c"*64), requirements=reference("requirements", "d"*64),
        recipe=reference("recipe", digest(recipe)), receipt=artifact("receipt", receipt, "attempt"),
        sources=sources, reports=report_items,
    )
    record = v.CompletionReview(
        schema_version="vivado.completed-original-review.v1", scope="recorded_native_characterization",
        association=association, profile=profile, part=v.PART, top=v.TOP, clock_period_ps=10000,
        plan_sha256=digest(plan), controller_sha256=controller, launcher_sha256=launcher,
        tool_sha256=digest(b"synthetic Vivado binary"), tool_version="2026.1+build.1",
        provenance_sha256=digest(provenance), receipt_persisted=True, exit_code=0, limit_reason=None,
        settlement=v.Settlement(active_owned_processes=0, job_handle_closed=True,
                                reader_settled=True, pipe_closed=True, errors=()),
    )
    raw = v._canonical(record)
    if change == "duplicate_review":
        raw = b'{"exit_code":1,' + raw[1:]
    capture = v.ReviewedCompletedOriginal(raw, digest(raw), digest(provenance), plan)
    project = VivadoProjectIdentity(
        v.PART, v.TOP, 10, tuple(SourceIdentity(s.name, s.reference.sha256, s.bytes) for s in sources), digest(recipe))
    return capture, association, project, dict(
        profile=profile, launcher_sha256=launcher, provenance=provenance,
        receipt=receipt, recipe=recipe, reports=reports,
    )


@pytest.mark.parametrize("profile", ("synthesis", "routed"))
def test_exact_completed_original_remains_historical_characterization(monkeypatch, profile):
    capture, association, project, inputs = synthetic(monkeypatch, profile=profile)
    result = v.verify_completed_original(capture, association, project, **inputs)
    assert result.execution.status == "completed" and result.execution.exit_code == 0
    assert result.complete_report_set and result.design_phase == profile
    assert result.new_execution is False and result.functional_status == "not_established"
    assert result.design_verdict == "not_evaluated"
    assert (result.missing_input_delays, result.missing_output_delays, result.methodology_missing_io) == (12, 6, 20)


@pytest.mark.parametrize("change", (
    "cross_stage", "mixed_tool", "incomplete", "receipt_cleanup", "receipt_manifest",
    "duplicate_receipt", "duplicate_review",
))
def test_pins_do_not_override_inconsistent_capture(monkeypatch, change):
    profile = "routed" if change == "incomplete" else "synthesis"
    capture, association, project, inputs = synthetic(monkeypatch, profile=profile, change=change)
    with pytest.raises(ValueError):
        v.verify_completed_original(capture, association, project, **inputs)


@pytest.mark.parametrize("key", ("version_id", "project_id", "revision_id", "attempt_id", "content_sha256"))
def test_review_cannot_move_to_another_v3_original(monkeypatch, key):
    capture, association, project, inputs = synthetic(monkeypatch)
    other = "f"*64 if key == "content_sha256" else "other"
    with pytest.raises(ValueError):
        v.verify_completed_original(capture, association.model_copy(update={key: other}), project, **inputs)


@pytest.mark.parametrize("key", ("provenance", "receipt", "recipe", "launcher_sha256", "plan", "record_sha256"))
def test_missing_or_changed_support_refuses(monkeypatch, key):
    capture, association, project, inputs = synthetic(monkeypatch)
    if key in ("plan", "record_sha256"):
        capture = replace(capture, **{key: b"" if key == "plan" else "0"*64})
    else:
        inputs[key] = None if key == "launcher_sha256" else b""
    with pytest.raises(ValueError):
        v.verify_completed_original(capture, association, project, **inputs)
