"""Offline Windows controller regressions. No daemon, database or browser required."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
try:
    from scripts.daily import backup, runtime, support, workspace
finally:
    sys.path.pop(0)


class ControllerTests(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(TemporaryDirectory())).resolve()
        for module in (runtime, workspace, backup):
            self.enterContext(patch.object(module, "HOME", home))
            if os.name != "nt":
                self.enterContext(patch.object(module, "local_path", Path))
        self.enterContext(patch.object(subprocess, "run", side_effect=AssertionError("Unexpected process")))
        self.cli = self.enterContext(patch.object(runtime, "cli", return_value=""))
        self.census = self.enterContext(patch.object(workspace, "cli", return_value=""))
        owner = "a" * 32
        self.ws = ws = runtime.Runtime(dict(
            root=str(home / "Studies"), id=owner, data_id=owner, phase="ready", trusted=True,
            snapshot=None, empty=False, services={}, volumes={}, cluster="123", oid="42",
            release={"head": "b" * 40, "pg": "pg", "image": "app"}, baseline={"artifact_count": 114},
        ))
        support.save(ws.root / "workspace.json", {"id": owner, "format": 1})
        ws.verify_install = Mock()
        ws.ensure_db = Mock(return_value="d" * 64)
        self.intent = {"workspace": owner, "packet": support.PACKET, "operation": "daily-status-v1"}

    def test_recover_commit_after_acknowledgement_loss_without_second_writer(self):
        ws = self.ws
        ws.policy.mkdir(parents=True)
        (ws.policy / "seal.sql").write_text("SEAL")
        ws.state.pop("baseline")
        ws.persist(phase="admission")
        ws.sql = Mock(side_effect=["0,0,0,0", "0"])

        def lose_ack(mode):
            self.assertEqual(mode, "admit")
            self.assertEqual(support.read(ws.record)["admission_intent"], self.intent)
            raise support.Hold("Acknowledgement lost")

        ws.client = Mock(side_effect=lose_ack)
        with self.assertRaisesRegex(support.Hold, "Acknowledgement"):
            workspace.finish_setup(ws)
        reopened = workspace.select(ws.root)
        self.assertEqual(reopened.state["phase"], "admission")
        self.assertNotIn("writer_receipt", reopened.state)
        reopened.verify_install, reopened.ensure_db = ws.verify_install, ws.ensure_db
        reopened.sql = Mock(side_effect=["1,1,1,114", "0", ""])
        reopened.vol = Mock()
        observed = {"artifact_count": 114, "version": "committed"}
        reopened.client = Mock(return_value=observed)
        self.assertEqual(workspace.perform(reopened, "recover")["phase"], "ready")
        ws.client.assert_called_once_with("admit")
        reopened.client.assert_called_once_with("inspect")
        self.assertEqual(reopened.sql.call_args, call("SEAL"))
        self.assertEqual(support.read(ws.control / "baseline.json"), observed)
        self.assertEqual(workspace.select(ws.root).state["baseline"], observed)

    def test_recovery_refuses_partial_rows_active_writer_and_unowned_commit(self):
        for counts, active, intent in [
            ("1,1,1,113", "0", self.intent), ("0,0,0,0", "1", self.intent),
            ("1,1,1,114", "0", None), ("1,1,1,114", "0", {**self.intent, "workspace": "foreign"}),
            ("0,0,0,0", "0", {**self.intent, "packet": {}}),
        ]:
            with self.subTest(counts=counts, active=active, intent=intent):
                ws = self.ws
                ws.state.update(phase="admission", admission_intent=intent)
                ws.client = Mock()
                ws.sql = Mock(side_effect=[counts, active])
                with self.assertRaises(support.Hold):
                    workspace.finish_setup(ws)
                ws.client.assert_not_called()
                self.assertEqual(ws.state["phase"], "admission")

    def test_second_open_reuses_running_reader_but_never_renews_expired_access(self):
        ws = self.ws
        ws.service = Mock(return_value={"State": {"Running": True}})
        ws.probe = Mock(return_value={"state": "ready", "generation": "same"})
        ws.start_service, ws.client = Mock(), Mock()
        for action in ("open", "reconnect"):
            self.assertEqual(workspace.perform(ws, action)["generation"], "same")
        ws.probe.return_value = {"state": "expired"}
        with self.assertRaises(support.Hold):
            ws.open()
        ws.start_service.assert_not_called()
        ws.client.assert_not_called()
        self.cli.assert_not_called()

    def test_probe_filters_private_fields_and_refuses_a_previous_generation(self):
        ws = self.ws
        ws.state.update(port=18000, generation="current")
        payload = dict(state="unpaired", workspace_id=ws.owner, generation="current",
                       release_id=ws.release["head"], pairing_code="12345678", url="foreign")
        with patch.object(runtime, "build_opener") as opener:
            response = opener.return_value.open.return_value.__enter__.return_value
            response.read.side_effect = lambda size: json.dumps(payload).encode()
            result = ws.probe()
            self.assertEqual(result["url"], "http://127.0.0.1:18000/")
            self.assertNotIn(payload["pairing_code"], json.dumps(result))
            payload["generation"] = "previous"
            with self.assertRaises(support.Hold):
                ws.probe()

    @unittest.skipUnless(os.name == "nt", "Windows byte-range lock")
    def test_live_lock_excludes_second_owner_but_stale_file_does_not(self):
        lock = self.ws.root / "lock"
        with support.exclusive(lock, wait=0):
            with self.assertRaises(support.Hold), support.exclusive(lock, wait=0):
                self.fail("Second owner entered")
        with support.exclusive(lock, wait=0):
            self.assertTrue(lock.is_file())

    def test_recovery_refuses_foreign_pending_volume_or_renamed_service(self):
        ws = self.ws
        ws.persist(pending_volume=["data", "pending"])
        claim = {"Labels": {runtime.OWNER: ws.owner, runtime.OP: "foreign"}}
        with patch.object(workspace, "volume", return_value=claim), self.assertRaises(support.Hold):
            workspace.reconcile_services(ws)
        self.assertEqual(support.read(ws.record)["volumes"], {})
        ws.persist(pending_volume=None, services={"db": {"id": "d" * 64}})
        self.census.side_effect = ["", "", "d" * 64]
        with self.assertRaises(support.Hold):
            workspace.reconcile_services(ws)
        self.assertIn("db", ws.state["services"])
        self.cli.assert_not_called()

    def test_changed_or_missing_data_is_never_recreated(self):
        ws = self.ws
        ws.state["volumes"]["data"] = {"CreatedAt": "original"}
        for changed in (None, {"CreatedAt": "replacement"}):
            with patch.object(runtime, "volume", return_value=changed), self.assertRaises(support.Hold):
                runtime.Runtime.ensure_db(ws)
        self.cli.assert_not_called()

    def test_stop_refuses_foreign_labels_and_does_not_force_a_timed_out_reader(self):
        ws = self.ws
        ident = "d" * 64
        ws.persist(services={"reader": {"id": ident, "operation": "ours"}})
        self.cli.return_value = ident
        foreign = {"Image": "app", "Config": {"Labels": {runtime.OWNER: "foreign"}}, "Mounts": []}
        with patch.object(runtime, "inspection", return_value=foreign), self.assertRaises(support.Hold):
            ws.stop()
        self.assertEqual([c.args[0] for c in self.cli.call_args_list], ["ps"])
        self.cli.reset_mock()
        self.cli.side_effect = support.Hold("Timed out")
        ws.service = Mock(return_value={"Id": ident, "State": {"Running": True}})
        with self.assertRaisesRegex(support.Hold, "Timed out"):
            ws.stop()
        ws.service.assert_called_once_with("reader")
        self.assertEqual([c.args for c in self.cli.call_args_list], [("stop", "--timeout", "-1", ident)])
        self.assertIn("reader", support.read(ws.record)["services"])

    def test_stop_retires_only_temporary_socket_and_source_cannot_be_retired_as_clone(self):
        ws = self.ws
        ws.state["volumes"] = {"data": {}, "socket": {}}
        ws.stop_role = Mock()
        ws.vol = Mock(return_value=ws.prefix + "-data")
        ws.retire_volume = Mock(side_effect=ws.state["volumes"].pop)
        for _ in range(2):
            self.assertEqual(workspace.perform(ws, "stop")["state"], "stopped")
        with self.assertRaises(support.Hold):
            workspace.perform(ws, "retire-clone")
        self.assertEqual(ws.stop_role.call_args_list, [call("reader"), call("db")] * 2)
        ws.retire_volume.assert_called_once_with("socket")
        self.assertEqual(set(ws.state["volumes"]), {"data"})

    def test_failed_command_does_not_inherit_credentials_or_emit_raw_diagnostics(self):
        marker = "private-test-secret"
        result = subprocess.CompletedProcess([], 1, marker.encode(), b"permission denied " + marker.encode())
        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": marker, "DOCKER_HOST": marker}), \
                patch.object(subprocess, "run", return_value=result) as run, self.assertRaises(support.Hold) as exc:
            support.invoke(["dummy"], step="Read status")
        self.assertNotIn(marker, str(exc.exception))
        self.assertNotIn(marker, run.call_args.kwargs["env"].values())
        self.assertIn("permission", str(exc.exception).lower())

    def test_restore_compares_only_equivalent_literal_array_casts(self):
        left = "CHECK (((domain)::text = ANY ((ARRAY['vivado'::character varying, 'kicad'::character varying])::text[])))"
        right = "CHECK (((domain)::text = ANY (ARRAY[('vivado'::character varying)::text, ('kicad'::character varying)::text])))"
        self.assertEqual(backup._canonical_check(right), left)
        for old, new in (("kicad", "other"), ("::text", "::name"), ("ANY", "ALL"),
                         ("character varying", "character"), ("'vivado'", "fn()")):
            self.assertNotEqual(backup._canonical_check(right.replace(old, new)), left)

    def test_opening_a_verification_clone_does_not_change_the_default(self):
        workspace.remember_workspace(self.ws)
        self.ws.state["snapshot"] = "isolated"
        original = self.ws.root
        self.ws.root = original.parent / "Clone"
        workspace.remember_workspace(self.ws)
        self.assertEqual(support.read(workspace.HOME / "last.json"), {"workspace": str(original)})

    def test_backup_rejects_source_restore_busy_clone_and_same_size_dump_replacement(self):
        ws = self.ws
        ws.state.update(empty=True, baseline={"artifact_count": 0})
        for name in ("packet", "artifacts"):
            (ws.root / name).mkdir()
        ws.client = Mock(return_value=ws.state["baseline"])
        ws.sql = Mock(return_value=json.dumps({"sealed": True, "tables": dict.fromkeys(backup._TABLES),
                                               "definitions": [], "schema_sha256": support.digest(b"[]")}))
        with patch.object(backup, "docker", return_value=b"PGDMP1") as docker:
            path = backup.backup(ws)
            manifest = backup.load_backup(path)
            self.assertEqual(docker.call_count, 1)
            with self.assertRaises(support.Hold):
                backup.restore_db(ws, path, manifest)
            clone = runtime.Runtime(dict(ws.state, id="e" * 32, cluster="456", root=str(ws.root.parent / "Clone")))
            clone.ensure_db, clone.sql = Mock(return_value="f" * 64), Mock(return_value="f")
            with self.assertRaises(support.Hold):
                backup.restore_db(clone, path, manifest)
            clone.sql.assert_called_once()
            (path / "database.dump").write_bytes(b"PGDMP2")
            with self.assertRaises(support.Hold):
                backup.load_backup(path)
            self.assertEqual(docker.call_count, 1)


if __name__ == "__main__":
    unittest.main()
