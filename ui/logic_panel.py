"""ui/logic_panel.py — the DCS logic in DB Search's Properties panel, out of the logic table.

Of a motor, a valve or a breaker: what stops it, keeps it from starting and starts it by
itself. Of a signal: what makes it 1, and what it brings about. Under either "What if…":
some things supposed together, what follows from them for certain, and what follows once
the devices have done as they were told.

A name is a link: the panel goes on to that signal and the preview draws its logic; the
sheet beside it draws the logic and leaves the panel where it is. The answers are the
table's (core/logic_table.py, worded in core/logic_words.py), worked out off the UI
thread, one at a time. A folder whose table is not made yet gives no View, and the panel
shows what it did before there were any (core/tag_dcs.py).
"""
from __future__ import annotations

import html
import re
import threading
from typing import NamedTuple

from PySide6.QtCore import QEvent, QObject, QPoint, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QCursor, QGuiApplication
from PySide6.QtWidgets import (QFrame, QHeaderView, QInputDialog, QLineEdit, QTreeWidget,
                               QTreeWidgetItem, QVBoxLayout)

from core import logic_table
from core.logic_devices import STATES
from core.logic_lookup import Device, Table
from core.logic_words import ALL_TOGETHER, ANY_ONE, DOES, Card, Words, figure, places

_SHOWN = 6                           # lines of a list before "12 more"
_SHEETS = 4                          # sheets told after a line
_DONE = {"stopped": ("has stopped", "have stopped"), "running": ("is running", "are running"),
         "opened": ("is open", "are open"), "closed": ("is closed", "are closed")}
_MUTED = "#8A94A3"
_CHIP = "background-color:#E2E8F0; color:#0F172A"
_IN_CHIP = "color:#0F172A; text-decoration:none"
_BADGE = {1: "background-color:#15803D; color:#FFFFFF", 0: "background-color:#CBD5E1; color:#334155"}
_AT = re.compile(r"\s*(?:->|→|>)\s*")

_LIMITS = 12                         # limits told where a figure is asked for

_asking = threading.Lock()           # one question at a time: a table keeps what it has read
_opened: dict = {}                   # {file: Words} of the table opened last


def _words(folder: str):
    """The logic table of a DCS folder in words, None while there is none."""
    path = logic_table.ready(folder) if folder else ""
    if path and path not in _opened:
        _opened.clear()
        _opened[path] = Words(Table(path))
    return _opened.get(path)


def tag_view(folder: str, tag: str):
    """The View of a KKS tag: its motor, valve or breaker, else the signals that carry it.
    None when the folder has no table or the table nothing with that tag."""
    with _asking:
        words = _words(folder)
        if words is None:
            return None
        devices = words.table.devices(tag)
        if devices:
            return View(words, [words.device_card(d) for d in devices], devices=devices, offers=[
                Fact(d.name or d.kks, d, way) for d in devices for way in STATES[d.kind]
                if words.table.contacts(d, way)])
        card = words.tag_card(tag)
        signals = [s for s in dict.fromkeys(s for *_name, s in words.table.tagged(tag)) if s not in words.table.fixed]
        return View(words, [card], offers=[_fact(words, s) for s in signals][:2]) if card.groups else None


def found(folder: str, text: str, most: int):
    """[{"name", "cpu", "sheet", "ref"}] of the signals whose name holds the words typed, the
    nearest name first; None when the folder has no table."""
    with _asking:
        words = _words(folder)
        if words is None:
            return None
        out = []
        for name, number, _signal in words.table.search(text, most):
            at = words.table.signal(number)
            cpu, _, sheet = at.sheet.rpartition(" ")
            out.append({"name": name, "cpu": cpu, "sheet": sheet, "ref": at.ref})
        return out


def _signal_view(words: Words, signal: int):
    found = words.table.signal(signal)
    offer = _fact(words, signal)
    return View(words, [words.card(signal)], signal, facts=[offer] if found.logic else [],
                offers=[] if found.logic else [offer])


class Fact(NamedTuple):
    """One thing supposed: a signal at a value, or what a device has done."""
    name: str
    thing: object                    # the signal's number, or the Device
    value: object                    # 1, 0, a figure, "stopped"; None for a figure still to be asked
    before: object = None            # the figure it comes from


def _fact(words: Words, signal: int) -> Fact:
    return Fact(words.name(signal), signal, 1 if words.table.signal(signal).logic else None)


class View:
    """What the panel shows of one tag or one signal, and what is supposed under it."""

    def __init__(self, words: Words, cards: list, signal: int = -1, devices=(), facts=(), offers=()):
        self.words, self.cards, self.signal, self.devices = words, cards, signal, devices
        self.facts, self.offers = list(facts), list(offers)
        self.then: list = []         # [(heading, rows)] that follow from the facts
        self.assumes = False         # whether a device had to do as told for some of them
        self.read_by: list = []      # the transmitters taken to read the figures told
        self.asked = 0               # counts the changes of the facts
        self.whole: set = set()      # the lists shown to their end

    @property
    def title(self) -> str:
        return self.cards[0].title

    # ── what follows ──
    def work_out(self) -> tuple:
        """([(heading, rows)], whether devices had to obey, [the transmitters that read a figure
        told]) for the facts as they are now."""
        table, come, before = self.words.table, {}, {}
        for fact in self.facts:
            if isinstance(fact.thing, Device):
                come.update(table.contacts(fact.thing, fact.value))
            elif isinstance(fact.value, int):        # a contact says it of its device
                come.update(table.says(fact.thing, fact.value)[1])
        if not come and not self.facts:
            return [], False, []
        signals = [fact for fact in self.facts if not isinstance(fact.thing, Device)]
        come.update((fact.thing, fact.value) for fact in signals)
        before.update((fact.thing, fact.before) for fact in signals if fact.before is not None)
        come, before = self.words.as_told(come, before)
        # The card of a signal says already what the signal alone brings about.
        said = [*come] == [self.signal]
        out, told = [], set()
        stages = table.course(come, {}, before)
        for stage in stages:
            rows = self.words.follows(stage.effects, come)
            told.update((row.bits[0].text, row.value) for row in rows)
            if stage.devices:
                out.append((_once(stage.devices), rows))
            elif not said or not rows:
                out.append(("Then", rows))
        assumes = any(stage.devices for stage in stages)
        if not said:
            partly = self.words.partly(come, come, before)
            partly = tuple(row for row in partly if (row.bits[0].text, row.value) not in told)
            if partly:
                out.append(("Only together with something else", partly))
        return out, assumes, list(filter(None, (
            self.words.read_by(fact.thing, come) for fact in signals if not table.signal(fact.thing).logic)))

    # ── as HTML ──
    def html(self) -> str:
        out = []
        for i, card in enumerate(self.cards):
            size = "h3" if self.signal >= 0 else "p"
            where = card.sheet
            if self.signal >= 0:
                out.append(f"<h3 style='margin-bottom:0'>{_esc(card.title)}</h3>")
            elif self.devices:
                where = " · ".join(filter(None, (card.title, card.sheet)))
            out.append(f"<p style='margin-top:2px'>{_muted(where)}</p>")
            for k, group in enumerate(card.groups):
                out.append(self._group(f"{i}.{k}", group, card))
        return "".join(out) + self._what_if()

    def _group(self, key: str, group, card: Card) -> str:
        how = group.how.replace(ANY_ONE, "any one line").replace(ALL_TOGETHER, "all lines together")
        link = (f"<a href='logic:draw:{group.signal}' title='Draw the logic in the preview'>logic</a>"
                if self.devices and group.signal >= 0 else "")
        return (f"<table width='100%' cellspacing='0' cellpadding='0' style='margin-top:8px'><tr><td><b>{_esc(group.title)}</b> "
                f"{_muted(how if len(group.rows) > 1 else '')}</td><td align='right'>{link}</td></tr></table>"
                + self._rows(key, group.rows, card.sheet))

    def _rows(self, key: str, rows: tuple, home: str) -> str:
        whole = key in self.whole or len(rows) <= _SHOWN + 1
        lines = [f"<tr><td width='18' valign='top' style='white-space:nowrap'>{_mark(row.value)}</td>"
                 f"<td>{self._row(row, home)}</td></tr>"
                 for row in (rows if whole else rows[:_SHOWN])]
        if not whole:
            lines.append(f"<tr><td></td><td><a href='logic:whole:{key}'>{len(rows) - _SHOWN} more</a></td></tr>")
        return "<table width='100%' cellspacing='0' cellpadding='2'>" + "".join(lines) + "</table>"

    def _row(self, row, home: str) -> str:
        table, said, at = self.words.table, [], {}
        for bit in row.bits:
            if bit.signal >= 0:
                sheet = table.signal(bit.signal).sheet
                at.setdefault(sheet, bit.signal)
                said.append(f"<a href='logic:sig:{bit.signal}' title='{_esc(sheet)}' "
                            f"style='text-decoration:none'>{_esc(bit.text)}</a>")
            elif bit.note:                      # "CONDR HTWL LVL A ≤ -480 mm", "CEP A F-STP: stops CEP A"
                said.append((":" if bit.note == DOES else "") + _esc(bit.text))
            else:
                said.append(re.sub(r"\b(AND|OR|NOT)\b", r"<b>\1</b>", _esc(bit.text)))
        controller = home.rpartition(" ")[0] + " "
        sheets = [f"<a href='logic:draw:{at[sheet]}' title='Draw it in the preview' style='color:{_MUTED}; "
                  f"text-decoration:none'>{_esc(text)}</a>" if sheet in at else _muted(text)
                  for sheet, text in zip(row.sheets[:_SHEETS], _short(row.sheets[:_SHEETS], controller))]
        return "".join(said) + " &nbsp;" + _muted(", ").join(sheets) + (_muted(", …") if len(row.sheets) > _SHEETS else "")

    def _what_if(self) -> str:
        chips = []
        for i, fact in enumerate(self.facts):
            name = _esc(fact.name)
            name = name.replace(" ", "&nbsp;") if len(fact.name) < 34 else name
            chips.append(f"<span style='{_CHIP}'>&nbsp;{name}&nbsp;<a href='logic:flip:{i}' title='Click to change it' "
                         f"style='{_IN_CHIP}'><b>{_esc(_value(fact))}</b></a>&nbsp;&nbsp;<a href='logic:drop:{i}' "
                         f"title='Take it out' style='{_IN_CHIP}'>✕</a>&nbsp;</span>")
        taken = [fact.thing for fact in self.facts]
        chips += [f"<a href='logic:offer:{i}' style='text-decoration:none'>+&nbsp;{_esc(fact.name)} {_esc(_value(fact))}</a>"
                  for i, fact in enumerate(self.offers) if fact.thing not in taken]
        chips.append("<a href='logic:add' style='text-decoration:none'>+&nbsp;add&nbsp;signal</a>")
        out = ["<p style='margin-top:14px; margin-bottom:4px'><b>What if…</b></p><p style='margin-top:0'>"
               + " &nbsp; ".join(chips) + "</p>"]
        out += [f"<p style='margin-top:2px'>{_muted('Read so by ' + names + '.')}</p>" for names in self.read_by]
        for i, (heading, rows) in enumerate(self.then):
            out.append(f"<p style='margin-top:8px; margin-bottom:0'><b>{_esc(heading)}</b>"
                       + ("" if rows else " " + _muted("nothing for certain that has a name")) + "</p>"
                       + (self._rows(f"then{self.asked}.{i}", rows, self.cards[0].sheet) if rows else ""))
        if self.assumes:
            out.append(f"<p>{_muted('Each device is taken to do as it is told.')}</p>")
        return "".join(out)


def _value(fact: Fact) -> str:
    if isinstance(fact.thing, Device):
        return "open" if fact.value == "opened" else fact.value
    if fact.value is None:
        return "at a figure"
    return ("= " if fact.before is None else f"{figure(fact.before)} → ") + figure(fact.value)


def _once(devices: tuple) -> str:
    """"Once CEP A, CEP B have stopped and CEP A OTL VLV is closed"."""
    ways: dict = {}
    for name, way in devices:
        ways.setdefault(way, []).append(name)
    return "Once " + " and ".join(
        ", ".join(names[:6]) + (f" and {len(names) - 6} more" if len(names) > 6 else "") + " " + _DONE[way][len(names) > 1]
        for way, names in ways.items())


def _short(sheets: tuple, controller: str) -> list:
    """The sheets as `places` writes them, those of the card's own controller by number alone."""
    return places(sheets).removeprefix(controller).split(", ")


def _mark(value) -> str:
    if type(value) is int and value in _BADGE:
        return f"<span style='{_BADGE[value]}'>&nbsp;{value}&nbsp;</span>"
    return _muted("•")


def _esc(text: str) -> str:
    return html.escape(str(text), quote=True)


def _muted(text: str) -> str:
    return f"<span style='color:{_MUTED}'>{_esc(text)}</span>" if text else ""


class _Question(QThread):
    """One question to the table, off the UI thread."""
    done = Signal(object, object, str)          # what it was about, the answer, what went wrong

    def __init__(self, about, ask):
        super().__init__()
        self._about, self._ask = about, ask

    def run(self):
        try:
            with _asking:
                answer = self._ask()
        except Exception as e:                  # noqa: BLE001 -- the panel says it
            self.done.emit(self._about, None, f"{type(e).__name__}: {e}")
        else:
            self.done.emit(self._about, answer, "")


class LogicPanel(QObject):
    """The signals opened one from another, and what a click in the panel does."""
    changed = Signal()                          # the panel is to be drawn again
    draw = Signal(object, str)                  # a signal's logic is to be drawn (logic_lookup.Signal), its name

    def __init__(self, window, start_job):
        super().__init__(window)
        self._window, self._start = window, start_job
        self.trail: list = []                   # [View]; the last is shown, over the tag's own card
        self._seq = 0

    def clear(self) -> None:
        self._seq += 1
        self.trail.clear()

    def show_found(self, folder: str, ref: str) -> None:
        """The card of a signal DB Search has found, by its address."""
        def ask():
            words = _words(folder)
            file, sheet, net = ref.split("|", 2)
            signal = words.table.at(file, sheet, net) if words else None
            return None if signal is None else _signal_view(words, signal)
        self._seq += 1
        self._start(_Question((self._seq, True), ask), self._on_view)

    def _draw(self, words: Words, signal: int) -> None:
        self.draw.emit(words.table.signal(signal), words.name(signal))

    def _show(self, words: Words, signal: int) -> None:
        self._draw(words, signal)
        if self.trail and self.trail[-1].signal == signal:
            return
        self._seq += 1
        self._start(_Question((self._seq, False), lambda: _signal_view(words, signal)), self._on_view)

    def _on_view(self, about: tuple, view, _error: str) -> None:
        seq, alone = about
        if seq != self._seq:
            return                              # another signal, or another search, since
        if alone:
            self.trail.clear()
        if view is not None:
            self.trail.append(view)
            self._work_out(view)
        self.changed.emit()

    def back(self) -> bool:
        """One signal back; False when none is shown."""
        if not self.trail:
            return False
        self._seq += 1
        self.trail.pop()
        if self.trail:
            self._draw(self.trail[-1].words, self.trail[-1].signal)
        self.changed.emit()
        return True

    # ── what if ──
    def _work_out(self, view: View) -> None:
        view.asked += 1
        self._start(_Question((view, view.asked), view.work_out), self._on_worked_out)

    def _on_worked_out(self, about: tuple, answer, error: str) -> None:
        view, asked = about
        if asked == view.asked:
            view.then, view.assumes, view.read_by = answer or ([(error, ())], False, [])
            self.changed.emit()

    def _suppose(self, view: View, fact: Fact, at: int = None) -> None:
        """Take a fact in, in the place of number `at` when given; a figure is asked for."""
        if fact.value is None or isinstance(fact.value, float):
            with _asking:
                limits = view.words.limits(fact.thing)
            text, ok = QInputDialog.getText(
                self._window, "What if…", f"{fact.name} at a figure, as the logic compares it,\n"
                "or a change written: from > to" + (
                    "\n\nIts limits:\n" + "\n".join(limits[:_LIMITS]) + ("\n…" if len(limits) > _LIMITS else "")
                    if limits else ""),
                text="" if fact.value is None else _value(fact).removeprefix("= "))
            try:
                figures = [float(part.replace(",", ".")) for part in _AT.split(text.strip())]
            except ValueError:
                return
            if not ok or len(figures) > 2:
                return
            fact = fact._replace(value=figures[-1], before=figures[0] if len(figures) > 1 else None)
        if at is None:
            view.facts = [f for f in view.facts if f.thing != fact.thing] + [fact]
        else:
            view.facts[at] = fact
        if isinstance(fact.thing, Device):      # it says itself what its contacts are
            contacts = view.words.table.contacts(fact.thing, fact.value)
            view.facts = [f for f in view.facts if f is fact or isinstance(f.thing, Device) or f.thing not in contacts]
        self._work_out(view)
        self.changed.emit()

    def choices(self, view: View, link: str) -> list:
        """[(text, what to do)] for the context menu of a link of the panel."""
        what, _, arg = link.removeprefix("logic:").partition(":")
        if view is None or what != "sig":
            return []
        fact = _fact(view.words, int(arg))
        facts = [fact._replace(value=v) for v in (1, 0)] if fact.value is not None else [fact]
        return [(f"What if it is {_value(f).removeprefix('= ')}", lambda f=f: self._suppose(view, f)) for f in facts]

    # ── a click ──
    def follow(self, view: View, link: str) -> None:
        """Do what a link "logic:…" of the panel says."""
        what, _, arg = link.partition(":")
        if what == "sig":
            self._show(view.words, int(arg))
        elif what == "draw":
            self._draw(view.words, int(arg))
        elif what == "whole":
            view.whole.add(arg)
            self.changed.emit()
        elif what == "offer":
            self._suppose(view, view.offers[int(arg)])
        elif what == "add":
            picker = SignalPicker(view.words, self._window)
            picker.picked.connect(lambda fact: self._suppose(view, fact))
            picker.open_at(QCursor.pos())
        elif what == "drop":
            del view.facts[int(arg)]
            self._work_out(view)
            self.changed.emit()
        elif what == "flip":
            fact = view.facts[int(arg)]
            if isinstance(fact.thing, Device):
                ways = STATES[fact.thing.kind]
                fact = fact._replace(value=ways[fact.value == ways[0]])
            elif fact.value in (0, 1) and not isinstance(fact.value, float):
                fact = fact._replace(value=1 - fact.value)
            self._suppose(view, fact, int(arg))


class SignalPicker(QFrame):
    """What "+ add signal" opens: type part of a name, pick a signal or what a device does."""
    picked = Signal(object)                     # a Fact

    def __init__(self, words: Words, parent):
        super().__init__(parent, Qt.Popup)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setFrameShape(QFrame.StyledPanel)
        self._words, self._facts = words, []    # as listed; an item's data would lose their type
        self._edit = QLineEdit(placeholderText="Part of a signal's or a device's name…")
        self._list = QTreeWidget()
        self._list.setColumnCount(2)
        self._list.setHeaderHidden(True)
        self._list.setRootIsDecorated(False)
        self._list.header().setStretchLastSection(False)
        self._list.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self._list.header().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        box = QVBoxLayout(self)
        box.setContentsMargins(8, 8, 8, 8)
        box.addWidget(self._edit)
        box.addWidget(self._list)
        self._later = QTimer(self, singleShot=True, interval=120)
        self._later.timeout.connect(self._find)
        self._edit.textChanged.connect(lambda _text: self._later.start())
        self._edit.returnPressed.connect(self._take)
        self._edit.installEventFilter(self)
        self._list.itemClicked.connect(lambda _item, _column: self._take())
        self.resize(460, 320)

    def open_at(self, at: QPoint) -> None:
        room = (QGuiApplication.screenAt(at) or QGuiApplication.primaryScreen()).availableGeometry()
        self.move(max(room.left(), min(at.x() - self.width() // 2, room.right() - self.width())),
                  max(room.top(), min(at.y() + 8, room.bottom() - self.height())))
        self.show()
        self._edit.setFocus()

    def eventFilter(self, watched, event):
        if event.type() == QEvent.KeyPress and event.key() in (Qt.Key_Down, Qt.Key_Up):
            step = 1 if event.key() == Qt.Key_Down else -1
            row = self._list.indexOfTopLevelItem(self._list.currentItem()) + step
            self._list.setCurrentItem(self._list.topLevelItem(max(0, min(row, self._list.topLevelItemCount() - 1))))
            return True
        return super().eventFilter(watched, event)

    def _find(self) -> None:
        table, text = self._words.table, self._edit.text()
        facts = [(Fact(d.name or d.kks, d, way), d.kks) for d in table.devices_like(text)
                 for way in STATES[d.kind] if table.contacts(d, way)]
        facts += [(_fact(self._words, s)._replace(name=name), table.signal(s).sheet)
                  for name, _number, s in table.search(text) if s not in table.fixed]
        self._facts = [fact for fact, _where in facts]
        self._list.clear()
        self._list.addTopLevelItems([
            QTreeWidgetItem([fact.name if isinstance(fact.value, int) else f"{fact.name} {_value(fact)}", where])
            for fact, where in facts])
        self._list.setCurrentItem(self._list.topLevelItem(0))

    def _take(self) -> None:
        if self._later.isActive():              # Enter before the list was there
            self._later.stop()
            self._find()
        at = self._list.indexOfTopLevelItem(self._list.currentItem())
        if at >= 0:
            self.close()
            self.picked.emit(self._facts[at])
