"""Loopback UI for one launcher-selected disposable rehearsal.

No engine commands, private source paths or credentials cross this interface.
The trusted launcher owns the per-run lease and supplies the two callbacks.
"""

import json
import re
import secrets
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import UUID

from .authority import MigrationInterrupted, PREVIEW_SECONDS, proof
from .journal import (
    FORMATS, SLUG, Journal, check_evidence, digest, encoded, read_file, require, timestamp, unique,
)


BASE = "/api/preservation"
SESSION_SECONDS = 3600
PAIR_SECONDS = 300


class Refusal(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def guard(ok, status=400, message="Invalid request."):
    if not ok:
        raise Refusal(status, message)


def guid(value):
    try:
        return isinstance(value, str) and str(UUID(value)) == value
    except ValueError:
        return False


def same(value, expected):
    return isinstance(value, str) and value.isascii() and secrets.compare_digest(value, expected)


def snapshot(availability):
    try:
        info = dict(availability())
        require(info.keys() == {"ready", "reason", "source", "destination", "pin"})
        require(type(info["ready"]) is bool)
        for key in ("source", "destination", "pin", "reason"):
            value = info[key]
            require(isinstance(value, str) and value.isprintable() and len(value) <= 2048)
            if info["ready"] and key != "reason":
                require(value.strip())
        return info
    except Exception:
        return dict(ready=False, reason="Inventory unavailable. Check the local controller.",
                    source="", destination="", pin="")


class Controller:
    def __init__(self, journal, writer, operate, availability, announce, authority):
        self.log = journal
        self.writer = writer
        self.operate = operate
        self.availability = availability
        self.info = snapshot(availability)
        self.announce = announce
        self.authority = authority
        self.lock = threading.RLock()
        self.stopping = False
        self.session = self.preview = self.worker = self.stop_reason = None
        self.rotate_code()

    def rotate_code(self):
        self.pair_code = secrets.token_urlsafe(16)
        self.pair_until = time.monotonic() + PAIR_SECONDS
        self.announce(f"Pair {self.pair_code}")

    def revoke(self):
        pending = self.preview
        self.session = self.preview = None
        self.cancel("cancelled")
        if pending:
            self.authority.revoke()

    def tick(self):
        """Expire grants even without browser traffic."""
        now = time.monotonic()
        if now >= self.pair_until and not self.stopping:
            self.rotate_code()
        if self.session and now >= self.session["until"]:
            self.revoke()
        if self.log.active and now >= self.deadline:
            self.cancel("timed_out")

    def state(self):
        guard(not self.log.fault, 503, "Journal unavailable. Stop and inspect this run.")
        result = {**self.log.public(), "availability": self.info}
        if self.stop_reason:
            result["nextStage"] = None
        return result

    def pair(self, body, tab):
        guard(body.keys() == {"code"})
        guard(same(body["code"], self.pair_code), 401, "Use the current private pairing code.")
        self.log.recheck()
        self.revoke()
        self.rotate_code()
        session = dict(token=secrets.token_urlsafe(32), csrf=secrets.token_urlsafe(32),
                       writer=self.writer and not self.log.published,
                       expiresAt=timestamp(time.time() + SESSION_SECONDS))
        self.session = {**session, "tab": tab, "until": time.monotonic() + SESSION_SECONDS}
        return {**session, "state": self.state()}

    def authenticate(self, tab, auth, csrf):
        s = self.session
        guard(s and same(auth, "Bearer " + s["token"]) and same(tab, s["tab"]),
              401, "Pair this tab with the controller.")
        guard(same(csrf, s["csrf"]), 403, "Session proof required.")

    def prepare(self, body):
        guard(body.keys() == {"stage", "generation"} and type(body["generation"]) is int)
        stage = self.log.next_stage
        guard(not self.stop_reason and stage and body["stage"] == stage
              and body["generation"] == self.log.state["generation"],
              409, "Refresh the run and review the next available stage.")
        if self.preview:
            self.authority.revoke()
        self.preview = None
        self.recheck()
        until = time.monotonic() + PREVIEW_SECONDS
        grant = self.authority.preview(stage, body["generation"])
        expected = {**self.log.identity, **body, **{k: self.info[k] for k in ("source","destination","pin")}}
        guard(grant and all(grant[k] == v for k, v in expected.items()) and guid(grant["operationId"]),
              409, "Preview unavailable. Check the controller and refresh.")
        self.preview = grant, until
        return {**grant, "digest": digest(grant)}

    def refresh_hold(self):
        # Only idle writers can re-sample. A running worker owns the broker pipe.
        if (not self.writer or self.log.active or self.preview or self.stop_reason
                or not self.log.next_stage or self.info["ready"]):
            return
        prior = self.info
        self.info = snapshot(self.availability)
        if any(prior[k] != self.info[k] for k in ("source", "destination", "pin")):
            self.revoke()
            raise Refusal(401, "Inventory changed. Pair again and review the new inventory.")

    def recheck(self):
        prior = self.info
        self.info = snapshot(self.availability)
        if prior != self.info:
            self.revoke()
            raise Refusal(401, "Inventory changed. Pair again and review the new inventory.")
        guard(self.info["ready"], 409, "Inventory unavailable. Refresh before approval.")

    def approve(self, body):
        guard(body.keys() == {"previewId", "operationId", "approval"} and guid(body["operationId"]))
        key = digest(body)
        for op in self.log.state["operations"]:
            if op["operationId"] == body["operationId"]:
                guard(same(key, op["requestHash"]), 409, "Operation ID already used.")
                return self.state()
        guard(self.preview and not self.log.active, 409, "Request a fresh preview.")
        grant, until = self.preview
        guard(same(body["previewId"], grant["previewId"]), 409, "Preview replaced. Review again.")
        guard(body["operationId"] == grant["operationId"], 409, "Operation differs from the preview.")
        self.recheck()
        now = time.monotonic()
        guard(now < self.session["until"] and now < until and
              grant["generation"] == self.log.state["generation"] and grant["stage"] == self.log.next_stage,
              409, "Approval expired. Review a new preview.")
        guard(isinstance(body["approval"], str) and self.authority.approve(
            body["operationId"], digest(grant), proof(grant, body["approval"])),
            403, "Check the approval code and expiry for this preview.")
        self.preview = None
        self.deadline = now + grant["budgetSeconds"]
        self.stop_reason = None
        self.log.record(new={
            "operationId": body["operationId"], "stage": grant["stage"], "requestHash": key,
            "grant": grant, "grantDigest": digest(grant), "startedAt": timestamp(), "finishedAt": None,
            "phase": "Approved", "budgetSeconds": grant["budgetSeconds"], "execution": "running",
            "error": None,
        })
        self.worker = threading.Thread(target=self.run, args=(grant["stage"],), daemon=False)
        try:
            self.worker.start()
        except RuntimeError:
            self.worker = None
            self.log.record(execution="failed", error="Cannot start this stage.", finishedAt=timestamp())
        return self.state()

    def cancel(self, reason):
        if self.log.active and not self.stop_reason:
            self.stop_reason = reason
            if not self.log.fault:
                self.log.record(execution="cancelling")

    def cancelled(self):
        with self.lock:
            self.tick()
            return bool(self.stop_reason or self.log.fault)

    def progress(self, phase):
        require(isinstance(phase, str) and phase.isprintable() and 0 < len(phase) <= 256)
        with self.lock:
            self.log.record(phase=phase)

    def run(self, stage):
        evidence = None
        try:
            if self.cancelled():
                raise InterruptedError
            result = self.operate(stage, self.progress, self.cancelled)
        except MigrationInterrupted as exc:
            execution = "interrupted"
            error = ("Migration committed. Independent verification is pending. Do not retry."
                     if exc.outcome == "acknowledged" else
                     "Migration was submitted. Commit outcome unknown. Do not retry.")
            if exc.checks:
                evidence = {"checks": exc.checks}
        except Exception:
            with self.lock:
                execution = self.stop_reason or "failed"
            error = {
                "cancelled": "Cancellation acknowledged. Inspect the retained copy.",
                "timed_out": "Time budget exhausted. Inspect the retained copy.",
            }.get(execution, "Stage failed. Review the controller checks before a fresh run.")
        else:
            # A successful commit wins a racing cancellation. Never infer rollback.
            try:
                require(isinstance(result, dict))
                if any(not row["match"] for row in result.get("checks", [])):
                    execution, error = "failed", "Comparison mismatch. Review the differences."
                    evidence = {"checks": result["checks"]}
                    check_evidence(evidence, False)
                else:
                    check_evidence(result, stage == "publish")
                    for item in result.get("downloads", []):
                        self.log.download(item)
                    evidence = result
                    execution, error = "completed", None
            except Exception:
                evidence = None
                execution, error = "interrupted", "Unverified outcome. Inspect the retained copy."
        info = snapshot(self.availability)
        with self.lock:
            self.info = info
            if self.stop_reason and execution == "completed":
                error = "Stage completed despite the stop request. Further approvals are on hold."
            if not self.log.fault:
                self.log.record(execution=execution, error=error, evidence=evidence, finishedAt=timestamp())

    def post(self, path, body):
        if path == "/unpair":
            guard(not body)
            self.revoke()
            return {}
        guard(self.session["writer"], 403, "Read-only session.")
        if path == "/preview":
            return self.prepare(body)
        if path == "/approve":
            return self.approve(body)
        if path == "/cancel":
            guard(body.keys() == {"operationId"} and guid(body["operationId"]))
            operations = self.log.state["operations"]
            guard(operations and operations[-1]["operationId"] == body["operationId"],
                  409, "Refresh the current operation.")
            self.cancel("cancelled")
            return self.state()
        raise Refusal(404, "Unavailable.")

    def download(self, slug, version):
        evidence = self.log.state["evidence"]
        items = evidence.get("downloads", [])
        item = next((item for item in items if item["id"] == slug), None)
        owner = next((row["version"] for row in evidence.get("investigations", [])
                      if slug in row["artifacts"]), None)
        guard(self.log.published and item and owner == version, 404, "Unknown download.")
        try:
            return item, self.log.download(item)
        except (ValueError, OSError):
            self.revoke()
            if self.log.fault:
                raise Refusal(503, "Saved history changed. Inspect the registered copy.") from None
            raise Refusal(409, "Download verification failed. Inspect the registered copy.") from None

    def close(self):
        try:
            with self.lock:
                self.stopping = True
                self.revoke()
        finally:
            if self.worker:
                self.worker.join()


def static_files(dist):
    """Pin only the built, referenced JS and CSS. Never serve the run directory."""
    page = read_file(dist / "index.html", 256 * 1024)
    require(page.count(b"<head>") == 1 and b"veriforge-profile" not in page)
    marker = b'<meta name="veriforge-profile" content="preservation"><link rel="icon" href="data:,">'
    files = {"/preservation": ("text/html; charset=utf-8", page.replace(b"<head>", b"<head>" + marker))}
    for name in re.findall(rb'(?:src|href)="/assets/([a-zA-Z0-9_-]+\.(?:css|js))"', page):
        asset = name.decode("ascii")
        mime = "text/css" if asset.endswith(".css") else "text/javascript"
        files[f"/assets/{asset}"] = (mime, read_file(dist / "assets" / asset, 8 * 1024 * 1024))
    require(any(path.endswith(".js") for path in files))
    return files


class Handler(BaseHTTPRequestHandler):
    server_version = "Preservation"
    sys_version = ""

    def setup(self):
        self.request.settimeout(8)
        super().setup()

    def log_message(self, *args):
        pass  # No query strings, headers, pairing codes or exception text in logs.

    def send_error(self, code, *args, **kwargs):
        self.reply(code, encoded({"error": "Invalid request."}))

    def reply(self, status, data, mime="application/json", headers=None):
        self.close_connection = True
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; connect-src 'self'; style-src 'self'; script-src 'self'; "
                         "frame-ancestors 'none'; base-uri 'none'; form-action 'none'; img-src 'self' data:")
        self.send_header("Connection", "close")
        if status != 304:
            self.send_header("Content-Length", str(len(data)))
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        if getattr(self, "command", None) != "HEAD" and data:
            self.wfile.write(data)

    def one(self, name):
        guard(len(self.headers.get_all(name, [])) <= 1)
        return self.headers.get(name)

    def parse(self):
        origin = self.one("Origin")
        guard(self.one("Host") == self.server.authority and
              (origin == "http://" + self.server.authority or (origin is None and self.command == "GET")),
              403, "Local origin required.")
        guard(self.one("Sec-Fetch-Site") in (None, "none", "same-origin"), 403, "Local origin required.")
        guard(self.requestline.split()[1] == self.path and self.path.startswith("/") and
              "?" not in self.path and "#" not in self.path and not self.headers.defects)
        guard("Transfer-Encoding" not in self.headers and "Content-Encoding" not in self.headers)
        length = self.one("Content-Length")
        if self.command == "GET":
            guard(length in (None, "0"))
            return None
        guard((self.one("Content-Type") or "").lower() in ("application/json", "application/json; charset=utf-8"))
        guard(length and re.fullmatch("[1-9][0-9]{0,3}", length) and int(length) <= 4096)
        raw = self.rfile.read(int(length))
        guard(len(raw) == int(length))
        try:
            body = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
            guard(isinstance(body, dict) and all(type(v) in (int, str) for v in body.values()))
            return body
        except (ValueError, RecursionError):
            raise Refusal(400, "Invalid JSON.") from None

    def route(self):
        body = self.parse()
        if self.command == "GET" and self.path in self.server.files:
            mime, data = self.server.files[self.path]
            return 200, data, mime
        guard(self.path.startswith(BASE + "/"), 404, "Unavailable.")
        path = self.path[len(BASE):]
        c = self.server.controller
        tab = self.one("X-Tab")
        guard(guid(tab), 401, "Pair this tab with the controller.")
        with c.lock:
            guard(not c.stopping and not c.log.fault, 503, "Controller unavailable.")
            c.tick()
            if body is not None and path == "/pair":
                return 200, encoded(c.pair(body, tab))
            c.authenticate(tab, self.one("Authorization"), self.one("X-CSRF"))
            # Historical downloads verify the entire inventory atomically with
            # the selected bytes. Authenticate before doing any archive work.
            if body is not None or path == "/state" or not getattr(c.log, "verifies_inventory_on_download", False):
                c.log.recheck()
            if body is not None:
                return 200, encoded(c.post(path, body))
            if path == "/state":
                c.refresh_hold()
                return 200, encoded(c.state())
            match = re.fullmatch(r"(?:/versions/([a-zA-Z0-9_-]{1,128}))?/downloads/([a-zA-Z0-9_-]{1,128})", path)
            guard(match, 404, "Unavailable.")
            item, data = c.download(match[2], match[1])
            etag = '"' + item["sha256"] + '"'
            guard(self.one("If-Match") in (None, etag, "*"), 412, "Download fingerprint changed.")
            headers = {"ETag": etag, "Content-Disposition": f'attachment; filename="{item["name"]}"'}
            mime = FORMATS[Path(item["name"]).suffix]
            if self.one("If-None-Match") in (etag, "*"):
                return 304, b"", mime, headers
            return 200, data, mime, headers

    def do_GET(self):
        try:
            response = self.route()
        except Refusal as exc:
            response = exc.status, encoded({"error": str(exc)})
        except Exception:
            response = 503, encoded({"error": "Controller unavailable. Inspect this run locally."})
        self.reply(*response)

    do_POST = do_GET


class Server(ThreadingHTTPServer):
    allow_reuse_address = False

    def __init__(self, controller, dist, port=0):
        self.files = static_files(dist)
        self.controller = controller
        super().__init__(("127.0.0.1", port), Handler)
        self.authority = f"127.0.0.1:{self.server_port}"

    def handle_error(self, request, client_address):
        pass  # Dropped sockets are not a reason to log request data or retry an action.

    def service_actions(self):
        with self.controller.lock:
            if not self.controller.log.fault:
                try:
                    self.controller.tick()
                except (OSError, ValueError):
                    self.controller.stopping = True

    def server_close(self):
        super().server_close()
        self.controller.close()


def serve(root: Path, dist: Path, run_id: str, revision: str, release: str, writer: bool,
          operate, availability, authority, port: int = 0) -> None:
    def announce(message):
        print(message, flush=True)

    journal = Journal(root, run_id, revision, release, writer)
    controller = Controller(journal, writer, operate, availability, announce, authority)
    _listen(controller, dist, port, announce)


def serve_archive(journal, dist: Path):
    """A read-only session has no broker, engine, worker or approval channel."""
    state = journal.public()
    run_id, release, pin = state["runId"], state["release"], journal.pin

    def announce(message):
        print(message, flush=True)

    def inventory():
        return dict(ready=False, reason="Read-only historical archive.",
                    source="Verified revision 15 recovery", destination="Private local archive", pin=pin)

    announce(f"Run {run_id}")
    announce(f"Historical archive | Read-only | Release {release}")
    announce("Use the private code in this window. Enter stop to end the session.")
    controller = Controller(journal, False, None, inventory, announce, None)
    _listen(controller, dist, 0, announce)
    journal.recheck()


def _listen(controller, dist, port, announce):
    with Server(controller, dist, port) as server:
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            announce(f"URL http://{server.authority}/preservation")
            for line in sys.stdin:
                if line.strip().lower() == "stop":
                    break
        except KeyboardInterrupt:
            pass
        finally:
            server.shutdown()
            thread.join()
