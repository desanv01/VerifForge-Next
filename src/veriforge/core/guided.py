"""One explicit approval per Guided action. No sender, simulator or queue I/O."""
from __future__ import annotations

from sqlalchemy import select

from veriforge.planner import guided_context as context
from veriforge.rtl.runner import digest, encoded

from . import artifacts, fifo_evidence, fifo_execution as fifo, guided_evidence, guided_store as db, service
from .database import Attempt, identifier


def require(condition, message="The investigation changed. Reload before proceeding."):
    if not condition:
        raise service.Conflict(message)


def _fields(body, *keys):
    if body.keys() != {"revision", *keys} or type(body["revision"]) is not int:
        raise ValueError("Invalid action fields")


def _plan(project, proposal):
    occupancy = context.validate_program(proposal["seed"], proposal["operations"])
    preview = fifo_evidence.preview(dict(
        fixture_id=project, experiment_id="guided-" + proposal["id"], objective_ids=["FIFO_BEHAVIOR"],
        budget=fifo_evidence.BUDGET, operations=proposal["operations"], seed=proposal["seed"],
    ))
    return preview["plan"], dict(plan_sha256=service.digest(preview["plan"]),
                                 stimulus_sha256=preview["stimulus_sha256"], occupancy=occupancy)


def propose(session, inv, source, *, call=None, parent=None):
    proposal = dict(id=identifier(), investigation_id=inv["id"], origin="model" if call else
                    "edited" if parent else "manual", parent_id=parent["id"] if parent else None,
                    call_id=call["id"] if call else parent["call_id"] if parent else None,
                    round=call["round"] if call else 1, seed=source["seed"], operations=source["operations"])
    _, pins = _plan(inv["project_id"], proposal)
    return db.add(session, db.proposals, **proposal, **pins)


def _selected(session, inv, attempt_id):
    matches = [r for r in db.children(session, db.runs, inv["id"])
               if r["attempt_id"] == attempt_id and r["kind"] == "original"]
    if not matches:
        raise service.NotFound(attempt_id)
    run = matches[0]
    proposal = db.get(session, db.proposals, run["proposal_id"], inv["id"])
    return run, proposal


def render(session, inv, round_number, feedback_id, feedback_sha256, *, root=None):
    """Rebuild the disclosure at preview, grant, owner invocation and completion."""
    require(inv["project_id"] == "fifo_reset_bug" and inv["mode"] == db.mode(session))
    if round_number == 1:
        return context.preview(inv["question"])
    saved = db.get(session, db.feedback, feedback_id, inv["id"])
    run, proposal = _selected(session, inv, saved["attempt_id"])
    require(proposal["call_id"], "Only an approved Flash investigation can request feedback.")
    original = db.get(session, db.calls, proposal["call_id"], inv["id"])
    require(original["state"] == "accepted" and original["round"] == 1 and original["invocation"] == 1)
    fresh = guided_evidence.checked(session, run, proposal, root=root, release=inv["release_id"])
    require(saved["sha256"] == feedback_sha256 and
            encoded({k: saved[k] for k in fresh}) == encoded(fresh), "Checked feedback changed.")
    return context.preview(inv["question"], fresh["data"])


def _request(session, inv, body, launch, root, *, save):
    number = body.get("round")
    if type(number) is not int or number not in (1, 2):
        raise ValueError("Invalid round")
    _fields(body, "round", *(["feedback_id", "feedback_sha256"] if number == 2 else []),
            *(["sha256"] if save else []))
    key = inv["id"]
    grants = db.children(session, db.calls, key)
    require(len(grants) == number - 1 and (number == 2 or not db.children(session, db.proposals, key)),
            "This request is already reserved or a plan was saved.")
    link, pin = body.get("feedback_id"), body.get("feedback_sha256")
    preview = render(session, inv, number, link, pin, root=root)
    if not save:
        return preview
    require(body["sha256"] == preview["sha256"], "Review the exact request again.")
    context.validate_body(preview["payload"], preview["sha256"], number, live=inv["mode"] == "live")
    db.expire(session, launch)
    budget = db.status(session)
    busy = session.scalar(select(db.calls.c.id).where(db.calls.c.state.in_(db.PENDING)))
    require(not busy and not budget["held"] and budget["remaining"] == 3 - number,
            "The sender is busy, the budget is reserved or accounting is uncertain.")
    now = db.clock(session)
    require(inv["created_at"] <= now < min(inv["expires_at"], launch["expires_at"]))
    return db.add(session, db.calls, investigation_id=key, generation=launch["generation"], round=number,
                  sha256=preview["sha256"], preview=preview, feedback_id=link, feedback_sha256=pin,
                  created_at=now, expires_at=min(now + 300, inv["expires_at"], int(launch["expires_at"])))


def _execute(session, inv, body, launch, ready, root, *, replay):
    _fields(body, "attempt_id" if replay else "proposal_id", "plan_sha256")
    key = inv["id"]
    kind = "replay" if replay else "original"
    require(not any(row["kind"] == kind for row in db.children(session, db.runs, key)),
            "This execution has already been approved.")
    if replay:
        original, proposal = _selected(session, inv, body["attempt_id"])
        guided_evidence.checked(session, original, proposal, root=root, release=inv["release_id"])
    else:
        proposal = db.get(session, db.proposals, body["proposal_id"], key)
    plan, pins = _plan(inv["project_id"], proposal)
    require(proposal["round"] == 1 and proposal["plan_sha256"] == body["plan_sha256"]
            and all(proposal[k] == value for k, value in pins.items()),
            "Select the exact first-round revision to execute.")
    if proposal["call_id"]:
        call = db.get(session, db.calls, proposal["call_id"], key)
        require(call["round"] == 1 and call["state"] == "accepted")
    ready()
    if replay:
        row = artifacts.replay_campaign(session, body["attempt_id"], identifier(), root=root)
    else:
        row = service.create_campaign(session, inv["project_id"], plan, identifier(), require_new=True)
        fifo.draft(session, row)
        row = service.start(session, row.id)
    require(encoded(row.plan) == encoded(plan))
    fifo.admit(session, row, launch, root=root)
    attempt_id = session.scalars(select(Attempt.id).where(Attempt.campaign_id == row.id)).one()
    run = db.add(session, db.runs, investigation_id=key, proposal_id=proposal["id"], kind=kind,
                 campaign_id=row.id, attempt_id=attempt_id)
    service.emit(session, row, "guided.approved", {**run, "origin": proposal["origin"],
                                                 "plan_sha256": pins["plan_sha256"]})
    return run


def change(session, launch, action, key, body, request_key, *, root=None, ready):
    """Called under the slot fence. Lost acknowledgments resolve to the same investigation."""
    mode = db.mode(session)
    signature = digest(encoded([action, key, body]))
    prior = session.execute(select(db.events).where(db.events.c.request_key == request_key)).mappings().one_or_none()
    if prior:
        require(prior["request_hash"] == signature, "That request key belongs to another action.")
        return prior["investigation_id"]
    if action == "create":
        _fields(body, "project_id", "question")
        if body["revision"] != 0 or body["project_id"] not in fifo.PROJECTS:
            raise ValueError("Invalid investigation")
        context.preview(body["question"])
        now = db.clock(session)
        require(now < int(launch["expires_at"]))
        inv = db.add(session, db.investigations, project_id=body["project_id"], question=body["question"],
                     mode=mode, workspace_id=launch["workspace_id"], generation=launch["generation"],
                     release_id=fifo.release_id(), app_release=db.app_release(),
                     created_at=now, expires_at=min(now + 1800, int(launch["expires_at"])))
        db.record(session, inv["id"], "created", inv["id"], key=request_key, request_hash=signature)
        return inv["id"]
    inv = db.get(session, db.investigations, key)
    require(body.get("revision") == db.revision(session, key) and inv["mode"] == mode)
    require(inv["workspace_id"] == launch["workspace_id"] and inv["release_id"] == fifo.release_id(),
            "Return to the original workspace and compatible release.")
    if action not in ("cancel", "replay"):
        require(inv["app_release"] == db.app_release(), "Open the original Guided application release.")
        require(inv["created_at"] <= db.clock(session) < min(inv["expires_at"], launch["expires_at"]),
                "This investigation is outside its approval window.")
    if action in ("preview", "calls"):
        saved = _request(session, inv, body, launch, root, save=action == "calls")
        if action == "preview":
            return saved
        event = "pending"
    elif action == "cancel":
        _fields(body, "call_id")
        saved = db.get(session, db.calls, body["call_id"], key)
        event = db.revoke(session, saved, expired=db.clock(session) >= saved["expires_at"])
    elif action == "revisions":
        _fields(body, "parent_id", "seed", "operations")
        require(not db.children(session, db.runs, key), "Execution already approved.")
        parent = None
        if body["parent_id"] is not None:
            parent = db.get(session, db.proposals, body["parent_id"], key)
            require(parent["round"] == 1)
        else:
            require(not db.children(session, db.calls, key) and not db.children(session, db.proposals, key))
        saved = propose(session, inv, body, parent=parent)
        event = saved["origin"]
    elif action in ("run", "replay"):
        saved = _execute(session, inv, body, launch, ready, root, replay=action == "replay")
        event = saved["kind"]
    elif action == "feedback":
        _fields(body, "attempt_id")
        require(not db.children(session, db.feedback, key), "Feedback already recorded.")
        run, proposal = _selected(session, inv, body["attempt_id"])
        checked = guided_evidence.checked(session, run, proposal, root=root, release=inv["release_id"])
        saved = db.add(session, db.feedback, investigation_id=key, attempt_id=run["attempt_id"], **checked)
        event = "feedback"
    else:
        raise service.NotFound(action)
    if action not in ("cancel", "replay"):
        require(inv["created_at"] <= db.clock(session) < min(inv["expires_at"], launch["expires_at"]),
                "This investigation is outside its approval window.")
    db.record(session, key, event, saved["id"], key=request_key, request_hash=signature)
    return key


def read(session, key, *, root=None):
    """History is read-only. Recompute the report and its digest from the same checked snapshot."""
    inv = db.get(session, db.investigations, key)
    require(inv["mode"] == db.mode(session))
    calls = db.children(session, db.calls, key)
    if any(call["state"] in db.PENDING for call in calls):
        launch, at = db.fifo_runtime.current(), db.clock(session)
        for call in calls:
            call["state"] = db.current_state(call, inv, launch, at)
    proposals = db.children(session, db.proposals, key)
    runs = db.children(session, db.runs, key)
    feedback = db.children(session, db.feedback, key)
    events = db.children(session, db.events, key)
    revisions = {r["object_id"]: r["revision"] for r in events}
    proposals.sort(key=lambda row: revisions[row["id"]])
    runs.sort(key=lambda row: revisions[row["id"]])
    proofs = []
    for run in runs:
        attempt, campaign = fifo.attempt(session, run["attempt_id"])
        require(campaign.id == run["campaign_id"] and campaign.project_id == inv["project_id"])
        run.update(execution_status=attempt.execution_status, verdict=attempt.verdict, evidence_unavailable=False)
        if attempt.verdict not in fifo.DESIGN:
            continue
        try:
            proposal = db.get(session, db.proposals, run["proposal_id"], key)
            facts = guided_evidence.checked(session, run, proposal, root=root, release=inv["release_id"])
            if feedback and run["kind"] == "original":
                require(encoded(facts) == encoded({k: feedback[0][k] for k in facts}))
            proofs.append(facts)
        except service.Conflict:
            run["evidence_unavailable"] = True
    history = [{k: event[k] for k in ("kind", "object_id", "created_at", "revision")} for event in events]
    result = {**inv, "revision": len(events), "calls": sorted(calls, key=lambda row: row["round"]),
              "proposals": proposals, "runs": runs, "events": history, "feedback": feedback[0] if feedback else None}
    report = None
    if proofs and len(proofs) == len(runs):
        # Keep private request text and raw response entities out of portable evidence.
        public = {k: v for k, v in result.items() if k not in {"question", "calls"}}
        public["calls"] = [{k: v for k, v in call.items() if k not in {"preview", "reason"}}
                           for call in result["calls"]]
        report = encoded({"schema": "guided-report.v1", "investigation": public, "checked": proofs})
    result.update(report_sha256=digest(report) if report else None, report_size=len(report) if report else None)
    return result, report
