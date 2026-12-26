"""Local-only controller utilities. No credentials or inherited Compose settings."""
import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import time

ROOT = Path(__file__).resolve().parents[2]
HOME = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "VerifForgeNext"
POLICY = ROOT / "infra/app/daily"
PACKET = {
    "LOCAL-REVIEW.json": "ca8b0405354f643c084fa54f2491849a772682628281887a55536ecf21efcfd9",
    "LOCAL-ARTIFACTS.frame": "bd3cef6f02ffb1e36be2149021517df2ae10e46690acf23c3e7a7a3a769f2ed5",
}
PG = "postgres:16-alpine"
CONTEXT = "desktop-linux"


class Hold(RuntimeError):
    """An actionable reason safe to display, never raw CLI output."""


def require(condition, message):
    if not condition:
        raise Hold(message)


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def read(path):
    require(path.is_file() and not path.is_symlink() and path.stat().st_nlink == 1
            and path.stat().st_size <= 1_048_576,
            f"Missing or invalid {path.name}. Check the selected workspace and installation.")
    def unique(items):
        result = dict(items)
        require(len(result) == len(items), "Duplicate keys in workspace data.")
        return result
    return json.loads(path.read_bytes(), object_pairs_hook=unique)


def save(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name("." + secrets.token_hex(12))
    with tmp.open("xb") as f:
        f.write(json.dumps(obj, sort_keys=True, allow_nan=False, indent=2).encode())
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def local_path(value):
    path = Path(value).absolute()
    require(path.drive and not path.drive.startswith("\\\\") and
            not any(ch in str(path) for ch in ",\n\r$") and ".." not in path.parts,
            "Choose a local directory without redirects or Docker substitution characters.")
    for item in (path, *path.parents):
        require(not item.is_symlink() and not item.is_junction(), "Unexpected directory link.")
    return path.resolve()


@contextlib.contextmanager
def exclusive(path, wait=90):
    # Kernel releases the lock on process death. The file is not proof of ownership.
    import msvcrt
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as stream:
        if not stream.tell():
            stream.write(b"0")
            stream.flush()
        stream.seek(0)
        end = time.monotonic() + wait
        while True:
            try:
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                require(time.monotonic() < end, "Workspace busy. Check Status and retry.")
                time.sleep(.25)
        try:
            yield
        finally:
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)


def clean_environment():
    return {k: v for k, v in os.environ.items() if k.upper() in {
        "PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "USERPROFILE",
        "LOCALAPPDATA", "APPDATA", "PROGRAMDATA", "PROGRAMFILES", "TEMP", "TMP",
        "COMSPEC", "HOMEDRIVE", "HOMEPATH", "OS", "NUMBER_OF_PROCESSORS",
    }}


def invoke(args, *, step, data=None, env=None, limit=40, cwd=ROOT):
    # Suppress raw outputs even on error. Some tools echo environment and query values.
    clean = clean_environment()
    try:
        result = subprocess.run(args, input=data or b"", capture_output=True,
                                env={**clean, **(env or {})}, cwd=cwd, timeout=limit)
    except subprocess.TimeoutExpired:
        raise Hold(f"{step} timed out. Inspect Status before retrying.") from None
    except FileNotFoundError:
        raise Hold(f"{step} requires {Path(args[0]).name}. Check installation and PATH.") from None
    if result.returncode:
        err = result.stderr.lower()
        reason = "Check the installation, workspace and Docker Desktop."
        for key, hint in [
            (b"permission denied", "Access denied. Check your Docker or storage permissions."),
            (b"access is denied", "Access denied. Check your current user permissions."),
            (b"port is already allocated", "Local port occupied. Stop this workspace and reopen."),
            (b"no such image", "Missing cached image. Use Install first."),
            (b"cannot connect", "Start Docker Desktop in Linux mode, then retry."),
            (b"no space left", "Free space in Docker storage or the selected drive."),
            (b"invalid compose", "Check Docker Compose version and daily configuration."),
        ]:
            if key in err:
                reason = hint
                break
        # Narrow application diagnostics without copying stderr into support records.
        raise Hold(f"{step} failed ({result.returncode}). {reason}")
    return result.stdout


def docker(*args, step=None, **kwargs):
    exe = shutil.which("docker.exe")
    require(exe, "Docker Desktop not found. Install it and enable the local Linux engine.")
    return invoke([exe, "--context", CONTEXT, *args], step=step or "Docker " + args[0], **kwargs)


def cli(*args, **kwargs):
    return docker(*args, **kwargs).decode("utf-8").strip()


def engine():
    endpoint = cli("context", "inspect", CONTEXT, "--format", "{{.Endpoints.docker.Host}}",
                   step="Check local Docker Desktop context", limit=30)
    require(endpoint == "npipe:////./pipe/dockerDesktopLinuxEngine",
            "Use the local Docker Desktop Linux engine. Remote contexts are unsupported.")
    value = cli("info", "--format", "{{.OSType}} {{.ID}}", limit=30,
                step="Connect to Docker Desktop (start the Linux engine and retry)")
    require(re.fullmatch(r"linux [a-zA-Z0-9:-]+", value), "Unknown Docker engine.")
    return value


def image_id(tag):
    ident = cli("image", "inspect", tag, "--format", "{{.Id}}", step="Check cached image " + tag)
    require(re.fullmatch("sha256:[a-f0-9]{64}", ident), "Unknown image identity.")
    return ident


def verify_packet(folder):
    for name, wanted in PACKET.items():
        path = folder / name
        require(path.is_file() and not path.is_symlink() and path.stat().st_nlink == 1
                and path.stat().st_size < 1_048_576
                and digest(path.read_bytes()) == wanted, "Review required. Missing or changed " + name)


def files(folder):
    """Inventory a dedicated local data folder. Do not traverse directory junctions."""
    require(folder.is_dir(), "Workspace storage is missing. Check the selected folder.")
    result = {}
    for p in folder.iterdir():
        require(not p.is_symlink() and not p.is_junction(), "Linked workspace file refused.")
        if p.is_dir():
            result.update({p.name + "/" + k: v for k, v in files(p).items()})
        else:
            require(p.is_file() and p.stat().st_nlink == 1, "Unsupported workspace file.")
            with p.open("rb") as f:
                result[p.name] = hashlib.file_digest(f, "sha256").hexdigest()
    return result
