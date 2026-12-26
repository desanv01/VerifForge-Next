"""Docker ownership and lifetime of a single registered Windows workspace."""
import json
from pathlib import Path
import re
import secrets
import socket
import time
from urllib.request import build_opener, ProxyHandler, HTTPRedirectHandler

from .support import (HOME, PG, ROOT, Hold, cli, digest, files,
                      image_id, local_path, read, require, save)
from .recordings import enrolled, verify_profile

OWNER = "io.veriforge.workspace"
OP = "io.veriforge.operation"
SOCKET = "/socket"
PGDATA = "/var/lib/postgresql/data"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def choose_port(preferred):
    for candidate in (preferred, 0):
        with socket.socket() as sock:
            try:
                sock.bind(("127.0.0.1", candidate))
            except OSError:
                continue
            return sock.getsockname()[1]
    raise Hold("No available loopback port.")


def volume(name):
    found = cli("volume", "ls", "--filter", "name=^" + name + "$", "-q")
    if not found:
        return None
    require(found == name, "Ambiguous storage.")
    obj, = json.loads(cli("volume", "inspect", name))
    require(obj["Name"] == name and obj["Driver"] == "local" and not obj["Options"],
            "Foreign storage driver or volume.")
    return {k: obj[k] for k in ("Name", "CreatedAt", "Labels", "Mountpoint", "Driver")}


def inspection(identifier):
    require(re.fullmatch("[0-9a-f]{64}", identifier), "Invalid service identity.")
    obj, = json.loads(cli("container", "inspect", identifier))
    require(obj["Id"] == identifier, "Container identity changed.")
    return obj


class Runtime:
    def __init__(self, state):
        self.state = state
        self.root = local_path(state["root"])
        self.owner = state["id"]
        require(re.fullmatch("[a-f0-9]{32}", self.owner), "Invalid workspace ID.")
        self.prefix = "vf-daily-" + self.owner
        self.record = HOME / "Registry" / (self.owner + ".json")
        self.release = state["release"]
        self.control = self.record.parent / self.owner / "control"
        self.policy = self.record.parent / self.owner / "policy"

    def persist(self, **changes):
        self.state.update(changes)
        save(self.record, self.state)

    def verify_install(self):
        require(not self.state.get("recording_change"), "Interrupted recording change. Use Recover.")
        self.verify_base(self.release)
        verify_profile(self.root / "packet", self.state["empty"], enrolled(self.state))

    def verify_base(self, release):
        require(image_id(PG) == release["pg"] and
                image_id(release["tag"]) == release["image"],
                "Installed image changed. Restore the approved release before opening.")
        require(files(self.policy) == release["policy"] and
                digest((ROOT / "compose.daily.yaml").read_bytes()) == release["compose"],
                "Daily configuration changed. Review the installation.")
        for path in (self.root / "packet", self.root / "prefs", self.root / "artifacts", self.control, self.policy):
            require(local_path(path) == path and path.is_dir(), "Workspace directory missing.")
        require(files(self.root / "artifacts") == self.state["files"], "External evidence changed or missing.")

    def vol(self, kind, create=False):
        name = self.prefix + "-" + kind
        expected = self.state["volumes"].get(kind)
        actual = volume(name)
        if create and not expected:
            require(actual is None, "Name in use. Refusing to adopt existing storage.")
            birth = secrets.token_hex(16)
            self.persist(pending_volume=[kind, birth])
            cli("volume", "create", "--label", OWNER + "=" + self.owner, "--label", OP + "=" + birth, name)
            actual = volume(name)
            require(actual and actual["Labels"] == {OWNER: self.owner, OP: birth},
                    "Volume creation uncertain. Check storage.")
            self.state["volumes"][kind] = expected = actual
            self.persist(pending_volume=None)
        require(actual and actual == expected, "Missing or changed " + kind + " volume. No replacement was made.")
        return name

    def unused(self, name):
        require(not cli("ps", "-aq", "--no-trunc", "--filter", "volume=" + name),
                "Storage still attached. Inspect the owning process before retrying.")

    def retire_volume(self, kind):
        name = self.vol(kind)
        self.unused(name)
        require(cli("volume", "rm", name) == name and volume(name) is None, "Volume retirement uncertain.")
        del self.state["volumes"][kind]
        self.persist()

    def helper(self, purpose, uid, args, *, app=False, chown=False):
        tag = self.release["image"] if app else self.release["pg"]
        return cli("run", "--rm", "--pull", "never", "--name", self.prefix + "-helper",
                   "--label", OWNER + "=" + self.owner, "--network", "none", "--read-only",
                   "--cap-drop", "ALL", *(["--cap-add", "CHOWN"] if chown else []),
                   "--security-opt", "no-new-privileges", "--user", uid,
                   "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=32m,mode=1777",
                   "--pids-limit", "96", "--memory", "640m", *args[0], "--entrypoint", args[1],
                   tag, *args[2:], step=purpose, limit=65)

    def initialize_data(self):
        name = self.vol("data", create=True)
        self.unused(name)
        args = ["--mount", f"type=volume,source={name},target={PGDATA},volume-nocopy"]
        self.helper("Prepare empty storage", "0:0", [args, "/bin/sh", "-ec",
                    'test -z "$(ls -A "$PGDATA")" && chmod 0700 "$PGDATA" && chown 70:70 "$PGDATA"'], chown=True)
        cluster = self.helper("Initialize PostgreSQL 16", "70:70", [args, "/bin/sh", "-ec",
            'initdb -D "$PGDATA" -E UTF8 --locale=C --auth-local=peer --auth-host=reject >/dev/null\n'
            'LC_ALL=C pg_controldata "$PGDATA" | awk \'/Database system identifier/ {print $NF}\''])
        require(re.fullmatch("[0-9]+", cluster), "Missing PostgreSQL cluster identity.")
        self.persist(cluster=cluster, phase="initialized")

    def _socket(self):
        if "socket" in self.state["volumes"]:
            self.retire_volume("socket")
        name = self.vol("socket", create=True)
        self.helper("Prepare private PostgreSQL socket", "0:0", [
            ["--mount", f"type=volume,source={name},target=/socket,volume-nocopy"],
            "/bin/sh", "-ec", "chmod 0750 /socket && chown 70:70 /socket"], chown=True)

    def _check(self, role, obj, op):
        labels = obj["Config"]["Labels"]
        db = role == "db"
        mounts = {m["Destination"]: m for m in obj["Mounts"]}
        expect = self.release["pg" if db else "image"]
        require(obj["Image"] == expect and labels.get(OWNER) == self.owner and labels.get(OP) == op
                and labels.get("com.docker.compose.project") == self.prefix
                and labels.get("com.docker.compose.service") == role
                and obj["Name"] == "/" + self.prefix + "-" + role
                and obj["Config"]["User"] == ("70:70" if db else "1:1")
                and obj["HostConfig"]["ReadonlyRootfs"]
                and mounts[SOCKET]["Name"] == self.prefix + "-socket"
                and mounts[SOCKET]["RW"] == db, "Unrecognized service. No changes made.")
        bind = ({"/policy": self.policy} if db else {
            "/packet": self.root / "packet", "/control": self.control, "/prefs": self.root / "prefs"})
        volumes = {SOCKET, PGDATA} if db else {SOCKET}
        host = obj["HostConfig"]
        require(set(mounts) == volumes | set(bind) and len(obj["Mounts"]) == len(mounts)
                and all(mounts[p]["Type"] == "volume" and mounts[p]["Driver"] == "local" for p in volumes)
                and all(mounts[p]["Type"] == "bind" and Path(mounts[p]["Source"]) == source
                        and local_path(source) == source for p, source in bind.items())
                and not host["Privileged"] and not host.get("CapAdd") and host["CapDrop"] == ["ALL"]
                and host["SecurityOpt"] == ["no-new-privileges:true"]
                and host["RestartPolicy"]["Name"] == "no", "Service storage or isolation changed.")
        if db:
            require(mounts[PGDATA]["Name"] == self.prefix + "-data" and mounts[PGDATA]["RW"]
                    and not mounts["/policy"]["RW"] and obj["HostConfig"]["NetworkMode"] == "none",
                    "PostgreSQL ownership changed.")
        else:
            ports = obj["HostConfig"]["PortBindings"]
            require(host["NetworkMode"] == "bridge"
                    and ports == {"8000/tcp": [{"HostIp": "127.0.0.1", "HostPort": str(self.state["port"])}]}
                    and not mounts["/control"]["RW"] and not mounts["/packet"]["RW"]
                    and mounts["/prefs"]["RW"], "Reader exposure or mounts changed.")
        return obj

    def service(self, role):
        item = self.state["services"].get(role)
        found = cli("ps", "--no-trunc", "-aq", "--filter", f"name=^/{self.prefix}-{role}$")
        if not found:
            require(not item, "Recorded service missing. Use Recover to reconcile the interrupted operation.")
            return None
        require(item and (item["id"] is None or found == item["id"]), "Foreign service name or changed ID.")
        obj = self._check(role, inspection(found), item["operation"])
        if not item["id"]:
            item["id"] = found
            self.persist()
        return obj

    def start_service(self, role):
        op = secrets.token_hex(16)
        env = {
            "VF_OWNER": self.owner, "VF_OP": op, "VF_PREFIX": self.prefix, "VF_PG": PG,
            "VF_POLICY": self.policy.as_posix(), "VF_CLUSTER": self.state["cluster"],
            "VF_APP": self.release["tag"], "VF_PORT": str(self.state.get("port", 18000)),
            "VF_PACKET": (self.root / "packet").as_posix(), "VF_DATA_ID": self.state["data_id"],
            "VF_CONTROL": self.control.as_posix(), "VF_PREFS": (self.root / "prefs").as_posix(),
            "COMPOSE_DISABLE_ENV_FILE": "1",
        }
        require(self.service(role) is None, "Service already exists.")
        self.state["services"][role] = {"id": None, "operation": op}
        self.persist()
        cli("compose", "--project-name", self.prefix, "-f", str(ROOT / "compose.daily.yaml"),
            "create", "--no-build", "--no-recreate", "--pull", "never", role, env=env,
            step="Create daily " + role)
        obj = self.service(role)
        require(obj["State"]["Status"] == "created", "Service already started outside this operation.")
        cli("start", obj["Id"], step="Start " + role)
        return obj["Id"]

    def stop_role(self, role):
        obj = self.service(role)
        if not obj:
            return
        if role == "reader":
            (self.control / "session.json").unlink(missing_ok=True)
        ident = obj["Id"]
        if obj["State"]["Running"]:
            # No forced kill on timeout. An uncertain stop remains visible for recovery.
            cli("stop", "--timeout", "-1", ident, limit=45, step="Drain " + role)
        done = self._check(role, inspection(ident), self.state["services"][role]["operation"])
        require(done["State"]["Status"] in ("exited", "created") and done["State"]["Pid"] == 0,
                "Service has not settled.")
        clean = done["State"]["ExitCode"] in ((0,) if role == "db" else (0, 143))
        cli("rm", ident, step="Retire " + role)
        require(not cli("ps", "-aq", "--filter", "id=" + ident), "Service retirement incomplete.")
        del self.state["services"][role]
        self.persist(last_exit={"role": role, "exit": done["State"]["ExitCode"], "clean": clean})
        if not clean and obj["State"]["Running"]:
            raise Hold(role + " exited abnormally. Inspect recovery before continuing.")

    def stop(self):
        self.stop_role("reader")
        self.stop_role("db")
        if "socket" in self.state["volumes"]:
            self.retire_volume("socket")
        self.vol("data")
        require(not cli("ps", "-aq", "--filter", f"label={OWNER}={self.owner}"), "Unsettled owned role.")
        return {"state": "stopped", "retained": "database, evidence and settings"}

    def sql(self, sql_text, db="veriforge"):
        return cli("exec", "-i", "--user", "70:70", self.state["services"]["db"]["id"],
                   "psql", "-X", "--no-password", "-v", "ON_ERROR_STOP=1", "-qAt",
                   "-h", SOCKET, "-U", "postgres", "-d", db, data=sql_text.encode(), step="Verify daily database")

    def ensure_db(self):
        self.vol("data")
        obj = self.service("db")
        if obj and not obj["State"]["Running"]:
            require(not self.service("reader"), "Reader lost its database. Stop the workspace before reopening.")
            self.stop_role("db")
            obj = None
        if not obj:
            require(not self.service("reader"), "Stop the disconnected reader first.")
            self._socket()
            ident = self.start_service("db")
            cli("exec", "--user", "70:70", ident, "/bin/sh", "-ec",
                "for i in $(seq 1 100); do pg_isready -q -h /socket -U postgres && exit 0; sleep .25; done; exit 1",
                limit=31, step="Wait for PostgreSQL recovery")
        else:
            ident = obj["Id"]
            self.vol("socket")
        cluster, oid, birth = self.sql(
            "SELECT (pg_control_system()).system_identifier,coalesce((SELECT oid::text FROM pg_database "
            "WHERE datname='veriforge'),'-'),pg_postmaster_start_time()", "postgres").split("|")
        require(cluster == self.state["cluster"] and oid == self.state.get("oid", oid),
                "Wrong database identity. Restore access to the original volume.")
        self.persist(server_start=birth)
        return ident

    def client(self, mode):
        name, uid = {"admit": ("vf_writer", 2), "migrate": ("postgres", 70)}.get(mode, ("vf_reader", 1))
        url = f"postgresql+psycopg://{name}@/veriforge?host=/socket"
        flags = ["--mount", f"type=volume,source={self.prefix}-socket,target=/socket,readonly",
                 "--group-add", "70", "-e", "VERIFORGE_DATABASE_URL=" + url,
                 "-e", "DATABASE_URL=" + url, "-e", "VF_WORKSPACE_ID=" + self.state["data_id"]]
        if mode == "migrate":
            return self.helper("Apply schema to new database", "70:70",
                               [flags, "/opt/app-venv/bin/alembic", "upgrade", "head"], app=True)
        flags += ["--mount", f"type=bind,source={self.root / 'packet'},target=/packet,readonly"]
        return json.loads(self.helper("Daily " + mode, f"{uid}:{uid}", [
            flags, "/opt/app-venv/bin/python", "-m", "veriforge.core.daily_workspace", mode], app=True))

    def probe(self, attempts=1):
        endpoint = f"http://127.0.0.1:{self.state['port']}"
        opener = build_opener(ProxyHandler({}), NoRedirect())
        for n in range(attempts):
            try:
                with opener.open(endpoint + "/api/runtime/status", timeout=2) as response:
                    status = json.loads(response.read(8192))
                require(status["workspace_id"] == self.owner and status["generation"] == self.state["generation"]
                        and status["release_id"] == self.release["head"], "Different application on the local port.")
                require(status["state"] in ("ready", "unpaired", "expired", "withdrawn", "locked", "unavailable"),
                        "Unknown reader state.")
                return {key: status[key] for key in ("state", "generation", "workspace_id", "release_id")} | {
                    "url": endpoint + "/"}
            except (OSError, ValueError):
                if n + 1 < attempts:
                    time.sleep(.4)
        raise Hold("Reader unavailable. Check Docker Desktop and the installed release, then restart the reader.")

    def open(self):
        require(self.state["phase"] == "ready", "Setup incomplete. Use Recover.")
        require(self.state["trusted"], "Access withdrawn. Review and approve this workspace first.")
        self.verify_install()
        self.ensure_db()
        reader = self.service("reader")
        if reader and reader["State"]["Running"]:
            result = self.probe()
            require(result["state"] in ("ready", "unpaired"), "Access ended. Confirm a fresh reader restart.")
            return result
        if reader:
            self.stop_role("reader")
        baseline = self.state["baseline"]
        require(read(self.control / "baseline.json") == baseline, "Stored approval changed.")
        port = choose_port(self.state.get("port", 18000))
        session = dict(workspace_id=self.owner, display_name=self.root.name, generation=secrets.token_hex(16),
                       port=port, pairing_code=f"{secrets.randbelow(100000000):08d}", expires_at=int(time.time()) + 28740)
        if pin := enrolled(self.state):
            session["fifo_sha256"] = pin
        self.persist(port=port, generation=session["generation"], access_expires=session["expires_at"])
        save(self.control / "session.json", session)
        try:
            self.start_service("reader")
            result = self.probe(150)
            require(result["state"] == "unpaired", "New reader is unavailable.")
            return result
        except Exception:
            if self.state["services"].get("reader", {}).get("id"):
                self.stop_role("reader")
            raise
