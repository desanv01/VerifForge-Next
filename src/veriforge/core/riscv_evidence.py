"""Bounded publication and readback of one immutable RISC-V study version."""
from __future__ import annotations

from io import BytesIO
import os
from pathlib import Path
import stat
import tempfile
from uuid import UUID
from zipfile import ZIP_STORED, ZipFile, ZipInfo

from sqlalchemy import select

from veriforge.riscv import study, validation
from veriforge.rtl.runner import digest, encoded
from . import artifacts as storage, riscv_profile as profile, riscv_store as store, service
from .database import identifier

TOP = ("report.json", "manifest.json", "export.zip")
MAX_FILES = 4 * len(study.NATIVE_FILES | study.STUDY_FILES) + len(TOP)
MIB = 1 << 20


def context(job, item):
    return dict(workspace_id=job["workspace_id"], job_id=job["id"],
                attempt_id=item["attempt_id"], release=job["release_id"])


def _check_inventory(files):
    if (type(files) is not dict or not files or not files.keys() <= study.NATIVE_FILES | study.STUDY_FILES
            or any(type(data) is not bytes for data in files.values())
            or sum(map(len, files.values())) > study.MAX_BYTES):
        raise ValueError("Unexpected RISC-V producer output")


def verify(job, item, files, control):
    _check_inventory(files)
    summary = validation.verify_case(files, item["name"], **context(job, item), control=control)
    if (summary["case"] != item["name"] or summary["attempt_id"] != item["attempt_id"]
            or summary["parent_attempt_id"] != item["parent_attempt_id"]):
        raise ValueError("Incorrect case lineage")
    return summary


def _case(item):
    return dict(case=item["name"], **{k: item[k] for k in (
        "campaign_id", "attempt_id", "parent_attempt_id", "status", "summary")})


def _outcome(slots):
    for item in slots:
        summary = item["summary"]
        if not summary or not summary["accepted"]:
            if summary and summary["verdict"] in ("design_mismatch", "pass_within_scope"):
                return "rejected"
            return "inconclusive"
    return "accepted"


def _report(job, slots, records):
    return encoded(dict(schema_version="riscv.study-report.v1", job_id=job["id"],
                        **{k: job[k] for k in ("workspace_id", "generation", "release_id", "app_release",
                                              "preview_sha256", "created_at", "deadline", "profile")},
                        cases=[_case(item) for item in slots], outcome=_outcome(slots), artifacts=records))


def _manifest(job, records):
    return encoded(dict(schema_version="riscv.study-manifest.v1", job_id=job["id"], artifacts=records))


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
    if len(records) > MAX_FILES or sum(row["size"] for row in records) > 80*MIB:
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
        limit = 40*MIB if path == "export.zip" else study.MAX_BYTES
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
                source = storage.contained(node, name)
                if row is None:
                    walk(source, path + "/")
                elif source.stat().st_nlink == 1:
                    data[path] = storage.snapshot_bytes(source, row["size"], size=row["size"], sha256=row["sha256"])
                else:
                    raise ValueError("Linked study artifact")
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


def _check_cases(job, slots, data):
    control, failed = None, False
    attempts = set()
    for item in slots:
        files = files_for(data, item["name"])
        if failed:
            if item["status"] != "skipped" or item["summary"] is not None or files:
                raise ValueError("Unexpected execution after failure")
            continue
        summary = verify(job, item, files, control)
        failed = not summary["accepted"]
        if (encoded(summary) != encoded(item["summary"]) or summary["native_attempt_id"] in attempts
                or item["status"] != ("failed" if failed else "completed")):
            raise ValueError("RISC-V result changed")
        attempts.add(summary["native_attempt_id"])
        if item["name"] == "control":
            control = files


def _checked(job, slots, directory, records):
    profile.verify(job, slots, installed=True)
    data = _snapshot(directory, records)
    _check_cases(job, slots, data)
    producer = sorted((row for row in records if row["case"]), key=lambda row: row["path"])
    report = next(row for row in records if row["path"] == "report.json")
    if (data["report.json"] != _report(job, slots, producer)
            or data["manifest.json"] != _manifest(job, [*producer, report])
            or data["export.zip"] != _archive({p: raw for p, raw in data.items() if p != "export.zip"})):
        raise ValueError("RISC-V package differs from the verified case set")
    return data


class Publication:
    """One owned staging directory. Uncommitted directories are quarantined at cold seal."""

    def __init__(self, root, job):
        self.target = storage.contained(storage.storage_root(root), job["id"])
        self.directory = Path(tempfile.mkdtemp(prefix=f".pending-{job['id']}-", dir=self.target.parent))
        self.directory.chmod(0o755)
        self.records = []

    def stage(self, name, files):
        _check_inventory(files)
        if name not in profile.CASES:
            raise ValueError("Invalid slot")
        for path, raw in files.items():
            self.records.append(_write(self.directory, name + "/" + path, raw))

    def control(self):
        return files_for(_snapshot(self.directory, self.records), "control")

    def seal(self, job, slots):
        data = _snapshot(self.directory, self.records)
        _check_cases(job, slots, data)
        self.records.sort(key=lambda row: row["path"])
        for path, build in zip(TOP, (lambda: _report(job, slots, self.records),
                                     lambda: _manifest(job, self.records), lambda: _archive(data)), strict=True):
            data[path] = build()
            self.records.append(_write(self.directory, path, data[path]))
        if self.target.exists():
            raise ValueError("Existing publication")
        self.directory.rename(self.target)
        _checked(job, slots, self.target, self.records)
        return _outcome(slots)


def read(db, key, root, *, required=False):
    """Every request repeats byte, version, lineage, and independent checker validation."""
    job = store.get(db, key)
    slots = store.ordered(db, key)
    events = store.timeline(db, key)
    version = db.execute(select(store.versions).where(store.versions.c.job_id == key)).first()
    view = {k: job[k] for k in ("id", "workspace_id", "generation", "release_id", "app_release",
                                "preview_sha256", "created_at", "deadline", "finished_at",
                                "status", "outcome", "reason")}
    view.update(revision=len(events), cases=[_case(item) for item in slots], events=events,
                integrity="unavailable", artifacts=[])
    data = {}
    try:
        profile.verify(job, slots)
        if version:
            rows = db.execute(select(store.artifacts).where(store.artifacts.c.job_id == key)
                              .order_by(store.artifacts.c.path)).all()
            records = [dict(id=r.id, case=r.name, path=r.path, size=r.size, sha256=r.sha256) for r in rows]
            if (job["status"] != ("completed" if job["outcome"] == "accepted" else "failed")
                    or job["outcome"] != _outcome(slots)
                    or any(r.version_id != version.id for r in rows)
                    or {r.path: r.sha256 for r in rows if r.name is None} != dict(zip(TOP, (
                        version.report_sha256, version.manifest_sha256, version.export_sha256), strict=True))):
                raise ValueError("Incorrect publication association")
            directory = storage.contained(storage.storage_root(root), key)
            data = _checked(job, slots, directory, records)
            view.update(integrity="verified", artifacts=records)
        elif job["status"] == "completed":
            raise ValueError("Missing version")
    except (ValueError, TypeError, KeyError, StopIteration, OSError, OverflowError, RecursionError):
        view.update(integrity="damaged", outcome="inconclusive",
                    reason="Saved evidence is missing, changed or incompatible. Check the original installation.")
    if view["integrity"] != "verified":
        for item in view["cases"]:
            item["summary"] = None
        if required:
            raise service.Conflict("A complete verified publication is required.")
    return view, data
