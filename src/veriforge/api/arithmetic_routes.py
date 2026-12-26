"""Only the paired arithmetic profile. All plans and repair cases are server-derived."""
from __future__ import annotations

from veriforge.core import arithmetic_evidence as evidence, arithmetic_execution as live
from veriforge.core import arithmetic_profile as profile, arithmetic_repair as repair
from veriforge.core import service
from . import study_routes


def _detail(session, row, root, access):
    view = service.campaign_view(session, row)
    preview = profile.preview(view["plan"])
    case = live.reserved(session, row)
    job = repair.owned(session, case.job_id) if case else None
    saved = live.event(session, row, "arithmetic.admitted") or live.event(session, row, "arithmetic.draft")
    harness = ("driver_hash", "runner_hash", "job_hash")
    if saved:
        preview.update({key: saved["inputs"][key] for key in harness})
    if (not saved and not case or saved and saved["inputs"]["identity"] != view["identity"]
            or len(view["attempts"]) > 1):
        raise service.Conflict("No matching arithmetic study receipt.")
    unavailable = False
    comparison = observed = None
    repair_ready = False
    reason = "Replay requires a completed, independently checked design."
    if row.verdict in live.DESIGN:
        try:
            study, receipt = live.published(session, view["attempts"][0]["id"], root=root)
        except service.Conflict:
            unavailable = True
            reason = "The saved verdict remains in history. Evidence is missing or changed."
        else:
            preview.update({key: study.facts["environment"][key] for key in harness})
            observed = study.outcome["trace"]["observed"]
            comparison = receipt["comparison"]
            if study.compatible(access.release):
                caps, message = access.capabilities()
                reason = None if caps["simulation"] == "ready" else message
                if not case and not view["source_attempt_id"] and reason is None:
                    try:
                        evidence.require_original(study)
                        repair_ready = True
                    except ValueError:
                        pass
            else:
                reason = "Installed simulator changed. Review the previous release or create a new run."
    return {**preview, **view, "release_id": saved["release_id"] if saved else access.release,
            "job_id": case.job_id if case else None, "ordinal": case.ordinal if case else None,
            "original_attempt_id": job.original_attempt_id if job else None,
            "evidence_unavailable": unavailable, "comparison": comparison, "observed": observed,
            "repair_ready": repair_ready, "replay_ready": reason is None, "replay_reason": reason}


def router(sessions, access, root):
    return study_routes.router(
        sessions, access, root, profile=profile, evidence=evidence, repair=repair,
        detail_view=_detail, original_name="Truncated product",
        confirmation_text="Confirm the reviewed six-case configuration.",
    )
