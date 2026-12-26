"""One private local session per foreground approval. No provider secrets."""
import secrets
import shutil
import subprocess
import threading

from daily.support import CONTEXT, ROOT, Hold, clean_environment, require

_FAILURE = "Private control unavailable. Check history before taking any further action."


class OwnerChannel:
    def __init__(self, container):
        self.container = container
        self.broken = False

    def __enter__(self):
        exe = shutil.which("docker.exe")
        require(exe, "Docker Desktop not found.")
        try:
            self.child = subprocess.Popen(
                [exe, "--context", CONTEXT, "exec", "-i", "--user", "4:70", self.container,
                 "/opt/app-venv/bin/python", "-B", "-m", "veriforge.core.guided_owner", "--channel"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                env=clean_environment(), cwd=ROOT, close_fds=True,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except OSError:
            raise Hold(_FAILURE) from None
        return self

    def exchange(self, wire, *, timeout):
        require(not self.broken and 0 < len(wire) <= 400000 and b"\n" not in wire, _FAILURE)
        # An incomplete transfer may have committed. Never re-use the stream
        # after a timeout, interruption, broken pipe or malformed frame.
        self.broken = True
        prefix = secrets.token_hex(16).encode() + b" "
        reply = []

        def transfer():
            try:
                self.child.stdin.write(prefix + wire + b"\n")
                self.child.stdin.flush()
                reply.append(self.child.stdout.readline(32769 + len(prefix)))
            except (OSError, ValueError):
                pass

        thread = threading.Thread(target=transfer, daemon=True)
        thread.start()
        thread.join(timeout)
        require(not thread.is_alive() and reply and len(reply[0]) <= 32768 + len(prefix)
                and reply[0].startswith(prefix)
                and reply[0].endswith(b"\n"), _FAILURE)
        self.broken = False
        return reply[0][len(prefix):-1]

    def __exit__(self, *_):
        child = self.child
        try:
            if self.broken and child.poll() is None:
                child.kill()
            child.stdin.close()
            child.wait(timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            if child.poll() is None:
                child.kill()
            child.wait(timeout=5)
        finally:
            child.stdout.close()
