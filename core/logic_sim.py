"""core/logic_sim.py — runs the DCS logic: from a plant at rest, then in time.

Two steps over the network of core/logic_net.py:

`rest` works out the state everything is in while nothing moves, from the few facts
that describe it ("both T-BFPs run, load 600 MW, nothing tripped"). It reasons both
ways -- a trip that is not standing means none of its causes is -- because a
description never names more than a handful of the 227,000 signals. What does not
follow stays unknown.

`Run` then lets things happen. Only blocks whose inputs change are worked out again,
in the order the signals flow, so an unknown that stays as it is upsets no memory,
and every change remembers which one brought it about. The devices are not in the
logic: a command that closes a valve makes nothing happen until a `Rule` says what
the valve's contacts do, and when.

A signal can be taken out of the logic's hands: a measurement the user gives, a
signal forced on the screen. What the logic makes of it meanwhile is remembered
(`Run.made`), and is what the signal goes back to when it is let go.

A signal that turns unknown (None) means the answer depends on something nobody
stated. That is an answer: the caller says which. Qt-free.
"""
from __future__ import annotations

import heapq
from collections import deque
from copy import copy
from dataclasses import dataclass, field, replace
from math import ceil, floor, inf

from core import logic_blocks as lb

_ROUNDS = 12                         # a block worked out this often at one instant is going round
_EVENTS = 400_000                    # and this many steps in all is a run that never settles
_LEAVE = 1.0                         # s from a valve's start until it is off its limit contact


# ── the plant at rest ────────────────────────────────────────────────────────

@dataclass
class Rest:
    """The steady state: a value for every signal, and what did not fit."""
    values: list
    held: frozenset                  # signals given from outside, whatever the logic says
    clashes: list                    # (signal, value kept, value the logic gives)


class _Settle:
    def __init__(self, net, facts: dict, held):
        self.net, self.held = net, frozenset(held)
        self.values = [None] * len(net.keys)
        self.clashes = []
        self.waiting, self.listed = deque(), set()
        for signal, value in facts.items():
            self.put(signal, value)

    def put(self, signal: int, value) -> None:
        if value is None:
            return
        now = self.values[signal]
        if now is not None:
            if now != value and signal not in self.held:
                self.clashes.append((signal, now, value))
            return
        self.values[signal] = value
        for block in self.net.readers.get(signal, ()):
            self.look_at(block)
        if signal in self.net.maker:
            self.look_at(self.net.maker[signal])

    def look_at(self, block: int) -> None:
        if block not in self.listed:
            self.listed.add(block)
            self.waiting.append(block)

    def run(self) -> None:
        while self.waiting:
            number = self.waiting.popleft()
            self.listed.discard(number)
            block = self.net.blocks[number]
            if block.outs:
                self.forward(block)
                self.back(block)

    def forward(self, block) -> None:
        pins = lb.read(block, self.values)
        what = lb.kind(block)
        if what in ("on_delay", "off_delay"):
            self.put(block.outs[0][1], pins.get(1))
        elif what in lb.PULSES:
            self.put(block.outs[0][1], 0)        # over by now, whatever its input
        elif what == "dead_time":
            self.put(block.outs[0][1], pins.get(1))
        elif what == "lag":
            self.put(block.outs[0][1], lb.comes_to(block, pins)[0])
        elif what == "ramp":
            target, up, down = lb.ramp(block, pins)
            if up and down:                      # it has had the time to get there
                self.put(block.outs[0][1], target)
        else:
            for signal, value in lb.output(block, pins, self.values.__getitem__).items():
                self.put(signal, value)
            if what == "alarm":
                for signal, value, _wait in lb.levels(block, pins, self.values.__getitem__):
                    self.put(signal, value)

    def back(self, block) -> None:
        what = lb.kind(block)
        if what in ("opaque", "terminal", "alarm", *lb.PULSES):
            return
        signal = block.outs[0][1]
        out = self.values[signal]
        if out is None or signal in self.held:
            return
        wanted = lb.inputs_from(block, lb.read(block, self.values), out)
        for pin, source, inverted in block.ins:
            if wanted.get(pin) is not None:
                value = wanted[pin]
                self.put(source, lb.flip(value) if inverted and value in (0, 1) else value)


def rest(net, facts: dict, held=(), since: Rest = None) -> Rest:
    """The steady state that follows from `facts` {signal: value}. The signals in
    `held` keep their value whatever the logic makes of them: a load or a level the
    user gives, which the plant and not the logic decides. `since` is the state that
    followed from fewer of these facts: the others are worked in from there. Knowing more
    changes nothing that is known, so it comes to the same, but where something does not
    fit: which value is kept then hangs on the order, and all is worked out anew."""
    if since is not None and not since.clashes:
        work = _Settle(net, {}, held)
        work.values = since.values.copy()
        for signal, value in facts.items():
            work.put(signal, value)
        work.run()
        if not work.clashes:
            return Rest(work.values, frozenset(held), [])
    work = _Settle(net, facts, held)
    for number, block in enumerate(net.blocks):
        if not block.ins or lb.kind(block) in lb.PULSES:
            work.look_at(number)
        for signal in lb.quiet(block):
            work.put(signal, 0)
    work.run()
    return Rest(work.values, frozenset(held), work.clashes)


def fill(net, since: Rest, defaults) -> Rest:
    """`since` with what it leaves unknown given a value to stand at, [(signal, value)], one
    signal at a time in the order given: what follows from one is worked out before the next is
    given, so that no default stands against the logic."""
    work = _Settle(net, {}, ())
    work.values = since.values.copy()
    for signal, value in defaults:
        if work.values[signal] is None:
            work.put(signal, value)
            work.run()
    return Rest(work.values, frozenset(), since.clashes + work.clashes)


def order(net) -> list:
    """For each block its place in the flow of signals: a block comes after those it
    reads, except round a loop. Working them out in this order is what keeps one
    change arriving by two ways from showing as a flicker, which would start pulses
    and set latches that the plant never sees."""
    place, count = [0] * len(net.blocks), len(net.blocks)
    seen = bytearray(count)
    readers = net.readers
    for first in range(count):
        if seen[first]:
            continue
        seen[first] = 1
        stack = [(first, iter([r for _p, s in net.blocks[first].outs for r in readers.get(s, ())]))]
        while stack:
            number, rest_of = stack[-1]
            for reader in rest_of:
                if not seen[reader]:
                    seen[reader] = 1
                    stack.append((reader, iter([r for _p, s in net.blocks[reader].outs
                                                for r in readers.get(s, ())])))
                    break
            else:
                stack.pop()
                count -= 1
                place[number] = count
    return place


# ── what happens ─────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Valve:
    """A valve as the logic sees it: two limit contacts, `travel` seconds apart."""
    opened: int
    closed: int
    travel: float


@dataclass(frozen=True)
class Reading:
    """In a Rule, for a value: what another signal has when the rule has acted."""
    signal: int


@dataclass(frozen=True)
class Rule:
    """What the plant does: when `signal` becomes `value`, the plant points in `sets`
    take their values, each after its own delay, and the valves in `moves` travel.
    `given` are signals that must have the value named for the rule to act. Where it
    is not known whether it acts, what it moves is not known either."""
    signal: int
    value: int
    sets: tuple = ()                 # ((delay in seconds, signal, value), …)
    given: tuple = ()                # ((signal, value), …)
    text: str = ""
    sure: bool = True                # False: a time or a behaviour assumed, not read
    moves: tuple = ()                # ((Valve, 1 to open or 0 to close), …)


@dataclass(frozen=True)
class Change:
    at: float
    signal: int
    old: object
    new: object
    cause: int = -1                  # the change that brought it about; -1 for a step
    text: str = ""                   # what was done, or the rule that acted


@dataclass(frozen=True)
class _Travel:
    """A valve on its way to an end, or there."""
    origin: float                    # where it set out from: 1 open, 0 closed
    since: float
    to: object                       # 1, 0 or None: not known
    turn: int                        # contacts of an earlier travel no longer count
    owner: int                       # who sent it last, though it was on its way already
    back: tuple = ()                 # (when, where to) it is sent back; () when it stays


@dataclass(frozen=True)
class _Climb:
    """A rate limiter on its way: `value` at `since`, going to `to` at `rate` a second."""
    value: float
    since: float
    to: float
    rate: float
    turn: int
    cause: int


@dataclass
class Run:
    """The logic running from a steady state. `changes` is all that moved, in order.

    `ramps` names the rate limiters that run, {output: step}: the output moves in steps
    of that size, on whole multiples of it. Any other is not known while it is on its way:
    running all of them would turn every small drift of a measurement into thousands of
    steps. `lags` names the dead times, {output: seconds}; any other is not known from the
    shortest to the longest it can be (logic_blocks.dead_time) after its input moved.

    `follows` is what the plant is taken to do about a demand, {demand: ((measurement,
    how much of it), …)}: the generator gives the load asked of it."""
    net: object
    start: Rest
    place: list
    rules: tuple = ()
    ramps: dict = field(default_factory=dict)
    lags: dict = field(default_factory=dict)
    follows: dict = field(default_factory=dict)
    changes: list = field(default_factory=list)
    looping: set = field(default_factory=set)
    stopped: str = ""                # why the run ended before its time

    def __post_init__(self):
        self.values = list(self.start.values)
        # Who holds a signal against the logic, `_takes`: (forced, turn, value), the greatest wins.
        self._valves = {}                    # Valve -> _Travel
        self.now = 0.0
        self.last = {}                       # signal -> index of its last change
        self._queue, self._asked, self._turn = [], set(), 0
        self._timer, self._rounds = {}, {}
        self._climbs = {}                    # output of a rate limiter -> _Climb
        self._strays = {}                    # the same -> (value, when) last known of it
        self._raw = {}                       # an alarm limit before its delay
        self._by_signal = {}
        for rule in self.rules:
            self._by_signal.setdefault(rule.signal, []).append(rule)
        # What a rule moves is its own to make, not to be blanked with its block.
        self._ruled = {signal for rule in self.rules for _wait, signal, _value in rule.sets}
        self._ruled |= {contact for rule in self.rules for valve, _to in rule.moves
                        for contact in (valve.opened, valve.closed)}
        # Held at the start and moved by a rule: the plant's own, out of the logic's hands.
        self._plants = self.start.held & self._ruled
        # A rate limiter that runs is held only for the steady state to start from.
        held = self.start.held - self._plants - self.ramps.keys() - self.lags.keys()
        self._takes = {s: ((False, 0, self.values[s]),) for s in held}
        self._own = {s: self.values[s] for s in held}                  # what the logic makes of it

    def copy(self) -> "Run":
        """The run as far as it has got, to go on by itself: whatever a run changes is a
        list, a dict or a set of things that do not change."""
        new = copy(self)
        for name, held in vars(self).items():
            if isinstance(held, (list, dict, set)):
                setattr(new, name, held.copy())
        return new

    # ── what is asked of the plant ──
    def at(self, when: float, signal: int, value, text: str = "", hold: bool = False,
           lasts: float = 0.0, forced: bool = False) -> None:
        """From `when` on, `signal` is `value`; with `hold` the logic cannot change it,
        for `lasts` seconds or for good. A `forced` one stands above any other."""
        if hold:
            self._push(when, -1, ("take", signal, value, text, forced, lasts))
        else:
            self._push(when, -1, ("set", signal, value, -1, text))

    def move(self, when: float, valve: Valve, to: int, text: str = "", lasts: float = 0.0) -> None:
        """The valve travels to open (1) or closed (0); `lasts` seconds later it is sent
        back, unless something else has sent it somewhere meanwhile. Sent the same way by
        several, it goes back when the last of them ends, and stays if one of them stays."""
        self._push(when, -1, ("move", valve, to, -1, text, lasts))

    def let_go(self, signal: int) -> None:
        """Give a held signal back to the logic, now; `until` then works out what follows."""
        for _forced, turn, _value in self._takes.get(signal, ()):
            self._free(signal, turn, "")

    def rework(self, signals) -> None:
        """Have the blocks that make `signals` worked out again, now: for values that were
        given and do not go with what the logic makes of their inputs."""
        for signal in signals:
            if signal in self.net.maker:
                self._ask(self.net.maker[signal])

    def next_due(self):
        """The time of the next thing waiting to happen; None when nothing is."""
        return self._queue[0][0] if self._queue else None

    def made(self, signal: int):
        """What the logic and the plant make of a signal, held or not."""
        return self._own[signal] if signal in self._own else self.values[signal]

    def _push(self, when: float, place: int, what: tuple) -> None:
        self._turn += 1
        heapq.heappush(self._queue, (when, place, self._turn, what))

    # ── running ──
    def until(self, end: float) -> None:
        steps = 0
        while self._queue and self._queue[0][0] <= end:
            when, _place, _turn, what = heapq.heappop(self._queue)
            if when > self.now:
                self.now, self._rounds = when, {}
            steps += 1
            if steps > _EVENTS:
                self.stopped = "The logic did not settle; the run stopped at %.0f s." % self.now
                return
            self._do(what)
        self.now = end

    def _do(self, what: tuple) -> None:
        kind, *rest_of = what
        if kind == "block":
            self._asked.discard(rest_of[0])
            self._work_out(rest_of[0])
        elif kind == "timer":
            key, token, signal, value, cause = rest_of
            if self._timer.get(key, (None,))[0] == token:
                self._timer.pop(key)
                self._put(signal, value, cause)
        elif kind == "set":
            signal, value, *why = rest_of
            self._put(signal, self.values[value.signal] if isinstance(value, Reading) else value, *why)
        elif kind == "take":
            self._take(*rest_of)
        elif kind == "free":
            self._free(*rest_of)
        elif kind == "move":
            self._move(*rest_of)
        elif kind == "climb":
            self._climbed(*rest_of)
        elif kind == "back":
            valve, owner, to, text = rest_of
            if self._valves[valve].owner == owner:
                self._move(valve, to, -1, text)
        else:
            valve, turn, *contact = rest_of
            if self._valves[valve].turn == turn:
                self._put(*contact)

    # ── signals out of the logic's hands ──
    def _take(self, signal: int, value, text: str, forced: bool, lasts: float) -> None:
        self._turn += 1
        turn = self._turn
        self._own.setdefault(signal, self.values[signal])
        self._takes[signal] = (*self._takes.get(signal, ()), (forced, turn, value))
        if lasts:
            self._push(self.now + lasts, -1, ("free", signal, turn, text))
        self._change(signal, max(self._takes[signal])[2], -1, text)

    def _free(self, signal: int, turn: int, text: str) -> None:
        """One hold ends: the signal is what another still makes it, else the logic's."""
        left = tuple(take for take in self._takes[signal] if take[1] != turn)
        if left:
            self._takes[signal] = left
            self._change(signal, max(left)[2], -1, text)
        else:
            del self._takes[signal]
            self._change(signal, self._own.pop(signal), -1, text)

    # ── valves ──
    def _where(self, valve: Valve, to: int) -> float:
        """How far open it is; not known, as far from where it is going as it can be."""
        travel = self._valves.get(valve)
        if travel is None or travel.to is None:
            if travel is not None:
                return 1.0 - to
            if self.made(valve.opened) == 1:
                return 1.0
            return 0.0 if self.made(valve.closed) == 1 else 1.0 - to
        gone = (self.now - travel.since) / max(valve.travel, _LEAVE)
        return min(1.0, travel.origin + gone) if travel.to else max(0.0, travel.origin - gone)

    def _move(self, valve: Valve, to, cause: int, text: str, lasts: float = 0.0) -> None:
        self._turn += 1
        turn, before = self._turn, self._valves.get(valve)
        if to is None:                       # not known whether it is sent
            self._valves[valve] = _Travel(0.0, self.now, None, turn, turn)
            self._put(valve.opened, None, cause, text)
            self._put(valve.closed, None, cause, text)
            return
        if before is not None and before.to == to:
            back = (max(before.back[0], self.now + lasts), before.back[1]) if lasts and before.back else ()
            self._valves[valve] = replace(before, owner=turn, back=back)
            self._send_back(valve, turn, back, text)
            return
        origin = self._where(valve, to)
        home = before.to if before is not None else to if origin == to else 1 - to
        back = (self.now + lasts, home) if lasts and home != to else ()
        self._valves[valve] = _Travel(origin, self.now, to, turn, turn, back)
        self._send_back(valve, turn, back, text)
        if origin == to:
            return
        there, left = (valve.opened, valve.closed) if to else (valve.closed, valve.opened)
        wait = abs(to - origin) * max(valve.travel, _LEAVE)
        if self.made(left) != 0:
            self._push(self.now + min(_LEAVE, wait / 2), -1, ("contact", valve, turn, left, 0, cause, text))
        self._push(self.now + wait, -1, ("contact", valve, turn, there, 1, cause, text))

    def _send_back(self, valve: Valve, owner: int, back: tuple, text: str) -> None:
        if back:
            when, home = back
            self._push(when, -1, ("back", valve, owner, home, text))

    def _ask(self, block: int) -> None:
        if block not in self._asked:
            self._asked.add(block)
            self._push(self.now, self.place[block], ("block", block))

    def _put(self, signal: int, value, cause: int, text: str = "") -> None:
        """What the logic or the plant makes of a signal; a held one only remembers it."""
        if signal in self._takes:
            self._own[signal] = value
        else:
            self._change(signal, value, cause, text)

    def _change(self, signal: int, value, cause: int, text: str) -> None:
        old = self.values[signal]
        if old == value:
            return
        self.values[signal] = value
        self.changes.append(Change(self.now, signal, old, value, cause, text))
        self.last[signal] = len(self.changes) - 1
        for block in self.net.readers.get(signal, ()):
            self._ask(block)
        for rule in self._by_signal.get(signal, ()):
            if value == rule.value or (value is None and old != rule.value):
                self._obey(rule, value)
        for measured, share in self.follows.get(signal, ()):
            self._follow(measured, None if value is None else value * share, signal)

    def _follow(self, signal: int, value, demand: int) -> None:
        """A measurement the plant moves; one a step holds stays where the step put it."""
        steps = tuple(take for take in self._takes.get(signal, ()) if take[1])
        self._own.setdefault(signal, self.values[signal])
        self._takes[signal] = ((False, 0, value), *steps)
        self._change(signal, max(self._takes[signal])[2], self.last[demand], "")

    def _obey(self, rule: Rule, value) -> None:
        met = lb.all_of([None if self.values[s] is None else int(self.values[s] == v)
                         for s, v in rule.given])
        if met == 0:
            return
        sure = met == 1 and value is not None
        cause = self.last[rule.signal]
        for wait, point, state in rule.sets:
            self._push(self.now + wait, -1, ("set", point, state if sure else None, cause, rule.text))
        for valve, to in rule.moves:
            self._push(self.now, -1, ("move", valve, to if sure else None, cause, rule.text))

    # ── one block ──
    def _work_out(self, number: int) -> None:
        self._rounds[number] = self._rounds.get(number, 0) + 1
        block = self.net.blocks[number]
        if self._rounds[number] > _ROUNDS:
            self.looping.add(number)
            return
        pins = lb.read(block, self.values)
        cause = max((self.last.get(signal, -1) for _p, signal, _n in block.ins), default=-1)
        what = lb.kind(block)
        if what == "opaque":
            for _pin, signal in block.outs:
                # A pin nobody can read may be an input: what another block makes is that block's.
                if signal not in self._ruled and self.net.maker[signal] == number:
                    self._put(signal, None, cause)
        elif what in ("on_delay", "off_delay"):
            self._delayed(number, block.outs[0][1], pins.get(1), lb.delay(block, pins),
                          1 if what == "on_delay" else 0, cause)
        elif what in lb.PULSES:
            self._pulse(number, block, pins, what, cause)
        elif what == "ramp":
            self._ramp(number, block, pins, cause)
        elif what == "dead_time":
            self._lag(number, block, pins.get(1), cause)
        elif what in ("lag", "change"):
            self._filter(number, block, pins, cause)
        else:
            for signal, value in lb.output(block, pins, self.made).items():
                if signal not in self._plants:
                    self._put(signal, value, cause)
            if what == "alarm":
                self._limits(number, block, pins, cause)

    def _delayed(self, key, signal: int, value, wait, waits_for: int, cause: int) -> None:
        """`waits_for` is the side that must last `wait` seconds before it counts."""
        if value == 1 - waits_for:
            self._timer.pop(key, None)
            self._put(signal, value, cause)
            return
        was = self.made(signal)
        if value == was:
            self._timer.pop(key, None)
            return
        if wait is None or (value is None and was != 1 - waits_for):
            self._put(signal, None, cause)
            return
        running = self._timer.get(key)
        if running and running[1] == value:
            return                               # already counting towards it
        self._start(key, signal, value, wait, cause)

    def _start(self, key, signal: int, value, wait: float, cause: int) -> None:
        self._turn += 1
        self._timer[key] = (self._turn, value)
        block = key[0] if isinstance(key, tuple) else key
        self._push(self.now + wait, self.place[block],
                   ("timer", key, self._turn, signal, value, cause))

    def _pulse(self, number: int, block, pins: dict, what: str, cause: int) -> None:
        signal, value = block.outs[0][1], pins.get(1)
        source = block.ins[0][1]
        moved = self.last.get(source, -1)
        came = moved >= 0 and self.changes[moved].at == self.now
        if value == 0:
            if what == "pulse_cut":
                self._timer.pop(number, None)
                self._put(signal, 0, cause)
            elif what == "pulse_either" and number in self._timer:
                self._put(signal, None, cause)   # over, or not until its time is
            return
        if not came or number in self._timer:
            return
        before = self.changes[moved].old
        wait = lb.delay(block, pins)
        # From unknown to 1 may or may not be the moment it came on.
        self._put(signal, 1 if value == 1 and before is not None and wait else None, cause)
        self._start(number, signal, 0, wait or 0.0, cause)

    # ── rate limiters ──
    def _ramp(self, number: int, block, pins: dict, cause: int) -> None:
        signal = block.outs[0][1]
        target, up, down = lb.ramp(block, pins)
        here = self._climbed_to(signal)
        before = self._climbs.pop(signal, None)
        self._timer.pop(number, None)
        if up == inf:
            self._put(signal, target, cause)
            return
        if here is not None:
            self._strays[signal] = here, self.now
        if target is None or here is None:
            self._put(signal, None, cause)
            if target is not None and signal in self._strays and lb.set_rates(block):
                self._stray(number, signal, target, up, down, cause)
            return
        rate = up if target > here else down
        if target == here:
            self._put(signal, here, cause)
        elif rate is None:
            self._put(signal, None, cause)
        elif before is not None and before.to == target and before.rate == rate:
            self._climbs[signal] = before        # on its way already
        else:
            self._turn += 1
            climb = _Climb(here, self.now, target, rate, self._turn, cause)
            self._climbs[signal] = climb
            self._climb_on(signal, climb)
            if signal not in self.ramps and rate > 0:
                self._put(signal, None, cause)       # on its way: known again once it is there

    def _stray(self, number: int, signal: int, target: float, up, down, cause: int) -> None:
        """A rate limiter whose input was not known for a while: it can be no further off
        than its rate took it meanwhile, so there is a moment at which it is surely there."""
        if up and down:
            origin, since = self._strays[signal]
            off = abs(target - origin) + max(up, down) * (self.now - since)
            self._start(number, signal, target, off / min(up, down), cause)

    def _climbed_to(self, signal: int):
        """Where a rate limiter is by now, between two of its steps."""
        climb = self._climbs.get(signal)
        if climb is None:
            return self.made(signal)
        gone = climb.rate * (self.now - climb.since)
        return min(climb.to, climb.value + gone) if climb.to > climb.value else max(climb.to, climb.value - gone)

    def _climb_on(self, signal: int, climb: _Climb) -> None:
        """Sets the moment of the next step; none while the rate is 0."""
        if climb.rate <= 0:
            return
        step = self.ramps.get(signal)
        if step is None:
            there = climb.to
        elif climb.to > climb.value:
            there = min(climb.to, (floor(climb.value / step + 1e-6) + 1) * step)
        else:
            there = max(climb.to, (ceil(climb.value / step - 1e-6) - 1) * step)
        self._push(self.now + abs(there - climb.value) / climb.rate, -1, ("climb", signal, climb.turn, there))

    def _climbed(self, signal: int, turn: int, there: float) -> None:
        climb = self._climbs.get(signal)
        if climb is None or climb.turn != turn:
            return
        if there == climb.to:
            del self._climbs[signal]
        else:
            self._climbs[signal] = climb = replace(climb, value=there, since=self.now)
            self._climb_on(signal, climb)
        self._put(signal, there, climb.cause)

    def _lag(self, number: int, block, value, cause: int) -> None:
        signal = block.outs[0][1]
        if signal in self.lags:
            self._push(self.now + self.lags[signal], -1, ("set", signal, value, cause))
            return
        shortest, longest = lb.dead_time(block) or (0.0, None)
        self._timer.pop(number, None)            # what came before is overtaken, whatever it was
        self._push(self.now + shortest, -1, ("set", signal, None, cause))
        if value is not None and longest is not None:
            self._start(number, signal, value, longest, cause)

    def _filter(self, number: int, block, pins: dict, cause: int) -> None:
        """A filter follows its input, a rate of change goes back to 0 once that keeps still:
        not known while it is on its way."""
        signal = block.outs[0][1]
        value, wait = lb.comes_to(block, pins)
        self._timer.pop(number, None)
        if value == self.made(signal) and lb.kind(block) == "lag":
            return                               # there already: another of its inputs moved
        self._put(signal, None, cause)
        if value is not None and wait is not None:
            self._start(number, signal, value, wait, cause)

    def _limits(self, number: int, block, pins: dict, cause: int) -> None:
        def before(signal):
            return self._raw.get(signal, self.made(signal))
        for signal, value, wait in lb.levels(block, pins, before):
            self._raw[signal] = value
            self._delayed((number, signal), signal, value, wait, 1, cause)

    # ── reading a run back ──
    def causes(self, index: int) -> list:
        """The change and those that led to it, the first one last."""
        chain = []
        while index >= 0 and len(chain) < 400:
            chain.append(self.changes[index])
            index = self.changes[index].cause
        return chain
