"""In-process HTTP boundary tests, without a PostgreSQL server or live approval."""
import json
import os
import time
import unittest
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi import FastAPI, Request, Response
from fastapi.testclient import TestClient

from veriforge.api import local_workbench as daily
from veriforge.core.recorded_fifo import FifoRecording


ORIGIN = "http://127.0.0.1:18123"
STATUS = "/api/runtime/status"
PAIR = "/api/runtime/pair"
SELECTION = "/api/runtime/selection"
PAGE = b"<html><head></head></html>"


class WorkbenchTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.control, self.prefs = self.root / "control", self.root / "prefs"
        self.control.mkdir()
        self.prefs.mkdir()
        self.session = dict(workspace_id="clone", generation="one", display_name="Firmware",
                            port=18123, expires_at=int(time.time()) + 300, pairing_code="01234567")
        self.selection = dict(project_id="p", investigation_id="i", version_id="v", case_id="candidate-replay")
        self.baseline = dict(workspace_id="source", project_id="p", investigation_id="i",
                             version_id="v", version_sha256="a" * 64, artifact_count=114,
                             replay_id="b" * 36, parent_id="a" * 36)
        self.program = "/api/investigations/i/versions/v/artifacts/" + "b" * 36 + "/download"
        self.available = True
        self.invoked = []
        self.client = self.launch()

    def launch(self, **options):
        (self.control / "session.json").write_text(json.dumps(self.session))
        (self.control / "baseline.json").write_text(json.dumps(self.baseline))
        profile = daily._RecordedProfile(self.control, self.prefs, "build", {"/index.html": (PAGE, "text/html")},
                                         lambda baseline: self.available and baseline == self.baseline, **options)
        app = FastAPI()
        app.middleware("http")(profile.dispatch)

        @app.api_route("/{path:path}", methods=["GET", "PUT", "POST", "DELETE"])
        def downstream(path: str, request: Request):
            self.invoked.append(path)
            if "revoke" in request.query_params:
                (self.control / "session.json").unlink()
            if "fault" in request.query_params:
                raise RuntimeError("private driver diagnostic")
            return Response(b"program", media_type="application/octet-stream", headers={"ETag": '"abc"'})

        client = TestClient(app, base_url=ORIGIN)
        self.addCleanup(client.close)
        return client

    def pair(self, client=None):
        client = client or self.client
        response = client.post(PAIR, headers={"Origin": ORIGIN}, json={"code": "01234567"})
        self.assertEqual(response.status_code, 200)
        self.assertIn("HttpOnly", response.headers["set-cookie"])
        self.assertIn("samesite=strict", response.headers["set-cookie"].lower())
        self.assertEqual(response.json()["state"], "ready")
        proof = response.json()["tab_proof"]
        self.assertRegex(proof, r"^[A-Za-z0-9_-]{43}$")
        self.assertNotIn(proof, response.headers["set-cookie"])
        self.assertNotEqual(proof, response.json()["csrf_token"])
        client.headers["X-VF-Tab"] = proof
        return response.json()["csrf_token"]

    def test_cookie_and_tab_proof_are_independently_required(self):
        client = self.client
        csrf = self.pair()
        self.assertNotIn("tab_proof", client.get(STATUS).json())
        proof = client.headers.pop("X-VF-Tab")
        # A different local service could see the cookie at its own /api path.
        status = client.get(STATUS).json()
        self.assertEqual(status["state"], "unpaired")
        self.assertFalse({"csrf_token", "tab_proof", "evidence"} & status.keys())
        for path in (self.program, SELECTION, "/api/health", "/api/projects"):
            self.assertEqual(client.get(path).status_code, 401)
        self.assertEqual(client.put(SELECTION, json=self.selection,
                                    headers={"Origin": ORIGIN, "X-CSRF-Token": csrf}).status_code, 401)
        self.assertEqual(client.get(self.program, headers={"X-VF-Tab": csrf}).status_code, 401)
        self.assertEqual(client.get(self.program, headers=[("X-VF-Tab", proof)] * 2).status_code, 401)
        client.cookies.clear()
        self.assertEqual(client.get(self.program, headers={"X-VF-Tab": proof}).status_code, 401)
        self.pair()
        self.assertNotEqual(proof, client.headers["X-VF-Tab"])
        self.assertEqual(client.get(self.program, headers={"X-VF-Tab": proof}).status_code, 401)
        self.assertFalse(self.invoked)
        self.assertEqual(client.get(self.program).status_code, 200)

    def test_only_paired_same_origin_reads_reach_the_reviewed_app(self):
        client = self.client
        status = client.get(STATUS)
        self.assertEqual(status.json()["state"], "unpaired")
        self.assertFalse({"csrf_token", "evidence", "pairing_code"} & status.json().keys())
        self.assertNotIn("01234567", status.text)
        for name in ("profile", "workspace", "generation", "release"):
            self.assertIn(f'veriforge-{name}', client.get("/").text)
        self.assertEqual(client.get(self.program).status_code, 401)
        self.assertEqual(client.get(STATUS, headers={"Host": "foreign"}).status_code, 403)
        self.assertEqual(client.post(PAIR, json={"code": "01234567"}).status_code, 403)
        self.assertEqual(client.post(PAIR, json={"code": "01234567"},
                                     headers={"Origin": "http://127.0.0.1:8765"}).status_code, 403)
        self.pair()
        self.assertEqual(client.get(self.program, headers={"Sec-Fetch-Site": "same-site"}).status_code, 403)
        for path in ("/docs", "/openapi.json", "/api/campaigns", "/api/planner",
                     "/api/investigations/i/versions/v/export", self.program.replace("/v/", "/foreign/")):
            self.assertEqual(client.get(path).status_code, 404)
        self.assertEqual(client.post("/api/campaigns", headers={"Origin": ORIGIN}).status_code, 404)
        self.assertEqual(client.delete("/api/projects").status_code, 404)
        self.assertFalse(self.invoked)
        response = client.get(self.program)
        self.assertEqual(response.content, b"program")
        self.assertEqual(response.headers["etag"], '"abc"')
        self.assertEqual(response.headers["cache-control"], "no-store")
        failed = client.get("/api/health?fault")
        self.assertEqual(failed.status_code, 503)
        self.assertNotIn("private", failed.text)

    def test_preference_is_paired_csrf_protected_and_scoped_to_version_and_workspace(self):
        token = self.pair()
        client = self.client
        self.assertEqual(client.get(SELECTION).json(), {"selection": None})
        headers = {"Origin": ORIGIN}
        self.assertEqual(client.put(SELECTION, json=self.selection, headers=headers).status_code, 403)
        headers["X-CSRF-Token"] = token
        for change in ({"version_id": "other"}, {"case_id": "other"}, {"path": "../x"}):
            self.assertEqual(client.put(SELECTION, json=self.selection | change, headers=headers).status_code, 409)
        self.assertEqual(client.put(SELECTION, json=self.selection, headers=headers).status_code, 200)
        path = self.prefs / "selection.json"
        row = json.loads(path.read_bytes())
        self.assertEqual(row["workspace_id"], "clone")
        self.assertEqual(row["version_sha256"], self.baseline["version_sha256"])
        self.session["generation"] = "two"
        restarted = self.launch()
        restarted.cookies.update(client.cookies)
        restarted.headers["X-VF-Tab"] = client.headers["X-VF-Tab"]
        self.assertEqual(restarted.get(SELECTION).status_code, 401)
        self.pair(restarted)
        self.assertEqual(restarted.get(SELECTION).json()["selection"], self.selection)
        for data in ("invalid", json.dumps(row | {"workspace_id": "other"}),
                     json.dumps(row | {"version_sha256": "b" * 64})):
            path.write_text(data)
            self.assertEqual(restarted.get(SELECTION).json(), {"selection": None, "stale": True})
        self.assertFalse(self.invoked)

    def test_pairing_replacement_lock_and_expiry(self):
        self.pair()
        original = dict(self.client.cookies)
        self.pair()
        current = dict(self.client.cookies)
        self.client.cookies.update(original)
        self.assertEqual(self.client.get(self.program).status_code, 401)
        self.client.cookies.clear()
        for index in range(5):
            response = self.client.post(PAIR, json={"code": "11111111"}, headers={"Origin": ORIGIN})
            self.assertEqual(response.status_code, 429 if index == 4 else 401)
        self.assertEqual(self.client.get(STATUS).json()["state"], "locked")
        self.assertEqual(self.client.post(PAIR, json={"code": "01234567"},
                                          headers={"Origin": ORIGIN}).status_code, 429)
        self.client.cookies.update(current)
        self.assertEqual(self.client.get(STATUS).json()["state"], "ready")
        with patch.object(daily.time, "time", return_value=self.session["expires_at"]):
            self.assertEqual(self.client.get(STATUS).json()["state"], "expired")
        self.assertEqual(self.client.get(self.program).status_code, 401)

    def test_readiness_and_inflight_revocation_cannot_disclose_response(self):
        self.pair()
        self.available = False
        self.assertEqual(self.client.get(STATUS).json()["state"], "unavailable")
        self.assertEqual(self.client.get(self.program).status_code, 503)
        self.available = True
        revoked = self.client.get(self.program + "?revoke")
        self.assertEqual(revoked.status_code, 401)
        self.assertNotIn(b"program", revoked.content)
        (self.control / "session.json").write_text(json.dumps(self.session))
        self.assertEqual(self.client.get(STATUS).json()["state"], "withdrawn")

    def test_empty_workspace_never_exposes_recorded_routes(self):
        self.baseline = {"empty": True, "artifact_count": 0}
        client = self.launch()
        self.pair(client)
        status = client.get(STATUS).json()
        self.assertTrue(status["empty"])
        self.assertNotIn("evidence", status)
        self.assertEqual(client.get(self.program).status_code, 404)
        self.assertIsNone(client.get(SELECTION).json()["selection"])

    def test_profile_probe_inherits_only_the_active_review_lifespan(self):
        # Inert validator stand-in. Use the actual attach, request scope and withdrawal.
        startup = daily.startup
        review = b"inert"
        binding = startup.LocalStatusStartupBinding(
            self.root, tuple((name, "0" * 64) for name in startup._FILES), review, sha256(review).hexdigest())
        profile = daily._RecordedProfile(
            self.control, self.prefs, "build", {"/index.html": (PAGE, "text/html")},
            lambda _: startup.store.local_status_review_available())
        app = FastAPI()
        app.middleware("http")(profile.dispatch)
        startup.attach_local_status(app, binding=binding)
        with patch.object(startup, "_verify_sources"), patch.object(startup.store, "_prepare_review",
                                                                   return_value=object()):
            with TestClient(app, base_url=ORIGIN) as client:
                self.assertEqual(client.get(STATUS).json()["state"], "unpaired")
                self.pair(client)
            self.assertFalse(startup.store.local_status_review_available())
            with TestClient(app, base_url=ORIGIN) as fresh:
                self.assertEqual(fresh.get(STATUS).json()["state"], "unpaired")

    def test_workbench_is_bound_to_workspace_review_and_exact_case(self):
        rows = {"replay": ("candidate-replay", 248)}
        client = self.launch(rows=rows)
        url = "/api/runtime/workbench"
        self.assertEqual(client.get("/api/runtime/catalog").status_code, 401)
        headers = {"Origin": ORIGIN, "X-CSRF-Token": self.pair(client)}
        catalog = client.get("/api/runtime/catalog").json()
        self.assertIsNone(catalog["fifo"])
        self.assertEqual(catalog["status"]["version_id"], "v")
        view = client.get(url).json()
        self.assertEqual(view["catalog_sha256"], catalog["catalog_sha256"])
        self.assertIsNone(view["state"])
        tab = dict(kind="status", case_id="candidate-replay", right="candidate", panel="evidence",
                   side="left", swapped=False, cycle=0, transfer=5, row="replay", offset=32, scroll=0)
        state = dict(active="status", tabs=[tab], expanded=True, rail=220, inspector=320, theme="dark",
                     recent=[dict(kind="status", at=123)], saved=[],
                     filter=dict(source="all", cases=[], result="all", type="all", sort="name"))
        view["state"] = state
        self.assertEqual(client.put(url, json=view, headers={"Origin": ORIGIN}).status_code, 403)
        for bad in ({"workspace_id": "source"}, {"catalog_sha256": "a" * 64}, {"generation": "old"},
                    {"revision": False}, {"state": state | {"raw": "text"}},
                    {"state": state | {"tabs": [tab | {"offset": 248}]}},
                    {"state": state | {"tabs": [tab | {"case_id": "candidate"}]}},
                    {"state": state | {"tabs": [tab | {"right": "fifo", "kind": "compare"}]}}):
            self.assertEqual(client.put(url, json=view | bad, headers=headers).status_code, 409)
        saved = client.put(url, json=view, headers=headers).json()
        self.assertEqual(saved, view | {"revision": 1})
        self.assertEqual(client.put(url, json=view, headers=headers).status_code, 409)
        self.assertEqual(client.put(SELECTION, json=self.selection, headers=headers).status_code, 409)
        self.session["generation"] = "two"
        restarted = self.launch(rows=rows)
        self.pair(restarted)
        self.assertEqual(restarted.get(url).json(), saved | {"generation": "two"})
        self.session["workspace_id"] = "different-clone"
        other = self.launch(rows=rows)
        self.pair(other)
        self.assertTrue(other.get(url).json()["stale"])
        self.assertIsNone(other.get(url).json()["state"])
        self.assertFalse(self.invoked)

    def test_fifo_is_exact_and_damaged_input_revokes_access(self):
        url = f"/api/recorded/fifo/{daily.FIFO_SHA256}"
        self.pair()
        self.assertEqual(self.client.get(url + "/trace").status_code, 404)
        self.session["fifo_sha256"] = daily.FIFO_SHA256
        packet = self.root / "packet"
        (packet / "fifo").mkdir(parents=True)
        for name in ("LOCAL-REVIEW.json", "LOCAL-ARTIFACTS.frame"):
            (packet / name).touch()
        self.baseline.update(review_sha256=sha256(b"").hexdigest(), frame_sha256=sha256(b"").hexdigest())
        content = b"[]"
        meta = dict(project_id="fifo_correct", record_key=daily.FIFO_SHA256,
                    stimulus_sha256=sha256(content).hexdigest(), stimulus_bytes=len(content))
        simulated = FifoRecording({**meta, "trace": []}, content)
        with patch.object(daily, "load_fifo", return_value=simulated) as load:
            client = self.launch(packet_root=packet)
            self.assertEqual(client.get(url + "/trace").status_code, 401)
            self.pair(client)
            self.assertEqual(client.get("/api/runtime/catalog").json()["fifo"], meta)
            self.assertEqual(client.get(url + "/trace").json(), simulated.trace)
            self.assertEqual(client.get(url + "/trace?path=elsewhere").status_code, 404)
            download = client.get(url + "/stimulus")
            self.assertEqual(download.content, content)
            self.assertEqual(download.headers["X-Content-SHA256"], meta["stimulus_sha256"])
            load.side_effect = ValueError
            self.assertEqual(client.get(url + "/stimulus").status_code, 401)
            load.side_effect = None
            self.assertEqual(client.get(STATUS).json()["state"], "withdrawn")
            self.assertFalse(self.invoked)

    def test_status_packet_byte_replacement_ends_the_review(self):
        packet = self.root / "packet"
        packet.mkdir()
        self.baseline.update(review_sha256=sha256(b"review").hexdigest(), frame_sha256=sha256(b"frame").hexdigest())
        (packet / "LOCAL-REVIEW.json").write_bytes(b"review")
        frame = packet / "LOCAL-ARTIFACTS.frame"
        frame.write_bytes(b"frame")
        client = self.launch(packet_root=packet)
        self.pair(client)
        self.assertEqual(client.get("/api/runtime/catalog").status_code, 200)
        frame.write_bytes(b"other")
        self.assertEqual(client.get(self.program).status_code, 401)
        frame.write_bytes(b"frame")
        self.assertEqual(client.get(STATUS).json()["state"], "withdrawn")
        self.assertFalse(self.invoked)

    def test_installation_refuses_changed_bytes_and_wrong_database(self):
        module = self.root / "src/veriforge/api/local_workbench.py"
        page = self.root / "web/index.html"
        files = {}
        for path, raw in ((module, b"# treated as data"), (page, PAGE)):
            path.parent.mkdir(parents=True)
            path.write_bytes(raw)
            files[path.relative_to(self.root).as_posix()] = sha256(raw).hexdigest()
        (self.root / "pins.json").write_text(json.dumps({"head": "installed", "files": files}))
        with patch.object(daily, "__file__", str(module)):
            self.assertEqual(daily._installation(self.root)[1]["/index.html"][0], PAGE)
            page.write_bytes(b"changed")
            with self.assertRaises(ValueError):
                daily._installation(self.root)
            page.write_bytes(PAGE)
            module.write_bytes(b"changed")
            with self.assertRaises(ValueError):
                daily._installation(self.root)
        with patch.dict(os.environ, {"DATABASE_URL": "sqlite://"}):
            with self.assertRaises(ValueError):
                daily.create_local_workbench()
