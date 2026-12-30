"""Deterministic report double for a closed parser exercise. No Tcl or process."""
from pathlib import Path

from .authority import CLOCK, PROFILE, TOOL, association, digest, encode, identity
from .investigation import REPORTS, SYNTH_REPORTS


PHASES = {"S-O": "synthesis", "S-K": "synthesis", "R-O": "routed", "R-K": "routed"}
# Bind the exact producer bytes to each synthetic recipe.
PRODUCER_SHA256 = digest(Path(__file__).read_bytes())


def names(stage: str) -> tuple[str, ...]:
    if stage not in PHASES:
        raise ValueError("unknown report stage")
    return SYNTH_REPORTS if PHASES[stage] == "synthesis" else REPORTS


def command(name: str) -> str:
    flags = {"check_timing": " -verbose", "timing_summary": " -report_unconstrained", "cdc": " -details"}
    prefix = "" if name == "check_timing" else "report_"
    return f"{prefix}{name}{flags.get(name, '')} -file {name}.rpt"


def profile(stage: str):
    commands = tuple(map(command, names(stage)))
    recipe = encode({"profile": PROFILE, "tool": TOOL, "phase": PHASES[stage], "commands": commands,
                     "producer_sha256": PRODUCER_SHA256})
    return identity(stage[-1], digest(recipe))


def header(stage: str, name: str) -> str:
    project = profile(stage)
    phase = "Synthesized" if PHASES[stage] == "synthesis" else "Routed"
    return (f"SYNTHETIC REPORT DOUBLE | {PROFILE} | {stage} | {association(stage, project)}\n"
            f"| Design State : {phase}\n| Design : {project.top}\n| Device : {project.part}\n"
            f"| Tool Version : Vivado v.2026.1 Build 6511674\n| Command : {command(name)}\n")


def generate(stage: str) -> dict[str, bytes]:
    """Synthetic values deliberately distinct from historical characterization."""
    members = names(stage)
    setup, hold = {"S-O": (2250, 250), "S-K": (2125, 225),
                   "R-O": (1750, 175), "R-K": (1625, 150)}[stage]
    lut = 2 if stage.endswith("O") else 3
    nets = 9 if stage.endswith("O") else 10
    bodies = {
        "clocks": f"{CLOCK} 10.000 ns rising 0.000 falling 5.000 generated 0\n",
        "check_timing": (
            "checking no_input_delay (0)\nchecking no_output_delay (0)\n"
            "unconstrained endpoints 0\n"
            f"input rst {CLOCK} min max synchronous\ninput d {CLOCK} min max synchronous\n"
            f"output q {CLOCK} min max synchronous\n"),
        "timing_summary": (
            "WNS(ns) TNS(ns) SetupFail SetupTotal WHS(ns) THS(ns) HoldFail HoldTotal "
            "WPWS(ns) TPWS(ns) PulseFail PulseTotal\n"
            f"{setup/1000:.3f} 0.000 0 1 {hold/1000:.3f} 0.000 0 1 4.000 0.000 0 1\n"
            "kind startpoint endpoint clock requirement(ns) arrival(ns) slack(ns)\n"
            f"setup d q_reg/D {CLOCK} 10.000 {(10000-setup)/1000:.3f} {setup/1000:.3f}\n"
            f"hold d q_reg/D {CLOCK} 0.000 {hold/1000:.3f} {hold/1000:.3f}\n"),
        "cdc": "clock domains 1 crossings 0\nreset rst synchronous active high\n",
        "methodology": "| TIMING-18 | Warning | I/O delays | 0 |\nother warnings 0\nwaivers 0\n",
        "utilization": f"LUT {lut} 100\nFF 1 200\nBRAM 0 10\nDSP 0 10\nClock 1 8\nIO 4 32\n",
        "route_status": (f"# of routable nets.... : {nets}\n# of fully routed nets.... : {nets}\n"
                         "# of nets with routing errors.... : 0\n"),
        "drc": "Checks found: 0\nwaivers 0\n",
        "clock_interaction": f"{CLOCK} -> {CLOCK} timed\n",
        "exceptions": "applied 0 ignored 0\n",
    }
    return {name + ".rpt": (header(stage, name) + bodies[name]).encode("ascii") for name in members}
