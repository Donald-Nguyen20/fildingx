"""
core/workers.py — work that takes a while, done off the UI thread.
"""
import json
import subprocess

from PySide6.QtCore import QThread, Signal

import paths

_QUIETLY = (getattr(subprocess, "CREATE_NO_WINDOW", 0)
            | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0))


def run_helper(option: str, *args, timeout: float = 1200) -> str:
    """Run one of the app's commands (paths.HELPERS) in a program of its own, below everything
    else the computer does: for work of minutes, which on a thread of the app would leave its
    windows dragging. Returns what it says went wrong, which counts only when what it was to
    make is not there."""
    made = subprocess.run(paths.helper_args(option, *args), capture_output=True,
                          stdin=subprocess.DEVNULL, creationflags=_QUIETLY, timeout=timeout)
    said = made.stdout.decode("utf-8", "replace").strip()
    try:
        return json.loads(said)["error"]
    except (ValueError, KeyError, TypeError):
        lines = made.stderr.decode("utf-8", "replace").strip().splitlines()
        return lines[-1] if lines else f"it ended with code {made.returncode}"


class Job(QThread):
    """One piece of work whose answer the UI is told of when it is there.

        Job.begin(tag, lambda: read(tag), self._on_read)      # _on_read(tag, answer, error)

    `about` comes back with the answer, so that one which is no longer wanted can be told
    from the one that is. The slot has to be a method of a QObject: then it runs on the UI
    thread."""
    done = Signal(object, object, str)          # about, the answer, what went wrong ("" if nothing did)
    _running: list = []                         # a thread nobody refers to is torn down while it runs

    def __init__(self, about, work):
        super().__init__()
        self._about, self._work = about, work

    def run(self) -> None:
        try:
            answer = self._work()
        except Exception as e:                  # noqa: BLE001 -- whoever asked says it
            self.done.emit(self._about, None, f"{type(e).__name__}: {e}")
        else:
            self.done.emit(self._about, answer, "")

    @classmethod
    def begin(cls, about, work, slot) -> None:
        cls._running[:] = [job for job in cls._running if not job.isFinished()]
        job = cls(about, work)
        job.done.connect(slot)
        cls._running.append(job)
        job.start()
