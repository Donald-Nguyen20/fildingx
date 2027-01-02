"""core/logic_ask.py — the logic table as Data Brain's agent asks it: a line in, short text out.

`logic_query.py about`, `whatif` and `compare` are these three. What they say is worked out
in core/logic_lookup.py and worded in core/logic_words.py, as in DB Search; here it is only
read off a line and set out for reading at the least cost: a name once, the sheet to cite
after an @, long lists cut with the count of what is left out.

    about     "CEP A; CONDR HTWL LVL LO LO"        what makes it, what it brings about
    whatif    "CONDR HTWL LVL LO LO=1; MWD=430"    what follows, and what follows from that
    compare   "CEP A" "CEP B"                      where two logics differ
              "CEP A: stops" "[x] OR [y] for 3 s"  the logic against a proposal

A thing is named by its signal name, by the name or the KKS tag of a device, or by the
address "01|1127|09". A name nothing bears is refused with the nearest ones there are.
Qt-free.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from typing import NamedTuple

from core import kks, logic_compare, logic_conditions as lc
from core.logic_lookup import Device, Table
from core.logic_words import EXPECTED, PARTLY, Card, Words, figure, places

ROWS = 14                            # lines of a list before "… and 30 more"
BEHIND = 24                          # conditions read on behind the ones asked for
_LEVELS = 3                          # and how many steps from them
_OTHERS = 8                          # signals of one name that are told
_TAKEN = 4                           # signals of two twins that are taken for each other
_MARK = re.compile("(\x01|)\x02(\\d+)\x03")          # behind a name; with \x01 where its own line begins
_JOINING = re.compile(r" (?:AND|OR|NOT|XOR) ")   # a name with one of these in it is quoted
_LONG = 420                          # letters of one condition before it is left to be asked for
_NEAR, _SAYING = 5, 4                # devices offered for a name nothing bears; letters of one that say something
_AT = re.compile(r"\s*(?:->|→)\s*")
# What the signals are listed under that no condition tells of (`Words.origin_of`).
_SOURCES = {"button": "Buttons", "plant": "From the plant", "terminal": "From the plant",
            "quality": "On when a measurement or a contact is bad", "clock": "On and off by themselves",
            "": "Made inside blocks that are not worked out here"}
_STATES = {"stopped": "stopped", "running": "running", "started": "running", "opened": "opened", "open": "opened",
           "closed": "closed", "tripped": "stopped"}
_OF_A_BREAKER = {"stopped": "opened", "running": "closed"}


class Follows(NamedTuple):
    """What follows from some facts."""
    taken: str                       # "Taken as: …", what the names typed were read as; "" when that is plain
    left_out: bool                   # another signal of a name typed would have done something else
    stages: list                     # [(what the devices have done by then, rows)], the first with ()
    expected: tuple                  # rows of what the plant does then, though no wire tells it
    partly: list                     # rows of what comes only together with something else


def _mark(signal: int, begins: bool = False) -> str:
    return "%s\x02%d\x03" % ("\x01" if begins else "", signal)


def _letters(name: str) -> str:
    return re.sub(r"[^A-Z0-9]+", "", name.upper())


class Ask:
    """The questions put to one table. `nearest(text)` gives the signals closest to a text,
    each {"name": …}, for a name nothing bears."""

    def __init__(self, table: Table, nearest=lambda _text: [], words: Words = None):
        self.table, self.words, self.nearest = table, words or Words(table), nearest

    # ── what a text names ──
    def told(self, text: str) -> list:
        """The addresses of the signals that tell a device something, "CEP A: stops", or its
        first command when only the device is named. [] for a text that names none."""
        name, _, title = text.partition(":")
        things = self._found(" ".join(name.split()))
        if not things or not isinstance(things[0], Device):
            return []
        _title, pins = logic_compare.command_pins(self.table, things[0], title)
        return [self.table.signal(things[0].pins[pin][0]).ref for pin in pins]

    def things(self, text: str) -> list:
        """The devices (Device) or the signals (numbers) of a name, a tag or an address."""
        text = " ".join(text.split())
        found = self._found(text)            # as written first: a name may end in a bracket
        if not found:
            text = text.strip("\"'[] ")
            found = self._found(text)
        if not found:
            raise LookupError(json.dumps(
                {"error": "No signal and no device is called %r%s." % (
                    text, "; the DCS logic holds no block with that tag" if kks.search_globs(text) else ""),
                 "did_you_mean": self._near(text)}, ensure_ascii=False))
        return found

    def _near(self, text: str) -> list:
        """The devices, then the signals, with a name near to this one. A device is near too
        when a near signal's name begins with its own: "PULV A TRIP" for "mill A"."""
        rows = self.nearest(text)
        beside = [_letters(row["name"]) for row in rows]
        numbers = [device.id for device in self.table.devices_like(text)]
        for number, name in self.table.device_names().items():
            name = _letters(name)
            if len(name) >= _SAYING and any(other.startswith(name) for other in beside):
                numbers.append(number)
        near = [self.table.device(number) for number in list(dict.fromkeys(numbers))[:_NEAR]]
        return [{"device": device.name, "tag": device.kks} for device in near] + rows

    def _found(self, text: str) -> list:
        if "|" in text:
            parts = (text.lstrip("#").split("|", 2) + ["", ""])[:3]
            signal = self.table.at(self.table.file(parts[0]), parts[1], parts[2]) if parts[1].isdigit() else None
            if signal is None:
                raise LookupError("nothing stands at %r: give all of an address, <file>|<sheet>|<net>" % text)
            return [signal]
        tag = kks.norm(text) if kks.search_globs(text) else ""
        if tag:
            units = [tag] if tag[:2] in kks.UNITS else [unit + tag for unit in kks.UNITS]
            for unit in units:
                found = self.table.devices(unit) or list(dict.fromkeys(s for *_name, s in self.table.tagged(unit)))
                if found:
                    return found
        return (self.table.device_named(text) or self.table.named(text)[:1] or self.table.named(text.upper())[:1]
                or self.table.titled(text)[:1] or self.table.titled(text.upper())[:1]
                or [self.table.device(number) for number, name in self.table.device_names().items()
                    if _letters(name) == _letters(text) != ""])      # "M-BFP" is MBFP

    def _signal(self, text: str) -> int:
        thing = self.things(text)[0]
        if isinstance(thing, Device):
            raise LookupError("%s is a device: name one of its signals, or say \"%s=stopped\" (tripped, running, opened, closed)"
                              % (thing.name or thing.kks, text.strip()))
        return thing

    # ── about ──
    def about(self, text: str, rows: int = ROWS) -> str:
        out, told = [], set()
        for part in filter(None, map(str.strip, text.split(";"))):
            things = self.things(part)
            if len(things) > 3:
                out.append("%s stands for %d things: %s" % (part, len(things), "; ".join(
                    self._called(thing) for thing in things[:40])))
                things = []
            for thing in things:
                number = "device %d" % thing.id if isinstance(thing, Device) else thing
                if number not in told:
                    told.add(number)
                    out.append(self._about(thing, rows, part))
        return self._told_apart("\n\n".join(out))

    def _told_apart(self, text: str) -> str:
        """The marks left behind the names, for a signal whose name another one in the same
        answer bears as well: its sheet, or "#03", its net, where both are made on one sheet.
        Such a one has its whole address where its own line begins."""
        known: dict = {}
        for _head, signal in _MARK.findall(text):
            known.setdefault(self.words.name(int(signal)), set()).add(int(signal))
        places, addresses = {}, {}
        for signals in known.values():
            for signal in signals if len(signals) > 1 else ():
                found = self.table.signal(signal)
                if sum(self.table.signal(s).sheet == found.sheet for s in signals) == 1:
                    places[signal] = " @" + found.sheet
                else:
                    places[signal], addresses[signal] = " #" + found.net, " " + self._address(signal)
        return _MARK.sub(lambda mark: (addresses if mark.group(1) else places).get(int(mark.group(2)), ""), text)

    def _called(self, thing) -> str:
        return "%s %s" % (thing.name, thing.kks) if isinstance(thing, Device) else self.words.name(thing)

    def _about(self, thing, rows: int, asked_as: str) -> str:
        if isinstance(thing, Device):
            card = self.words.device_card(thing)
            head = "%s  %s %s  @%s" % (card.title, thing.kind, thing.kks, card.sheet)
            asked, twins = [group.signal for group in card.groups if group.signal >= 0], self._twins(thing)
        else:
            card, found, twins = self.words.card(thing), self.table.signal(thing), ""
            head = "%s  @%s  %s" % (card.title, card.sheet, self._address(thing))
            asked = [thing] if found.logic else []
            named = self.table.named(asked_as)
            if self.table.never_moves(thing) and thing in named:       # called by whoever else reads that place
                head = "%s  @%s  %s" % (" ".join(asked_as.split()), card.sheet, self._address(thing))
            others = [s for s in named if s != thing]
            if others:
                head += "\nOthers of this name: " + "; ".join(map(self._other, others[:_OTHERS])) + (
                    "; and %d more" % (len(others) - _OTHERS) if len(others) > _OTHERS else "")
        lines = [head, *self._groups(card, rows), *self._behind(asked, set(asked))]
        return "\n".join(lines + ([twins] if twins else []))

    def _address(self, signal: int) -> str:
        found = self.table.signal(signal)
        return "#%s|%d|%s" % (found.file.split()[0], found.sheet_id, found.net)

    def _other(self, signal: int) -> str:
        """Another signal of the name asked for, with what tells whether it is the one meant."""
        item, brings = self._made(signal), len(self.table.brings(signal, 1))
        return "@%s %s (%s, brings about %s)" % (
            self.table.signal(signal).sheet, self._address(signal),
            "made of %d signals" % len(lc.signals(item)) if item != lc.Is(signal, 1) else self._source(signal).lower(),
            brings or "nothing by itself")

    def _groups(self, card: Card, rows: int) -> list:
        lines = []
        for group in card.groups:
            how = " (%s)" % group.how if group.how and len(group.rows) > 1 else ""
            if len(group.rows) == 1:
                lines.append("%s: %s" % (group.title, self._row(group.rows[0])))
                continue
            most = min(rows, _TAKEN) if group.title == logic_compare.TAKEN else rows
            lines.append("%s%s:" % (group.title, how))
            lines += ["- " + self._row(row) for row in group.rows[:most]]
            left = len(group.rows) + group.more - most
            if left > 0:
                lines.append("- … and %d more" % left)
        return lines

    def _row(self, row, behind: bool = False) -> str:
        """A row for reading: "CEP A F-STP = 1 after 5 s [stops CEP A]  @TSQ_A 155-17". One
        of those `behind` ends without its sheets: each signal there has a line of its own,
        but for a limit, which has its sheet beside it."""
        said, named = [], [bit.signal for bit in row.bits if bit.signal >= 0]
        for i, bit in enumerate(row.bits):
            if bit.note:
                last = row.bits[i - 1].signal if i else -1
                there = ", @" + self.table.signal(last).sheet if behind and last >= 0 else ""
                said.append(" [%s%s]" % (bit.text.strip(), there))
                continue
            said.append("'%s'" % bit.text if bit.signal >= 0 and _JOINING.search(bit.text) else bit.text)
            if bit.signal >= 0:
                if bit.text.startswith("unnamed signal"):
                    said.append(" " + self._address(bit.signal))
                elif len(named) > 1 or behind:
                    said.append(_mark(bit.signal))
            if not i and type(row.value) is int:
                said.append(" = %d" % row.value)
        return "".join(said) + ("  @" + places(row.sheets) if row.sheets and not behind else "")

    def _behind(self, asked: list, told: set) -> list:
        """What makes the signals the conditions name, on for some steps, one line each; what
        comes from the plant or from a button is listed by where it comes from."""
        table, lines, outside, left = self.table, [], {}, []
        edge = [s for signal in asked if self.words.contact(signal) is None for s in lc.signals(table.when(signal))]
        for level in range(_LEVELS):
            coming, edge = [], list(dict.fromkeys(edge))
            for signal in edge:                  # it may grow by the way
                if signal in told:
                    continue
                told.add(signal)
                found = table.signal(signal)
                if not found.logic or table.limit(signal) or self.words.gist(signal):
                    continue
                item, name = table.when(signal), self.words.name(signal)
                if item == lc.Is(signal, 1):
                    outside.setdefault(self._source(signal), []).append(name)
                    continue
                contact = self.words.contact(signal)
                if contact is not None:
                    outside.setdefault(self._source(contact), []).append(name)
                    continue
                other = self.words.name(item.signal) if isinstance(item, lc.Is) else ""
                if other and name in (other, "NOT " + other):
                    edge.append(item.signal)     # a contact read the other way round
                    continue
                if len(lines) >= BEHIND:
                    left.append(name + _mark(signal))
                    continue
                said = self._row(self.words.row(item), behind=True)
                if len(said) > _LONG:
                    said = "%d conditions: ask about it" % len(lc.signals(item))
                else:
                    coming += lc.signals(item)
                off = [self._row(row, behind=True) for row in self.words.switched(signal)]
                if off:
                    said += "; switched off: " + ("; ".join(off) if sum(map(len, off)) < _LONG
                                                  else "%d parts of it, ask about it" % len(off))
                lines.append("- %s @%s%s = %s" % (name, found.sheet, _mark(signal, True), said))
            edge = coming
        out = ["Behind these:", *lines] if lines else []
        out += ["%s: %s" % (source, "; ".join(dict.fromkeys(names))) for source, names in outside.items()]
        left += [self.words.name(s) + _mark(s) for s in dict.fromkeys(edge) if s not in told and table.signal(s).logic
                 and not table.limit(s) and not self.words.gist(s) and table.when(s) != lc.Is(s, 1)]
        if left:
            out.append("Not read on: %s" % "; ".join(dict.fromkeys(left[:12])) + (
                " and %d more" % (len(left) - 12) if len(left) > 12 else ""))
        return out

    def _made(self, signal: int):
        """The condition of a signal, opened once more when it only passes another on."""
        item = self.table.when(signal)
        return self.table.when(item.signal) if isinstance(item, lc.Is) and item.signal != signal else item

    def _source(self, signal: int) -> str:
        return _SOURCES.get(self.words.origin_of(signal), "From outside these databases")

    def _twins(self, device: Device) -> str:
        same, other = self.table.twins(device)
        said = ["Its commands are the same logic, case by case, as those of " + ", ".join(same)] if same else []
        said += ["The commands of %s differ: `compare` shows where" % ", ".join(other)] if other else []
        return ". ".join(said)

    # ── what if ──
    def supposed(self, facts: str, given: str = "") -> Follows:
        """What follows when `facts` come together; `given` is so before them and stays so."""
        come, before, typed = self._facts(facts)
        stays, _before, typed_too = self._facts(given) if given else ({}, {}, {})
        if not come:
            raise LookupError("say what comes: \"NAME=1; NAME=0; MWD=430; CEP A=stopped\"")
        (come, before), (stays, _before) = self.words.as_told(come, before), self.words.as_told(stays, {})
        stages = self.table.course(come, stays, before)
        certain = {(effect.signal, effect.value) for stage in stages for effect in stage.effects}
        taken, left_out = self._taken({**typed_too, **typed}, {**stays, **come}, certain)
        return Follows(taken, left_out, [(stage.devices, self.words.follows(stage.effects, come)) for stage in stages],
                       self.words.expected(stages), [row for row in self.words.partly(come, stays, before)
                                                     if (row.bits[0].signal, row.value) not in certain])

    def taken_as(self, fact: str) -> tuple:
        """({signal: value}, what was made of the name typed) of one fact, "CEP A=stopped" or
        "MWD=430", wherever else it then has to be so too."""
        come, before, typed = self._facts(fact)
        come, _before = self.words.as_told(come, before)
        return come, self._taken(typed, come, set())[0].removeprefix("Taken as: ")

    def what_if(self, facts: str, given: str = "", rows: int = ROWS) -> str:
        """`supposed` as text."""
        return self.follows(self.supposed(facts, given), rows)

    def follows(self, found: Follows, rows: int = ROWS) -> str:
        lines, lists = [found.taken] if found.taken else [], []
        for devices, told in found.stages:
            there = ["%s %s" % one for one in devices]
            lists.append(("Once this has happened: %s%s" % (", ".join(there[:12]), " and %d more" % (
                len(there) - 12) if len(there) > 12 else "") if there else "For certain:", told))
        lists += [(title + ":", told) for title, told in ((EXPECTED, found.expected), (PARTLY, found.partly)) if told]
        for title, told in lists:
            lines += [title, *("- " + self._row(row) for row in told[:rows])]
            if len(told) > rows:
                lines.append("- … and %d more" % (len(told) - rows))
            if not told:
                lines.append("- nothing that has a name")
        return self._told_apart("\n".join(lines))

    def _taken(self, typed: dict, facts: dict, follow: set) -> tuple:
        """The facts as they were understood, where the name typed does not settle it: of a
        figure the signal and its unit, since a measurement goes by the name in the logic, by
        the one on the operator's screen and by its tag, and not always in one unit, and the
        transmitters taken to read the same; of a contact, what it says of its device; and
        every other signal of that name that would do something and does not `follow`. With
        whether there is such another one."""
        said, left_out = [], False
        for signal, name in typed.items():
            found, value, called = self.table.signal(signal), facts[signal], self.words.name(signal)
            state = self.table.says(signal, value)[0] if found.logic else ""
            named = self.table.named(name) + ([] if found.logic else self.table.named(called))
            others = [s for s in dict.fromkeys(named) if s not in facts and (s, value) not in follow and (
                self.table.brings(s, value) if found.logic else self.table.bounds(s))]
            left_out |= bool(others)
            if found.logic and not others and not state:
                continue
            units = Counter() if found.logic else Counter(
                limit.unit for limit in self.table.bounds(signal) if limit.unit not in ("", "-"))
            said_too = " " + units.most_common(1)[0][0] if units else ", " + state if state else ""
            read_by = "" if found.logic else self.words.read_by(signal, facts, name)
            said_too += ", read so by " + read_by if read_by else ""
            left = ", ".join("%s@%s %s" % (
                "" if self.words.name(s) == called else "%s " % self.words.name(s),
                self.table.signal(s).sheet, self._address(s)) for s in others[:_TAKEN])
            said.append("%s = %s%s%s" % (called, figure(value), said_too,
                        " @%s (left out, of the same name: %s%s)" % (
                            found.sheet, left, " and %d more" % (len(others) - _TAKEN)
                            if len(others) > _TAKEN else "") if others else ""))
        return "Taken as: " + "; ".join(said) if said else "", left_out

    def _facts(self, text: str) -> tuple:
        """({signal: value}, {signal: what it was before}, {signal: the name typed for it}) of
        "A=1; B=0; MWD=480->430; CEP A=stopped". A contact of a device named by its name stands
        for the device; one named by its address for that contact alone. "CEP A=tripped": stopped,
        and not by the operator, which is when its block calls for the pump in reserve."""
        facts, before, typed, along = {}, {}, {}, {}
        for part in filter(None, map(str.strip, text.split(";"))):
            name, _, value = part.rpartition("=")
            value = value.strip().lower()
            if not name:
                raise LookupError("%r says no value: write NAME=1, NAME=0, NAME=430 or DEVICE=stopped" % part)
            if value in _STATES:
                contacts, trips, state = {}, {}, _STATES[value]
                for device in self.things(name):        # two valves may bear one name
                    if isinstance(device, Device):
                        contacts.update(self.table.contacts(
                            device, _OF_A_BREAKER.get(state, state) if device.kind == "breaker" else state))
                        if value == "tripped" and value in device.outputs:     # it ran, and nobody stopped it
                            trips[device.outputs[value]] = 1
                if not contacts:
                    raise LookupError("%s has no contact that says %r" % (name.strip(), value))
                facts.update({**contacts, **trips})
                continue
            signal, figures = self._signal(name), _AT.split(value)
            try:
                figures = [float(figure) for figure in figures]
            except ValueError:
                raise LookupError("%r is no value: write 1, 0, a figure, or \"480->430\"" % value) from None
            if self.table.signal(signal).logic:
                if any(figure not in (0, 1) for figure in figures):
                    raise LookupError("%s is on or off: 1 or 0" % self.words.name(signal))
                figures = [int(figure) for figure in figures]
                same = self.table.named(name, figures[-1])       # its namesakes, the one that does most so first
                if signal in same:
                    signal = next((s for s in same if self.table.says(s, figures[-1])[1]), same[0])
            if self.table.never_moves(signal) and self.table.fixed[signal] != figures[-1]:
                raise LookupError("%s is always %s in this DCS (%s), so nothing follows from taking it as %s" % (
                    name.strip(), figure(self.table.fixed[signal]), self.words.held_by(signal), figure(figures[-1])))
            facts[signal], same = figures[-1], ()
            if "|" not in name:
                typed[signal] = " ".join(name.split())
                if self.table.signal(signal).logic:
                    along.update(self.table.says(signal, figures[-1])[1])
                else:
                    same = self.table.numbered(typed[signal])
                    along.update(dict.fromkeys(same, figures[-1]))
            if len(figures) > 1:
                before.update(dict.fromkeys((signal, *same), figures[0]))
        return {**along, **facts}, before, typed

    # ── compare ──
    def compare(self, one: str, two: str, rows: int = ROWS) -> str:
        """`compared` as text."""
        return self.text(self.compared(one, two), rows)

    def text(self, card: Card, rows: int = ROWS) -> str:
        return self._told_apart("\n".join([card.title, *self._groups(card, rows)]))

    def compared(self, one: str, two: str) -> Card:
        """Two devices or two signals; or one of them against a proposal, a line with its
        signals in [brackets]."""
        if "[" in two:
            return self._proposal(one, two)
        if _JOINING.search(" %s " % two) and not self._found(two):
            raise LookupError("a proposal has each of its signals in [brackets]: "
                              "\"[CEP A TEMP HI HI] OR [CONDR HTWL LVL LO LO] for 3 s\"")
        # "CEP A: stops" stands for all that CEP A is told
        a, b = (self.things(name if self._found(name) else name.partition(":")[0])[0] for name in (one, two))
        if isinstance(a, Device) != isinstance(b, Device):
            raise LookupError("compare two devices or two signals, not one of each")
        return logic_compare.twins(self.words, a, b)

    def _proposal(self, target: str, line: str) -> Card:
        name, _, title = target.partition(":")
        thing = self.things(name)[0]
        if isinstance(thing, Device):
            title, logic = logic_compare.command(self.table, thing, title)
            title = "%s: %s" % (thing.name or thing.kks, title)
        else:
            title, logic = self.words.name(thing), self.table.when(thing)
        return logic_compare.proposal(self.words, title, logic, logic_compare.read(line, self._signal))
