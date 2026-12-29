"""Offline PostgreSQL 16 schema census regression. All definitions are literal fixtures."""
from hashlib import sha256
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
try:
    from daily import backup
    from daily.support import Hold
finally:
    sys.path.pop(0)


PREFIX = ("CREATE UNIQUE INDEX recovery_one_publication ON public.run_events USING btree "
          "(campaign_id, kind) WHERE ((kind)::text = ANY (")
SOURCE = (PREFIX + "(ARRAY['fifo.published'::character varying, 'attempt.interrupted'::character varying, "
          "'fifo.admitted'::character varying, 'fifo.export.requested'::character varying])::text[]))")
RESTORED = (PREFIX + "ARRAY[('fifo.published'::character varying)::text, "
            "('attempt.interrupted'::character varying)::text, ('fifo.admitted'::character varying)::text, "
            "('fifo.export.requested'::character varying)::text]))")


def fingerprint(definitions):
    return sha256(json.dumps(definitions, ensure_ascii=False).encode()).hexdigest()


def census(definitions, *, slug="recovery", studies=True, raw_hash=None):
    tables = list(backup._TABLES)
    if studies and slug == "recovery":
        tables.extend(["recovery_cases", "recovery_events"])
    response = dict(definitions=definitions, schema_sha256=raw_hash or fingerprint(definitions),
                    tables={name: {"rows": 0, "sha256": sha256(b"").hexdigest()} for name in tables}, sealed=True)
    ws = SimpleNamespace(profile=SimpleNamespace(slug=slug), sql=Mock(return_value=json.dumps(response)))
    return backup._census(ws, fifo_studies=studies)


def test_exact_restored_index_retains_the_source_fingerprint():
    assert backup._canonical_recovery_index(SOURCE) == SOURCE
    assert backup._canonical_recovery_index(RESTORED) == SOURCE
    source = census([["index", SOURCE]])
    assert len(source["tables"]) == 29
    assert source["schema_sha256"] == fingerprint([["index", SOURCE]])
    assert census([["index", RESTORED]]) == source


def test_raw_schema_must_match_before_canonicalization(monkeypatch):
    early = Mock(side_effect=AssertionError("raw fingerprint was not checked first"))
    monkeypatch.setattr(backup, "_canonical_recovery_index", early)
    with pytest.raises(Hold, match="Unexpected schema encoding"):
        census([["index", RESTORED]], raw_hash=fingerprint([["index", SOURCE]]))
    early.assert_not_called()


def test_rendering_exception_is_specific_to_recovery_index_rows():
    raw = [["index", RESTORED]]
    assert census(raw, slug="fifo")["schema_sha256"] == fingerprint(raw)
    assert census(raw, studies=False)["schema_sha256"] == fingerprint(raw)
    other = [["function", RESTORED]]
    assert census(other)["schema_sha256"] == fingerprint(other)


def test_changed_index_definitions_remain_distinct():
    for old, new in (
        ("UNIQUE ", ""), ("recovery_one_publication", "another_index"),
        ("public.run_events", "other.run_events"), ("campaign_id, kind", "kind, campaign_id"),
        ("fifo.published", "fifo.published.extra"), ("attempt.interrupted", "fifo.admitted"),
        ("character varying", "varchar"), ("WHERE", "WHERE true AND"), ("USING ", "USING  "),
    ):
        changed = RESTORED.replace(old, new, 1)
        assert changed != RESTORED
        assert backup._canonical_recovery_index(changed) == changed
        assert census([["index", changed]])["schema_sha256"] != fingerprint([["index", SOURCE]])
