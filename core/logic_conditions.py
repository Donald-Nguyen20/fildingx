"""core/logic_conditions.py — "when is this signal 1?", as an expression of named signals.

The number arrays of core/logic_gates.py say how the blocks hang together; people think in
names. `Conditions.when` reads back from a signal, through whatever has no name of its own,
to the first signals that have one, and gives what it finds as an expression:

    Is(signal, value)            a named signal at 1 or at 0, or one that comes from nowhere
    All(items), Any(items)       AND, OR
    Some(2, items)               two out of three
    Lasting(item, seconds, how)  a delay or a pulse, `how` being one of its forms below
    Held(since, until, first)    a memory: on from `since` until `until`; when both are there
                                 it is on (`first` 1) or off (0)

A NOT is pushed down to the signals, an AND inside an AND belongs to it, and what the
constants and switches of the design settle is worked out and gone: a branch ANDed with a
switch at 0 is not there. Nothing else is left out: a "quality bad" that counts is told.

`cases` works such an expression out for every combination of its signals, as one binary
number: the way two logics are compared. Qt-free.
"""
from __future__ import annotations

from typing import NamedTuple

from core import logic_blocks as lb
from core import logic_gates as lg

MOST = 60                            # signals in one expression; past that it is cut
MOST_CASES = 14                      # signals of which every combination is worked out


class Is(NamedTuple):
    signal: int
    value: int


class All(NamedTuple):
    items: tuple


class Any(NamedTuple):
    items: tuple


class Some(NamedTuple):
    count: int
    items: tuple


FOR = "for"                          # once it has lasted that long
AND_AFTER = "and after"              # as long as it lasts and that much longer
AS_IT_COMES = "as it comes"          # that long from the moment it comes, whatever it does then
AT_MOST = "at most"                  # as long as it lasts, but no longer than that
_NOT_AS_IT_COMES, _NOT_AT_MOST = "not as it comes", "not at most"        # the other way round
PULSES = (AS_IT_COMES, AT_MOST, _NOT_AS_IT_COMES, _NOT_AT_MOST)
_OTHER_WAY = {way: other for one, two in ((FOR, AND_AFTER), (AS_IT_COMES, _NOT_AS_IT_COMES), (AT_MOST, _NOT_AT_MOST))
              for way, other in ((one, two), (two, one))}


class Lasting(NamedTuple):
    item: object
    seconds: float                   # logic_gates.NO_TIME when it is set on a wire
    how: str


class Held(NamedTuple):
    since: object
    until: object
    first: int


class Cut(NamedTuple):
    """Where the reading stopped because the expression grew too long."""
    signal: int
    value: int


ALWAYS, NEVER = "always", "never"


def opposite(item):
    """NOT, pushed down to the signals."""
    if item in (ALWAYS, NEVER):
        return NEVER if item == ALWAYS else ALWAYS
    if isinstance(item, (Is, Cut)):
        return item._replace(value=1 - item.value)
    if isinstance(item, (All, Any)):
        return (Any if isinstance(item, All) else All)(tuple(opposite(i) for i in item.items))
    if isinstance(item, Some):
        return Some(len(item.items) + 1 - item.count, tuple(opposite(i) for i in item.items))
    if isinstance(item, Lasting):
        return Lasting(item.item if item.how in PULSES else opposite(item.item), item.seconds, _OTHER_WAY[item.how])
    return Held(item.until, item.since, 1 - item.first)


def joined(kind, items):
    """All or Any of some items, flattened, each said once, constants gone."""
    settles, nothing = (NEVER, ALWAYS) if kind is All else (ALWAYS, NEVER)
    out: list = []
    for item in items:
        if item == settles:
            return settles
        for part in item.items if isinstance(item, kind) else (item,):
            if part != nothing and part not in out:
                out.append(part)
    if any(opposite(part) in out for part in out if isinstance(part, Is)):
        return settles
    out = [part for part in out if not _said_by(part, out, Any if kind is All else All)]
    if kind is All:
        out = _at_most(out)
    return out[0] if len(out) == 1 else kind(tuple(out)) if out else nothing


def is_off(item) -> bool:
    """Whether it is told as what it is not: "NOT (X, a 3 s pulse)"."""
    return isinstance(item, Lasting) and item.how in (_NOT_AS_IT_COMES, _NOT_AT_MOST)


def _at_most(items: list) -> list:
    """X and not (X for 30 min) is X for 30 min at most."""
    for part in items:
        if isinstance(part, Lasting) and part.how == AND_AFTER:
            other = opposite(part.item)
            mine = other.items if isinstance(other, All) else (other,)
            if all(one in items for one in mine):
                return [Lasting(other, part.seconds, AT_MOST),
                        *(one for one in items if one != part and one not in mine)]
    return items


def _said_by(part, others: list, other_kind) -> bool:
    """A or (A and B) is A: the part in brackets adds nothing."""
    return isinstance(part, other_kind) and any(
        other in part.items or (isinstance(other, other_kind) and other != part
                                and set(other.items) < set(part.items)) for other in others)


def _some(count: int, items: list):
    sure = items.count(ALWAYS)
    items = [i for i in items if i not in (ALWAYS, NEVER)]
    count -= sure
    if count <= 0:
        return ALWAYS
    if count > len(items):
        return NEVER
    if count == 1 or count == len(items):
        return joined(Any if count == 1 else All, items)
    return Some(count, tuple(items))


def _with(item, signal: int, value: int):
    """The expression once a signal of it is known; None where time hangs on it."""
    if isinstance(item, (Is, Cut)) and item.signal == signal:
        return ALWAYS if item.value == value else NEVER
    if signal not in signals(item):
        return item
    if isinstance(item, (Lasting, Held)):
        return None
    parts = [_with(part, signal, value) for part in item.items]
    if None in parts:
        return None
    return _some(item.count, parts) if isinstance(item, Some) else joined(type(item), parts)


def _memory(item, signal: int):
    """A signal that is in its own expression keeps itself: OR(start, AND(NOT stop, itself))
    is a memory made of gates, on from `start` until `stop`."""
    since, stays = _with(item, signal, 0), _with(item, signal, 1)
    if since is None or stays is None or since in (NEVER, ALWAYS) or joined(All, [since, opposite(stays)]) != NEVER \
            and not _covers(stays, since):
        return item                          # by a delay, or it turns itself off
    if stays == ALWAYS:
        return Held(since, NEVER, 1)
    if isinstance(stays, Any):               # what sets it need not be said again
        mine = since.items if isinstance(since, Any) else (since,)
        stays = joined(Any, [part for part in stays.items if part not in mine])
    return Held(since, opposite(stays), 1)


def left_of(item, facts: dict):
    """What a condition still needs once `facts` {signal: 1 or 0} come, told of the parts
    they bear on only: of "A or (B and C for 5 s)" with B so, "C for 5 s" is left. None when
    they help it nowhere or rule it out, ALWAYS when nothing more is needed."""
    if item in (ALWAYS, NEVER) or isinstance(item, (Is, Cut)):
        return ALWAYS if item not in (ALWAYS, NEVER) and facts.get(item.signal) == item.value else None
    if isinstance(item, Lasting):
        left = left_of(item.item, facts) if not is_off(item) else None
        if left is None or item.how == AND_AFTER:
            return left
        return Lasting(left, item.seconds, item.how) if item.how == FOR or left != ALWAYS else ALWAYS
    if isinstance(item, Held):
        left = left_of(item.since, facts)
        if left is not None and not item.first:
            left = joined(All, [left, _given(opposite(item.until), facts)])
        return None if left == NEVER else left
    left = [left_of(part, facts) for part in item.items]
    if isinstance(item, Any):
        helped = [part for part in left if part is not None]
        return None if not helped else ALWAYS if ALWAYS in helped else joined(Any, helped)
    if all(part is None for part in left):
        return None
    rest = [_given(part, facts) if known is None else known for part, known in zip(item.items, left)]
    left = _some(item.count, rest) if isinstance(item, Some) else joined(All, rest)
    return None if left == NEVER else left


def _given(item, facts: dict):
    """What is enough of an expression at the moment the facts come, with them put in. A delay
    they start is ALWAYS "for 5 s", a pulse they start ALWAYS "as it comes": what is so once
    5 s have gone by, and what is so in the first 5 s only."""
    if item in (ALWAYS, NEVER) or isinstance(item, (Is, Cut)):
        return item if item in (ALWAYS, NEVER) or item.signal not in facts else \
            ALWAYS if facts[item.signal] == item.value else NEVER
    if isinstance(item, Some):
        return _some(item.count, [_given(part, facts) for part in item.items])
    if isinstance(item, (All, Any)):
        return joined(type(item), [_given(part, facts) for part in item.items])
    if isinstance(item, Held):
        return _memory_given(item, facts)
    inner = _given(item.item, facts)
    if item.how == AND_AFTER and inner == NEVER:     # it was so until now, and goes on for a while
        before = _given(item.item, {signal: 1 - value for signal, value in facts.items()})
        return joined(All, [before, Lasting(ALWAYS, item.seconds, AS_IT_COMES)])
    if item.how == AND_AFTER:
        return inner
    if inner not in (ALWAYS, NEVER):
        return item._replace(item=inner)
    if is_off(item) or item.how == FOR:
        return Lasting(ALWAYS, item.seconds, FOR) if inner == ALWAYS else ALWAYS if is_off(item) else NEVER
    return Lasting(ALWAYS, item.seconds, AS_IT_COMES) if inner == ALWAYS else NEVER


def _memory_given(item, facts: dict):
    """The same of a memory."""
    since, until = _given(item.since, facts), _given(item.until, facts)
    if since == ALWAYS:
        return ALWAYS if item.first else _given(opposite(item.until), facts)
    if until == ALWAYS:
        return since if item.first else NEVER
    if since == NEVER:                       # on from before, or not at all
        return item._replace(until=until)
    return since if until == NEVER else Held(since, until, item.first)


def _covers(wide, narrow) -> bool:
    """Whether `wide` is plainly true whenever `narrow` is."""
    if wide == narrow:
        return True
    if isinstance(narrow, Any):
        return all(_covers(wide, part) for part in narrow.items)
    if isinstance(wide, All):
        return all(_covers(part, narrow) for part in wide.items)
    if isinstance(wide, Any) and any(_covers(part, narrow) for part in wide.items):
        return True
    return isinstance(narrow, All) and any(_covers(wide, part) for part in narrow.items)


def parts(item):
    """The expression and everything inside it, in its order."""
    yield item
    if isinstance(item, (All, Any, Some)):
        for part in item.items:
            yield from parts(part)
    elif isinstance(item, Lasting):
        yield from parts(item.item)
    elif isinstance(item, Held):
        yield from parts(item.since)
        yield from parts(item.until)


def signals(item) -> list:
    """The signals an expression speaks of, in its order, each once."""
    return list(dict.fromkeys(part.signal for part in parts(item) if isinstance(part, (Is, Cut))))


class Conditions:
    """Reads the expressions off a network. `named(signal)` tells whether a signal has a
    name; `fixed` {signal: value} is what the constants and switches settle."""

    def __init__(self, gates: lg.Gates, fixed: dict, named):
        self.g, self.fixed, self.named = gates, fixed, named

    def when(self, signal: int, most: int = MOST):
        """When a signal is 1: through its own block at least, whatever its name. One that
        never moves is told so, but for a digital switch: the engineers can turn that."""
        at = self.g.same[signal]
        if at in self.fixed and not self.is_switch(at):
            return ALWAYS if self.fixed[at] else NEVER
        return _Reading(self, most).opened(at, ())

    def is_switch(self, signal: int) -> bool:
        block = self.g.maker[signal]
        return block >= 0 and self.g.codes[self.g.code[block]] == lb._SWITCH

    def switched_off(self, signal: int) -> list:
        """[(expression, switch)]: what `when` leaves out because of a digital switch the
        engineers set, and the signal of that switch. It is a branch ANDed with one at 0,
        what stands beside one at 1 in an OR, or the side a transfer does not take."""
        g, read, out, seen = self.g, _Reading(self, MOST), [], set()
        first = g.same[signal]
        edge = [first]
        for at in edge:                      # it grows by the way
            if at in seen:
                continue
            seen.add(at)
            block = g.maker[at]
            if at in self.fixed:
                lost = self._lost(at, read, set())
                if lost and at != first and self.named(at):       # it has a name to be told by
                    lost = [(Is(at, 1 - int(bool(self.fixed[at]))), lost[0][1])]
                out += lost
            elif (at == first or not self.named(at)) and block >= 0 and g.outs[g.out_at[block]] == at \
                    and (g.kind[block] != lg.OTHER or self._is_any(block)):
                pins = self._pins(block)
                if g.kind[block] == lg.PICK and pins[0][0] in self.fixed:
                    taken = 1 if bool(self.fixed[pins[0][0]]) != pins[0][1] else 2
                    left, switch = pins[3 - taken], self._switch(pins[0][0], set())
                    if switch is not None and left[0] not in self.fixed:
                        out.append((read.of(*left, ()), switch))
                    pins = [pins[taken]]
                edge += [s for s, _turned in pins]
        return [one for i, one in enumerate(out) if one[0] not in (ALWAYS, NEVER) and one not in out[:i]]

    def _is_any(self, block: int) -> bool:
        return lb.KINDS.get(self.g.codes[self.g.code[block]]) == "any"

    def _pins(self, block: int) -> list:
        g = self.g
        return [(read >> 1, bool(read & 1)) for read in g.ins[g.in_at[block]:g.in_at[block + 1]]]

    def _lost(self, signal: int, read, seen: set) -> list:
        """What a signal that never moves would be made of, but for a switch."""
        g, block = self.g, self.g.maker[signal]
        if signal in seen or block < 0 or g.outs[g.out_at[block]] != signal:
            return []
        seen.add(signal)
        pins, kind = self._pins(block), g.kind[block]
        if kind in (lg.AND, lg.OR) or self._is_any(block):
            settles = [s for s, turned in pins if s in self.fixed and (bool(self.fixed[s]) != turned) == (kind != lg.AND)]
            rest = [pin for pin in pins if pin[0] not in self.fixed]
            if settles and rest:
                switches = [self._switch(s, set()) for s in settles]
                return [] if None in switches else [
                    (joined(All if kind == lg.AND else Any, [read.of(*pin, ()) for pin in rest]), switches[0])]
        return [one for s, _turned in pins if s in self.fixed for one in self._lost(s, read, seen)]

    def _switch(self, signal: int, seen: set):
        """The digital switch that settles a signal; None when it is a plain constant."""
        g, block = self.g, self.g.maker[signal]
        if signal in seen or block < 0:
            return None
        seen.add(signal)
        if self.is_switch(signal):
            return signal
        found = (self._switch(s, seen) for s, _turned in self._pins(block) if s in self.fixed)
        return next((switch for switch in found if switch is not None), None)


class _Reading:
    def __init__(self, conditions: Conditions, most: int):
        self.g, self.fixed, self.named = conditions.g, conditions.fixed, conditions.named
        self.left = most
        self.known: dict = {}                # an unnamed signal read already

    def of(self, signal: int, inverted: bool, inside: tuple):
        """A signal as a block reads it."""
        value = self.fixed.get(signal)
        if value is not None:
            on = bool(value) != inverted
            return ALWAYS if on else NEVER
        if signal in inside or self.named(signal):
            self.left -= 1
            return Is(signal, int(not inverted))
        if self.left <= 0:
            return Cut(signal, int(not inverted))
        found = self.known.get(signal)
        if found is None:
            found = self.opened(signal, inside)
            if not any(s in inside for s in signals(found)):      # else it is so only in here
                self.known[signal] = found
        return opposite(found) if inverted else found

    def opened(self, signal: int, inside: tuple):
        found = self._read(signal, inside)
        return _memory(found, signal) if found != Is(signal, 1) and signal in signals(found) else found

    def _read(self, signal: int, inside: tuple):
        g = self.g
        block = g.maker[signal]
        if block < 0 or g.outs[g.out_at[block]] != signal:
            return self._itself(signal)
        kind, what = g.kind[block], lb.KINDS.get(g.codes[g.code[block]])
        inside = (*inside, signal)

        def pin(i: int):
            read = g.ins[g.in_at[block] + i]
            return self.of(read >> 1, bool(read & 1), inside)

        count = g.in_at[block + 1] - g.in_at[block]
        if kind in (lg.AND, lg.OR) or what == "any":
            return joined(All if kind == lg.AND else Any, [pin(i) for i in range(count)])
        if kind == lg.TWO_OF_THREE:
            return _some(2, [pin(i) for i in range(count)])
        if kind == lg.XOR:
            a, b = pin(0), pin(1)
            return joined(Any, [joined(All, [a, opposite(b)]), joined(All, [opposite(a), b])])
        if kind in lg.LATCHES:               # one with no known winner is told as if reset won
            return self._held(pin(0), pin(1), int(kind == lg.SET_FIRST))
        if kind == lg.PICK:
            side, one, nought = pin(0), pin(1), pin(2)
            if one == nought:
                return one
            return joined(Any, [joined(All, [side, one]), joined(All, [opposite(side), nought])])
        if kind in lg.TIMERS:
            return self._lasting(block, kind, pin(0))
        return self._itself(signal)

    def _itself(self, signal: int):
        """A signal with nothing behind it to read: a comparator, a measurement, a contact."""
        self.left -= 1
        return Is(signal, 1)

    @staticmethod
    def _held(since, until, first: int):
        if since == NEVER:
            return NEVER
        if since == ALWAYS:
            return ALWAYS if first else opposite(until)
        if until == ALWAYS:
            return since if first else NEVER
        return Held(since, until, first)

    def _lasting(self, block: int, kind: int, item):
        if item in (ALWAYS, NEVER):
            return NEVER if kind in lg.PULSES else item
        wait = self.g.wait[block]
        if wait < 0:                         # set on a wire: known when that is a constant
            made = self.g.block(block)
            wait = lb.delay(made, {p: self.fixed.get(s) for p, s, _n in made.ins})
            wait = lg.NO_TIME if wait is None else wait
        how = {lg.ON_DELAY: FOR, lg.OFF_DELAY: AND_AFTER, lg.PULSE_CUT: AT_MOST}.get(kind, AS_IT_COMES)
        if kind == lg.DEAD_TIME or not wait and how in (FOR, AND_AFTER):
            return item
        if isinstance(item, Lasting) and item.how == how and how in (FOR, AND_AFTER):
            return Lasting(item.item, min(item.seconds + wait, lg.NO_TIME), how)
        return Lasting(item, wait, how)


# ── every case ───────────────────────────────────────────────────────────────

def columns(order: list) -> tuple:
    """({signal: its value in every case}, 1 in every case), as `cases` numbers them."""
    count = len(order)
    whole, ones = (1 << (1 << count)) - 1, {}
    for i, signal in enumerate(order):       # 0101…, 0011…, 00001111…: one pattern a signal
        width = 2 << i
        column = ((1 << (1 << i)) - 1) << (1 << i)
        while width < 1 << count:
            column |= column << width
            width *= 2
        ones[signal] = column
    return ones, whole


def cases(item, order: list, by: float = float("inf")) -> int:
    """The expression for every combination of the signals in `order`, as one number: bit k
    is its value in case k, in which signal i is at bit i of k. Time is left out: a delay
    counts as run through, a pulse as standing, a memory as what sets it without what
    resets it, or with it when it is set first. `by` counts only the delays that have run
    through that many seconds after the case came."""
    ones, whole = columns(order)

    def value(part, by: float) -> int:
        if part == ALWAYS:
            return whole
        if part == NEVER:
            return 0
        if isinstance(part, (Is, Cut)):
            return ones[part.signal] if part.value else whole & ~ones[part.signal]
        if isinstance(part, All):
            out = whole
            for p in part.items:
                out &= value(p, by)
            return out
        if isinstance(part, Any):
            out = 0
            for p in part.items:
                out |= value(p, by)
            return out
        if isinstance(part, Some):
            reached = [whole] + [0] * part.count      # reached[n]: at least n of those so far
            for p in part.items:
                v = value(p, by)
                for n in range(part.count, 0, -1):
                    reached[n] |= reached[n - 1] & v
            return reached[part.count]
        if isinstance(part, Lasting):
            if part.how == FOR:
                return value(part.item, by - part.seconds) if by >= part.seconds else 0
            v = value(part.item, by)
            return whole & ~v if is_off(part) else v
        return value(part.since, by) if part.first else value(part.since, by) & ~value(part.until, by)
    return value(item, by)


def moments(item) -> set:
    """The seconds after which an expression may come, counted from what brings it."""
    if isinstance(item, (All, Any, Some)):
        return set().union(*(moments(part) for part in item.items))
    if isinstance(item, Held):
        return moments(item.since)
    if isinstance(item, Lasting):
        return {at + (item.seconds if item.how == FOR else 0.0) for at in moments(item.item)}
    return {0.0}
