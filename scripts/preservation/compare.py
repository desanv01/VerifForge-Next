"""Compare independently witnessed rehearsal histories and additive migrations."""

from . import census, fixtures


def verify(before: dict, after: dict, *, target: str) -> None:
    """Allow equality or a reviewed additive upgrade to 15 on a physical copy."""
    origin = fixtures.origin(before)
    fixtures.validate(before, start=origin)
    census.check(after)
    if target != after["revision"] or target not in (before["revision"], "15"):
        raise census.EvidenceMismatch("Unexpected adoption route")
    if before["database"] != after["database"]:
        raise census.EvidenceMismatch("Physical database identity changed")
    for name, table in before["tables"].items():
        if name == "alembic_version" and before["revision"] != target:
            continue
        if after["tables"][name] != table:
            raise census.EvidenceMismatch(f"History changed in {name}")
    for name in after["tables"].keys() - before["tables"].keys():
        if after["tables"][name]["rows"] != 0:
            raise census.EvidenceMismatch(f"New table is populated in {name}")
    fixtures.validate(after, start=origin)


def project(snapshot: dict) -> dict:
    """Never expose model bodies, role settings, filesystem inputs or ticket data."""
    origin = fixtures.origin(snapshot)
    fixtures.validate(snapshot, start=origin)
    return {
        "tables": [
            {"name": name, "rows": table["rows"], "sha256": table["sha256"]}
            for name, table in sorted(snapshot["tables"].items())
        ],
        "investigations": fixtures.history(),
        "quarantine": [
            {"id": row["key"], "reason": "Retained completion is quarantined. Execution unavailable."}
            for row in snapshot["tables"].get("eda_repair_jobs", {}).get("records", [])
        ],
    }
