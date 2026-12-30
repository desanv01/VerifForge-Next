"""Pin the runtime images separately. Installation never changes a workspace."""
import json

from .profile import ARITHMETIC, AXI_LITE, FIFO, GUIDED, RISCV, FIRMWARE, RECOVERY, VIVADO, PROFILES
from daily.support import ROOT, Hold, cli, digest, files, image_id, read, require, save

BROKER = "valkey/valkey:8.1.4-alpine"


def publish(context, release, online, profile=FIFO):
    require(profile in PROFILES, "Unsupported installation.")
    active = profile.installed
    dockerfile = "infra/app/Dockerfile." + ("execution" if profile.adapter == "fifo" and profile != VIVADO else profile.slug)
    if profile in (RISCV, FIRMWARE):
        if profile == FIRMWARE:
            from . import firmware as producer
        else:
            from . import riscv as producer
        base = producer.toolchain()
    elif online:
        # The normal reader's online dependencies intentionally have no compiler.
        cli("pull", BROKER, limit=300, step="Download Valkey")
        base = f"vf-{profile.slug}-toolchain:" + digest((context / "infra/rtl/Dockerfile").read_bytes())[:16]
        cli("build", "-t", base, "-f", "infra/rtl/Dockerfile", ".",
            cwd=context, limit=900, step="Build pinned Verilator and cocotb")
    else:
        base = "veriforge-next-rtl:a3222298-schema"
        require(image_id(base) == "sha256:77b0dc7eade4fd6d180704d4d82f692168c3209608b1fe6826a3a18b953e6ded",
                "Check the approved cached RTL toolchain.")
    source = files(context)
    paths = ("src/veriforge/contracts/", "src/veriforge/rtl/", f"targets/{profile.adapter}/")
    if profile in (ARITHMETIC, AXI_LITE):
        paths += (f"src/veriforge/{profile.slug}/", f"src/veriforge/core/{profile.slug}_profile.py")
    if profile == VIVADO:
        paths += ("src/veriforge/vivado/", "src/veriforge/core/vivado_transport.py",
                  "src/veriforge/core/runtime_control.py")
    if profile == FIRMWARE:
        paths += ("src/veriforge/firmware/", "targets/riscv/", "scripts/ci_firmware_acceptance.py")
    if profile in (RISCV, FIRMWARE):
        paths += ("src/veriforge/riscv/",)
    identities = {key: value for key, value in source.items() if key.startswith(paths) or
                  key in {"src/veriforge/__init__.py", "src/veriforge/core/__init__.py",
                          f"src/veriforge/core/{profile.adapter}_transport.py", dockerfile}}
    toolchain = image_id(base)
    inputs = digest(json.dumps([toolchain, identities], sort_keys=True).encode())
    simulator = f"vf-{profile.slug}-sim:" + inputs[:24]
    # An identical simulator must stay replayable across UI changes and merge
    # commits, even when BuildKit drops its cached layers. Never trust a tag alone.
    prior = read(active) if active.exists() else {}
    reuse = False
    if prior.get("engine") == release["engine"] and prior.get("simulator_inputs") == inputs:
        try:
            reuse = image_id(simulator) == prior["simulator"]
        except Hold:
            pass
    if not reuse:
        cli("build", "--network", "none", "--provenance=false", "--build-arg", "BASE=" + base,
            "-t", simulator, "-f", dockerfile, ".", cwd=context, limit=300,
            step="Package verified study simulator")
        require(image_id(base) == toolchain, "Simulator base changed during installation.")
    if profile in (RISCV, FIRMWARE):
        release["profile"] = profile.slug
        release["versions"] = producer.inspect_install(release["image"], image_id(simulator), source)
    if profile in (ARITHMETIC, AXI_LITE, GUIDED, RECOVERY, VIVADO):
        release["profile"] = profile.slug
        # Verify imports and hashed inputs in both environments before switching
        # the installation pointer. No credentials, ports or workspace mounts.
        probe = ["run", "--pull", "never", "--rm", "--network", "none", "--read-only",
                 "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--entrypoint", "python"]
        common = f"from veriforge.core import {profile.slug}_profile as p; p.preset(); "
        plans = "seven_plans" if profile == AXI_LITE else "six_plans"
        app_check = (common +
            f"from veriforge.api import {profile.slug}_workbench; "
            f"from veriforge.core import {profile.slug}_runtime, {profile.slug}_evidence; "
            f"[p.preview(x) for x in p.{plans}()]; ")
        if profile == VIVADO:
            common = "from veriforge.core import vivado_transport; vivado_transport.bench(); "
            app_check = (common + "from veriforge.api import vivado_workbench; "
                         "from veriforge.core import vivado_store, vivado_runtime, vivado_worker; ")
        if profile == RECOVERY:
            common = ""
            app_check = ("from veriforge.api import recovery_workbench; "
                         "from veriforge.core import recovery_store, recovery_runtime, fifo_evidence; "
                         "fifo_evidence.preset('fifo_reset_bug'); ")
        if profile == GUIDED:
            common = ""
            app_check = ("from veriforge.api import guided_workbench; "
                         "from veriforge.core import fifo_runtime, guided_owner; ")
            from guided.bridge import sender_pins
            release["sender"] = sender_pins(context)
            require(release["sender"] == sender_pins(ROOT), "Check the local Guided sender files.")
        app_versions = cli(*probe, release["image"], "-B", "-c", app_check +
            "import json, importlib.metadata as m; print(json.dumps({k:m.version(k) for k in "
            "('fastapi','psycopg','SQLAlchemy','rq','pydantic')}))", step=f"Verify installed {profile.label} suite")
        sim_versions = cli(*probe, image_id(simulator), "-B", "-c", common +
            f"from veriforge.core import {profile.adapter}_transport; "
            "import cocotb, subprocess; from find_libpython import find_libpython; "
            "assert find_libpython() and cocotb.__version__ == '2.0.1'; "
            "import json, platform, pydantic; "
            "tools = {k:subprocess.check_output([k,'--version'], text=True).splitlines()[0] "
            "for k in ('verilator','g++','make')}; assert tools['verilator'].startswith('Verilator 5.042 '); "
            "print(json.dumps(dict(tools, python=platform.python_version(), cocotb=cocotb.__version__, "
            "pydantic=pydantic.__version__)))",
            step=f"Verify installed {profile.label} tools")
        release["versions"] = {"app": json.loads(app_versions), "simulator": json.loads(sim_versions)}
    release.update(scheduler=image_id(BROKER), simulator=prior["simulator"] if reuse else image_id(simulator),
                   simulator_inputs=inputs, toolchain=toolchain,
                   policy=files(context / profile.policy.relative_to(ROOT)))
    save(active.parent / "Installations" / (release["head"] + ".json"), release)
    save(active, release)
    return {"state": "installed", "release": release["head"], "image": release["image"],
            "simulator": release["simulator"]}
