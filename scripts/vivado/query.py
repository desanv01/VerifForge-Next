"""Windows-only Q1 owner. No CLI, grant source, launcher options or project input.

Only the trusted local coordinator may call run(). Its private current() adapter
must authenticate the reviewed grant, exclusive host reservation and continued
offline isolation (including machine configuration, startup hooks and license
policy). Environment filtering is not network isolation. Never expose current()
or Grant as request data. A claim without a receipt requires manual review.
"""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
import ctypes as C
from ctypes import wintypes as W
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import stat
import threading
import time
from typing import Callable
from uuid import UUID

from veriforge.kicad import owned_process as win
from veriforge.vivado import readiness


_BIN = Path(r"C:\AMDDesignTools\2026.1\Vivado\bin")
_BATCH = _BIN / "vivado.bat"
_EXE = _BIN / "unwrapped/win64.o/vivado.exe"
_CMD = Path(r"C:\Windows\System32\cmd.exe")
_ARGV = (str(_CMD), "/d", "/q", "/v:off", "/c", str(_BATCH), "-mode", "batch",
         "-source", "recipe.tcl", "-log", "vivado.log", "-journal", "vivado.jou")
_BAT_HASH = "a5f91ee867cea61be4355caf9f7a784c6c34351c5c1d1618562ddda299e38a8b"
_EXE_HASH = "3a4e9e3f03d20cd1994dc2eff44566af7a10eaaae04429e9d460bffe3b0e86e4"
_SCRIPT_HASH = "3e8f46cf77453a4e203554fc76eb355c0370ec7c12bfbafa784d35eb83b8017e"
_PARTS = ("xc7a200tsbg484-1", "xc7a100tcsg324-1", "xc7a35tcpg236-1")
_MIB = 1 << 20
_LIMITS = {"cache": 128 * _MIB, "scratch": 320 * _MIB, "output": 64 * _MIB}
_PIPE_CAP = 4 * _MIB
_LIVE_SECONDS = 60
_CLEANUP_SECONDS = 60


@dataclass(frozen=True)
class Grant:
    """Private coordinator attestation. Times are UTC Unix seconds."""
    grant_id: str
    issued_at: int
    expires_at: int
    release_sha256: str
    isolation_sha256: str


class _Stop(Exception):
    """A fixed reason code, never raw tool output."""


def _require(ok, code):
    if not ok:
        raise _Stop(code)


def _bytes(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")


def _digest(data):
    return sha256(data).hexdigest()


def _recipe():
    data = readiness.render_batch_recipe(readiness.BatchRecipe.DEVICE_QUERY).encode("ascii")
    _require(_digest(data) == _SCRIPT_HASH, "recipe_changed")
    return data


def release_sha256() -> str:
    """Private admission pins these installed bytes before importing the owner."""
    return _digest(_bytes({
        "owner": _digest(Path(__file__).read_bytes()),
        "process": _digest(Path(win.__file__).read_bytes()),
        "readiness": _digest(Path(readiness.__file__).read_bytes()),
        "script": _digest(_recipe()), "batch": _BAT_HASH, "executable": _EXE_HASH,
    }))


def _authorize(grant_id, grant, release):
    _require(type(grant) is Grant and type(grant_id) is str and
             re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", grant_id)
             and UUID(grant_id).version == 4 and grant.grant_id == grant_id,
             "no_current_grant")
    _require(type(grant.issued_at) is int and type(grant.expires_at) is int
             and grant.issued_at <= time.time() < grant.expires_at
             and 0 < grant.expires_at - grant.issued_at <= 900, "grant_expired")
    _require(grant.release_sha256 == release and type(grant.isolation_sha256) is str
             and re.fullmatch("[0-9a-f]{64}", grant.isolation_sha256), "review_missing")


def _plain(path: Path):
    for p in (*reversed(path.parents), path):
        meta = p.lstat()
        _require(not getattr(meta, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                 and not stat.S_ISLNK(meta.st_mode), "linked_path")
    return meta


def _container_without_network():
    """Check the current AppContainer token. The external owner also verifies
    firewall policy and absence of a loopback exemption before issuing a grant.
    """
    class Cap(C.Structure):
        _fields_ = [("sid", C.c_void_p), ("attributes", W.DWORD)]

    class Caps(C.Structure):
        _fields_ = [("count", W.DWORD), ("values", Cap * 64)]

    api = C.WinDLL("advapi32", use_last_error=True)
    token = W.HANDLE()
    _require(api.OpenProcessToken(C.c_void_p(-1), 8, C.byref(token)), "token_query")
    try:
        length = W.DWORD()
        isolated = W.DWORD()
        _require(api.GetTokenInformation(token, 29, C.byref(isolated), C.sizeof(isolated),
                                         C.byref(length)) and isolated.value == 1, "not_isolated")
        data = C.create_string_buffer(16384)
        _require(api.GetTokenInformation(token, 30, data, len(data), C.byref(length)), "capability_query")
        caps = Caps.from_buffer(data)
        _require(caps.count <= 64, "capability_count")
        for index in range(caps.count):
            out = W.LPWSTR()
            _require(api.ConvertSidToStringSidW(C.c_void_p(caps.values[index].sid), C.byref(out)),
                     "capability_sid")
            try:
                _require(out.value not in ("S-1-15-3-1", "S-1-15-3-2", "S-1-15-3-3"),
                         "network_capability")
            finally:
                C.windll.kernel32.LocalFree(C.cast(out, C.c_void_p))
    finally:
        C.windll.kernel32.CloseHandle(token)


def _storage(base):
    # A transient AppContainer's redirected profile is unsafe for batch paths
    # and cannot retain a one-shot claim. Use only the installed owner's fixed
    # private, ignored storage. Never interpolate a user path or shell input.
    if (base.parent.name == "AC" and re.fullmatch(
            r"#!sandbox\.\{[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}\}", base.name, re.I)):
        _container_without_network()
        location = Path(__file__).absolute()
        _plain(location)
        base = location.parents[2] / ".coordination"
        _require(base.is_dir(), "missing_private_storage")
    _require(base.is_absolute() and base.drive.upper() == "C:" and
             re.fullmatch(r"[A-Za-z0-9_ .:\\-]+", str(base)), "unsupported_profile")
    _plain(base)
    return base


def _private_claim(grant_id):
    """Use the Windows known folder, never inherited environment paths."""
    buf = C.create_unicode_buffer(260)
    _require(C.windll.shell32.SHGetFolderPathW(None, 28, None, 0, buf) == 0, "local_profile")
    base = _storage(Path(buf.value))
    for component in ("VerifForgeNext", "Q1"):
        base /= component
        base.mkdir(exist_ok=True)
        _plain(base)
    claim = base / grant_id
    _create_private_directory(claim)
    return claim


def _create_private_directory(claim):
    # Protected DACL at creation. Child files inherit SYSTEM and owner rights
    # only. ERROR_ALREADY_EXISTS consumes the grant, even after a crash.
    class Security(C.Structure):
        _fields_ = [("length", W.DWORD), ("descriptor", C.c_void_p), ("inherit", W.BOOL)]

    sd = C.c_void_p()
    _require(C.windll.advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(
        "D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;OW)", 1, C.byref(sd), None), "private_acl")
    try:
        attrs = Security(C.sizeof(Security), sd, False)
        _require(C.windll.kernel32.CreateDirectoryW(str(claim), C.byref(attrs)), "claim_unavailable")
    finally:
        C.windll.kernel32.LocalFree(sd)
    _plain(claim)


def _write(path, data):
    with path.open("xb") as stream:
        _require(stream.write(data) == len(data), "short_write")
        stream.flush()
        os.fsync(stream.fileno())


@contextmanager
def _pin(path, expected):
    """Reject links. Hold read-only sharing through process settlement."""
    import msvcrt
    meta = _plain(path)
    _require(stat.S_ISREG(meta.st_mode) and meta.st_nlink == 1 and 0 < meta.st_size <= 512 * _MIB,
             "unexpected_input")
    create = C.WinDLL("kernel32", use_last_error=True).CreateFileW
    create.argtypes = [W.LPCWSTR, W.DWORD, W.DWORD, C.c_void_p, W.DWORD, W.DWORD, W.HANDLE]
    create.restype = W.HANDLE
    handle = create(str(path), 0x80000000, 1, None, 3, 0x00200000, None)
    _require(handle != W.HANDLE(-1).value, "input_lock_failed")
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except BaseException:
        C.windll.kernel32.CloseHandle(W.HANDLE(handle))
        raise
    with os.fdopen(fd, "rb") as stream:
        _require(os.path.samestat(meta, os.fstat(fd)), "input_replaced")
        digest = sha256()
        while chunk := stream.read(_MIB):
            digest.update(chunk)
        _require(digest.hexdigest() == expected, "input_digest_mismatch")
        yield meta
        _require(os.path.samestat(meta, _plain(path)), "input_replaced")


def _environment(work):
    home = work / "home"
    temp = work / "tmp"
    return {
        "SystemRoot": r"C:\Windows", "WINDIR": r"C:\Windows", "COMSPEC": str(_CMD),
        "PATH": rf"C:\Windows\System32;C:\Windows;{_BIN}", "PATHEXT": ".COM;.EXE;.BAT;.CMD",
        "PROCESSOR_ARCHITECTURE": "AMD64", "TEMP": str(temp), "TMP": str(temp),
        "HOME": str(home), "USERPROFILE": str(home), "HOMEDRIVE": home.drive,
        "HOMEPATH": str(home)[len(home.drive):], "APPDATA": str(home / "roaming"),
        "LOCALAPPDATA": str(home / "local"), "XILINX_LOCAL_USER_DATA": str(work / "cache"),
    }


def _usage(work, pipe_bytes):
    _plain(work)
    sizes = dict(cache=0, scratch=0, output=pipe_bytes)
    pending, entries = [work], 0
    while pending:
        folder = pending.pop()
        meta = folder.lstat()
        _require(stat.S_ISDIR(meta.st_mode) and
                 not getattr(meta, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT,
                 "linked_output")
        with os.scandir(folder) as it:
            for entry in it:
                entries += 1
                _require(entries <= 16384, "entry_limit")
                try:
                    # Windows DirEntry.stat can omit the hard-link count.
                    info = os.stat(entry.path, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                _require(not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT,
                         "linked_output")
                path = Path(entry.path)
                if stat.S_ISDIR(info.st_mode):
                    pending.append(path)
                    continue
                _require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "linked_output")
                top = path.relative_to(work).parts[0]
                category = {"cache": "cache", "tmp": "scratch", "home": "scratch"}.get(top, "output")
                sizes[category] += info.st_size
                _require(sizes[category] <= _LIMITS[category], category + "_limit")
    return {**sizes, "entries": entries}


def _observations(data: bytes):
    lines = data.splitlines()
    markers = [line for line in lines if line.startswith(b"VF_")]
    _require(len(markers) == 4 and markers[0] == b"VF_VERSION 2026.1", "unexpected_version_or_markers")
    counts = {}
    for part, line in zip(_PARTS, markers[1:], strict=True):
        found = re.fullmatch(rb"VF_PART " + part.encode() + rb" ([01])", line)
        _require(found, "unexpected_part_records")
        counts[part] = int(found[1])
    _require(counts[_PARTS[0]] == 1, "selected_part_unavailable")
    builds = {}
    for key, pin in (("SW", 6511674), ("IP", 6504888), ("SharedData", 6501428)):
        rows = [line for line in lines if key.encode() + b" Build" in line]
        _require(len(rows) == 1 and re.fullmatch(
            rb"\s*(?:\*{2,6}\s+)?" + key.encode() + rb" Build " + str(pin).encode() + rb"(?: on .+)?",
            rows[0]), "build_not_confirmed")
        builds[key] = pin
    return {"version": "2026.1", "builds": builds, "counts": counts}


class _LauncherApi(win.WindowsApi):
    """Allow the batch launcher to spawn its own tree, never to break away."""

    def create_job(self):
        job = super().create_job()
        try:
            limits = win.ExtendedLimits()
            limits.basic.flags = 0x2000 | 0x8  # KILL_ON_JOB_CLOSE | ACTIVE_PROCESS
            limits.basic.active_limit = 16
            info = C.byref(limits), C.sizeof(limits)
            _require(self.kernel.SetInformationJobObject(job, 9, *info), "job_tree_policy")
            result = win.ExtendedLimits()
            _require(self.kernel.QueryInformationJobObject(
                job, 9, C.byref(result), C.sizeof(result), C.byref(W.DWORD()))
                and result.basic.flags == limits.basic.flags
                and result.basic.active_limit == 16, "job_tree_policy")
            return job
        except BaseException:
            self.close(job)
            raise

    def accounting(self, job):
        """Count even processes too short-lived for the membership snapshots."""
        class Accounting(C.Structure):
            _fields_ = [("times", C.c_longlong * 4), ("faults", W.DWORD),
                        ("total", W.DWORD), ("active", W.DWORD), ("terminated", W.DWORD)]

        result = Accounting()
        size = W.DWORD()
        _require(self.kernel.QueryInformationJobObject(
            job, 1, C.byref(result), C.sizeof(result), C.byref(size))
            and size.value == C.sizeof(result), "job_accounting_unavailable")
        return {"total": result.total, "active": result.active, "terminated": result.terminated}


class _Tree(win.OwnedProcess):
    """The shared owner handles suspended creation, assignment and cleanup."""

    def __init__(self, work, before_resume, exe_identity):
        self.before_resume = before_resume
        self.exe_identity = exe_identity
        self.exe_handle = None
        self.exe_record = None
        self.rejected_image = None
        self.timer = None
        self.expired = False
        self.watchdog_failed = False
        super().__init__(_ARGV, env=_environment(work), cwd=str(work),
                         _api=_LauncherApi(), separate_stderr=True)

    def _deadline(self):
        self.expired = True
        try:
            self.api.terminate_job(self.job)
        except Exception:
            self.watchdog_failed = True

    def _observe_image(self, members):
        children = set(members) - {self.pid}
        if not children:
            return
        _require(len(children) == 1, "ambiguous_descendants")
        pid, = children
        if self.exe_handle is None:
            # capture_member opens the PID, checks membership on that handle
            # and obtains creation time and QueryFullProcessImageNameW.
            handle, record = self.api.capture_member(self.job, pid)
            self.extra_handles.append(handle)  # OwnedProcess closes even on error.
            if Path(record["image"]) != _EXE:
                # Evidence only. A future owner must independently identify and
                # review the helper. Never follow or execute a discovered path.
                image = Path(record["image"])
                self.rejected_image = dict(pid=pid, created=record["creation_identity"][1],
                                           name=image.name, path_sha256=_digest(str(image).encode()))
                denied = _Stop("descendant_path")
                denied.rejected_image = self.rejected_image
                raise denied
            _require(os.path.samestat(self.exe_identity, _plain(_EXE)), "descendant_replaced")
            _require(record["creation_identity"][0] == pid
                     and record["creation_identity"][1] >= self.creation_identity[1]
                     and self.api.poll(handle) is None, "descendant_not_observed_live")
            self.exe_handle = handle
            self.exe_record = {**record, "sha256": _EXE_HASH, "in_job": True}
        _require(pid == self.exe_record["pid"]
                 and self.api.identity(self.exe_handle) == self.exe_record["creation_identity"],
                 "descendant_identity")
        if self.api.poll(self.exe_handle) is None:
            _require(self.api.in_job(self.job, self.exe_handle), "descendant_membership")

    def qualify_exit(self, receipt):
        """Check the exact retained process before termination or handle close."""
        _require(self.exe_handle is not None, "missing_descendant")
        _require(self.api.identity(self.exe_handle) == self.exe_record["creation_identity"]
                 and os.path.samestat(self.exe_identity, _plain(_EXE)), "descendant_replaced")
        accounting = self.api.accounting(self.job)
        status = self.api.poll(self.exe_handle)
        receipt["executable"] = {**self.exe_record, "exit_code": status}
        receipt["job_accounting"] = accounting
        # No helper executable is approved. Reject extra or missed processes
        # even if two snapshots happened to show the same set of PIDs.
        _require(accounting == {"total": 2, "active": 0, "terminated": 0}
                 and set(self.observed_members) == {self.pid, self.exe_record["pid"]},
                 "ambiguous_descendants")
        _require(status == 0, "descendant_exit")

    def verify_tree(self, *, require_alive=False):
        # The first call occurs while the principal is still suspended. A
        # subsequent call may see a completed launcher with live descendants.
        _require(self.api.identity(self._handle) == self.creation_identity, "root_identity")
        members = self.api.members(self.job)
        self.observed_members = sorted(set(self.observed_members).union(members))
        if self.timer is None:
            _require(members == (self.pid,) and self.api.in_job(self.job, self._handle)
                     and self.api.poll(self._handle) is None, "job_assignment")
            self.before_resume(self.creation_identity)
            self.start = time.monotonic()
            timer = threading.Timer(_LIVE_SECONDS, self._deadline)
            timer.start()
            self.timer = timer
        else:
            self._observe_image(members)
        return self.api.poll(self._handle) if not members else None

    def close_tree(self, **kwargs):
        if self.timer:
            self.timer.cancel()
            self.timer.join()  # No watchdog may reference a recycled job handle.
        return super().close_tree(**kwargs)


class _Pipes:
    """Nonblocking, single-reader capture of both handles under one byte cap."""

    def __init__(self, process):
        self.streams = {"stdout": process.stdout, "stderr": process.stderr}
        self.buffers = {name: bytearray() for name in self.streams}
        self.eof = set()
        self.overflow = False
        self.peek = C.WinDLL("kernel32", use_last_error=True).PeekNamedPipe
        self.peek.argtypes = [W.HANDLE, C.c_void_p, W.DWORD, C.c_void_p, C.POINTER(W.DWORD), C.c_void_p]
        self.peek.restype = W.BOOL

    def pull(self):
        import msvcrt
        activity = False
        for name, stream in self.streams.items():
            if name in self.eof:
                continue
            available = W.DWORD()
            handle = msvcrt.get_osfhandle(stream.fileno())
            if not self.peek(handle, None, 0, None, C.byref(available), None):
                _require(C.get_last_error() == 109, "pipe_failure")  # ERROR_BROKEN_PIPE
                self.eof.add(name)
            elif available.value:
                data = stream.read(min(available.value, 65536))
                _require(data, "short_pipe_read")
                room = _PIPE_CAP - self.size()
                self.buffers[name].extend(data[:room])
                self.overflow |= len(data) > room
                activity = True
        return activity

    def size(self):
        return sum(map(len, self.buffers.values()))


def _execute(claim, work, current, receipt, *, exe_identity):
    """The public API never takes command-line arguments or a working path."""
    def admitted(identity):
        _write(claim / "suspended.json", _bytes({"pid": identity[0], "created": identity[1],
                                                "assigned": True, "time": time.time()}))
        current()

    try:
        process = _Tree(work, admitted, exe_identity)
    except BaseException as exc:
        receipt["cleanup"] = getattr(exc, "cleanup_receipt", None)
        if getattr(exc, "rejected_image", None) is not None:
            receipt["unapproved_child"] = exc.rejected_image
        raise
    pipes = None
    try:
        pipes = _Pipes(process)
        next_check = 0
        while True:
            busy = pipes.pull()
            _require(not pipes.overflow, "pipe_limit")
            _require(not process.expired and time.monotonic() - process.start < _LIVE_SECONDS, "timeout")
            if time.monotonic() >= next_check:
                current()
                receipt["storage"] = _usage(work, pipes.size())
                next_check = time.monotonic() + .5
            status = process.poll()
            if status is not None:
                receipt["exit_code"] = status
                process.qualify_exit(receipt)
                break
            if not busy:
                time.sleep(.01)
    finally:
        if process.rejected_image is not None:
            receipt["unapproved_child"] = process.rejected_image
        receipt["elapsed_seconds"] = time.monotonic() - process.start
        end = time.monotonic() + _CLEANUP_SECONDS
        try:
            process.close_tree(grace=_CLEANUP_SECONDS - 1)
            receipt["cleanup"] = process.cleanup_receipt
            receipt["deadline_fired"] = process.expired
            receipt["watchdog_failed"] = process.watchdog_failed
            if pipes is not None:
                while len(pipes.eof) < 2 and time.monotonic() < end:
                    if not pipes.pull():
                        time.sleep(.01)
                receipt["pipes_drained"] = len(pipes.eof) == 2
                receipt["pipe_truncated"] = pipes.overflow
                for name, data in pipes.buffers.items():
                    _write(claim / (name + ".bin"), data)
                    receipt[name] = {"sha256": _digest(data), "size": len(data)}
        finally:
            try:
                process.stdout.close()
            finally:
                process.stderr.close()
            receipt["pipes_closed"] = True
            receipt["cleanup_in_budget"] = time.monotonic() <= end
    _require(not process.expired and receipt["elapsed_seconds"] < _LIVE_SECONDS, "timeout")
    _require(not pipes.overflow, "pipe_limit")
    _require(receipt["pipes_drained"] and receipt["cleanup_in_budget"]
             and not receipt["cleanup"]["errors"] and receipt["cleanup"]["final_member_pids"] == [],
             "uncertain_cleanup")
    receipt["storage"] = _usage(work, pipes.size())
    _require(status == 0, "query_exit")
    return bytes(pipes.buffers["stdout"])


def _capacity(work):
    class Memory(C.Structure):
        _fields_ = [("length", W.DWORD), ("load", W.DWORD)] + [
            (key, C.c_ulonglong) for key in ("physical", "free", "page", "available",
                                             "virtual", "unused", "extended")]
    memory = Memory()
    memory.length = C.sizeof(memory)
    _require(C.windll.kernel32.GlobalMemoryStatusEx(C.byref(memory))
             and min(memory.free, memory.available) >= 2048 * _MIB, "memory_floor")
    disk = shutil.disk_usage(work).free
    _require(disk >= 8192 * _MIB, "disk_floor")
    return {"ram": memory.free, "commit": memory.available, "disk": disk}


def run(grant_id: str, *, current: Callable[[], Grant | None]) -> dict:
    """Spend one Q1. The caller owns independent admission and license review.

    Do not retry after any exception. A retained claim is definitive evidence
    of consumption, and missing terminal evidence means uncertain effects.
    """
    grant = current()
    release = release_sha256()
    _authorize(grant_id, grant, release)
    _require(os.name == "nt" and C.sizeof(C.c_void_p) == 8, "windows_x64_only")
    deadline = time.monotonic() + grant.expires_at - time.time()

    def recheck():
        _require(current() == grant and time.monotonic() < deadline, "grant_changed")
        _authorize(grant_id, grant, release)

    claim = _private_claim(grant_id)
    receipt = {
        "schema": "vivado.q1.v1", "grant": asdict(grant), "started": time.time(),
        "script_sha256": _SCRIPT_HASH, "launcher_sha256": _BAT_HASH, "exe_sha256": _EXE_HASH,
        "license_release": "unverified", "execution": "held", "design_verdict": "not_evaluated",
    }
    try:
        _write(claim / "claim.json", _bytes(receipt))
        work = claim / "work"
        work.mkdir()
        for folder in ("home", "home/local", "home/roaming", "tmp", "cache"):
            (work / folder).mkdir()
        recipe = work / "recipe.tcl"
        _write(recipe, _recipe())
        receipt["capacity"] = [_capacity(work)]
        recheck()
        with ExitStack() as locks:
            locks.enter_context(_pin(_BATCH, _BAT_HASH))
            exe_identity = locks.enter_context(_pin(_EXE, _EXE_HASH))
            locks.enter_context(_pin(recipe, _SCRIPT_HASH))
            _plain(_CMD)
            _require(release_sha256() == release and _usage(work, 0)["entries"] == 6,
                     "profile_changed")
            receipt["capacity"].append(_capacity(work))
            recheck()
            _require(time.monotonic() + _LIVE_SECONDS + _CLEANUP_SECONDS < deadline,
                     "insufficient_grant_time")
            stdout = _execute(claim, work, recheck, receipt, exe_identity=exe_identity)
        observations = _observations(stdout)
        _require(release_sha256() == release, "release_changed")
        recheck()
        receipt.update(execution="completed", query=observations)
    except _Stop as exc:
        receipt["reason"] = str(exc)
        if str(exc) in ("timeout", "query_exit", "descendant_exit", "uncertain_cleanup"):
            receipt["execution"] = {"timeout": "timed_out", "query_exit": "failed", "descendant_exit": "failed",
                                    "uncertain_cleanup": "cleanup_incomplete"}[str(exc)]
        elif str(exc).endswith("_limit"):
            receipt["execution"] = "resource_limited"
    except Exception:
        receipt["reason"] = "controller_error"
    finally:
        receipt["finished"] = time.time()
        temporary = claim / "receipt.partial"
        _write(temporary, _bytes(receipt))
        temporary.rename(claim / "receipt.json")
    return receipt
