"""Pin the three runtime images separately. Installation never changes a workspace."""
from daily.support import HOME, ROOT, cli, digest, files, image_id, require, save

BROKER = "valkey/valkey:8.1.4-alpine"
ACTIVE = HOME / "FIFO" / "installed.json"


def publish(context, base, release, online):
    if online:
        # The normal reader's online dependencies intentionally have no compiler.
        cli("pull", BROKER, limit=300, step="Download Valkey")
        base = "vf-fifo-toolchain:" + digest((ROOT / "infra/rtl/Dockerfile").read_bytes())[:16]
        cli("build", "-t", base, "-f", str(ROOT / "infra/rtl/Dockerfile"), ".",
            cwd=context, limit=900, step="Build pinned Verilator and cocotb")
    source = files(context)
    paths = ("src/veriforge/contracts/", "src/veriforge/rtl/", "targets/fifo/")
    identities = [value for key, value in sorted(source.items()) if key.startswith(paths) or
                  key in {"src/veriforge/__init__.py", "src/veriforge/core/__init__.py",
                          "src/veriforge/core/fifo_transport.py", "infra/app/Dockerfile.execution"}]
    simulator = "vf-fifo-sim:" + digest((image_id(base) + "".join(identities)).encode())[:24]
    cli("build", "--network", "none", "--provenance=false", "--build-arg", "BASE=" + base,
        "-t", simulator, "-f", "infra/app/Dockerfile.execution", ".", cwd=context, limit=300,
        step="Package verified FIFO simulator")
    release.update(scheduler=image_id(BROKER), simulator=image_id(simulator),
                   policy=files(context / "infra/app/execution"))
    save(ACTIVE.parent / "Installations" / (release["head"] + ".json"), release)
    save(ACTIVE, release)
    return {"state": "installed", "release": release["head"], "image": release["image"],
            "simulator": release["simulator"]}
