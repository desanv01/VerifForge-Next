"""Enroll only the reviewed FIFO recording. Never load code from historical data."""
import os
from pathlib import Path
import re
import secrets
import sys

from .support import PACKET, ROOT, Hold, digest, local_path, read, require, verify_packet

# The controller runs with -I and no application environment. Resolve only the
# standard-library reader from this checkout, ahead of scripts/veriforge.py.
sys.path.insert(0, str(ROOT / "src"))
try:
    from veriforge.core import recorded_fifo as fifo
finally:
    sys.path.pop(0)

SOURCE = ROOT / ".coordination/integration/N4-browser-api-live-r10"


def freeze(source: Path = SOURCE) -> dict[str, bytes]:
    """Follow the accepted browser/API chain and rehash each original reference."""
    receipts = {}

    def receipt(name, expected):
        raw = fifo.read_leaf(source / name, expected)
        receipts[Path(name).name] = digest(raw)
        return fifo.decode(raw)

    accepted = receipt("MAIN-INDEPENDENT-ACCEPTANCE.json", fifo.ACCEPTANCE)
    roots = accepted["source_evidence_sha256"]
    browser = receipt("N4-BROWSER-API-RECEIPT.json", roots["N4-BROWSER-API-RECEIPT.json"])
    api = receipt("N4-API-RECEIPT.json", browser["api_receipt_sha256"])
    interaction = receipt("N4-BROWSER-INTERACTION.json", browser["interaction_sha256"])
    inputs = receipt("N4-READBACK-INPUT.json", api["input_sha256"])
    index = receipt("evidence/INVENTORY.json", api["evidence_inventory_sha256"])
    require(accepted["actual_combined_fifo_workbench_acceptance"] is True
            and accepted["trace_rows"] == inputs["cycles"] == 18
            and accepted["scope"] == browser["scope_sha256"] == api["scope_sha256"]
            and receipts["INVENTORY.json"] == fifo.INVENTORY
            and inputs["result_canonical_sha256"] == fifo.RESULT,
            "Historical FIFO acceptance differs.")

    def artifact(name):
        ref = index[name]
        raw = fifo.read_leaf(source / "evidence" / name, ref["sha256"], ref["bytes"])
        require(len(raw) == ref["bytes"], "Wrong FIFO artifact length.")
        return raw

    db = artifact("db-result.json")
    require(db == fifo.read_leaf(source / "DURABLE-RESULT.json", index["db-result.json"]["sha256"]),
            "The historical result copies differ.")
    result = fifo.decode(db)
    subject = {key: inputs[key] for key in fifo.SUBJECT}
    require(subject == {key: interaction[key] for key in fifo.SUBJECT}
            and len(set(subject.values())) == len(subject)
            and result["experiment_id"] == inputs["wire_experiment_id"]
            and result["identity"] == inputs["identity"] == interaction["identity"]
            and result["verdict"] == interaction["verdict"],
            "Recorded FIFO subject or evidence identity differs.")
    portable = interaction["portable_artifacts"]
    require(api["independent_downloads_verified"] == {
        ref["path"]: dict(artifact_id=ref["artifact_id"], bytes=ref["size_bytes"], sha256=ref["sha256"])
        for ref in portable
    } and portable == [{k: v for k, v in ref.items() if k != "media_type"} for ref in result["artifacts"]
                       if ref["path"] in api["independent_downloads_verified"]],
            "Historical portable evidence differs.")

    bodies = {"db-result.json": db, "result.json": artifact("artifacts/result.json")}
    omitted = []
    for ref in result["artifacts"]:
        name = ref["path"]
        # Verify ALL original references, but keep excluded bytes out of the pack.
        data = artifact("artifacts/" + name)
        require(len(data) == ref["size_bytes"] and digest(data) == ref["sha256"],
                "A referenced FIFO artifact differs from the accepted result.")
        if name in fifo.ARTIFACTS:
            bodies["checker.txt" if name == "checker.py" else name] = data
        else:
            omitted.append(ref["artifact_id"])
    require(bodies["stimulus.json"] == fifo.read_leaf(source / "N4-BROWSER-STIMULUS.json",
                                                      roots["N4-BROWSER-STIMULUS.json"])
            and browser["raw_response_pins"]["stimulus"] == dict(bytes=1313, sha256=fifo.STIMULUS, status=200),
            "Browser stimulus differs from the stored stimulus.")
    fifo.project(bodies, subject)
    manifest = fifo.canonical(dict(format=fifo.FORMAT, subject=subject, receipts=receipts,
                                   files={k: dict(bytes=len(v), sha256=digest(v)) for k, v in bodies.items()},
                                   omitted=sorted(omitted)))
    require(digest(manifest) == fifo.FIFO_SHA256, "Unexpected FIFO manifest. Enrollment refused.")
    return {**bodies, fifo.MANIFEST: manifest}


def verify_profile(folder, empty, fifo_sha256=None):
    """Validate the full packet directory, including directory names and empty profiles."""
    expected = set() if empty else set(PACKET)
    if fifo_sha256 is not None:
        require(not empty and fifo_sha256 == fifo.FIFO_SHA256, "Unknown FIFO enrollment.")
        expected.add("fifo")
    require(folder.is_dir() and folder.resolve(strict=True) == folder.absolute()
            and {p.name for p in folder.iterdir()} == expected, "Unexpected workspace packet inventory.")
    if not empty:
        verify_packet(folder)
    if fifo_sha256 is not None:
        try:
            fifo.load_fifo(folder / "fifo", fifo_sha256)
        except ValueError as exc:
            raise Hold("FIFO integrity check failed. Stop the workspace and review the recording.") from exc


def registration(state, release):
    require(not state["empty"] and release.get("fifo_sha256") == fifo.FIFO_SHA256,
            "Select a compatible installed reader and an existing STATUS workspace first.")
    return dict(format=fifo.FORMAT, workspace=state["id"], data_id=state["data_id"],
                release=release["head"], sha256=fifo.FIFO_SHA256)


def enrolled(state):
    if state.get("fifo") is None:
        return None
    require(state["fifo"] == registration(state, state["release"]), "Invalid recording registration.")
    return fifo.FIFO_SHA256


def compatible(home, current, release):
    """Use the snapshot's or previous workspace's recorded release, never a supplied tag."""
    head = release["head"]
    require(re.fullmatch("[0-9a-f]{40}", head)
            and read(home / "Installations" / (head + ".json")) == release
            and all(release[k] == current[k] for k in ("engine", "pg", "policy", "compose")),
            "Missing compatible installation. Review the original release, engine and storage policy.")
    return release


def _stopped(ws):
    require(ws.state["phase"] == "ready" and not ws.service("reader") and not ws.service("db")
            and set(ws.state["volumes"]) == {"data"} and not ws.state.get("pending_volume"),
            "Stop the verified workspace before changing the release or recordings.")
    ws.unused(ws.vol("data"))
    require(read(ws.control / "baseline.json") == ws.state["baseline"], "Stored baseline differs.")


def _select(ws, home, action):
    if action == "use-installed":
        return compatible(home, ws.release, read(home / "installed.json"))
    if action == "rollback-release":
        previous = ws.state.get("previous_release")
        require(previous, "No prior release registered for this workspace.")
        return compatible(home, ws.release, previous)
    return compatible(home, ws.release, ws.release)


def _identity(path):
    """A missing optional directory is recoverable. Never follow or move a link."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    require(local_path(path) == path and path.is_dir() and info.st_ino,
            "Cannot identify the recording directory.")
    return [info.st_dev, info.st_ino]


def _stage(directory, bodies):
    for name, raw in bodies.items():
        with (directory / name).open("xb") as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
    fifo.load_fifo(directory, fifo.FIFO_SHA256)


def _unfinished(ws, intent, outside):
    """Abort only a known interrupted write. Preserve its bytes outside the reader."""
    verify_profile(ws.root / "packet", False)
    identity = intent["directory_id"]
    require(_identity(outside) == identity, "Unknown staging directory. Preserve it for review.")
    if identity is not None:
        # Exclusive writes run in a fixed order. Only the final leaf may be short.
        bodies = freeze()
        names = {p.name for p in outside.iterdir()}
        ordered = list(bodies)[:len(names)]
        require(names == set(ordered), "Unexpected partial recording inventory. Preserve it for review.")
        for name in ordered:
            path = outside / name
            size = path.lstat().st_size
            raw = bodies[name]
            require(size == len(raw) or (name == ordered[-1] and size < len(raw)),
                    "Unexpected staged file length.")
            fifo.read_leaf(path, digest(raw[:size]), size)
        require(_identity(outside) == identity, "Staging directory changed during recovery.")
    return _commit(ws, "enrollment aborted", ws.release, None, outside.name if identity else None)


def _commit(ws, action, release, binding, archive=None):
    changes = dict(release=release, fifo=binding, recording_change=None, trusted=False,
                   access_expires=None, generation=None)
    if release != ws.release:
        changes["previous_release"] = ws.release
    if archive:
        changes["last_fifo_archive"] = archive
    ws.persist(**changes)
    ws.release = release
    return dict(state="review required", action=action, release=release["head"], fifo_sha256=enrolled(ws.state))


def change(ws, home, action):
    """Under the launcher lock, revoke authority before publishing any new profile."""
    _stopped(ws)
    release = _select(ws, home, action)
    ws.verify_base(release)
    pin = enrolled(ws.state)
    packet = ws.root / "packet"
    old = packet / "fifo"
    if action == "use-installed" or (action == "rollback-release" and not pin):
        verify_profile(packet, ws.state["empty"], pin)
        binding = registration(ws.state, release) if pin else None
        (ws.control / "session.json").unlink(missing_ok=True)
        return _commit(ws, action, release, binding)

    token = secrets.token_hex(16)
    outside = ws.root / (".fifo-" + token)
    require(_identity(outside) is None, "Recording staging location occupied.")
    if action == "enroll-fifo":
        require(not pin, "FIFO is already enrolled.")
        binding = registration(ws.state, release)
        verify_profile(packet, False)
        bodies = freeze()
        identity = None
    else:
        require(pin and action in ("withdraw-fifo", "rollback-release"), "No FIFO recording to withdraw.")
        # A corrupted recording may only be quarantined outside the packet. The
        # STATUS inputs and their surrounding inventory must still be intact.
        binding = None
        identity = _identity(old)
        verify_packet(packet)
        require({p.name for p in packet.iterdir()} == set(PACKET) | ({"fifo"} if identity else set()),
                "Unexpected packet entries. Preserve the workspace for review.")
    intent = dict(action=action, workspace=ws.owner, data_id=ws.state["data_id"], token=token,
                  before=ws.state.get("fifo"), after=binding, original=ws.release, release=release,
                  directory_id=identity, phase="staging" if action == "enroll-fifo" else "rename")
    (ws.control / "session.json").unlink(missing_ok=True)
    ws.persist(recording_change=intent, trusted=False, access_expires=None, generation=None)
    if action == "enroll-fifo":
        # Reserve the exact name before mkdir and bind its birth before writing.
        # A crash between these two steps never licenses adoption by name.
        outside.mkdir(exist_ok=False)
        identity = _identity(outside)
        require(identity, "Missing new staging directory.")
        intent = dict(intent, directory_id=identity)
        ws.persist(recording_change=intent)
        _stage(outside, bodies)
        ws.persist(recording_change=dict(intent, phase="rename"))
    return resume(ws, home)


def resume(ws, home):
    """Preserve unfinished staging or complete the registered rename after interruption."""
    _stopped(ws)
    state = ws.state
    intent = state["recording_change"]
    action, token = intent["action"], intent["token"]
    require(action in ("enroll-fifo", "withdraw-fifo", "rollback-release")
            and re.fullmatch("[0-9a-f]{32}", token) and not state["trusted"]
            and (intent["workspace"], intent["data_id"]) == (ws.owner, state["data_id"])
            and intent["original"] == ws.release and intent["before"] == state.get("fifo"),
            "Recording change no longer matches this workspace.")
    release = _select(ws, home, action)
    adding = action == "enroll-fifo"
    binding = registration(state, release) if adding else None
    require(intent["release"] == release and intent["after"] == binding
            and bool(enrolled(state)) != adding, "Recording change or release differs.")
    ws.verify_base(release)
    packet = ws.root / "packet"
    verify_packet(packet)
    outside = ws.root / (".fifo-" + token)
    phase = intent.get("phase", "rename")  # Earlier intents were only recorded after staging.
    if adding and phase == "staging":
        return _unfinished(ws, intent, outside)
    require(phase == "rename", "Unexpected recording change phase.")
    source, target = (outside, packet / "fifo") if adding else (packet / "fifo", outside)
    identity = intent["directory_id"]
    if identity is None:
        require(not adding and _identity(source) is None and _identity(target) is None,
                "Unexpected recording appeared.")
    else:
        if _identity(source) == identity:
            require(_identity(target) is None, "Recording destination occupied. Preserve both copies.")
            if adding:
                verify_profile(packet, False)
                fifo.load_fifo(source, fifo.FIFO_SHA256)
            # Windows rename refuses an occupied target. No merges or deletion.
            source.rename(target)
        require(_identity(source) is None and _identity(target) == identity,
                "Uncertain recording move. Preserve both locations for review.")
    verify_profile(packet, False, fifo.FIFO_SHA256 if adding else None)
    return _commit(ws, action, release, binding, outside.name if not adding and identity else None)
