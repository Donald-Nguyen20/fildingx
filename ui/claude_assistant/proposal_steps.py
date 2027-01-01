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

from PySide6.QtCore import QThread, QTimer, Signal
from PySide6.QtWidgets import QComboBox, QDoubleSpinBox, QLineEdit, QListWidget, QListWidgetItem, QSpinBox, QWidget

from core import doc_category, feed_pumps
from core.proposal_case import BY_KEY, LONGEST, NAMES, RANGE, Pick, system
from ui import kit, rows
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


class _Found(QListWidgetItem):
    """A signal, as a row of the list."""

    def __init__(self, hit: dict):
        super().__init__(hit["name"])
        kind = doc_category.BY_KEY["dcs"]
        self.row = rows.Row(hit["name"], f"{hit['cpu']} {hit['sheet']}", kind.picture, kind.tint)
        self.value = hit["ref"], hit["name"]


class SignalPicker(kit.Window):
    """Finds a DCS signal by its name."""

    def __init__(self, parent, folder: str):
        super().__init__("Choose a DCS signal", parent)
        self._folder, self._seq = folder, 0
        self.inp = QLineEdit(placeholderText="Part of its name, e.g. BFPT A TRIP")
        self.lst = QListWidget()
        rows.dress(self.lst, one_line=True)
        self.lbl = kit.label("Names are those of the DCS drawings.", "3")
        self.btn_ok = kit.button("Choose", slot=self.accept, kind="primary")
        self.btn_ok.setDefault(True)
        sheet = kit.Card(margins=(0, 6, 0, 6))
        sheet.col.addWidget(self.lst)
        self.col.addWidget(self.inp)
        self.col.addWidget(sheet, 1)
        self.col.addLayout(kit.line((self.lbl, 1), kit.button("Cancel", slot=self.reject), self.btn_ok))
        self.lst.itemDoubleClicked.connect(lambda _item: self.accept())
        self.lst.currentItemChanged.connect(lambda *_: self._sync())
        self._rest = QTimer(self, singleShot=True, interval=300, timeout=self._find)     # once typing rests
        self.inp.textChanged.connect(lambda _text: self._rest.start())
        self._sync()
        self.resize(620, 460)

    def _sync(self) -> None:
        self.btn_ok.setEnabled(self.lst.currentItem() is not None)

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
            self.lst.addItem(_Found(hit))
        self.lbl.setText(error or (f"{len(matches)} found" if matches else "No signal has this in its name"))
        self._sync()

    def value(self) -> tuple:
        """(ref, name) of the signal chosen."""
        item = self.lst.currentItem()
        return item.value if item else ("", "")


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
        self.lbl_for = kit.label("for", "2")
        self.spin_lasts = QSpinBox()
        self.spin_lasts.setRange(0, LONGEST)
        self.spin_lasts.setSuffix(" s")
        self.spin_lasts.setSpecialValueText("the rest")
        self.spin_lasts.setToolTip("How long it lasts before it is put back.\n0: for the rest of the check")
        self.btn_signal = kit.button("Choose signal…", "search", self._choose)
        self._place()
        self.cmb_group.currentIndexChanged.connect(lambda _i: self._fill())
        self.cmb_action.currentIndexChanged.connect(lambda _i: self._sync())
        self._choose_action(key)

    def _place(self) -> None:
        self.setLayout(kit.line(
            kit.label("At", "2"), self.spin_at, self.cmb_group, self.cmb_action, self.spin_value, self.btn_signal,
            self.lbl_for, self.spin_lasts, None,
            kit.button("", "x", lambda: self.removed.emit(self), "Remove this step", "quiet"), gap=6))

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
        if dlg.exec():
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
