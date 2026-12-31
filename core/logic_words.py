"""core/logic_words.py — the answers of the logic table in words.

DB Search shows them as lines whose names can be clicked, Data Brain reads them as text;
both are made here, so the two never tell a different story. A line is a row of `Bit`s,
each some text and, for a name, the signal it stands for:

    CEP A OTL VLV CLS AND CEP A RUN, for 5 s            TSQ_A 155-45, 155-19
    CONDR HTWL LVL LO LO  ≤ -480 mm, back at -475, 2 of 3          TSQ_A 085-15

`card` is all there is to say about a signal, `device_card` about a motor, a valve or a
breaker, `follows` about a "what if". Qt-free.
"""
from __future__ import annotations

import math
import re
import threading
from typing import NamedTuple

from core import dcs_follow, logic_blocks as lb
from core import logic_conditions as lc
from core import logic_devices, logic_gates, logic_limits, logic_table
from core.logic_lookup import Device, Table


class Bit(NamedTuple):
    text: str
    signal: int = -1                 # the signal a name stands for
    note: str = ""                   # said beside the thing itself: its LIMIT, or what it DOES


LIMIT, DOES = "limit", "does"        # "≤ -480 mm"; "stops CEP A"


class Row(NamedTuple):
    bits: tuple
    sheets: tuple = ()               # ("TSQ_A 155-45", …) of the signals named
    value: object = None             # what an effect sets the signal to


class Group(NamedTuple):
    title: str
    rows: tuple
    how: str = ""                    # "any one" or "all together", where there are several rows
    signal: int = -1                 # the signal the group is about, for its diagram
    more: int = 0                    # rows left out


class Card(NamedTuple):
    title: str
    sheet: str
    signal: int                      # -1 for a device
    groups: tuple


ANY_ONE, ALL_TOGETHER = "any one", "all together"
PARTLY = "Only together with something else"
EXPECTED = "Not by a wire, but to be expected of the plant"
_HAS = {"stopped": ("has stopped", "have stopped"), "running": ("is running", "are running"),
        "opened": ("is open", "are open"), "closed": ("is closed", "are closed"), "tripped": ("has tripped", "have tripped")}
SWITCHED_OFF = "Switched off in the DCS file"
CURVES = "Curves and set figures in it"
NO_LIMIT = "no limit"
ON_SCREEN = "on the operator's screen only"
LASTS = {lc.FOR: ", for %s", lc.AND_AFTER: ", and %s after", lc.AS_IT_COMES: ", a %s pulse",
         lc.AT_MOST: ", for at most %s"}
_CURVES = 8                          # curves told behind the limits of one condition
_INTO = 3                            # signals told that a limit without a name goes into
_NEEDED = 3                          # signals told that something needs besides the facts
_EVENTS = 3                          # of what moves the whole unit, told ahead of all else
_MAKES = 3                           # signals told that one to be expected brings about
_SHORT = {"high": "≥", "low": "≤"}

# What a device does when a signal on this pin comes, for the list of effects.
_ACTS = {"forced_stop": "stops %s", "outside_stop": "stops %s", "auto_stop": "stops %s, in Auto",
         "start_inhibit": "%s cannot start", "link_start_inhibit": "%s waits to start",
         "auto_start": "starts %s, in Auto", "start_anyway": "starts %s",
         "stop_inhibit": "%s cannot be stopped", "link_stop_inhibit": "%s waits to stop", "lock": "locks %s",
         "forced_close": "closes %s", "forced_open": "opens %s", "auto_close": "closes %s, in Auto",
         "auto_open": "opens %s, in Auto", "close_inhibit": "%s cannot close", "open_inhibit": "%s cannot open",
         "inhibit": "%s cannot be switched"}

# Which of them are told first: what stops a machine before what only keeps it from starting.
_WEIGHT = {pin: weight for weight, pins in enumerate((
    ("forced_stop", "outside_stop"), ("forced_close", "forced_open"), ("start_anyway",),
    ("auto_stop", "auto_start", "auto_close", "auto_open"), ("lock",),
    ("start_inhibit", "stop_inhibit", "close_inhibit", "open_inhibit", "inhibit"),
    ("link_start_inhibit", "link_stop_inhibit"))) for pin in pins}

# How a figure nobody named is made, by macro code: what stands between its inputs.
_SUMS = {**dict.fromkeys(("401A", "401B", "401C", "0042"), " + "),
         **dict.fromkeys(("4021", "4022", "4023", "4024", "4025", "4026", "0043"), " - "),
         **dict.fromkeys(("4027", "4028", "4029", "406B"), " × "),
         **dict.fromkeys(("402A", "402B", "402C", "402D", "402E", "402F"), " / ")}
_OF = {**dict.fromkeys(("401D", "401E", "401F", "4020"), "mean of "),
       **dict.fromkeys(("4042", "4043", "4044", "4056", "4067", "004A"), "highest of "),
       **dict.fromkeys(("4045", "4046", "4047", "4054", "4068", "004B", "210F"), "lowest of "),
       **dict.fromkeys(("4069", "100B"), "middle of "), **dict.fromkeys(("4064", "0048"), "size of "),
       **dict.fromkeys(("4079", "1015"), "minus "), "4033": "square root of ",
       **dict.fromkeys(("4070", "4071", "4072", "408D", "408E", "408F"), "rate of change of ")}
# Where a signal comes from that is told by no condition, by the kind of block that makes it.
_FROM = {"button": "the operator presses the button", "plant": "the plant sends it: a contact or a measurement",
         "terminal": "the plant sends it: a contact of the device", "clock": "it goes on and off by itself while it is let",
         "contact": "the plant sends it: a contact that is 0 when it is so",
         "quality": "the controller finds a measurement or a contact bad",
         **dict.fromkeys(("point", "pass", "outside"), "it comes from outside these databases")}
NOT_READ = "made inside a block that is not worked out here"
# What a signal is that no block here makes, by the letters of its register.
_REGISTERS = ((logic_table.BAD, "quality"), (logic_table.POINT, "plant"))
_WITH_QUALITY = ("plant", "point", "alarm", "select")    # blocks that also say whether their signal is good


def figure(value) -> str:
    return "%g" % value if abs(value) < 1e6 else "%.0f" % value


def in_short(names) -> str:
    """Names as one says them: "CONDR HTWL LVL A, B and C"."""
    said, stem = [], ""
    for name in sorted(set(names)):
        head, _, code = name.rpartition(" ")
        said.append(code if head and head == stem else name)
        stem = head
    return ", ".join(said[:-1]) + " and " + said[-1] if len(said) > 1 else "".join(said)


def _height(one: tuple) -> float:
    """Where a (measurement, Limit) stands among the others, one that moves behind them."""
    return one[1].at if isinstance(one[1].at, float) else math.inf


def _set_at(value) -> str:
    """A figure a limit is set at: 999999 is how the design takes the limit away."""
    return NO_LIMIT if logic_limits.endless(value) else figure(value)


def seconds(time: float) -> str:
    if time >= logic_gates.NO_TIME:
        return "a time set by another signal"
    if not time:
        return "short"
    return "%s min" % figure(round(time / 60, 2)) if time >= 120 and not time % 30 else "%s s" % figure(round(time, 2))


asking = threading.Lock()            # held for one question at a time: a table keeps what it has read
_opened: dict = {}                   # {file: Words} of the table opened last


def opened(folder: str):
    """The logic table of a DCS folder in words, None while there is none. It stays open from one
    question to the next, DB Search's and Data Brain's alike: hold `asking` for as long as one
    is put to it."""
    path = logic_table.ready(folder) if folder else ""
    if path and path not in _opened:
        _opened.clear()
        _opened[path] = Words(Table(path))
    return _opened.get(path)


class Words:
    def __init__(self, table: Table):
        self.table = table

    # ── names ──
    def name(self, signal: int) -> str:
        found = self.table.signal(signal)
        if found.name:
            return found.name
        level = self.table.limit(signal)
        if level:
            return "%s %s" % (self.source(level[1]), self.limit(level[0]))
        return "unnamed signal of %s" % (found.sheet or "no sheet")

    def limit(self, limit) -> str:
        """"≥ 358 MW, back at 350"."""
        def told(at) -> str:
            return figure(at) if isinstance(at, float) else self.source(at[1])

        text = "%s %s" % (_SHORT.get(limit.side, "≥"), told(limit.at))
        text += " " + limit.unit if limit.unit and limit.unit != "-" else ""
        text += " away from %s" % told(limit.off) if limit.side == "apart" else ""
        if limit.back is not None and limit.back != limit.at:
            text += ", back at %s" % figure(limit.back)
        return text + (", for %s" % seconds(limit.wait) if limit.wait else "") + (", unless cut out" if limit.cut else "")

    def source(self, signal: int) -> str:
        """What a figure is: its name, or how it is made of figures that have one."""
        return "".join(bit.text for bit in self._source(signal, 3))

    def _source(self, signal: int, depth: float, own: bool = True) -> tuple:
        """The same as bits; `own` False goes past the name of the figure itself."""
        found = self.table.signal(signal)
        if found.name and own:
            return (Bit(found.name, signal),)
        value = self.table.fixed.get(signal)
        if value is not None:
            return (Bit(_set_at(value)),)
        g = self.table.gates
        block = g.maker[signal]
        unknown = (Bit("a figure of %s" % found.sheet),)
        if block < 0 or depth <= 0:
            return unknown
        code, pins = g.codes[g.code[block]], {pin: s for pin, s, _inverted in g.inputs(block)}
        ins, what = list(pins.values()), lb.KINDS.get(code)

        def parts(of: list, between: str, step: float = 1) -> tuple:
            told = sorted(dict.fromkeys(self._source(s, depth - step) for s in of), key=lambda one: one[0].text == NO_LIMIT)
            return _between(told, between)

        if code in _SUMS:
            told = [self._source(s, depth - 1) for s in ins]
            if _SUMS[code] == " - " and len(told) == 2 and told[0] == told[1] and any(b.signal >= 0 for b in told[0]):
                return (Bit("change of "), *_as_one(told[0]))        # less itself behind a delay or a filter
            return (Bit("("), *_between(map(_as_one, told), _SUMS[code]), Bit(")"))
        if code in _OF:
            return (Bit(_OF[code]), *_as_one(parts(ins[1:] if what == "change" and len(ins) > 1 else ins, ", ")))
        if (what == "curve" or code == lb._GAIN) and ins:
            whole = g.block(block)
            times = _scale(lb.points(whole)) if what == "curve" else lb.number(whole.par.get("2", ""))
            if times is None:
                return (Bit("curve of "), *_as_one(parts(ins[:1], "")))
            told = parts(ins[:1], "", 0.3)
            return told if times == 1 else (*_as_one(told), Bit(" × " + figure(times)))
        handed_on = lb.passed_on(g.block(block))
        if handed_on in pins:
            return parts([pins[handed_on]], "")
        if g.kind[block] == logic_gates.PICK and len(ins) == 3:
            return parts(ins[1:], " or ", 0.3)       # a choice is no step back
        if own or not ins:
            return unknown
        return (Bit("worked out from "), *parts(ins, ", "))

    def gist(self, signal: int) -> str:
        """What a named level stands for: its limit, or the one its two of three share."""
        level = self.table.limit(signal)
        if level:
            return self.limit(level[0])
        item = self.table.when(signal, most=6)
        wait = ""
        if isinstance(item, lc.Lasting) and item.how == lc.FOR:
            item, wait = item.item, ", for %s" % seconds(item.seconds)
        if isinstance(item, lc.Is) and item.signal != signal and item.value:
            level = self.table.limit(item.signal)
            return self.limit(level[0]) + wait if level else ""
        if not isinstance(item, (lc.Any, lc.All, lc.Some)):
            return ""
        found = set()
        for part in item.items:
            level = self.table.limit(part.signal) if isinstance(part, lc.Is) and part.value else None
            found.add(self.limit(level[0]) if level else None)
        if len(found) != 1 or None in found:
            return ""
        many = len(item.items)
        count = "any of %d" % many if isinstance(item, lc.Any) else \
            "all %d" % many if isinstance(item, lc.All) else "%d of %d" % (item.count, many)
        return "%s, %s%s" % (found.pop(), count, wait)

    # ── an expression ──
    def row(self, item, notes: bool = True) -> Row:
        bits, sheets = [], []
        self._say(item, bits, sheets, notes, False)
        return Row(_joined(bits), tuple(dict.fromkeys(sheets)))

    def groups(self, title: str, item, signal: int) -> list:
        """The groups that tell a condition: one, or for a memory what sets and what ends it."""
        if isinstance(item, lc.Held):
            return [Group(title, *self.rows(item.since), signal),
                    Group("and stays so until", *self.rows(item.until), signal)]
        if isinstance(item, lc.Is) and item.signal == signal:
            return [Group(title, (self.origin(signal, item.value),), "", signal)]
        if self.table.never_moves(signal):
            return [Group(title, (Row((Bit("%s: %s" % ("always" if item == lc.ALWAYS else "never", self.held_by(signal))),),
                                      (self.table.signal(signal).sheet,)),), "", signal)]
        contact = self.contact(signal)
        if contact is not None and item == lc.Is(contact, 0):
            return [Group(title, (Row((Bit(_FROM["contact"]),), (self.table.signal(contact).sheet,)),), "", signal)]
        return [Group(title, *self.rows(item), signal)]

    def held_by(self, signal: int) -> str:
        """Why a signal never moves."""
        g = self.table.gates
        if self.table.signal(signal).logic and g.maker[signal] >= 0 and \
                lb.KINDS.get(g.codes[g.code[g.maker[signal]]]) == "alarm":
            return "no limit is set for it in the DCS"
        return "a digital switch of the DCS holds it so" if self.table.switched_off(signal) else "a constant of the DCS"

    def contact(self, signal: int):
        """The contact of the plant a signal is the NOT of, where that is all it is: the two
        bear one name in the design (core/logic_table.py, `_name_contacts`)."""
        item = self.table.when(signal, most=2)
        return item.signal if isinstance(item, lc.Is) and not item.value and \
            self.table.signal(item.signal).name == "NOT " + self.table.signal(signal).name else None

    def origin(self, signal: int, value: int = 1) -> Row:
        """Where a signal comes from that no logic makes."""
        found, level = self.table.signal(signal), self.table.limit(signal)
        if level:
            limit, source = level
            cut = self.row(self.table.when(limit.cut[0], 1 - limit.cut[1])) if value and limit.cut else None
            text = self.limit(limit._replace(cut=()) if cut else limit)
            return Row((Bit("" if value else "NOT "), Bit(self.source(source), source), Bit(" " + text, note=LIMIT),
                        *((Bit(", only while "), *cut.bits) if cut else ())),
                       tuple(dict.fromkeys((found.sheet, *(cut.sheets if cut else ())))))
        return Row((Bit(("" if value else "not: ") + self.comes_from(signal)),), (found.sheet,))

    def comes_from(self, signal: int) -> str:
        """What makes a signal that no condition tells of."""
        g = self.table.gates
        if self.table.is_switch(signal):
            return "a digital switch of the DCS, now at %d" % self.table.fixed[signal]
        block = g.maker[signal]
        name = dcs_follow.block_name(g.codes[g.code[block]]) if block >= 0 else ""
        return _FROM.get(self.origin_of(signal)) or NOT_READ + (" (%s)" % name if name else "")

    def origin_of(self, signal: int) -> str:
        """Where a signal comes from that no condition tells of, in one word of `_FROM`; ""
        for one made inside a block that is not worked out here."""
        g, found = self.table.gates, self.table.signal(signal)
        whole = g.block(g.maker[signal]) if g.maker[signal] >= 0 else None
        kind = lb.kind(whole) if whole else "outside"
        if found.name.endswith(" QB") or kind in _WITH_QUALITY and signal in lb.quiet(whole):
            return "quality"
        if not whole and found.name.endswith(logic_devices.PUSHED):
            return "button"
        if not whole:
            return next((sort for letters, sort in _REGISTERS if letters.match(found.net)), kind)
        return kind if kind in _FROM else ""

    def rows(self, item) -> tuple:
        """(rows, how they go together) of a whole condition: one row for each part."""
        if isinstance(item, lc.Lasting) and isinstance(item.item, (lc.All, lc.Any, lc.Some)) and not lc.is_off(item):
            rows, how = self.rows(item.item)
            return rows, how + LASTS[item.how] % seconds(item.seconds)
        if isinstance(item, (lc.Any, lc.All)):
            return tuple(self.row(part) for part in item.items), \
                ANY_ONE if isinstance(item, lc.Any) else ALL_TOGETHER
        if isinstance(item, lc.Some):
            return tuple(self.row(part) for part in item.items), "%d of %d" % (item.count, len(item.items))
        return (self.row(item),), ""

    def _say(self, item, bits: list, sheets: list, notes: bool, nested: bool) -> None:
        def say(part, inside: bool = True) -> None:
            self._say(part, bits, sheets, notes, inside)

        if isinstance(item, str):
            bits.append(Bit(item))
        elif isinstance(item, (lc.Is, lc.Cut)):
            self._say_signal(item, bits, sheets, notes)
        elif isinstance(item, (lc.All, lc.Any)):
            word = " AND " if isinstance(item, lc.All) else " OR "
            bits.append(Bit("(" if nested else ""))
            for i, part in enumerate(item.items):
                bits.append(Bit(word if i else ""))
                say(part)
            bits.append(Bit(")" if nested else ""))
        elif isinstance(item, lc.Some):
            bits.append(Bit("(%d of %d: " % (item.count, len(item.items))))
            for i, part in enumerate(item.items):
                bits.append(Bit(", " if i else ""))
                say(part)
            bits.append(Bit(")"))
        elif isinstance(item, lc.Lasting) and item.item == lc.ALWAYS:
            bits.append(Bit(("%s gone by" if item.how == lc.FOR else "in the first %s") % seconds(item.seconds)))
        elif isinstance(item, lc.Lasting):
            before, after = ("NOT (", LASTS[lc.opposite(item).how] + ")") if lc.is_off(item) else ("", LASTS[item.how])
            nested = nested and not before
            bits.append(Bit(("(" if nested else "") + before))
            say(item.item, nested or bool(before))
            bits.append(Bit(after % seconds(item.seconds) + (")" if nested else "")))
        else:
            bits.append(Bit("(" if nested else ""))
            say(item.since)
            bits.append(Bit(", held until "))
            say(item.until)
            bits.append(Bit(")" if nested else ""))

    def _say_signal(self, item, bits: list, sheets: list, notes: bool) -> None:
        found = self.table.signal(item.signal)
        if not item.value:
            bits.append(Bit("NOT "))
        level = None if found.name else self.table.limit(item.signal)
        if level:                            # an unnamed level: the measurement, and its limit
            bits += [Bit(self.source(level[1]), item.signal), Bit(" " + self.limit(level[0]), note=LIMIT)]
        else:
            bits.append(Bit(self.name(item.signal), item.signal))
            gist = self.gist(item.signal) if notes and found.name and isinstance(item, lc.Is) else ""
            if gist:
                bits.append(Bit(" " + gist, note=LIMIT))
        if isinstance(item, lc.Cut):
            bits.append(Bit(" …"))
        if found.sheet:
            sheets.append(found.sheet)

    # ── curves ──
    def curves(self, *signals) -> tuple:
        """The curves these levels or figures are worked out with, their points, and what
        switches each in; the plain figures a switch puts in their place as well. The load at
        which the DCS stops the fourth mill stands in no comparator: it is where two curves
        step, one of them with the load hold on. Where levels have different ones, each row
        begins with the names of those it is for."""
        told: dict = {}
        for signal in signals:
            for row in self._curves_of(signal):
                told.setdefault(row, []).append(signal)
        every, rows = {signal for of in told.values() for signal in of}, []
        for row, of in told.items():
            if len(of) < len(every) and all(self.table.signal(signal).name for signal in of):
                names = [bit for signal in of for bit in (Bit(", "), Bit(self.name(signal), signal))][1:]
                row = row._replace(bits=_joined([*names, Bit(": "), *row.bits]))
            rows.append(row)
        return tuple(rows)

    def _curves_of(self, signal: int) -> tuple:
        g, found, plain, start = self.table.gates, {}, {}, set()

        def back(signal: int, when: tuple, left: int, chosen: bool = True) -> None:
            block = g.maker[signal]
            if signal in self.table.fixed and when and chosen:
                plain.setdefault(float(self.table.fixed[signal]), (signal, []))[1].append(lc.joined(lc.All, when))
            if block < 0 or not left or signal in self.table.fixed or self.table.signal(signal).name and signal not in start:
                return
            what = lb.KINDS.get(g.codes[g.code[block]])
            ins = [s for _pin, s, _inverted in g.inputs(block)]
            if what == "curve" and ins:
                found.setdefault(block, (ins[0], signal, []))[2].append(lc.joined(lc.All, when))
            if g.kind[block] == logic_gates.PICK and len(ins) == 3:      # the side first, as Gates reads them
                side = self.table.when(ins[0]) if not self.table.signal(ins[0]).name else lc.Is(ins[0], 1)
                side = side if ins[0] not in self.table.fixed else lc.ALWAYS if self.table.fixed[ins[0]] else lc.NEVER
                back(ins[1], (*when, side), left - 1, chosen)
                back(ins[2], (*when, lc.opposite(side)), left - 1, chosen)
            elif g.kind[block] == logic_gates.OTHER:
                for one in ins:
                    back(one, when, left - 1, False)

        level = self.table.limit(signal)         # not the other limits of its block
        of = [signal] if not level else [level[1], *(at[1] for at in (level[0].at, level[0].back) if type(at) is tuple)]
        start.update(of)
        for one in of:
            back(one, (), 9)
        rows = []
        for block, (into, out, ways) in found.items():
            when, points = lc.joined(lc.Any, ways), lb.points(g.block(block))
            if points and when != lc.NEVER and _scale(points) is None:
                bits = [Bit("curve of "), *self._source(into, 2), Bit("  " + ", ".join(
                    "%s → %s" % (figure(x), figure(y)) for x, y in _corners(points)), note=LIMIT)]
                if when != lc.ALWAYS:
                    bits += [Bit(", when "), *self.row(when, notes=False).bits]
                rows.append(Row(_joined(bits), (self.table.signal(out).sheet,)))
        for value, (out, ways) in plain.items():
            when = lc.joined(lc.Any, ways)
            if when not in (lc.NEVER, lc.ALWAYS):
                rows.append(Row(_joined([Bit(_set_at(value) + ", when "), *self.row(when, notes=False).bits]),
                                (self.table.signal(out).sheet,)))
        return tuple(rows)

    def switched(self, *signals) -> tuple:
        """What stands in the logic of some signals but is switched off there, and by which
        switch: "BFPT A SPD TRP MAN, by DSW-2 at 0". Left unsaid, a trip the engineers took
        out of service reads as one the DCS never had."""
        rows: dict = {}
        for signal in signals:
            for item, switch, side in self.table.switched_off(signal):
                row = self.row(item)
                rows.setdefault(item, Row((*row.bits, Bit(", by %s at %d" % (switch, side))), row.sheets))
        return tuple(rows.values())

    def _switched(self, *signals) -> list:
        rows = self.switched(*signals)
        return [Group(SWITCHED_OFF, rows[:_CURVES], "", -1, max(0, len(rows) - _CURVES))] if rows else []

    def _curves(self, *items) -> list:
        """The group of the curves behind the limits that some conditions speak of."""
        rows = self.curves(*dict.fromkeys(s for item in items for s in lc.signals(item) if self.table.limit(s)))
        return [Group(CURVES, rows[:_CURVES], "", -1, max(0, len(rows) - _CURVES))] if rows else []

    # ── effects ──
    def as_told(self, facts: dict, before: dict) -> tuple:
        """(facts, before) with what twin controllers both work out or send told of each, and the
        figure told of a measurement also wherever else it stands under its name and does not
        follow for certain: behind a compensation, a switch or a check of its quality it is
        still the figure people mean, and limits stand on each of them. So it is at each of the
        transmitters it is chosen from: a level of -490 mm is what A, B and C read."""
        facts, before = dict(facts), dict(before)
        for signal, value in [one for one in facts.items() if not self.table.signal(one[0]).logic]:
            for source in self.table.transmitters(signal):
                if source not in facts:
                    facts[source] = value
                    if signal in before:
                        before[source] = before[signal]
        for signal, value in list(facts.items()):
            for sent in (*self.table.gates.together(signal)[1:], *self.table.at_twin(signal)):
                facts.setdefault(sent, value)
                if signal in before:
                    before.setdefault(sent, before[signal])
        for signal, value in [one for one in facts.items() if not self.table.signal(one[0]).logic]:
            for stage in self.table.alike(signal)[1:]:
                figures = {s: v for s, v in facts.items() if not self.table.signal(s).logic}
                if stage not in facts and all(e.signal != stage for e in self.table.gates.what_if(figures).effects):
                    facts[stage] = value
                    if signal in before:
                        before[stage] = before[signal]
        return facts, before

    def read_by(self, signal: int, facts: dict, typed: str = "") -> str:
        """The transmitters taken to read what a measurement is told to be: "CONDR HTWL LVL A, B
        and C"; with the name it was `typed` by, those that are numbered under that name too."""
        also = *self.table.transmitters(signal), *self.table.numbered(typed)
        return in_short({self.name(s) for s in also if facts.get(s) == facts[signal] and self.table.bounds(s)}
                        - {self.name(signal)})

    def acts(self, signal: int, value) -> tuple:
        """(["stops CEP A", …], how much the weightiest of them weighs): what a device does when
        the signal is at that value; ([], 9) for nothing."""
        found = sorted((_WEIGHT[pin], turn, _ACTS[pin] % name) for turn, (_id, name, pin)
                       in enumerate(self.table.acts_on(signal, value)) if pin in _ACTS)
        return [text for *_order, text in found], found[0][0] if found else 9

    def follows(self, effects: list, but=()) -> tuple:
        """Rows of effects: the events first, then what acts on a device, the weightiest and
        soonest of it before the rest, then what comes, what comes on the screen only, the
        figures, then what goes; one name told once a value, unless it acts on other devices."""
        rows, events = {}, self.table.events()
        told = {(effect.signal, effect.value) for effect in effects}
        for turn, effect in enumerate(effects):
            found, (acts, weight) = self.table.signal(effect.signal), self.acts(effect.signal, effect.value)
            key = found.name, effect.value, effect.after, effect.lasts, *acts
            moves = events.get(effect.signal, 0) if effect.value == 1 else 0
            if not found.name or key in rows and moves <= rows[key][1] or effect.signal in but \
                    or logic_table.IDLE.match(found.name) or self._turned(effect, told):
                continue
            when = []
            if effect.after:
                when.append("after " + seconds(effect.after))
            if effect.lasts:
                when.append(("for at least " if effect.at_least else "for ") + seconds(effect.lasts))
            bits = [Bit(found.name, effect.signal)]
            if not isinstance(effect.value, int):
                bits.append(Bit(" = " + figure(effect.value)))
            if when:
                bits.append(Bit(" " + ", ".join(when)))
            if acts or found.shown:
                bits.append(Bit(" " + ("; ".join(acts) or ON_SCREEN), note=DOES))
            order = (weight, effect.after, found.name) if acts else (
                weight, 2 if type(effect.value) is not int else 3 if not effect.value else int(found.shown), "", turn)
            rows[key] = order, moves, Row(tuple(bits), (found.sheet,), effect.value)
        return self._events_first(list(rows.values()), but)

    def _events_first(self, rows: list, but) -> tuple:
        """The rows of [(order, how much it moves if it is an event, Row)] in their order, but
        for the events: the MFT comes ahead of the forty devices it stops, or no reader gets to
        it. One that says another once more, "MFT CONDT", stays where it stood."""
        said, first = [name for name in map(self.name, but) if name], []
        for i in sorted((i for i, row in enumerate(rows) if row[1]), key=lambda i: -rows[i][1]):
            name = rows[i][2].bits[0].text
            if len(first) < _EVENTS and not any(logic_table._says(name, other) for other in said):
                said.append(name)
                first.append(i)
        rest = sorted(set(range(len(rows))).difference(first), key=lambda i: rows[i][0])
        return tuple(rows[i][2] for i in first + rest)

    def _turned(self, effect, told: set) -> bool:
        """"NOT X" at 0 where X at 1 is told already."""
        item = self.table.when(effect.signal, most=2) if effect.value in (0, 1) else None
        return isinstance(item, lc.Is) and not item.value and (item.signal, 1 - effect.value) in told

    def partly(self, facts: dict, but=(), before: dict = None) -> tuple:
        """Rows of what the facts bring about only together with something else, that in the
        row too: "1 CEP A F-STP, with CEP A RUN, for 5 s"; of a figure, what the levels it
        settles do, and what waits for those it leaves open. What needs least comes first,
        but for an event that needs little. A signal that would only go off is left out, unless
        a device goes by its being off."""
        rows, seen, events = [], set(), self.table.events()
        figures = {signal: value for signal, value in facts.items() if not self.table.signal(signal).logic}
        settled, left_open = self.table.levels(figures, before)
        facts = {**{signal: value for signal, value in facts.items() if signal not in figures}, **settled}

        def add(signal: int, value: int, needs: tuple, count: int) -> None:
            found, (acts, weight) = self.table.signal(signal), self.acts(signal, value)
            if (value or acts) and (found.name, value) not in seen and not logic_table.IDLE.match(found.name):
                seen.add((found.name, value))
                rows.append(((weight, -value, count, len(rows)),
                             events.get(signal, 0) if value and count <= _NEEDED else 0, Row((
                                 Bit(found.name, signal), Bit(", with "), *needs,
                                 *([Bit(" " + "; ".join(acts), note=DOES)] if acts else [])), (found.sheet,), value)))

        for signal in dict.fromkeys(s for fact in facts for s in self.table.readers(fact)):
            if signal in facts or signal in but:
                continue
            for value in (1, 0):
                left = lc.left_of(self.table.when(signal, value), facts)
                if left is None or left == lc.ALWAYS or isinstance(left, lc.Lasting) and left.item == lc.ALWAYS:
                    continue
                more = len(lc.signals(left))
                add(signal, value, self._needed(left, more), more)
        for source, limit, waiting in left_open:
            for signal in waiting[:_INTO]:
                if signal == limit.signal:
                    add(signal, 1, (Bit(self.source(source), source), Bit(" " + self.limit(limit), note=LIMIT)), 1)
                elif signal not in but:
                    item = self.table.when(signal)
                    add(signal, 1, self._needed(item, len(lc.signals(item))), len(lc.signals(item)))
        return self._events_first(rows, facts)

    def expected(self, stages: list) -> tuple:
        """Rows of what the plant does once machines have stopped, which the logic goes by and
        no wire tells: "CBP OTL WTR PRESS LO LO, with CBP A and B stopped, which makes CONDR
        PRTN, MFT and 3051 more". Left unsaid, the loss of both reads as harmless."""
        told, rows = {(effect.signal, effect.value) for stage in stages for effect in stage.effects}, []
        for signal, machines in self.table.runs_dry(stages[-1].still):
            made = () if (signal, 1) in told else self.follows([
                effect for effect in self.table.brings(signal, 1) if (effect.signal, effect.value) not in told], (signal,))
            if made:
                bits = [Bit(self.name(signal), signal), Bit(", with %s stopped, which makes " % in_short(machines))]
                for row in made[:_MAKES]:
                    bits += [Bit("NOT ")] * (row.value == 0) + [row.bits[0], Bit(", ")]
                more = " and %d more" % (len(made) - _MAKES) if len(made) > _MAKES else ""
                rows.append(Row((*bits[:-1], *([Bit(more)] if more else [])), (self.table.signal(signal).sheet,), 1))
        return tuple(rows)

    def _needed(self, item, count: int) -> tuple:
        """What else a condition needs: all of it, or its first parts and how many signals
        the rest of it speaks of."""
        said: list = []
        for part in item.items if isinstance(item, lc.All) else (item,):
            if len(lc.signals(lc.All((*said, part)))) > _NEEDED:
                break
            said.append(part)
        left = count - len(lc.signals(lc.All(tuple(said))))
        told = self.row(lc.All(tuple(said)) if len(said) > 1 or left else said[0], notes=False).bits if said else ()
        return told if not left else (*told, Bit("%s%d other condition%s" % (
            " AND " if said else "", left, "s" if left > 1 else "")))

    # ── cards ──
    def card(self, signal: int) -> Card:
        """What makes a signal, and what it makes."""
        found = self.table.signal(signal)
        groups = []
        if found.logic:
            item = self.table.when(signal)
            groups += self.groups("Is 1 when", item, signal) + self._curves(item) + self._switched(signal)
            if found.shown:
                groups.append(Group("It is", (Row((Bit(ON_SCREEN + ": nothing in the logic goes by it"),)),), "", signal))
            for held in (1, 0):
                rows = self.follows(self.table.brings(signal, held), (signal,))
                if rows:
                    groups.append(Group("When it is %d, it makes" % held, rows, "", signal))
                told = {(row.bits[0].text, row.value) for row in rows}
                rows = self.partly({signal: held}) if self.table.gates.base[signal] != held else ()
                rows = tuple(row for row in rows if (row.bits[0].text, row.value) not in told)
                if rows:
                    groups.append(Group("When it is %d together with others, it makes" % held, rows, "", signal))
        else:
            alike = self.table.alike(signal)
            into = dict.fromkeys(s for one in alike for s in self.table.readers(one, logic=False) if s not in alike)
            groups += [Group(title, rows, "", signal) for title, rows in (
                ("Is", (self.made_of(signal),)), (CURVES, self.curves(signal)[:_CURVES]),
                ("Limits on it", self.bounds(signal)), self.on_transmitters(signal),
                ("Goes into", _once(self._place(s) for s in into))) if rows]
        return Card(self.name(signal), found.sheet, signal, tuple(groups))

    def tag_card(self, kks: str) -> Card:
        """The signals that carry the tag of a measurement or a button, and the limits on them."""
        signals = [s for s in dict.fromkeys(signal for _kks, _name, signal in self.table.tagged(kks))
                   if s not in self.table.fixed]         # a level set out of reach never comes
        bounds = tuple(dict.fromkeys(row for s in signals if not self.table.signal(s).logic for row in self.bounds(s)))
        limited = {bit.signal for row in bounds for bit in row.bits}
        rows = _once(self._place(s) for s in signals if s not in limited)
        chosen = dict.fromkeys(self.on_transmitters(s) for s in signals if not self.table.signal(s).logic)
        first = signals[0] if signals else -1
        return Card(self.name(first) if signals else kks, self.table.signal(first).sheet if signals else "", -1, tuple(
            Group(title, told, "", first) for title, told in (
                ("Its signals", rows), ("Limits on it", bounds), *chosen) if told))

    def _place(self, signal: int) -> Row:
        """A signal by its name, its limit if it is a level, and where it is made."""
        found = self.table.signal(signal)
        gist = self.gist(signal) if found.logic else ""
        return Row((Bit(self.name(signal), signal), *([Bit(" " + gist, note=LIMIT)] if gist else [])), (found.sheet,))

    def made_of(self, signal: int) -> Row:
        """How a figure is worked out, or where it comes from."""
        g, name, seen = self.table.gates, self.table.signal(signal).name, set()
        while signal not in seen and g.maker[signal] >= 0:         # back past figures of its own name
            seen.add(signal)
            signal = next((s for _pin, s, _inverted in g.inputs(g.maker[signal])
                           if self.table.signal(s).name == name and s not in seen), signal)
        block = g.maker[signal]
        if block < 0 or not g.inputs(block):
            value = self.table.fixed.get(signal)
            return self.origin(signal) if value is None else Row((Bit("always " + figure(value)),))
        return Row(_joined(list(self._source(signal, 2, own=False))), (self.table.signal(signal).sheet,))

    def bounds(self, signal: int) -> tuple:
        """The limits on a measurement, each with the signal that comes at it: "≤ -480 mm,
        back at -475  CONDR HTWL LVL LO LO". One without a name is told by the signals it goes
        into and what it does to them: "≤ 94 MW  turns off MWD >=15%"."""
        return self._told_limits([(self.limit(limit), [(source, limit)]) for source, limit in self._bounds(signal)])

    def on_transmitters(self, signal: int) -> tuple:
        """("Limits on CONDR HTWL LVL A, B and C together", the rows): the limits on the
        transmitters a measurement is chosen from, each with what comes once all of them are
        beyond it. The trips go by two of the three, so none of these stands on the measurement."""
        crossed = self._on_transmitters(signal)
        names = [self.name(source) for limits in crossed.values() for source, _limit in limits]
        return "Limits on %s%s" % (in_short(names), " together" if len(set(names)) > 1 else ""), \
            self._told_limits(crossed.items())

    def _on_transmitters(self, signal: int) -> dict:
        """{limit in words: [(transmitter, Limit)]}, from the lowest up."""
        told, found = {limit.signal for _source, limit in self._bounds(signal)}, []
        for source in self.table.transmitters(signal):
            own = [limit for limit in self.table.bounds(source) if limit.signal not in told]
            told.update(limit.signal for limit in own)
            found += [(source, limit) for limit in own]
        alike: dict = {}
        for source, limit in sorted(found, key=_height):
            alike.setdefault(self.limit(limit), []).append((source, limit))
        return alike

    def _told_limits(self, crossed) -> tuple:
        """Rows of [(limit in words, [(measurement, Limit)] crossed at once)]."""
        rows, seen = [], set()
        for text, limits in crossed:
            names, into = [], self._at_limit(limits)
            for does, signals in into.items():
                names.append(Bit(("; " if names else "") + does))
                names += [bit for s in signals for bit in (Bit(", "), Bit(s.name or "unnamed signal", s.id))][1:]
                names += [Bit(" " + ON_SCREEN, note=DOES)] if all(s.shown for s in signals) else []
            key = text, *(bit.text for bit in names)
            if key not in seen:
                seen.add(key)
                rows.append(Row((Bit(text + "  "), *(bit for bit in names if bit.text)),
                                tuple(dict.fromkeys(s.sheet for signals in into.values() for s in signals))))
        return tuple(rows)

    def limits(self, signal: int) -> list:
        """The same limits alone, as text, those of its transmitters behind them."""
        return list(dict.fromkeys([*(self.limit(limit) for _source, limit in self._bounds(signal)),
                                   *self._on_transmitters(signal)]))

    def _bounds(self, signal: int) -> list:
        """[(the figure it stands on, Limit)] of a measurement, from the lowest up: on the
        figure as the logic compares it, not once more on the raw reading of the same name."""
        found, told, stages = [], set(), self.table.stages(signal)
        for source in [*reversed(stages), *self.table.alike(signal)[len(stages):]]:
            own = [limit for limit in self.table.bounds(source) if limit.signal not in told]
            told.update(limit.signal for limit in own)
            found += [(source, limit) for limit in own]
        return sorted(found, key=_height)

    def _at_limit(self, crossed: list) -> dict:
        """{what a limit does to them: [signals]}: "" for those that come at it. `crossed` is
        [(measurement, Limit)], the one limit or the same one on several transmitters."""
        made = [self.table.signal(limit.signal) for _source, limit in crossed]
        into = [] if len(made) == 1 and made[0].name else \
            list(dict.fromkeys(s for level in made for s in self.table.readers(level.id)))[:_INTO]
        if not into:
            return {"": made}
        beyond = {level.id: 1 for level in made}
        came = self._brought(beyond)
        if any(came.get(signal) not in (0, 1) for signal in into):           # with its other limits, more is certain
            came = self._brought({**beyond, **{source: limit.at for source, limit in crossed if isinstance(limit.at, float)}})
        ways: dict = {"": [], "turns off ": [], "part of ": []}
        for signal in into:
            ways[{1: "", 0: "turns off "}.get(came.get(signal), "part of ")].append(self.table.signal(signal))
        return {does: signals for does, signals in ways.items() if signals}

    def _brought(self, facts: dict) -> dict:
        return {effect.signal: effect.value for effect in self.table.gates.what_if(facts).effects}

    def device_card(self, device: Device) -> Card:
        groups, items, pins = [], [], []
        for pin, title in logic_devices.ROLES[device.kind]:
            if pin not in device.pins:
                continue
            signal, inverted = device.pins[pin]
            pins.append(signal)
            item = self.table.when(signal, 0 if inverted else 1)
            if item == lc.NEVER:
                continue
            items.append(item)
            if any(group.title == title for group in groups):       # a big fan has two pins that stop it
                title = "Also " + title[0].lower() + title[1:]
            groups += self.groups(title, item, signal)
        return Card(device.name or device.kks, device.sheet, -1,
                    (*groups, *self._curves(*items), *self._switched(*pins)))


def _scale(points: list):
    """What a curve multiplies by when it is no more than a change of units: a straight line
    from or through 0. None for one that bends."""
    line = _corners(points)
    if len(line) != 2 or not line[1][0] or line[0][0] and abs(
            line[0][1] / line[0][0] - line[1][1] / line[1][0]) > 1e-9 or not line[0][0] and line[0][1]:
        return None
    return line[1][1] / line[1][0]


def _corners(points: list) -> list:
    """The points of a curve without those that say nothing new: one that stands twice, or
    lies on the line between its neighbours."""
    points = list(dict.fromkeys(points))
    return [spot for i, spot in enumerate(points) if not 0 < i < len(points) - 1 or abs(
        (points[i + 1][0] - points[i - 1][0]) * (spot[1] - points[i - 1][1])
        - (points[i + 1][1] - points[i - 1][1]) * (spot[0] - points[i - 1][0])) > 1e-9]


def _between(told, word: str) -> tuple:
    """Several rows of bits as one, with a word between them."""
    return tuple(bit for i, one in enumerate(told) for bit in ((Bit(word),) if i else ()) + one)


def _as_one(bits: tuple) -> tuple:
    """In brackets, but for what is one thing to the eye: a name, or what has its brackets."""
    still_open = 0
    for bit in bits[:-1]:
        still_open += (bit.text == "(") - (bit.text == ")")
        if still_open <= 0:
            return (Bit("("), *bits, Bit(")"))
    return bits


def _once(rows) -> tuple:
    """The rows, of those that read the same only the first."""
    out: dict = {}
    for row in rows:
        out.setdefault(("".join(bit.text for bit in row.bits), row.sheets), row)
    return tuple(out.values())


def _joined(bits: list) -> tuple:
    """Neighbouring plain words as one bit."""
    out: list = []
    for bit in bits:
        if out and bit.signal < 0 and out[-1].signal < 0 and bit.note == out[-1].note:
            out[-1] = out[-1]._replace(text=out[-1].text + bit.text)
        elif bit.text:
            out.append(bit)
    return tuple(bit for bit in out if bit.text)


# ── as text ──────────────────────────────────────────────────────────────────

def once(devices) -> str:
    """"Once CEP A, CEP B have stopped and CEP A OTL VLV is closed", of the devices of a stage."""
    ways: dict = {}
    for name, way in devices:
        ways.setdefault(way, []).append(name)
    return "Once " + " and ".join(
        ", ".join(names[:6]) + (" and %d more" % (len(names) - 6) if len(names) > 6 else "") + " " + _HAS[way][len(names) > 1]
        for way, names in ways.items())


def text(row: Row, sheets: bool = True) -> str:
    said = "".join(bit.text if not bit.note else " [%s]" % bit.text.strip() for bit in row.bits)
    said = said if row.value is None or not isinstance(row.value, int) else "%d %s" % (row.value, said)
    return said + ("  (%s)" % places(row.sheets) if sheets and row.sheets else "")


def places(sheets) -> str:
    """"TSQ_A 155-45, 155-19, UCS 087-60": a controller said once."""
    out, last = [], ""
    for sheet in sheets:
        controller, _, number = sheet.rpartition(" ")
        out.append(number if controller == last else sheet)
        last = controller
    return ", ".join(out)
