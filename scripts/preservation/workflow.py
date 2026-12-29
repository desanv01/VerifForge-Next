"""One-shot, positively selected synthetic custody chain. No import of user paths."""
from datetime import UTC, datetime
import io
import json
import os
from pathlib import Path
import shutil
import time
import zipfile

from . import adopt, capture, census, compare, fixtures, readback
from .capture import commit, encoded, metadata, sha
from .engine import Engine, require
from .journal import read_file
from .pg_tools import ALPINE_IMAGE, ALPINE_TOOLS, PG_VERSION

GIB = 1024**3
KINDS = ("capture","restore","clone","migrate","recover","publish")


def now():
    return datetime.now(UTC).isoformat()


def digest(value):
    return sha(encoded(value))


def host_free():
    if os.name == "nt":
        import ctypes
        values = (ctypes.c_uint64 * 8)()
        values[0] = 64
        require(ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(values)), "Memory unavailable")
        return values[2]
    return int(next(x.split()[1] for x in Path("/proc/meminfo").read_text().splitlines()
                    if x.startswith("MemAvailable:"))) * 1024


def capacity(e, folder):
    host_disk, host_memory = shutil.disk_usage(folder).free, host_free()
    require(host_disk >= 8*GIB and host_memory >= 2*GIB, "Insufficient host resources")
    # Only the reviewed Alpine layout is admitted. A helper's client directory
    # must never become a fallback for a missing source binary.
    checks = "\n".join(f"test -x {path}\n{path} --version" for path in ALPINE_TOOLS.values())
    raw = e.text("run",*e.flags,"--entrypoint","sh",e.pg,"-ec",
                 "export LC_ALL=C\ndf -Pk /var/lib/postgresql/data | tail -1\n"
                 "grep MemAvailable /proc/meminfo\n" + checks)
    disk, mem, *tools = raw.splitlines()
    disk, mem = int(disk.split()[3])*1024, int(mem.split()[1])*1024
    expected = [f"{name} (PostgreSQL) {PG_VERSION}" for name in ALPINE_TOOLS]
    require(disk>=8*GIB and mem>=2*GIB and tools==expected, "Engine capacity or tools differ")
    return dict(host_disk=host_disk,host_memory=host_memory,docker_disk=disk,docker_memory=mem,tools=tools)


def engine_pin(e):
    if os.name == "nt":
        endpoint = e.text("context","inspect","desktop-linux","--format","{{.Endpoints.docker.Host}}")
        require(endpoint == "npipe:////./pipe/dockerDesktopLinuxEngine", "Non-local engine")
    info = e.text("info","--format","{{.ID}} {{.OSType}} {{.Architecture}}")
    require(info.endswith(" linux x86_64"), "Unsupported Docker platform")
    # Linux CI can resolve the pinned manifest to a platform-specific image ID.
    if e.pg != ALPINE_IMAGE:
        require(os.name == "posix" and
                e.text("image","inspect","postgres@"+ALPINE_IMAGE,"--format","{{.Id}}") == e.pg,
                "PostgreSQL image does not match the reviewed Alpine profile")
    require(e.text("image","inspect",e.pg,e.tools,"--format","{{.Id}}").splitlines()
            == [e.pg,e.tools], "Local images differ")
    return sha(info.encode())


def steps(revision):
    require(revision in census.REVISIONS,"Unsupported revision")
    return tuple("verify" if s=="migrate" and revision=="15" else s for s in KINDS)


class Workflow:
    def __init__(self, root, revision, release, engine: Engine):
        self.root, self.revision, self.release, self.e = root, revision, release, engine
        self.private = root / "vault"
        self.public = root / "review"
        self.steps = steps(revision)
        self.art = fixtures.artifacts()
        self.config = dict(run=engine.prefix,revision=revision,release=release,
                           pg=engine.pg,tools=engine.tools,provenance="synthetic",
                           migration=sha(engine.bundle),
                           checker=digest({p.name:sha(p.read_bytes().replace(b"\r\n",b"\n"))
                                           for p in Path(__file__).parent.glob("*.py")}))
        self.checks = []
        self.summary = {}
        self.snapshots = {}
        self.tip = digest(self.config)
        self.done = []
        self.engine = None
        self.preflight = None
        self.owns_resources = False

    def save(self, name, obj):
        return commit(self.private / (name+".json"),encoded(obj))

    def check(self, name, expected, actual):
        self.checks.append(dict(name=name,expected=str(expected),observed=str(actual),match=expected==actual))
        if expected!=actual:
            raise census.EvidenceMismatch("Verification mismatch")

    def availability(self):
        e = self.e
        try:
            ready = self.engine is not None and shutil.disk_usage(self.root).free >= 8*GIB and host_free() >= 2*GIB
        except (OSError, ValueError):
            ready = False
        reason = "Preflight passed. Requires 8 GiB free storage and 2 GiB available memory."
        if not ready:
            reason = "Check local engine, pinned tools, 8 GiB disk and 2 GiB available memory."
        stage = self.steps[len(self.done)] if len(self.done)<len(self.steps) else "done"
        source, target = {
            "capture": ("New synthetic fixture "+self.revision,"source-db and source-files, then sealed archive"),
            "restore": ("Verified cold archive","a-db and a-files for verification"),
            "clone": ("Verified cold archive","b-db and b-files for adoption"),
            "migrate": ("b-db at "+self.revision,"b-db only, transactional upgrade to 15"),
            "verify": ("b-db at 15","Read-only verification record without upgrade"),
            "recover": ("b-db and b-files","Registered backup, c-db and c-files"),
            "publish": ("Retained A, B, C and backup","Read-only report, history and downloads"),
            "done": ("Verified synthetic copies","Saved read-only history"),
        }[stage]
        return dict(ready=ready,reason=reason,source=e.prefix+" / "+source,
                    destination=e.prefix+" / "+target,pin=self.tip)

    def precheck(self):
        self.engine = engine_pin(self.e)
        require(not self.e.text("volume","ls","-q","--filter","name=^"+self.e.prefix)
                and not self.e.text("ps","-aq","--filter","label="+self.e.label),"Run collision")
        self.owns_resources = True
        self.preflight = capacity(self.e,self.root)
        self.tip = digest([self.config,self.engine])
        self.save("source-map",dict(self.config,engine=self.engine,
                  volumes={c:[self.e.volume(c+"-"+n) for n in ("db","files")] for c in ("source","a","b","c")}))
        self.save("capture-input-proposal",dict(scope="new disposable fixture only",pin=self.tip,
                                                resources=self.preflight))

    def mark(self, text):
        if self.cancelled():
            raise InterruptedError()
        self.progress(text)

    def observe(self, db, copy, expected_revision):
        if copy=="c":
            snapshot = census.census(db.sql,restored=True)
        elif copy=="adopted" and self.revision!="15":
            snapshot = census.census(db.sql,migrated=True)
            self.summary["B catalog SHA-256"]=census.MIGRATED_15
        else:
            snapshot = census.census(db.sql)
        census.require_match(snapshot["revision"] == expected_revision,"Unexpected revision")
        fixtures.validate(snapshot,start=self.revision)
        witness = readback.independent(db.sql,self.art)
        self.check(copy+" associations",6,witness["distinct_keys"])
        self.save("readback-"+copy,witness)
        self.save("schema-shape-"+copy,snapshot)
        self.snapshots[copy] = snapshot
        return snapshot

    def cold(self, copy):
        return capture.observe(self.e,copy,self.snapshots["source"]["database"]["cluster"],self.art)

    def capture(self):
        self.mark("Creating isolated PostgreSQL 16 fixture")
        e = self.e
        self.save("expected",fixtures.expected(self.revision,self.revision))
        with e.database("source",fresh=True) as db:
            db.migrate(self.revision)
            self.mark("Seeding versioned history and checking restricted reads")
            fixtures.seed(db.sql,self.revision)
            snap = self.observe(db,"source",self.revision)
        capture.write_files(e,"source",self.art)
        self.mark("Checking clean shutdown and sealing both volumes")
        raw, inventory, count = self.cold("source")
        self.archive = commit(self.private/"physical.tar",raw)
        self.inventory = inventory
        manifest = dict(self.config,system=snap["database"],entries=count,bytes=len(raw),
                        archive=self.archive,inventory=inventory,census=digest(snap),
                        artifacts={name:sha(value) for name,value in self.art.items()})
        self.manifest = self.save("manifest",manifest)
        self.mark("Rechecking stopped source against capture")
        self.check("Cold source recheck",inventory,self.cold("source")[1])
        boundary = self.save("clean-boundary",dict(cid=e.prefix,engine=self.engine,restart="no",
                             remote=False,stopped=True,hash=inventory,
                             scope="exclusive disposable volumes and checked mount boundaries"))
        self.boundary = boundary
        self.receipt = self.save("capture-receipt",dict(proposal=self.tip,manifest=self.manifest,
                                boundary=boundary,origin="synthetic",issued=now()))
        self.summary.update({"Source volume":e.volume("source-db"),"Artifact volume":e.volume("source-files"),
            "Capture SHA-256":self.archive,"Verified bytes":str(len(raw)),
            "Writer boundary":"Stopped, socket only, isolated disposable mounts",
            "Checker SHA-256":self.config["checker"],"Capture receipt":self.receipt,
            "Archive entries":str(count),"Engine":"PostgreSQL 16.13"})

    def sealed(self):
        try:
            return self._sealed_bytes()
        except (ValueError,FileNotFoundError) as error:
            raise census.EvidenceMismatch("Missing or changed sealed capture") from error

    def _sealed_bytes(self):
        for name,pin in (("capture-receipt",self.receipt),("manifest",self.manifest),
                         ("clean-boundary",self.boundary)):
            require(sha(read_file(self.private/(name+".json"),4*1024**2))==pin,"Receipt changed")
        data = read_file(self.private/"physical.tar",capture.LIMIT)
        require(sha(data)==self.archive,"Archive differs")
        return data

    def copy(self, copy):
        self.mark("Restoring and verifying sealed physical files on "+copy.upper())
        source = self.snapshots["source"]
        capture.restore(self.e,copy,self.sealed(),self.inventory,source["database"]["cluster"],self.art)
        self.mark("Reading all tables and checking associations in "+copy.upper())
        with self.e.database(copy,readonly=True) as db:
            after = self.observe(db,copy,self.revision)
            compare.verify(source,after,target=self.revision)
        self.check(copy.upper()+" full census",digest(source),digest(after))
        self.save("clone-result-"+copy,dict(before=digest(source),after=digest(after),volume=self.e.volume(copy+"-db")))
        cold = self.cold(copy)[1]
        if copy=="a":
            self.rollback = cold
            self.summary["Rollback"]="A retained at revision "+self.revision
        else:
            self.before_b = cold

    def adopt(self, upgrade):
        self.mark("Binding adoption to copy B and rechecking its catalog")
        self.check("B precondition",self.before_b,self.cold("b")[1])
        with self.e.database("b",readonly=not upgrade) as db:
            before = self.snapshots["b"]
            adopt.guard(db.sql,self.revision)
            if upgrade:
                self.mark("Locking B and applying the reviewed transaction")
                guard = adopt.transaction_guard_sql(self.revision,database=before["database"],
                        epoch=db.sql("SELECT extract(epoch FROM pg_postmaster_start_time())::text"))
                self.mark("Authorizing the locked B transaction")
                request = self.save("migration-submission",dict(target="b",source=self.revision,
                                    guard=sha(guard.encode()),pin=self.tip,time=now()))
                try:
                    db.migrate("15",guard=guard)
                except Exception:
                    self.save("migration-return",dict(outcome="unknown",request=request,time=now()))
                    raise
                self.save("migration-return",dict(outcome="acknowledged",request=request,time=now()))
                db.prove_withdrawal()
                self.summary["Upgrade role"]="Created, used and withdrawn in one transaction"
            self.progress("Checking the committed schema, all prior rows and quarantine")
            after = self.observe(db,"adopted","15")
            compare.verify(before,after,target="15")
        self.after_b = self.cold("b")[1]
        self.check("B destination revision","15",after["revision"])
        self.save("migration",dict(action="upgrade" if upgrade else "no-op",source=self.revision,target="15",
                  before=digest(before),after=digest(after),delta=sorted(after["tables"].keys()-before["tables"].keys())))
        self.summary["Adoption copy"]="B migrated to 15" if upgrade else "B verified at 15 without migration"

    def recover(self):
        self.mark("Checking sealed B and registering a logical backup")
        self.check("B stopped fingerprint",self.after_b,self.cold("b")[1])
        e = self.e
        after = self.snapshots["adopted"]
        with e.database("b",readonly=True) as db:
            compare.verify(after,census.census(db.sql,**({"migrated":True} if self.revision!="15" else {})),target="15")
            dump = e.call("exec",db.cid,ALPINE_TOOLS["pg_dump"],"-Fc","--schema=public","--no-owner","--no-privileges",
                          "-U","postgres","-d","veriforge",timeout=120)
            compare.verify(after,census.census(db.sql,**({"migrated":True} if self.revision!="15" else {})),target="15")
        files = self.cold("b")[0]
        b_files, members = capture.inventory(files)
        self.final_b = digest(b_files)
        backup = self.private/"backup"
        backup.mkdir()
        index = {"database":commit(backup/"database.dump",dump),
                 "files":commit(backup/"members.zip",bundle(members)),
                 "source":digest(after),"run":e.prefix,"engine":self.engine}
        key = commit(backup/"index.json",encoded(index))
        registration = self.save("backup-registration",dict(pin=key))
        self.backup_registration,self.backup_index = registration,key
        self.mark("Rechecking backup and restoring a fresh logical cluster C")
        census.require_match(sha(read_file(backup/"index.json",4096))==key
                and sha(read_file(self.private/"backup-registration.json",4096))==registration,"Registration mismatch")
        backup_dump = read_file(backup/"database.dump",16*1024**2)
        archive = read_file(backup/"members.zip",16*1024**2)
        census.require_match(sha(backup_dump)==index["database"] and sha(archive)==index["files"],"Backup mismatch")
        with zipfile.ZipFile(io.BytesIO(archive)) as z:
            copied = {name:z.read(name) for name in z.namelist()}
            census.require_match(copied==self.art and len(z.namelist())==len(copied),"Backup members")
        capture.write_files(e,"c",copied)
        with e.database("c",fresh=True) as db:
            census.require_match(db.sql("SELECT system_identifier::text FROM pg_control_system()")!=after["database"]["cluster"],
                    "Reused logical cluster")
            census.require_match(db.sql("SELECT count(*) FROM pg_tables WHERE schemaname='public'")=="0","Occupied restore")
            e.call("exec","-i",db.cid,ALPINE_TOOLS["pg_restore"],"--schema=public","--single-transaction","--exit-on-error","--no-owner",
                   "--no-privileges","-U","postgres","-d","veriforge",data=backup_dump,timeout=120)
            restored = self.observe(db,"c","15")
            census.require_match(restored["database"]["cluster"] != after["database"]["cluster"],"Reused logical cluster")
            self.check("Fresh C rows and schema",digest(logical(after)),digest(logical(restored)))
        self.mark("Verifying C files and unchanged rollback copy A")
        raw,_,_ = capture.observe(e,"c",restored["database"]["cluster"],self.art)
        self.members = capture.inventory(raw)[1]
        self.final_c = sha(encoded(capture.inventory(raw)[0]))
        self.summary["C catalog SHA-256"]=census.RESTORED_15
        self.check("A rollback fingerprint",self.rollback,self.cold("a")[1])
        self.summary["B backup"]=key
        self.summary["Recovery"]="Fresh C verified with separate cluster identity"

    def verify_backup(self):
        backup = self.private/"backup"
        raw = read_file(backup/"index.json",4096)
        census.require_match(sha(read_file(self.private/"backup-registration.json",4096))==self.backup_registration
                and sha(raw)==self.backup_index,"Backup registration changed")
        index = json.loads(raw)
        census.require_match(sha(read_file(backup/"database.dump",16*1024**2))==index["database"]
                and sha(read_file(backup/"members.zip",16*1024**2))==index["files"],
                "Backup contents changed")

    def publish(self):
        self.mark("Checking final source, rollback and download membership")
        self.sealed()
        try:
            self.verify_backup()
        except (ValueError,FileNotFoundError) as error:
            raise census.EvidenceMismatch("Registered backup changed") from error
        self.check("A before publication",self.rollback,self.cold("a")[1])
        self.check("B before publication",self.final_b,self.cold("b")[1])
        final_cluster = self.snapshots["c"]["database"]["cluster"]
        self.check("C before publication",self.final_c,capture.observe(self.e,"c",final_cluster,self.art)[1])
        self.check("Source after recovery",self.inventory,self.cold("source")[1])
        require(not self.e.text("ps","-aq","--filter","label="+self.e.label),"Owned clients remain")
        self.save("cleanup",dict(stopped=True,retained=["source","a","b","c"],engine=self.engine))
        self.save("before-after",self.snapshots)
        self.save("comparison",self.checks)
        self.summary["Verified UTC"]=now()
        final = self.snapshots["c"]
        report = dict(self.config,scope="Rehearsal only",execution="completed",integrity="match",
                      adoption="inconclusive",decision="defer",checks=self.checks,summary=self.summary,
                      previous=self.tip,results={k:digest(v) for k,v in self.snapshots.items()})
        self.mark("Registering matched rehearsal downloads")
        result = readback.publish(self.public/"files",report,compare.project(final),self.members)
        self.save("preservation",report)
        return result

    def operate(self,stage,progress,cancelled):
        require(len(self.done)<len(self.steps) and stage==self.steps[len(self.done)],"Out of order")
        self.progress,self.cancelled=progress,cancelled
        self.mark("Rechecking capacity, engine and release")
        t = time.monotonic()
        require(engine_pin(self.e)==self.engine and self.availability()["ready"],"Changed engine or resources")
        resources = capacity(self.e,self.root)
        self.save(stage+"-started",dict(pin=self.tip,resources=resources,started=now()))
        try:
            if self.done:
                self.sealed()
            return self.apply(stage,t)
        except census.EvidenceMismatch as exc:
            if not self.checks or self.checks[-1]["match"]:
                # Do not echo an SQL exception, connection string, user path or payload.
                self.checks.append(dict(name=stage+" integrity",expected="Verified records and membership",
                                        observed="Verification refused",match=False))
            self.save(stage+"-refusal",dict(step=stage,reason=type(exc).__name__,checks=self.checks))
            raise

    def apply(self,stage,t):
        extra = {}
        if stage=="capture":
            self.capture()
        elif stage in ("restore","clone"):
            self.copy("a" if stage=="restore" else "b")
        elif stage in ("verify","migrate"):
            self.adopt(stage=="migrate")
        elif stage=="recover":
            self.recover()
        else:
            extra = self.publish()
        view = compare.project(self.snapshots.get("adopted",self.snapshots["source"]))
        view.pop("investigations")
        view.update(extra)
        view.update(summary=self.summary.copy(),checks=self.checks.copy())
        custody = {k:getattr(self,k) for k in ("receipt","archive","inventory","rollback","before_b",
                   "after_b","final_b","final_c","backup_index","backup_registration") if hasattr(self,k)}
        self.tip = self.save(stage+"-completed",dict(previous=self.tip,view=digest(view),custody=custody,
                             elapsed=round(time.monotonic()-t,3),completed=now()))
        self.done.append(stage)
        return view


def logical(snapshot):
    return {**snapshot,"database":{k:v for k,v in snapshot["database"].items() if k not in {"cluster","oid"}}}


def bundle(files):
    out = io.BytesIO()
    with zipfile.ZipFile(out,"w") as archive:
        for name, data in sorted(files.items()):
            archive.writestr(name,data)
    return out.getvalue()
