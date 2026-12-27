"""Paired in-process HTTP only. Stub the producer and checker, never the evidence store."""
from io import BytesIO
import time
from types import SimpleNamespace
from uuid import uuid4
from zipfile import ZipFile

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select

from veriforge.api import firmware_workbench
from veriforge.api.firmware_workbench import BASE, create_app
from veriforge.core import firmware_evidence as evidence
from veriforge.core import firmware_runtime as runtime, firmware_store as store
from veriforge.firmware import study, validation
from veriforge.rtl.runner import digest, encoded, strict_json

ORIGIN = "http://127.0.0.1:18010"


@pytest.fixture
def desk(db, tmp_path, monkeypatch):
    engine, sessions = db
    store.metadata.create_all(engine)
    with sessions.begin() as session:
        session.execute(store.slot.insert().values(id=1, version=1, workspace_id="a"*32))
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_bytes(b"<html><head></head></html>")
    monkeypatch.setattr(runtime, "CONTROL", tmp_path / "session.json")
    monkeypatch.setattr(runtime, "readiness", lambda: dict(queue=True, simulator=True, worker=True, export=True))
    monkeypatch.setenv("VF_FIRMWARE_RELEASE", "sha256:" + "c"*64)
    monkeypatch.setenv("VF_FIRMWARE_APP", "d"*40)

    # One synthetic installation stays fixed while local development continues.
    installed = study.profile()
    monkeypatch.setattr(study, "profile", lambda: installed)
    monkeypatch.setattr(validation, "verify_case", _verify)

    def start(compute=True, workspace="a"*32, seconds=1800):
        launch = dict(workspace_id=workspace, display_name="Studies", generation=uuid4().hex, profile="firmware",
                      capacity=dict(available_mib=5000, required_mib=4096, reason=None),
                      port=18010, pairing_code="12345678", compute=compute, expires_at=int(time.time())+seconds)
        runtime.CONTROL.write_bytes(encoded(launch))
        monkeypatch.setenv("VF_SESSION_SHA256", digest(encoded(launch)))
        client = TestClient(create_app(engine, web_root=tmp_path, artifact_root=tmp_path), base_url=ORIGIN)
        assert client.get(BASE + "/jobs").status_code == 401
        client.headers.update({"Origin": ORIGIN})
        pair = client.post("/api/runtime/pair", json={"code": "12345678"}).json()
        client.headers.update({"X-VF-Tab": pair["tab_proof"], "X-CSRF-Token": pair["csrf_token"]})
        return client
    return start


def _post(client, path, body, status=200, key=None):
    response = client.post(BASE + path, json=body, headers={"Idempotency-Key": key or str(uuid4())})
    assert response.status_code == status, response.text
    return response.json()


def _approve(client, parent=None):
    request = dict(operation="reproduce", revision=0) if not parent else dict(
        operation="validate", revision=1, parent_job_id=parent["id"], parent_version_id=parent["version_id"])
    preview = _post(client, "/preview", request)
    bound = {k: v for k, v in preview.items()
             if k not in ("reason", "ready", "capacity", "source_workspace_id", "preview_sha256")}
    assert preview["preview_sha256"] == digest(encoded(bound))
    body = dict(**request, preview_sha256=preview["preview_sha256"])
    key = "approve-" + request["operation"]
    job = _post(client, "/jobs", body, 201, key)
    assert _post(client, "/jobs", body, 201, key) == job
    _post(client, "/jobs", {**body, "revision": 2}, 409, key)
    _post(client, "/jobs", body, 409)
    assert job["deadline"] - job["created_at"] == preview["job_seconds"] == (960 if parent else 420)
    assert [s["case"] for s in job["cases"]] == preview["case_order"] == list(
        study.CASES[2:] if parent else study.CASES[:2])
    assert preview["parent"] == job["parent"]
    if parent:
        assert job["parent"]["attempt_id"] == parent["cases"][1]["attempt_id"]
        assert [c["parent_attempt_id"] for c in job["cases"]] == (
            [parent["cases"][1]["attempt_id"]] * 3 + [job["cases"][1]["attempt_id"]] * 2)
    else:
        assert job["parent"] is None and all(c["parent_attempt_id"] is None for c in job["cases"])
    return job


def test_pairing_review_denials_and_cancellation(desk, db, monkeypatch):
    client = desk()
    assert client.get(BASE + "/profile").json()["ready"]
    plan = dict(operation="reproduce", revision=0)
    assert client.post(BASE + "/preview", json=plan).status_code == 422
    assert client.post(BASE + "/preview", headers={"Origin": "http://other"}).status_code == 403
    assert client.post(BASE + "/jobs", headers={"X-CSRF-Token": "wrong"}).status_code == 403
    for update in ({"revision": False}, {"elf": "arbitrary"}, {"operation": "validate"}, {"operation": []}):
        _post(client, "/preview", plan | update, 422)
    _post(client, "/jobs", {**plan, "preview_sha256": "a"*64}, 409)
    job = _approve(client)
    path = "/jobs/" + job["id"]
    body = dict(revision=job["revision"], preview_sha256=job["preview_sha256"])
    _post(client, path + "/cancel", {**body, "revision": 0}, 409)
    monkeypatch.setattr(runtime, "readiness", lambda: {})
    assert _post(client, path + "/cancel", body)["status"] == "cancelling"
    runtime.reconcile_once(db[1])
    assert client.get(BASE + path).json()["status"] == "cancelled"
    assert client.get(BASE + path + "/report").status_code == 409
    assert client.get(BASE + path + "/events").json()["items"][-1]["kind"] == "cancelled"
    with pytest.raises(RuntimeError):
        desk(workspace="0"*32)
    history = desk(compute=False, workspace="0"*32)
    assert client.get(BASE + "/jobs").status_code == 401
    for route in ("/preview", "/jobs", path + "/cancel", path + "/reviews"):
        _post(history, route, body, 403)
    assert history.get(BASE + "/jobs").json()["revision"] == 1


def _producer(case, *, attempt_id, parent, cancel_event, **kw):
    assert not cancel_event.is_set()
    assert (strict_json(parent["local-origin.json"])["case"] if parent else None) == study.PARENTS[case]
    marker = b"synthetic bad" if case.startswith("bad") else b"synthetic control"
    return {"local-origin.json": encoded(dict(case=case, attempt=attempt_id)),
            **{name: marker for name in (*study.PROGRAM, "observation.json", "cycles.json")}}


def _verify(files, case, *, attempt_id, parent, **kw):
    assert strict_json(files["local-origin.json"]) == dict(case=case, attempt=attempt_id)
    return dict(case=case, attempt_id=attempt_id, reason="synthetic", accepted=True,
                provenance="verified", execution_status="completed",
                replay="exact" if study.MODES[case] != "compiled" else "not_applicable",
                identity=dict(checker_hash="1", contract_hash="2", environment_hash="3"),
                parent_attempt_id=strict_json(parent["local-origin.json"])["attempt"] if parent else None)


def _run(client, db, root, parent=None):
    job = _approve(client, parent)
    opts = dict(sessions=db[1], simulate=_producer, root=root)
    assert runtime.execute(job["id"], **opts) == {"accepted": True}
    assert runtime.execute(job["id"], **opts) == {"accepted": False}
    view = client.get(BASE + "/jobs/" + job["id"]).json()
    assert view["integrity"] == "verified" and view["outcome"] == ("eligible" if parent else "reproduced")
    return view


def test_sealed_download_version_and_restore(desk, db, monkeypatch, tmp_path):
    monkeypatch.setattr(validation, "projection", lambda files, **kw: kw)
    client = desk()
    a = _run(client, db, tmp_path)
    job = _run(client, db, tmp_path, a)
    path = BASE + "/jobs/" + job["id"]
    assert client.get(path + "/cases/bad/projection").status_code == 404
    assert client.get(path + "/artifacts/" + a["artifacts"][0]["id"] + "/download").status_code == 404
    report = client.get(path + "/report")
    assert report.status_code == 200
    assert report.json()["cases"] == job["cases"]
    assert report.json()["version_id"] == job["version_id"]
    assert report.json()["parent"]["report_sha256"] == digest(client.get(BASE + "/jobs/" + a["id"] + "/report").content)
    assert report.headers["x-content-sha256"] == digest(report.content)
    condition = {"If-None-Match": report.headers["etag"]}
    assert client.get(path + "/report", headers=condition).status_code == 304
    assert client.get(path + "/report", headers={"If-Match": '"other"'}).status_code == 412
    assert client.get(path + "/report?version_id=other").status_code == 422
    projection = path + "/cases/candidate/projection"
    assert client.get(projection + "?radius=17").status_code == 422
    assert client.get(projection + "?order=1&radius=0").json()["report_sha256"] == digest(report.content)
    assert client.get(path + f"/artifacts/{uuid4()}/download").status_code == 404
    restore = desk(compute=False, workspace="e"*32)
    restored = restore.get(BASE + "/profile").json()
    assert restored["workspace_id"] == "e"*32 and restored["source_workspace_id"] == job["workspace_id"]
    assert restore.get(path + "/report").content == report.content
    archive = restore.get(path + "/export")
    assert archive.headers["content-disposition"] == 'attachment; filename="export.zip"'
    index = {row["path"]: row for row in job["artifacts"]}
    assert digest(archive.content) == index["export.zip"]["sha256"]
    with ZipFile(BytesIO(archive.content)) as bundle:
        assert sorted(bundle.namelist()) == sorted(index.keys()-{"export.zip"})
        for name in bundle.namelist():
            assert digest(bundle.read(name)) == index[name]["sha256"]
        manifest = strict_json(bundle.read("manifest.json"))
        assert manifest["artifacts"] == report.json()["artifacts"] + [index["report.json"]]
    source = index["candidate/firmware.elf"]
    url = path + "/artifacts/" + source["id"] + "/download"
    assert restore.get(url).content == b"synthetic control"
    folder = tmp_path / job["id"]
    (folder / "extra.txt").touch()
    assert restore.get(url).status_code == 409
    (folder / "extra.txt").unlink()
    (folder / "export.zip").write_bytes(b"wrong")
    assert restore.get(path + "/report", headers=condition).status_code == 409
    assert restore.get(path).json()["integrity"] == "damaged"
    assert restore.get(path + "/export").status_code == 409


def test_validation_pins_and_append_only_reviews(desk, db, monkeypatch, tmp_path):
    client = desk()
    a = _run(client, db, tmp_path)
    request = dict(operation="validate", revision=1, parent_job_id=a["id"], parent_version_id=a["version_id"])
    _post(client, "/preview", dict(request, parent_job_id=str(uuid4())), 404)
    _post(client, "/preview", dict(request, parent_version_id=str(uuid4())), 409)
    _post(client, "/preview", dict(request, parent_attempt_id=a["cases"][1]["attempt_id"]), 422)
    _post(client, "/jobs/" + a["id"] + "/reviews",
          dict(revision=a["revision"], version_id=a["version_id"], decision="accept"), 409)
    _post(desk(seconds=700), "/preview", request, 503)
    with monkeypatch.context() as patch:
        patch.setenv("VF_FIRMWARE_RELEASE", "sha256:" + "b"*64)
        _post(desk(), "/preview", request, 409)
    monkeypatch.setenv("VF_FIRMWARE_APP", "e"*40)
    client = desk()
    b = _run(client, db, tmp_path, a)
    assert a["app_release"] != b["app_release"]
    path = "/jobs/" + b["id"]
    before = client.get(BASE + path + "/report").content
    reviews = []
    for decision in ("defer", "reject", "accept"):
        body = dict(revision=b["revision"], version_id=b["version_id"], decision=decision)
        _post(client, path + "/reviews", dict(body, version_id=a["version_id"]), 409)
        b = _post(client, path + "/reviews", body, key=decision)
        assert _post(client, path + "/reviews", body, key=decision) == b
        _post(client, path + "/reviews", body, 409)
        reviews.append(decision)
        assert [r["decision"] for r in b["reviews"]] == reviews
        assert b["outcome"] == "eligible"
    assert client.get(BASE + path + "/report").content == before
    (tmp_path / a["id"] / "bad" / "firmware.bin").write_bytes(b"changed original")
    assert client.get(BASE + path + "/export").status_code == 409
    assert client.get(BASE + path).json()["integrity"] == "damaged"
    _post(client, path + "/reviews", dict(body, revision=b["revision"]), 409)
    _post(client, "/preview", dict(request, revision=2), 409)


def test_changed_installation_invalidates_preview_and_claim(desk, db, monkeypatch, tmp_path):
    client = desk()
    original = study.profile()
    request = dict(operation="reproduce", revision=0)
    pin = _post(client, "/preview", request)["preview_sha256"]
    changed = dict(original, validator_sha256="b"*64)
    with monkeypatch.context() as patch:
        patch.setattr(study, "profile", lambda: changed)
        _post(client, "/jobs", dict(request, preview_sha256=pin), 409)
    a = _approve(client)
    monkeypatch.setattr(study, "profile", lambda: changed)
    assert not runtime.execute(a["id"], sessions=db[1], simulate=pytest.fail, root=tmp_path)["accepted"]
    view = client.get(BASE + "/jobs/" + a["id"]).json()
    assert view["status"] == "failed" and view["outcome"] == "inconclusive"


@pytest.mark.parametrize("fault", ["transaction", "late_cancel", "unexpected_files", "timeout"])
def test_no_partial_publication(desk, db, monkeypatch, tmp_path, fault):
    client = desk()
    job = _approve(client)
    path = "/jobs/" + job["id"]

    def simulate(case, **kw):
        files = _producer(case, **kw)
        if case == "bad":
            if fault == "late_cancel":
                current = client.get(BASE + path).json()
                _post(client, path + "/cancel",
                      dict(revision=current["revision"], preview_sha256=job["preview_sha256"]))
            elif fault == "unexpected_files":
                files["../external"] = b"unsafe"
            elif fault == "timeout":
                raise TimeoutError
        return files

    if fault == "transaction":
        register = store.register

        def rollback(*args):
            register(*args)
            raise RuntimeError("after registration")
        monkeypatch.setattr(store, "register", rollback)

    assert not runtime.execute(job["id"], sessions=db[1], simulate=simulate, root=tmp_path)["accepted"]
    view = client.get(BASE + path).json()
    assert view["status"] == {"late_cancel": "cancelled", "timeout": "timed_out"}.get(fault, "failed")
    assert view["integrity"] == "unavailable" and view["outcome"] == "inconclusive"
    assert client.get(BASE + path + "/export").status_code == 409
    with db[1]() as session:
        assert session.scalar(select(store.versions)) is None
        assert session.scalar(select(store.artifacts)) is None
    assert list(tmp_path.glob("*/control/local-origin.json"))


@pytest.mark.parametrize("fault", ["missing_parent", "different_program", "different_clock", "replay", "checker"])
def test_worker_rechecks_ancestors_and_blocks_dependent_execution(desk, db, tmp_path, monkeypatch, fault):
    client = desk()
    a = _run(client, db, tmp_path)
    b = _approve(client, a)
    calls = []
    if fault == "missing_parent":
        (tmp_path / a["id"] / "bad" / "local-origin.json").unlink()

    def simulate(case, **kw):
        calls.append(case)
        files = _producer(case, **kw)
        if case == "candidate" and fault in ("different_program", "different_clock"):
            files["main.o" if fault == "different_program" else "cycles.json"] = b"changed"
        return files

    def verify(files, case, **kw):
        result = _verify(files, case, **kw)
        if case == "candidate" and fault == "checker":
            result["identity"]["checker_hash"] = "changed"
        if case == "bad-recompile" and fault == "replay":
            result["replay"] = "semantic_only"
        return result

    monkeypatch.setattr(validation, "verify_case", verify)
    assert not runtime.execute(b["id"], simulate=simulate, sessions=db[1], root=tmp_path)["accepted"]
    expected = 0 if fault == "missing_parent" else 1 if fault == "replay" else 2
    assert calls == list(study.CASES[2:2+expected])
    view = client.get(BASE + "/jobs/" + b["id"]).json()
    assert view["status"] == "failed" and view["outcome"] == "inconclusive"
    assert view["version_id"] is None
    withheld = ["skipped", "blocked", "blocked"] if expected == 2 else ["skipped"]*(5-expected)
    assert [c["status"] for c in view["cases"][expected:]] == withheld


@pytest.mark.parametrize("defect", [True, False])
def test_failed_candidate_keeps_diagnostics_but_cannot_be_accepted(desk, db, tmp_path, monkeypatch, defect):
    client = desk()
    a = _run(client, db, tmp_path)
    b = _approve(client, a)

    def verify(files, case, **kw):
        result = _verify(files, case, **kw)
        if case == "candidate":
            result.update(accepted=False, reason="synthetic failure", verdict="design_mismatch" if defect else "inconclusive",
                          execution_status="completed" if defect else "failed")
        return result

    monkeypatch.setattr(validation, "verify_case", verify)
    assert not runtime.execute(b["id"], simulate=_producer, sessions=db[1], root=tmp_path)["accepted"]
    path = "/jobs/" + b["id"]
    view = client.get(BASE + path).json()
    assert view["integrity"] == "verified" and view["status"] == "failed"
    assert view["outcome"] == ("rejected" if defect else "inconclusive")
    assert [c["status"] for c in view["cases"]] == ["completed", "failed", "skipped", "blocked", "blocked"]
    assert client.get(BASE + path + "/report").json()["cases"] == view["cases"]
    body = dict(revision=view["revision"], version_id=view["version_id"], decision="accept")
    _post(client, path + "/reviews", body, 409)
    assert _post(client, path + "/reviews", dict(body, decision="reject"))["outcome"] == view["outcome"]


def test_approval_damage_withholds_completed_versions_and_descendants(desk, db, tmp_path):
    client = desk()
    original = _run(client, db, tmp_path)
    child = _run(client, db, tmp_path, original)
    for job, update in ((child, dict(request_hash="0"*64)), (original, dict(request_key="changed-key"))):
        approval = store.events.update().where(store.events.c.job_id == job["id"], store.events.c.revision == 1)
        with db[1].begin() as session:
            row = session.execute(select(store.events).where(store.events.c.job_id == job["id"],
                                  store.events.c.revision == 1)).one()
            session.execute(approval.values(**update))
        for target in ((child,) if job is child else (original, child)):
            path = BASE + "/jobs/" + target["id"]
            damaged = client.get(path).json()
            assert damaged["integrity"] == "damaged" and damaged["outcome"] == "inconclusive"
            assert damaged["version_id"] is None and not damaged["artifacts"]
            assert client.get(path + "/events").status_code == 409
            assert client.get(path + "/report").status_code == 409
            assert client.get(path + "/export").status_code == 409
        with db[1].begin() as session:
            session.execute(approval.values(request_hash=row.request_hash, request_key=row.request_key))
    assert client.get(BASE + "/jobs/" + child["id"]).json() == child


@pytest.mark.parametrize("late", ["producer", "stage", "verify", "transition"])
def test_case_budget_includes_staging_checks_and_terminal_transition(desk, db, tmp_path, monkeypatch, late):
    client = desk()
    job = _approve(client)
    now = [1000.]
    monkeypatch.setattr(runtime, "time", SimpleNamespace(time=time.time, monotonic=lambda: now[0]))
    stage, transition = evidence.Publication.stage, store.update_case
    calls = []

    def simulate(case, **kw):
        calls.append(case)
        result = _producer(case, **kw)
        now[0] += 180 if late == "producer" else 179
        return result

    def staging(*args):
        stage(*args)
        if late == "stage":
            now[0] += 1

    def verify(*args, **kw):
        result = _verify(*args, **kw)
        if late == "verify":
            now[0] += 1
        return result

    def record(session, key, name, status, *args):
        transition(session, key, name, status, *args)
        if status == "completed" and late == "transition":
            now[0] += 1

    monkeypatch.setattr(evidence.Publication, "stage", staging)
    monkeypatch.setattr(validation, "verify_case", verify)
    monkeypatch.setattr(store, "update_case", record)
    assert not runtime.execute(job["id"], sessions=db[1], simulate=simulate, root=tmp_path)["accepted"]
    assert calls == ["control"]
    with db[1]() as session:
        result = store.get(session, job["id"])
        assert result["status"] == "timed_out" and result["outcome"] == "inconclusive"
        assert [c["status"] for c in store.ordered(session, job["id"])] == ["failed", "skipped"]
        assert session.scalar(select(store.versions)) is None
        assert result["lease"] is None and result["heartbeat_at"] is None


def test_history_cursor_bounds_and_off_page_detail(desk, db, monkeypatch):
    client = desk()
    jobs = []
    for revision in range(7):
        selection = dict(operation="reproduce", revision=revision)
        preview = _post(client, "/preview", selection)
        job = _post(client, "/jobs", dict(selection, preview_sha256=preview["preview_sha256"]), 201)
        jobs.append(job["id"])
        _post(client, "/jobs/" + job["id"] + "/cancel",
              dict(revision=job["revision"], preview_sha256=job["preview_sha256"]))
        runtime.reconcile_once(db[1])
    path = BASE + "/jobs"
    first = client.get(path).json()
    assert first["revision"] == 7 and first["next_before"] == 3
    assert [item["id"] for item in first["items"]] == jobs[:1:-1]
    assert client.get(path + "?before=9&limit=5").json() == first
    tail = client.get(path + "?before=3").json()
    assert tail["next_before"] is None and [item["id"] for item in tail["items"]] == jobs[1::-1]
    assert client.get(path + "/" + jobs[0]).json() == tail["items"][-1]
    assert client.get(path + "?before=1").json() == dict(revision=7, items=[], next_before=None)
    for query in ("limit=0", "limit=11", "before=-1", "before=1.1", "limit=2&limit=3", "offset=2"):
        assert client.get(path + "?" + query).status_code == 422
    one = client.get(path + "?limit=1")
    monkeypatch.setattr(firmware_workbench, "HISTORY_BYTES", len(one.content))
    assert client.get(path).json() == one.json() and one.json()["next_before"] == 7
