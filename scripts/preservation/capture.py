"""Physical copies are only of our own bounded, freshly seeded rehearsal."""
import hashlib
import io
import json
import os
from pathlib import Path
import re
import tarfile

from .engine import DATA, require
from .census import require_match
from .journal import read_file, encoded, unique
from .pg_tools import ALPINE_TOOLS

LIMIT = 160 * 1024**2
FILES = "/var/lib/postgresql/files"
CLEAR = 'test -z "$(ls -A data)" && test -z "$(ls -A files)" || exit 2'
CHOWN = "chown 70:70 files; chmod 700 files"
COLD = f"""
test ! -e data/postmaster.pid
test "$(cat data/PG_VERSION)" = 16
export LC_ALL=C
control=$({ALPINE_TOOLS['pg_controldata']} data)
printf '%s\\n' "$control" | grep -Eq '^Database cluster state: +shut down$'
printf '%s\\n' "$control" | grep -Eq "^Database system identifier: +$1$"
test "$(du -sk data files | awk '{{s+=$1}}END{{print s}}')" -le 131072
tar cf - data files
"""


def sha(data):
    return hashlib.sha256(data).hexdigest()


def commit(path: Path, data: bytes):
    """Files are single-use. No replacement after lost acknowledgment."""
    require(all(not p.is_symlink() and not p.is_junction() for p in path.absolute().parents), "Linked parent")
    with path.open("xb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    require(sha(read_file(path, max(1, len(data)))) == sha(data), "Write verification failed")
    return sha(data)


def metadata(path: Path):
    return json.loads(read_file(path, 4 * 1024**2), object_pairs_hook=unique)


def package(items):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name, data in sorted(items.items()):
            member = tarfile.TarInfo(name)
            member.size = len(data)
            member.uid = member.gid = 70
            member.mode = 0o600
            tar.addfile(member, io.BytesIO(data))
    return buf.getvalue()


def inventory(raw: bytes, *, physical=True):
    """Accept plain regular files and directories only. Nothing is extracted on the host."""
    require(0 < len(raw) <= LIMIT and len(raw) % 512 == 0, "Archive size")
    seen, artifacts, folded = {}, {}, set()
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as tar:
        end = 0
        for item in tar:
            name = item.name
            parts = name.split("/")
            require(item.offset == end and item.offset_data == item.offset + 512
                    and not item.pax_headers and not item.linkname and item.sparse is None
                    and item.type in (tarfile.REGTYPE, tarfile.AREGTYPE, tarfile.DIRTYPE)
                    and 0 <= item.size <= LIMIT and (not item.isdir() or item.size == 0)
                    and 0 < len(name) <= 200 and len(seen) < 8192 and name.casefold() not in folded
                    and parts[0] in (("data","files") if physical else ("files",))
                    and all(p not in (".","..") and re.fullmatch(r"[A-Za-z0-9._-]+",p) for p in parts)
                    and item.uid == item.gid == 70 and not item.mode & 0o7022, "Unsafe archive member")
            require(len(parts) == 1 or seen.get(name.rpartition("/")[0], {}).get("dir"),
                    "Missing archive directory")
            end = item.offset_data + ((item.size + 511) // 512) * 512
            row = {"dir":item.isdir(),"mode":item.mode,"bytes":item.size}
            if item.isfile():
                content = tar.extractfile(item).read()
                require(len(content)==item.size, "Truncated archive")
                row["sha256"] = sha(content)
                if parts[0] == "files":
                    artifacts[name[6:]] = content
            folded.add(name.casefold())
            seen[name] = row
        require(end+1024 <= len(raw) and not any(raw[end:]), "Extra or missing archive tail")
    require(seen.get("files",{}).get("dir") and artifacts, "Empty artifacts")
    if physical:
        require(seen.get("data",{}).get("dir") and "data/postmaster.pid" not in seen
                and seen.get("data/PG_VERSION",{}).get("sha256")==sha(b"16\n")
                and "sha256" in seen.get("data/global/pg_control",{}), "Missing cold control")
    return seen, artifacts


def run(e, copy, script, *, physical=True, write=False, data=b"", args=()):
    files = e.volume(copy+"-files")
    names = [files]
    mounts = [(files, FILES)]
    if physical:
        db = e.volume(copy+"-db")
        names.append(db)
        mounts.append((db,DATA))
    e.check(*names)
    require(not e.text("ps","-aq",*(arg for n in names for arg in ("--filter","volume="+n))),
            "Conflicting mount")
    flags = [arg for name,dest in mounts for arg in ("-v",name+":"+dest+("" if write else ":ro"))]
    return e.call("run","-i",*e.flags,*flags,"--entrypoint","sh",e.pg,"-ec",
                  "cd /var/lib/postgresql\n"+script,"vf",*args,data=data,timeout=120)


def write_files(e, copy, artifacts):
    e.create(copy+"-files")
    run(e,copy,'test -z "$(ls -A files)"\n'+CHOWN+
        "\ncd files; tar xf -; chown -R 70:70 .; chmod -R go-rwx .",
        physical=False,write=True,data=package(artifacts))


def observe(e, copy, cluster: str, expected):
    require(re.fullmatch("[0-9]{16,20}",cluster), "Invalid cluster")
    raw = run(e, copy, COLD, args=(cluster,))
    rows, artifacts = inventory(raw)
    require_match(artifacts == expected, "Artifact membership differs")
    return raw, sha(encoded(rows)), len(rows)


def restore(e, copy, raw, pin, cluster, expected):
    require(copy in {"a","b"}, "Illegal physical target")
    rows, artifacts = inventory(raw)
    require_match(artifacts==expected and sha(encoded(rows))==pin, "Untrusted clone")
    e.create(copy+"-db")
    e.create(copy+"-files")
    run(e,copy,CLEAR+"\ntar xf -",write=True,data=raw)
    _, actual, _ = observe(e,copy,cluster,expected)
    require_match(actual==pin,"Restored physical bytes differ")
