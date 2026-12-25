"""Pin the three runtime images separately. Installation never changes a workspace."""
from daily.support import HOME, cli, digest, files, image_id, require, save

BROKER = "valkey/valkey:8.1.4-alpine"
ACTIVE = HOME / "FIFO" / "installed.json"


def publish(context, release, online):
    if online:
        # The normal reader's online dependencies intentionally have no compiler.
        cli("pull", BROKER, limit=300, step="Download Valkey")
        base = "vf-fifo-toolchain:" + digest((context / "infra/rtl/Dockerfile").read_bytes())[:16]
        cli("build", "-t", base, "-f", "infra/rtl/Dockerfile", ".",
            cwd=context, limit=900, step="Build pinned Verilator and cocotb")
    else:
        base = "veriforge-next-rtl:a3222298-schema"
        require(image_id(base) == "sha256:77b0dc7eade4fd6d180704d4d82f692168c3209608b1fe6826a3a18b953e6ded",
                "Check the approved cached RTL toolchain.")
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
