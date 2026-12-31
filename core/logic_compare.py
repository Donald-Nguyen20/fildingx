"""core/logic_compare.py — where two logics differ: a device and its twin, or a proposal and
what the DCS does.

Each side becomes one binary number with a bit for every combination of its signals
(core/logic_conditions.py, `cases`): 8 signals make 256 bits. Equal numbers are the same
logic however it is drawn, and the bits that differ are the situations to look at. What such
a number leaves out is compared beside it: delays, what ends a memory, limits.

    twins(a, b)                CEP A against CEP B, command by command, then the logic behind
                               the signals they do not share: a limit set to another figure
                               stands there
    proposal(signal, item)     the logic of a signal against an expression somebody proposes

`read` turns the line a proposal is written in into an expression:

    [CEP A TEMP HI HI] OR [CONDR HTWL LVL LO LO] OR ([CEP A OTL VLV CLS] AND NOT [CEP A RUN]) for 5 s

Signals are matched by name: what the two device names do not share ("A", "B") is swapped in
the names of the signals. Those taken for the same though they are spelled otherwise are
told. Qt-free.
"""
from __future__ import annotations

import difflib
import re
from collections import deque

from core import logic_conditions as lc
from core import logic_devices
from core.logic_lookup import Device
from core.logic_words import LASTS, LIMIT, Bit, Card, Group, Row, Words, seconds

MOST = 16                            # signals of which every combination is compared
_DEEP = 400                          # pairs of signals followed behind two devices
TAKEN = "Taken as the same signal"      # the group that lists those
SAME, COMPARED, BEHIND = "The same on both", "Compared", "Behind "      # what others are called, or begin with
_ALIKE = 0.8                         # names this similar are the same signal, when nothing fits better
_WORD = re.compile(r"[A-Za-z0-9]+")
_LETTERED = re.compile(r"(\d*)([A-Z])(\d*)$")          # "A", "1A", "A4"


class Refused(ValueError):
    """The line of a proposal cannot be read; the text says why."""


class UnknownName(Refused):
    def __init__(self, name: str):
        super().__init__("no signal is called %r" % name)
        self.name = name


# ── the line a proposal is written in ────────────────────────────────────────

_TOKEN = re.compile(r"\s*(?:\[([^\]]+)\]|([(),])|(AND|OR|NOT)\b|for\s+(\d+(?:\.\d+)?)\s*(s|sec|min)\b"
                    r"|(\d)\s+of\s+\d\b:?)", re.I)


def read(text: str, find) -> object:
    """The expression a line says. `find(name)` gives the number of the signal of that name,
    or None."""
    tokens, at = [], 0
    text = text.strip()
    while at < len(text):
        m = _TOKEN.match(text, at)
        if not m:
            raise Refused("cannot read %r: write each signal in [brackets], joined by AND, OR, NOT, "
                          "( ), \"for 5 s\" or \"2 of 3 ([a], [b], [c])\"" % text[at:at + 40])
        name, mark, word, time, unit, count = m.groups()
        tokens.append(("name", " ".join(name.split())) if name else (mark, None) if mark else
                      (word.upper(), None) if word else ("for", float(time) * (60 if unit.lower() == "min" else 1))
                      if time else ("of", int(count)))
        at = m.end()

    def taken(*kinds) -> bool:
        return bool(tokens) and tokens[0][0] in kinds

    def some() -> object:
        parts = [every()]
        while taken("OR"):
            tokens.pop(0)
            parts.append(every())
        return lc.joined(lc.Any, parts)

    def every() -> object:
        parts = [one()]
        while taken("AND"):
            tokens.pop(0)
            parts.append(one())
        return lc.joined(lc.All, parts)

    def one() -> object:
        if taken("NOT"):
            tokens.pop(0)
            return lc.opposite(one())
        if taken("of"):
            count = tokens.pop(0)[1]
            item = lc._some(count, brackets(True))
        elif taken("("):
            item = brackets(False)[0]
        elif taken("name"):
            name = tokens.pop(0)[1]
            signal = find(name)
            if signal is None:
                raise UnknownName(name)
            item = lc.Is(signal, 1)
        else:
            raise Refused("a signal in [brackets] is missing%s"
                          % (" before %r" % tokens[0][0] if tokens else " at the end"))
        while taken("for"):
            item = lc.Lasting(item, tokens.pop(0)[1], lc.FOR)
        return item

    def brackets(many: bool) -> list:
        if not taken("("):
            raise Refused("write \"2 of 3 ([a], [b], [c])\"")
        tokens.pop(0)
        items = [some()]
        while many and taken(","):
            tokens.pop(0)
            items.append(some())
        if not taken(")"):
            raise Refused("a ) is missing")
        tokens.pop(0)
        return items

    item = some()
    if tokens:
        raise Refused("nothing joins the part from %r on" % (tokens[0][1] or tokens[0][0]))
    return item


# ── situations ───────────────────────────────────────────────────────────────

def situations(bits: int, order: list, most: int = 6) -> list:
    """[{signal: value}, …]: few short conditions that together say in which cases `bits` is
    1, each as short as it can be. More than `most` are cut."""
    ones, whole = lc.columns(order)

    def covered(cube: dict) -> int:
        out = whole
        for signal, value in cube.items():
            out &= ones[signal] if value else whole & ~ones[signal]
        return out

    found, left = [], bits
    while left and len(found) < most:
        case = (left & -left).bit_length() - 1
        cube = {signal: case >> i & 1 for i, signal in enumerate(order)}
        for signal in sorted(order, key=lambda s: cube[s]):         # what is absent goes first
            shorter = {s: v for s, v in cube.items() if s != signal}
            if not covered(shorter) & ~bits:
                cube = shorter
        found.append(cube)
        left &= ~covered(cube)
    return found


# ── two expressions ──────────────────────────────────────────────────────────

class _Sides:
    """Compares expressions of two sides. `same` {signal of the second: signal of the first}
    says which are one and the same thing."""

    def __init__(self, words: Words, first: str, second: str, same: dict):
        self.words, self.names, self.same = words, (first, second), same

    def groups(self, title: str, a, b) -> list:
        """What differs between `a` and `b`, the second in its own signals; [] when nothing."""
        out = []
        if isinstance(a, lc.Held) and isinstance(b, lc.Held):
            out += self.groups(title, a.since, b.since)
            out += self.groups(title + ", held until", a.until, b.until)
            if not out and a.first != b.first:
                out.append(Group("%s: when it is set and ended at once" % title, (
                    Row((Bit("%s stays on, %s goes off" % (self.names if a.first else self.names[::-1])),)),)))
            return out
        only_a, only_b, times = self._parts(a, b)
        for name, parts in zip(self.names, (only_a, only_b)):
            if parts and parts != [lc.NEVER]:
                out.append(Group("%s: only %s" % (title, name), tuple(self.words.row(part) for part in parts)))
        if times:
            out.append(Group("%s: other times" % title, tuple(times)))
        return out

    def _parts(self, a, b) -> tuple:
        """(parts only the first has, parts only the second has, rows of differing times)."""
        if type(a) is type(b) and isinstance(a, (lc.All, lc.Any, lc.Some)) \
                and (not isinstance(a, lc.Some) or a.count == b.count):
            mine, theirs, times = list(a.items), list(b.items), []
            for part in a.items:
                twin = next((other for other in theirs if self.equal(part, other)), None)
                if twin is not None:
                    mine.remove(part)
                    theirs.remove(twin)
                    times += self.times(part, twin)
            if len(mine) == len(theirs) == 1 and (len(a.items) > 1 or len(b.items) > 1):
                deeper = self._parts(mine[0], theirs[0])
                return deeper[0], deeper[1], times + deeper[2]
            if self.equal(a, b):                     # drawn otherwise, the same logic
                return [], [], times
            return mine, theirs, times
        if self.equal(a, b):
            return [], [], self.times(a, b)
        if isinstance(a, lc.Lasting) and isinstance(b, lc.Lasting) and a.how == b.how:
            return self._parts(a.item, b.item)
        return [a], [b], []

    def equal(self, a, b) -> bool:
        """The same in every case, times aside."""
        b = renamed(b, self.same)
        if a == b:
            return True
        order = lc.signals(a)
        if set(order) != set(lc.signals(b)):
            order += [s for s in lc.signals(b) if s not in order]
        return len(order) <= MOST and lc.cases(a, order) == lc.cases(b, order) \
            and self._ends(a, order) == self._ends(b, order)

    @staticmethod
    def _ends(item, order: list) -> list:
        """What ends each memory inside, as numbers: `cases` knows only what sets it."""
        return sorted((lc.cases(p.since, order), lc.cases(p.until, order), p.first)
                      for p in lc.parts(item) if isinstance(p, lc.Held))

    def times(self, a, b) -> list:
        """Rows for the delays in which two otherwise equal parts differ."""
        other = renamed(b, self.same)
        order = list(dict.fromkeys(lc.signals(a) + lc.signals(other)))
        if len(order) > MOST:
            return []
        mine, theirs = self._delays(a, order), self._delays(other, order)
        rows = []
        for key in dict.fromkeys([*mine, *theirs]):
            (item, one), (twin, two) = mine.get(key, (None, "")), theirs.get(key, (None, ""))
            if one != two:
                row = self.words.row(item if item is not None else twin)
                said = "%s: %s, %s: %s" % (self.names[0], one or "at once", self.names[1], two or "at once")
                rows.append(row._replace(bits=(*row.bits, Bit("  " + said, note=LIMIT))))
        return rows

    @staticmethod
    def _delays(item, order: list) -> dict:
        """{the cases of a part: (the part, "for 5 s")} of each part that has to last."""
        found: dict = {}
        for part in lc.parts(item):
            if isinstance(part, lc.Lasting):
                how = lc.opposite(part).how if lc.is_off(part) else part.how
                found[lc.cases(part.item, order), how in lc.PULSES] = (
                    part.item, LASTS[how].strip(", ") % seconds(part.seconds))
        return found


def renamed(item, same: dict):
    """The expression in the other side's signals."""
    if isinstance(item, (lc.Is, lc.Cut)):
        return item._replace(signal=same.get(item.signal, item.signal))
    if isinstance(item, (lc.All, lc.Any, lc.Some)):
        return item._replace(items=tuple(renamed(p, same) for p in item.items))
    if isinstance(item, lc.Lasting):
        return item._replace(item=renamed(item.item, same))
    if isinstance(item, lc.Held):
        return item._replace(since=renamed(item.since, same), until=renamed(item.until, same))
    return item


# ── two devices ──────────────────────────────────────────────────────────────

class _Matching:
    """Which signal of the second device is which of the first."""

    def __init__(self, words: Words, first: str, second: str):
        self.words = words
        a, b = _WORD.findall(first.upper()), _WORD.findall(second.upper())
        self.swap = {}
        for kind, i, j, k, l in difflib.SequenceMatcher(None, a, b, False).get_opcodes():
            if kind == "replace" and j - i == l - k:
                for x, y in zip(a[i:j], b[k:l]):
                    self.swap[x], self.swap[y] = y, x
        self.same: dict = {}                 # second -> first
        self.taken: list = []                # [(first, second)] matched though spelled otherwise

    def of_devices(self, a, b) -> None:
        """What comes back from the two devices is matched by the pin, whatever it is called;
        and the other way round, for each may watch the other."""
        commands = {pin for role in logic_devices.ROLES.values() for pin, _title in role}
        for pin in [*a.pins, *a.outputs]:
            one, two = a.pins.get(pin, (a.outputs.get(pin),))[0], b.pins.get(pin, (b.outputs.get(pin),))[0]
            if pin not in commands and None not in (one, two) and one != two:
                self.same.setdefault(two, one)
                self.same.setdefault(one, two)

    def turned(self, text: str) -> str:
        """A name as the other device would have it; "BNR A4. 5" goes with "PULV A"."""
        def turn(m) -> str:
            word = m.group(0).upper()
            before, letter, after = _LETTERED.match(word).groups() if _LETTERED.match(word) else ("", "", "")
            swapped = self.swap.get(letter, "")
            return self.swap.get(word) or (before + swapped + after if len(swapped) == 1 else m.group(0))
        return _WORD.sub(turn, text)

    def match(self, mine: list, theirs: list) -> list:
        """Pairs up two lists of signals: [(first, second), …]."""
        table = self.words.table
        found = [(self.same[s], s) for s in theirs if s in self.same]
        left = [s for s in theirs if s not in self.same]
        free = [s for s in mine if s not in {a for a, _b in found}]

        def pair(a: int, b: int) -> None:
            self.same[b] = a
            left.remove(b)
            free.remove(a)
            found.append((a, b))

        called = {s: self._key(s) for s in {*left, *free}}
        for b in list(left):                 # by name, the letters swapped
            wanted = _plain(self.turned(called[b]))
            a = next((s for s in free if _plain(called[s]) == wanted), None)
            if a is not None:
                pair(a, b)
        for b in list(left):                 # one signal both use, whose name says neither
            if b in free and (self.turned(called[b]) == called[b] or not table.named(self.turned(called[b]))):
                pair(b, b)
        close = sorted(((difflib.SequenceMatcher(None, _plain(called[a]), _plain(self.turned(called[b])), False).ratio(),
                         a, b) for b in left for a in free), reverse=True)
        for alike, a, b in close:            # spelled a little otherwise
            if alike >= _ALIKE and a in free and b in left and a != b:
                pair(a, b)
                self.taken.append((a, b))
        return found

    def _key(self, signal: int) -> str:
        """A signal by its name; an unnamed level by the measurement and the side of its limit."""
        found = self.words.table.signal(signal)
        level = None if found.name else self.words.table.limit(signal)
        return "%s %s" % (self.words.source(level[1]), level[0].side) if level else self.words.name(signal)


def _plain(text: str) -> str:
    return "".join(_WORD.findall(text)).upper()


def twins(words: Words, a, b) -> Card:
    """Two devices, command by command, or two signals, and the logic behind what they do
    not share."""
    devices = isinstance(a, Device)
    first, second = (a.name or a.kks, b.name or b.kks) if devices else (words.name(a), words.name(b))
    matching = _Matching(words, first, second)
    if first == second:
        first, second = (a.kks, b.kks) if devices else (words.table.signal(s).sheet for s in (a, b))
    if devices:
        matching.of_devices(a, b)
    sides = _Sides(words, first, second, matching.same)
    table, groups, alike, limits = words.table, [], [], []
    todo, seen = deque(), set()

    def compare(title: str, one, two) -> None:
        todo.extend(p for p in matching.match(lc.signals(one), lc.signals(two)) if p[0] != p[1])
        found = sides.groups(title, one, two)
        groups.extend(found)
        if not found and title in titles:
            alike.append(title)

    roles = {**dict(logic_devices.ROLES[a.kind]), **dict(logic_devices.ROLES[b.kind])} if devices else {}
    titles = {*roles.values(), "Is 1 when"}
    if not devices:
        compare("Is 1 when", table.when(a), table.when(b))
    for pin, title in roles.items():
        one, two = (_command(table, device, pin) for device in (a, b))
        if one != lc.NEVER or two != lc.NEVER:
            compare(title, one, two)
    while todo and len(seen) < _DEEP:
        pair = todo.popleft()
        if pair in seen or pair[::-1] in seen:       # each may stand in the logic of the other
            continue
        seen.add(pair)
        levels = [table.limit(s) for s in pair]
        if all(levels):
            limits += _limits(words, levels)
            continue
        one, two = (table.when(s) for s in pair)
        if one != lc.Is(pair[0], 1) or two != lc.Is(pair[1], 1):
            compare(BEHIND + "%s / %s" % tuple(words.name(s) for s in pair), one, two)
    if limits:
        groups.append(Group("Other limits", tuple(limits)))
    if alike:
        groups.append(Group(SAME, (Row((Bit("; ".join(dict.fromkeys(alike))),)),)))
    groups.append(Group(COMPARED, (Row((Bit("%s, and %d signals behind them%s" % (
        "the commands" if devices else "the two conditions", len(seen), "; there are more" if todo else "")),)),)))
    taken: list = []
    for x, y in matching.taken:              # "valve A is valve B" and the other way round is one thing
        if (y, x) not in taken and (table.signal(x).name or table.signal(y).name):
            taken.append((x, y))
    if taken:
        groups.append(Group(TAKEN, tuple(
            Row((Bit(words.name(x), x), Bit(" = "), Bit(words.name(y), y)), (table.signal(x).sheet, table.signal(y).sheet))
            for x, y in taken)))
    return Card("%s and %s" % (first, second), "", -1, tuple(groups))


def command_pins(table, device: Device, title: str = "") -> tuple:
    """(title, its pins) of one thing a device is told: "stops" is the first of "Stops when",
    and "starts" is "In Auto, starts when" of a pump that nothing else starts; its first
    command when none is named."""
    wanted = title.lower().strip().removeprefix("also ").removesuffix(" when").removesuffix(" while").strip()
    pins: dict = {}
    for pin, its_title in logic_devices.ROLES[device.kind]:
        if _command(table, device, pin) != lc.NEVER:
            pins.setdefault(its_title, []).append(pin)
    said = {its_title: its_title.lower().rpartition(" ")[0] for its_title in pins}
    for its_title in pins:
        if wanted in ("", said[its_title]) or said[its_title].endswith(", " + wanted) and wanted not in said.values():
            return its_title, pins[its_title]
    raise Refused("%s has no command %r, only: %s" % (device.name or device.kks, title.strip(), "; ".join(pins)))


def command(table, device: Device, title: str = ""):
    """(title, expression) of what a device is told by all the pins of that title."""
    title, pins = command_pins(table, device, title)
    return title, lc.joined(lc.Any, [_command(table, device, pin) for pin in pins])


def _command(table, device, pin: str):
    if pin not in device.pins:
        return lc.NEVER
    signal, inverted = device.pins[pin]
    return table.when(signal, 0 if inverted else 1)


def _limits(words: Words, levels: list) -> list:
    """[the row of two limits that are not set alike]"""
    said = [words.limit(limit) for limit, _source in levels]
    if said[0] == said[1]:
        return []
    (_one, a), (_two, b) = levels
    return [Row((Bit(words.source(a), a), Bit(" " + said[0], note=LIMIT), Bit("  /  "),
                 Bit(words.source(b), b), Bit(" " + said[1], note=LIMIT)))]


# ── a proposal ───────────────────────────────────────────────────────────────

def proposal(words: Words, title: str, logic, wanted) -> Card:
    """The logic of a signal or a command against an expression somebody proposes for it."""
    logic, wanted = _on_common_ground(words.table, logic, wanted)
    groups = [Group("The logic", *words.rows(logic)) if not isinstance(logic, lc.Held) else
              Group("The logic", (words.row(logic),)), Group("The proposal", *words.rows(wanted))]
    sides = _Sides(words, "the logic", "the proposal", {})
    order = list(dict.fromkeys(lc.signals(logic) + lc.signals(wanted)))
    if len(order) > MOST:
        groups += sides.groups("Different", logic, wanted) or [_same()]
        return Card(title, "", -1, tuple(groups))
    one, two = lc.cases(logic, order), lc.cases(wanted, order)
    count = 0
    for said, bits in (("The proposal acts, the logic does not", two & ~one),
                       ("The logic acts, the proposal does not", one & ~two)):
        rows = tuple(_told(words, cube, order, one & two) for cube in situations(bits, order))
        count += bits.bit_count()
        if rows:
            groups.append(Group(said, rows, "any one" if len(rows) > 1 else ""))
    times = _other_times(words, logic, wanted, order, one & two)
    if times:
        groups.append(Group("Both act, but not at the same time", times))
    elif not count:
        times = sides.groups("Different", logic, wanted)
        groups += times
    if isinstance(logic, lc.Held) and not isinstance(wanted, lc.Held):
        groups.append(Group("The logic keeps it until", *words.rows(logic.until)))
    if not count and not times:
        groups.append(_same())
    elif count:
        groups.append(Group(COMPARED, (Row((Bit("%d of the %d cases of these %d signals differ" % (
            count, 1 << len(order), len(order))),)),)))
    return Card(title, "", -1, tuple(groups))


def _other_times(words: Words, logic, wanted, order: list, both: int) -> tuple:
    """Rows of the situations in which both sides act, one of them later: "CEP A OTL VLV CLS
    AND CEP A RUN: the logic after 5 s, the proposal at once"."""
    if len(lc.moments(logic) | lc.moments(wanted)) == 1:
        return ()
    sides = []
    for item in (logic, wanted):             # {seconds: the cases it comes in just then}
        before, came = 0, {}
        for at in sorted(lc.moments(item)):
            now = lc.cases(item, order, at)
            came[at] = now & ~before
            before = now
        sides.append(came)
    at_once = [came.get(0.0, 0) for came in sides]
    rows = []
    for first, a in sides[0].items():
        for second, b in sides[1].items():
            if first != second and a & b & both:
                said = "the logic %s, the proposal %s" % tuple(
                    "after " + seconds(at) if at else "at once" for at in (first, second))
                for cube in situations(a & b & both, order, 3):
                    row = _told(words, cube, order, at_once[0] & at_once[1])
                    rows.append(row._replace(bits=(*row.bits, Bit(": " + said))))
    return tuple(rows)


def _same() -> Group:
    return Group("The same", (Row((Bit("the proposal does what the logic does"),)),))


def _told(words: Words, cube: dict, order: list, both: int) -> Row:
    """A situation in words. A signal that by itself makes both sides act is one of "the
    other causes": it is absent, and need not be named."""
    ones, _whole = lc.columns(order)
    here, others = [], 0
    for signal, value in cube.items():
        if not value and not ones[signal] & ~both:
            others += 1
        else:
            here.append(lc.Is(signal, value))
    here.sort(key=lambda item: -item.value)
    row = words.row(lc.All(tuple(here)) if len(here) > 1 else here[0] if here else lc.ALWAYS)
    return row._replace(bits=(*row.bits, Bit("  with none of the other causes", note=LIMIT))) if others else row


def _on_common_ground(table, a, b) -> tuple:
    """Opens the named signals of one side behind which stands a signal of the other, so that
    "HTWL LVL A LO LO" is not taken for something apart from the 2 of 3 it is one of."""
    for _round in range(8):
        here, there = set(lc.signals(a)), set(lc.signals(b))
        for mine, its, other in ((a, here - there, there - here), (b, there - here, here - there)):
            signal = next((s for s in its if other & _behind(table, s)), None)
            if signal is not None:
                item = table.when(signal)
                a, b = (_opened(mine, signal, item), b) if mine is a else (a, _opened(mine, signal, item))
                break
        else:
            break
    return a, b


def _behind(table, signal: int, steps: int = 3) -> set:
    """The signals some steps behind one."""
    found, edge = set(), {signal}
    for _step in range(steps):
        edge = {s for at in edge for s in lc.signals(table.when(at))} - found - {signal}
        found |= edge
        if len(found) > 200:
            break
    return found


def _opened(item, signal: int, by):
    """The expression with a signal written out."""
    if isinstance(item, lc.Is) and item.signal == signal:
        return by if item.value else lc.opposite(by)
    if isinstance(item, (lc.All, lc.Any)):
        return lc.joined(type(item), [_opened(p, signal, by) for p in item.items])
    if isinstance(item, lc.Some):
        return item._replace(items=tuple(_opened(p, signal, by) for p in item.items))
    if isinstance(item, lc.Lasting):
        return item._replace(item=_opened(item.item, signal, by))
    if isinstance(item, lc.Held):
        return item._replace(since=_opened(item.since, signal, by), until=_opened(item.until, signal, by))
    return item
