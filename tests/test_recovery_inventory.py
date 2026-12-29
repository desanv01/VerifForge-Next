"""Synthetic Docker inventory only. No engine, SQL connection or subprocess."""
import json
from pathlib import Path, PureWindowsPath
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
try:
    from daily.support import Hold
    from execution import recovery_observer as observer
finally:
    sys.path.pop(0)


IDS = [f"{i:064x}" for i in range(1, 580)]


@pytest.fixture
def inventory(monkeypatch):
    mounts = {key: [] for key in IDS}
    batches = []
    listings = [IDS, list(reversed(IDS))]

    def cli(*args, limit):
        if args == ("ps", "-aq", "--no-trunc"):
            return "\n".join(listings.pop(0))
        assert args[:5] == ("inspect", "--type", "container", "--format", "{{.Id}}|{{json .Mounts}}")
        batch = args[5:]
        assert 0 < len(batch) <= 96
        batches.append(batch)
        # Do not assume inspect returns the same order as the request.
        return "\n".join(f"{key}|{json.dumps(mounts[key])}" for key in reversed(batch))

    monkeypatch.setattr(observer, "cli", cli)
    monkeypatch.setattr(observer, "engine", lambda: "test-engine")
    services = {name: {"id": key} for name, key in zip(("db", "api", "worker", "simulator", "broker"), IDS)}
    expected = {"vf-data": [IDS[0]], "vf-socket": IDS[:3],
                "vf-broker": [IDS[2], IDS[4]], "vf-rpc": IDS[2:4]}
    for volume, consumers in expected.items():
        for key in consumers:
            mounts[key].append({"Type": "volume", "Name": volume})
    mounts[IDS[-1]] = [{"Type": "volume", "Name": "other"}, {"Type": "bind", "Source": "C:/Drill2"}]
    ws = SimpleNamespace(
        root=PureWindowsPath("C:/Drill"), record=PureWindowsPath("C:/Registry/study.json"), owner="d" * 32,
        release={"engine": "test-engine"}, sql=Mock(return_value="cluster|oid|start"), vol=lambda key: "vf-" + key,
        state=dict(services=services, volumes={k: {} for k in ("data", "socket", "broker", "rpc")},
                   cluster="cluster", oid="oid", server_start="start"),
    )
    return SimpleNamespace(ws=ws, mounts=mounts, batches=batches, listings=listings, expected=expected)


def test_windows_large_host_accounts_for_every_container_in_bounded_batches(inventory):
    assert len(" ".join(IDS)) > 32767
    assert observer.isolation(inventory.ws) == inventory.expected
    assert not inventory.listings
    assert sorted(key for batch in inventory.batches for key in batch) == IDS


@pytest.mark.parametrize("fault", ["missing", "duplicate", "foreign", "earlier_batch"])
def test_rejects_unaccounted_inspect_results_even_in_a_later_batch(inventory, monkeypatch, fault):
    inspect = observer.cli

    def malformed(*args, **kwargs):
        lines = inspect(*args, **kwargs).splitlines()
        if len(inventory.batches) == 2:
            if fault == "missing":
                lines.pop()
            elif fault == "duplicate":
                lines.append(lines[0])
            else:
                key = IDS[0] if fault == "earlier_batch" else "f" * 64
                lines[-1] = key + "|[]"
        return "\n".join(lines)

    monkeypatch.setattr(observer, "cli", malformed)
    with pytest.raises(Hold):
        list(observer.attachments(IDS))
    assert len(inventory.batches) == 2


@pytest.mark.parametrize("ids", [[], IDS + IDS[:1], [IDS[0][:12]], ["g" * 64]])
def test_rejects_ambiguous_input_before_inspection(inventory, ids):
    with pytest.raises(Hold):
        list(observer.attachments(ids))
    assert not inventory.batches


@pytest.mark.parametrize("mount", [
    {"Type": "volume", "Name": "vf-data"},
    {"Type": "volume", "Name": "vf-broker"},
    {"Type": "bind", "Source": "/run/desktop/mnt/host/c/drill/evidence"},
    {"Type": "bind", "Source": "/host_mnt/c/registry"},
])
def test_foreign_consumer_in_last_batch_blocks_isolation(inventory, mount):
    inventory.mounts[IDS[-1]].append(mount)
    with pytest.raises(Hold, match="volume attachment|Unrelated access"):
        observer.isolation(inventory.ws)
    assert tuple(IDS[-3:]) in inventory.batches


def test_changed_host_inventory_blocks_isolation(inventory):
    inventory.listings[-1].pop()
    with pytest.raises(Hold, match="inventory changed"):
        observer.isolation(inventory.ws)


@pytest.mark.parametrize("mount", [
    {"Type": "bind"}, {"Type": "bind", "Source": ""}, {"Type": "bind", "Source": None},
    {"Type": "volume"}, {"Type": "volume", "Name": ""}, {"Type": "volume", "Name": None},
    {"Type": "bind", "Source": "  "}, {"Type": "volume", "Name": "  "},
])
def test_unidentified_mount_blocks_inspection(inventory, mount):
    inventory.mounts[IDS[-1]] = [mount]
    with pytest.raises(Hold):
        list(observer.attachments([IDS[-1]]))


@pytest.mark.parametrize("wall,monotonic", [(29.5, 29.5), (30, 30), (31, 31), (1, 30), (30, 1), (-1, 1)])
def test_sample_age_includes_inventory_scan(inventory, monkeypatch, wall, monotonic):
    ws = inventory.ws
    ws.state["generation"] = "e" * 32
    ws.release["versions"] = {"app": "test"}
    scanned = False
    monkeypatch.setattr(observer, "time", SimpleNamespace(
        time=lambda: 1000 + wall if scanned else 1000, monotonic=lambda: 100 + monotonic if scanned else 100))
    monkeypatch.setattr(observer, "identity", lambda ws, role: {
        "Id": ws.state["services"][role]["id"], "State": {"Status": "running"}})
    monkeypatch.setattr(observer, "processes", lambda key: [{"pid": 10, "ppid": 1, "name": "test"}])
    monkeypatch.setattr(observer, "metrics", lambda ids: {
        key: dict(cpu_percent=1, memory_bytes=4096, pids=1) for key in ids})
    monkeypatch.setattr(observer, "broker", lambda ws: dict(queued=0, started=0, failed=0, workers=1, finished=0))
    monkeypatch.setattr(observer, "capacity", lambda root: dict(
        disk_free_bytes=12 * 2**30, available_mib=4096, reason=None))
    isolation = observer.isolation

    def scan(ws):
        nonlocal scanned
        scanned = True
        return isolation(ws)

    monkeypatch.setattr(observer, "isolation", scan)
    if wall < 0 or max(wall, monotonic) >= 30:
        with pytest.raises(Hold):
            observer.sample(ws)
    else:
        result = observer.sample(ws)
        assert result["ready"] and result["checked_at"] == 1000
    assert scanned
