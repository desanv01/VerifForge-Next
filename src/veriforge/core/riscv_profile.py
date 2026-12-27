"""Trusted launch identity and the fixed, reviewable four-case input."""
import os
import re

from veriforge.riscv import study
from veriforge.rtl.runner import digest, encoded

JOB_SECONDS = 600
SETTLE_SECONDS = 60
CASES = ("control", "mutant", "control-replay", "control-saved-replay")


def _pin(key, pattern):
    value = os.getenv(key, "")
    if not re.fullmatch(pattern, value):
        raise RuntimeError("Missing installed RISC-V release pin")
    return value


def release_id():
    return _pin("VF_RISCV_RELEASE", "sha256:[a-f0-9]{64}")


def app_release():
    return _pin("VF_RISCV_APP", "[a-f0-9]{40}")


def binding(launch):
    return dict(workspace_id=launch["workspace_id"], generation=launch["generation"],
                release_id=release_id(), app_release=app_release())


def reviewed(launch, revision):
    profile = study.profile()
    if (profile["schema_version"] != "riscv.study.v1"
            or tuple(item["case"] for item in profile["cases"]) != CASES):
        raise RuntimeError("Unsupported RISC-V installation")
    return dict(**binding(launch), revision=revision, profile=profile)


def verify(job, slots, *, installed=False):
    """Reconstruct approval and links instead of trusting queue data or summaries."""
    from uuid import UUID

    def valid(key):
        return str(UUID(key, version=4)) == key

    body = {key: job[key] for key in ("workspace_id", "generation", "release_id", "app_release", "profile")}
    body["revision"] = job["ordinal"] - 1
    if (not valid(job["id"]) or digest(encoded(body)) != job["preview_sha256"]
            or job["deadline"] != job["created_at"] + JOB_SECONDS
            or tuple(item["name"] for item in slots) != CASES
            or len({item[key] for item in slots for key in ("campaign_id", "attempt_id")}) != 8
            or (installed and encoded(job["profile"]) != encoded(study.profile()))):
        raise ValueError("Study input differs from approval")
    for n, item in enumerate(slots, 1):
        if (item["ordinal"] != n or item["job_id"] != job["id"]
                or not valid(item["campaign_id"]) or not valid(item["attempt_id"])
                or item["parent_attempt_id"] != (slots[0]["attempt_id"] if n > 2 else None)):
            raise ValueError("Study case association differs")


def active(launch):
    from . import riscv_runtime
    try:
        return launch["compute"] is True and riscv_runtime.current() == launch
    except (OSError, ValueError, RuntimeError):
        return False
