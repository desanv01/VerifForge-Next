"""Store and host-policy adaptation for the local STATUS admission format."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from hashlib import sha256
import os
from pathlib import Path
import stat
from threading import RLock

from sqlalchemy import select

from veriforge.system_investigation import local_status_records as local, records
from .database import InvestigationExecutionLink
from .engineering_catalog import get_engineering_project

SCHEMA_VERSION = "engineering.admission.v4"
SELECTOR = "local_status"
ARTIFACT_MEDIA_TYPE = "application/octet-stream"


@dataclass(frozen=True)
class _InstalledReview:
    review_sha256: str
    authority: local.TrustedLocalStatusAuthority


_review_lock = RLock()
_installed_reviews = {}
_active_lease = None
_scoped_review = ContextVar("local_status_review", default=None)


@dataclass(frozen=True)
class _ReviewLease:
    key: tuple[str, str, str]
    review: _InstalledReview


def hash_local_status_source(path):
    """Read one bounded installed regular file, rejecting linked paths."""
    path = Path(path)
    for part in (*reversed(path.parents), path):
        info = part.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("Local STATUS source path is linked")
    limit = 1_048_576
    if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= limit:
        raise ValueError("Local STATUS source file size differs")

    def identity(value):
        # Windows lstat and fstat can give different meanings to ctime.
        # Bind creation time across APIs and track each change time separately.
        timestamp = value.st_birthtime_ns if os.name == "nt" else value.st_ctime_ns
        return (value.st_mode, value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns, timestamp)

    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        opened = os.fstat(stream.fileno())
        if identity(opened) != identity(info):
            raise ValueError("Local STATUS source file changed")
        raw = stream.read(info.st_size + 1)
        final_handle, final_path = os.fstat(stream.fileno()), path.lstat()
        if (len(raw) != info.st_size or identity(final_handle) != identity(opened)
                or identity(final_path) != identity(info) or final_path.st_ctime_ns != info.st_ctime_ns
                or final_handle.st_ctime_ns != opened.st_ctime_ns):
            raise ValueError("Local STATUS source file changed")
    return sha256(raw).hexdigest()


def _prepare_review(raw, reviewed_sha256):
    if type(raw) is not bytes or len(raw) > records.MAX_ENVELOPE_BYTES:
        raise ValueError("Bounded local STATUS host review required")
    if sha256(raw).hexdigest() != reviewed_sha256:
        raise ValueError("Local STATUS host review digest differs")
    review = records._decode(raw, local.LocalStatusHostReview, records.MAX_ENVELOPE_BYTES)
    if records._encode(review) != raw:
        raise ValueError("Canonical local STATUS host review required")
    try:
        installed_sha256 = hash_local_status_source(local.__file__)
    except (AttributeError, OSError, TypeError) as error:
        raise ValueError("Installed local STATUS validator source unavailable") from error
    if installed_sha256 != review.installed_validator_sha256:
        raise ValueError("Installed local STATUS validator source differs")
    authority = local.create_local_status_authority(review)
    key = (review.project_id, review.revision_id, review.report_ref.sha256)
    return _ReviewLease(key, _InstalledReview(reviewed_sha256, authority))


def install_local_status_review(raw: bytes, *, reviewed_sha256: str):
    """Explicit trusted one-shot store reads/writes outside an app lifespan."""
    proposed = _prepare_review(raw, reviewed_sha256)
    with _review_lock:
        if _active_lease is not None:
            raise ValueError("Local STATUS application lifetime already owns this process")
        key = proposed.key
        current = _installed_reviews.get(key)
        if current is not None:
            if current.review_sha256 != reviewed_sha256:
                raise ValueError("Local STATUS review identity already installed")
            return current.authority
        _installed_reviews[key] = proposed.review
        return proposed.review.authority


@contextmanager
def use_local_status_review(lease):
    with _review_lock:
        if _active_lease is not lease or lease is None:
            raise ValueError("Local STATUS review lifetime has ended")
    token = _scoped_review.set(lease)
    try:
        yield
    finally:
        _scoped_review.reset(token)


@contextmanager
def local_status_review_lifetime(raw: bytes, *, reviewed_sha256: str):
    """Own a single app review and revoke it even when startup/shutdown fails."""
    global _active_lease
    lease = _prepare_review(raw, reviewed_sha256)
    with _review_lock:
        if _active_lease is not None or _installed_reviews:
            raise ValueError("Local STATUS process review slot already occupied")
        _active_lease = lease
    try:
        with use_local_status_review(lease):
            yield lease
    finally:
        with _review_lock:
            if _active_lease is lease:
                _active_lease = None


def local_status_review_available():
    """Report only this application's active, startup-authorized review scope."""
    lease = _scoped_review.get()
    with _review_lock:
        return lease is not None and lease is _active_lease

def decode(raw: bytes):
    return local.decode_local_status(raw)


def associations(envelope):
    return (envelope.project_id, envelope.revision_id,
            envelope.project_revision_ref.sha256, envelope.report_ref.sha256)


def native_investigation_id(envelope):
    return f"local-status-{envelope.report_ref.sha256}"


def require_owned_firmware_project(session, project_id):
    project = get_engineering_project(session, project_id)
    if "firmware" not in project.data["domains"]:
        raise ValueError("Local STATUS evidence requires an owned firmware project")
    return project


def _review_for(envelope):
    key = (envelope.project_id, envelope.revision_id, envelope.report_ref.sha256)
    lease = _scoped_review.get()
    with _review_lock:
        if lease is None:
            review = _installed_reviews.get(key)
        else:
            review = lease.review if lease is _active_lease and lease.key == key else None
    if review is None or review.review_sha256 != envelope.host_review_sha256:
        raise ValueError("Matching local STATUS host review is unavailable")
    return review


def admit(record, artifacts, authority):
    admitted = local.admit_local_status(artifacts, authority=authority)
    if admitted.report != record or _review_for(admitted.envelope).authority is not authority:
        raise ValueError("Local STATUS input differs from installed host authority")
    encoded = local.serialize_local_status(admitted)
    if len(encoded) > records.MAX_ENVELOPE_BYTES:
        raise ValueError("Local STATUS admission exceeds storage bound")
    return admitted, encoded


def load(session, row, envelope, blobs, artifacts):
    require_owned_firmware_project(session, row.project_id)
    approved = _review_for(envelope)
    admitted = local.read_local_status(row.content, tuple(artifacts), authority=approved.authority)
    expected = {records._key(item.reference): item for item in admitted.envelope.artifacts}
    for blob in blobs:
        key = (blob.artifact_id, blob.native_revision_id, blob.native_attempt_id)
        item = expected[key]
        if blob.role != ",".join(item.roles) or blob.media_type != ARTIFACT_MEDIA_TYPE:
            raise ValueError("Stored local STATUS artifact role differs")
    has_local_link = session.scalar(select(InvestigationExecutionLink.id).where(
        InvestigationExecutionLink.version_id == row.id).limit(1))
    if has_local_link is not None:
        raise ValueError("Recorded local STATUS evidence cannot have application execution links")
    return admitted, blobs


def project(admitted):
    _review_for(admitted.envelope)
    return local.project_local_status(admitted)
