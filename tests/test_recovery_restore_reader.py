"""Recovery reader admission with synthetic manifests and no installation or service access."""
from contextlib import nullcontext
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
try:
    from daily.support import Hold
    from execution import recovery
finally:
    sys.path.pop(0)


PRIOR_HEAD = "78fc8adadc3fdd8ac2c48dbd0f84495b7086b02f"
PRIOR_PIN = "06a41395fbf59a2e9d5acf47e1c44c07e582a2fdc7d02e4c859dea2f7474a5bf"
BACKUP = "scripts/daily/backup.py"
READER = "scripts/execution/recovery.py"
OTHER = "scripts/veriforge.py"


@pytest.fixture
def releases(monkeypatch):
    prior = dict(profile="recovery", head=PRIOR_HEAD, engine="synthetic", pg="pg", compose="compose",
                 policy="policy", controller={READER: "a"*64, BACKUP: "b"*64, OTHER: "c"*64})
    # Only the exact synthetic prior manifest stands in for the separately verified pin.
    pinned = json.dumps(prior["controller"], sort_keys=True).encode()
    monkeypatch.setattr(recovery, "digest", lambda raw: PRIOR_PIN if raw == pinned else sha256(raw).hexdigest())
    current = dict(prior, head="d"*40, controller={READER: "d"*64, BACKUP: "e"*64, OTHER: "c"*64})
    actual = current["controller"].copy()
    monkeypatch.setattr(recovery.decisions, "controller_inputs", lambda: actual.copy())
    registry = recovery.RECOVERY.storage / "Installations"
    entries = {registry / (release["head"] + ".json"): deepcopy(release) for release in (prior, current)}
    entries[recovery.RECOVERY.installed] = current

    def read(path):
        if path not in entries:
            raise Hold("Missing synthetic registration")
        return deepcopy(entries[path])

    monkeypatch.setattr(recovery, "read", Mock(side_effect=read))
    return SimpleNamespace(prior=prior, current=current, actual=actual, entries=entries, registry=registry)


def test_reviewed_reader_covers_every_source_and_rejects_a_changed_set():
    root = Path(__file__).resolve().parents[1]
    paths = [root / OTHER]
    for directory in ("daily", "execution", "guided"):
        paths.extend((root / "scripts" / directory).rglob("*.py"))
    files = {p.relative_to(root).as_posix(): sha256(p.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
             for p in paths}
    assert recovery._reader_matches(files)
    for name in (READER, BACKUP, "scripts/execution/vivado_host.py"):
        assert not recovery._reader_matches({**files, name: "0" * 64})
    assert not recovery._reader_matches({**files, "scripts/extra.py": "b" * 64})


def test_matching_controller_and_exact_older_reader(releases):
    recovery._verify_controller(releases.current, "enable")
    recovery.read.assert_not_called()
    for action in ("history", "restore"):
        recovery._verify_controller(releases.prior, action)
    assert releases.prior["controller"][BACKUP] == "b"*64


def test_older_release_has_no_compute_or_decision_authority(releases):
    for action in ("enable", "arm", "authorize", "reconcile", "seal", "backup", "control", "drill", "observe"):
        with pytest.raises(Hold):
            recovery._verify_controller(releases.prior, action)
    recovery.read.assert_not_called()


def test_changed_producer_or_reader_registration_blocks_history(releases):
    old, current = releases.prior, releases.current
    for change in (dict(head="0"*40), dict(profile="fifo"), dict(controller={**old["controller"], READER: "1"*64})):
        with pytest.raises(Hold):
            recovery._verify_controller({**old, **change}, "history")
    for key in ("engine", "pg", "compose", "policy", "profile"):
        with pytest.raises(Hold):
            recovery._verify_controller({**old, key: "changed"}, "restore")
    for bad_head in ("BAD", "F"*40, PRIOR_HEAD):
        releases.entries[recovery.RECOVERY.installed] = {**current, "head": bad_head}
        with pytest.raises(Hold):
            recovery._verify_controller(old, "history")
    releases.entries[recovery.RECOVERY.installed] = current
    registration = releases.registry / (current["head"] + ".json")
    releases.entries[registration]["engine"] = "changed"
    with pytest.raises(Hold):
        recovery._verify_controller(old, "history")
    del releases.entries[registration]
    with pytest.raises(Hold):
        recovery._verify_controller(old, "restore")


@pytest.mark.parametrize("change", ["unregistered", "extra", "missing", "third_change", "only_backup", "only_reader"])
def test_only_exact_two_file_delta_is_admitted(releases, change):
    actual = releases.actual
    if change == "extra":
        actual["scripts/extra.py"] = "1"*64
    elif change == "missing":
        del actual[OTHER]
    elif change in ("unregistered", "third_change"):
        actual[OTHER] = "2"*64
    else:
        unchanged = READER if change == "only_backup" else BACKUP
        actual[unchanged] = releases.prior["controller"][unchanged]
    if change != "unregistered":
        # Even a matching registration cannot expand the allowed file set.
        releases.current["controller"] = actual.copy()
        releases.entries[releases.registry / (releases.current["head"] + ".json")] = deepcopy(releases.current)
    with pytest.raises(Hold):
        recovery._verify_controller(releases.prior, "restore")


@pytest.fixture
def restore(releases, monkeypatch):
    args = SimpleNamespace(online=False, packet=None, json=False, workspace=recovery.PARENT / "Test",
                           snapshot=Path("synthetic-snapshot"))
    ws = SimpleNamespace(state={}, stop=Mock(), open=Mock())
    monkeypatch.setattr(recovery, "local_path", lambda path: path)
    monkeypatch.setattr(recovery, "exclusive", lambda *args, **kwargs: nullcontext())
    monkeypatch.setattr(recovery, "engine", lambda: "synthetic")
    monkeypatch.setattr(recovery, "snapshot_info", Mock(return_value=({"release": releases.prior}, None)))
    monkeypatch.setattr(recovery, "create", Mock(return_value=ws))
    monkeypatch.setattr(recovery, "setup", Mock(side_effect=Hold("Synthetic schema refusal")))
    monkeypatch.setattr(recovery.Runtime, "stop", Mock())
    return args, ws


def test_changed_origin_registration_blocks_restore_before_creation(releases, restore):
    args, _ = restore
    releases.entries[releases.registry / (PRIOR_HEAD + ".json")]["policy"] = "changed"
    with pytest.raises(Hold, match="original release"):
        recovery.perform(args, "restore")
    recovery.create.assert_not_called()
    recovery.setup.assert_not_called()
    recovery.Runtime.stop.assert_not_called()


@pytest.mark.parametrize("phase,roles,stop_db", [
    ("initialized", ("db",), True), ("schema", ("db",), True),
    ("initialized", ("db", "api"), False), ("schema", ("db", "worker"), False),
    ("schema", ("worker",), False), ("creating", ("db",), False),
])
def test_refused_restore_only_stops_the_unadmitted_database(restore, phase, roles, stop_db):
    args, ws = restore
    ws.state.update(phase=phase, services=dict.fromkeys(roles))
    with pytest.raises(Hold, match="Synthetic schema refusal"):
        recovery.perform(args, "restore")
    recovery.create.assert_called_once_with(args.workspace, "synthetic", args.snapshot, recovery.RECOVERY, rehearsal=False)
    recovery.setup.assert_called_once_with(ws)
    if stop_db:
        recovery.Runtime.stop.assert_called_once_with(ws)
    else:
        recovery.Runtime.stop.assert_not_called()
    ws.stop.assert_not_called()
    ws.open.assert_not_called()
