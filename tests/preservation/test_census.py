"""Offline refusal tests. Actual PostgreSQL and physical copies run separately."""

import copy
import hashlib
import io
import json
import unittest
import zipfile
from unittest.mock import Mock, patch

from scripts.preservation import adopt, census, compare, fixtures

_DB = {"server": "160013", "name": "veriforge", "oid": "16384", "cluster": "123456",
       "encoding": "UTF8", "collation": "C", "ctype": "C"}


def _snapshot(start="15", current=None):
    current = current or start
    return {
        "revision": current, "database": _DB.copy(), "sequences": [],
        "schema_sha256": census.SCHEMA_PINS[current], "roles_sha256": census.ROLE_PIN,
        "tables": {key: census.summarize(rows) for key, rows in fixtures.expected(start, current).items()},
    }


class RehearsalTests(unittest.TestCase):
    def test_fixed_population_and_archive(self):
        files = fixtures.artifacts()
        self.assertEqual(len(files), 7)
        self.assertEqual(files["parent/stimulus.txt"], files["child/stimulus.txt"])
        self.assertNotEqual(files["parent/result.json"], files["child/result.json"])
        self.assertEqual(hashlib.sha256(files["parent/stimulus.txt"]).hexdigest(),
                         "d0ac6b0e41409a7d234ff8f1dff052634c4c53a40fafe1a03deb34961f72d108")
        with zipfile.ZipFile(io.BytesIO(files["exports/replay-export/archive.zip"])) as archive:
            self.assertEqual(sorted(archive.namelist()), ["report.json", "result.json", "stimulus.txt"])
            for entry in archive.namelist():
                self.assertEqual(archive.read(entry), files["child/" + entry])
        for revision, (tables, count) in {"13": (24, 38), "14": (26, 40), "15": (27, 41)}.items():
            observed = _snapshot(revision)
            fixtures.validate(observed)
            self.assertEqual(len(observed["tables"]), tables)
            self.assertEqual(sum(t["rows"] for t in observed["tables"].values()), count)
            calls = []
            fixtures.seed(calls.append, revision)
            statement, = calls
            self.assertTrue(statement.startswith("BEGIN;") and statement.endswith("COMMIT;"))
            self.assertEqual(statement.count("INSERT INTO"), count - 2)
            self.assertNotIn("INSERT INTO public.alembic_version", statement)
            self.assertNotIn("INSERT INTO public.planner_runtime_slots", statement)

    def test_verified_readback_only(self):
        for revision in census.REVISIONS:
            display = compare.project(_snapshot(revision))
            self.assertEqual(len(display["quarantine"]), int(revision == "15"))
            parent, replay = display["investigations"]
            self.assertEqual(parent["version"], replay["parent"])
            self.assertEqual(parent["parent"], "")
            self.assertFalse(set(parent["artifacts"]) & set(replay["artifacts"]))
            self.assertEqual(set(parent["artifacts"] + replay["artifacts"]), set(fixtures.artifacts()))
            self.assertNotIn("configuration_hash", json.dumps(display))
            self.assertNotIn("request_body", json.dumps(display))
        changed = _snapshot()
        changed["tables"]["investigations"]["records"][0]["key"] = "untrusted"
        with self.assertRaises(ValueError):
            compare.project(changed)

    def test_all_permitted_routes(self):
        for revision in census.REVISIONS:
            before, after = _snapshot(revision), _snapshot(revision, "15")
            compare.verify(before, copy.deepcopy(before), target=revision)
            compare.verify(before, after, target="15")
            compare.verify(after, copy.deepcopy(after), target="15")
            self.assertEqual(len(compare.project(after)["quarantine"]), int(revision == "15"))
            if revision != "15":
                with self.assertRaises(ValueError):
                    fixtures.validate(after)
                fixtures.validate(after, start=revision)

    def test_forbidden_routes_and_unexpected_population(self):
        for start, end, target in (
            ("15", "13", "13"), ("13", "14", "14"), ("14", "15", "15"),
            ("13", "15", "15"), ("14", "14", "15"), ("15", "15", "head"),
        ):
            with self.subTest(start=start, end=end, target=target), self.assertRaises(ValueError):
                compare.verify(_snapshot(start), _snapshot(end), target=target)

    def test_tampered_record_with_consistent_table_digest(self):
        original = _snapshot()
        # Includes wrong parent, changed quarantine/repair, altered binary blob,
        # planner bytes, event ordering, open provider ownership and role joins.
        for table in original["tables"]:
            changed = copy.deepcopy(original)
            records = changed["tables"][table]["records"]
            records[0]["sha256"] = "a" * 64
            changed["tables"][table] = census.summarize(records)
            with self.subTest(table=table):
                with self.assertRaises(ValueError):
                    compare.verify(original, changed, target="15")
                with self.assertRaises(ValueError):
                    fixtures.validate(changed)

    def test_duplicate_missing_and_excess(self):
        records = _snapshot()["tables"]["investigation_artifacts"]["records"]
        for malformed in (records[::-1], records + records[-1:], records * 180):
            with self.assertRaises(ValueError):
                census.summarize(malformed)
        for table in ("investigation_artifacts", "eda_repair_jobs", "planner_runtime_slots",
                      "alembic_version", "investigation_execution_links"):
            changed = _snapshot()
            changed["tables"][table] = census.summarize([])
            with self.assertRaises(ValueError):
                fixtures.validate(changed)
            with self.assertRaises(ValueError):
                compare.project(changed)
            with self.assertRaises(ValueError):
                compare.verify(_snapshot(), changed, target="15")

    def test_catalog_json_oid_representation(self):
        # pg_catalog.oid is rendered as a JSON string by json_build_object.
        database = {**_DB, "cluster": "1234567890123456789"}
        census._database(database)
        with self.assertRaises(ValueError):
            census._database({**database, "oid": 16384})

    def test_bad_catalog_and_identity(self):
        for key, value in (
            ("schema_sha256", census.SCHEMA_PINS["13"]), ("roles_sha256", "0" * 64),
            ("sequences", [{"name": "extra", "last_value": 1, "is_called": False}]),
            ("revision", "head"), ("database", {**_DB, "cluster": "654321"}),
            ("database", {**_DB, "oid": "12345"}), ("database", {**_DB, "encoding": "SQL_ASCII"}),
        ):
            with self.subTest(key=key), self.assertRaises(ValueError):
                compare.verify(_snapshot(), {**_snapshot(), key: value}, target="15")
        changed = _snapshot()
        changed["tables"]["unexpected"] = census.summarize([])
        with self.assertRaises(ValueError):
            census.check(changed)

    def test_no_untrusted_identifiers_or_side_effects(self):
        sql = Mock()
        for revision in ("13engineeringprojects", "15;", "head", ""):
            with self.assertRaises(ValueError):
                fixtures.seed(sql, revision)
            with self.assertRaises(ValueError):
                adopt.guard(sql, revision)
        sql.assert_not_called()
        invalid = {"database": _DB, "roles": [], "schema": [["relation", "rogue"]]}
        sql.return_value = json.dumps(invalid)
        with self.assertRaises(ValueError):
            census.census(sql)
        sql.assert_called_once_with(census.CATALOG_QUERY)
        self.assertIn("REPEATABLE READ READ ONLY", census.CATALOG_QUERY)

    def test_transaction_guard_bound_to_server_and_every_record(self):
        epoch = "1798765432.456789"
        with self.assertRaises(ValueError):
            adopt.transaction_guard_sql("15", database=_DB, epoch=epoch)
        with self.assertRaises(ValueError):
            adopt.transaction_guard_sql("13", database=_DB, epoch=epoch + "'")
        with self.assertRaises(ValueError):
            adopt.transaction_guard_sql("13", database={**_DB, "cluster": "'"}, epoch=epoch)
        for revision in ("13", "14"):
            guard = adopt.transaction_guard_sql(revision, database=_DB, epoch=epoch)
            self.assertIn("IN ACCESS EXCLUSIVE MODE NOWAIT", guard)
            self.assertIn("pg_postmaster_start_time()", guard)
            self.assertIn(epoch, guard)
            self.assertIn(census.SCHEMA_PINS[revision], guard)
            self.assertIn(census.ROLE_PIN, guard)
            for name, rows in fixtures.expected(revision, revision).items():
                self.assertIn("FROM public." + name + " t", guard)
                for row in rows:
                    self.assertIn(row["sha256"], guard)
        with patch.object(census, "census", return_value=_snapshot("15")):
            sql = Mock()
            adopt.guard(sql, "15")
            with self.assertRaises(ValueError):
                adopt.guard(sql, "13")
            sql.assert_not_called()
