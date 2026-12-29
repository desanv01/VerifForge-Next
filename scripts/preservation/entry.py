"""Private entry point in a hash-checked release, started by the Windows launcher."""
from pathlib import Path
import sys

BASE=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(BASE/"scripts"))

if __name__=="__main__":
    if sys.argv[1:] == ["archive"]:
        from preservation.historical import registered
        from preservation.server import serve_archive
        try:
            history = registered(BASE)
            serve_archive(history, BASE/"web")
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            sys.exit("Historical archive verification failed. Keep the saved copy for inspection.")
    elif len(sys.argv) == 6 and sys.argv[-1] in ("history", "rehearsal"):
        root,run,revision,release,mode=sys.argv[1:]
        from preservation.controller import session
        session(Path(root),BASE,(run,revision,release),mode=="rehearsal")
    else:
        sys.exit("Unknown preservation mode.")
