"""ui/claude_assistant/near_signals.py -- the DCS signals a question is about, handed over with it.

The agent used to spend its first lookups guessing how the drawings word a thing. The
map of the folder's signal names (core/signal_map.py) finds them from the question as it
was typed, Vietnamese or English, so the ten nearest go along under it. What that gives
is the right place to start, not a cheaper answer: most of what a question costs is the
sheets and the documents read after it (measured in this folder's CLAUDE.md).

In a trial the names made the agent look the documents up less, and one answer missed a
limit only a manual gives: the last paragraph of block() is there for that.

A map is made once for a folder as it is, in some seconds, off the UI thread (MapMaker).
Until it is there a question goes without.
"""
from __future__ import annotations

import logging
import os
import re
import sqlite3
import threading
from contextlib import closing
from itertools import zip_longest

from PySide6.QtCore import QObject, Signal

from core import signal_map

_LOG = logging.getLogger(__name__)
_COUNT = 10
# A name scores 0 to 2. Questions about the logic have theirs at 0.8 and more; what a
# question about something else finds stays near 0.5.
_FLOOR = 0.55
# Where one thing asked ends and the next begins, and how much of a question is read: a
# log pasted under one is not a question, and every part takes a fifth of a second.
_ENDS = re.compile(r"[,;:?!\n]|\.(?:\s|$)|\b(?:thì|thi|và|va|nhưng|nhung|rồi|roi)\b", re.IGNORECASE)
_PARTS, _LETTERS = 4, 400


def block(map_path: str, question: str) -> str:
    """The signals nearest to a question, to go under it in the prompt; "" for none."""
    if not map_path or not os.path.isfile(map_path):
        return ""
    try:
        with closing(signal_map.SignalMap(map_path)) as names:
            rows = [_row(name, names.places(name)) for name in _nearest(names, question)]
    except sqlite3.Error as e:                      # the agent still has `find`
        _LOG.warning("Signals nearest to the question not read from %s: %s", map_path, e)
        return ""
    if not rows:
        return ""
    return ("\n\n[Added by the app, not written by the user]\n"
            "Signals of the DCS logic nearest to this question, by their names alone (some may "
            "have nothing to do with it):\n" + "\n".join(rows) + "\n"
            "Where the question touches the logic, start `tree` and `uses` from these instead of "
            "`find`. They are names, not an answer, and they take nothing off the documents: "
            "limits, waiting times, procedures and what a machine stands are only there, so look "
            "those up as you would without this list.")


def _nearest(names: signal_map.SignalMap, question: str) -> list:
    """The names near enough to the question. One that asks several things ("pump A tripped,
    what resets it, and how long must it wait") comes near none as a whole, or near one of them
    alone, so its parts are asked by themselves too and they and the whole take turns. A part
    with one word the names know ("can it run again") says too little to be asked."""
    question = question[:_LETTERS]
    parts = [p for p in map(str.strip, _ENDS.split(question)) if p]
    asked = [question] if names.knows(question) else []
    if len(parts) > 1:
        asked += [part for part in parts if names.knows(part) > 1][:_PARTS]
    lists = [[name for name, score in names.find(text, _COUNT) if score >= _FLOOR]
             for text in asked]
    turns = (name for turn in zip_longest(*lists) for name in turn if name)
    return list(dict.fromkeys(turns))[:_COUNT]


def _row(name: str, places: list) -> str:
    cpu, sheet = places[0][:2]
    more = len(places) - 1
    return f"- {name}  @{cpu} {sheet}" + (f" and {more} more" if more else "")


class MapMaker(QObject):
    """Makes the map of a DCS folder, or finds the one already made.

    On a daemon thread, not a QThread: the first map of a folder takes some seconds, and a
    QThread still at it when the app is closed takes the whole program down."""

    done = Signal(str, str, str)                    # folder, map file or "", what went wrong or ""

    def __init__(self, folder: str, parent=None):
        super().__init__(parent)
        self.folder = folder

    def start(self) -> None:
        threading.Thread(target=self._make, name="signal-map", daemon=True).start()

    def _make(self) -> None:
        path = error = ""
        try:
            import logic_query
            path = logic_query.signal_map(self.folder)
        except Exception as e:                      # noqa: BLE001 -- said in the folder's tooltip
            _LOG.warning("No map of the signal names of %s: %s", self.folder, e)
            error = str(e) or type(e).__name__
        try:
            self.done.emit(self.folder, path, error)
        except RuntimeError:                        # the app was closed meanwhile
            pass
