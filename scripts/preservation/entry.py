"""Private entry point in a hash-checked release, started by the Windows launcher."""
from pathlib import Path
import sys

BASE=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(BASE/"scripts"))

if __name__=="__main__":
    from preservation.controller import session
    root,run,revision,release,mode=sys.argv[1:]
    session(Path(root),BASE,(run,revision,release),mode=="rehearsal")
