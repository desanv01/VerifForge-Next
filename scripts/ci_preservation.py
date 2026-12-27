"""Linux-only live PostgreSQL controls. No supplied archive, destination or command."""
import io
import json
from pathlib import Path
import secrets
import subprocess
import sys
import tarfile
import tempfile
import zipfile

sys.path.insert(0,str(Path(__file__).resolve().parent))
from preservation import capture, census, fixtures, journal
from preservation.engine import Engine, PG, require
from preservation.workflow import Workflow


def reject(call):
    try:
        call()
    except (ValueError,RuntimeError,tarfile.TarError):
        return
    raise AssertionError("Unsafe acceptance")


def image(tag):
    return subprocess.check_output(["docker","image","inspect",tag,"--format","{{.Id}}"]).decode().strip()


def exercise(revision,root):
    identifier = secrets.token_hex(16)
    e = Engine(identifier, Path(__file__).resolve().parents[1],pg=image("postgres@"+PG),
               tools=image("vf-preservation-client"))
    (root/"vault").mkdir()
    (root/"review").mkdir()
    w = Workflow(root,revision,"linux-acceptance",e)
    w.precheck()
    def step(stage):
        view = w.operate(stage,lambda m:print(m,flush=True),lambda:False)
        journal.check_evidence(view,stage=="publish")
        return view
    reject(lambda:step("recover"))
    for stage in w.steps:
        result = step(stage)
        reject(lambda:step(stage))
        if stage=="capture":
            reject(lambda:e.create("source-db"))
            reject(lambda:capture.inventory(w.sealed()[:-1024*32]))
        if stage=="clone":
            require(w.snapshots["source"]==w.snapshots["a"]==w.snapshots["b"],"Wrong clone")
    require(len(result["downloads"])==9 and all(row["match"] for row in result["checks"]),
            "Incomplete publication")
    members = {}
    for item in result["downloads"]:
        data = journal.read_file(root/"review/files"/item["id"],journal.MAX_DOWNLOAD)
        require(len(data)==item["size"] and capture.sha(data)==item["sha256"],"Download mismatch")
        members[item["name"]] = data
    with zipfile.ZipFile(io.BytesIO(members["preservation.zip"])) as z:
        files = fixtures.artifacts()
        require(sorted(z.namelist())==sorted([*files,"preservation.json"])
                and all(z.read(n)==b for n,b in files.items())
                and z.read("preservation.json")==members["preservation.json"],"Publication error")
    with e.database("a",readonly=True) as original:
        require(census.census(original.sql)==w.snapshots["source"],"Cannot return to verification copy")
        reject(lambda:original.sql("SET ROLE vf_reader; DELETE FROM investigations WHERE false;"))
    # Exercise rollback and real write denial on our disposable C after all comparisons.
    with e.database("c") as db:
        reject(lambda:db.sql("SET ROLE vf_reader; DELETE FROM investigations WHERE false;"))
        reject(lambda:db.sql("BEGIN; CREATE TABLE must_rollback(id int); SELECT 1/0; COMMIT;"))
        require(census.census(db.sql,restored=True)==w.snapshots["c"],"Transaction leaked")
        db.sql("CREATE TABLE unsupported(id int);")
        reject(lambda:census.census(db.sql,restored=True))
    require(not e.text("ps","-aq","--filter","label="+e.label),"Unsettled containers")
    print(json.dumps(dict(start=revision,verified="15",members=len(members),checks=len(w.checks))))


if __name__=="__main__":
    require(sys.platform=="linux" and len(sys.argv)==2 and sys.argv[1] in census.REVISIONS,
            "Choose a supported Linux rehearsal")
    with tempfile.TemporaryDirectory() as home:
        exercise(sys.argv[1],Path(home))
