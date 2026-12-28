"""ui/claude_assistant/proposal_steps.py -- the steps of an operating proposal.

One row per step: when, on what, which step, how much and for how long. What can be
chosen are the ACTIONS of the system the plant is run with (core/feed_pumps.py, or
core/mills.py with the mills); a step that makes no sense with the pumps ticked as
running is greyed in the list. Whether the steps fit together is for
proposal_case.problem, which sees them all.
"""
from __future__ import annotations

import threading
from dataclasses import replace

from PySide6.QtCore import Qt, QThread, QTimer, Signal
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QDialog, QDialogButtonBox,
                               QDoubleSpinBox, QHBoxLayout, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QPushButton, QSpinBox, QVBoxLayout, QWidget)

from core import feed_pumps
from core.proposal_case import BY_KEY, LONGEST, NAMES, RANGE, Pick, system
from ui.claude_assistant import trend_chart

_STEP = {"MPag": 0.01, "mm": 50.0, "°C": 5.0}
_INDEX = threading.Lock()               # two searches at once would both build a missing index


class _FindJob(QThread):
    """Signals whose name holds a text, from the DCS index."""
    done = Signal(int, list, str)           # sequence number, matches, error

    def __init__(self, seq: int, folder: str, text: str):
        super().__init__()
        self._args = seq, folder, text

    def run(self):
        seq, folder, text = self._args
        try:
            import logic_query
            with _INDEX:
                matches = logic_query.cmd_find(folder, text, 80)["matches"]
            self.done.emit(seq, matches, "")
        except Exception as exc:                        # noqa: BLE001 -- told in the window
            self.done.emit(seq, [], str(exc) or type(exc).__name__)


class SignalPicker(QDialog):
    """Finds a DCS signal by its name."""

    def __init__(self, parent, folder: str):
        super().__init__(parent)
        self.setWindowTitle("Choose a DCS signal")
        self._folder, self._seq = folder, 0
        lay = QVBoxLayout(self)
        self.inp = QLineEdit()
        self.inp.setPlaceholderText("Part of its name, e.g. BFPT A TRIP")
        self.lst = QListWidget()
        self.lst.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.lbl = QLabel("Names are those of the DCS drawings.")
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                        | QDialogButtonBox.StandardButton.Cancel)
        for w in (self.inp, self.lst, self.lbl, self.buttons):
            lay.addWidget(w)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        self.lst.itemDoubleClicked.connect(lambda _item: self.accept())
        self.lst.currentItemChanged.connect(lambda *_: self._sync())
        self._rest = QTimer(self)           # looked up once typing rests
        self._rest.setSingleShot(True)
        self._rest.setInterval(300)
        self._rest.timeout.connect(self._find)
        self.inp.textChanged.connect(lambda _text: self._rest.start())
        self._sync()
        self.resize(560, 380)

    def _sync(self) -> None:
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(
            self.lst.currentItem() is not None)

    def _find(self) -> None:
        text = self.inp.text().strip()
        self._seq += 1
        if len(text) < 2:
            self.lst.clear()
            return
        self.lbl.setText("Looking…")
        job = _FindJob(self._seq, self._folder, text)
        job.done.connect(self._on_found)
        trend_chart.start(job)

    def _on_found(self, seq: int, matches: list, error: str) -> None:
        if seq != self._seq:
            return                          # the text has changed since
        self.lst.clear()
        for hit in matches:
            item = QListWidgetItem(f"{hit['name']}    {hit['cpu']} {hit['sheet']}")
            item.setData(Qt.ItemDataRole.UserRole, (hit["ref"], hit["name"]))
            self.lst.addItem(item)
        self.lbl.setText(error or (f"{len(matches)} found" if matches else "No signal has this in its name"))
        self._sync()

    def value(self) -> tuple:
        """(ref, name) of the signal chosen."""
        item = self.lst.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else ("", "")


class StepRow(QWidget):
    """One step of the proposal."""
    removed = Signal(object)
    changed = Signal()                      # another action was chosen

    def __init__(self, folder: str, state, key: str = "a.close", at: float = 0.0):
        super().__init__()
        self._folder, self._state, self._ref = folder, state, ""
        self.spin_at = QSpinBox()
        self.spin_at.setRange(0, LONGEST)
        self.spin_at.setSuffix(" s")
        self.spin_at.setValue(int(at))
        self.cmb_group, self.cmb_action = QComboBox(), QComboBox()
        self.cmb_group.addItems(self._groups())
        self.cmb_group.setMinimumWidth(90)
        self.cmb_action.setMinimumWidth(290)
        self.spin_value = QDoubleSpinBox()
        self.lbl_for = QLabel("for")
        self.spin_lasts = QSpinBox()
        self.spin_lasts.setRange(0, LONGEST)
        self.spin_lasts.setSuffix(" s")
        self.spin_lasts.setSpecialValueText("the rest")
        self.spin_lasts.setToolTip("How long it lasts before it is put back.\n0: for the rest of the check")
        self.btn_signal = QPushButton("Choose signal…")
        self.btn_signal.setAutoDefault(False)
        self.btn_signal.clicked.connect(lambda: self._choose())
        self._place()
        self.cmb_group.currentIndexChanged.connect(lambda _i: self._fill())
        self.cmb_action.currentIndexChanged.connect(lambda _i: self._sync())
        self._choose_action(key)

    def _place(self) -> None:
        btn_remove = QPushButton("✕")
        btn_remove.setObjectName("removeStep")
        btn_remove.setToolTip("Remove this step")
        btn_remove.setAutoDefault(False)
        btn_remove.setFixedWidth(28)
        btn_remove.clicked.connect(lambda: self.removed.emit(self))
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        lay.addWidget(QLabel("At"))
        for w in (self.spin_at, self.cmb_group, self.cmb_action, self.spin_value, self.btn_signal,
                  self.lbl_for, self.spin_lasts):
            lay.addWidget(w)
        lay.addStretch(1)
        lay.addWidget(btn_remove)

    # ── the choice ───────────────────────────────────────────────────────────

    def action(self):
        return BY_KEY.get(self.cmb_action.currentData())

    def needs_mills(self) -> bool:
        """Whether the pumps alone do not have this step."""
        return self.cmb_action.currentData() not in feed_pumps.BY_KEY

    def _groups(self) -> list:
        return list(dict.fromkeys(a.group for a in system(self._state).ACTIONS))

    def _choose_action(self, key: str) -> None:
        self.cmb_group.setCurrentText(BY_KEY[key].group)
        self._fill(key)

    def _fill(self, key: str = "") -> None:
        """The actions on the pump or mill chosen, those it cannot do now greyed."""
        self.cmb_action.blockSignals(True)
        self.cmb_action.clear()
        for action in system(self._state).ACTIONS:
            if action.group == self.cmb_group.currentText():
                self.cmb_action.addItem(action.text, action.key)
        self._grey()
        fitting = [i for i in range(self.cmb_action.count()) if self._fits(i)]
        self.cmb_action.setCurrentIndex(self.cmb_action.findData(key) if key else
                                        fitting[0] if fitting else 0)
        self.cmb_action.blockSignals(False)
        self._sync()

    def _fits(self, index: int) -> bool:
        return system(self._state).fits(BY_KEY[self.cmb_action.itemData(index)], self._state)

    def _grey(self) -> None:
        """The M-BFP and the mills are left alone: a step before this one, or the DCS
        itself, may start or stop them."""
        moves = self.cmb_group.currentText().startswith((NAMES["m"], "Mill"))
        for i in range(self.cmb_action.count()):
            self.cmb_action.model().item(i).setEnabled(moves or self._fits(i))

    def set_state(self, state) -> None:
        """Another plant before the first step. With the mills come other steps: the load,
        which the pumps alone take as given, is then a target. The window takes the mills
        away only when no step needs them."""
        pick, other = self.pick(), system(state) is not system(self._state)
        self._state = state
        if not other:
            self._grey()
            return
        self.cmb_group.blockSignals(True)
        self.cmb_group.clear()
        self.cmb_group.addItems(self._groups())
        self.cmb_group.blockSignals(False)
        self.load(replace(pick, key="u.target") if pick.key not in system(state).BY_KEY else pick)

    def _sync(self) -> None:
        """Shows the fields the action takes."""
        action = self.action()
        if action is None:
            return
        self.spin_value.setVisible(bool(action.unit))
        if action.unit:
            low, high, decimals = RANGE[action.unit]
            self.spin_value.setDecimals(decimals)
            self.spin_value.setRange(low, high)
            self.spin_value.setSingleStep(_STEP.get(action.unit, 10.0))
            self.spin_value.setSuffix(f" {action.unit}")
            self.spin_value.setValue(action.default)
        self.btn_signal.setVisible(action.signal)
        self.lbl_for.setVisible(action.lasting)
        self.spin_lasts.setVisible(action.lasting)
        self.changed.emit()

    def _choose(self) -> None:
        dlg = SignalPicker(self, self._folder)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.set_signal(*dlg.value())
        dlg.deleteLater()

    def set_signal(self, ref: str, name: str) -> None:
        self._ref = ref
        self.btn_signal.setText(name or ref or "Choose signal…")
        self.btn_signal.setToolTip(ref)

    # ── the step ─────────────────────────────────────────────────────────────

    def load(self, pick: Pick) -> None:
        """Shows a step written elsewhere."""
        self._choose_action(pick.key)
        self.spin_at.setValue(int(pick.at))
        self.spin_value.setValue(pick.value)
        self.spin_lasts.setValue(int(pick.lasts))
        if pick.ref != self._ref:
            self.set_signal(pick.ref, "")

    def pick(self) -> Pick:
        action = self.action()
        return Pick(action.key, float(self.spin_at.value()),
                    self.spin_value.value() if action.unit else 0.0,
                    float(self.spin_lasts.value()) if action.lasting else 0.0,
                    self._ref if action.signal else "")
