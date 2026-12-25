"""Pin the runtime images separately. Installation never changes a workspace."""
import json

from daily.support import HOME, Hold, cli, digest, files, image_id, read, require, save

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
    identities = {key: value for key, value in source.items() if key.startswith(paths) or
                  key in {"src/veriforge/__init__.py", "src/veriforge/core/__init__.py",
                          "src/veriforge/core/fifo_transport.py", "infra/app/Dockerfile.execution"}}
    toolchain = image_id(base)
    inputs = digest(json.dumps([toolchain, identities], sort_keys=True).encode())
    simulator = "vf-fifo-sim:" + inputs[:24]
    # An identical simulator must stay replayable across UI changes and merge
    # commits, even when BuildKit drops its cached layers. Never trust a tag alone.
    prior = read(ACTIVE) if ACTIVE.exists() else {}
    reuse = False
    if prior.get("engine") == release["engine"] and prior.get("simulator_inputs") == inputs:
        try:
            reuse = image_id(simulator) == prior["simulator"]
        except Hold:
            pass
    if not reuse:
        cli("build", "--network", "none", "--provenance=false", "--build-arg", "BASE=" + base,
            "-t", simulator, "-f", "infra/app/Dockerfile.execution", ".", cwd=context, limit=300,
            step="Package verified FIFO simulator")
        require(image_id(base) == toolchain, "Simulator base changed during installation.")
    release.update(scheduler=image_id(BROKER), simulator=prior["simulator"] if reuse else image_id(simulator),
                   simulator_inputs=inputs, toolchain=toolchain,
                   policy=files(context / "infra/app/execution"))
    save(ACTIVE.parent / "Installations" / (release["head"] + ".json"), release)
    save(ACTIVE, release)
    return {"state": "installed", "release": release["head"], "image": release["image"],
            "simulator": release["simulator"]}
