"""ui/claude_assistant/proposal_dialog.py -- the Check Proposal window.

Behind the link under a Data Brain answer that tried a proposal: the case as it was
understood, field by field, and what the DCS logic does with it second by second.
The steps can be changed and checked again. No language model takes part in here;
the case is read and run by core/proposal_case.py, as the answer's was.

The plant is the feedwater pumps, or with "Mills and Hold" ticked the mills, the Hold
button and the load too (core/proposal_case.system).

The network of the DCS folder is made once, kept in a file of its own and in
memory, so the first check of a folder takes a minute or so and the next ones a
second or a few. What follows when a pump or a mill more is lost goes on from the end
of the case for each of them, so it is filled in after the rest.
"""
from __future__ import annotations

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import QCheckBox, QHBoxLayout, QScrollArea, QSpinBox, QVBoxLayout, QWidget

from core import feed_pumps, mills, proposal_case
from core.proposal_case import NAMES, STATE_RANGE, Case, CaseError
from ui import kit
from ui.claude_assistant import proposal_html, trend_chart
from ui.claude_assistant.proposal_steps import StepRow
from ui.logic_sheet import LogicSheetWindow
from ui.paper import Marked, muted

_ROW_H = 38
_READING_SHEET = "Reading the sheet…"


class _CheckJob(QThread):
    """Tries the steps on the logic."""
    said = Signal(int, str)                 # sequence number, how far it is
    # sequence number, Result, [Loss] or None while they are worked out,
    # {signal: (ref, sheet)}, error
    done = Signal(int, object, object, object, str)

    def __init__(self, seq: int, folder: str, case: Case):
        super().__init__()
        self._args = seq, folder, case

    def run(self):
        seq, folder, case = self._args
        try:
            checker = proposal_case.checker(folder, lambda text: self.said.emit(seq, str(text)))
            result, net = checker.check(case), checker.net
            signals = {item.signal for item in (*result.findings, *result.lines) if item.signal >= 0}
            where = {s: (net.ref(s), net.sheet_label(s)) for s in signals}
            self.done.emit(seq, result, None, where, "")
            losses = checker.losses(case, result)
        except (CaseError, feed_pumps.ModelError) as exc:
            self.done.emit(seq, None, [], {}, str(exc))
        except Exception as exc:                        # noqa: BLE001 -- told in the window
            self.done.emit(seq, None, [], {}, f"The check failed: {type(exc).__name__}: {exc}")
        else:
            self.done.emit(seq, result, losses, where, "")


_EMPTY = ("Say what runs now, put in the steps and press Check. The steps are tried on the DCS logic of "
          "Unit 1; the result lists what the logic would do, second by second, with the sheet each line comes "
          "from. Tick “Mills and Hold” for a load change, a mill or the Hold button.")


class ProposalDialog(kit.Window):
    """Steps on the feedwater pumps, the mills and the load -> what the DCS logic does
    with them. Opened with a case, it shows that one and checks it at once."""

    def __init__(self, parent=None, dcs_folder: str = "", case: Case | None = None):
        super().__init__("Check Proposal", parent)
        self._folder, self._where, self._rows = dcs_folder, {}, []
        self._seq = 0
        self._sheet_window = None           # the DCS logic sheet a line's sheet opens
        self._start = ""                    # the plant the check running was given, in words
        self.view = Marked()
        self.view.document().setDocumentMargin(10)
        self.view.anchorClicked.connect(self._on_link)
        self.view.setHtml(muted(_EMPTY))
        self.lbl_status = kit.label("", "3", wrap=True)
        self._pulse = kit.Pulse()
        self._pulse.hide()
        case_card, result = kit.Card(margins=(16, 12, 10, 10)), kit.Card(margins=(8, 6, 6, 6))
        for part in (self._build_state(), self._build_mills()):
            case_card.col.addLayout(part)
        case_card.col.addWidget(kit.rule())
        case_card.col.addWidget(self._build_steps())
        case_card.col.addLayout(self._build_step_bar())
        result.col.addWidget(self.view)
        self.col.addWidget(case_card)
        self.col.addWidget(result, 1)
        self.col.addLayout(kit.line(self._pulse, (self.lbl_status, 1), kit.button("Close", slot=self.reject)))
        self.resize(1060, 860)
        if case is None:
            self.add_step()
        else:
            self._load(case)
            self.check()

    # ── the window ───────────────────────────────────────────────────────────

    def _build_state(self) -> QHBoxLayout:
        start = feed_pumps.State()
        self.chk = {}
        for key, name in NAMES.items():
            self.chk[key] = QCheckBox(name)
            self.chk[key].setChecked(getattr(start, key))
            self.chk[key].toggled.connect(lambda _on: self._on_state())
        self.spin_load = self._spin("load", 10, start.load)
        self.spin_speed = self._spin("speed", 50, start.speed)
        self.spin_travel = self._spin("travel", 5, start.travel)
        self.spin_travel.setToolTip("How long an outlet valve takes from end to end.\n"
                                    "No document gives it: put in what you know from the plant.")
        self.spin_load.setToolTip("Gross, as the DCS counts it: full load, 660 MW net, is 716 MW gross.")
        return kit.line(kit.label("Running now", "2"), *self.chk.values(), None,
                        *(kit.line(kit.label(text, "2"), spin) for text, spin in (
                            ("Load (gross)", self.spin_load), ("Pump speed", self.spin_speed),
                            ("Outlet valve travel", self.spin_travel))), gap=16)

    def _build_mills(self) -> QHBoxLayout:
        self.chk_mills = QCheckBox("Mills and Hold")
        self.chk_mills.toggled.connect(self._on_mills)
        self.chk_mill = {letter: QCheckBox(letter) for letter in mills.LETTERS}
        self.chk_hold, self.chk_pes = QCheckBox("Hold ON"), QCheckBox("PES in progress")
        self.chk_hold.setToolTip("10CJA10EE071: the load is held while a mill starts or stops.")
        self.chk_pes.setToolTip("The pulveriser executive starts and stops mills by the load.")
        self.chk_hold.setChecked(True)
        self.chk_pes.setChecked(True)
        for box in (*self.chk_mill.values(), self.chk_hold, self.chk_pes):
            box.toggled.connect(lambda _on: self._on_state())
        self._mills = QWidget()
        self._mills.setLayout(kit.line(kit.label("In service", "2"), kit.line(*self.chk_mill.values(), gap=10),
                                       self.chk_hold, self.chk_pes, gap=16))
        self._mills.hide()
        return kit.line(self.chk_mills, self._mills, None, gap=16)

    @staticmethod
    def _spin(name: str, by: int, value: float) -> QSpinBox:
        low, high, unit = STATE_RANGE[name]
        spin = QSpinBox()
        spin.setRange(low, high)
        spin.setSingleStep(by)
        spin.setSuffix(f" {unit}")
        spin.setValue(int(value))
        return spin

    def _build_steps(self) -> QScrollArea:
        holder = QWidget(objectName="inner")
        self._steps = QVBoxLayout(holder)
        self._steps.setContentsMargins(0, 0, 0, 0)
        self._steps.setSpacing(4)
        self._steps.addStretch(1)
        self._scroll = QScrollArea(widgetResizable=True)
        self._scroll.setWidget(holder)
        return self._scroll

    def _build_step_bar(self) -> QHBoxLayout:
        self.btn_add = kit.button("Add step", "plus", self.add_step, kind="quiet")
        self.btn_check = kit.button("Check", "list-checks", self.check, kind="primary")
        self.btn_check.setDefault(True)
        return kit.line(self.btn_add, None, self.btn_check)

    def _say(self, text: str, ink: str = "3", busy: bool = False) -> None:
        """How far the check is, or what stands in its way."""
        self.lbl_status.setText(text)
        kit.set_ink(self.lbl_status, ink)
        self._pulse.setVisible(busy)

    # ── the proposal ─────────────────────────────────────────────────────────

    def state(self):
        plant = {**{key: box.isChecked() for key, box in self.chk.items()},
                 "load": float(self.spin_load.value()), "speed": float(self.spin_speed.value()),
                 "travel": float(self.spin_travel.value())}
        if not self.chk_mills.isChecked():
            return feed_pumps.State(**plant)
        on = "".join(letter for letter, box in self.chk_mill.items() if box.isChecked())
        return mills.State(**plant, mills=on, hold=self.chk_hold.isChecked(), pes=self.chk_pes.isChecked())

    def _load(self, case: Case) -> None:
        """Puts a case into the fields."""
        for key, box in self.chk.items():
            box.setChecked(getattr(case.state, key))
        for spin, value in ((self.spin_load, case.state.load), (self.spin_speed, case.state.speed),
                            (self.spin_travel, case.state.travel)):
            spin.setValue(int(value))
        if isinstance(case.state, mills.State):
            self.chk_mills.setChecked(True)
            self._tick(case.state.mills)
            self.chk_hold.setChecked(case.state.hold)
            self.chk_pes.setChecked(case.state.pes)
        for pick in case.picks:
            self.add_step(pick.key).load(pick)

    def _tick(self, on: str) -> None:
        for letter, box in self.chk_mill.items():
            box.setChecked(letter in on)

    def _on_mills(self, on: bool) -> None:
        """The mills the load takes are ticked until the user says otherwise."""
        if on and not any(box.isChecked() for box in self.chk_mill.values()):
            self._tick(mills.usual(float(self.spin_load.value())))
        self._mills.setVisible(on)
        self._on_state()
        self._sync_mills()

    def _sync_mills(self) -> None:
        """The mills stay for as long as a step needs them."""
        needed = any(row.needs_mills() for row in self._rows)
        self.chk_mills.setEnabled(not needed)
        self.chk_mills.setToolTip("A step below needs the mills: change or remove it first." if needed else
                                  "For a mill, the Hold button or a load change")

    def _on_state(self) -> None:
        for row in self._rows:
            row.set_state(self.state())

    def add_step(self, key: str = "a.close", at: float = None) -> StepRow:
        """A new row, a minute after the last one unless `at` says when."""
        after = max((r.spin_at.value() for r in self._rows), default=-60) + 60
        row = StepRow(self._folder, self.state(), key, after if at is None else at)
        row.removed.connect(self._remove_step)
        row.changed.connect(self._sync_mills)
        self._rows.append(row)
        self._steps.insertWidget(len(self._rows) - 1, row)
        self._fit_steps()
        return row

    def _remove_step(self, row: StepRow) -> None:
        self._rows.remove(row)
        self._steps.removeWidget(row)
        row.hide()
        row.deleteLater()
        self._fit_steps()

    def _fit_steps(self) -> None:
        """Room for four steps; more are scrolled."""
        self._sync_mills()
        self._scroll.setFixedHeight(_ROW_H * max(1, min(len(self._rows), 4)) + 4)
        self.btn_add.setEnabled(len(self._rows) < proposal_case.MAX_STEPS)
        self.btn_check.setEnabled(bool(self._rows))

    # ── the check ────────────────────────────────────────────────────────────

    def check(self) -> None:
        state = self.state()
        picks = tuple(sorted((row.pick() for row in self._rows), key=lambda p: p.at))
        problem = proposal_case.problem(state, picks)
        if problem:
            self._say(problem, "amber")
            return
        self._seq += 1
        self._start = (f"Before the first step: {proposal_case.start_text(state)}. "
                       f"DCS databases: {self._folder}")
        self.btn_check.setEnabled(False)
        self._say("Checking…", busy=True)
        job = _CheckJob(self._seq, self._folder, Case(state, picks))
        job.said.connect(self._on_said)
        job.done.connect(self._on_done)
        trend_chart.start(job)

    def _on_said(self, seq: int, text: str) -> None:
        if seq == self._seq:
            self._say(f"Reading the DCS databases, the first time only: {text}", busy=True)

    def _on_done(self, seq: int, result, losses: list, where: dict, error: str) -> None:
        if seq != self._seq:
            return
        if error:
            self.btn_check.setEnabled(bool(self._rows))
            self._say(error, "red")
            self.view.setHtml(muted(_EMPTY))
            return
        self._where = where
        sheets = {signal: sheet for signal, (_ref, sheet) in where.items()}
        read_to = self.view.verticalScrollBar().value() if losses is not None else 0
        self.view.setHtml(proposal_html.page(result, losses, sheets, self._start))
        self.view.verticalScrollBar().setValue(read_to)
        if losses is None:
            self._say("Trying what follows when one still running is lost after it…", busy=True)
            return
        self.btn_check.setEnabled(bool(self._rows))
        self._say("Click a sheet to see the logic behind the line.")

    # ── the logic behind a line ──────────────────────────────────────────────

    def _on_link(self, url) -> None:
        """A line's sheet: the sheet of the DCS design that makes its signal, marked, in a
        window of its own where a row at an edge leads to the next sheet."""
        signal = url.toString().removeprefix(proposal_html.SCHEME)
        ref = self._where.get(int(signal), ("",))[0] if signal.isdigit() else ""
        if not ref:
            return
        if self._sheet_window is None:
            # A child of this window, which is modal: another would get no clicks.
            self._sheet_window = LogicSheetWindow(self, cards=False)
            self._sheet_window.settled.connect(self._sheet_shown)
        if not self._sheet_window.isVisible():
            self._say(_READING_SHEET, busy=True)
        self._sheet_window.show_signal(self._folder, ref, bring_up=True)

    def _sheet_shown(self) -> None:
        if self.lbl_status.text() == _READING_SHEET:
            self._say("")
