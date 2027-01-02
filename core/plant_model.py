"""core/plant_model.py -- what the logic does not say of the plant, as the bench takes it.

The DCS databases hold the logic and not the machines. A `Model` is a part of the plant
described by hand (core/feed_pumps.py, core/mills.py): what is known of it before anything
happens, what its devices do when the logic commands them, what its figures follow, and the
signals of it that are worth a line of their own. core/sheet_sim.py runs the whole logic with
it. Nothing here names a pump or a sheet. Qt-free.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import NamedTuple

from core import logic_blocks as lb
from core import logic_sim

# What a line told of a run is about.
TRIP, RUNBACK, CAUSE, COMMAND, STATE = "trip", "runback", "cause", "command", "state"
AUTO = "auto"                                   # the DCS moves something by itself, no trip

_FIXED = ("const", "setting")                   # kinds of block the design gives one value
_LEAVES = 3                                     # reasons named


@dataclass(frozen=True)
class Watch:
    """A signal worth a line of its own when it moves; an empty text is no line, and
    neither is a move made while a signal in `given` is not at the value named: the
    trip of a pump that has already stopped tells nobody anything. "{}" in the text is
    the value of `figure` at that moment, in `unit`."""
    signal: int
    on: str = ""
    off: str = ""
    kind: str = STATE
    off_kind: str = STATE
    given: tuple = ()
    figure: int = -1
    unit: str = ""


@dataclass(frozen=True)
class Need:
    """`signal` must be `value`, or what `text` says stands; with `why` the signals that
    make it so are named after it."""
    signal: int
    value: int
    text: str
    why: bool = False


@dataclass(frozen=True)
class Set:
    """`signal` becomes `value`, `after` seconds into the step, unless a signal in
    `given` is known not to have the value named. Held against the logic unless `hold`
    is off, for `lasts` seconds if given."""
    signal: int
    value: object
    after: float = 0.0
    given: tuple = ()
    hold: bool = True
    lasts: float = 0.0


@dataclass(frozen=True)
class Move:
    """The valve travels to open (1) or closed (0), and back `lasts` seconds later."""
    valve: logic_sim.Valve
    to: int
    lasts: float = 0.0


@dataclass(frozen=True)
class Step:
    """Something done to the plant."""
    text: str
    sets: tuple = ()
    moves: tuple = ()
    needs: tuple = ()                # Need: the logic refuses the step without them
    notes: tuple = ()                # Need: said when the signal has the value


@dataclass
class Model:
    """A part of the plant before anything happens, and what it does then."""
    given: dict                      # {signal: value} of what is known of it
    held: frozenset                  # those of them the plant decides, whatever the logic makes of them
    rules: tuple                     # logic_sim.Rule
    watches: tuple
    shows: tuple = ()                # signals drawn when they move, asked for or not
    assumed: tuple = ()              # what was taken for granted, in words
    limits: tuple = ()               # what it does not follow
    remarks: object = None           # f(run) -> [text], what its run needs to be told with
    ramps: dict = field(default_factory=dict)        # logic_sim.Run: rate limiters that run,
    lags: dict = field(default_factory=dict)         # dead times taken as so long,
    follows: dict = field(default_factory=dict)      # and what the plant does about a demand
    stands: tuple = ()               # ((signal, value), …) where nothing else says
    modes: frozenset = frozenset()   # codes of the blocks whose outputs stay as they are found
    found: frozenset = frozenset()   # those of `given` that were recorded: they stand so at the start, whatever
                                     # the logic makes of them, and are the logic's to move from then on


class Told(NamedTuple):
    """A watched signal that moved."""
    index: int                       # of the change
    text: str
    kind: str


def told(run, watches: tuple, first: list) -> list:
    """What the watches say of a run that began with the values `first`, in the order it happened."""
    watched, now, out = {}, {}, []                       # now: the last value known of each
    for watch in watches:
        watched.setdefault(watch.signal, []).append(watch)
        now.update({s: first[s] for s in (watch.signal, *(s for s, _value in watch.given))})
    for index, change in enumerate(run.changes):
        for watch in watched.get(change.signal, ()):
            text, kind = (watch.on, watch.kind) if change.new else (watch.off, watch.off_kind)
            before = now[change.signal]
            if not text or change.new in (None, before) or before is None and kind not in (TRIP, RUNBACK):
                continue                                 # one not known before may have been so all along
            if all(now[s] in (None, v) for s, v in watch.given):
                out.append(Told(index, _filled(run, watch, text, index, first), kind))
        if change.signal in now and change.new is not None:
            now[change.signal] = change.new
    return out


def _filled(run, watch: Watch, text: str, index: int, first: list) -> str:
    """The text with the value its figure had when change `index` came."""
    if watch.figure < 0:
        return text
    value = next((c.new for c in reversed(run.changes[:index + 1]) if c.signal == watch.figure),
                 first[watch.figure])
    return text.replace("{}", "not known" if value is None else f"{value:.0f} {watch.unit}".rstrip())


# ── reading the network ──────────────────────────────────────────────────────

def feeders(net, signal: int) -> list:
    """[(signal, text)] of what raises a trip: the inputs of its OR gates, read on
    through nets without a name, through pulses and delays and through a switch left
    on, so each cause is told by its own name. A branch switched off is left out."""
    out, seen = [], {signal}

    def walk(at: int, top: bool = False) -> None:
        said, number = net.name(at), net.maker.get(at)
        what = lb.kind(net.blocks[number]) if number is not None else ""
        if said and not top:
            out.append((at, said))
        elif what not in _FIXED:
            sources = _read_on(net, number, what)
            if sources is None:
                out.append((at, _behind(net, at) or net.ref(at)))
            for source in sources or ():
                if source not in seen:
                    seen.add(source)
                    walk(source)
    walk(signal, True)
    return out


def _read_on(net, number, what: str):
    """The signals a cause is read on to, or None where the net itself is the cause."""
    if number is None:
        return None
    ins = net.blocks[number].ins
    if what in ("on_delay", "off_delay", *lb.PULSES):
        return None if ins[0][2] else (ins[0][1],)
    if what in ("or", "any"):
        return None if any(neg for _p, _s, neg in ins) else tuple(s for _p, s, _n in ins)
    if what == "and":
        free = []
        for _pin, source, inverted in ins:
            fixed = _fixed_at(net, source)
            if fixed is None:
                free.append((source, inverted))
            elif fixed == int(inverted):
                return ()                    # switched off in the design
        return (free[0][0],) if len(free) == 1 and not free[0][1] else None
    return None


def _fixed_at(net, signal: int):
    """The value of a signal the design fixes (a switch, a constant), else None."""
    number = net.maker.get(signal)
    if number is None or lb.kind(net.blocks[number]) not in _FIXED:
        return None
    return lb.output(net.blocks[number], {}, lambda _s: None).get(signal)


def _behind(net, signal: int) -> str:
    """A net without a name, told by the named signals it is made of."""
    names, level, seen = [], [signal], {signal}
    while level and len(names) < _LEAVES:
        ahead = []
        for at in level:
            if at != signal and net.name(at):
                names.append(net.name(at))
            elif at in net.maker:
                ahead += [s for _p, s, _n in net.blocks[net.maker[at]].ins if s not in seen]
                seen.update(ahead)
        level = ahead
    return " and ".join(dict.fromkeys(names))


def behind(net, values, signal: int) -> tuple:
    """The named signals that give a signal its value, nearest first: of a gate only the
    inputs that decide it."""
    out, seen, level = [], {signal}, [signal]
    while level and len(out) < _LEAVES:
        ahead = []
        for at in level:
            number = net.maker.get(at)
            for _pin, source, inverted in net.blocks[number].ins if number is not None else ():
                what, here = lb.kind(net.blocks[number]), values[source]
                if source in seen or here is None or what in ("and", "or") and (
                        lb.flip(here) if inverted else here) != values[at]:
                    continue
                seen.add(source)
                (out if net.name(source) else ahead).append(source)
        level = ahead
    return tuple("%s = %s" % (net.name(s), values[s]) for s in out[:_LEAVES])
