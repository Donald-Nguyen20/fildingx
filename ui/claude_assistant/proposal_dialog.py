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

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (QCheckBox, QDialog, QHBoxLayout, QLabel, QPushButton, QScrollArea,
                               QSpinBox, QTextBrowser, QVBoxLayout, QWidget)

from core import feed_pumps, mills, proposal_case
from core.proposal_case import NAMES, STATE_RANGE, Case, CaseError
from ui.claude_assistant import logic_diagram, proposal_html, trend_chart
from ui.claude_assistant.proposal_steps import StepRow

_ROW_H = 34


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


class _LogicJob(QThread):
    """The logic behind a signal, as the outline logic_diagram draws."""
    done = Signal(int, str, str)            # sequence number, outline, error

    def __init__(self, seq: int, folder: str, ref: str):
        super().__init__()
        self._args = seq, folder, ref

    def run(self):
        seq, folder, ref = self._args
        try:
            import logic_query
            tree = logic_query.cmd_tree(folder, ref).get("tree") or ""
            self.done.emit(seq, tree, "" if tree else "nothing on its sheet produces it")
        except Exception as exc:                        # noqa: BLE001 -- told in the window
            self.done.emit(seq, "", str(exc) or type(exc).__name__)


_STYLE = """
    #proposalDialog, #proposalDialog #steps { background:#ffffff; }
    #proposalDialog QLabel, #proposalDialog QCheckBox { color:#191919; background:transparent; }
    #proposalDialog QScrollArea { background:#ffffff; border:none; }
    #proposalDialog QTextBrowser { background:#ffffff; color:#191919; border:1px solid #d0d0d0;
        border-radius:4px; padding:6px; }
    #proposalDialog QSpinBox, #proposalDialog QDoubleSpinBox, #proposalDialog QComboBox {
        background:#ffffff; color:#191919; border:1px solid #d0d0d0; border-radius:4px;
        padding:3px 6px; min-height:18px; }
    #proposalDialog QComboBox QAbstractItemView { background:#ffffff; color:#191919;
        selection-background-color:#dcebfb; selection-color:#191919; }
    #proposalDialog QPushButton { background:#ffffff; color:#191919; border:1px solid #d0d0d0;
        border-radius:4px; padding:4px 11px; min-height:18px; }
    #proposalDialog QPushButton#removeStep { padding:4px 0; }
    #proposalDialog QPushButton:hover { background:#f2f6fb; }
    #proposalDialog QPushButton:disabled { color:#a0a0a0; }
    #proposalDialog QPushButton:default { background:#257de0; color:#ffffff; border-color:#257de0; }
    #proposalDialog QPushButton:default:disabled { background:#a9cbf0; border-color:#a9cbf0; }"""

_EMPTY = ('<p style="color:#666666">Say what runs now, put in the steps and press Check. The steps are '
          'tried on the DCS logic of Unit 1; the result lists what the logic would do, second by '
          'second, with the sheet each line comes from. Tick “Mills and Hold” for a load change, a '
          'mill or the Hold button.</p>')


class ProposalDialog(QDialog):
    """Steps on the feedwater pumps, the mills and the load -> what the DCS logic does
    with them. Opened with a case, it shows that one and checks it at once."""

    def __init__(self, parent=None, dcs_folder: str = "", case: Case | None = None):
        # On the main window, not on the tab, whose stylesheet reaches every child.
        super().__init__(parent.window() if parent else None)
        self.setWindowTitle("Check Proposal")
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
        self.setObjectName("proposalDialog")
        self.setStyleSheet(_STYLE)
        self._folder, self._where, self._rows = dcs_folder, {}, []
        self._seq = self._logic_seq = 0
        self._start = ""                    # the plant the check running was given, in words
        lay = QVBoxLayout(self)
        lay.setSpacing(8)
        lay.addLayout(self._build_state())
        lay.addLayout(self._build_mills())
        lay.addWidget(self._build_steps())
        lay.addLayout(self._build_step_bar())
        self.view = QTextBrowser()
        self.view.setOpenLinks(False)
        self.view.anchorClicked.connect(self._on_link)
        self.view.setHtml(_EMPTY)
        lay.addWidget(self.view, 1)
        lay.addLayout(self._build_foot())
        self.resize(940, 720)
        if case is None:
            self.add_step()
        else:
            self._load(case)
            self.check()

    # ── the window ───────────────────────────────────────────────────────────

    def _build_state(self) -> QHBoxLayout:
        start = feed_pumps.State()
        row = QHBoxLayout()
        row.setSpacing(10)
        row.addWidget(QLabel("Running now:"))
        self.chk = {}
        for key, name in NAMES.items():
            self.chk[key] = QCheckBox(name)
            self.chk[key].setChecked(getattr(start, key))
            self.chk[key].toggled.connect(lambda _on: self._on_state())
            row.addWidget(self.chk[key])
        self.spin_load = self._spin("load", 10, start.load)
        self.spin_speed = self._spin("speed", 50, start.speed)
        self.spin_travel = self._spin("travel", 5, start.travel)
        self.spin_travel.setToolTip("How long an outlet valve takes from end to end.\n"
                                    "No document gives it: put in what you know from the plant.")
        self.spin_load.setToolTip("Gross, as the DCS counts it: full load, 660 MW net, is 716 MW gross.")
        for text, spin in (("Load (gross)", self.spin_load), ("Pump speed", self.spin_speed),
                           ("Outlet valve travel", self.spin_travel)):
            row.addSpacing(8)
            row.addWidget(QLabel(text))
            row.addWidget(spin)
        row.addStretch(1)
        return row

    def _build_mills(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(10)
        self.chk_mills = QCheckBox("Mills and Hold")
        self.chk_mills.toggled.connect(self._on_mills)
        row.addWidget(self.chk_mills)
        self._mills = QWidget()
        inner = QHBoxLayout(self._mills)
        inner.setContentsMargins(8, 0, 0, 0)
        inner.setSpacing(10)
        inner.addWidget(QLabel("In service:"))
        self.chk_mill = {letter: QCheckBox(letter) for letter in mills.LETTERS}
        self.chk_hold, self.chk_pes = QCheckBox("Hold ON"), QCheckBox("PES in progress")
        self.chk_hold.setToolTip("10CJA10EE071: the load is held while a mill starts or stops.")
        self.chk_pes.setToolTip("The pulveriser executive starts and stops mills by the load.")
        self.chk_hold.setChecked(True)
        self.chk_pes.setChecked(True)
        for box in (*self.chk_mill.values(), self.chk_hold, self.chk_pes):
            box.toggled.connect(lambda _on: self._on_state())
            if box is self.chk_hold:
                inner.addSpacing(8)
            inner.addWidget(box)
        self._mills.hide()
        row.addWidget(self._mills)
        row.addStretch(1)
        return row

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
        holder = QWidget()
        holder.setObjectName("steps")
        self._steps = QVBoxLayout(holder)
        self._steps.setContentsMargins(0, 0, 0, 0)
        self._steps.setSpacing(4)
        self._steps.addStretch(1)
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setWidget(holder)
        return self._scroll

    def _build_step_bar(self) -> QHBoxLayout:
        row = QHBoxLayout()
        self.btn_add, self.btn_check = QPushButton("Add step"), QPushButton("Check")
        self.btn_add.setAutoDefault(False)
        self.btn_add.clicked.connect(lambda: self.add_step())
        self.btn_check.setDefault(True)
        self.btn_check.clicked.connect(lambda: self.check())
        row.addWidget(self.btn_add)
        row.addStretch(1)
        row.addWidget(self.btn_check)
        return row

    def _build_foot(self) -> QHBoxLayout:
        row = QHBoxLayout()
        self.lbl_status = QLabel("")
        self.lbl_status.setWordWrap(True)
        self.lbl_status.setStyleSheet("color:#666666; font-size:11px")
        btn_close = QPushButton("Close")
        btn_close.setAutoDefault(False)
        btn_close.clicked.connect(lambda: self.reject())
        row.addWidget(self.lbl_status, 1)
        row.addWidget(btn_close)
        return row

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
            self.lbl_status.setText(problem)
            return
        self._seq += 1
        self._start = (f"Before the first step: {proposal_case.start_text(state)}. "
                       f"DCS databases: {self._folder}")
        self.btn_check.setEnabled(False)
        self.lbl_status.setText("Checking…")
        job = _CheckJob(self._seq, self._folder, Case(state, picks))
        job.said.connect(self._on_said)
        job.done.connect(self._on_done)
        trend_chart.start(job)

    def _on_said(self, seq: int, text: str) -> None:
        if seq == self._seq:
            self.lbl_status.setText(f"Reading the DCS databases, the first time only: {text}")

    def _on_done(self, seq: int, result, losses: list, where: dict, error: str) -> None:
        if seq != self._seq:
            return
        if error:
            self.btn_check.setEnabled(bool(self._rows))
            self.lbl_status.setText(error)
            self.view.setHtml(_EMPTY)
            return
        self._where = where
        sheets = {signal: sheet for signal, (_ref, sheet) in where.items()}
        read_to = self.view.verticalScrollBar().value() if losses is not None else 0
        self.view.setHtml(proposal_html.page(result, losses, sheets, self._start))
        self.view.verticalScrollBar().setValue(read_to)
        if losses is None:
            self.lbl_status.setText("Trying what follows when one still running is lost after it…")
            return
        self.btn_check.setEnabled(bool(self._rows))
        self.lbl_status.setText("Click a sheet to see the logic behind the line.")

    # ── the logic behind a line ──────────────────────────────────────────────

    def _on_link(self, url) -> None:
        signal = url.toString().removeprefix(proposal_html.SCHEME)
        ref = self._where.get(int(signal), ("",))[0] if signal.isdigit() else ""
        if not ref:
            return
        self._logic_seq += 1
        self.lbl_status.setText("Reading the logic…")
        job = _LogicJob(self._logic_seq, self._folder, ref)
        job.done.connect(self._on_logic)
        trend_chart.start(job)

    def _on_logic(self, seq: int, tree: str, error: str) -> None:
        if seq != self._logic_seq:
            return
        diagrams = logic_diagram.parse(tree) if tree else []
        if not diagrams:
            self.lbl_status.setText("No logic to draw: " + (error or "the outline could not be read"))
            return
        self.lbl_status.setText("")
        logic_diagram.show_viewer(self, diagrams[0], tree)
