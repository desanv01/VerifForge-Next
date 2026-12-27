"""Paired in-process HTTP only. Stub the producer and checker, never the evidence store."""
from io import BytesIO
import time
from uuid import uuid4
from zipfile import ZipFile

from fastapi.testclient import TestClient
import pytest

from veriforge.api.riscv_workbench import BASE, create_app
from veriforge.core import riscv_runtime as runtime, riscv_store as store
from veriforge.riscv import study, validation
from veriforge.rtl.runner import digest, encoded, strict_json

ORIGIN = "http://127.0.0.1:18009"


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
    monkeypatch.setenv("VF_RISCV_RELEASE", "sha256:" + "c"*64)
    monkeypatch.setenv("VF_RISCV_APP", "d"*40)

    def start(compute=True, workspace="a"*32):
        launch = dict(workspace_id=workspace, display_name="Studies", generation=uuid4().hex, profile="riscv",
                      capacity=dict(available_mib=5000, required_mib=4096, reason=None),
                      port=18009, pairing_code="12345678", compute=compute, expires_at=int(time.time())+1800)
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


def _approve(client):
    preview = _post(client, "/preview", {"revision": 0})
    body = dict(revision=0, preview_sha256=preview["preview_sha256"])
    job = _post(client, "/jobs", body, 201, "approval")
    assert _post(client, "/jobs", body, 201, "approval") == job
    _post(client, "/jobs", {**body, "revision": 1}, 409, "approval")
    _post(client, "/jobs", body, 409)
    return job


def test_pairing_review_denials_and_cancellation(desk, db, monkeypatch):
    client = desk()
    assert client.get(BASE + "/profile").json()["ready"]
    assert client.post(BASE + "/preview", json={"revision": 0}).status_code == 422
    assert client.post(BASE + "/preview", headers={"Origin": "http://other"}).status_code == 403
    assert client.post(BASE + "/jobs", headers={"X-CSRF-Token": "wrong"}).status_code == 403
    _post(client, "/preview", {"revision": False}, 422)
    _post(client, "/preview", {"revision": 0, "command": "arbitrary"}, 422)
    _post(client, "/jobs", {"revision": 0, "preview_sha256": "a"*64}, 409)
    job = _approve(client)
    assert [s["case"] for s in job["cases"]] == list(study.CASES)
    assert [s["parent_attempt_id"] for s in job["cases"]] == [None, None] + [job["cases"][0]["attempt_id"]]*2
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
    for route in ("/preview", "/jobs", path + "/cancel"):
        _post(history, route, body, 403)
    assert history.get(BASE + "/jobs").json()["revision"] == 1


def _producer(case, *, attempt_id, control, cancel_event, **kw):
    assert not cancel_event.is_set()
    assert (control is None) == (case == "control")
    return {"result.json": encoded(dict(case=case, attempt=attempt_id)),
            "retirement.json": b"[]", "disassembly.json": b"[]", "sources/smoke.S": b"synthetic"}


def _verify(files, case, *, attempt_id, control, **kw):
    assert strict_json(files["result.json"]) == dict(case=case, attempt=attempt_id)
    parent = strict_json(control["result.json"])["attempt"] if case in study.CASES[2:] else None
    return dict(case=case, attempt_id=attempt_id, native_attempt_id="synthetic-" + attempt_id,
                reason="synthetic", accepted=True, parent_attempt_id=parent)


def test_sealed_download_version_and_restore(desk, db, monkeypatch, tmp_path):
    monkeypatch.setattr(validation, "verify_case", _verify)
    monkeypatch.setattr(validation, "projection", lambda files, **kw: kw)
    client = desk()
    job = _approve(client)
    path = BASE + "/jobs/" + job["id"]
    opts = dict(sessions=db[1], simulate=_producer, root=tmp_path)
    assert runtime.execute(job["id"], **opts) == {"accepted": True}
    assert runtime.execute(job["id"], **opts) == {"accepted": False}
    view = client.get(path).json()
    assert view["integrity"] == "verified" and view["outcome"] == "accepted"
    report = client.get(path + "/report")
    assert report.status_code == 200
    assert report.json()["cases"] == view["cases"]
    assert report.headers["x-content-sha256"] == digest(report.content)
    condition = {"If-None-Match": report.headers["etag"]}
    assert client.get(path + "/report", headers=condition).status_code == 304
    assert client.get(path + "/report", headers={"If-Match": '"other"'}).status_code == 412
    assert client.get(path + "/report?version_id=other").status_code == 422
    projection = path + "/cases/mutant/projection"
    assert client.get(projection + "?radius=17").status_code == 422
    assert client.get(projection + "?order=1&radius=0").json()["report_sha256"] == digest(report.content)
    assert client.get(path + f"/artifacts/{uuid4()}/download").status_code == 404
    restore = desk(compute=False, workspace="e"*32)
    restored = restore.get(BASE + "/profile").json()
    assert restored["workspace_id"] == "e"*32 and restored["source_workspace_id"] == job["workspace_id"]
    assert restore.get(path + "/report").content == report.content
    archive = restore.get(path + "/export")
    assert archive.headers["content-disposition"] == 'attachment; filename="export.zip"'
    index = {row["path"]: row for row in view["artifacts"]}
    assert digest(archive.content) == index["export.zip"]["sha256"]
    with ZipFile(BytesIO(archive.content)) as bundle:
        assert sorted(bundle.namelist()) == sorted(index.keys()-{"export.zip"})
        for name in bundle.namelist():
            assert digest(bundle.read(name)) == index[name]["sha256"]
        manifest = strict_json(bundle.read("manifest.json"))
        assert manifest["artifacts"] == report.json()["artifacts"] + [index["report.json"]]
    source = index["control/sources/smoke.S"]
    url = path + "/artifacts/" + source["id"] + "/download"
    assert restore.get(url).content == b"synthetic"
    folder = tmp_path / job["id"]
    (folder / "extra.txt").touch()
    assert restore.get(url).status_code == 409
    (folder / "extra.txt").unlink()
    (folder / "export.zip").write_bytes(b"wrong")
    assert restore.get(path + "/report", headers=condition).status_code == 409
    assert restore.get(path).json()["integrity"] == "damaged"
    assert restore.get(path + "/export").status_code == 409
