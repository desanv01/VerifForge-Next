"""Read back linked versions from SQL and ZIP independently. No engineering run."""
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from uuid import uuid4
from zipfile import ZipFile

import pytest
from sqlalchemy import select

from tests.core.test_firmware_runtime import PROGRAM, REPRODUCE, VALIDATE, workspace
from veriforge.core import firmware_evidence as evidence, firmware_store as store, service
from veriforge.firmware import study


def sha(raw):
    return sha256(raw).hexdigest()


def review(ws, job, decision):
    body = dict(revision=job["revision"], version_id=job["version_id"], decision=decision)
    request_id = str(uuid4())
    for _ in range(2):
        with ws.sessions.begin() as db:
            assert store.authorize(db, ws.launch, job["id"], body, request_id, pytest.fail,
                                   root=ws.root, review=True) == job["id"]
    viewed, _ = ws.read(job["id"])
    assert viewed["revision"] == job["revision"] + 1
    return viewed


def check_package(ws, job, expected):
    key = job["id"]
    with ws.sessions() as db:
        version = db.execute(select(store.versions).where(store.versions.c.job_id == key)).one()
        rows = db.execute(select(store.artifacts).where(store.artifacts.c.job_id == key)).all()
    assert {r.version_id for r in rows} == {job["version_id"]} == {version.id}
    index = {r.path: dict(id=r.id, path=r.path, case=r.name, size=r.size, sha256=r.sha256) for r in rows}
    assert len(rows) == len(index) == len({r.id for r in rows})
    assert {r.name for r in rows} == set(expected) | {None}
    root = ws.root / key
    actual = {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}
    assert actual.keys() == index.keys()
    for path, raw in actual.items():
        assert (sha(raw), len(raw)) == (index[path]["sha256"], index[path]["size"])
    assert sha(actual["report.json"]) == version.report_sha256
    assert sha(actual["manifest.json"]) == version.manifest_sha256
    assert sha(actual["export.zip"]) == version.export_sha256
    with ZipFile(BytesIO(actual["export.zip"])) as archive:
        assert sorted(archive.namelist()) == sorted(index.keys() - {"export.zip"})
        for name in archive.namelist():
            assert "\\" not in name and not PurePosixPath(name).is_absolute() and ".." not in name.split("/")
            assert archive.read(name) == actual[name]
    manifest, report = (json.loads(actual[name]) for name in ("manifest.json", "report.json"))
    assert manifest["version_id"] == report["version_id"] == version.id
    assert manifest["job_id"] == report["job_id"] == key
    assert manifest["schema_version"] == "firmware.study-manifest.v1"
    assert report["schema_version"] == "firmware.study-report.v1"
    assert report["cases"] == job["cases"] and tuple(c["case"] for c in report["cases"]) == expected
    assert report["parent"] == job["parent"] and "reviews" not in report
    producer = [index[p] for p in sorted(index) if index[p]["case"] is not None]
    assert report["artifacts"] == producer
    assert manifest["artifacts"] == [*producer, index["report.json"]]
    return actual


def test_both_approvals_archive_membership_direct_links_and_review_history(workspace, monkeypatch):
    ws = workspace
    a = ws.run()
    original = check_package(ws, a, REPRODUCE)
    # An application-only upgrade can read the old origin without changing the simulator.
    monkeypatch.setenv("VF_FIRMWARE_APP", "e"*40)
    b = ws.run(a)
    validation = check_package(ws, b, VALIDATE)
    assert a["app_release"] != b["app_release"] and a["release_id"] == b["release_id"]
    a2, b2 = a["cases"][1]["attempt_id"], b["cases"][1]["attempt_id"]
    assert b["parent"] == dict(job_id=a["id"], version_id=a["version_id"], attempt_id=a2,
                                report_sha256=sha(original["report.json"]))
    assert [row["parent_attempt_id"] for row in b["cases"]] == [a2, a2, a2, b2, b2]
    assert len({c[k] for c in a["cases"] + b["cases"] for k in ("attempt_id", "campaign_id")}) == 14
    for name in VALIDATE:
        reference = "bad" if name.startswith("bad") else "control"
        for file in (*PROGRAM, "cycles.json", "observation.json"):
            assert validation[f"{name}/{file}"] == original[f"{reference}/{file}"]
    for decision in ("defer", "reject", "accept"):
        b = review(ws, b, decision)
    assert [r["decision"] for r in b["reviews"]] == ["defer", "reject", "accept"]
    assert b["outcome"] == "eligible" and b["status"] == "completed"
    assert ws.read(b["id"])[1] == validation and ws.read(a["id"])[1] == original
    monkeypatch.setenv("VF_FIRMWARE_RELEASE", "sha256:" + "f"*64)
    with pytest.raises(service.Conflict):
        ws.approve(a)


def assert_damaged(ws, db, key):
    view, raw = evidence.read(db, key, ws.root)
    assert not raw and view["integrity"] == "damaged" and view["outcome"] == "inconclusive"
    assert not view["artifacts"] and not view["reviews"] and view["version_id"] is None
    assert all(c["summary"] is None for c in view["cases"])
    with pytest.raises(service.Conflict):
        evidence.read(db, key, ws.root, required=True)


def test_sql_association_damage_cannot_authorize_a_case_or_review(workspace):
    ws = workspace
    a = ws.run()
    b = review(ws, ws.run(a), "accept")
    key = b["id"]
    child = store.cases.update().where(store.cases.c.job_id == key, store.cases.c.name == "candidate-replay")
    job = store.jobs.update().where(store.jobs.c.id == key)
    review_row = store.reviews.update().where(store.reviews.c.job_id == key)
    terminal = store.events.update().where(store.events.c.job_id == key, store.events.c.kind == "completed")
    producer = store.artifacts.update().where(store.artifacts.c.job_id == key,
                                               store.artifacts.c.path == "candidate/firmware.elf")
    for update in (
        job.values(parent_report_sha256="9"*64),
        job.values(parent_version_id=b["version_id"]),
        job.values(parent_attempt_id=a["cases"][0]["attempt_id"]),
        child.values(parent_attempt_id=a["cases"][0]["attempt_id"]),
        child.values(summary=dict(b["cases"][-1]["summary"], accepted=1)),
        producer.values(version_id=a["version_id"]),
        producer.values(name="bad-replay"),
        review_row.values(decision="reject"),
        review_row.values(version_id=a["version_id"]),
        review_row.values(generation=uuid4().hex),
        terminal.values(kind="interrupted"),
    ):
        # Each change is isolated and rolled back before the next check.
        with ws.sessions() as db:
            assert db.execute(update).rowcount == 1
            assert_damaged(ws, db, key)
    assert ws.read(key)[0] == b


def test_corrupt_original_invalidates_its_already_reviewed_child(workspace, monkeypatch):
    ws = workspace
    a = ws.run()
    b = review(ws, ws.run(a), "accept")
    root = ws.root / a["id"]
    for name in ("control/firmware.elf", "bad/observation.json", "manifest.json"):
        path = root / name
        original = path.read_bytes()
        path.write_bytes(bytes([original[0] ^ 1]) + original[1:])
        with ws.sessions() as db:
            assert_damaged(ws, db, a["id"])
            assert_damaged(ws, db, b["id"])
        path.write_bytes(original)
    target = root / "bad/firmware.elf"
    with monkeypatch.context() as patch:
        if os.name == "nt":
            # Windows AppContainer disallows creating hard links. Exercise the
            # Windows metadata branch and use a real link on the Linux runner.
            lstat = Path.lstat

            def linked(path):
                info = lstat(path)
                if path == target:
                    return SimpleNamespace(st_file_attributes=info.st_file_attributes, st_mode=info.st_mode,
                                           st_nlink=2, st_size=info.st_size)
                return info

            patch.setattr(Path, "lstat", linked)
        else:
            (ws.root / "duplicate").hardlink_to(target)
        with ws.sessions() as db:
            assert_damaged(ws, db, b["id"])
    (ws.root / "duplicate").unlink(missing_ok=True)
    assert ws.read(b["id"])[0] == b
    (root / "bad" / "unregistered").mkdir()
    with ws.sessions() as db:
        assert_damaged(ws, db, b["id"])


def test_rehashed_zip_with_an_unregistered_member_still_fails_closed(workspace):
    ws = workspace
    key = ws.run()["id"]
    path = ws.root / key / "export.zip"
    with ZipFile(path, "a") as archive:
        archive.writestr("../foreign-case", b"not part of the approved case set")
    forged = path.read_bytes()
    with ws.sessions.begin() as db:
        db.execute(store.artifacts.update().where(store.artifacts.c.path == "export.zip")
                   .values(size=len(forged), sha256=sha(forged)))
        db.execute(store.versions.update().values(export_sha256=sha(forged)))
        assert_damaged(ws, db, key)


def test_replay_checkpoint_compares_every_program_and_trace_byte(workspace):
    ws = workspace
    a = ws.run()
    key = ws.approve(a)
    with ws.sessions() as db:
        job, slots = store.get(db, key), store.ordered(db, key)
        checkpoint = evidence.Checkpoints(evidence.ancestor(db, ws.root, job))
    assert set(study.PROGRAM) == set(PROGRAM)
    for item in slots:
        name = item["name"]
        reference = checkpoint.files["control"] if name == "candidate" else checkpoint.parent(name)
        files = dict(reference)
        files["local-origin.json"] = json.dumps(dict(case=name, **evidence.context(job, item)),
                                                sort_keys=True, separators=(",", ":")).encode()
        for path in (*PROGRAM, "cycles.json", "observation.json"):
            with pytest.raises(ValueError, match="Program or trace differs"):
                checkpoint.verify(job, item, {**files, path: files[path] + b"\n"})
            assert name not in checkpoint.files
        assert checkpoint.verify(job, item, files)["accepted"]
