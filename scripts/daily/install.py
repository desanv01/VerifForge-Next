"""Explicit installation from a clean, reviewed successor revision."""
import io
import shutil
import tarfile
import tempfile
from pathlib import Path

from .support import HOME, PG, ROOT, cli, digest, engine, files, image_id, invoke, require, save
from .recordings import fifo

CACHED = "veriforge-next-app:n9-status-portable-r1-offline"
CACHED_ID = "sha256:474c38dbc5947baf4a732d59076e34d5ac6d93bd941bb67c1a3203c485fe89f7"
SOURCES = ["src", "migrations", "targets", "pyproject.toml", "uv.lock", "alembic.ini", "infra/app"]
PATHS = [*SOURCES, "apps/web", "compose.daily.yaml", "scripts/daily", "scripts/veriforge.py"]


def git(*args):
    return invoke(["git", *args], step="Verify installed Git inputs")


def install(online=False, *, execution=False, profile=None):
    firmware = execution and profile and profile.slug == "firmware"
    if execution:
        from execution.profile import FIFO, PROFILES
        profile = profile or FIFO
        require(profile in PROFILES, "Unsupported installation.")
        if firmware:
            from execution.firmware import toolchain, capacity
            require(not online, "Firmware studies use the reviewed offline toolchain.")
            resources = capacity()
            require(not resources["reason"], resources["reason"] or "Check study resources.")
            toolchain()
        if profile.slug == "riscv":
            from execution.riscv import toolchain
            require(not online, "RISC-V studies use the reviewed offline toolchain.")
            toolchain()
    engine_id = engine()
    head = git("rev-parse", "HEAD").decode().strip()
    paths = PATHS + (["scripts/execution", "infra/rtl/Dockerfile"] if execution else [])
    if firmware:
        paths.append("scripts/ci_firmware_acceptance.py")
    if execution and profile.slug in ("guided", "recovery", "vivado"):
        paths.append("scripts/guided")
    require(not git("status", "--porcelain", "--", *paths), "Commit or preserve pending installation edits first.")
    print("Preparing the installed release", head[:12], flush=True)
    with tempfile.TemporaryDirectory(prefix="vf-build-") as tmp:
        context = Path(tmp)
        # Extract Git blobs in canonical form. Never send a checkout or private packet to Docker.
        sources = SOURCES + (["infra/rtl/Dockerfile"] if execution else [])
        if execution and profile.slug == "guided":
            sources.append("scripts/guided")
        if firmware:
            sources.append("scripts/ci_firmware_acceptance.py")
        payload = git("-c", "core.autocrlf=false", "archive", head, *sources)
        with tarfile.open(fileobj=io.BytesIO(payload)) as archive:
            require(all(i.isdir() or i.isfile() for i in archive), "Unsupported build input link.")
            archive.extractall(context, filter="data")
        if online:
            cli("pull", PG, limit=300, step="Download PostgreSQL 16 Alpine")
            base = "vf-daily-deps:" + digest((context / "uv.lock").read_bytes())[:16]
            cli("build", "-t", base, "-f", "infra/app/Dockerfile.daily-base", ".",
                cwd=context, limit=900, step="Build locked Python dependencies")
        else:
            base = CACHED
            require(image_id(base) == CACHED_ID, "Cached runtime changed. Review the installation before rebuilding.")
        pg_id = image_id(PG)
        web = ROOT / "apps/web"
        require(not list(web.glob(".env*")), "Refusing web build with environment overlays.")
        npm = shutil.which("npm.cmd")
        require(npm, "Install Node 24 and npm for the initial web build.")
        if online:
            invoke([npm, "ci"], step="Install locked web dependencies", cwd=web, limit=600)
        require((web / "node_modules").is_dir(), "Missing web dependencies. Use the explicit online install.")
        invoke([npm, "run", "build"], step="Build production Workbench", cwd=web, limit=180)
        shutil.copytree(web / "dist", context / "web", symlinks=True)
        pins = {"head": head, "files": files(context)}
        save(context / "pins.json", pins)
        tag = (f"vf-{profile.slug}-app:" if execution else "vf-daily-app:") + head[:16]
        cli("build", "--network", "none", "--build-arg", "BASE=" + base, "-t", tag,
            "-f", "infra/app/Dockerfile.firmware-app" if firmware else "infra/app/Dockerfile.daily", ".", cwd=context, limit=300, step="Package installed reader")
        require(git("rev-parse", "HEAD").decode().strip() == head and not git("status", "--porcelain", "--", *paths),
                "Source changed during installation.")
        release = dict(head=head, engine=engine_id, image=image_id(tag), tag=tag, pg=pg_id,
                       fifo_sha256=fifo.FIFO_SHA256,
                       policy=files(context / "infra/app/daily"),
                       compose=digest((ROOT / "compose.daily.yaml").read_bytes()))
        if execution and profile.slug in ("recovery", "vivado"):
            from execution.recovery_decisions import controller_inputs
            payload = git("-c", "core.autocrlf=false", "archive", head,
                          "scripts/veriforge.py", "scripts/daily", "scripts/execution", "scripts/guided")
            with tarfile.open(fileobj=io.BytesIO(payload)) as archive:
                release["controller"] = {i.name: digest(archive.extractfile(i).read().replace(b"\r\n", b"\n"))
                                         for i in archive if i.isfile() and i.name.endswith(".py")}
            require(controller_inputs() == release["controller"], "Check installed study launcher sources.")
        if execution:
            from execution.install import publish
            return publish(context, release, online, profile)
        save(HOME / "Installations" / (head + ".json"), release)
        save(HOME / "installed.json", release)
        return {"state": "installed", "release": head, "image": release["image"]}
