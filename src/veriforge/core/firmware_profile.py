"""The reviewed launch, job budget and direct ancestry of a firmware study."""
import os
import re
from uuid import UUID

from veriforge.firmware import study
from veriforge.rtl.runner import digest, encoded

JOB_SECONDS = {"reproduce": 420, "validate": 960}
SETTLE_SECONDS = 60
ORDER = {"reproduce": ("control", "bad"),
         "validate": ("bad-recompile", "candidate", "bad-replay", "candidate-recompile", "candidate-replay")}
CASES = ORDER["reproduce"] + ORDER["validate"]
PARENT_FIELDS = ("job_id", "version_id", "attempt_id", "report_sha256")
SUCCESS = {"reproduce": "reproduced", "validate": "eligible"}


def _pin(key, pattern):
    value = os.getenv(key, "")
    if not re.fullmatch(pattern, value):
        raise RuntimeError("Missing installed Firmware MMIO release pin")
    return value


def release_id():
    return _pin("VF_FIRMWARE_RELEASE", "sha256:[a-f0-9]{64}")


def app_release():
    return _pin("VF_FIRMWARE_APP", "[a-f0-9]{40}")


def binding(launch):
    return dict(workspace_id=launch["workspace_id"], generation=launch["generation"],
                release_id=release_id(), app_release=app_release())


def valid(key):
    try:
        return type(key) is str and str(UUID(key, version=4)) == key
    except ValueError:
        return False


def parent(job):
    fields = {key: job["parent_" + key] for key in PARENT_FIELDS}
    if job["operation"] == "reproduce":
        if any(v is not None for v in fields.values()):
            raise ValueError("Unexpected parent")
        return None
    if (job["operation"] != "validate" or fields["job_id"] == job["id"]
            or not all(valid(fields[k]) for k in PARENT_FIELDS[:-1])
            or not re.fullmatch("[0-9a-f]{64}", fields["report_sha256"])):
        raise ValueError("Invalid parent")
    return fields


def _plan(origin, revision, operation, predecessor, inputs):
    if (inputs["schema_version"] != "firmware.study.v1"
            or tuple(item["case"] for item in inputs["cases"]) != CASES):
        raise ValueError("Unsupported firmware profile")
    return dict(**origin, revision=revision, operation=operation, parent=predecessor,
                case_order=list(ORDER[operation]), job_seconds=JOB_SECONDS[operation],
                settle_seconds=SETTLE_SECONDS, profile=inputs)


def reviewed(launch, revision, operation="reproduce", predecessor=None):
    return _plan(binding(launch), revision, operation, predecessor, study.profile())


def direct_parent(name, predecessor, candidate):
    if name in ORDER["reproduce"]:
        return None
    if name in ORDER["validate"][:3]:
        return predecessor["attempt_id"]
    return candidate


def verify(job, slots, *, installed=False):
    """Reconstruct approval from the producing release, even after a compatible UI upgrade."""
    origin = {key: job[key] for key in ("workspace_id", "generation", "release_id", "app_release")}
    predecessor = parent(job)
    body = _plan(origin, job["ordinal"] - 1, job["operation"], predecessor, job["profile"])
    ids = [item[key] for item in slots for key in ("campaign_id", "attempt_id")]
    if (not valid(job["id"]) or digest(encoded(body)) != job["preview_sha256"]
            or job["deadline"] != job["created_at"] + body["job_seconds"]
            or [item["name"] for item in slots] != body["case_order"]
            or not all(map(valid, ids)) or len(set(ids)) != len(ids)
            or (predecessor and predecessor["attempt_id"] in ids)
            or (installed and encoded(job["profile"]) != encoded(study.profile()))):
        raise ValueError("Study input differs from approval")
    for n, item in enumerate(slots, 1):
        expected = direct_parent(item["name"], predecessor, slots[1]["attempt_id"])
        if item["ordinal"] != n or item["job_id"] != job["id"] or item["parent_attempt_id"] != expected:
            raise ValueError("Study case association differs")


def active(launch):
    from . import firmware_runtime
    try:
        return launch["compute"] is True and firmware_runtime.current() == launch
    except (OSError, ValueError, RuntimeError):
        return False
