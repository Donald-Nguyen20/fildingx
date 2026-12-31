"""core/computer.py -- what the computer has to spare.

Asked before the app starts a program it could do without: several proposal cases worked
out side by side (proposal_check.py), a Claude started before there is a question
(ui/claude_assistant/standby.py). Qt-free.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes


class _Memory(ctypes.Structure):
    """MEMORYSTATUSEX, as Windows fills it."""
    _fields_ = [("length", wintypes.DWORD), ("load", wintypes.DWORD),
                *((name, ctypes.c_ulonglong) for name in ("total", "free", "page_total", "page_free",
                                                          "virtual_total", "virtual_free", "extended"))]


def free_memory() -> int:
    """The memory no program is using now, in bytes."""
    memory = _Memory(length=ctypes.sizeof(_Memory))
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(memory))
    return memory.free
