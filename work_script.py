"""work_script.py -- run a script the agent wrote, with one folder to write to.

Data Brain can be asked for a file no form covers: a set of slides, a redrawn
profile. The agent writes a Python script for it, and a script can write
anywhere the user can -- one once left its drawing inside the document library.
Run by this, it can still read everything and can write to one place only,
paths.DATABRAIN_WORK. The app copies what it finds in its "out" folder to the
reports (ui/claude_assistant/new_files.py).

Usage:
    python work_script.py "<script in the work folder>"

The lock is Windows' own: the process gives up its right to write to anything
not marked for low-integrity programs, and only the work folder is. It holds for
what a script does through a C library (PyMuPDF, Qt) and for a program it starts,
which no check in Python would see. A process cannot take the right back.

Windows checks that mark on local NTFS drives. On a network drive it is the
audit hook below that refuses, and it sees Python's own file calls and not those
of a C library.
"""
from __future__ import annotations

import ctypes
import os
import runpy
import subprocess
import sys
import tempfile
from ctypes import wintypes

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from paths import DATABRAIN_WORK                             # noqa: E402

_LOW = "S-1-16-4096"                # the low integrity level
_TOKEN_INTEGRITY_LEVEL = 25
_SE_GROUP_INTEGRITY = 0x20
_TOKEN_QUERY, _TOKEN_ADJUST_DEFAULT = 0x0008, 0x0080

_WRITES = os.O_WRONLY | os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_TRUNC
# Each with the places of its arguments that name a file it changes.
_CHANGES = {"os.remove": (0,), "os.rename": (0, 1), "os.mkdir": (0,), "os.rmdir": (0,),
            "os.truncate": (0,), "os.link": (1,), "os.symlink": (1,), "os.chmod": (0,),
            "shutil.copyfile": (1,), "shutil.copytree": (1,), "shutil.move": (0, 1),
            "shutil.rmtree": (0,)}
_STARTS = {"subprocess.Popen", "os.system", "os.startfile", "os.exec", "os.spawn",
           "_winapi.CreateProcess"}
_ONLINE = {"socket.connect", "socket.getaddrinfo", "socket.sendto", "socket.sendmsg"}


class _Label(ctypes.Structure):
    _fields_ = [("sid", ctypes.c_void_p), ("attributes", wintypes.DWORD)]


def prepare() -> None:
    """Make the work folder, and mark it as the place a locked script may write."""
    for sub in ("out", "tmp"):
        os.makedirs(os.path.join(DATABRAIN_WORK, sub), exist_ok=True)
    subprocess.run(["icacls", DATABRAIN_WORK, "/setintegritylevel", "(OI)(CI)L"],
                   check=True, capture_output=True,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def lock() -> None:
    """Give up, for good, the right to write outside the work folder."""
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    advapi.OpenProcessToken.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    advapi.ConvertStringSidToSidW.argtypes = [
        wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p)]
    advapi.GetLengthSid.argtypes = [ctypes.c_void_p]
    advapi.SetTokenInformation.argtypes = [
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    token, sid = wintypes.HANDLE(), ctypes.c_void_p()
    if not advapi.OpenProcessToken(kernel.GetCurrentProcess(),
                                   _TOKEN_QUERY | _TOKEN_ADJUST_DEFAULT, ctypes.byref(token)):
        raise ctypes.WinError(ctypes.get_last_error())
    if not advapi.ConvertStringSidToSidW(_LOW, ctypes.byref(sid)):
        raise ctypes.WinError(ctypes.get_last_error())
    label = _Label(sid, _SE_GROUP_INTEGRITY)
    if not advapi.SetTokenInformation(token, _TOKEN_INTEGRITY_LEVEL, ctypes.byref(label),
                                      ctypes.sizeof(label) + advapi.GetLengthSid(sid)):
        raise ctypes.WinError(ctypes.get_last_error())


def inside(path) -> bool:
    try:
        full = os.path.normcase(os.path.realpath(os.fsdecode(path)))
    except (TypeError, ValueError, OSError):
        return False
    root = os.path.normcase(os.path.realpath(DATABRAIN_WORK))
    return full == root or full.startswith(root + os.sep)


def _watch(event: str, args: tuple) -> None:
    if event == "open":
        path, _mode, flags = args
        if (isinstance(path, int) or not (flags or 0) & _WRITES
                or str(path).lower() in ("nul", "\\\\.\\nul") or inside(path)):
            return
    elif event in _CHANGES:
        path = next((args[i] for i in _CHANGES[event]
                     if i < len(args) and not inside(args[i])), None)
        if path is None:
            return
    elif event in _STARTS:
        raise PermissionError("a script cannot start another program here")
    elif event in _ONLINE:              # it can read the whole library
        raise PermissionError("a script cannot go online here")
    elif event == "sqlite3.connect":
        path = str(args[0])
        if "mode=ro" in path or path in ("", ":memory:") or inside(path):
            return
    else:
        return
    raise PermissionError(
        f"writing outside the work folder is blocked: {path} -- save to {DATABRAIN_WORK}")


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        if stream is not None:
            stream.reconfigure(encoding="utf-8", errors="replace")
    script = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else ""
    if not script.lower().endswith(".py") or not inside(script) or not os.path.isfile(script):
        sys.exit(f"Give a .py script that is in {DATABRAIN_WORK}")
    prepare()
    # openpyxl writes every sheet to a temporary file first. tempfile has already
    # looked up its folder, for paths.py, and does not look again.
    tempfile.tempdir = os.environ["TEMP"] = os.environ["TMP"] = os.path.join(
        DATABRAIN_WORK, "tmp")
    os.chdir(DATABRAIN_WORK)
    lock()
    sys.addaudithook(_watch)
    sys.argv = [script]
    runpy.run_path(script, run_name="__main__")


if __name__ == "__main__":
    main()
