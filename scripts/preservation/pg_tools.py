"""Static PostgreSQL tool expectations. No discovery, execution or authorization."""

import re
from collections.abc import Mapping
from types import MappingProxyType


PG_VERSION = "16.13"
ALPINE_IMAGE = "sha256:32ebb7185baf2c9d38f91684417d140c0745aeff5082dfbb62edb330c2af6197"
_NAMES = ("pg_controldata", "postgres", "pg_dump", "pg_restore", "initdb", "psql")
ALPINE_BIN = "/usr/local/bin"
ALPINE_TOOLS = MappingProxyType({name: f"{ALPINE_BIN}/{name}" for name in _NAMES})

# Reserved for a separately reviewed helper. No image or resolver is approved for it.
DEBIAN_BIN = "/usr/lib/postgresql/16/bin"
DEBIAN_TOOLS = MappingProxyType({name: f"{DEBIAN_BIN}/{name}" for name in _NAMES})


def resolve_source(image: str) -> Mapping[str, str]:
    """Return expected paths for the frozen source image without probing a host."""
    if type(image) is not str or image != ALPINE_IMAGE:
        raise ValueError("Unexpected PostgreSQL source image")
    return ALPINE_TOOLS


def validate_source_evidence(
    image: str,
    observed: list[dict[str, object]],
    *,
    trusted_sha256: dict[str, str],
) -> None:
    """Compare six observations with independently supplied pins for this image.

    The caller must authenticate the pins separately and preserve duplicate rows
    for checking. Version strings are exact output lines without line terminators.
    Agreement alone establishes neither installed identity nor permission to run.
    """
    tools = resolve_source(image)
    if (
        type(trusted_sha256) is not dict
        or any(type(name) is not str for name in trusted_sha256)
        or trusted_sha256.keys() != tools.keys()
        or any(
            type(pin) is not str or not re.fullmatch("[0-9a-f]{64}", pin)
            for pin in trusted_sha256.values()
        )
        or len(set(trusted_sha256.values())) != len(tools)
    ):
        raise ValueError("Expected one distinct SHA-256 pin per PostgreSQL tool")

    if type(observed) is not list or len(observed) != len(tools):
        raise ValueError("Incomplete or extra PostgreSQL tool observations")
    remaining = set(tools)
    for row in observed:
        if (
            type(row) is not dict
            or any(type(key) is not str for key in row)
            or row.keys() != {"name", "path", "executable", "version", "sha256"}
            or row["executable"] is not True
            or any(type(row[key]) is not str for key in ("path", "version", "sha256"))
        ):
            raise ValueError("Invalid PostgreSQL executable observation")
        name = row["name"]
        if type(name) is not str or name not in remaining:
            raise ValueError("Unknown or duplicate PostgreSQL tool")
        remaining.remove(name)
        if (
            row["path"] != tools[name]
            or row["version"] != f"{name} (PostgreSQL) {PG_VERSION}"
            or row["sha256"] != trusted_sha256[name]
        ):
            raise ValueError(f"PostgreSQL tool evidence differs for {name}")
