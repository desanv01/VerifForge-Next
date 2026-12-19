"""Offline daily workspace checks. No private packet, service or validator grant."""
from hashlib import sha256
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import UUID

from veriforge.core import daily_workspace as daily


WORKSPACE = "a" * 32


def _synthetic_rows():
    artifacts, metadata, rows = [], [], []
    names = [daily.PARENT, daily.REPLAY, "status.local-report", "status.project-revision"]
    names.extend(f"status.item-{i}" for i in range(110))
    for i, name in enumerate(names):
        data = bytes(248) if i < 2 else name.encode()
        role = "local_program" if i < 2 else "local_preparation"
        ref = daily.local.EvidenceReference(
            artifact_id=name, revision_id=daily.REVISION, attempt_id=f"test-{i}" if i < 2 else None,
            sha256=sha256(data).hexdigest())
        artifacts.append(daily.records.ArtifactBytes(reference=ref, data=data))
        metadata.append(daily.local.LocalStatusVerifiedArtifact(reference=ref, size_bytes=len(data), roles=(role,)))
        rows.append(dict(id=str(UUID(int=i + 1)), version_id=str(UUID(int=200)), artifact_id=name,
                         native_revision_id=ref.revision_id, native_attempt_id=ref.attempt_id,
                         identity_key=daily._hash([name, ref.revision_id, ref.attempt_id]), sha256=ref.sha256,
                         size_bytes=len(data), media_type="application/octet-stream", role=role, data=data))
    return daily.Packet(b"test", tuple(artifacts)), SimpleNamespace(artifacts=metadata), rows


class DailyWorkspaceTest(unittest.TestCase):
    def test_explicit_workspace_and_sealed_inputs(self):
        self.assertNotEqual(daily.admission_key(WORKSPACE), daily.admission_key("b" * 32))
        with self.assertRaisesRegex(ValueError, "Unapproved"):
            daily._decode(b"{}", b"not a packet")
        with patch.dict(daily.os.environ, {"DATABASE_URL": "sqlite:///unwanted.db"}, clear=True):
            with self.assertRaisesRegex(ValueError, "workspace ID"):
                daily._workspace_id()
            with self.assertRaisesRegex(ValueError, "daily peer"):
                daily.workspace_engine(daily.READER)

    def test_all_associations_bind_actual_rows_even_with_equal_program_bytes(self):
        packet, envelope, rows = _synthetic_rows()

        def census(values):
            return daily._artifact_census(values, packet, envelope, rows[0]["version_id"])

        baseline = census(rows)
        self.assertEqual(baseline, census(reversed(rows)))
        self.assertNotEqual(baseline["parent_id"], baseline["replay_id"])
        self.assertEqual(baseline["artifact_count"], 114)
        for field, value in (("id", rows[0]["id"]), ("native_attempt_id", rows[0]["native_attempt_id"]),
                             ("version_id", "other"), ("native_revision_id", "other"), ("sha256", "0" * 64),
                             ("data", b"x" * 248), ("role", "local_diagnostic"), ("size_bytes", 247)):
            with self.subTest(field=field), self.assertRaises(ValueError):
                census([rows[0], {**rows[1], field: value}, *rows[2:]])
        with self.assertRaisesRegex(ValueError, "Missing association"):
            census(rows[:-1])
        replacement = [*rows[:-1], {**rows[-1], "id": str(UUID(int=117))}]
        self.assertNotEqual(baseline["artifacts_sha256"], census(replacement)["artifacts_sha256"])

    def test_recover_committed_import_without_reissuing_writes(self):
        # Mimic a lost post-commit confirmation. Only the PostgreSQL session
        # and census checks are replaced here. Read the actual SQLite rows.
        packet, envelope, rows = _synthetic_rows()
        engine = daily.create_engine("sqlite:///:memory:")
        self.addCleanup(engine.dispose)
        daily.db.Base.metadata.create_all(engine)
        review_hash = sha256(packet.review).hexdigest()
        with patch.object(daily, "REVIEW_SHA256", review_hash):
            key = daily.admission_key(WORKSPACE)
        meta = envelope.artifacts
        body = daily.local.LocalStatusAdmissionEnvelope(
            project_id=daily.PROJECT_ID, revision_id=daily.REVISION, report_ref=meta[2].reference,
            project_revision_ref=meta[3].reference, host_review_sha256=review_hash,
            validator_implementation_sha256="0" * 64, artifacts=tuple(meta),
            total_artifact_bytes=sum(item.size_bytes for item in meta))
        content = json.dumps(body.model_dump(mode="json"), sort_keys=True, separators=(",", ":")).encode()
        digest = sha256(content).hexdigest()
        parent = str(UUID(int=199))
        at = daily.datetime(2026, 1, 1, tzinfo=daily.timezone.utc)
        with engine.begin() as conn:
            conn.execute(daily.db.Project.__table__.insert(), dict(
                id=daily.PROJECT_ID, owner="local", kind="engineering_recorded",
                data=dict(id=daily.PROJECT_ID, name="Firmware STATUS", domains=["firmware"], description="")))
            conn.execute(daily.db.Investigation.__table__.insert(), dict(
                id=parent, project_id=daily.PROJECT_ID, owner="local", create_key=key,
                request_hash=digest, created_at=at))
            conn.execute(daily.db.InvestigationVersion.__table__.insert(), dict(
                id=rows[0]["version_id"], investigation_id=parent, project_id=daily.PROJECT_ID,
                ordinal=1, admission_key=key, content=content, content_hash=digest,
                schema_version=body.schema_version, revision_id=daily.REVISION,
                revision_hash=body.project_revision_ref.sha256, manifest_hash=body.report_ref.sha256, created_at=at))
            conn.execute(daily.db.InvestigationArtifact.__table__.insert(), rows)
        with (patch.dict(daily.os.environ, VF_WORKSPACE_ID=WORKSPACE),
              patch.object(daily, "VERSION_SHA256", digest), patch.object(daily, "REVIEW_SHA256", review_hash),
              patch.object(daily, "_begin"), patch.object(daily, "_populated", return_value=True),
              patch.object(daily, "persist_investigation") as insert):
            # A different intended packet or workspace cannot adopt these rows.
            with (patch.dict(daily.os.environ, VF_WORKSPACE_ID="b" * 32),
                  self.assertRaisesRegex(ValueError, "Recorded version")):
                daily.admit_workspace(engine, packet)
            baseline = daily.inspect_workspace(engine, packet)
            self.assertEqual(baseline, daily.admit_workspace(engine, packet))
            self.assertEqual(parent, baseline["investigation_id"])
            with self.assertRaisesRegex(ValueError, "Expected empty"):
                daily.inspect_empty(engine)
            insert.assert_not_called()

    def test_census_rejects_partial_setup_and_side_effects(self):
        seed = dict(resource="local_planner_provider", state="idle", fence=0, acquired_at=None,
                    incarnation=None, active_round_id=None, campaign_id=None, owner_lost_at=None,
                    changed_at="1970-01-01T00:00:00+00:00")
        counts = {"planner_runtime_slots": 1}

        def query(sql):
            table = sql.partition("public.")[2]
            return SimpleNamespace(scalar_one=lambda: seed if "to_jsonb" in sql else counts.get(table, 0))

        conn = SimpleNamespace(exec_driver_sql=query)
        self.assertFalse(daily._populated(conn))
        counts["projects"] = 1
        with self.assertRaisesRegex(ValueError, "Partial admission"):
            daily._populated(conn)
        counts.update(daily.COHORT)
        self.assertTrue(daily._populated(conn))
        counts["investigation_execution_links"] = 1
        with self.assertRaisesRegex(ValueError, "unexpected activity"):
            daily._populated(conn)
        seed["state"] = "active"
        with self.assertRaisesRegex(ValueError, "planner"):
            daily._populated(conn)


if __name__ == "__main__":
    unittest.main()
