"""Store and host-policy adaptation for the local STATUS admission format."""
from dataclasses import dataclass
from hashlib import sha256
from threading import RLock

from sqlalchemy import select

from veriforge.system_investigation import local_status_records as local, records
from .database import InvestigationExecutionLink
from .engineering_catalog import get_engineering_project
from .native_validator_policy import _hash_source

SCHEMA_VERSION = "engineering.admission.v4"
SELECTOR = "local_status"
ARTIFACT_MEDIA_TYPE = "application/octet-stream"


@dataclass(frozen=True)
class _InstalledReview:
    review_sha256: str
    authority: local.TrustedLocalStatusAuthority


_review_lock = RLock()
_installed_reviews = {}


def install_local_status_review(raw: bytes, *, reviewed_sha256: str):
    """Install a Main-reviewed policy at trusted startup from independently pinned bytes."""
    if type(raw) is not bytes or len(raw) > records.MAX_ENVELOPE_BYTES:
        raise ValueError("Bounded local STATUS host review required")
    if sha256(raw).hexdigest() != reviewed_sha256:
        raise ValueError("Local STATUS host review digest differs")
    review = records._decode(raw, local.LocalStatusHostReview, records.MAX_ENVELOPE_BYTES)
    if records._encode(review) != raw:
        raise ValueError("Canonical local STATUS host review required")
    try:
        installed_sha256 = _hash_source(local.__file__)
    except (AttributeError, OSError, TypeError) as error:
        raise ValueError("Installed local STATUS validator source unavailable") from error
    if installed_sha256 != review.installed_validator_sha256:
        raise ValueError("Installed local STATUS validator source differs")
    authority = local.create_local_status_authority(review)
    key = (review.project_id, review.revision_id, review.report_ref.sha256)
    with _review_lock:
        current = _installed_reviews.get(key)
        if current is not None:
            if current.review_sha256 != reviewed_sha256:
                raise ValueError("Local STATUS review identity already installed")
            return current.authority
        _installed_reviews[key] = _InstalledReview(reviewed_sha256, authority)
        return authority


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
    with _review_lock:
        review = _installed_reviews.get(key)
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
