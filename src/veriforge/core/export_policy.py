"""Private STATUS export policy. The host owns pins and the current approval."""
import asyncio
from dataclasses import dataclass
from time import time_ns
import re
from uuid import UUID

ROLE_SUFFIXES = {
    "local_program": (".firmware.elf", ".firmware.bin"),
    "local_checker_result": (".independent-checker-result",),
    "local_observation": (".observation.json",),
    "local_preparation": (".candidate.diff",),
}
BODY_DEADLINE_SECONDS = 1.0


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def pin(value):
    return type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def token(value):
    return type(value) is str and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", value) is not None


def is_uuid(value):
    if type(value) is not str or len(value) != 36:
        return False
    try:
        return str(UUID(value)) == value
    except ValueError:
        return False


@dataclass(frozen=True)
class ExportMember:
    artifact_id: str
    sha256: str
    role: str

    def __post_init__(self):
        require(token(self.artifact_id) and pin(self.sha256) and type(self.role) is str
                and self.role in ROLE_SUFFIXES and self.artifact_id.endswith(ROLE_SUFFIXES[self.role]),
                "invalid portable member")


@dataclass(frozen=True)
class ExportApproval:
    investigation_id: str
    version_id: str
    project: str
    revision: str
    content_sha256: str
    report_sha256: str
    review_sha256: str
    projection_entry_sha256: str
    approved_unix_ns: int
    expires_unix_ns: int
    artifact_count: int
    members: tuple[ExportMember, ...]

    def __post_init__(self):
        require(is_uuid(self.investigation_id) and is_uuid(self.version_id)
                and self.investigation_id != self.version_id, "invalid approved investigation/version IDs")
        require(token(self.project) and token(self.revision)
                and all(map(pin, (self.content_sha256, self.report_sha256,
                                  self.review_sha256, self.projection_entry_sha256))),
                "invalid reviewed STATUS identity")
        require(type(self.approved_unix_ns) is int and type(self.expires_unix_ns) is int
                and 0 < self.expires_unix_ns - self.approved_unix_ns <= 3_600_000_000_000,
                "invalid release validity window")
        require(type(self.artifact_count) is int and 1 <= self.artifact_count <= 256
                and type(self.members) is tuple and 1 <= len(self.members) <= min(32, self.artifact_count)
                and all(type(m) is ExportMember for m in self.members)
                and len({m.artifact_id for m in self.members}) == len(self.members),
                "invalid release selection")

    def matches_version(self, investigation_id, version_id):
        return (investigation_id, version_id) == (self.investigation_id, self.version_id)

    def check_current(self, still_approved):
        require(self.approved_unix_ns <= time_ns() < self.expires_unix_ns
                and still_approved(self) is True
                and self.approved_unix_ns <= time_ns() < self.expires_unix_ns,
                "STATUS export is not currently approved")


async def accepts_empty_request(approval, investigation_id, version_id, scope, receive):
    """Reject malformed framing even if a server would expose an empty decoded body."""
    if not approval.matches_version(investigation_id, version_id) or scope.get("query_string") != b"":
        return False
    length_seen = False
    for name, value in scope.get("headers", ()):
        name = name.lower()
        if name in (b"transfer-encoding", b"trailer", b"expect"):
            return False
        if name == b"content-length":
            if length_seen or value != b"0":
                return False
            length_seen = True
    try:
        async with asyncio.timeout(BODY_DEADLINE_SECONDS):
            frame = await receive()
    except TimeoutError:
        return False
    if type(frame) is not dict or frame.get("type") != "http.request":
        return False
    body = frame.get("body", b"")
    return type(body) is bytes and not body and frame.get("more_body", False) is False
