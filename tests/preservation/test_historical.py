"""Synthetic historical projections and isolated loopback HTTP. No installed archives."""

import http.client
import io
import json
import stat
import threading
import zipfile
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from scripts.preservation import server
from scripts.preservation.historical import Historical, registered


RELEASE = "a" * 40


def test_archive_registration_is_required_even_on_direct_launch(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    home = tmp_path / "VerifForgeNext" / "Preservation"
    base = home / "Releases" / RELEASE
    base.mkdir(parents=True)
    installations = home / "Installations"
    installations.mkdir()
    (base / "released").write_bytes(b"checked")
    (installations / (RELEASE + ".json")).write_text(json.dumps(
        dict(head=RELEASE, files={"released": digest(b"checked")})))
    marker = home / "archive-release.json"
    marker.write_text(json.dumps(dict(head=RELEASE)))
    data = home / "Historical"
    archive = Archive(data / ("b"*32))
    pointer = data / "adopted.json"
    with pytest.raises(OSError):
        registered(base)
    for key in ("../other", "x"*32):
        pointer.write_text(json.dumps(dict(id=key, sha256=archive.pin)))
        with pytest.raises(ValueError):
            registered(base)
    pointer.write_text(json.dumps(dict(id="b"*32, sha256="a"*64)))
    with pytest.raises(ValueError):
        registered(base)
    pointer.write_text(json.dumps(dict(id="b"*32, sha256=archive.pin)))
    with pytest.raises(ValueError):
        registered(tmp_path / RELEASE)
    active = registered(base)
    assert active.pin == archive.pin
    assert active.public()["decision"] == "read-only"
    raw = pointer.read_bytes()
    pointer.unlink()
    with pytest.raises(ValueError):
        active.recheck()
    pointer.write_bytes(raw)
    active = registered(base)
    marker.write_text("{}")
    with pytest.raises(ValueError):
        active.download(archive.downloads[0])
    with pytest.raises(ValueError):
        registered(base)
    marker.write_text(json.dumps(dict(head=RELEASE)))
    (base / "released").write_bytes(b"replaced")
    with pytest.raises(ValueError):
        registered(base)


def digest(data):
    return sha256(data).hexdigest()


class Archive:
    def __init__(self, root):
        self.root = root
        self.path = root / "archive.json"
        self.files = root / "files"
        self.files.mkdir(parents=True)
        # Equal bytes represent two distinct associations, never a shared permission.
        payloads = {"original.txt": b"reset\n", "replay.txt": b"reset\n",
                    "verification.json": b'{"verified":true}'}
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            for name, data in payloads.items():
                archive.writestr(name, data)
        payloads["evidence.zip"] = buffer.getvalue()
        self.downloads = []
        for name, data in payloads.items():
            self.add_member(name, data)

        self.rows = []
        for i, (key, execution, verdict) in enumerate([
            ("original", "completed", "design_mismatch"),
            ("replay", "completed", "pass_within_scope"),
            ("stopped", "cancelled", "none"),
            ("planned", "draft", "none"),
        ]):
            self.rows.append(dict(
                id=key, version=key, project="synthetic", parent="original" if i == 1 else "",
                sha256=digest(key.encode()), artifacts=[self.downloads[i]["id"]] if i < 2 else [],
                adapter="rtl.fifo.v1" if i < 2 else "rtl.arithmetic.v1",
                execution=execution, verdict=verdict, attempt="" if i == 3 else f"attempt-{i}",
                events=0 if i == 3 else 5, findings=int(i == 0), experiment=str(uuid4()),
            ))
        self.evidence = dict(
            summary={"Campaigns": "4"},
            tables=[dict(name="campaigns", rows=4, sha256=digest(b"table"))],
            checks=[dict(name="Campaigns", expected="4", observed="4", match=True)],
            quarantine=[dict(id="unlinked", reason="Missing link")],
            investigations=self.rows, downloads=self.downloads,
        )
        self.manifest = dict(runId="b" * 32, revision="15", generation=1, operations=[],
                             evidence=self.evidence)
        self.pin = self.write()

    def add_member(self, name, data, *, key=None):
        key = key or digest(name.encode())
        (self.files / key).write_bytes(data)
        self.downloads.append(dict(id=key, name=name, size=len(data), sha256=digest(data)))
        return key

    def write(self):
        raw = json.dumps(self.manifest, sort_keys=True, separators=(",", ":")).encode()
        self.path.write_bytes(raw)
        return digest(raw)

    def open(self):
        return Historical(self.root, self.pin, RELEASE)

    def reject_revision(self):
        # Pin the changed bytes so a digest failure cannot mask a schema or membership bug.
        pin = self.write()
        with pytest.raises(ValueError):
            Historical(self.root, pin, RELEASE)


@pytest.fixture
def archive(tmp_path):
    return Archive(tmp_path / "archive")


class Client:
    def __init__(self, api, events):
        self.api = api
        self.events = events
        self.headers = {"X-Tab": str(uuid4())}

    def request(self, path, body=None, *, status=200, headers=None, raw=False):
        conn = http.client.HTTPConnection("127.0.0.1", self.api.server_port, timeout=5)
        fields = {**self.headers, **(headers or {})}
        if body is not None:
            fields.update({"Origin": f"http://{self.api.authority}", "Content-Type": "application/json"})
            body = json.dumps(body)
        try:
            conn.request("GET" if body is None else "POST", server.BASE + path, body, fields)
            response = conn.getresponse()
            data = response.read()
            assert response.status == status, data
            assert response.getheader("Cache-Control") == "no-store"
            assert response.getheader("Access-Control-Allow-Origin") is None
            return (response.headers, data) if raw else json.loads(data)
        finally:
            conn.close()

    def pair(self):
        label, code = self.events[-1].split()
        assert label == "Pair"
        session = self.request("/pair", {"code": code})
        self.headers.update({"Authorization": "Bearer " + session["token"], "X-CSRF": session["csrf"]})
        assert session["writer"] is False
        return session["state"]


@pytest.fixture
def app(archive, tmp_path):
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_bytes(b'<head></head><script src="/assets/index.js"></script>')
    (dist / "assets/index.js").write_bytes(b"// synthetic")
    events = []
    info = dict(ready=False, reason="Read-only", source="", destination="", pin="")
    controller = server.Controller(archive.open(), False, None, lambda: info, events.append, None)
    with server.Server(controller, dist) as api:
        thread = threading.Thread(target=api.serve_forever, args=(0.01,))
        thread.start()
        try:
            yield Client(api, events)
        finally:
            api.shutdown()
            thread.join(timeout=5)
            assert not thread.is_alive() and controller.worker is None


def test_read_only_projection_and_denied_writes(app, archive):
    app.request("/state", status=401)
    state = app.pair()
    assert not state["availability"]["ready"]
    assert state == {**archive.manifest, "availability": state["availability"], "nextStage": None,
                     "release": RELEASE, "provenance": "historical", "decision": "read-only",
                     "adoption": "accepted", "integrity": "match"}
    op = str(uuid4())
    app.request("/preview", dict(stage="migrate", generation=1), status=403)
    app.request("/approve", dict(operationId=op, previewId=str(uuid4()), approval="code"), status=403)
    app.request("/cancel", dict(operationId=op), status=403)
    assert app.request("/state") == state
    assert digest(archive.path.read_bytes()) == archive.pin


def test_paired_downloads_require_exact_version_membership(app, archive):
    app.pair()
    for row, item in zip([*archive.rows[:2], None, None], archive.downloads, strict=True):
        path = "/downloads/" + item["id"]
        route = f"/versions/{row['version']}{path}" if row else path
        headers, data = app.request(route, raw=True)
        assert data == (archive.files / item["id"]).read_bytes()
        assert headers["Content-Disposition"] == f'attachment; filename="{item["name"]}"'
        assert headers["ETag"] == f'"{digest(data)}"'
        app.request(route, headers={"If-Match": '"other"'}, status=412)
        assert app.request(route, headers={"If-None-Match": headers["ETag"]}, status=304, raw=True)[1] == b""
        if row:
            app.request(path, status=404)
        for other in archive.rows:
            if other != row:
                app.request(f"/versions/{other['id']}{path}", status=404)
    for key in ("d" * 64, "../archive.json", "verification.json", "evidence.zip"):
        app.request("/downloads/" + key, status=404)


def test_revoked_and_expired_sessions_lose_download_access(app, archive):
    route = "/downloads/" + archive.downloads[-1]["id"]
    app.request(route, status=401)
    app.pair()
    previous = app.headers.copy()
    app.pair()
    app.request(route, headers=previous, status=401)
    app.request(route, headers={"X-Tab": str(uuid4())}, status=401)
    app.request(route, headers={"X-CSRF": "bad"}, status=403)
    app.request("/unpair", {})
    app.request(route, status=401)
    app.pair()
    with app.api.controller.lock:
        app.api.controller.session["until"] = 0
    app.request(route, status=401)


@pytest.mark.parametrize("target", ["archive", "requested", "unrelated"])
def test_drift_blocks_even_conditional_downloads_and_remains_faulted(app, archive, target):
    app.pair()
    item = archive.downloads[-1]
    route = "/downloads/" + item["id"]
    path = {"archive": archive.path, "requested": archive.files / item["id"],
            "unrelated": archive.files / archive.downloads[0]["id"]}[target]
    original = path.read_bytes()
    path.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
    result = app.request(route, headers={"If-None-Match": f'"{item["sha256"]}"'}, status=503)
    assert set(result) == {"error"} and str(path) not in result["error"]
    path.write_bytes(original)
    app.request("/state", status=503)
    app.request(route, status=503)
    assert archive.open().download(item) == (archive.files / item["id"]).read_bytes()


def test_in_memory_views_cannot_reassign_members_or_change_pinned_metadata(archive):
    log = archive.open()
    log.state["evidence"]["investigations"][0]["artifacts"].clear()
    log.public()["evidence"]["downloads"][0]["name"] = "forged.txt"
    assert log.state == archive.manifest
    with pytest.raises(ValueError):
        log.download({**archive.downloads[0], "name": "forged.txt"})
    assert log.fault


def test_exact_manifest_bytes_required(archive):
    archive.path.write_bytes(archive.path.read_bytes() + b"\n")
    with pytest.raises(ValueError):
        archive.open()


@pytest.mark.parametrize("pin", ["", "0" * 64, "D" * 64, "b" * 63, None])
def test_absent_invalid_or_wrong_pin(archive, pin):
    with pytest.raises(ValueError):
        Historical(archive.root, pin, RELEASE)


@pytest.mark.parametrize("malformation", ["invalid", "duplicate", "nested-duplicate", "utf8"])
def test_malformed_json_with_matching_pin(archive, malformation):
    raw = archive.path.read_bytes()
    bad = {"invalid": raw[:-1], "duplicate": b'{"generation":1,' + raw[1:],
           "nested-duplicate": raw.replace(b'"match":true', b'"match":false,"match":true'),
           "utf8": b"\xff" + raw}[malformation]
    archive.path.write_bytes(bad)
    with pytest.raises(ValueError):
        Historical(archive.root, digest(bad), RELEASE)


@pytest.mark.parametrize("change", [
    {"runId": "B" * 32}, {"revision": "14"}, {"generation": True}, {"generation": 2},
    {"operations": [{"stage": "publish"}]}, {"release": RELEASE}, {"provenance": "historical"},
])
def test_reject_invalid_identity_or_supplied_public_fields(archive, change):
    archive.manifest.update(change)
    archive.reject_revision()


@pytest.mark.parametrize("group,change", [
    ("tables", {"rows": False}), ("tables", {"sha256": "F" * 64}),
    ("checks", {"observed": "3"}), ("checks", {"match": False}), ("checks", {"match": 1}),
    ("quarantine", {"reason": "untrusted\ntext"}), ("quarantine", {"detail": "extra"}),
    ("investigations", {"version": "replay"}), ("investigations", {"adapter": "unknown"}),
    ("investigations", {"execution": "running"}), ("investigations", {"verdict": "none"}),
    ("investigations", {"events": -1}), ("investigations", {"findings": True}),
    ("investigations", {"events": 2**53}), ("investigations", {"artifacts": None}),
    ("investigations", {"experiment": "broken"}), ("investigations", {"attempt": ""}),
    ("investigations", {"parent": "absent"}), ("investigations", {"parent": "original"}),
    ("investigations", {"parent": "replay"}), ("investigations", {"project": "different"}),
    ("downloads", {"name": "../outside.txt"}), ("downloads", {"name": "nul.txt"}),
    ("downloads", {"name": "bad\r\n.txt"}), ("downloads", {"name": "bad:stream.txt"}),
    ("downloads", {"name": "script.py"}), ("downloads", {"name": "replay.txt"}),
    ("downloads", {"size": True}), ("downloads", {"size": 7}),
    ("downloads", {"sha256": "d" * 64}),
])
def test_reject_inconsistent_metadata(archive, group, change):
    archive.evidence[group][0].update(change)
    archive.reject_revision()


@pytest.mark.parametrize("group", ["checks", "tables", "investigations", "downloads", "quarantine"])
def test_duplicate_records(archive, group):
    archive.evidence[group].append(archive.evidence[group][0].copy())
    archive.reject_revision()


@pytest.mark.parametrize("key", ["short", "C" * 64, "g" * 64])
def test_download_requires_digest_id_even_when_the_file_exists(archive, key):
    archive.add_member("extra.txt", b"linked", key=key)
    archive.rows[0]["artifacts"].append(key)
    archive.reject_revision()


@pytest.mark.parametrize("case", [
    "orphan", "missing", "crossed", "repeated", "claimed-report", "renamed-zip",
    "cancelled", "draft", "quarantined",
])
def test_reject_invalid_membership_despite_valid_file_hashes(archive, case):
    first, other, stopped, draft = archive.rows
    if case == "orphan":
        archive.add_member("orphan.txt", b"unclaimed")
    elif case == "missing":
        first["artifacts"].append("d" * 64)
    elif case == "crossed":
        first["artifacts"].extend(other["artifacts"])
    elif case == "repeated":
        first["artifacts"] *= 2
    elif case == "claimed-report":
        first["artifacts"].append(archive.downloads[-2]["id"])
    elif case == "renamed-zip":
        archive.downloads[-1]["name"] = "unregistered.zip"
    elif case == "quarantined":
        archive.evidence["quarantine"][0]["id"] = first["artifacts"][0]
    else:
        target = stopped if case == "cancelled" else draft
        target["artifacts"].append(archive.add_member("extra.txt", b"forbidden"))
    archive.reject_revision()


@pytest.mark.parametrize("field", ["attempt", "experiment"])
def test_duplicate_execution_identity(archive, field):
    archive.rows[1][field] = archive.rows[0][field]
    archive.reject_revision()


@pytest.mark.parametrize("index,change", [
    (2, {"attempt": ""}), (2, {"verdict": "design_mismatch"}),
    (3, {"attempt": "unexpected"}), (3, {"verdict": "pass_within_scope"}),
])
def test_incomplete_campaigns_cannot_claim_execution_or_verdict(archive, index, change):
    archive.rows[index].update(change)
    archive.reject_revision()


@pytest.mark.parametrize("case", ["missing", "extra", "extra-root", "directory", "truncated"])
def test_exact_file_inventory_checked_on_open_and_recheck(archive, tmp_path, case):
    log = archive.open()
    path = archive.files / archive.downloads[0]["id"]
    if case in ("missing", "directory"):
        path.rename(tmp_path / "removed")
        if case == "directory":
            path.mkdir()
    elif case == "truncated":
        path.write_bytes(path.read_bytes()[:-1])
    else:
        folder = archive.root if case == "extra-root" else archive.files
        (folder / ("d" * 64)).write_bytes(b"unregistered")
    with pytest.raises(ValueError):
        archive.open()
    with pytest.raises(ValueError):
        log.recheck()
    assert log.fault


@pytest.mark.parametrize("target", ["ancestor", "root", "folder", "manifest", "member", "hard-link"])
def test_simulated_windows_alias_metadata_blocks_recheck(archive, monkeypatch, target):
    # Exercise the attribute checks even where the host denies link creation.
    log = archive.open()
    member = archive.files / archive.downloads[0]["id"]
    selected = {"ancestor": archive.root.parent, "root": archive.root, "folder": archive.files,
                "manifest": archive.path, "member": member, "hard-link": member}[target]
    original = Path.lstat

    def lstat(path):
        info = original(path)
        if path != selected:
            return info
        return SimpleNamespace(
            st_mode=info.st_mode, st_dev=info.st_dev, st_ino=info.st_ino,
            st_size=info.st_size, st_mtime_ns=info.st_mtime_ns,
            st_nlink=2 if target == "hard-link" else info.st_nlink,
            st_file_attributes=0 if target == "hard-link" else stat.FILE_ATTRIBUTE_REPARSE_POINT,
        )

    with monkeypatch.context() as patch:
        patch.setattr(Path, "lstat", lstat)
        with pytest.raises(ValueError):
            log.recheck()
    assert log.fault


@pytest.mark.parametrize("target", ["manifest", "download"])
def test_hard_link_rejected_even_if_bytes_match(archive, tmp_path, target):
    path = archive.path if target == "manifest" else archive.files / archive.downloads[0]["id"]
    try:
        (tmp_path / "alias").hardlink_to(path)
    except PermissionError:
        pytest.skip("Hard links unavailable on the temporary filesystem")
    with pytest.raises(ValueError):
        archive.open()


@pytest.mark.parametrize("target", ["root", "files", "manifest", "download"])
def test_symlink_cannot_redirect_reads(archive, tmp_path, target):
    path = {"root": archive.root, "files": archive.files, "manifest": archive.path,
            "download": archive.files / archive.downloads[0]["id"]}[target]
    moved = path.rename(tmp_path / "moved")
    try:
        path.symlink_to(moved, target_is_directory=moved.is_dir())
    except OSError as error:
        if isinstance(error, PermissionError) or getattr(error, "winerror", None) == 1314:
            pytest.skip("Creating symlinks requires a local privilege")
        raise
    with pytest.raises(ValueError):
        archive.open()
