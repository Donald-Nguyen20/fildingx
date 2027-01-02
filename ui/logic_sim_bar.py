"""ui/logic_sim_bar.py -- trying the logic by hand on the sheet window (ui/logic_sheet.py).

The row of controls under the window's heading while "Simulate" is on, and what the sheet
is to show of it: every wire's value, set by a click. What works it out is
core/sheet_sim.py; one bench goes with the window from sheet to sheet, so that what is set
on one is seen on all. It starts from a plant nobody has said anything of, or from a moment
of what the plant recorded (`StartWindow`; core/recorded_state.py).
"""
from __future__ import annotations

from typing import NamedTuple

from PySide6.QtCore import QDateTime, QTimer, Signal
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import QComboBox, QDateTimeEdit, QInputDialog, QMenu, QToolTip, QWidget

import logic_query
import paths
from core import bench_case, plant_history, recorded_state, sheet_sim
from core.workers import Job
from ui import history_window, kit

_TICK_MS = 500              # while time runs: half a second of it every half second
_LISTED = 30                # signals a menu offers
_HINT = ("Click a value or a wire to set it. What nothing states is taken as 0; "
         "a figure stays unknown until you type it.")
_RECORDED = "recorded"      # in the place of a case: it starts from that moment
_CLOCK = "yyyy-MM-dd HH:mm:ss"


class State(NamedTuple):
    """One wire as the simulation has it."""
    value: object           # 0, 1, a figure, or None: not known
    held: bool              # set by the user
    on_off: bool
    tip: str


def shown(value) -> str:
    """A value as the sheet writes it."""
    if value is None:
        return "?"
    return "%.5g" % value


class StartWindow(kit.Window):
    """Where the simulation is to start from: a moment of what was recorded of that unit, or nothing."""
    picked = Signal(object)                 # seconds since 1970, GMT; None: nothing is stated

    def __init__(self, unit: str, when: float | None, parent=None):
        super().__init__("Start the simulation from", parent, large=False)
        self.period = QComboBox(minimumWidth=380)
        for period in plant_history.periods(paths.PLANT_HISTORY):
            if period.plant == unit:
                self.period.addItem(history_window.said(period), period)
        self.when = QDateTimeEdit(displayFormat="dd MMM yyyy  HH:mm:ss")
        self.period.currentIndexChanged.connect(lambda _i: self._fit())
        there = self.period.count() > 0
        self.col.addWidget(kit.label(
            "The plant as it was recorded: measurements, modes, valve positions and controller outputs stand as they did "
            "at that moment, and the logic goes on from there." if there else
            f"Nothing recorded of Unit {unit} is loaded. Add its DSH files in Tools, Load Data.", "2", wrap=True))
        for widget in (self.period, self.when):
            widget.setVisible(there)
            self.col.addWidget(widget)
        start = kit.button("Start there", "clock", self._start, "Takes some seconds", "primary")
        start.setEnabled(there)
        self.col.addLayout(kit.line(None, kit.button("Nothing stated", "", lambda: self._pick(None),
                                                     "As before: every contact 0, every figure unknown"), start))
        self._fit()
        for i in range(self.period.count() if when is not None else 0):
            if self.period.itemData(i).begins <= when <= self.period.itemData(i).ends:
                self.period.setCurrentIndex(i)
                self.when.setDateTime(_shown_at(when))

    def _fit(self) -> None:
        """Let only a moment of the period be taken; its middle to begin with."""
        period = self.period.currentData()
        if period is not None:
            self.when.setDateTimeRange(_shown_at(period.begins), _shown_at(period.ends))
            self.when.setDateTime(_shown_at((period.begins + period.ends) // 2))

    def _start(self) -> None:
        self._pick(plant_history.moment(self.when.dateTime().toString(_CLOCK)))

    def _pick(self, when) -> None:
        self.accept()
        self.picked.emit(when)


def _shown_at(when: float) -> QDateTime:
    """A moment as the plant's clock shows it."""
    return QDateTime.fromString(f"{plant_history.clock(when)}:00"[:19], _CLOCK)


class SimBar(QWidget):
    redraw = Signal()                       # what the sheet shows has changed
    go = Signal(str, int, str, str)         # a sheet is asked for: database, sheet, net, name

    def __init__(self, parent=None):
        super().__init__(parent)
        self.bench: sheet_sim.Bench | None = None
        self._folder = ""                   # the folder asked for last
        self._case = ("", None)             # and the case, with the time it is run to or the moment it starts from
        self._stands = ""                   # how the plant stood before the first step, where that was recorded
        self._names: dict = {}              # signal -> name: each is read from the databases once
        self._changes: list = []            # the named signals the last action moved
        self._play = kit.button("Run time", "play", self._run_or_stop,
                                "Let timers and pulses run as they would", checkable=True)
        self._next = kit.button("Next timer", "chevron-right", self._jump,
                                "Go on to the next thing a timer is waiting for")
        self._step = kit.button("+10 s", "", lambda: self._pass(10.0), "Let 10 seconds go by")
        self._reset = kit.button("Reset", "refresh-cw", self._start_over,
                                 "Give every signal back to the logic, time to 0")
        self._from = kit.button("Start from…", "clock", self._ask_start,
                                "Start from the plant as it was recorded at a moment (Tools, Load Data)")
        self._set = kit.button("Set by you", "", self._list_held, "What you hold; pick one to go to it")
        self._moved = kit.button("Changed", "", self._list_moved,
                                 "What the last action changed, on any sheet; pick one to go to it")
        self._status = kit.label(ink="3", wrap=True)
        self.setLayout(kit.line(self._play, self._next, self._step, self._reset, self._from, self._set, self._moved,
                                (self._status, 1)))
        self._clock = QTimer(self)
        self._clock.setInterval(_TICK_MS)
        self._clock.timeout.connect(self._tick)
        self._enable()

    # ── the bench ─────────────────────────────────────────────────────────
    def open(self, folder: str) -> None:
        """Have the simulation of that folder ready; `redraw` says when it is."""
        if folder == self._folder:
            if self.bench is not None:
                self.after()
            return                          # or it is being made
        self._begin(folder, ("", None), "Preparing the simulation of the whole plant…",
                    lambda: (sheet_sim.Bench(folder), ""))

    def _ask_start(self) -> None:
        """Have the user say what it is to start from."""
        folder, now = self._folder, self._case[1] if self._case[0] == _RECORDED else None

        def begin(when) -> None:
            if when is None:
                self._folder = ""
                self.open(folder)
                return
            self._begin(folder, (_RECORDED, when), f"Standing the plant as it was {plant_history.clock(when)}…",
                        lambda: bench_case.stood(folder, when, logic_query._ask(folder)))

        window = StartWindow(recorded_state.whose(self.bench.plant), now, self)
        window.picked.connect(begin)
        window.open()

    def play(self, folder: str, line: str, until: float) -> None:
        """Show the plant as a case (core/bench_case.py) leaves it at that time."""
        def work():
            bench = bench_case.play(folder, bench_case.parse(line), logic_query._ask(folder), until=until).bench
            _ = bench.plant.start           # what Reset goes back to: seconds of work, done here
            return bench, ""

        self._begin(folder, (line, until), f"Running the case up to {until:.4g} s…", work)

    def _begin(self, folder: str, case: tuple, said: str, work) -> None:
        self.stop()
        self.bench, self._folder, self._case, self._names = None, folder, case, {}
        self._enable()
        self._status.setText(said)
        Job.begin((folder, case), work, self._ready)

    def _ready(self, asked: tuple, made, failed: str) -> None:
        if asked != (self._folder, self._case):
            return                          # something else was asked for since
        if failed:
            self._folder = ""
            self._status.setText(f"The simulation could not be made: {failed}")
            return
        self.bench, self._stands = made
        self._enable()
        self.after()

    def stop(self) -> None:
        self._clock.stop()
        self._play.setChecked(False)

    def _enable(self) -> None:
        for button in (self._play, self._next, self._step, self._reset, self._from, self._set, self._moved):
            button.setEnabled(self.bench is not None)

    # ── what the sheet shows ──────────────────────────────────────────────
    def states(self, folder: str, db: str, sheet: int, nets) -> dict | None:
        """{net: State} of the nets of a sheet; None while there is nothing to show."""
        bench = self.bench
        if bench is None or folder != self._folder:
            return None
        out = {}
        for net in nets:
            signal = bench.signal(db, sheet, net)
            if signal is None:
                continue
            value, held = bench.value(signal), signal in bench.held
            said = "not known" if value is None else shown(value)
            out[net] = State(value, held, bench.is_on_off(signal), "\n".join(filter(None, (
                f"{self._name(signal)} = {said}", "Set by you" if held else "",
                "Click to set, right-click for more"))))
        return out

    def _name(self, signal: int) -> str:
        name = self._names.get(signal)
        if name is None:
            name = self._names[signal] = self.bench.name(signal)
        return name

    # ── what the user does ────────────────────────────────────────────────
    def act(self, db: str, sheet: int, net: str, menu: bool) -> None:
        """A click on a wire or on its value; `menu` for the right button."""
        bench = self.bench
        if bench is None:
            return
        signal = bench.signal(db, sheet, net)
        if signal is None:
            QToolTip.showText(QCursor.pos(), "Nothing in the logic carries this wire.", self)
            return
        on_off = bench.is_on_off(signal)
        if not menu:
            if on_off:
                bench.toggle(signal)
                self.after()
            else:
                self._type(signal)
            return
        asked = QMenu(self)
        if on_off:
            for value in (1, 0):
                asked.addAction(f"Set to {value}", lambda v=value: self._hold(signal, v))
        else:
            asked.addAction("Type a figure…", lambda: self._type(signal))
        back = asked.addAction("Give back to the logic", lambda: self._let_go(signal))
        back.setEnabled(signal in bench.held)
        asked.exec(QCursor.pos())

    def _hold(self, signal: int, value) -> None:
        self.bench.hold(signal, value)
        self.after()

    def _let_go(self, signal: int) -> None:
        self.bench.let_go(signal)
        self.after()

    def _type(self, signal: int) -> None:
        now = self.bench.value(signal)
        text, ok = QInputDialog.getText(self, "Set a figure", f"{self._name(signal)} =",
                                        text="" if now is None else shown(now))
        if not ok or not text.strip():
            return
        try:
            value = float(text.strip().replace(",", "."))
        except ValueError:
            self._status.setText(f"“{text.strip()}” is not a number.")
            return
        self._hold(signal, value)

    # ── time ──────────────────────────────────────────────────────────────
    def _run_or_stop(self) -> None:
        if self._play.isChecked() and self.bench is not None:
            self.bench.mark = len(self.bench.run.changes)       # "Changed" tells all of this run
            self._clock.start()
        else:
            self._clock.stop()

    def _tick(self) -> None:
        before = len(self.bench.run.changes)
        self.bench.advance(_TICK_MS / 1000, anew=False)
        if len(self.bench.run.changes) != before:
            self.after()
        else:
            self._say()

    def _jump(self) -> None:
        due = self.bench.next_due()
        if due is not None:
            self._pass(due - self.bench.now + 1e-6)

    def _pass(self, seconds: float) -> None:
        self.bench.advance(seconds)
        self.after()

    def _start_over(self) -> None:
        self.stop()
        self.bench.reset()
        self.after()

    # ── what is told ──────────────────────────────────────────────────────
    def after(self) -> None:
        """Say what the last action did, and have what shows values drawn again."""
        self._say()
        self.redraw.emit()

    def _named_moves(self) -> list:
        """[(signal, what it was, what it is)] of the last action: the signals the design names,
        one of each name -- a register is copied onto many sheets."""
        seen, out = set(), []
        for signal, old, new in self.bench.moved():
            name = self.bench.plant.net.name(signal)
            if name and name not in seen:
                seen.add(name)
                out.append((signal, old, new))
        return out

    def _say(self) -> None:
        bench = self.bench
        due = bench.next_due()
        self._next.setEnabled(due is not None)
        self._set.setText(f"Set by you ({len(bench.held)})")
        self._set.setEnabled(bool(bench.held))
        self._changes = self._named_moves()
        self._moved.setText(f"Changed ({len(self._changes)})")
        self._moved.setEnabled(bool(self._changes))
        said = [f"t = {bench.now:.1f} s"]
        if due is not None:
            left = due - bench.now
            said.append(f"next timer in {left:.0f} s" if left >= 100 else f"next timer in {left:.3g} s")
        if bench.going:
            said.append(f"{bench.going} control function{'s' if bench.going > 1 else ''} on the way")
        if bench.run.stopped:
            said.append(bench.run.stopped)
        if self._stands:
            said.append(self._stands)
        elif not bench.held and not bench.now:
            said.append(_HINT)
        self._status.setText("  ·  ".join(said))

    def _list_held(self) -> None:
        self._list([(signal, None, value) for signal, value in self.bench.held.items()], back=True)

    def _list_moved(self) -> None:
        self._list(self._changes)

    def _list(self, rows: list, back: bool = False) -> None:
        menu = QMenu(self)
        for signal, old, new in rows[:_LISTED]:
            change = f"= {shown(new)}" if old is None and back else f"{shown(old)} → {shown(new)}"
            at = self.bench.where(signal)
            entry = menu.addAction(f"{self._name(signal)}   {change}   ({self.bench.sheet_label(signal)})")
            entry.setEnabled(at is not None)
            if at is not None:
                entry.triggered.connect(lambda _on=False, a=at, n=self._name(signal): self.go.emit(a[0], a[1], a[2], n))
        if len(rows) > _LISTED:
            menu.addAction(f"and {len(rows) - _LISTED} more").setEnabled(False)
        if back and rows:
            menu.addSeparator()
            menu.addAction("Give all back to the logic", self._start_over)
        menu.exec(QCursor.pos())
