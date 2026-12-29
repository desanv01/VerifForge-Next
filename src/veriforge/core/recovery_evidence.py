"""Reopen the publication, lineage and selected ZIP before sealing or serving a report."""
from __future__ import annotations

from sqlalchemy import func, select

from veriforge.rtl.runner import digest, encoded
from . import artifacts, fifo_evidence as evidence, fifo_execution as fifo, recovery_store as store, service
from .database import (
    Attempt, AttemptExperiment, Campaign, Dispatch, EvidenceExport, ExperimentRecord, Finding, ReplayLink, RunEvent,
)
from .recovery_store import epoch, event, require


def projection(session, key):
    if key:
        a, row = fifo.attempt(session, key)
        return dict(id=a.id, campaign_id=row.id, execution_status=a.execution_status, verdict=a.verdict,
                    heartbeat_at=epoch(a.heartbeat_at), lease_sha256=store.lease_hash(a),
                    finished_at=epoch(a.finished_at), publication=bool(fifo.event(session, row, "fifo.published")))


def _payload(session, case, action):
    item = event(session, case, action)
    return item.payload if item else None


def quarantine(session, case):
    receipt = _payload(session, case, "quarantine")
    if receipt:
        store._inventory(receipt["files"])
        require(receipt["files"] == _payload(session, case, "checkpoint")["files"])
        return {"files": receipt["files"], "receipt_sha256": receipt["receipt_sha256"]}


def exported(session, case):
    if case.export_id:
        row = fifo.export(session, case.export_id)
        require(row.attempt_id == case.replacement_id)
        return artifacts.export_view(row)


def bundle(session, case, root):
    row = fifo.export(session, case.export_id)
    raw = artifacts.export_download(session, row.id, root=root)
    verified = evidence.verify_zip(raw, selected=row)
    require(verified["status"] == "matches_selected_export"
            and verified["manifest"]["lineage"]["workspace_id"] == case.workspace_id
            and row.attempt_id == case.replacement_id, "Registered ZIP verification failed.")
    return raw


def publication(session, case, root):
    target = case.original_id if case.mode == "control" else case.replacement_id
    require(target is not None)
    study, receipt = fifo.published(session, target, root=root, release=fifo.release_id())
    result = study.result
    require(study.experiment == evidence.preset(store.FIXTURE) and result.verdict == "design_mismatch"
            and study.lineage["parent_attempt_id"] is None and len(result.trace) == 18
            and result.failure_signature and result.failure_signature.first_cycle == 14
            and result.failure_signature.failure_class == "fifo.empty" and receipt["comparison"] is None)
    admission = fifo.event(session, study.campaign, "fifo.admitted")
    decision = _payload(session, case, "submit" if case.mode == "control" else "replacement")
    require(admission and decision and admission["attempt_id"] == decision["attempt_id"] == target
            and admission["generation"] == case.generation and admission["workspace_id"] == case.workspace_id
            and admission["inputs"] == receipt["inputs"] == decision["inputs"]
            and admission["release_id"] == decision["release_id"] == fifo.release_id()
            and admission["experiment_record_id"] == study.lineage["experiment_record_id"])
    return study


def _normalized(session, case, study):
    result = study.result
    return {
        "workspace_id": case.workspace_id, "attempt_id": study.lineage["attempt_id"],
        "case_id": case.id, "app_head": _payload(session, case, "submit")["app_head"],
        "hashes": {
            "stimulus": study.facts["stimulus_sha256"], "source": result.identity.source_hash,
            "checker": result.identity.checker_hash, "contract": result.identity.contract_hash,
            "environment": result.identity.environment_hash, "plan": result.identity.experiment_hash,
            "trace": service.digest(study.outcome["trace"]),
            "signature": service.digest(study.outcome["failure_signature"]),
            "tools": service.digest(study.outcome["tool_versions"]),
            "release": service.digest(study.facts["environment"]["release"]),
        },
    }


def _comparison(reference, target):
    require(isinstance(reference, dict) and set(reference) == {*target, "report_sha256"}
            and store.HASH.fullmatch(reference["report_sha256"])
            and store.HEX32.fullmatch(reference["workspace_id"])
            and fifo._valid_id(reference["case_id"]) and fifo._valid_id(reference["attempt_id"])
            and all(reference[k] != target[k] for k in ("workspace_id", "case_id", "attempt_id"))
            and reference["app_head"] == target["app_head"] and reference["hashes"] == target["hashes"],
            "The replacement does not match the registered control.")
    return {"verified": True, **{"same_" + k: True for k in target["hashes"]}}


def _census(session, case, study):
    count = 1 if case.mode == "control" else 2
    expected = {Attempt: count, Campaign: count, Dispatch: count, AttemptExperiment: count,
                ExperimentRecord: count, EvidenceExport: count - 1, Finding: 1, ReplayLink: 0}
    for table, n in expected.items():
        require(session.scalar(select(func.count()).select_from(table)) == n)
    selected = study.lineage["attempt_id"]
    finding = session.scalars(select(Finding)).one()
    require(finding.attempt_id == selected and finding.campaign_id == study.campaign.id
            and finding.data["result"] == study.result.model_dump(mode="json")
            and case.delivery and case.delivery["acknowledged"] and case.delivery["ident"] == selected
            and session.get(Dispatch, selected).sent_at is not None)
    if case.mode == "drill":
        a, row = fifo.attempt(session, case.original_id)
        checkpoint = _payload(session, case, "checkpoint")
        require(a.id == case.recovery_of and a.id != selected and a.result is None
                and a.execution_status == row.execution_status == "interrupted"
                and a.verdict is None and row.verdict is None and a.finished_at
                and checkpoint["lease_sha256"] != store.lease_hash(a)
                and checkpoint["verified_sha256"] == service.digest(study.facts)
                and checkpoint["runner_attempt_id"] != study.result.attempt_id
                and fifo.event(session, row, "attempt.interrupted")
                and not fifo.event(session, row, "fifo.published")
                and fifo.event(session, row, "fifo.admitted")["inputs"] == _payload(session, case, "replacement")["inputs"]
                and case.export_delivery and case.export_delivery["acknowledged"]
                and case.export_delivery["ident"] == case.export_id
                and _payload(session, case, "reconcile")["guards"] == {"claim": True, "heartbeat": True, "finalize": True})
        original_files = {r["path"]: r["sha256"] for r in quarantine(session, case)["files"]}
        for name in ("checker.py", "contract.json", "fifo.sv", "experiment.json", "stimulus.json", "observed.json"):
            require(original_files[name] == digest(study.files[name]))


def _report(session, case, data, root):
    study = publication(session, case, root)
    _census(session, case, study)
    normalized = _normalized(session, case, study)
    comparison = None
    history = [e for e in store.journal(session, case) if e.action != "seal"]
    expected = ["submit", "reserve_attempt", "ack_attempt"]
    if case.mode == "drill":
        expected = ["submit", "arm", "reserve_attempt", "ack_attempt", "checkpoint", "intent", "interrupt",
                    "reconcile", "quarantine", "authorize", "replacement", "reserve_attempt", "ack_attempt",
                    "export", "reserve_export", "ack_export"]
        comparison = _comparison(data["control"], normalized)
        bundle(session, case, root)
    require([e.action for e in history] == expected and len(history) == data["version"]
            and [e.version for e in history] == list(range(1, len(history) + 1)))
    return {
        "schema": "recovery-report.v1", "case_id": case.id, "mode": case.mode,
        "workspace_id": case.workspace_id, "generation": case.generation, "version": data["version"] + 1,
        "outcome": "verified" if comparison else "control_matched",
        "original": projection(session, case.original_id), "replacement": projection(session, case.replacement_id),
        "recovery_of": case.recovery_of, "control": data.get("control"), "comparison": comparison,
        "checked": normalized, "lineage": study.lineage, "inputs": _payload(session, case, "submit")["inputs"],
        "environment": study.facts["environment"], "trace": study.outcome["trace"],
        "failure_signature": study.outcome["failure_signature"], "quarantine": quarantine(session, case),
        "export": exported(session, case), "seal_receipt_sha256": data["receipt_sha256"],
        "events": [dict(action=e.action, version=e.version, actor=e.actor, generation=e.generation,
                        created_at=epoch(e.created_at), receipt_sha256=e.payload.get("receipt_sha256"),
                        payload_sha256=service.digest(e.payload), request_sha256=e.request_sha256) for e in history],
        "campaign_events": [dict(campaign_id=e.campaign_id, sequence=e.sequence, kind=e.kind,
                                 created_at=epoch(e.created_at), payload_sha256=service.digest(e.payload))
                            for e in session.scalars(select(RunEvent).order_by(RunEvent.campaign_id, RunEvent.sequence))],
    }


def seal(session, case, data, root):
    report = _report(session, case, data, root)
    return {"report_sha256": digest(encoded(report))}


def verified_report(session, case, root):
    require(case.state == "sealed", "This case has no sealed recovery report.")
    seal = event(session, case, "seal")
    require(seal and seal.actor == "host" and seal.version == case.version)
    report = _report(session, case, seal.payload, root)
    require(report["version"] == case.version and digest(encoded(report)) == seal.payload["report_sha256"],
            "The sealed report no longer matches the selected records.")
    return report


def inspect_case(session, case, root):
    original = projection(session, case.original_id)
    replacement = projection(session, case.replacement_id)
    reference = report_hash = None
    if case.state == "sealed":
        report = verified_report(session, case, root)
        report_hash = digest(encoded(report))
        reference = {**report["checked"], "report_sha256": report_hash}
    elif ((original if case.mode == "control" else replacement) or {}).get("publication"):
        reference = _normalized(session, case, publication(session, case, root))
    fenced = _payload(session, case, "reconcile")
    return {
        **{name: getattr(case, name) for name in (
            "id", "workspace_id", "mode", "version", "state", "generation", "original_id", "replacement_id",
            "recovery_of", "export_id", "delivery", "export_delivery", "expires_at", "receipt_sha256")},
        "checkpoint": _payload(session, case, "checkpoint"), "original": original, "replacement": replacement,
        "quarantine": quarantine(session, case), "epoch_now": store.epoch_now(session), "control": reference,
        "export": exported(session, case), "report_sha256": report_hash, "guards": fenced["guards"] if fenced else None,
    }
