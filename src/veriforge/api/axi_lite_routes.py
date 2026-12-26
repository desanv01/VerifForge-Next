"""Only the paired AXI-Lite profile. All plans and repair cases are server-derived."""
from __future__ import annotations

from uuid import UUID

from fastapi import HTTPException

from veriforge.core import axi_lite_evidence as evidence, axi_lite_execution as live
from veriforge.core import axi_lite_profile as profile, axi_lite_repair as repair
from veriforge.core import service
from . import study_routes
from .execution_routes import _key


def _uuid_key(request):
    key = _key(request)
    try:
        if str(UUID(key)) == key:
            return key
    except ValueError:
        pass
    raise HTTPException(422, "Use one canonical UUID request key.")


def _detail(session, row, root, access):
    view = service.campaign_view(session, row)
    preview = profile.preview(view["plan"])
    case = live.reserved(session, row)
    job = repair.owned(session, case.job_id) if case else None
    saved = live.event(session, row, "axi_lite.admitted") or live.event(session, row, "axi_lite.draft")
    harness = live.HARNESS
    if saved:
        preview.update({key: saved["inputs"][key] for key in harness})
    if (not saved and not case or saved and saved["inputs"]["identity"] != view["identity"]
            or len(view["attempts"]) > 1):
        raise service.Conflict("No matching AXI-Lite study receipt.")
    unavailable = False
    comparison = observed = check = None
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
            observed = study.outcome["trace"]["observations"]
            check = study.outcome["check"]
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
            "evidence_unavailable": unavailable, "comparison": comparison, "observed": observed, "check": check,
            "repair_ready": repair_ready, "replay_ready": reason is None, "replay_reason": reason}


def router(sessions, access, root):
    return study_routes.router(
        sessions, access, root, profile=profile, evidence=evidence, repair=repair,
        detail_view=_detail, original_name="Ignored byte strobes",
        confirmation_text="Confirm the reviewed seven-case configuration.", key_reader=_uuid_key,
    )
