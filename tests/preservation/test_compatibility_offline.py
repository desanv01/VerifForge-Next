"""Synthetic compatibility checks only. No process, database or archive access."""

from hashlib import sha256

import pytest

from scripts.preservation import pg_tools
from scripts.preservation_offline import catalog7


IMAGE = "sha256:32ebb7185baf2c9d38f91684417d140c0745aeff5082dfbb62edb330c2af6197"
TOOLS = ("pg_controldata", "postgres", "pg_dump", "pg_restore", "initdb", "psql")
REVISION = "7bf054adapter"


@pytest.fixture
def evidence():
    pins = {name: sha256(f"fixture:{name}".encode()).hexdigest() for name in TOOLS}
    rows = [
        dict(name=name, path=f"/usr/local/bin/{name}", executable=True,
             version=f"{name} (PostgreSQL) 16.13", sha256=pins[name])
        for name in TOOLS
    ]
    return rows, pins


def test_exact_alpine_tools_and_separate_debian_paths(evidence):
    rows, pins = evidence
    source = pg_tools.resolve_source(IMAGE)
    assert source == {name: f"/usr/local/bin/{name}" for name in TOOLS}
    assert pg_tools.DEBIAN_TOOLS == {name: f"/usr/lib/postgresql/16/bin/{name}" for name in TOOLS}
    for paths in (source, pg_tools.DEBIAN_TOOLS):
        with pytest.raises(TypeError):
            paths["psql"] = "psql"
    pg_tools.validate_source_evidence(IMAGE, rows[::-1], trusted_sha256=pins)


@pytest.mark.parametrize("image", [
    "postgres:16.13-alpine", "postgres:16.13", IMAGE[7:], IMAGE[:-1] + "0",
    IMAGE.upper(), IMAGE + "\n", None,
])
def test_source_requires_exact_image_even_with_valid_observations(evidence, image):
    rows, pins = evidence
    with pytest.raises(ValueError):
        pg_tools.resolve_source(image)
    with pytest.raises(ValueError):
        pg_tools.validate_source_evidence(image, rows, trusted_sha256=pins)


@pytest.mark.parametrize("path", [
    "/usr/lib/postgresql/16/bin/pg_controldata", "/usr/bin/pg_controldata",
    "pg_controldata", "/usr/local/bin/../bin/pg_controldata", "/usr/local/bin/postgres",
])
def test_helper_path_or_alias_cannot_substitute_for_source(evidence, path):
    rows, pins = evidence
    rows[0]["path"] = path
    with pytest.raises(ValueError):
        pg_tools.validate_source_evidence(IMAGE, rows, trusted_sha256=pins)


@pytest.mark.parametrize("change", [
    {"executable": False}, {"executable": 1}, {"name": "pg_ctl"}, {"sha256": "a" * 64},
    {"version": "pg_controldata (PostgreSQL) 16.12"}, {"version": "postgres (PostgreSQL) 16.13"},
    {"version": "pg_controldata (PostgreSQL) 16.130"}, {"version": "16.13"},
    {"version": "pg_controldata (PostgreSQL) 16.13\n"}, {"trusted": True},
])
def test_forged_observation(evidence, change):
    rows, pins = evidence
    rows[0].update(change)
    with pytest.raises(ValueError):
        pg_tools.validate_source_evidence(IMAGE, rows, trusted_sha256=pins)


def test_digest_must_belong_to_the_named_executable(evidence):
    rows, pins = evidence
    pins["pg_dump"], pins["pg_restore"] = pins["pg_restore"], pins["pg_dump"]
    with pytest.raises(ValueError):
        pg_tools.validate_source_evidence(IMAGE, rows, trusted_sha256=pins)


def test_exactly_one_complete_observation_and_pin_per_tool(evidence):
    rows, pins = evidence
    incomplete = rows[0].copy()
    del incomplete["executable"]
    for wrong in (rows[1:], rows + rows[:1], [rows[1], *rows[1:]], [incomplete, *rows[1:]]):
        with pytest.raises(ValueError):
            pg_tools.validate_source_evidence(IMAGE, wrong, trusted_sha256=pins)
    for wrong in ({}, {**pins, "pg_ctl": "a" * 64}):
        with pytest.raises(ValueError):
            pg_tools.validate_source_evidence(IMAGE, rows, trusted_sha256=wrong)


@pytest.mark.parametrize("pin", ["a" * 63, "F" * 64, "g" * 64, "a" * 64 + "\n", None, "duplicate"])
def test_matching_observations_cannot_legitimize_malformed_pins(evidence, pin):
    rows, pins = evidence
    if pin == "duplicate":
        pin = pins["postgres"]
    pins["pg_controldata"] = rows[0]["sha256"] = pin
    with pytest.raises(ValueError):
        pg_tools.validate_source_evidence(IMAGE, rows, trusted_sha256=pins)


def test_revision_seven_projection_matches_migrations():
    profile = catalog7.expected_postgres()
    assert profile["revisions"] == [REVISION]
    assert profile["sequences"] == profile["unexpected"] == []
    tables = profile["tables"]
    assert {name: len(table["columns"]) for name, table in tables.items()} == {
        "alembic_version": 1, "contracts": 3, "projects": 4, "campaigns": 15, "attempts": 9,
        "run_events": 6, "dispatches": 3, "findings": 4, "replay_links": 4, "evidence_exports": 12,
    }
    assert tables["campaigns"]["columns"][-1] == {
        "name": "adapter_id", "type": "character varying(128)", "nullable": False,
        "default": "'rtl.fifo.v1'::character varying",
    }
    assert tables["replay_links"]["primary_key"] == ["campaign_id"]
    assert tables["replay_links"]["foreign_keys"] == [
        {"column": "campaign_id", "table": "campaigns", "target": "id"},
        {"column": "source_attempt_id", "table": "attempts", "target": "id"},
    ]
    assert {name: t["unique"] for name, t in tables.items() if t["unique"]} == {
        "campaigns": [["owner", "create_key"]], "run_events": [["campaign_id", "sequence"]],
        "findings": [["attempt_id"]], "replay_links": [["owner", "request_key"]],
        "evidence_exports": [["owner", "request_key"]],
    }
    assert {name: t["indexes"] for name, t in tables.items() if t["indexes"]} == {
        name: [{"name": f"ix_{name}_campaign_id", "columns": ["campaign_id"], "unique": False}]
        for name in ("attempts", "run_events", "findings")
    }
    catalog7.guard_postgres(profile)


@pytest.mark.parametrize("revisions", [
    [], [REVISION, REVISION], [REVISION, "6bf022evidence"], [7], ["7"], ["7bf054"],
    ["7bf054adapter "], ["7bf054ADAPTER"], ["c67f9c9f19e5"], ["6bf022evidence"],
    ["8u2experiments"], ["13engineeringprojects"],
    ["head"], REVISION, None,
])
def test_reject_unknown_truncated_or_ambiguous_revision(revisions):
    profile = catalog7.expected_postgres()
    profile["revisions"] = revisions
    with pytest.raises(ValueError):
        catalog7.guard_postgres(profile)


@pytest.mark.parametrize("path,value", [
    (("sequences",), ["campaigns_id_seq"]),
    (("unexpected",), ["trigger"]),
    (("tables", "experiments"), {}),
    (("tables", "alembic_version", "primary_key"), []),
    (("tables", "contracts", "columns", 1, "type"), "jsonb"),
    (("tables", "campaigns", "columns", 12, "type"), "timestamp without time zone"),
    (("tables", "campaigns", "columns", -1, "type"), "character varying(127)"),
    (("tables", "campaigns", "columns", -1, "nullable"), 0),
    (("tables", "campaigns", "columns", -1, "default"), None),
    (("tables", "campaigns", "columns", -1, "default"), "'rtl.fifo.v2'::character varying"),
    (("tables", "attempts", "columns", 5, "nullable"), False),
    (("tables", "replay_links", "primary_key"), ["source_attempt_id"]),
    (("tables", "replay_links", "foreign_keys", 1, "table"), "campaigns"),
    (("tables", "evidence_exports", "foreign_keys", 0, "target"), "lease"),
    (("tables", "run_events", "unique"), [["sequence", "campaign_id"]]),
    (("tables", "evidence_exports", "unique"), []),
    (("tables", "findings", "indexes", 0, "unique"), True),
    (("tables", "attempts", "indexes", 0, "columns"), ["lease"]),
    (("tables", "run_events", "indexes"), []),
])
def test_exact_marker_does_not_excuse_structural_drift(path, value):
    profile = catalog7.expected_postgres()
    target = profile
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    with pytest.raises(ValueError):
        catalog7.guard_postgres(profile)


def test_missing_table_and_duplicate_column_are_rejected():
    profile = catalog7.expected_postgres()
    del profile["tables"]["evidence_exports"]
    with pytest.raises(ValueError):
        catalog7.guard_postgres(profile)
    profile = catalog7.expected_postgres()
    columns = profile["tables"]["replay_links"]["columns"]
    columns[1] = columns[0].copy()
    with pytest.raises(ValueError):
        catalog7.guard_postgres(profile)
    catalog7.guard_postgres(catalog7.expected_postgres())
