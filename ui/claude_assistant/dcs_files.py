"""ui/claude_assistant/dcs_files.py -- what the app works out of a DCS folder by itself.

Two files of its own, made once for a folder as it is and found again from then on: the
map of its signal names (core/signal_map.py), in some seconds, and the logic table
(core/logic_table.py), in about a minute. "Select logic" is all the user does for
them. Until they are there, or when making one fails, questions go without: the agent and
DB Search read the drawings, as they always could.

The work goes on a daemon thread, not a QThread: a QThread still at it when the app is
closed takes the whole program down. The table is made in a program of its own, the app's
logic_query command, below everything else the computer does: a minute of Python on a
thread of the app would leave its windows dragging.
"""
from __future__ import annotations

import json
import logging
import subprocess
import threading

from PySide6.QtCore import QObject, Signal

import paths

_LOG = logging.getLogger(__name__)
_LONGEST = 1200                     # seconds; it takes about 50, on a slow computer some minutes
_QUIETLY = (getattr(subprocess, "CREATE_NO_WINDOW", 0)
            | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0))


class DcsFiles(QObject):
    """Finds the two files of a folder, or makes them: the map first, then the table."""

    names = Signal(str, str)                        # the map or "", what went wrong or ""
    making = Signal()                               # there is no table yet: it is being made
    table = Signal(str, str)                        # the table or "", what went wrong or "";
                                                    # always the last one, and always sent

    def __init__(self, folder: str, parent=None):
        super().__init__(parent)
        self.folder = folder

    def start(self) -> None:
        threading.Thread(target=self._work, name="dcs-files", daemon=True).start()

    def _work(self) -> None:
        try:
            self.names.emit(*self._try("map of the signal names", self._map))
            self.table.emit(*self._try("logic table", self._table))
        except RuntimeError:                        # the app was closed meanwhile
            pass

    def _try(self, what: str, make) -> tuple:
        try:
            return make(), ""
        except Exception as e:                      # noqa: BLE001 -- said in the folder's tooltip
            _LOG.warning("No %s for %s: %s", what, self.folder, e)
            return "", str(e) or type(e).__name__

    def _map(self) -> str:
        import logic_query
        return logic_query.signal_map(self.folder)

    def _table(self) -> str:
        from core import logic_table
        path = logic_table.ready(self.folder)
        if not path:
            self.making.emit()
            made = subprocess.run(paths.helper_args("--logic-query", "table", self.folder), capture_output=True,
                                  stdin=subprocess.DEVNULL, creationflags=_QUIETLY, timeout=_LONGEST)
            path = logic_table.ready(self.folder)
            if not path:
                raise OSError(_reason(made))
        return path


def _reason(made: subprocess.CompletedProcess) -> str:
    """What the command says went wrong: its {"error": ...}, else the last line it wrote."""
    said = made.stdout.decode("utf-8", "replace").strip()
    try:
        return json.loads(said)["error"]
    except (ValueError, KeyError, TypeError):
        lines = made.stderr.decode("utf-8", "replace").strip().splitlines()
        return lines[-1] if lines else f"it ended with code {made.returncode}"
