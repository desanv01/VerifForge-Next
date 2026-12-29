"""Local, additive installation. Never alter the recorded or engineering release pointers."""
import io
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import tarfile
import tempfile

from daily.install import git
from daily.support import (HOME, ROOT, Hold, clean_environment, exclusive, files, invoke, local_path,
                           read, require, save)

STORE = HOME / "Preservation"
SOURCES = ["alembic.ini","migrations","src/veriforge/core/database.py","scripts/preservation",
           "src/veriforge/__init__.py","src/veriforge/core/__init__.py",
           "src/veriforge/core/repair_models.py","src/veriforge/core/eda_repair_models.py"]
ACTIONS = ("preservation-install","preservation-new","preservation-history",
           "preservation-archive-install","preservation-archive")


def install(*, archive=False):
    web = ROOT/"apps/web"
    head = git("rev-parse","HEAD").decode().strip()
    require(not git("status","--porcelain","--",*SOURCES,"apps/web","scripts/veriforge.py"),
            "Use a committed release without local source changes.")
    require(not list(web.glob(".env*")) and (web/"node_modules").is_dir(),
            "Check reviewed local web dependencies and remove build overlays.")
    dest = local_path(STORE/"Releases"/head)
    marker = local_path(STORE/"Installations"/(head+".json"))
    if not dest.exists() and not marker.exists():
        npm = shutil.which("npm.cmd")
        require(npm,"Install Node 24 and npm for the initial installation.")
        print("Building reviewed Preservation Workbench",head,flush=True)
        invoke([npm,"run","build"],cwd=web,step="Build preservation Workbench",limit=240)
        require(not git("status","--porcelain","--","apps/web") and
                git("rev-parse","HEAD").decode().strip()==head,"Build inputs changed.")
        data = git("-c","core.autocrlf=false","archive",head,*SOURCES)
        dest.parent.mkdir(parents=True,exist_ok=True)
        with tempfile.TemporaryDirectory(dir=dest.parent) as staging:
            base = Path(staging)/"release"
            base.mkdir()
            with tarfile.open(fileobj=io.BytesIO(data)) as package:
                require(all(i.isdir() or i.isfile() for i in package),"Unsupported package member.")
                package.extractall(base,filter="data")
            shutil.copytree(web/"dist",base/"web",symlinks=True)
            record = dict(head=head,files=files(base))
            base.rename(dest)
            save(marker,record)
    check_release(head)
    # An archive-only installation never moves a rehearsal or study pointer.
    save(local_path(STORE/("archive-release.json" if archive else "installed.json")),dict(head=head))
    print("Installed",head,flush=True)


def check_release(head):
    require(re.fullmatch("[a-f0-9]{40}",head),"Invalid release.")
    base = local_path(STORE/"Releases"/head)
    record = read(local_path(STORE/"Installations"/(head+".json")))
    require(record==dict(head=head,files=files(base)),"Installed preservation files changed.")
    return base


def launch(revision=None,run_id=None):
    writer = revision is not None
    if writer:
        require(revision in ("13","14","15") and not run_id,"Choose one fresh revision.")
        run_id = secrets.token_hex(16)
        head = read(local_path(STORE/"installed.json"))["head"]
    require(isinstance(run_id,str) and re.fullmatch("[0-9a-f]{32}",run_id),"Use the full rehearsal ID.")
    root = local_path(STORE/"Runs"/run_id)
    pointer = local_path(STORE/"Registry"/(run_id+".json"))
    if writer:
        base = check_release(head)
        require(not pointer.exists() and not root.exists(),"Choose fresh storage.")
        root.mkdir(parents=True)
        (root/"vault").mkdir()
        (root/"review").mkdir()
        save(pointer,dict(id=run_id,revision=revision,release=head,phase="starting"))
    else:
        record = read(pointer)
        head,revision = record["release"],record["revision"]
        require(record["id"]==run_id and record["phase"]=="stopped"
                and revision in ("13","14","15") and record["review"]==files(local_path(root/"review")),
                "Session is unresolved or saved review changed. Retain it for inspection.")
        base = check_release(head)
    command = [sys.executable,"-I","-B",str(base/"scripts/preservation/entry.py"),str(root),run_id,
               revision,head,"rehearsal" if writer else "history"]
    code = subprocess.call(command,cwd=base,env=clean_environment())
    require(code==0,"Session interrupted. Retain the rehearsal for inspection.")
    if writer:
        review = files(local_path(root/"review"))
        require("journal.json" in review,"Journal unavailable. Retain the rehearsal.")
        from .journal import Journal
        journal = Journal(root/"review",run_id,revision,head,False)
        journal.recheck()
        if journal.published:
            from .capture import metadata
            from .journal import digest
            evidence = journal.state["evidence"]
            receipt = metadata(root/"vault/publish-completed.json")
            require(receipt["view"]==digest(evidence),"Published evidence differs from the controller.")
            expected = {"journal.json":review["journal.json"]}
            for row in evidence["downloads"]:
                journal.download(row)
                expected["files/"+row["id"]]=row["sha256"]
            require(expected==review,"Publication members changed.")
        save(pointer,dict(id=run_id,revision=revision,release=head,phase="stopped",review=review))
    else:
        require(record["review"]==files(local_path(root/"review")),"Unexpected review change.")


def archive_session():
    """Open only the locally registered, custodian-published review copy."""
    home = local_path(STORE/"Historical")
    pointer = local_path(home/"adopted.json")
    registration = read(pointer)
    require(isinstance(registration, dict) and registration.keys() == {"id", "sha256"}
            and isinstance(registration["id"], str) and re.fullmatch("[0-9a-f]{32}", registration["id"])
            and isinstance(registration["sha256"], str) and re.fullmatch("[0-9a-f]{64}", registration["sha256"]),
            "Invalid archive registration. Keep the workspace for inspection.")
    local_path(home/registration["id"])
    head = read(local_path(STORE/"archive-release.json"))["head"]
    base = check_release(head)
    entry = base/"scripts/preservation/entry.py"
    require((entry.parent/"historical.py").is_file(), "Install the archive reader first.")
    command = [sys.executable, "-I", "-B", str(entry), "archive"]
    code = subprocess.call(command, cwd=base, env=clean_environment())
    require(code == 0 and registration == read(pointer),
            "Historical archive unavailable or changed. Retain it for inspection.")


def run(action,revision=None,run_id=None):
    try:
        with exclusive(local_path(STORE/"controller.lock"),wait=1):
            if action in ("preservation-install", "preservation-archive-install") and revision is None and run_id is None:
                install(archive=action=="preservation-archive-install")
            elif action == "preservation-archive" and revision is None and run_id is None:
                archive_session()
            elif action=="preservation-new" and revision and not run_id:
                launch(revision=revision)
            elif action=="preservation-history" and run_id and not revision:
                launch(run_id=run_id)
            else:
                raise Hold("Use preservation-new --revision 13, 14 or 15, or preservation-history --run-id ID.")
        return 0
    except Hold as exc:
        print(str(exc))
    except (OSError,ValueError,KeyError,TypeError):
        print("Check installation, space and the saved rehearsal ID. Keep all retained evidence.")
    return 1


def menu():
    print("\nPreservation and adoption")
    print("A   Historical archive       |   Private, read-only")
    print("I   Install this release     N   New disposable rehearsal     R   Saved read-only history")
    option = input("Choose A, I, N or R, or Enter to return: ").strip().lower()
    if option=="a":
        run("preservation-archive")
    if option=="i":
        run("preservation-install")
    if option=="n":
        print("New private folder under",STORE/"Runs")
        run("preservation-new",revision=input("Starting revision (13, 14 or 15): ").strip())
    if option=="r":
        for p in sorted((STORE/"Registry").glob("*.json")):
            if re.fullmatch("[0-9a-f]{32}",p.stem):
                print(p.stem)
        run("preservation-history",run_id=input("Full run ID: ").strip())
