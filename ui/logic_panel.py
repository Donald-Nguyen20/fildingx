"""ui/logic_panel.py — the DCS logic on the cards beside DB Search's list, out of the logic table.

Of a motor, a valve or a breaker: what stops it, keeps it from starting and starts it by
itself. Of a signal: what makes it 1, and what it brings about. Under either "What if…":
some things supposed together, what follows from them for certain, and what follows once
the devices have done as they were told.

A name is a link: the panel goes on to that signal, and the logic sheet window
(ui/logic_sheet.py) goes along when it is open; a sheet opens that window and leaves the
panel where it is. The answers are the table's (core/logic_table.py, worded in
core/logic_words.py), worked out off the UI thread, one at a time. A folder whose table is
not made yet gives no View, and the panel shows what core/tag_dcs.py reads.
"""
from __future__ import annotations

import re
from typing import NamedTuple

from PySide6.QtCore import QEvent, QObject, QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QCursor, QGuiApplication
from PySide6.QtWidgets import (QFrame, QHeaderView, QInputDialog, QLineEdit, QTreeWidget,
                               QTreeWidgetItem, QVBoxLayout)

from core.logic_devices import STATES
from core.logic_lookup import Device
from core.logic_words import (ALL_TOGETHER, ANY_ONE, DOES, EXPECTED, LIMIT, PARTLY, Card, Words, asking, figure, once,
                              opened, places)
from core.workers import Job
from ui import themes
from ui.paper import chip, esc, muted, picture, rows as rows_html

_SHOWN = 6                           # lines of a list before "12 more"
_SHEETS = 3                          # sheets told after a line
_BRACKET, _BADGES = 52, 30           # pixels before the lines, for a bracket and for a 1 or 0
_TOGETHER = {ANY_ONE: "OR", ALL_TOGETHER: "AND"}
_AT = re.compile(r"\s*(?:->|→|>)\s*")

_LIMITS = 12                         # limits told where a figure is asked for


def tag_view(folder: str, tag: str):
    """The View of a KKS tag: its motor, valve or breaker, else the signals that carry it.
    None when the folder has no table or the table nothing with that tag."""
    with asking:
        words = opened(folder)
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
    with asking:
        words = opened(folder)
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
                out.append((once(stage.devices), rows))
            elif not said or not rows:
                out.append(("Then", rows))
        assumes = any(stage.devices for stage in stages)
        if expected := self.words.expected(stages):
            out.append((EXPECTED, expected))
        if not said:
            partly = self.words.partly(come, come, before)
            partly = tuple(row for row in partly if (row.bits[0].text, row.value) not in told)
            if partly:
                out.append((PARTLY, partly))
        return out, assumes, list(filter(None, (
            self.words.read_by(fact.thing, come) for fact in signals if not table.signal(fact.thing).logic)))

    # ── as HTML (ui/paper.py paints the brackets and the chips) ──
    def groups_html(self) -> str:
        return "".join(self._group(f"{i}.{k}", group, card)
                       for i, card in enumerate(self.cards) for k, group in enumerate(card.groups))

    def _group(self, key: str, group, card: Card) -> str:
        c, (name, ink) = themes.now(), _look(group.title)
        ink = getattr(c, ink)
        how, _, lasting = group.how.partition(", ")
        link = ""
        if self.devices and group.signal >= 0:
            sheet = self.words.table.signal(group.signal).sheet
            link = f"<a href='logic:draw:{group.signal}' title='Open the logic sheet'>{esc(sheet)}</a>"
        return (f"<table width='100%' cellspacing='0' cellpadding='0' style='margin-top:14px; margin-bottom:3px'><tr>"
                f"<td width='28'>{picture(name, ink)}</td><td><span style='font-size:14px; font-weight:600'>{esc(group.title)}</span>"
                f"{' &nbsp;' + chip(lasting, c.amber, c.amber_bg) if lasting else ''}</td><td align='right'>{link}</td></tr></table>"
                + self._rows(key, group.rows, card.sheet, _TOGETHER.get(how, how.replace(" of ", "/")), ink))

    def _rows(self, key: str, rows: tuple, home: str, word: str = "", ink: str = "") -> str:
        whole = key in self.whole or len(rows) <= _SHOWN + 1
        lines = []
        for row in rows if whole else rows[:_SHOWN]:
            said, sheets = row_html(self.words.table, row, home, "logic:sig:{}".format, "logic:draw:{}".format)
            lines.append((badge(row.value), f"<td>{said}</td><td align='right' style='white-space:nowrap'>{sheets}</td>"))
        if not whole:
            lines.append(("", f"<td><a href='logic:whole:{key}'>{len(rows) - _SHOWN} more</a></td><td></td>"))
        told = any(row.value is not None for row in rows)
        return rows_html(lines, _BADGES if told else _BRACKET, word if len(lines) > 1 else "", ink)

    def what_if_html(self) -> str:
        c, chips = themes.now(), []
        for i, fact in enumerate(self.facts):
            chips.append(chip(fact.name, c.ink, c.soft, (
                f"&nbsp;&nbsp;<a href='logic:flip:{i}' title='Click to change it'><b>{esc(_value(fact))}</b></a>&nbsp;&nbsp;"
                f"<a href='logic:drop:{i}' title='Take it out'>✕</a>")))
        taken = [fact.thing for fact in self.facts]
        chips += [f"<a href='logic:offer:{i}'>+&nbsp;{esc(fact.name)} {esc(_value(fact))}</a>"
                  for i, fact in enumerate(self.offers) if fact.thing not in taken]
        chips.append("<a href='logic:add'>+&nbsp;add&nbsp;signal</a>")
        out = [f"<p style='margin:0; line-height:160%'>{' &nbsp; '.join(chips)}</p>"]
        out += [f"<p style='margin:4px 0 0 0'>{muted('Read so by ' + names + '.')}</p>" for names in self.read_by]
        for i, (heading, rows) in enumerate(self.then):
            out.append(f"<p style='margin:10px 0 2px 0'><span style='font-weight:600'>{esc(heading)}</span>"
                       + ("" if rows else " " + muted("nothing for certain that has a name")) + "</p>"
                       + (self._rows(f"then{self.asked}.{i}", rows, self.cards[0].sheet) if rows else ""))
        if self.assumes:
            out.append(f"<p style='margin:8px 0 0 0'>{muted('Each device is taken to do as it is told.')}</p>")
        return "".join(out)


def _look(title: str) -> tuple:
    """The picture of a list and its colour in the palette, by what the list is of."""
    if "annot" in title or "Waits" in title or "Locked" in title:
        return "lock", "amber"
    if "stop" in title.lower() or "close" in title.lower() and "until" not in title:
        return "octagon-x", "red"
    if "start" in title.lower() or "open" in title.lower():
        return "play", "green"
    if title.startswith(("Limits", "Curves")):
        return "gauge", "amber"
    return ("arrow-right" if title.startswith(("When it is", "Goes into")) else "gate"), "accent"


def row_html(table, row, home: str, name_href, sheet_href) -> tuple:
    """(what a row of core/logic_words.py says, its sheets): its names and its sheets as links,
    which the two functions give for a signal's number. `home` is the sheet of the thing it is
    about: a sheet of the same controller is told by its number."""
    c, said, at = themes.now(), [], {}
    for i, bit in enumerate(row.bits):
        if bit.signal >= 0:
            sheet = table.signal(bit.signal).sheet
            at.setdefault(sheet, bit.signal)
            said.append(f"<a href='{name_href(bit.signal)}' title='{esc(sheet)}'>{esc(bit.text)}</a>")
        elif bit.note == DOES:                  # "CEP A F-STP: stops CEP A"
            said.append(":" + esc(bit.text))
        elif bit.note == LIMIT:                 # "CONDR HTWL LVL A ≤ -480 mm"
            said.append(" " + chip(bit.text.strip(), c.amber, c.amber_bg))
        elif bit.text.startswith(", ") and i and i == len(row.bits) - 1:       # ", for 5 s", ", for 5 s)"
            held = bit.text[2:].rstrip(")")
            said.append(" " + chip(held, c.amber, c.amber_bg) + bit.text[2 + len(held):])
        else:
            said.append(re.sub(r"\b(AND|OR|NOT)\b", rf"<span style='color:{c.ink3}; font-size:11px; font-weight:600'>\1</span>",
                               esc(bit.text)))
    sheets = [f"<a href='{sheet_href(at[sheet])}' title='Open the logic sheet' style='color:{c.ink3}'>{esc(text)}</a>"
              if sheet in at else muted(text)
              for sheet, text in zip(row.sheets[:_SHEETS], _short(row.sheets[:_SHEETS], _home(home)))]
    more = f"<span title='{esc(places(row.sheets[_SHEETS:]))}' style='color:{c.ink3}'>, …</span>" if len(row.sheets) > _SHEETS else ""
    return "".join(said), muted(", ").join(sheets) + more


def _home(sheet: str) -> str:
    """The controller of a sheet, "TSQ_A " of "TSQ_A 155-17"."""
    return sheet.rpartition(" ")[0] + " "


def _value(fact: Fact) -> str:
    if isinstance(fact.thing, Device):
        return "open" if fact.value == "opened" else fact.value
    if fact.value is None:
        return "at a figure"
    return ("= " if fact.before is None else f"{figure(fact.before)} → ") + figure(fact.value)


def _short(sheets: tuple, controller: str) -> list:
    """The sheets as `places` writes them, those of the card's own controller by number alone."""
    return places(sheets).removeprefix(controller).split(", ")


def badge(value) -> str:
    """What a signal is set to, 1 in green; a dot for anything but 1 and 0."""
    c = themes.now()
    if type(value) is int and value in (0, 1):
        return chip(str(value), *((c.green, c.green_bg) if value else (c.ink2, c.line2)))
    return "" if value is None else muted("•")


class LogicPanel(QObject):
    """The signals opened one from another, and what a click in the panel does."""
    changed = Signal()                          # the panel is to be drawn again
    draw = Signal(object, str, bool)            # a signal's logic is to be drawn (logic_lookup.Signal), its name,
                                                # and whether that was asked for, or it only goes along

    def __init__(self, window):
        super().__init__(window)
        self._window = window
        self.trail: list = []                   # [View]; the last is shown, over the tag's own card
        self._seq = 0

    @staticmethod
    def _ask(about, question, slot) -> None:
        """Put one question to the table, off the UI thread."""
        def alone():
            with asking:
                return question()
        Job.begin(about, alone, slot)

    def clear(self) -> None:
        self._seq += 1
        self.trail.clear()

    def show_found(self, folder: str, ref: str) -> None:
        """The card of a signal DB Search has found, by its address."""
        def ask():
            words = opened(folder)
            file, sheet, net = ref.split("|", 2)
            signal = words.table.at(file, sheet, net) if words else None
            return None if signal is None else _signal_view(words, signal)
        self._seq += 1
        self._ask((self._seq, True), ask, self._on_view)

    def _draw(self, words: Words, signal: int, asked: bool = False) -> None:
        self.draw.emit(words.table.signal(signal), words.name(signal), asked)

    def _show(self, words: Words, signal: int) -> None:
        self._draw(words, signal)
        if self.trail and self.trail[-1].signal == signal:
            return
        self._seq += 1
        self._ask((self._seq, False), lambda: _signal_view(words, signal), self._on_view)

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
        self._ask((view, view.asked), view.work_out, self._on_worked_out)

    def _on_worked_out(self, about: tuple, answer, error: str) -> None:
        view, asked = about
        if asked == view.asked:
            view.then, view.assumes, view.read_by = answer or ([(error, ())], False, [])
            self.changed.emit()

    def _suppose(self, view: View, fact: Fact, at: int = None) -> None:
        """Take a fact in, in the place of number `at` when given; a figure is asked for."""
        if fact.value is None or isinstance(fact.value, float):
            with asking:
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
            self._draw(view.words, int(arg), asked=True)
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
