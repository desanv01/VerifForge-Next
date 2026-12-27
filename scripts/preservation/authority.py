"""Stage-specific approval capabilities held by the local engine owner."""

import secrets
import time
from uuid import uuid4

from .journal import digest, require, timestamp


PREVIEW_SECONDS = 120
STAGES = {
    "capture": (600, "Capture the stopped rehearsal cluster and its artifacts."),
    "restore": (600, "Restore a new verification copy A and compare it with the expected history."),
    "clone": (600, "Create a separate copy B from the sealed input and compare it with A."),
    "verify": (600, "Verify existing 15edarepairjobs on B without migrations."),
    "recover": (1200, "Back up B and restore to a fresh copy C for comparison."),
    "publish": (600, "Register read-only rehearsal history and verified downloads."),
}
MIGRATIONS = {
    "13": "Apply 14u3repairjobs then 15edarepairjobs to B. Add three empty tables.",
    "14": "Apply 15edarepairjobs to B. Add one empty table.",
}


def proof(grant, code):
    """Only a one-use proof crosses the IPC boundary. Never persist this value."""
    return digest({"grantDigest": digest(grant), "approval": code})


class Authority:
    """One serialized broker. The browser process cannot select the operation or pins."""

    def __init__(self, identity, flow, announce):
        run, revision, release = identity
        self.identity = dict(runId=run, revision=revision, release=release)
        self.flow = flow
        self.announce = announce
        self.generation = 0
        self.pending = self.authorized = None
        self.held = False

    def revoke(self):
        self.pending = None

    def _inputs(self):
        flow = self.flow
        require(not self.held and flow and len(flow.done) < len(flow.steps))
        info = flow.availability()
        require(info["ready"] is True)
        return {"stage": flow.steps[len(flow.done)], "generation": self.generation,
                **self.identity, **{key: info[key] for key in ("source", "destination", "pin")}}

    def preview(self, stage, generation):
        self.revoke()
        inputs = self._inputs()
        require(not self.authorized and stage == inputs["stage"] and type(generation) is int
                and generation == self.generation)
        if stage == "migrate":
            budget, change = 300, MIGRATIONS[self.identity["revision"]]
        else:
            budget, change = STAGES[stage]
        self.until = time.monotonic() + PREVIEW_SECONDS
        self.expires = time.time() + PREVIEW_SECONDS
        self.prior = self.flow.tip
        grant = {
            **inputs, "previewId": secrets.token_urlsafe(24), "operationId": str(uuid4()),
            "expiresAt": timestamp(self.expires), "budgetSeconds": budget,
            "changes": [change], "cleanup": "Stop temporary processes. Retain snapshots, copies and evidence.",
        }
        code = secrets.token_urlsafe(16)
        self.pending = grant, proof(grant, code)
        self.announce(f"Preview {stage} generation {generation} operation {grant['operationId']}")
        self.announce(f"Read {inputs['source']} | destination {inputs['destination']} | pin {inputs['pin']}")
        self.announce(f"{change} Budget {budget}s. Expires {grant['expiresAt']}")
        self.announce(f"Preview SHA-256 {digest(grant)}")
        self.announce(f"Approve {stage} {code}")
        return grant

    def _current(self, grant):
        inputs = self._inputs()
        return (self.prior == self.flow.tip and all(grant[k] == v for k, v in inputs.items())
                and time.monotonic() < self.until and time.time() < self.expires)

    def approve(self, operation, fingerprint, supplied):
        if self.pending is None:
            return False
        grant, expected = self.pending
        if (operation != grant["operationId"] or fingerprint != digest(grant)
                or not isinstance(supplied, str) or not supplied.isascii()
                or not secrets.compare_digest(supplied, expected)):
            return False
        self.pending = None
        if not self._current(grant):
            return False
        # Single-use, durable parent-side consumption precedes the child's journal
        # admission. Failure of either record must leave execution disabled.
        self.flow.save(grant["stage"] + "-approval", {
            "grant": grant, "grantDigest": fingerprint, "previous": self.prior, "consumedAt": timestamp(),
        })
        self.authorized = grant
        return True

    def start(self, stage, operation, fingerprint):
        grant, self.authorized = self.authorized, None
        require(grant and operation == grant["operationId"] and stage == grant["stage"]
                and fingerprint == digest(grant) and self._current(grant))
        self.held = True
        self.deadline = time.monotonic() + grant["budgetSeconds"]
        self.generation += 1  # Durable admission in the review journal.

    def progress(self):
        self.generation += 1

    def complete(self):
        self.generation += 1
        self.held = False


class MigrationInterrupted(Exception):
    def __init__(self, outcome, checks):
        self.outcome = outcome
        self.checks = checks
        super().__init__("Interrupted migration")
