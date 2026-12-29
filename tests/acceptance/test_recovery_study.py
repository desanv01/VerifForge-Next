"""Synthetic end-to-end contract only. No installed drill, signal, broker, browser or HDL."""
from contextlib import contextmanager
from copy import copy
from hashlib import sha256
from io import BytesIO
import json
from shutil import copytree
import sqlite3
from unittest.mock import patch
from uuid import uuid4
from zipfile import ZipFile

import pytest
from sqlalchemy import func, select

from tests.api.conftest import db
from tests.api.test_recovery_workbench import observe, paired, refresh_health
from tests.core.test_recovery_store import Study
from veriforge.core import database as sql, fifo_evidence, fifo_execution, recovery_store as store, recovery_worker, service


@contextmanager
def separate_database(source, path):
    assert source.dialect.name == "sqlite"
    with sqlite3.connect(path) as destination, source.connect() as original:
        original.connection.driver_connection.backup(destination)
    destination.close()
    engine = sql.make_engine("sqlite:///" + path.as_posix())
    try:
        yield engine, sql.session_factory(engine)
    finally:
        engine.dispose()


def control_reference(db, tmp_path, monkeypatch):
    with separate_database(db[0], tmp_path / "control.db") as separate:
        control = Study(separate, tmp_path / "control", monkeypatch, mode="control")
        with paired(control) as desk:
            desk.decide("submit", 0)
            assert desk.view()["state"] == "control"
            execution = control.delivery()
            assert execution.receipt["role"] == "C"
            assert control.run(execution) == {"accepted": True}
            desk.decide("export", 3, status=409)
            sealed = control.decision("seal")
            assert desk.view()["outcome"] == "control_matched"
            report = desk.client.get(desk.path + "/report")
            assert report.status_code == 200 and report.json()["comparison"] is None
            assert sha256(report.content).hexdigest() == sealed["control"]["report_sha256"]
            return sealed["control"]


def unpublished(desk, key):
    path = "/api/attempts/" + key
    for suffix in ("/artifacts", "/artifacts/observed/download", "/samples.csv"):
        assert desk.client.get(path + suffix).status_code == 404
    for suffix in ("/replay", "/exports"):
        assert desk.client.post(path + suffix).status_code == 404


def reconcile(study):
    with paired(study) as desk:
        desk.decide("submit", 0)
        execution = study.checkpoint()
        key = execution.receipt["ident"]
        assert execution.receipt["role"] == "A"
        active = desk.view()
        assert active["unpublished_count"] == 14 and active["outcome"] == "inconclusive"
        assert active["original"]["execution_status"] == "running"
        assert active["original"]["events"][-1]["kind"] == "attempt.checking"
        assert not active["original"]["publication"]
        unpublished(desk, key)
        study.decision("intent")
        study.decision("interrupt")
        lost = desk.view()
        assert lost["state"] == "interrupted" and lost["actions"] == []
        assert lost["original"] == active["original"]
        study.age(301)
        fenced = study.decision("reconcile")
        assert fenced["state"] == "fenced"
        # A temporary directory stands in for the separately tested host custody step.
        private = study.root.parent / "private"
        (study.root / key).rename(private)
        inventory = [{"path": f.name, "size": f.stat().st_size, "sha256": sha256(f.read_bytes()).hexdigest()}
                     for f in sorted(private.iterdir(), key=lambda f: f.name)]
        assert len(inventory) == 14 and inventory == fenced["checkpoint"]["files"]
        study.decision("quarantine", files=inventory)
        state = desk.view()
        assert state["unpublished_count"] == 0 and state["quarantine"]["files"] == inventory
        assert desk.client.get(desk.path + "/quarantine").json() == state["quarantine"]
        assert state["original"]["execution_status"] == "interrupted"
        assert state["original"]["verdict"] is None and state["original"]["attempts"][0]["result"] is None
        assert state["original"]["events"][:-1] == active["original"]["events"]
        desk.decide("replacement", state["version"], status=409)
        with pytest.raises(service.Conflict):
            study.decision("authorize")  # The old generation must stay spent.
        generation = uuid4().hex
        authorized = study.decision("authorize", generation=generation)
        desk.decide("replacement", authorized["version"], status=409)
        assert desk.view()["actions"] == []
    study.reopen(generation=generation)
    return state["original"], execution


def registered_zip(desk, view):
    job = view["export"]
    path = "/api/exports/" + job["id"]
    response = desk.client.get(path + "/download")
    assert response.status_code == 200
    raw = response.content
    assert len(raw) == job["size_bytes"] and sha256(raw).hexdigest() == job["sha256"]
    with ZipFile(BytesIO(raw)) as archive:
        names = archive.namelist()
        assert len(names) == 8 and set(names) == {
            "manifest.json", "experiment.json", "REPORT.txt", "artifacts/observed.json",
            "artifacts/stimulus.json", "artifacts/checker.py", "artifacts/contract.json", "artifacts/fifo.sv"}
        assert archive.testzip() is None
        manifest = json.loads(archive.read("manifest.json"))
        assert set(manifest["members"]) == set(names) - {"manifest.json"}
        for name, metadata in manifest["members"].items():
            member = archive.read(name)
            assert metadata == {"sha256": sha256(member).hexdigest(), "size_bytes": len(member)}
    assert manifest["lineage"]["attempt_id"] == view["replacement"]["attempts"][0]["id"]
    assert manifest["lineage"]["parent_attempt_id"] is None
    assert manifest["lineage"]["export_id"] == job["id"]
    assert manifest["lineage"]["workspace_id"] == desk.study.workspace

    def verify(data):
        checked = desk.client.post(path + "/verify", headers={"Content-Type": "application/zip"}, content=data)
        assert checked.status_code == 200
        return checked.json()["status"]

    assert verify(raw) == "matches_selected_export"
    assert verify(raw[:-1]) == "corrupt_or_unsupported"
    regular = (0o100444 << 16).to_bytes(4, "little")
    link = (0o120777 << 16).to_bytes(4, "little")
    for invalid in (raw + b"x", raw.replace(b"manifest.json", b"../other.json"),
                    raw.replace(b"artifacts/observed.json", b"artifacts/stimulus.json"),
                    raw.replace(b"fifo.empty", b"fifo.other", 1), raw.replace(regular, link, 1),
                    b"X" * (10 * 2**20 + 1)):
        assert invalid != raw and fifo_evidence.verify_zip(invalid)["status"] == "corrupt_or_unsupported"
    return raw


def check_census(study, original, replacement):
    with study.sessions() as session:
        for table, count in ((sql.Campaign, 2), (sql.ExperimentRecord, 2), (sql.AttemptExperiment, 2),
                             (sql.Attempt, 2), (sql.Dispatch, 2), (sql.ReplayLink, 0),
                             (sql.Finding, 1), (sql.EvidenceExport, 1)):
            assert session.scalar(select(func.count()).select_from(table)) == count
        assert session.scalars(select(sql.Finding.attempt_id)).one() == replacement
        assert session.scalars(select(sql.EvidenceExport.attempt_id)).one() == replacement
        assert session.get(sql.Attempt, original).result is None
        for kind, key in (("fifo.published", replacement), ("attempt.interrupted", original)):
            assert session.scalars(select(sql.RunEvent.payload).where(sql.RunEvent.kind == kind)).one()["attempt_id"] == key


def test_two_isolated_studies_one_replacement_and_history_only_readback(db, tmp_path, monkeypatch):
    reference = control_reference(db, tmp_path, monkeypatch)
    study = Study(db, tmp_path / "drill", monkeypatch)
    original, old_execution = reconcile(study)
    first = original["attempts"][0]["id"]
    with paired(study) as desk:
        version = desk.view()["version"]
        submitted = desk.decide("replacement", version, key="new")
        assert desk.decide("replacement", version, key="new") == submitted
        desk.decide("replacement", version, status=409)
        with study.sessions() as session, pytest.raises(service.Conflict):
            old_execution.guard(session, "heartbeat")
        execution = study.delivery()
        second = execution.receipt["ident"]
        assert first != second and execution.receipt["role"] == "B"
        assert study.run(execution) == {"accepted": True}
        # Model an uncertain final response after the commit. It must stand.
        recovery_worker.hold(study.sessions, study.launch, execution.receipt, "lost_reply")
        with pytest.raises(service.Conflict):
            study.run(execution)
        completed = desk.view()
        assert completed["original"] == original and completed["actions"] == ["export"]
        assert completed["replacement"]["verdict"] == "design_mismatch"
        assert completed["outcome"] == "inconclusive"
        refresh_health(study)
        sample = observe(study)
        desk.decide("export", completed["version"], key="one-archive", status=503)
        observe(study, broker={**sample["broker"], "finished": 1})
        requested = desk.decide("export", completed["version"], key="one-archive")
        assert desk.decide("export", completed["version"], key="one-archive") == requested
        desk.decide("export", requested["version"], status=409)
        delivery = study.delivery()
        export = delivery.receipt["ident"]
        assert fifo_execution.execute_export(export, sessions=study.sessions, root=study.root,
                                             recovery=delivery) == {"accepted": True}
        for forged in (dict(reference, workspace_id=study.workspace), dict(reference, attempt_id=second),
                       dict(reference, hashes={**reference["hashes"], "trace": "0"*64})):
            with pytest.raises(service.Conflict):
                study.decision("seal", control=forged)
        sealed = study.decision("seal", control=reference)
        view = desk.view()
        assert view["outcome"] == "verified" and all(view["comparison"].values())
        assert view["report_ready"] and view["actions"] == [] and view["original"] == original
        assert [e["sequence"] for e in view["events"]] == list(range(1, 18))
        check_census(study, first, second)
        unpublished(desk, first)
        path = desk.path + "/report"
        response = desk.client.get(path)
        report = response.json()
        assert report["recovery_of"] == first and report["lineage"]["parent_attempt_id"] is None
        assert report["control"] == reference and report["checked"]["hashes"] == reference["hashes"]
        assert len(report["trace"]) == 18 and report["failure_signature"]["first_cycle"] == 14
        assert report["failure_signature"]["failure_class"] == "fifo.empty"
        digest = sha256(response.content).hexdigest()
        assert digest == sealed["report_sha256"] == view["report_sha256"] == response.headers["x-content-sha256"]
        assert desk.client.get(path, headers={"If-None-Match": response.headers["etag"]}).status_code == 304
        assert desk.client.get(path, headers={"If-Match": '"changed"'}).status_code == 412
        files = "/api/attempts/" + second + "/artifacts"
        items = desk.client.get(files).json()["items"]
        assert sum(ref["downloadable"] for ref in items) == 6
        allowed = [ref for ref in items if ref["downloadable"]]
        forbidden = next(ref for ref in items if not ref["downloadable"])
        for ref in [*allowed, forbidden]:
            download = desk.client.get(files + "/" + ref["artifact_id"] + "/download")
            if ref["downloadable"]:
                assert download.status_code == 200 and sha256(download.content).hexdigest() == ref["sha256"]
            else:
                assert download.status_code == 404
        assert len(desk.client.get("/api/attempts/" + second + "/samples.csv").content.splitlines()) == 19
        archive = registered_zip(desk, view)
    with separate_database(study.engine, tmp_path / "restored.db") as restored_db:
        restored = copy(study)
        restored.engine, restored.sessions = restored_db
        restored.root = copytree(study.root, tmp_path / "history" / "output")
        restored.control = restored.root.parent / "session.json"
        restored.reopen(generation=uuid4().hex, workspace_id=uuid4().hex, compute=False, restored=True)
        with paired(restored) as desk:
            assert desk.client.get(path).content == response.content
            assert desk.client.get("/api/exports/" + export + "/download").content == archive
            desk.decide("export", view["version"], status=403)
            (restored.root / second / "observed.json").write_bytes(b"[]")
            damaged = desk.view()
            assert damaged["outcome"] == "inconclusive" and not damaged["report_ready"]
            assert damaged["replacement"]["evidence_unavailable"]
            for denied in (files, path, "/api/exports/" + export + "/download"):
                assert desk.client.get(denied).status_code == 409
    assert study.inspect()["report_sha256"] == digest


def test_rollback_before_publication_preserves_both_attempts_and_spends_replacement(db, tmp_path, monkeypatch):
    study = Study(db, tmp_path, monkeypatch)
    original, _ = reconcile(study)
    expires = study.inspect()["expires_at"]
    with patch.object(store, "epoch_now", return_value=expires), pytest.raises(service.Conflict):
        study.request("replacement")
    study.request("replacement")
    execution = study.delivery()
    emit = service.emit

    def fail_after_finalize(session, campaign, kind, payload=None):
        if kind == "fifo.published":
            assert session.scalar(select(sql.Finding.attempt_id)) == execution.receipt["ident"]
            raise RuntimeError("synthetic rollback")
        emit(session, campaign, kind, payload)

    with patch.object(service, "emit", fail_after_finalize), pytest.raises(RuntimeError, match="synthetic rollback"):
        study.run(execution)
    recovery_worker.hold(study.sessions, study.launch, execution.receipt, "checkpoint_or_execution_failed")
    held = study.inspect()
    assert held["state"] == "hold" and held["recovery_of"] == original["attempts"][0]["id"]
    assert held["replacement"]["execution_status"] == "running" and held["replacement"]["verdict"] is None
    with study.sessions() as session:
        assert session.scalar(select(sql.Finding)) is None
        assert session.scalar(select(sql.EvidenceExport)) is None
        assert not session.scalar(select(sql.RunEvent).where(sql.RunEvent.kind == "fifo.published"))
        assert len(list(session.scalars(select(sql.Attempt)))) == 2
    for action in ("submit", "replacement", "export"):
        with pytest.raises(service.Conflict):
            study.request(action)
