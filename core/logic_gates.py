"""core/logic_gates.py — the whole DCS logic as numbers, and "what if this signal comes?".

core/logic_net.py holds the logic as objects, some seconds in the reading. Here it is a
handful of number arrays that load in a few hundredths of a second: each signal is a
number, each block a row `kind, inputs -> outputs`, an input written as 2 * signal, plus
1 where it is inverted. A value is 1, 0, a figure, or None where it is not known, and the
rules are those of core/logic_blocks.py: an AND with one input at 0 is 0 whatever the
others are.

`Gates.what_if` answers one question: the plant stands still, nobody touches a button,
and then these signals come. What follows for certain, after how long, and for how long?
Only blocks whose inputs change are worked out, a dozen as a rule, so an answer takes
less than a thousandth of a second.

Two readings of "comes", both wanted by whoever asks:

- before it, the signal had the other value; what that settled is known too;
- what it brings on was not on already for another reason. MFT may have eight causes:
  asked about one of them, the pulse that starts as the MFT comes does start. Of what it
  puts out nothing is taken: an MFT ends a mill's start, its run and its stop alike, and
  no plant was ever in all three. So nothing is taken of the NOT of that either, and the
  "start failed" that a stop gives while a start is under way is not told (`_comes_on`).

What hangs on something nobody stated stays unknown and is not told. The devices are not
in the logic: a pump told to stop goes on reading "running" here, until whoever asks says
that it has stopped (`Run.come` a second time). For a course of events with the plant
following, there is core/logic_sim.py. Qt-free.
"""
from __future__ import annotations

import heapq
from array import array
from typing import NamedTuple

from core import logic_blocks as lb
from core.logic_net import ANY, Block

AND, OR, TWO_OF_THREE, XOR, SET_FIRST, RESET_FIRST, EITHER_FIRST, PICK, ON_DELAY, OFF_DELAY, PULSE, \
    PULSE_CUT, PULSE_EITHER, DEAD_TIME, OTHER, STILL = range(16)
LATCHES = {SET_FIRST: "set", RESET_FIRST: "reset", EITHER_FIRST: "either"}
PULSES = {PULSE: "pulse", PULSE_CUT: "pulse_cut", PULSE_EITHER: "pulse_either"}
KINDS = {"and": AND, "or": OR, "2oo3": TWO_OF_THREE, "xor": XOR, "transfer": PICK,
         "on_delay": ON_DELAY, "off_delay": OFF_DELAY, "dead_time": DEAD_TIME,
         **{"latch_" + first: kind for kind, first in LATCHES.items()},
         **{name: kind for kind, name in PULSES.items()},
         **dict.fromkeys(("any", "compare", "alarm", "maths", "scaled", "curve", "limit", "sum_bits", "select", "ramp",
                          "lag", "change", "integral", "hold", "apart", "clock", "word_check"), OTHER)}
TIMERS = (ON_DELAY, OFF_DELAY, *PULSES, DEAD_TIME)
LOGIC = (AND, OR, TWO_OF_THREE, XOR, *LATCHES)

NO_TIME = 1e9                        # s: a delay set on a wire nobody gave a value
_ROUNDS = 12                         # a signal that changes this often at one instant goes round
_EVENTS = 3000                       # timers run out in one answer before it is called endless
_ARRAYS = {"kind": "B", "code": "H", "in_at": "i", "ins": "i", "in_pin": "B", "out_at": "i",
           "outs": "i", "out_pin": "B", "read_at": "i", "readers": "i", "maker": "i",
           "place": "i", "wait": "d", "same": "i"}


class Effect(NamedTuple):
    signal: int
    value: object                    # 1, 0 or a figure
    after: float                     # seconds after the facts came; NO_TIME when not known
    lasts: float                     # how long; 0 for as long as the facts do
    at_least: bool = False           # what it is after that is not known; False: it goes back


class Answer(NamedTuple):
    effects: list                    # [Effect, …] in the order they come about, then those that
                                     # may have been so before
    endless: bool                    # some timers keep each other going: those are left out


class Gates:
    """The network in arrays. `base` is what every signal is while nothing happens and
    nothing is stated: the constants, the switches, the buttons nobody presses."""

    def __init__(self, arrays: dict, codes: list, base: list, parameters):
        for name in _ARRAYS:
            setattr(self, name, arrays[name])
        self.codes, self.base = codes, base
        self._parameters = parameters        # block -> {parameter: value}
        self._blocks: dict = {}

    # ── as stored ──
    def pack(self) -> dict:
        """{name: bytes} of the arrays."""
        return {name: getattr(self, name).tobytes() for name in _ARRAYS}

    @classmethod
    def unpack(cls, body: dict, codes: list, base: list, parameters) -> "Gates":
        arrays = {}
        for name, code in _ARRAYS.items():
            arrays[name] = array(code)
            arrays[name].frombytes(body[name])
        return cls(arrays, codes, base, parameters)

    # ── reading ──
    def inputs(self, block: int) -> list:
        """[(pin, signal, inverted), …]"""
        a, b = self.in_at[block], self.in_at[block + 1]
        return [(self.in_pin[i], self.ins[i] >> 1, bool(self.ins[i] & 1)) for i in range(a, b)]

    def outputs(self, block: int) -> list:
        """[(pin, signal), …]"""
        a, b = self.out_at[block], self.out_at[block + 1]
        return [(self.out_pin[i], self.outs[i]) for i in range(a, b)]

    def read_by(self, signal: int):
        return self.readers[self.read_at[signal]:self.read_at[signal + 1]]

    def together(self, signal: int) -> list:
        """A signal and, where several controllers send it, what each of them sends: MFT comes
        from BPS_A and from BPS_B, and whoever says that it came means both."""
        block = self.maker[signal]
        sent = self.inputs(block) if block >= 0 and self.codes[self.code[block]] == ANY else ()
        return [signal, *(source for _pin, source, _turned in sent)]

    def block(self, number: int) -> Block:
        """The block as core/logic_blocks.py takes it."""
        found = self._blocks.get(number)
        if found is None:
            found = self._blocks[number] = Block(
                self.codes[self.code[number]], (0, 0), tuple(self.inputs(number)),
                tuple(self.outputs(number)), self._parameters(number))
        return found

    def what_if(self, facts: dict, given: dict = None, before: dict = None) -> Answer:
        """What follows when `facts` {signal: 1, 0 or a figure} come all at once, with the
        signals of `given` as they are stated before and after. `before` tells what a fact
        was until then, where it is more than "the other value"."""
        return Run(self, given).come(facts, before)

    def settled(self, given: dict) -> dict:
        """All that is known once `given` has lasted, {signal: value}."""
        run = Run(self, given)
        run.settle({})
        return run.was


class Run:
    """One question, and what comes after it. `was` and `now` hold only what differs from
    the base."""

    def __init__(self, gates: Gates, given: dict = None, plain: bool = False):
        self.g = gates
        self.plain = plain                   # nothing supposed of what the facts bring on
        self.before: dict = {}               # what the facts were until then, where that was told
        self.facts: dict = {}
        self.given = {gates.same[s]: v for s, v in (given or {}).items()}
        self.held = set(self.given)
        self.was: dict = {}                  # before the facts, with what they bring about not so yet
        self.sure: dict = {}                 # before the facts, as far as that is certain
        self.now: dict = {}
        self.time = 0.0
        self.changes: dict = {}              # signal -> [(time, value), …] since the facts came
        self.raw: dict = {}                  # an alarm limit before its delay
        self.timers: dict = {}               # key -> _Timer
        self.queue: list = []                # (when, place, turn, block), or turn 0 and a timer's key
        self.asked: set = set()
        self.rounds: dict = {}
        self.turn = 0
        self.endless = False

    # ── values ──
    def _get(self, values: dict, signal: int):
        return values[signal] if signal in values else self.g.base[signal]

    def _steady(self, block: int, values: dict) -> list:
        """[(signal, value)] a block settles at when its inputs stay as they are."""
        g, kind = self.g, self.g.kind[block]
        if kind in LOGIC or kind == PICK:
            return [(g.outs[g.out_at[block]], self._gate(block, kind, values, None))]
        if kind in (ON_DELAY, OFF_DELAY, DEAD_TIME):
            return [(g.outs[g.out_at[block]], self._input(block, values))]
        if kind == OTHER:
            return [(s, v) for s, v, _wait in self._other(block, values, lambda _signal: None)]
        return []                                # a pulse is over by now, the rest is unknown

    def _input(self, block: int, values: dict):
        """The value on a block's first pin."""
        p = self.g.ins[self.g.in_at[block]]
        v = self._get(values, p >> 1)
        return 1 - v if p & 1 and v is not None else v

    def _gate(self, block: int, kind: int, values: dict, held):
        g = self.g
        base, pins = g.base, g.ins[g.in_at[block]:g.in_at[block + 1]]
        if kind == AND or kind == OR:
            settles, out = (0, 1) if kind == AND else (1, 0)
            for p in pins:
                s = p >> 1
                v = values[s] if s in values else base[s]
                if v is None:
                    out = None
                elif v ^ (p & 1) == settles:
                    return settles
            return out
        ins = []
        for p in pins:
            v = self._get(values, p >> 1)
            ins.append(1 - v if p & 1 and v is not None else v)
        if kind == PICK:
            side, one, nought = ins
            if side is None:
                return one if one == nought else None
            return one if side else nought
        if kind == TWO_OF_THREE:
            return 1 if ins.count(1) >= 2 else 0 if ins.count(0) >= 2 else None
        if kind == XOR:
            return None if None in ins else int(ins[0] != ins[1])
        return lb.latch(LATCHES[kind], ins[0], ins[1], held)

    def _other(self, block: int, values: dict, held) -> list:
        """[(signal, value, delay)] of a block core/logic_blocks.py works out: the ones
        that count, compare or draw a curve. A rate limiter and a filter are taken as run
        through; what measures how fast its input moves is not known once that has moved."""
        b = self.g.block(block)
        kind = lb.kind(b)
        pins = {}
        for pin, signal, inverted in b.ins:
            v = self._get(values, signal)
            pins[pin] = 1 - v if inverted and v in (0, 1) else v
        if kind == "ramp":
            target, up, down = lb.ramp(b, pins)
            return [(b.outs[0][1], target if up and down else None, 0.0)]
        if kind in ("lag", "change"):
            moves = kind == "change" and values is not self.was and any(
                self._get(values, s) != self._get(self.was, s) for _pin, s, _inverted in b.ins)
            return [(b.outs[0][1], None if moves else lb.comes_to(b, pins)[0], 0.0)]
        out = [(s, v, 0.0) for s, v in lb.output(b, pins, held).items()]
        if kind == "alarm":
            out += lb.levels(b, pins, held)
        return out

    # ── before the facts ──
    def settle(self, before: dict) -> None:
        """`was`: with what is given, and each fact at its other value, as long as it takes."""
        was = self.was = {**self.now, **self.given}
        for signal, value in self.facts.items():
            if signal in before:
                was[signal] = before[signal]
            elif self._get(was, signal) is None:
                was[signal] = 1 - value if value in (0, 1) and type(value) is int else None
        for signal in (*self.given, *self.facts):
            self._ask_readers(signal)
        while self.queue:
            block = heapq.heappop(self.queue)[3]
            self.asked.discard(block)
            self._settle_block(block)

    def _settle_block(self, block: int, fill: bool = False) -> None:
        """What a block stood at before the facts. Once they have come this only fills in what
        was not known (`fill`): the trips that follow from an MFT, each taken not to have been
        there before it, add up to a plant that would have had its MFT already."""
        for signal, value in self._steady(block, self.was):
            stood = self._get(self.was, signal)
            if value is not None and signal not in self.held and value != stood and (stood is None or not fill):
                if self._round(~signal):
                    self.was[signal] = value
                    self._ask_readers(signal)

    def _ask_readers(self, signal: int) -> None:
        g, asked, queue = self.g, self.asked, self.queue
        for block in g.readers[g.read_at[signal]:g.read_at[signal + 1]]:
            if block not in asked and g.kind[block] != STILL:
                asked.add(block)
                heapq.heappush(queue, (self.time, g.place[block], 0, block))

    def _round(self, key: int) -> bool:
        """Counts the changes of a signal at one instant, ~signal for what it was before
        the facts; False once it goes round."""
        count = self.rounds[key] = self.rounds.get(key, 0) + 1
        return count <= _ROUNDS

    # ── as they come, and after ──
    def come(self, facts: dict, before: dict = None) -> Answer:
        """What follows when these signals come, all that came earlier having run its course
        and staying as it is. Times count from now."""
        same = self.g.same
        self.given.update(self.facts)
        self.facts = {same[s]: v for s, v in facts.items()}
        for signal in self.facts:
            self.given.pop(signal, None)
        self.held.update(self.facts)
        self.time, self.endless = 0.0, False
        for memory in (self.changes, self.timers, self.rounds, self.asked):
            memory.clear()
        self.queue.clear()
        self.before = {same[s]: v for s, v in (before or {}).items()}
        self.settle(self.before)
        self.sure = dict(self.was)
        self.now = dict(self.was)
        for signal, value in self.facts.items():
            self._set(signal, value)
        events = 0
        while self.queue:
            when, _place, turn, key = heapq.heappop(self.queue)
            if when > self.time:
                self.time = when
                self.rounds.clear()
            if not turn:
                self.asked.discard(key)
                self._work_out(key)
                continue
            timer = self.timers[key]
            if timer.turn == turn:
                events += 1
                if events > _EVENTS:
                    self.endless = True
                    break
                timer.turn = 0
                self._put(timer.signal, timer.due)
        return Answer(self._effects(), self.endless)

    def _set(self, signal: int, value) -> None:
        self.now[signal] = value
        self.changes.setdefault(signal, []).append((self.time, value))
        self._ask_readers(signal)

    def _put(self, signal: int, value) -> None:
        if signal in self.held or value == self._get(self.now, signal):
            return
        if self._round(signal):
            self._set(signal, value)
        elif self._get(self.now, signal) is not None:    # it goes round: nothing is certain
            self._set(signal, None)

    def _work_out(self, block: int) -> None:
        kind = self.g.kind[block]
        if self.time == 0.0 and not self.plain:
            self._settle_block(block, fill=True)
        out = self.g.outs[self.g.out_at[block]]
        if kind in TIMERS:
            self._timer(block, kind, out, self._input(block, self.now), self._input(block, self.was),
                        self._waits(block))
        elif kind == OTHER:
            for signal, value, wait in self._other(block, self.now, self._held):
                self._not_so_before(block, signal, value)
                if wait:
                    self.raw[signal] = value
                    self._timer((block, signal), ON_DELAY, signal, value, self._get(self.was, signal), wait)
                else:
                    self._put(signal, value)
        else:
            value = self._gate(block, kind, self.now, self._get(self.now, out))
            self._not_so_before(block, out, value)
            self._put(out, value)

    def _held(self, signal: int):
        return self.raw[signal] if signal in self.raw else self._get(self.now, signal)

    def _not_so_before(self, block: int, signal: int, value) -> None:
        """What the facts bring on by something that comes on was off before them."""
        if (self.time == 0.0 and value == 1 and type(value) is int and signal not in self.held and not self.plain
                and self._get(self.was, signal) is None and self._comes_on(block)):
            self.was[signal] = 0

    def _comes_on(self, block: int) -> bool:
        """Whether anything a block reads comes on, a figure or a signal. Where all that is
        new to it has gone off, and nobody said that it was on, it may stand as it stood."""
        g = self.g
        for read in g.ins[g.in_at[block]:g.in_at[block + 1]]:
            now, off = self._get(self.now, read >> 1), read & 1
            if type(now) is float or now is not None and now != off and self._get(self.was, read >> 1) == off:
                return True
        return False

    def _waits(self, block: int) -> float:
        """A timer's setting in seconds; NO_TIME when it comes over a wire and is not known."""
        wait = self.g.wait[block]
        if wait >= 0:
            return wait
        b = self.g.block(block)
        pins = {pin: self._get(self.now, s) for pin, s, _inverted in b.ins}
        wait = lb.delay(b, pins)
        return NO_TIME if wait is None else wait

    def _timer(self, key, kind: int, signal: int, new, before, wait: float) -> None:
        """A delay or a pulse whose input is `new`; `before` is what it was ahead of the facts."""
        timer = self.timers.get(key)
        if timer is None:
            timer = self.timers[key] = _Timer(signal, before)
        if self.time == 0.0:                     # ahead of the facts it stood still
            timer.start = before, self._get(self.was, signal), None, 0.0, 0
        elif timer.at != self.time:              # what it stood at when this instant began
            timer.at = self.time
            timer.start = timer.seen, self._get(self.now, signal), timer.due, timer.when, timer.turn
        old, out, due, when, turn = timer.start
        timer.seen = new
        if new == old:                           # nothing after all: as it stood
            timer.due, timer.when, timer.turn = due, when, turn
            self._put(signal, out)
            return
        if kind in PULSES:
            self._pulse(timer, key, kind, old, new, bool(turn), wait)
            return
        if kind == DEAD_TIME:                    # `wait` is the longest it can take
            self._put(signal, None)
            self._start(timer, key, new, wait)
            return
        slow = 1 if kind == ON_DELAY else 0      # the side that has to last before it counts
        if new == 1 - slow:
            timer.turn = 0
            self._put(signal, new)
        elif old == slow:                        # it was through: now not known
            timer.turn = 0
            self._put(signal, None)
        else:
            stood = self._get(self.was, signal) if self.time == 0.0 else out
            self._put(signal, stood if old is not None or self.time == 0.0 else None)
            self._start(timer, key, new, wait)

    def _pulse(self, timer, key, kind: int, old, new, running: bool, wait: float) -> None:
        if new == 0:
            if kind == PULSE_CUT or not running:
                timer.turn = 0
                self._put(timer.signal, 0)
            elif kind == PULSE_EITHER:       # over, or not until its time is
                self._put(timer.signal, None)
        elif not running and wait:               # 1 as its input comes; from unknown it may have come before
            self._put(timer.signal, None if old is None else new)
            self._start(timer, key, 0, wait)

    def _start(self, timer, key, due, wait: float) -> None:
        self.turn += 1
        timer.due, timer.turn, timer.when = due, self.turn, self.time + wait
        block = key[0] if isinstance(key, tuple) else key
        heapq.heappush(self.queue, (timer.when, self.g.place[block], self.turn, key))

    # ── told ──
    def stands(self, signal: int):
        """What a signal is once all that came has run its course; None when not known."""
        return self._get(self.now, self.g.same[signal])

    def _effects(self) -> list:
        """The changes as effects: what lasts, and what came and went. A signal that ends
        where it was before the facts is told only for the while it was not. What it was
        before may be no more than supposed, to go with something else the facts bring about:
        then "0 for 3 s, then 1" is told as 1 after 3 s, and what the facts settle whatever was
        before them is told as well, at the end."""
        found, also, plain = [], [], None
        for signal, moves in self.changes.items():
            if signal in self.held:
                continue
            was, last_word = self._get(self.was, signal), dict(moves)
            kept = []                            # [(from when, value)], one after another
            for at, value in last_word.items():
                if not kept or kept[-1][1] != value:
                    kept.append((at, value))
            if self.endless and len(kept) > 6:
                continue
            end = kept[-1][1]
            if was == end and type(end) is int and self._get(self.sure, signal) is None:
                if len(kept) == 1:
                    if plain is None:
                        plain = Run(self.g, self.given, plain=True)
                        plain.come(self.facts, self.before)
                    if plain.stands(signal) == end:
                        since = plain.changes[signal][-1][0] if signal in plain.changes else kept[0][0]
                        also.append(Effect(signal, end, since, 0.0))
                    continue
                was = 0
            for (at, value), (until, _next) in zip(kept, kept[1:]):
                if value is not None and value != was and value != end and (value or self._get(self.sure, signal)):
                    found.append(Effect(signal, value, at, until - at, _next is None))
            if end is not None and end != was:
                found.append(Effect(signal, end, kept[-1][0], 0.0))
        return [e for some in (found, also) for e in sorted(some, key=lambda e: (e.after, self._depth(e.signal)))]

    def _depth(self, signal: int) -> int:
        block = self.g.maker[signal]
        return self.g.place[block] if block >= 0 else 0


class _Timer:
    """A timer or one delayed alarm limit while a question runs."""
    __slots__ = ("signal", "seen", "due", "when", "turn", "at", "start")

    def __init__(self, signal: int, before):
        self.signal, self.seen = signal, before
        self.due, self.when, self.turn = None, 0.0, 0        # turn 0: nothing is due
        self.at, self.start = -1.0, ()
