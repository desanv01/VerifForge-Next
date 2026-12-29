"""No-input Group 11A check. This command prints a report, never a grant."""
import json
from pathlib import Path
import sys


def main():
    if len(sys.argv) != 1:
        print("The offline rehearsal accepts no arguments.", file=sys.stderr)
        return 2
    # Support python -I -B scripts/preservation_offline from the successor root.
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from scripts.preservation_offline.rehearsal import run

    try:
        report = run()
    except Exception as exc:
        print(json.dumps({"execution": "failed", "adoption": "deferred",
                          "error_type": type(exc).__name__, "provenance": "synthetic"}))
        return 1
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
