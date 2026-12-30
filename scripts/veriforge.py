"""Windows launcher for recorded workspaces and explicitly enabled RTL studies."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import time
import webbrowser

sys.path.insert(0, str(Path(__file__).resolve().parent))
from execution.profile import ARITHMETIC, AXI_LITE, FIFO, GUIDED, RISCV, FIRMWARE, RECOVERY, VIVADO, PROFILES, for_action
from daily.install import install
from daily.support import HOME, ROOT, Hold, digest, engine, exclusive, local_path, read, require, save
from daily.workspace import DEFAULT, finish_setup, perform, register, remember_workspace, select

ACTIONS = ("install", "create", "open", "status", "reconnect", "restart-api", "restart-db",
           "stop", "recover", "verify", "withdraw", "approve", "backup", "restore", "retire-clone", "logs",
           "use-installed", "rollback-release", "enroll-fifo", "withdraw-fifo")
DEFAULT_PACKET = ROOT / ".coordination/group-02/install/evidence"
RECOVERY_ACTIONS = tuple("recovery-" + name for name in (
    "install", "control", "drill", "history", "enable", "inspect", "stop", "backup",
    "restore", "observe", "arm", "reconcile", "authorize", "seal"))
STUDY_ACTIONS = RECOVERY_ACTIONS + tuple(profile.slug + "-" + name for profile in PROFILES if profile != RECOVERY for name in (
    "install", "create", "history", "enable", "restart-api", "status", "stop", "cancel-stop",
    "backup", "restore", "recover", "use-installed", "rollback")) + ("guided-provider",)

STUDY_MENU = {"a": ARITHMETIC, "f": FIFO, "x": AXI_LITE, "g": GUIDED, "i": RISCV, "m": FIRMWARE, "d": VIVADO}


def audit(ws, action, outcome, start):
    path = ws.record.parent / ws.owner / "events.json"
    events = read(path) if path.exists() else []
    events.append(dict(time=datetime.now(timezone.utc).isoformat(), action=action,
                       result=outcome, seconds=round(time.monotonic() - start, 2)))
    save(path, events[-80:])


def run(args):
    action = args.action
    if action in STUDY_ACTIONS:
        from execution.workspace import run as run_studies
        return run_studies(args)
    if action == "install":
        return install(args.online)
    root = local_path(args.workspace)
    require(root.name and root.name.isprintable() and len(root.name) <= 128, "Invalid workspace name.")
    lock = digest(str(root).casefold().encode())
    start = time.monotonic()
    with exclusive(HOME / "Locks" / lock):
        if action in ("create", "restore"):
            require(action != "restore" or args.snapshot, "Choose a verified backup snapshot.")
            packet = local_path(args.packet) if args.packet and action == "create" else None
            snapshot = local_path(args.snapshot) if action == "restore" else None
            ws = register(root, engine(), packet, snapshot)
        else:
            ws = select(root)
            if action == "logs":
                return {"events": read(ws.record.parent / ws.owner / "events.json")}
            if action == "withdraw":
                (local_path(ws.control) / "session.json").unlink(missing_ok=True)
                ws.persist(trusted=False)
            require(ws.release["engine"] == engine(), "Different Docker engine. Return to the approved engine.")
        try:
            if action in ("create", "restore"):
                finish_setup(ws)
                result = ws.open()
            else:
                result = perform(ws, action)
            if action in ("open", "create", "reconnect"):
                remember_workspace(ws)
            audit(ws, action, result["state"], start)
            return result
        except Exception:
            audit(ws, action, "held", start)
            if ws.state.get("snapshot") and action in ("restore", "recover") and ws.state["phase"] != "ready":
                ws.persist(clone_check="unverified")
                if "data" in ws.state["volumes"]:
                    ws.stop()
            raise


def display(args):
    try:
        result = run(args)
        if args.json:
            print(json.dumps(result, sort_keys=True))
        elif args.action == "firmware-status":
            versions = result["versions"]
            capacity = result["capacity"]
            tools = versions["simulator"]["qualification"]["versions"]
            print("Firmware MMIO  | ", result["workspace"], " | ", result["state"])
            print("Release       ", result["release"])
            print("Simulator     ", result["simulator_image"])
            print("Validator     ", versions["app"]["profile"]["validator_sha256"])
            print("Tools         ", "  ".join(f"{name} {value}" for name, value in tools.items()))
            print("Roles         ", "  ".join(f"{name} {value}" for name, value in result["roles"].items()))
            print(f'Available      {capacity["available_mib"]} MiB memory, '
                  f'{result["workspace_free_bytes"]/1024**3:.1f} GiB workspace disk')
            if result["restored"]:
                print("Restored history is read-only. Select the original workspace to launch studies.")
            if capacity["reason"]:
                print(capacity["reason"])
            if result.get("publications"):
                print("Last evidence check", json.dumps(result["publications"]))
        elif args.action in STUDY_ACTIONS and "url" in result:
            from execution.workspace import select as select_study
            profile = for_action(args.action)
            print(profile.label, "studies   |  ", "Execution enabled" if result["compute"] else "Read-only history")
            print(result["url"])
            if sys.stdout.isatty():
                session = read(select_study(local_path(args.workspace), profile).control / "session.json")
                require(session["generation"] == result["generation"], "Session changed. Reopen the workspace.")
                print("Pair this browser with code", session["pairing_code"], "(private)")
            if not args.no_browser:
                webbrowser.open(result["url"])
        elif args.action in ("create", "restore", "open", "reconnect", "restart-api", "restart-db"):
            # Never put the pairing code in logs, argv, URLs or JSON output.
            print("Ready for recorded investigations  | ", Path(args.workspace).name)
            print(result["url"])
            if sys.stdout.isatty():
                ws = select(local_path(args.workspace))
                session = read(ws.control / "session.json")
                require(session["generation"] == result["generation"], "Session changed. Reopen the workspace.")
                print("Pair this browser with code", session["pairing_code"], "(private)")
            if not args.no_browser:
                webbrowser.open(result["url"])
        elif args.action == "status":
            print(f'{result["workspace"]}   |   {result["state"]}   |   {result.get("access", result["phase"])}')
            print(f'PostgreSQL    {result["database"]}     Workbench    {result["reader"]}')
            print(f'Free space    {result["free_gib"]} GiB on the workspace drive')
            print("FIFO recording", "enrolled" if result["fifo_sha256"] else "not enrolled")
            for name, value in result["optional"].items():
                print(f'{name:14}{value}')
            print("Recorded access requires no optional tools. DeepSeek Flash is disabled.")
        elif args.action == "backup":
            print("Snapshot saved. Use Restore on a separate folder to verify it.")
            print(result["snapshot"])
        else:
            print(json.dumps(result, indent=2))
        return 0
    except (Hold, OSError, ValueError, KeyError, TypeError) as exc:
        message = str(exc) if isinstance(exc, Hold) else "Check workspace files, local permissions and configuration."
        if args.json:
            print(json.dumps({"state": "unknown", "reason": message}))
        else:
            print("Unable to confirm readiness.", message, file=sys.stderr)
        return 1


def study_menu(args, profile):
    from argparse import Namespace
    item = Namespace(**vars(args))
    item.workspace = profile.default
    while True:
        print(f"\n{profile.label} studies   |  ", item.workspace)
        if profile == VIVADO:
            print(" 1  Open history only     2  Enable public rehearsal     3  Status")
            print("    Verilator runs a public reset control. Vendor reports are synthetic.")
        else:
            print(" 1  Open history only     2  Enable real runs     3  Status")
        print(" 4  Stop when idle        5  Cancel and stop      6  Backup")
        print(" 7  Install release          8  Create workspace     9  Choose folder")
        print(" T  Restore to new folder K  Roll back after backup")
        print(" A  Restart API           U  Use installed release after backup")
        print(" R  Recover and stop      B  Back to recorded investigations")
        if profile == GUIDED:
            print(" M  Review one pending request in this console")
        option = input("Choose an action (Enter for history): ").strip().lower() or "1"
        if option == "b":
            return
        if option == "9":
            item.workspace = Path(input("Workspace folder: ").strip().strip('"') or item.workspace)
            continue
        action = {"1": "history", "2": "enable", "3": "status", "4": "stop", "5": "cancel-stop",
                  "6": "backup", "7": "install", "8": "create", "r": "recover",
                  "a": "restart-api", "u": "use-installed", "k": "rollback", "t": "restore"}.get(option)
        if profile == GUIDED and option == "m":
            action = "provider"
        if not action:
            continue
        item.rehearsal = (action == "create" and profile == GUIDED and
                          input("Create an offline rehearsal workspace only? [y/N] ").lower() == "y")
        prompt = ("Enable the public Verilator rehearsal and local exports only? [y/N] " if profile == VIVADO
                  else f"Allow this local session to run {profile.label} simulations and exports? [y/N] ")
        if action == "enable" and input(prompt).lower() != "y":
            continue
        if action == "install":
            item.online = profile not in (RISCV, FIRMWARE) and input(
                "Download dependencies instead of using the reviewed local cache? [y/N] ").lower() == "y"
        if action in {"cancel-stop", "recover"} and input("Revoke pending work and stop this workspace? [y/N] ").lower() != "y":
            continue
        item.snapshot = None
        if action == "restore":
            item.snapshot = input("Verified snapshot directory: ").strip().strip('"')
            target = input("New, separate workspace folder: ").strip().strip('"')
            if not item.snapshot or not target:
                continue
            item.workspace = Path(target)
        item.action = profile.slug + "-" + action
        display(item)


def menu(args):
    while True:
        print("\nVerifForge Next   |   Recorded investigations")
        print("Workspace:", args.workspace)
        if not (HOME / "installed.json").exists():
            print("First use: Install, then create or choose a workspace.")
        elif not (Path(args.workspace) / "workspace.json").exists():
            print("Choose a registered folder or create a new workspace here.")
        print(" 1  Open or reconnect      2  Status and optional tools    3  Stop")
        print(" 4  Choose folder          5  Create workspace             6  Install")
        print(" 7  Restart reader         8  Restart database             9  Backup")
        print(" R  Recover setup          V  Verify saved records         L  Logs")
        print(" W  Withdraw access        P  Approve access               Q  Close menu")
        print(" A  Arithmetic studies   |   Multiplier, repair and evidence")
        print(" X  AXI-Lite studies     |   Register channels, byte strobes and repair")
        print(" G  Guided FIFO studies  |   Reviewed proposals and checked feedback")
        print(" I  RISC-V studies       |   PicoRV32, Spike and program replay")
        print(" M  Firmware MMIO       |   Boot, STATUS transfers and repair")
        print(" F  FIFO studies   |   New investigations, replay and saved evidence")
        print(" H  Preservation        |   Historical archive and rehearsals")
        print(" C  Controlled recovery |   Isolated FIFO worker and history")
        print(" D  Vivado studies      |   Artix-7 review and public reset rehearsal")
        option = input("Choose an action (Enter to open): ").strip().lower() or "1"
        if option == "q":
            return 0
        if option == "c":
            from execution.recovery import menu as recovery_menu
            recovery_menu(args, display)
            continue
        if option == "h":
            from preservation.install import menu as preservation_menu
            preservation_menu()
            continue
        if option in STUDY_MENU:
            study_menu(args, STUDY_MENU[option])
            continue
        if option == "4":
            args.workspace = input("Existing or new local folder: ").strip().strip('"') or args.workspace
            continue
        args.action = {"1": "open", "2": "status", "3": "stop", "5": "create", "6": "install",
                       "7": "restart-api", "8": "restart-db", "9": "backup", "r": "recover",
                       "v": "verify", "l": "logs", "w": "withdraw", "p": "approve"}.get(option)
        if not args.action:
            continue
        if args.action == "create":
            print("Creates dedicated Docker storage. Copying the folder alone does not back up the database.")
            args.packet = None
            if DEFAULT_PACKET.exists() and input("Trust and import the verified four-case STATUS packet? [y/N] ").lower() == "y":
                args.packet = DEFAULT_PACKET
            elif input("Create an empty recorded workspace? [y/N] ").lower() != "y":
                continue
        if args.action == "install":
            args.online = input("Download locked dependencies instead of using the reviewed local cache? [y/N] ").lower() == "y"
        if args.action == "approve" and input("Approve the registered workspace and pinned installation? [y/N] ").lower() != "y":
            continue
        if args.action in {"open", "restart-api", "restart-db"}:
            try:
                selected = select(local_path(args.workspace))
                if (selected.state.get("access_expires") or float("inf")) <= time.time():
                    if input("Access expired. Verify and approve this workspace again? [y/N] ").lower() != "y":
                        continue
                    args.action = "approve"
                    if display(args):
                        continue
                    args.action = "restart-api" if option != "8" else "restart-db"
            except (Hold, ValueError, KeyError, TypeError, OSError):
                pass  # The ordinary command reports a sanitized diagnostic.
        display(args)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    from preservation.install import ACTIONS as preservation_actions
    parser.add_argument("action", nargs="?", choices=ACTIONS + STUDY_ACTIONS + preservation_actions)
    parser.add_argument("--revision", choices=("13","14","15"))
    parser.add_argument("--run-id")
    parser.add_argument("--workspace", type=Path)
    parser.add_argument("--packet", type=Path, help="Explicitly approve and import the pinned STATUS input directory")
    parser.add_argument("--snapshot", type=Path, help="Registered backup to verify in a new clone")
    parser.add_argument("--json", action="store_true", help="Machine output, no browser or pairing code")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--online", action="store_true", help="Allow package downloads during Install")
    parser.add_argument("--rehearsal", action="store_true", help="Create a permanently offline Guided FIFO workspace")
    args = parser.parse_args()
    if args.rehearsal and args.action != "guided-create":
        parser.error("--rehearsal is only for guided-create.")
    if sys.version_info < (3, 12) or os.name != "nt":
        parser.error("Use Windows with Python 3.12 or newer.")
    if args.action in preservation_actions:
        if args.workspace or args.packet or args.snapshot or args.online or args.json:
            parser.error("Preservation uses private console approval and fixed local storage.")
        from preservation.install import run as run_preservation
        return run_preservation(args.action, args.revision, args.run_id)
    if args.revision or args.run_id:
        parser.error("Revision and run ID belong to preservation only.")
    if args.action in {"create", "restore", "retire-clone", "approve", "use-installed", "rollback-release",
                       "enroll-fifo", "withdraw-fifo"} and not args.workspace:
        parser.error("Specify the exact target with --workspace.")
    if args.packet and args.action != "create" or args.snapshot and args.action not in {"restore", *(p.slug + "-restore" for p in PROFILES)}:
        parser.error("--packet is only for create and --snapshot is only for restore.")
    if args.action in RECOVERY_ACTIONS and args.action != "recovery-install" and not args.workspace:
        parser.error("Choose a new or registered Recovery studies folder with --workspace.")
    if not args.workspace and args.action in STUDY_ACTIONS:
        args.workspace = for_action(args.action).default
    if not args.workspace:
        args.workspace = DEFAULT
        try:
            args.workspace = Path(read(HOME / "last.json")["workspace"])
        except (Hold, OSError, ValueError, TypeError, KeyError):
            pass
    return display(args) if args.action else menu(args)


if __name__ == "__main__":
    raise SystemExit(main())
