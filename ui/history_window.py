"""ui/history_window.py -- Tools -> Load Data: what the plant recorded, loaded and looked at.

DSH files are picked, as many as wanted, and taken into the app's own store one after the other
(core/plant_history.py). A period of it is then chosen, its signals found by name or KKS tag, and
those ticked drawn with their alarm and trip levels, on the chart of Data Brain's Trend Data.

The app keeps one such window. Closed while files are read, it goes on reading them.
"""
from __future__ import annotations

import os
import re
from datetime import datetime, timezone

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QComboBox, QFileDialog, QLineEdit, QMessageBox, QStackedWidget, QTreeWidget, QTreeWidgetItem

import paths
from core import plant_history
from core.workers import Job
from ui import kit, rows, ui_state
from ui.claude_assistant import trend_chart, trend_signals

_MOST = 12                  # signals on the chart at once
_SHOWN = 400                # rows of what was found
_FOLDER_KEY = "dsh_folder"


def _words(text: str) -> str:
    return " ".join(re.sub(r"[^A-Z0-9]+", " ", text.upper()).split())


def _said(period: plant_history.Period) -> str:
    a, b = (datetime.fromtimestamp(t + plant_history.PLANT_CLOCK, timezone.utc) for t in (period.begins, period.ends))
    end = f"{b:%H:%M}" if a.date() == b.date() else f"{b:%d %b %H:%M}"
    return f"Unit {period.plant or '?'}   {a:%d %b %Y %H:%M} – {end}   ({trend_signals.how_long(period.ends - period.begins)})"


def _signal(db: str, period: plant_history.Period, name: plant_history.Name) -> trend_signals.Signal:
    times, values = plant_history.samples(db, period, name.id)
    return trend_signals.Signal(name.name, name.label, name.unit, trend_signals.tag_in(name.name, name.label),
                                not name.unit and all(v in (0.0, 1.0) for v in values if v == v), times, values)


class HistoryWindow(kit.Window):

    def __init__(self, parent=None):
        super().__init__("Plant history", parent)
        self._waiting: list = []            # files still to read
        self._wanted = self._new = 0        # of those picked: how many, and how many of them were new
        self._failed: list = []
        self._names: list = []              # [(Name, its words, its tag without spaces)] of the period
        self._ticked: dict = {}             # {name: Name}, in the order they were ticked
        self._read: dict = {}               # {name: trend_signals.Signal} of the period
        self._blocking = False

        self.period = QComboBox(minimumWidth=360)
        self.period.currentIndexChanged.connect(lambda _i: self._on_period())
        self.btn_remove = kit.button("Remove", "trash-2", self._remove, "Take this period out of the app. The DSH files stay as they are", "quiet")
        self._pulse, self.lbl = kit.Pulse(), kit.label("", "2")
        self._pulse.hide()
        self.col.addLayout(kit.line(self.period, self.btn_remove, self._pulse, (self.lbl, 1),
                                    kit.button("Add DSH files…", "plus", self.add, "History files of the operator stations, an hour each:\n"
                                               "HD20231011_150000GMT.DSH. Several can be picked at once", "primary")))

        self.search = QLineEdit(placeholderText="Signal or KKS tag: GEN PWR, CONDR HTWL LVL, 10LAC10…", clearButtonEnabled=True)
        self.search.textChanged.connect(lambda _text: self._typed.start())
        self._typed = QTimer(self, singleShot=True, interval=200, timeout=self._list)
        self.tree = QTreeWidget()
        rows.dress(self.tree)
        self.tree.itemChanged.connect(self._on_tick)
        found = kit.Card(margins=(10, 10, 6, 6))
        found.col.addWidget(self.search)
        found.col.addWidget(self.tree, 1)

        self.chart = trend_chart.TrendView()
        self._hint = kit.label("", "3", wrap=True)
        self._hint.setAlignment(Qt.AlignCenter)
        self._pages = QStackedWidget()
        self._pages.addWidget(self._hint)
        self._pages.addWidget(self.chart)
        sheet = kit.Card(margins=(6, 6, 6, 8))
        sheet.col.addWidget(self._pages)

        self._split = kit.FoldSplitter(0.3, 300, 520)
        self._split.addWidget(found)
        self._split.addWidget(sheet)
        self.col.addWidget(self._split, 1)
        trend_chart.fit(self)
        self._show_periods()

    def open(self, db_path: str, dcs_folder: str) -> None:
        """Show the window; the levels come from these. With nothing loaded yet, ask for files at once."""
        self.chart.look_in(db_path, dcs_folder)
        self.show()
        self.raise_()
        self.activateWindow()
        if not self.period.count() and not self._waiting:
            self.add()

    # ── loading ──────────────────────────────────────────────────────────

    def add(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(self, "History files", ui_state.get(_FOLDER_KEY, ""), "Plant history (*.dsh);;All files (*)")
        if files:
            ui_state.put(_FOLDER_KEY, os.path.dirname(files[0]))
            self.load(files)

    def load(self, files: list) -> None:
        idle = not self._waiting
        if idle:
            self._wanted, self._new, self._failed = 0, 0, []
        new = [f for f in sorted(files) if f not in self._waiting]
        self._waiting += new
        self._wanted += len(new)
        if idle:
            self._next()

    def _next(self) -> None:
        self._pulse.setVisible(bool(self._waiting))
        self.btn_remove.setEnabled(not self._waiting)
        if self._waiting:
            path = self._waiting[0]
            self.lbl.setText(f"Reading {self._wanted - len(self._waiting) + 1} of {self._wanted}: {os.path.basename(path)}")
            Job.begin(path, lambda: plant_history.load(paths.PLANT_HISTORY, path), self._on_loaded)
            return
        there = self._wanted - self._new - len(self._failed)
        self.lbl.setText("  ·  ".join(filter(None, (
            f"{self._new} file{'s' if self._new != 1 else ''} loaded", f"{there} there already" if there else ""))))
        self._show_periods()
        if self._failed:
            QMessageBox.warning(self, "Not loaded", "\n".join(self._failed[:15] + ["…"] * (len(self._failed) > 15)))

    def _on_loaded(self, path, new, error: str) -> None:
        if error:
            self._failed.append(f"{os.path.basename(path)}: {error.removeprefix('ValueError: ')}")
        self._new += bool(new)
        self._waiting.pop(0)
        self._next()

    def _remove(self) -> None:
        period = self.period.currentData()
        if period is None or QMessageBox.question(
                self, "Remove", f"Take this period out of the app?\n\n{_said(period)}\n\n"
                                "It can be loaded again from its DSH files.") != QMessageBox.Yes:
            return
        self.period.setEnabled(False)
        self.btn_remove.setEnabled(False)
        self.lbl.setText("Removing…")
        Job.begin(None, lambda: plant_history.remove(paths.PLANT_HISTORY, period), self._on_removed)

    def _on_removed(self, _about, _answer, error: str) -> None:
        self.period.setEnabled(True)
        self.btn_remove.setEnabled(not self._waiting)
        self.lbl.setText(f"Not removed: {error}" if error else "")
        self._show_periods()

    # ── the period ───────────────────────────────────────────────────────

    def _show_periods(self) -> None:
        """List what is loaded, the period in use staying in use, though hours may have joined it."""
        was = self.period.currentData()
        found = plant_history.periods(paths.PLANT_HISTORY)
        self.period.blockSignals(True)
        self.period.clear()
        for period in found:
            self.period.addItem(_said(period), period)
        if was is not None:
            self.period.setCurrentIndex(next((i for i, p in enumerate(found) if set(p.hours) & set(was.hours)), 0 if found else -1))
        self.period.blockSignals(False)
        self.period.setVisible(bool(found))
        self.btn_remove.setVisible(bool(found))
        if self.period.currentData() != was or not found:
            self._on_period()

    def _on_period(self) -> None:
        period = self.period.currentData()
        self._names, self._read = [], {}
        self._list()
        self._draw()
        if period is not None:
            Job.begin(period, lambda: plant_history.names(paths.PLANT_HISTORY, period), self._on_names)

    def _on_names(self, period, names, error: str) -> None:
        if period != self.period.currentData():
            return
        if error:
            self.lbl.setText(error)
            return
        self._names = sorted(((n, _words(f"{n.label} {n.name}"), _words(n.name).replace(" ", "")) for n in names),
                             key=lambda e: (not e[0].moved, not e[0].unit, rows.natural(e[0].label)))
        here = {n.name: n for n in names}
        self._ticked = {name: here[name] for name in self._ticked if name in here}
        self._list()
        self._draw()

    # ── the signals ──────────────────────────────────────────────────────

    def _list(self) -> None:
        """Those on the chart first, then what was found: with the words typed in its name, or the tag."""
        words = _words(self.search.text())
        tag = words.replace(" ", "")
        found = [e for e in self._names if e[0].name not in self._ticked
                 and (all(w in e[1] for w in words.split()) or len(tag) > 4 and e[2].startswith(tag))]
        if words:                           # the words as typed before the same ones apart; else the order is kept
            found.sort(key=lambda e: f" {words}" not in f" {e[1]}")
        self._blocking = True
        self.tree.clear()
        if self._ticked:
            self._heading("On the chart")
            for name in self._ticked.values():
                self._row(name, True)
        if self._names:
            more = f", the first {_SHOWN} shown" if len(found) > _SHOWN else ""
            self._heading(f"{len(found):,} signal{'s' if len(found) != 1 else ''}{more}")
            for name, _words_of, _tag in found[:_SHOWN]:
                self._row(name, False)
        self._blocking = False

    def _heading(self, text: str) -> None:
        item = QTreeWidgetItem(self.tree)
        item.row = rows.Row(text, heading=True)
        item.setFlags(Qt.NoItemFlags)

    def _row(self, name: plant_history.Name, ticked: bool) -> None:
        item = QTreeWidgetItem(self.tree)
        item.signal = name
        item.row = rows.Row(name.label or name.name, f"{name.name}   {name.cpu}", "gauge" if name.unit else "zap",
                            "accent" if name.unit else "amber", side=f"{name.unit}\n{'' if name.moved else 'steady'}", faint=not name.moved)
        item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsUserCheckable)
        item.setCheckState(0, Qt.Checked if ticked else Qt.Unchecked)
        item.setToolTip(0, f"{name.label}\n{name.name}" + ("" if name.moved else "\nIt did not change in this period"))

    def _on_tick(self, item, _column: int) -> None:
        if self._blocking:
            return
        name = item.signal
        if item.checkState(0) != Qt.Checked:
            self._ticked.pop(name.name, None)
        elif len(self._ticked) < _MOST:
            self._ticked[name.name] = name
        else:
            kit.say(self, f"The chart holds {_MOST} signals: untick one first")
        self._draw()
        at = self.tree.verticalScrollBar().value()
        QTimer.singleShot(0, lambda: (self._list(), self.tree.verticalScrollBar().setValue(at)))    # not from within its own signal

    # ── the chart ────────────────────────────────────────────────────────

    def _draw(self) -> None:
        """Draw what is ticked, once all of it is read."""
        period, missing = self.period.currentData(), [n for n in self._ticked.values() if n.name not in self._read]
        if missing and self._names:
            Job.begin(period, lambda: [_signal(paths.PLANT_HISTORY, period, n) for n in missing], self._on_samples)
            return
        # One the station called bad all through has nothing to draw.
        found = [self._read[name] for name in self._ticked if name in self._read and any(v == v for v in self._read[name].values)]
        self._hint.setText("Add DSH files to begin: the history of the operator stations, one file an hour." if period is None
                           else "No good value was recorded for this in the period." if self._ticked and self._names
                           else "Tick signals at the left to see them here.")
        self._pages.setCurrentWidget(self.chart if found else self._hint)
        self.chart.set_signals(found)

    def _on_samples(self, period, signals, error: str) -> None:
        if period != self.period.currentData():
            return
        if error:
            self.lbl.setText(error)
            return
        self._read.update((s.name, s) for s in signals)
        self._draw()
