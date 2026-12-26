"""Only the paired AXI-Lite profile. All plans and repair cases are server-derived."""
from __future__ import annotations

import os
from uuid import UUID

from fastapi import HTTPException

from veriforge.core import axi_lite_evidence as evidence, axi_lite_execution as live
from veriforge.core import axi_lite_profile as profile, axi_lite_repair as repair
from veriforge.core import artifacts, service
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


def _blocked_state(session, row, view, root):
    """Diagnose failed publication reads without opening any artifact contents."""
    if not live.event(session, row, "axi_lite.published"):
        return "unpublished"
    # A linked replay also requires the selected source's complete inventory.
    # Check only authorized DB identities and fixed filenames. A failed read
    # can never be upgraded to verified by this diagnostic.
    try:
        for key in (view["attempts"][0]["id"], view["source_attempt_id"]):
            if not key:
                continue
            attempt, _ = live.attempt(session, key)
            directory = artifacts.contained(artifacts.storage_root(root), str(UUID(attempt.id)))
            if os.name == "posix":
                fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                try:
                    for name in evidence.OUTPUT_FILES:
                        os.stat(name, dir_fd=fd, follow_symlinks=False)
                finally:
                    os.close(fd)
            else:
                for name in evidence.OUTPUT_FILES:
                    (directory / name).lstat()
    except FileNotFoundError:
        return "missing"
    except (OSError, ValueError, service.NotFound):
        pass
    return "damaged"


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
    state = "unpublished" if row.execution_status in {"interrupted", "infrastructure_error"} else "none"
    comparison = observed = check = None
    repair_ready = False
    reason = "Replay requires a completed, independently checked design."
    if row.verdict in live.DESIGN:
        try:
            study, receipt = live.published(session, view["attempts"][0]["id"], root=root)
        except service.Conflict:
            state = _blocked_state(session, row, view, root)
        else:
            state = "verified"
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
    unavailable = state in {"missing", "damaged", "unpublished"}
    if unavailable:
        reason = {"missing": "Required published evidence is missing.",
                  "damaged": "The saved evidence failed verification.",
                  "unpublished": "No checked evidence was published."}[state]
        view["findings"] = []
        for attempt in view["attempts"]:
            attempt["result"] = None
    return {**preview, **view, "release_id": saved["release_id"] if saved else access.release,
            "job_id": case.job_id if case else None, "ordinal": case.ordinal if case else None,
            "original_attempt_id": job.original_attempt_id if job else None,
            "evidence_state": state, "evidence_unavailable": unavailable,
            "comparison": comparison, "observed": observed, "check": check,
            "repair_ready": repair_ready, "replay_ready": reason is None, "replay_reason": reason}


def router(sessions, access, root):
    return study_routes.router(
        sessions, access, root, profile=profile, evidence=evidence, repair=repair,
        detail_view=_detail, original_name="Ignored byte strobes",
        confirmation_text="Confirm the reviewed seven-case configuration.", key_reader=_uuid_key,
    )
