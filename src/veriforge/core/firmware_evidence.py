"""Bounded publication and readback of one immutable Firmware MMIO study version."""
from __future__ import annotations

from io import BytesIO
import os
from pathlib import Path
import stat
import tempfile
from uuid import UUID
from zipfile import ZIP_STORED, ZipFile, ZipInfo

from sqlalchemy import select

from veriforge.firmware import study, validation
from veriforge.rtl.runner import digest, encoded
from . import artifacts as storage, firmware_profile as profile, firmware_store as store, service
from .database import identifier

TOP = ("report.json", "manifest.json", "export.zip")
MAX_FILES = 5 * len(study.NATIVE_FILES | study.STUDY_FILES) + len(TOP)
MIB = 1 << 20


def context(job, item):
    return dict(workspace_id=job["workspace_id"], job_id=job["id"],
                attempt_id=item["attempt_id"], release=job["release_id"])


def _check_inventory(files):
    if (type(files) is not dict or not files or not files.keys() <= study.NATIVE_FILES | study.STUDY_FILES
            or any(type(data) is not bytes or len(data) > study.MAX_FILE_BYTES for data in files.values())
            or sum(map(len, files.values())) > study.MAX_BYTES):
        raise ValueError("Unexpected Firmware MMIO producer output")


def _case(item):
    return dict(case=item["name"], **{k: item[k] for k in (
        "campaign_id", "attempt_id", "parent_attempt_id", "status", "summary")})


def _outcome(job, slots):
    for item in slots:
        summary = item["summary"]
        if not summary or not summary["accepted"]:
            if (summary and item["name"].startswith("candidate")
                    and summary["provenance"] == "verified" and summary["execution_status"] == "completed"
                    and summary["verdict"] == "design_mismatch"):
                return "rejected"
            return "inconclusive"
    return profile.SUCCESS[job["operation"]]


def _report(job, slots, version, records):
    return encoded(dict(schema_version="firmware.study-report.v1", job_id=job["id"], version_id=version,
                        operation=job["operation"], parent=profile.parent(job),
                        **{k: job[k] for k in ("workspace_id", "generation", "release_id", "app_release",
                                              "preview_sha256", "created_at", "deadline", "profile")},
                        cases=[_case(item) for item in slots], outcome=_outcome(job, slots), artifacts=records))


def _manifest(job, version, records):
    return encoded(dict(schema_version="firmware.study-manifest.v1", job_id=job["id"], version_id=version, artifacts=records))


def _archive(data):
    """Regenerate from verified inputs on read. Never parse or extract an external ZIP."""
    buf = BytesIO()
    with ZipFile(buf, "w", compression=ZIP_STORED, allowZip64=False) as archive:
        for path in sorted(data):
            item = ZipInfo(path)
            item.create_system = 3
            item.external_attr = 0o100444 << 16
            archive.writestr(item, data[path])
    return buf.getvalue()


def _write(directory, path, data):
    output = storage.contained(directory, path)
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("xb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    return dict(id=identifier(), path=path, case=path.split("/")[0] if "/" in path else None,
                size=len(data), sha256=digest(data))


def _snapshot(directory, records):
    """Admit exactly the registered regular files and their ancestor directories."""
    if (len(records) > MAX_FILES or len({row["id"] for row in records}) != len(records)
            or sum(row["size"] for row in records if row["path"] != "export.zip") > 32*MIB):
        raise ValueError("Study publication exceeds bounds")
    expected = {}
    for row in records:
        path, case = row["path"], row["case"]
        if case is None:
            if path not in TOP:
                raise ValueError("Unrecognized top-level artifact")
        elif (case not in profile.CASES or not path.startswith(case + "/")
              or path[len(case)+1:] not in study.NATIVE_FILES | study.STUDY_FILES):
            raise ValueError("Unrecognized study artifact")
        limit = 40*MIB if path == "export.zip" else study.MAX_FILE_BYTES
        if (not 0 <= row["size"] <= limit or path in expected or str(UUID(row["id"], version=4)) != row["id"]):
            raise ValueError("Invalid study artifact record")
        expected[path] = row
        parts = path.split("/")
        for i in range(1, len(parts)):
            expected.setdefault("/".join(parts[:i]), None)

    data = {}

    def walk(node, prefix):
        # The installed Linux reader pins each directory descriptor. Never
        # traverse an exchanged parent or follow a link, even between checks.
        for name in os.listdir(node):
            path = prefix + name
            if path not in expected:
                raise ValueError("Unexpected study member")
            row = expected.pop(path)
            if os.name == "nt":  # Windows development tests lack dir_fd support.
                source = node / name
                info = source.lstat()
                if info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                    raise ValueError("Linked study artifact")
                if row is None:
                    walk(source, path + "/")
                elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size == row["size"]:
                    with source.open("rb") as stream:
                        raw = stream.read(info.st_size + 1)
                    if len(raw) != info.st_size or digest(raw) != row["sha256"]:
                        raise ValueError("Changed study artifact")
                    data[path] = raw
                else:
                    raise ValueError("Wrong study file type or size")
                continue
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            if row is None:
                child = os.open(name, flags | os.O_DIRECTORY, dir_fd=node)
                try:
                    walk(child, path + "/")
                finally:
                    os.close(child)
                continue
            fd = os.open(name, flags, dir_fd=node)
            try:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size != row["size"]:
                    raise ValueError("Wrong study file type or size")
                with os.fdopen(fd, "rb", closefd=False) as stream:
                    raw = stream.read(info.st_size + 1)
                if len(raw) != info.st_size or digest(raw) != row["sha256"]:
                    raise ValueError("Changed study artifact")
                data[path] = raw
            finally:
                os.close(fd)

    if os.name == "nt":
        storage.no_links(directory)
        walk(directory, "")
    else:
        fd = os.open(directory, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY)
        try:
            walk(fd, "")
        finally:
            os.close(fd)
    if expected:
        raise ValueError("Incomplete study membership")
    return data


def files_for(data, name):
    return {k[len(name)+1:]: v for k, v in data.items() if k.startswith(name + "/")}


def original(db, root, key, version, release, *, before=None):
    """Only a sealed A can supply input bytes. Check the operation before following any edge."""
    job = store.get(db, key)
    if (job["operation"] != "reproduce" or job["release_id"] != release
            or (before is not None and job["ordinal"] >= before)):
        raise service.Conflict("Choose a reproduction from the same firmware release.")
    view, data = read(db, key, root, required=True)
    if view["outcome"] != "reproduced" or view["version_id"] != version:
        raise service.Conflict("Review the exact verified original again.")
    link = dict(job_id=key, version_id=version, attempt_id=view["cases"][1]["attempt_id"],
                report_sha256=digest(data["report.json"]))
    return link, (view, data)


def ancestor(db, root, job):
    link = profile.parent(job)
    if link is None:
        return None
    actual, source = original(db, root, link["job_id"], link["version_id"], job["release_id"],
                              before=job["ordinal"])
    if link != actual:
        raise ValueError("Original attempt or report changed")
    return source


class Checkpoints:
    """Verified raw bytes only. Each consumer gets a private dictionary of immutable bytes."""

    def __init__(self, original_data):
        self.files = {}
        self.baseline = None
        if original_data:
            view, data = original_data
            self.baseline = view["cases"][0]["summary"]
            for name in profile.ORDER["reproduce"]:
                self.files[name] = files_for(data, name)

    def parent(self, name):
        if name in profile.ORDER["reproduce"]:
            return None
        return self.files["bad" if name in profile.ORDER["validate"][:3] else "candidate"].copy()

    def verify(self, job, item, files):
        _check_inventory(files)
        name = item["name"]
        summary = validation.verify_case(files, name, **context(job, item), parent=self.parent(name))
        if (summary["case"] != name or summary["attempt_id"] != item["attempt_id"]
                or summary["parent_attempt_id"] != item["parent_attempt_id"]
                or type(summary["accepted"]) is not bool):
            raise ValueError("Incorrect case lineage")
        if not summary["accepted"]:
            return summary
        if name == "control":
            self.baseline = summary
        if (summary["provenance"] != "verified" or summary["execution_status"] != "completed"
                or any(summary["identity"][k] != self.baseline["identity"][k]
                       for k in ("checker_hash", "contract_hash", "environment_hash"))):
            raise ValueError("Firmware provenance differs")
        if name in profile.ORDER["validate"]:
            # The correction is compared to A1, but derives from A2. Both
            # replays of B2 must use B2 itself, even when A1 bytes match.
            reference = self.files["control"] if name == "candidate" else self.parent(name)
            if name != "candidate" and summary["replay"] != "exact":
                raise ValueError("Replay does not reproduce the parent")
            for path in (*study.PROGRAM, "observation.json", "cycles.json"):
                if files[path] != reference[path]:
                    raise ValueError("Program or trace differs: " + path)
        self.files[name] = files.copy()
        return summary


def _check_cases(job, slots, data, original_data):
    checkpoints = Checkpoints(original_data)
    failed_attempt = None
    for item in slots:
        files = files_for(data, item["name"])
        if failed_attempt:
            expected = "blocked" if item["parent_attempt_id"] == failed_attempt else "skipped"
            if item["status"] != expected or item["summary"] is not None or files:
                raise ValueError("Unexpected execution after failure")
            continue
        summary = checkpoints.verify(job, item, files)
        if not summary["accepted"]:
            failed_attempt = item["attempt_id"]
        if (encoded(summary) != encoded(item["summary"])
                or item["status"] != ("failed" if failed_attempt else "completed")):
            raise ValueError("Firmware result changed")


def _checked(job, slots, directory, records, version, original_data):
    profile.verify(job, slots, installed=True)
    if any(r["case"] is not None and r["case"] not in profile.ORDER[job["operation"]] for r in records):
        raise ValueError("Unexpected case in study package")
    data = _snapshot(directory, records)
    _check_cases(job, slots, data, original_data)
    producer = sorted((row for row in records if row["case"]), key=lambda row: row["path"])
    report = next(row for row in records if row["path"] == "report.json")
    if (data["report.json"] != _report(job, slots, version, producer)
            or data["manifest.json"] != _manifest(job, version, [*producer, report])
            or data["export.zip"] != _archive({p: raw for p, raw in data.items() if p != "export.zip"})):
        raise ValueError("Firmware MMIO package differs from the verified case set")
    return data


class Publication:
    """One owned staging directory. Uncommitted directories are quarantined at cold seal."""

    def __init__(self, root, job):
        self.target = storage.contained(storage.storage_root(root), job["id"])
        self.directory = Path(tempfile.mkdtemp(prefix=f".pending-{job['id']}-", dir=self.target.parent))
        self.directory.chmod(0o755)
        self.version = identifier()
        self.records = []

    def stage(self, name, files):
        _check_inventory(files)
        if name not in profile.CASES:
            raise ValueError("Invalid slot")
        for path, raw in files.items():
            self.records.append(_write(self.directory, name + "/" + path, raw))

    def seal(self, job, slots, original_data):
        data = _snapshot(self.directory, self.records)
        _check_cases(job, slots, data, original_data)
        self.records.sort(key=lambda row: row["path"])
        for path, build in zip(TOP, (lambda: _report(job, slots, self.version, self.records),
                                     lambda: _manifest(job, self.version, self.records), lambda: _archive(data)), strict=True):
            data[path] = build()
            self.records.append(_write(self.directory, path, data[path]))
        if self.target.exists():
            raise ValueError("Existing publication")
        self.directory.rename(self.target)
        _checked(job, slots, self.target, self.records, self.version, original_data)
        return _outcome(job, slots)


def _reviews(db, job, version, events, reviews):
    if not events or events[0]["kind"] != "approved":
        raise ValueError("Missing approval event")
    if job["finished_at"] is not None:
        terminal = len(events) - len(reviews) - 1
        if (terminal < 1 or events[terminal]["kind"] != job["status"]
                or events[terminal]["reason"] != job["reason"]
                or any(event["kind"] != "reviewed" for event in events[terminal+1:])):
            raise ValueError("Incorrect terminal event")
    linked = [event for event in events if event["kind"] == "reviewed"]
    if not linked and not reviews:
        return
    hashes = dict(db.execute(select(store.events.c.revision, store.events.c.request_hash)
                             .where(store.events.c.job_id == job["id"], store.events.c.kind == "reviewed")).all())
    for event, row in zip(linked, reviews, strict=True):
        body = dict(revision=event["revision"] - 1, version_id=version, decision=row["decision"])
        expected = store.review_hash(job["workspace_id"], row["generation"], job["id"], body)
        if (job["operation"] != "validate" or row["version_id"] != version
                or hashes[event["revision"]] != expected
                or row["revision"] != event["revision"] or row["decision"] != event["reason"]
                or row["created_at"] != event["created_at"] or not profile.valid(row["id"])
                or row["decision"] not in ("accept", "reject", "defer")
                or row["decision"] == "accept" and job["outcome"] != "eligible"):
            raise ValueError("Incorrect human review association")


def read(db, key, root, *, required=False):
    """Rebuild every publication from raw evidence, including both ancestors of validation."""
    job = store.get(db, key)
    slots = store.ordered(db, key)
    events = store.timeline(db, key)
    reviews = store.review_history(db, key)
    version = db.execute(select(store.versions).where(store.versions.c.job_id == key)).first()
    view = {k: job[k] for k in ("id", "workspace_id", "generation", "release_id", "app_release",
                                "preview_sha256", "operation", "created_at", "deadline", "finished_at",
                                "status", "outcome", "reason")}
    view.update(revision=len(events), cases=[_case(item) for item in slots], events=events,
                parent=None, version_id=None, reviews=[], integrity="unavailable", artifacts=[])
    data = {}
    try:
        profile.verify(job, slots)
        view["parent"] = profile.parent(job)
        if [e["revision"] for e in events] != list(range(1, len(events)+1)):
            raise ValueError("Missing event")
        _reviews(db, job, version.id if version else None, events, reviews)
        if version:
            rows = db.execute(select(store.artifacts).where(store.artifacts.c.job_id == key)
                              .order_by(store.artifacts.c.path)).all()
            records = [dict(id=r.id, case=r.name, path=r.path, size=r.size, sha256=r.sha256) for r in rows]
            success = job["outcome"] == profile.SUCCESS[job["operation"]]
            if (job["status"] != ("completed" if success else "failed") or not profile.valid(version.id)
                    or job["finished_at"] is None or job["lease"] or job["outcome"] != _outcome(job, slots)
                    or any(r.version_id != version.id for r in rows)
                    or {r.path: r.sha256 for r in rows if r.name is None} != dict(zip(TOP, (
                        version.report_sha256, version.manifest_sha256, version.export_sha256), strict=True))):
                raise ValueError("Incorrect publication association")
            directory = storage.contained(storage.storage_root(root), key)
            data = _checked(job, slots, directory, records, version.id, ancestor(db, root, job))
            view.update(integrity="verified", artifacts=records, version_id=version.id, reviews=reviews)
        elif job["status"] == "completed" or reviews:
            raise ValueError("Missing version")
    except (ValueError, TypeError, KeyError, StopIteration, OSError, OverflowError, RecursionError,
            service.NotFound, service.Conflict):
        view.update(integrity="damaged", outcome="inconclusive",
                    reason="Saved evidence is missing, changed or incompatible. Check the original installation.")
    if view["integrity"] != "verified":
        for item in view["cases"]:
            item["summary"] = None
        if required:
            raise service.Conflict("A complete verified publication is required.")
    return view, data
