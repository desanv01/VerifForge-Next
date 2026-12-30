"""Owned study roles. Reuse the daily controller's PG identity, setup and exact stop checks."""
import json
from pathlib import Path
import secrets
import time
from urllib.request import build_opener, ProxyHandler

from .profile import ARITHMETIC, AXI_LITE, FIFO, GUIDED, RISCV, FIRMWARE, RECOVERY, VIVADO, PROFILES
from daily.runtime import Runtime, OP, OWNER, NoRedirect, choose_port
from daily.support import ROOT, Hold, cli, digest, files, image_id, local_path, read, require, save

ROLES = ("api", "worker", "simulator", "broker")
USERS = {"api": "2:2", "worker": "1:1", "simulator": "1000:1000", "broker": "1000:1000"}
SEAL = "ALTER ROLE vf_api NOLOGIN; ALTER ROLE vf_worker NOLOGIN;"
BROKER_COMMAND = ["--port", "0", "--unixsocket", "/broker/valkey", "--unixsocketperm", "770",
                  "--save", "", "--appendonly", "no", "--maxmemory", "64mb", "--maxmemory-policy", "noeviction"]


def _bind_matches(source, expected):
    # Docker Desktop reports direct --mount paths in its Linux VM namespace.
    folder = local_path(expected)
    alias = "/run/desktop/mnt/host/" + folder.drive[0].lower() + folder.as_posix()[2:]
    return folder == expected and (source == alias or Path(source) == folder)


COUNT = """SELECT (SELECT count(*) FROM attempts WHERE execution_status IN ('queued','running')) +
                   (SELECT count(*) FROM evidence_exports WHERE status IN ('queued','running'))"""


class StudyRuntime(Runtime):
    def __init__(self, state, profile=FIFO):
        super().__init__(state)
        require(profile in PROFILES, "Unknown study profile.")
        self.profile = profile
        if profile == GUIDED:
            require(state.get("mode") in {"live", "rehearsal"}, "Unknown Guided disclosure mode.")
        self.count = COUNT
        if profile == VIVADO:
            self.count = "SELECT count(*) FROM vivado_attempts WHERE status IN ('queued','running','cancelling')"
        if profile in (RISCV, FIRMWARE):
            self.count = f"SELECT count(*) FROM {profile.slug}_jobs WHERE status IN ('queued','running','cancelling')"
        if profile == GUIDED:
            self.count += " + (SELECT count(*) FROM guided_calls WHERE state IN ('pending','claimed','invoked'))"
        if profile in (ARITHMETIC, AXI_LITE):
            self.count += " + (SELECT count(*) FROM repair_jobs WHERE status='active')"
        self.prefix = f"vf-{profile.slug}-" + self.owner
        self.record = profile.storage / "Registry" / (self.owner + ".json")
        self.control = self.record.parent / self.owner / "control"
        if profile == GUIDED:
            self.authority = profile.storage / "Budget" / "group-08-s1"
        self.policy = self.record.parent / self.owner / "policy"
        self.artifacts = self.root / "artifacts"

    def verify_install(self, compute=False):
        if self.profile == VIVADO and compute:
            from .recovery_decisions import controller_inputs
            require(controller_inputs() == self.release.get("controller"),
                    "Install the matching Vivado controller before enabling a rehearsal.")
        for key in ("image", "pg") + (("scheduler", "simulator") if compute else ()):
            require(image_id(self.release[key]) == self.release[key], f"Restore the pinned {key} image.")
        require(digest((ROOT / "compose.daily.yaml").read_bytes()) == self.release["compose"]
                and files(self.policy) == self.release["policy"], "Controller or PostgreSQL policy changed.")
        for path in (self.policy, self.control, self.artifacts):
            require(local_path(path) == path and path.is_dir(), "Invalid study workspace storage.")

    def _image(self, role):
        return self.release[{"broker": "scheduler", "simulator": "simulator"}.get(role, "image")]

    def _study_tools(self):
        tools = self.release["versions"]["simulator"]["qualification"]
        return f"VF_{self.profile.slug.upper()}_TOOLS_SHA256=" + digest(json.dumps(tools, sort_keys=True, separators=(",", ":")).encode())

    def _mounts(self, role):
        if role in ("broker", "simulator"):
            return {"broker" if role == "broker" else "rpc": True}
        return {"socket": False, "control": False, "artifacts": role == "worker",
                **({"rpc": False, "broker": False} if role == "worker" else {}),
                **({"authority": False} if self.profile == GUIDED and role == "api"
                   and self.state["mode"] == "live" else {})}

    def _mount(self, name, writable):
        bind = name in {"control", "artifacts", "authority"}
        source = getattr(self, name) if bind else self.prefix + "-" + name
        return ["--mount", f"type={'bind' if bind else 'volume'},source={source},target=/{name}"
                + ("" if bind else ",volume-nocopy") + ("" if writable else ",readonly")]

    def _check(self, role, obj, op):
        if role == "db":
            return super()._check(role, obj, op)
        conf, host = obj["Config"], obj["HostConfig"]
        ports = {"8000/tcp": [{"HostIp": "127.0.0.1", "HostPort": str(self.state["port"])}]} if role == "api" else {}
        require(obj["Name"] == "/" + self.prefix + "-" + role and obj["Image"] == self._image(role)
                and conf["User"] == USERS[role] and conf["Labels"].get(OP) == op
                and conf["Labels"].get(OWNER) == self.owner and host["ReadonlyRootfs"]
                and not host["Privileged"] and not host.get("CapAdd") and host["CapDrop"] == ["ALL"]
                and host["NetworkMode"] == ("bridge" if role == "api" else "none")
                and (host["PortBindings"] or {}) == ports and host["RestartPolicy"]["Name"] == "no"
                and host["SecurityOpt"] == ["no-new-privileges:true"], "Unexpected study role or exposure.")
        commands = {"api": ["python", "-m", self.profile.api],
                    "worker": ["python", "-m", self.profile.worker],
                    "simulator": ["python", "-m", self.profile.simulator], "broker": BROKER_COMMAND}
        groups = {"api": ["70"], "worker": ["70", "1000"]}
        temp = {"/tmp": self._tmpfs(role)}
        if role == "broker":
            temp["/data"] = "rw,noexec,nosuid,nodev,size=16m,mode=1777"
        require(conf["Cmd"] == commands[role] and (conf.get("Entrypoint") or []) ==
                (["valkey-server"] if role == "broker" else []) and (host.get("GroupAdd") or []) == groups.get(role, [])
                and host["PidsLimit"] == 128 and host["NanoCpus"] == 2_000_000_000 and host["Tmpfs"] == temp
                and host["Memory"] == (2048 if role == "simulator" else 640) * 1024**2 and host["Init"]
                and not host.get("Devices") and not host.get("DeviceRequests"), "Unexpected service command or limits.")
        if role != "broker":
            require(self.profile.release_env + self.release["simulator"] in conf["Env"], "Wrong study release.")
            if self.profile in (RISCV, FIRMWARE):
                require(self._study_tools() in conf["Env"], "Wrong study tool receipt.")
        if role in ("api", "worker"):
            require("VF_SESSION_SHA256=" + self.state["session_pin"] in conf["Env"], "Wrong study generation.")
            if self.profile in (RISCV, FIRMWARE):
                require(f"VF_{self.profile.slug.upper()}_APP=" + self.release["head"] in conf["Env"], "Wrong study application.")
        if self.profile == GUIDED and role == "api":
            require("VF_GUIDED_MODE=" + self.state["mode"] in conf["Env"] and
                    "VF_GUIDED_APP=" + self.release["head"] in conf["Env"], "Incorrect Guided mode.")
        mounts = {m["Destination"]: m for m in obj["Mounts"] if m["Type"] != "tmpfs"}
        require(set(mounts) == {"/" + name for name in self._mounts(role)}, "Unexpected study mount.")
        for name, writable in self._mounts(role).items():
            m = mounts["/" + name]
            expected = (m["Type"] == "bind" and _bind_matches(m["Source"], getattr(self, name))
                        if name in {"control", "artifacts", "authority"} else
                        m["Type"] == "volume" and m["Name"] == self.prefix + "-" + name)
            require(expected and m["RW"] == writable, "Study role storage mismatch.")
        return obj

    def _channel(self, kind):
        name = self.vol(kind, create=True)
        self.unused(name)
        self.helper("Prepare private study socket", "0:0", [self._mount(kind, True),
                    "/bin/sh", "-ec", f"chmod 0750 /{kind} && chown 1000:1000 /{kind}"], chown=True)

    def _tmpfs(self, role):
        spec = "noexec,size=64m"
        if role == "simulator":
            spec = "exec,size=128m" if self.profile in (RISCV, FIRMWARE) else "exec,size=512m"
        return "rw,nosuid,nodev,mode=1777," + spec

    def _start(self, role):
        require(role in ROLES and self.service(role) is None, "Study service already exists.")
        op = secrets.token_hex(16)
        args = ["create", "--pull", "never", "--name", self.prefix + "-" + role, "--init",
                "--label", OWNER + "=" + self.owner, "--label", OP + "=" + op,
                "--user", USERS[role], "--cap-drop", "ALL", "--read-only", "--security-opt", "no-new-privileges:true",
                "--cpus", "2", "--pids-limit", "128", "--memory", "2g" if role == "simulator" else "640m",
                "--network", "bridge" if role == "api" else "none",
                "--tmpfs", "/tmp:" + self._tmpfs(role)]
        for name, writable in self._mounts(role).items():
            args += self._mount(name, writable)
        if role != "broker":
            args += ["-e", self.profile.release_env + self.release["simulator"]]
            if self.profile in (RISCV, FIRMWARE):
                args += ["-e", self._study_tools()]
        command = []
        if role == "broker":
            args += ["--tmpfs", "/data:rw,noexec,nosuid,nodev,size=16m,mode=1777", "--entrypoint", "valkey-server"]
            command = BROKER_COMMAND
        elif role != "simulator":
            account = "vf_worker" if role == "worker" else ("vf_api" if self.state["compute"] else "vf_history")
            if self.profile in (RISCV, FIRMWARE):
                args += ["-e", f"VF_{self.profile.slug.upper()}_APP=" + self.release["head"]]
            args += ["--group-add", "70", "-e", f"VERIFORGE_DATABASE_URL=postgresql+psycopg://{account}@/veriforge?host=/socket",
                     "-e", "VERIFORGE_ARTIFACT_ROOT=/artifacts", "-e", "VF_SESSION_SHA256=" + self.state["session_pin"]]
            if role == "worker":
                args += ["--group-add", "1000"]
                command = ["python", "-m", self.profile.worker]
            else:
                args += ["-p", f"127.0.0.1:{self.state['port']}:8000"]
                if self.profile == GUIDED:
                    args += ["-e", "VF_GUIDED_MODE=" + self.state["mode"],
                             "-e", "VF_GUIDED_APP=" + self.release["head"]]
                command = ["python", "-m", self.profile.api]
        self.state["services"][role] = {"id": None, "operation": op}
        self.persist()
        ident = cli(*args, self._image(role), *command, step="Prepare study " + role)
        obj = self.service(role)
        require(obj and obj["Id"] == ident and obj["State"]["Status"] == "created", "Ambiguous role creation.")
        cli("start", ident, step="Start study " + role)

    def admin(self, operation):
        require(self.profile != RECOVERY or operation == "seed", "Use the controlled settlement protocol.")
        commands = {
            "seed": "from veriforge.core import catalog,database\nwith database.session_factory(database.make_engine()).begin() as s: catalog.seed_catalog(s)",
            "seal-guided": "from veriforge.core.guided_owner import seal; seal()",
            "revoke": f"from {self.profile.worker} import revoke; revoke()",
        }
        self.helper("Study " + operation, "70:70", [
            self._mount("socket", False) + ["-e", "VERIFORGE_DATABASE_URL=postgresql+psycopg://postgres@/veriforge?host=/socket"],
            "/opt/app-venv/bin/python", "-c", commands[operation]], app=True)

    def probe(self, attempts=1):
        endpoint = f"http://127.0.0.1:{self.state['port']}"
        opener = build_opener(ProxyHandler({}), NoRedirect())
        for i in range(attempts):
            try:
                with opener.open(endpoint + "/api/runtime/status", timeout=2) as response:
                    status = json.loads(response.read(8192))
                require(status["workspace_id"] == self.owner and status["generation"] == self.state["generation"]
                        and status["release_id"] == self.release["simulator"], "Wrong study service.")
                require(status["state"] in ("ready", "unpaired"), "Restart this workspace to obtain fresh access.")
                return {"url": endpoint + "/", "state": status["state"], "workspace_id": self.owner,
                        "generation": self.state["generation"], "release": self.release["head"],
                        "compute": self.state["compute"]}
            except (OSError, ValueError):
                if i + 1 < attempts:
                    time.sleep(.4)
        raise Hold("Study Workbench unavailable. Stop and check the installed release.")

    def open(self, compute=False):
        if self.profile == VIVADO:
            require(not (compute and self.state.get("snapshot")), "Vivado restores are history only.")
        if self.profile == RECOVERY:
            require(not (compute and self.state.get("snapshot")), "Recovery restores are history only.")
        require(self.state["phase"] == "ready", "Complete study setup first.")
        require(not (compute and self.profile == GUIDED and self.state.get("snapshot")),
                "Restored Guided workspaces are read-only. Select the original to run studies.")
        require(not (compute and self.profile in (RISCV, FIRMWARE) and self.state.get("snapshot")),
                "Restored study workspaces are read-only. Select the original to run studies.")
        self.verify_install(compute)
        if self.profile == GUIDED:
            from guided.privacy import private_storage
            local_path(self.authority).mkdir(parents=True, exist_ok=True)
            private_storage(GUIDED.storage, self.record.parent, self.control, self.authority)
        if self.state["services"].get("api"):
            require(self.state["compute"] == compute, "Stop the current session before switching execution mode.")
            return self.probe()
        require(not any(k in self.state["services"] for k in ROLES), "Use Stop to settle an earlier session.")
        available = None
        if self.profile in (RISCV, FIRMWARE):
            if self.profile == FIRMWARE:
                from .firmware import capacity
                available = capacity(self.root)
            else:
                from .riscv import capacity
                available = capacity()
            require(not compute or not available["reason"], available["reason"] or "Check study resources.")
        if self.profile == VIVADO:
            from .vivado_host import capacity
            available = capacity(self.root)
            require(not compute or not available["reason"], available["reason"] or "Check rehearsal capacity.")
        settle = self.profile in (RISCV, FIRMWARE, VIVADO) and not self.state["services"]
        try:
            return self._open_session(compute, available)
        except Exception:
            if settle and (self.state["services"] or self.state.get("compute")):
                self.stop(cancel=True)
            raise

    def _open_session(self, compute, available):
        self.ensure_db()
        if self.profile == RECOVERY and not compute and self.sql("SELECT state FROM recovery_cases") == "interrupted":
            from .recovery_custody import seal
            intact = seal(self, interrupted=True)
        else:
            intact = self.seal()
        if self.profile in (RISCV, FIRMWARE):
            require(not compute or intact, "Check damaged study evidence in history before running studies.")
        session = dict(workspace_id=self.owner, display_name=self.root.name, generation=secrets.token_hex(16),
                       port=choose_port(self.state.get("port", self.profile.port)), pairing_code=f"{secrets.randbelow(100000000):08d}",
                       compute=compute, expires_at=int(time.time()) + 28740)
        if self.profile in (RISCV, FIRMWARE):
            session["capacity"] = available
        if self.profile in (AXI_LITE, RISCV, FIRMWARE):
            session["profile"] = self.profile.slug
        if self.profile == RECOVERY:
            from .recovery_observer import capacity
            session.update(profile="recovery", mode=self.state["mode"], app_head=self.release["head"],
                           source_workspace=self.state.get("source_workspace", self.owner),
                           restored=bool(self.state["snapshot"]), versions=self.release["versions"],
                           capacity=capacity(self.root))
        if self.profile == VIVADO:
            from .vivado_host import discovery
            session.update(profile="vivado", mode="rehearsal", app_head=self.release["head"],
                           source_workspace=self.state["source_workspace"], capacity=available,
                           restored=bool(self.state["snapshot"]), versions=self.release["versions"],
                           discovery=discovery())
        path = self.control / "session.json"
        (self.control / "drain").unlink(missing_ok=True)
        save(path, session)
        self.persist(generation=session["generation"], port=session["port"], compute=compute,
                     session_pin=digest(path.read_bytes()))
        if compute:
            self.sql("ALTER ROLE vf_api LOGIN; ALTER ROLE vf_worker LOGIN;" +
                     (" ALTER ROLE vf_guided LOGIN;" if self.profile == GUIDED else ""))
            self._channel("broker")
            self._channel("rpc")
            for role in ("broker", "simulator", "worker"):
                self._start(role)
            # A real worker publication must cross the same read-only API mount.
            for _ in range(180):
                try:
                    ready = read(self.artifacts / f".{self.profile.adapter}-ready")
                    if ready["generation"] == session["generation"] and all(
                            ready[key] for key in ("worker", "queue", "simulator", "export")):
                        break
                except (OSError, ValueError, Hold):
                    pass
                time.sleep(.5)
            else:
                raise Hold("Study worker or simulator unavailable. Use Stop, check Docker resources and retry.")
        self._start("api")
        result = self.probe(150)
        if compute:
            require(cli("exec", self.state["services"]["api"]["id"], "python", "-c",
                        f"from {self.profile.worker} import readiness; print(all(readiness().values()))")
                    == "True", "API cannot read worker handoff. Check storage permissions.")
        return result

    def seal(self):
        if self.profile == RECOVERY:
            from .recovery_custody import seal
            return seal(self)
        if self.profile == VIVADO:
            from .vivado_host import seal
            return seal(self)
        guided = self.profile == GUIDED
        self.sql(SEAL + (" ALTER ROLE vf_guided NOLOGIN;" if guided else ""))
        writers = "'vf_api','vf_worker'" + (",'vf_guided'" if guided else "")
        require(self.sql(f"SELECT count(*) FROM pg_stat_activity WHERE usename IN ({writers})") == "0",
                "Study writer still connected.")
        if self.profile == FIRMWARE:
            # Only the cold owner can read the complete catalogue with both writers
            # fenced. Reject schema drift before recovery, login or a new backup.
            from daily.backup import _census
            pin = _census(self, fifo_studies=True)["schema_sha256"]
            require(pin == self.state.get("schema"), "Firmware schema changed. Restore a verified backup.")
        if guided:
            from guided.privacy import verify_roles
            verify_roles(self)
            self.admin("seal-guided")
        if self.sql(self.count) != "0":
            self.admin("revoke")
        require(self.sql(self.count) == "0", "Interrupted work still pending.")
        if self.profile in (RISCV, FIRMWARE):
            from .publications import reconcile_study
            return reconcile_study(self, self.profile.slug)
        if self.profile in (AXI_LITE, GUIDED):
            from .publications import reconcile
            return reconcile(self, guided=guided)
        return True

    def drain(self):
        if self.state.get("compute") and self.state["services"].get("api"):
            # Mutating transactions hold a shared lock while admitting work.
            fence = self.control / "drain"
            fence.touch()
            try:
                require(self.service("db") and self.sql(
                    "BEGIN; SET LOCAL lock_timeout='5s'; SELECT pg_advisory_xact_lock(50505); "
                    + self.count + "; COMMIT;") == "0", "Work is active. Wait or select Cancel and stop.")
            except BaseException:
                fence.unlink(missing_ok=True)
                raise

    def restart_api(self):
        require(self.state["services"].get("api"), "Open this workspace before restarting its API.")
        self.drain()
        # The old process and its pairing proofs must be gone before reopening
        # admission. Keep the existing deadline and the same worker generation.
        self.stop_role("api")
        self._start("api")
        result = self.probe(150)
        (self.control / "drain").unlink(missing_ok=True)
        return result

    def stop(self, *, cancel=False):
        if self.profile == RECOVERY and {"broker", "rpc"}.intersection(self.state["volumes"]):
            require(not self.state.get("withdrawn") and self.state["services"].get("db")
                    and self.sql("SELECT state FROM recovery_cases") in {"fresh", "sealed", "cancelled", "reconciled"},
                    "Preserve the interrupted generation until authorized settlement.")
        if not cancel:
            self.drain()
        (self.control / "session.json").unlink(missing_ok=True)
        for role in ROLES:
            if role in self.state["services"]:
                self.stop_role(role)
        for kind in ("broker", "rpc"):
            if kind in self.state["volumes"]:
                self.retire_volume(kind)
        try:
            if self.state["phase"] == "ready" and self.state.get("compute"):
                self.ensure_db()
                self.seal()
        except Exception:
            if self.profile in (FIRMWARE, VIVADO):
                # Writers are gone. Keep the error and the evidence, but never
                # strand PostgreSQL when the cold schema check rejects a release.
                self.persist(compute=False)
                super().stop()
            raise
        self.persist(compute=False)
        return super().stop()
