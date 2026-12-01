"""Private bounded archive builder for one exact reviewed STATUS cohort."""
from hashlib import sha256
from io import BytesIO
import json
import re
from zipfile import ZIP_STORED, ZipFile, ZipInfo

from .export_policy import ExportApproval, is_uuid, require

SCHEMA = "engineering.admission.v4"
MAX_ARTIFACT = 1_048_576
MAX_BYTES = 2_097_152
_PRIVATE_MARKER = re.compile(
    rb"[a-z]:[\\/]|(?:^|[\s\x00\"'])/(?:home|run|var|tmp|opt|workspace|usr|build|mnt|repo)/"
    rb"|-----BEGIN [A-Z ]*PRIVATE KEY-----|authorization:\s*bearer\s", re.I)


def digest(data):
    return sha256(data).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def _archive(approval, summary, projection, expected, blobs):
    parent, version = summary["investigation_id"], summary["id"]
    require(approval.matches_version(parent, version), "stored investigation/version IDs differ")
    require((summary["project_id"], summary["schema_version"], summary["scope"],
             summary["execution_status"], summary["content_hash"], summary["revision_id"],
             summary["manifest_hash"]) == (approval.project, SCHEMA, "recorded_import", "not_run",
                                          approval.content_sha256, approval.revision, approval.report_sha256), "wrong STATUS revision")
    header = dict(schema_version="engineering.projection.v1", project_id=approval.project,
                  investigation_id=parent, version_id=version, content_hash=approval.content_sha256,
                  scope="recorded_import", execution_status="not_run", gaps=[])
    require(set(projection) == set(header) | {"projections"}
            and all(projection[k] == v for k, v in header.items())
            and type(projection["projections"]) is list and len(projection["projections"]) == 1
            and digest(canonical(projection["projections"][0])) == approval.projection_entry_sha256, "projection differs")
    require(len(expected) == len(blobs) == approval.artifact_count, "unexpected cohort size")
    found = {}
    row_ids = set()
    total = 0
    for blob in blobs:
        name = blob.artifact_id
        key = (name, blob.native_revision_id, blob.native_attempt_id)
        require(key in expected and name not in found and is_uuid(blob.id)
                and blob.id not in row_ids, "artifact identity is missing or ambiguous")
        hash_pin, size, roles = expected[key]
        require(blob.version_id == version and blob.media_type == "application/octet-stream"
                and blob.role == ",".join(roles) and blob.sha256 == hash_pin
                and type(size) is int and 0 <= size <= MAX_ARTIFACT
                and type(blob.data) is bytes and len(blob.data) == blob.size_bytes == size
                and digest(blob.data) == hash_pin, "artifact byte identity differs")
        total += size
        require(total <= MAX_BYTES, "cohort exceeds byte cap")
        found[name] = (blob, roles)
        row_ids.add(blob.id)

    entries = []
    for index, member in enumerate(sorted(approval.members, key=lambda item: item.artifact_id), 1):
        name, pin = member.artifact_id, member.sha256
        require(name in found, "approved export member missing")
        blob, roles = found[name]
        require(tuple(roles) == (member.role,) and blob.sha256 == pin,
                "approved export member role or digest changed")
        require(not _PRIVATE_MARKER.search(blob.data), "private evidence marker")
        entries.append(dict(member=f"evidence/{index:04d}.bin", id=blob.id, artifact_id=name,
                            revision_id=blob.native_revision_id, attempt_id=blob.native_attempt_id,
                            sha256=pin, size_bytes=blob.size_bytes, roles=list(roles)))
    projection_bytes = canonical(projection)
    require(not _PRIVATE_MARKER.search(projection_bytes), "private projection marker")
    manifest = dict(schema_version="engineering.local-status-export.v1",
                    selection="local-status-reviewed-downloads.v1",
                    investigation_id=parent, version_id=version, project_id=approval.project,
                    admission_schema=SCHEMA, content_hash=approval.content_sha256, revision_id=approval.revision, report_sha256=approval.report_sha256,
                    scope="recorded_import", execution_status="not_run", execution_link_count=0,
                    admitted_artifact_count=approval.artifact_count, excluded_artifact_count=approval.artifact_count - len(entries),
                    total_included_bytes=sum(row["size_bytes"] for row in entries),
                    projection=dict(member="projection.json", sha256=digest(projection_bytes),
                                    size_bytes=len(projection_bytes)), artifacts=entries)
    output = BytesIO()
    with ZipFile(output, "w", compression=ZIP_STORED, allowZip64=False) as archive:
        def add(name, data):
            item = ZipInfo(name)
            item.create_system = 3
            item.external_attr = 0o100600 << 16
            archive.writestr(item, data)

        add("manifest.json", canonical(manifest))
        add("projection.json", projection_bytes)
        for row in entries:
            add(row["member"], found[row["artifact_id"]][0].data)
    raw = output.getvalue()
    require(len(raw) <= MAX_BYTES, "archive exceeds byte cap")
    return raw, digest(raw)


def build_owned_zip(session, investigation_id, version_id, *, approval, still_approved):
    """Use the existing request-scoped STATUS lease and PostgreSQL read-only snapshot."""
    from sqlalchemy import func, select
    from veriforge.core import investigation_projection, investigations, local_status_investigations as store
    from veriforge.core import native_validator_policy, service
    from veriforge.core.database import InvestigationArtifact, InvestigationVersion
    from veriforge.system_investigation.local_status_records import AdmittedLocalStatus

    if (type(approval) is not ExportApproval
            or not approval.matches_version(investigation_id, version_id)):
        raise service.NotFound("STATUS investigation version")
    lease = store._scoped_review.get()
    try:
        with store.use_local_status_review(lease), native_validator_policy.validation_operation():
            require(store.local_status_review_available(), "missing STATUS scope")
            approval.check_current(still_approved)
            require(lease.review.review_sha256 == approval.review_sha256
                    and lease.key == (approval.project, approval.revision, approval.report_sha256),
                    "release and app review do not match")
            conn = session.connection()
            require(conn.dialect.name == "postgresql"
                    and conn.exec_driver_sql("SHOW transaction_read_only").scalar_one() == "on"
                    and conn.exec_driver_sql("SHOW transaction_isolation").scalar_one() == "repeatable read",
                    "expected read-only repeatable-read PostgreSQL transaction")
            parent = investigations.owned(session, investigation_id)
            model = InvestigationVersion
            shape = session.execute(select(model.schema_version, model.content_hash, func.length(model.content))
                .where(model.id == version_id, model.investigation_id == parent.id,
                       model.project_id == parent.project_id)).one_or_none()
            if shape is None or shape[0] != SCHEMA:
                raise service.NotFound("STATUS investigation version")
            require(parent.project_id == approval.project and shape[1] == approval.content_sha256 and 0 < shape[2] <= 262_144,
                    "unreviewed version or envelope bounds differ")
            model = InvestigationArtifact
            sizes = session.execute(select(model.size_bytes, func.length(model.data))
                .where(model.version_id == version_id).limit(approval.artifact_count + 1)).all()
            require(len(sizes) == approval.artifact_count and all(0 <= declared == measured <= MAX_ARTIFACT
                    for declared, measured in sizes)
                    and sum(measured for _, measured in sizes) <= MAX_BYTES, "stored artifact bounds differ")
            summary, admitted, blobs = investigations.projection_inputs(session, investigation_id, version_id)
            require(type(admitted) is AdmittedLocalStatus and admitted.envelope.host_review_sha256 == approval.review_sha256,
                    "wrong STATUS review")
            expected = {}
            for item in admitted.envelope.artifacts:
                ref = item.reference
                key = (ref.artifact_id, ref.revision_id, ref.attempt_id)
                require(key not in expected, "duplicate admitted artifact")
                expected[key] = (ref.sha256, item.size_bytes, item.roles)
            projection = investigation_projection.build_projection(summary, admitted, blobs)
            result = _archive(approval, summary, projection, expected, blobs)
            # Refuse a lease revoked during assembly before handing bytes to the responder.
            with store.use_local_status_review(lease):
                approval.check_current(still_approved)
                return result
    except (ValueError, TypeError, KeyError, UnicodeError):
        raise service.Conflict("Portable STATUS evidence is unavailable or changed") from None
