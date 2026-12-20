"""Offline checks for the daily FIFO reader and its stopped-workspace transitions."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
try:
    from scripts.daily import backup, recordings, runtime, support, workspace
    from scripts.daily.recordings import fifo
finally:
    sys.path.pop(0)


class RecordingTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(subprocess, "run", side_effect=AssertionError("Unexpected process")))

    def test_closed_manifest_refuses_duplicate_keys_alias_or_self_authorization(self):
        raw = b'{"format":"fake"}'
        path = self.home / fifo.MANIFEST
        path.write_bytes(raw)
        with self.assertRaises(ValueError):
            fifo.load_fifo(self.home, fifo.digest(raw))
        with self.assertRaises(ValueError):
            fifo.decode(b'{"a":1,"a":1}')
        with self.assertRaises(ValueError):
            fifo.read_leaf(path, fifo.digest(raw), len(raw) - 1)
        # Simulate the second link count on hosts which disallow creating links.
        linked = Mock(st_mode=path.stat().st_mode, st_nlink=2, st_file_attributes=0)
        with patch.object(Path, "lstat", return_value=linked), self.assertRaises(ValueError):
            fifo.read_leaf(path, fifo.digest(raw))

    def test_cycle_join_rejects_stimulus_or_observation_from_another_position(self):
        ops = [{"op": "read"} for _ in range(18)]
        pins = [dict(operation_index=i, reset=False, read=True, write=False, value=0) for i in range(18)]
        rows = [dict(cycle=i, operation_index=i, expected_data=i, observed_data=i,
                     expected_empty=True, observed_empty=True, expected_full=False, observed_full=False)
                for i in range(18)]
        actual = [dict(cycle=i, data=i, empty=True, full=False) for i in range(18)]
        result = dict(trace=rows, usage=dict(cycles=18))
        self.assertEqual(len(fifo._rows(result, dict(operations=ops), pins, actual)), 18)
        for items in (pins, rows, actual):
            items[2], items[5] = items[5], items[2]
            with self.assertRaises(ValueError):
                fifo._rows(result, dict(operations=ops), pins, actual)
            items[2], items[5] = items[5], items[2]

    @unittest.skipUnless(recordings.SOURCE.is_dir(), "Private accepted FIFO evidence is not distributed")
    def test_reviewed_original_and_every_enrolled_leaf(self):
        folder = self.home / "fifo"
        folder.mkdir()
        recordings._stage(folder, recordings.freeze())
        recording = fifo.load_fifo(folder, fifo.FIFO_SHA256)
        self.assertEqual(recording.stimulus, (recordings.SOURCE / "N4-BROWSER-STIMULUS.json").read_bytes())
        self.assertEqual([r["cycle"] for r in recording.trace["trace"]], list(range(18)))
        self.assertNotEqual(recording.trace["source_sha256"], recording.trace["identity"]["source_hash"])
        self.assertFalse(any(p.suffix in (".py", ".log") for p in folder.iterdir()))
        for path in folder.iterdir():
            original = path.read_bytes()
            path.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
            with self.subTest(name=path.name), self.assertRaises(ValueError):
                fifo.load_fifo(folder, fifo.FIFO_SHA256)
            path.write_bytes(original)
        (folder / "extra").mkdir()
        with self.assertRaises(ValueError):
            fifo.load_fifo(folder, fifo.FIFO_SHA256)


class RecordingControllerTests(unittest.TestCase):
    """Exercise real registration and rename logic with inert evidence and no daemon."""

    def setUp(self):
        home = self.home = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(subprocess, "run", side_effect=AssertionError("Unexpected process")))
        for module in (runtime, workspace, backup):
            self.enterContext(patch.object(module, "HOME", home))
        if os.name != "nt":
            for module in (runtime, workspace, backup, recordings):
                self.enterContext(patch.object(module, "local_path", Path))
        self.enterContext(patch.object(runtime, "cli", return_value=""))
        self.enterContext(patch.object(runtime, "image_id", side_effect=lambda name: "pg" if name == runtime.PG else "app"))
        self.enterContext(patch.object(runtime.Runtime, "vol", return_value="owned-data"))
        self.old = dict(head="a" * 40, tag="old", image="app", engine="local", pg="pg", policy={},
                        compose=support.digest((support.ROOT / "compose.daily.yaml").read_bytes()))
        self.new = dict(self.old, head="b" * 40, tag="new", fifo_sha256=fifo.FIFO_SHA256)
        for release in (self.old, self.new):
            support.save(home / "Installations" / (release["head"] + ".json"), release)
        support.save(home / "installed.json", self.new)
        self.owner = "c" * 32
        self.ws = ws = runtime.Runtime(dict(id=self.owner, data_id=self.owner, root=str(home / "local"),
                                          release=self.old, phase="ready", trusted=True, empty=False,
                                          services={}, volumes={"data": {}}, files={}, cluster="11", oid="44",
                                          baseline={"artifact_count": 114}))
        support.save(ws.root / "workspace.json", dict(id=ws.owner, format=1))
        ws.policy.mkdir(parents=True)
        support.save(ws.control / "baseline.json", ws.state["baseline"])
        for name in ("packet", "artifacts", "prefs"):
            (ws.root / name).mkdir()
        self.enterContext(patch.dict(support.PACKET, {"status": support.digest(b"status")}, clear=True))
        (ws.root / "packet/status").write_bytes(b"status")
        self.enterContext(patch.object(recordings, "freeze", return_value={"sample": b"inert"}))
        self.enterContext(patch.object(fifo, "load_fifo", return_value=Mock()))
        ws.persist()

    def test_recover_published_directory_and_interrupted_rollback(self):
        ws = self.ws
        with self.assertRaises(support.Hold):
            workspace.perform(ws, "enroll-fifo")
        workspace.perform(ws, "use-installed")
        with patch.object(recordings, "_commit", side_effect=OSError), self.assertRaises(OSError):
            workspace.perform(ws, "enroll-fifo")
        ws = workspace.select(ws.root)
        for action in ("open", "enroll-fifo", "approve"):
            with self.assertRaises(support.Hold):
                workspace.perform(ws, action)
        workspace.perform(ws, "recover")
        self.assertFalse(ws.state["trusted"])
        self.assertEqual(recordings.enrolled(ws.state), fifo.FIFO_SHA256)
        workspace.perform(ws, "approve")
        with patch.object(Path, "rename", side_effect=OSError), self.assertRaises(OSError):
            workspace.perform(ws, "rollback-release")
        ws = workspace.select(ws.root)
        workspace.perform(ws, "recover")
        self.assertEqual(ws.release, self.old)
        self.assertFalse(ws.state["trusted"])
        self.assertIsNone(recordings.enrolled(ws.state))
        self.assertEqual((ws.root / ws.state["last_fifo_archive"] / "sample").read_bytes(), b"inert")
        self.assertEqual((ws.root / "packet/status").read_bytes(), b"status")
        self.assertFalse((ws.root / "packet/fifo").exists())

    def test_live_service_and_replaced_staging_directory_refused(self):
        ws = self.ws
        workspace.perform(ws, "use-installed")
        with patch.object(ws, "service", return_value={"id": "busy"}), self.assertRaises(support.Hold):
            workspace.perform(ws, "enroll-fifo")
        with patch.object(Path, "rename", side_effect=OSError), self.assertRaises(OSError):
            workspace.perform(ws, "enroll-fifo")
        outside = ws.root / (".fifo-" + ws.state["recording_change"]["token"])
        outside.rename(ws.root / "preserved")
        outside.mkdir()
        with self.assertRaises(support.Hold):
            workspace.perform(ws, "recover")
        self.assertFalse((ws.root / "packet/fifo").exists())

    def test_staging_failure_preserves_owned_partial_bytes_and_requires_approval(self):
        ws = self.ws
        workspace.perform(ws, "use-installed")
        workspace.perform(ws, "approve")

        def interrupted(directory, bodies):
            saved = support.read(ws.record)
            self.assertFalse(saved["trusted"])
            intent = saved["recording_change"]
            self.assertEqual(intent["phase"], "staging")
            self.assertEqual(intent["directory_id"], recordings._identity(directory))
            (directory / "sample").write_bytes(bodies["sample"][:2])
            raise OSError("interrupted write")

        with patch.object(recordings, "_stage", side_effect=interrupted), self.assertRaises(OSError):
            workspace.perform(ws, "enroll-fifo")
        ws = workspace.select(ws.root)
        with self.assertRaises(support.Hold):
            workspace.perform(ws, "approve")
        staged = ws.root / (".fifo-" + ws.state["recording_change"]["token"])
        (staged / "unrecognized").write_bytes(b"foreign")
        with self.assertRaises(support.Hold):
            workspace.perform(ws, "recover")
        self.assertEqual((staged / "unrecognized").read_bytes(), b"foreign")
        (staged / "unrecognized").rename(ws.root / "preserved")
        result = workspace.perform(ws, "recover")
        self.assertEqual(result["action"], "enrollment aborted")
        self.assertFalse(ws.state["trusted"])
        self.assertEqual((ws.root / ws.state["last_fifo_archive"] / "sample").read_bytes(), b"in")
        self.assertFalse((ws.root / "packet/fifo").exists())
        workspace.perform(ws, "enroll-fifo")
        self.assertEqual(recordings.enrolled(ws.state), fifo.FIFO_SHA256)

    def test_staging_intent_precedes_mkdir_and_refuses_unclaimed_residue(self):
        ws = self.ws
        workspace.perform(ws, "use-installed")
        mkdir = Path.mkdir

        def interrupted(directory, *args, **kwargs):
            if directory.name.startswith(".fifo-"):
                intent = support.read(ws.record)["recording_change"]
                self.assertEqual(directory.name, ".fifo-" + intent["token"])
                self.assertEqual(intent["phase"], "staging")
                self.assertIsNone(intent["directory_id"])
                raise OSError("interrupted before mkdir")
            return mkdir(directory, *args, **kwargs)

        with patch.object(Path, "mkdir", interrupted), self.assertRaises(OSError):
            workspace.perform(ws, "enroll-fifo")
        ws = workspace.select(ws.root)
        unclaimed = ws.root / (".fifo-" + ws.state["recording_change"]["token"])
        unclaimed.mkdir()
        with self.assertRaises(support.Hold):
            workspace.perform(ws, "recover")
        unclaimed.rename(ws.root / "unclaimed")
        self.assertEqual(workspace.perform(ws, "recover")["action"], "enrollment aborted")
        self.assertFalse(ws.state["trusted"])

    def test_backup_formats_and_independent_registration(self):
        ws = self.ws
        ws.ensure_db = Mock(return_value="d" * 64)
        ws.client = Mock(return_value=ws.state["baseline"])
        ws.sql = Mock(return_value=json.dumps(dict(sealed=True, tables=dict.fromkeys(backup._TABLES),
                                                   definitions=[], schema_sha256=support.digest(b"[]"))))
        with patch.object(backup, "docker", return_value=b"PGDMP1"):
            old = backup.backup(ws)
            workspace.perform(ws, "use-installed")
            workspace.perform(ws, "enroll-fifo")
            current = backup.backup(ws)
        self.assertEqual(backup.load_backup(old)["format"], "veriforge.daily.v1")
        self.assertEqual(recordings.compatible(self.home, self.new, backup.load_backup(old)["release"]), self.old)
        with self.assertRaises(support.Hold):
            recordings.compatible(self.home, self.new, dict(self.old, image="changed"))
        manifest = backup.load_backup(current)
        self.assertEqual(manifest["format"], "veriforge.daily.v2")
        self.assertEqual(manifest["fifo"]["workspace"], self.owner)
        self.assertFalse((current / "prefs").exists())
        pointer = backup._registry(current)
        support.save(pointer, dict(support.read(pointer), fifo_sha256="0" * 64))
        with self.assertRaises(support.Hold):
            backup.load_backup(current)
        (old / "packet" / "unexpected").mkdir()
        with self.assertRaises(support.Hold):
            backup.load_backup(old)
