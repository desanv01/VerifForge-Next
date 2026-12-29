"""Isolated synthetic PostgreSQL 16 only. No externally selected mount, SQL or image."""
import io
import json
import os
from pathlib import Path
import re
import subprocess
import tarfile
import time
from contextlib import contextmanager

from .census import REVISIONS
from .pg_tools import ALPINE_IMAGE, ALPINE_TOOLS

PG = ALPINE_IMAGE
TOOLS = "sha256:42fcbcf500b8bc5755ab55af0698bcd97088a035cfcec9979e69171b11ec8147"
DATA = "/var/lib/postgresql/data"
SOCKET = "/var/run/postgresql"
LABEL = "org.veriforge.rehearsal"
ROLES = """CREATE ROLE vf_reader LOGIN;
ALTER ROLE vf_reader SET default_transaction_read_only=on;
GRANT pg_read_all_data TO vf_reader;
"""
# Peer maps Linux 'postgres' to the maintenance role. No password or network listener.
INIT = f"""
test -z "$(ls -A "$PGDATA")"
{ALPINE_TOOLS['initdb']} -D "$PGDATA" --auth-local=peer --auth-host=reject --locale=C -E UTF8 >/dev/null
"""
START = f"""
exec {ALPINE_TOOLS['postgres']} -c listen_addresses='' -c unix_socket_directories=/var/run/postgresql \
 -c statement_timeout=90000 -c idle_in_transaction_session_timeout=60000
"""
MIGRATOR = """
import alembic, sqlalchemy, psycopg, sys, tarfile, os
from alembic import command, config
if (alembic.__version__,sqlalchemy.__version__,psycopg.__version__) != ('1.20.1','2.1.6','3.3.6'):
    raise ValueError('Unexpected tool versions')
with tarfile.open(fileobj=sys.stdin.buffer,mode='r|') as stream:
    stream.extractall('/tmp',filter='data')
os.chdir('/tmp')
sys.path.insert(0,'/tmp/src')
import veriforge.core.database
if veriforge.core.database.__file__!='/tmp/src/veriforge/core/database.py':
    raise ValueError('Unexpected migration module')
engine=sqlalchemy.create_engine('postgresql+psycopg://postgres@/veriforge?host=/var/run/postgresql')
with engine.begin() as connection:
    guard=open('guard.sql',encoding='utf-8').read()
    if guard:
        connection.exec_driver_sql(guard,execution_options={"no_parameters":True})
        connection.exec_driver_sql("CREATE ROLE vf_upgrade NOLOGIN")
        connection.exec_driver_sql("GRANT CREATE ON SCHEMA public TO vf_upgrade")
        connection.exec_driver_sql("GRANT SELECT, UPDATE ON alembic_version TO vf_upgrade")
        connection.exec_driver_sql("GRANT REFERENCES ON ALL TABLES IN SCHEMA public TO vf_upgrade")
        connection.exec_driver_sql("SET LOCAL ROLE vf_upgrade")
        if connection.exec_driver_sql("SELECT current_user").scalar_one()!="vf_upgrade":
            raise RuntimeError('Missing upgrade role')
    cfg=config.Config('alembic.ini')
    cfg.attributes['connection']=connection
    command.upgrade(cfg,sys.argv[1])
    if guard:
        connection.exec_driver_sql("RESET ROLE")
        connection.exec_driver_sql("REASSIGN OWNED BY vf_upgrade TO postgres")
        connection.exec_driver_sql("REVOKE CREATE ON SCHEMA public FROM vf_upgrade")
        connection.exec_driver_sql("REVOKE ALL ON ALL TABLES IN SCHEMA public FROM vf_upgrade")
        connection.exec_driver_sql("DROP ROLE vf_upgrade")
"""


def require(value, message):
    if not value:
        raise ValueError(message)


def migration_input(base: Path, guard=''):
    """Only packaged migration dependencies enter the disposable SQL client."""
    files = [base / "alembic.ini", base / "src/veriforge/core/database.py",
             base / "src/veriforge/__init__.py", base / "src/veriforge/core/__init__.py",
             base / "src/veriforge/core/repair_models.py", base / "src/veriforge/core/eda_repair_models.py",
             base / "migrations/env.py", *sorted((base / "migrations/versions").glob("*.py"))]
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        sql=guard.encode()
        member=tarfile.TarInfo("guard.sql")
        member.size=len(sql)
        tar.addfile(member, io.BytesIO(sql))
        for path in files:
            raw = path.read_bytes().replace(b"\r\n", b"\n")
            member = tarfile.TarInfo(path.relative_to(base).as_posix())
            member.size = len(raw)
            tar.addfile(member, io.BytesIO(raw))
    return buf.getvalue()


class Engine:
    def __init__(self, run_id, base, *, pg=PG, tools=TOOLS):
        require(re.fullmatch("[0-9a-f]{32}", run_id), "Invalid rehearsal")
        require(all(re.fullmatch("sha256:[a-f0-9]{64}", s) for s in (pg, tools)), "Invalid image")
        self.prefix = "vf-h-" + run_id
        self.label = LABEL + "=" + run_id
        self.pg, self.tools, self.base = pg, tools, base
        self.bundle = migration_input(base)
        self.cmd = ["docker", "--context", "desktop-linux" if os.name == "nt" else "default"]
        self.env = {k:v for k,v in os.environ.items() if k.upper() in {
            "PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "USERPROFILE", "HOME",
            "LOCALAPPDATA", "APPDATA", "PROGRAMDATA", "PROGRAMFILES", "TEMP", "TMP", "COMSPEC"}}
        self.flags = ["--pull=never", "--rm", "--read-only", "--network", "none",
                      "--cpus", "2", "--memory", "2g", "--pids-limit", "128",
                      "--security-opt", "no-new-privileges", "--label", self.label,
                      "--tmpfs", "/tmp:rw,nosuid,nodev,size=64m"]

    def call(self, *args, data=b"", timeout=60):
        result = subprocess.run([*self.cmd,*args], input=data, capture_output=True,
                                timeout=timeout, env=self.env)
        if result.returncode:
            if os.name=="posix" and args[0]=="run" and self.tools in args:
                # Only the ephemeral Linux fixture client, never a host command or a data dump.
                lines=result.stderr.decode(errors="replace").splitlines()
                for line in lines[-6:]:
                    print(line[:240],flush=True)
            raise RuntimeError(f"Isolated {args[0]} failed ({result.returncode})")
        return result.stdout

    def text(self, *args, **kwargs):
        return self.call(*args, **kwargs).decode().strip()

    def volume(self, name):
        require(re.fullmatch(r"(source|a|b|c)-(db|files)", name), "Unknown volume")
        return self.prefix + "-" + name

    def create(self, name):
        target = self.volume(name)
        require(not self.text("volume", "ls", "-q", "--filter", "name=^"+target+"$"),
                "Destination already exists")
        require(self.text("volume", "create", "--label", self.label, target) == target,
                "Volume creation not confirmed")
        self.check(target)
        return target

    def check(self, *targets):
        rows = json.loads(self.text("volume", "inspect", *targets))
        require(len(set(targets)) == len(targets)
                and len({v.get("Mountpoint") for v in rows}) == len(targets), "Aliased volume")
        require(len(rows) == len(targets), "Volume missing")
        for name, row in zip(targets, rows, strict=True):
            require(row["Name"] == name and row["Driver"] == "local" and not row["Options"]
                    and row.get("Scope") == "local" and name.startswith(self.prefix+"-")
                    and row.get("Mountpoint","").endswith("/"+name+"/_data")
                    and row["Labels"].get(LABEL) == self.prefix[5:], "Unowned volume")

    def settle(self):
        """Reconcile after any CLI timeout. A label by itself never authorizes stopping a client."""
        clients = self.text("ps","-aq","--no-trunc","--filter","label="+self.label).splitlines()
        for cid in clients:
            require(re.fullmatch("[a-f0-9]{64}",cid),"Ambiguous client")
            fmt = '{{.Image}} {{.HostConfig.NetworkMode}} {{index .Config.Labels "org.veriforge.rehearsal"}}'
            image,network,owner = self.text("inspect","--format",fmt,cid).split()
            require(image in (self.pg,self.tools) and network=="none" and owner==self.prefix[5:],
                    "Client identity changed")
            mounts = json.loads(self.text("inspect","--format","{{json .Mounts}}",cid))
            for v in mounts:
                if v["Type"]=="tmpfs":
                    continue
                require(v["Type"]=="volume" and (v["Name"].startswith(self.prefix+"-")
                        or re.fullmatch("[a-f0-9]{64}",v["Name"])), "Unexpected mount")
            self.text("stop","-t","45",cid,timeout=70)
        expected = {self.volume(c+"-"+n) for c in ("source","a","b","c") for n in ("db","files")}
        owned = self.text("volume","ls","-q","--filter","label="+self.label).splitlines()
        require(set(owned)<=expected,"Unexpected volume")
        if owned:
            self.check(*owned)
        for _ in range(8):
            if not self.text("ps","-aq","--filter","label="+self.label) and (
                not owned or not self.text("ps","-aq",*(s for n in owned for s in ("--filter","volume="+n)))):
                return
            time.sleep(.5)
        raise RuntimeError("Owned storage remains in use")

    @contextmanager
    def database(self, copy, *, fresh=False, readonly=False):
        db = self.create(copy+"-db") if fresh else self.volume(copy+"-db")
        self.check(db)
        require(not self.text("ps","-aq","--filter","volume="+db), "Storage already mounted")
        spec = [*self.flags, "-v", db+":"+DATA, "-v", SOCKET]
        if fresh:
            self.call("run", *spec, "--entrypoint", "sh", self.pg, "-ec",
                      'test -z "$(ls -A "$PGDATA")"; chown 70:70 "$PGDATA"')
        cmd = (INIT if fresh else "") + START
        if readonly:
            cmd = cmd.rstrip() + " -c default_transaction_read_only=on"
        cid = self.text("run", "-d", *spec, "--user", "70:70", "--entrypoint", "sh",
                        self.pg, "-ec", cmd)
        require(re.fullmatch("[0-9a-f]{64}",cid), "Unconfirmed container")
        try:
            client = Database(self, cid)
            for _ in range(35):
                try:
                    if client.sql("SELECT 1", "postgres") == "1":
                        break
                except RuntimeError:
                    time.sleep(.5)
            else:
                raise RuntimeError("Database not ready")
            if fresh:
                client.sql("CREATE DATABASE veriforge;", "postgres")
                client.sql(ROLES)
            yield client
        finally:
            require(self.text("stop","-t","45",cid,timeout=70) == cid, "Stop not acknowledged")
            for _ in range(10):
                if not self.text("ps","-aq","--filter","volume="+db):
                    break
                time.sleep(.5)
            else:
                raise RuntimeError("Database not released")


class Database:
    def __init__(self, engine, cid):
        self.engine, self.cid = engine, cid

    def sql(self, statement, db="veriforge"):
        return self.engine.text("exec","-i",self.cid,ALPINE_TOOLS["psql"],"-X","-qAt","-v","ON_ERROR_STOP=1",
                                "-U","postgres","-d",db,data=statement.encode(),timeout=110)

    def prove_withdrawal(self):
        # PostgreSQL must deny a real attempt to use the consumed role, even
        # from the privileged bootstrap connection. A transport error is not a denial.
        result = self.sql("""
            DO $check$
            BEGIN
                IF EXISTS(SELECT FROM pg_roles WHERE rolname='vf_upgrade') THEN
                    RAISE EXCEPTION 'Writer retained';
                END IF;
                BEGIN
                    EXECUTE 'SET LOCAL ROLE vf_upgrade';
                    RAISE EXCEPTION 'Writer usable';
                EXCEPTION WHEN invalid_parameter_value OR undefined_object THEN
                    NULL;
                END;
            END $check$;
            SELECT 'withdrawn';
        """)
        require(result=="withdrawn","Upgrade role not revoked")

    def migrate(self, revision, *, guard=''):
        e = self.engine
        require(migration_input(e.base)==e.bundle,"Migration inputs changed")
        out=io.BytesIO()
        with tarfile.open(fileobj=io.BytesIO(e.bundle),mode="r:") as frozen, tarfile.open(fileobj=out,mode="w") as tar:
            for member in frozen:
                if member.name=="guard.sql":
                    member.size=len(guard.encode())
                    tar.addfile(member,io.BytesIO(guard.encode()))
                else:
                    tar.addfile(member,frozen.extractfile(member))
        payload=out.getvalue()
        mounts = json.loads(e.text("inspect","--format","{{json .Mounts}}", self.cid))
        sock, = (v["Name"] for v in mounts if v["Destination"] == SOCKET)
        require(re.fullmatch("[0-9a-f]{64}",sock), "Unverified socket")
        e.call("run","-i",*e.flags,"--user","70:70","-v",sock+":"+SOCKET+":ro",
               "--entrypoint","python", e.tools,"-I","-B","-c",MIGRATOR,REVISIONS[revision],
               data=payload,timeout=180)
