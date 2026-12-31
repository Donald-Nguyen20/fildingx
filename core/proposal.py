"""core/proposal.py — checks an operating proposal against the DCS logic.

A proposal is a list of steps ("close the outlet valve of T-BFP A at 60 s"). A
`Model` says what plant they are tried on: the state it starts from, what its
devices do when the logic commands them, and the signals worth telling a reader
about (core/feed_pumps.py is one). `check` runs the steps through
core/logic_sim.py and reports

- what the logic refuses: a start it inhibits is not carried out;
- what it does by itself: a trip, a runback, a valve driven shut;
- where a step holds a signal against the logic, and which protection that takes
  away: the same run is made again with the signal at its other side;
- what it cannot say, and which signal nobody stated is the reason.

It never says a proposal is safe: only that the logic has nothing against it.
Nothing here names a pump or a sheet. Qt-free.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from math import inf

from core import logic_blocks as lb
from core import logic_sim, tag_dcs

# What a line of the result is about.
STEP, BLOCKED, TRIP, RUNBACK, CAUSE = "step", "blocked", "trip", "runback", "cause"
COMMAND, STATE, ALARM = "command", "state", "alarm"
AUTO = "auto"                                   # the DCS moves something by itself, no trip

# What a finding says; the first one present is the verdict.
EFFECT, DIFFERS, UNKNOWN, NOTE, CLEAR = "effect", "differs", "unknown", "note", "clear"
_ORDER = (EFFECT, BLOCKED, DIFFERS, UNKNOWN, AUTO, NOTE)
HEADLINE = {EFFECT: "The DCS will act on this proposal", BLOCKED: "The DCS refuses a step of this proposal",
            DIFFERS: "This proposal goes against the logic", UNKNOWN: "Not enough is known to tell",
            AUTO: "No trip and no runback, but the DCS moves more than the proposal says",
            CLEAR: "Nothing in the DCS logic stands against it"}

_ALARM_POINTS = {"822E", "82FE", "8300"}        # parameter 3: 1 alarms when on, 2 when off
_COMMANDS = {"F-SP": "forced stop", "Auto SP": "auto stop", "Auto ST": "auto start",
             "F-CL": "forced close", "F-OP": "forced open",
             "Auto CL": "auto close", "Auto OP": "auto open"}
_FIXED = ("const", "setting")                   # kinds of block the design gives one value
_NAMELESS = {"dead_time": "a dead time set in controller cycles", "ramp": "a rate limiter"}
_ACTS = (TRIP, RUNBACK)                         # the lines that make a verdict
_LEAVES = 3                                     # reasons named for an unknown
_WHY = 8                                        # signals named on the way to a line


# ── what is asked ────────────────────────────────────────────────────────────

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
    is off, for `lasts` seconds if given; `forced` stands above whatever else a later
    step or the plant says of the signal."""
    signal: int
    value: object
    after: float = 0.0
    given: tuple = ()
    hold: bool = True
    lasts: float = 0.0
    forced: bool = False


@dataclass(frozen=True)
class Move:
    """The valve travels to open (1) or closed (0), and back `lasts` seconds later."""
    valve: logic_sim.Valve
    to: int
    lasts: float = 0.0


@dataclass(frozen=True)
class Step:
    at: float
    text: str
    sets: tuple = ()
    moves: tuple = ()
    needs: tuple = ()                # Need: the logic refuses the step without them
    notes: tuple = ()                # Need: said when the signal has the value
    meant: tuple = ()                # trips this step is meant to bring about
    against: tuple = ()              # signals it holds whatever the logic makes of them


@dataclass
class Model:
    """The plant the steps are tried on."""
    net: object
    place: list                      # logic_sim.order(net)
    start: object                    # logic_sim.Rest
    rules: tuple
    watches: tuple
    assumed: tuple = ()              # what was taken for granted, in words
    limits: tuple = ()               # what the check does not look at
    remarks: object = None           # f(run) -> [Finding], what this system adds
    ramps: dict = field(default_factory=dict)        # logic_sim.Run: rate limiters that run,
    lags: dict = field(default_factory=dict)         # dead times taken as so long,
    follows: dict = field(default_factory=dict)      # and what the plant does about a demand
    gauge: tuple = ()                # (signal, unit) read out beside every line


# ── what is answered ─────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Finding:
    kind: str
    text: str
    at: float = 0.0
    signal: int = -1
    detail: tuple = ()


@dataclass(frozen=True)
class Line:
    """One row of the timeline."""
    at: float
    kind: str
    text: str
    signal: int = -1
    detail: tuple = ()               # what led to it, the nearest first
    assumed: bool = False            # a time or a behaviour nobody documented
    listed: bool = False             # detail is instead what the line stands for
    reads: str = ""                  # the gauge at that moment


@dataclass
class Result:
    verdict: str
    findings: list
    lines: list
    run: object
    model: Model = field(repr=False)
    runs: object = field(repr=False)             # _Runs, for a check that goes on from this one
    horizon: float                               # how long the steps were followed, s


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


def reasons(net, values, signal: int) -> list:
    """Why a signal is not known: the plant points and the blocks nobody gave a
    value for, nearest first."""
    out, seen, level = [], {signal}, [signal]
    while level and len(out) < _LEAVES:
        ahead = []
        for at in level:
            number = net.maker.get(at)
            block = net.blocks[number] if number is not None else None
            what = lb.kind(block) if block is not None else "plant"
            if what in ("opaque", "plant", "terminal") or (
                    what in lb.TAKES_TIME and all(values[s] is not None for _p, s, _n in block.ins)):
                out.append(at)
                continue
            for _pin, source, _neg in block.ins:
                if values[source] is None and source not in seen:
                    seen.add(source)
                    ahead.append(source)
        level = ahead
    return out[:_LEAVES]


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
    return tuple(f"{net.name(s)} = {_value(values[s])}" for s in out[:_LEAVES])


def label(net, signal: int) -> str:
    """A signal's name; a net without one, by what makes it and the sheet it is on."""
    if net.name(signal):
        return net.name(signal)
    block = net.blocks[net.maker[signal]] if signal in net.maker else None
    what = _NAMELESS.get(lb.kind(block), "an unnamed signal") if block is not None else "an unnamed signal"
    return f"{what} on {net.sheet_label(signal)}"


class _Outward:
    """The signals that raise an alarm or command a device."""

    def __init__(self, net):
        self.alarms, self.commands = {}, {}
        for block in net.blocks:
            if block.code in _ALARM_POINTS:
                self._alarm(block)
            elif lb.kind(block) == "opaque":
                self._device(block, tag_dcs._device_macros().get(block.symbol))

    def _alarm(self, block) -> None:
        side = {"1": 1, "2": 0}.get(str(block.par.get("3", "")).strip())
        if side is None or not block.ins:
            return
        _pin, signal, inverted = block.ins[0]
        self.alarms.setdefault((signal, lb.flip(side) if inverted else side),
                               " ".join(str(block.par.get("2", "")).split()))

    def _device(self, block, pins) -> None:
        for pin, signal, inverted in block.ins if pins else ():
            what = _COMMANDS.get(pins.get(str(pin), ""))
            if what:
                said = " ".join(f"{block.par.get('1', '')} {block.par.get('2', '')}".split())
                self.commands.setdefault((signal, 0 if inverted else 1), []).append(f"{said}: {what}")


_OUTWARD: dict = {}


def _outward(net) -> _Outward:
    if id(net) not in _OUTWARD:
        _OUTWARD.clear()
        _OUTWARD[id(net)] = _Outward(net)
    return _OUTWARD[id(net)]


# ── carrying out the steps ───────────────────────────────────────────────────

def _set_out(model: Model):
    return logic_sim.Run(model.net, model.start, model.place, model.rules, model.ramps, model.lags, model.follows)


def _run(model: Model, steps, horizon: float, skip=(), since: tuple = ()) -> tuple:
    """(the run, its step lines, the findings the steps themselves gave). A signal in
    `skip` is not held against the logic: the run without the hold. `since` is what this
    gave for the steps before these: they go on from its end, and it stays as it is."""
    run, lines, findings = (part.copy() for part in since) if since else (_set_out(model), [], [])
    for step in sorted(steps, key=lambda s: s.at):
        run.until(step.at)
        done = _perform(run, step, model.net, lines, findings)
        for item in step.sets if done else ():
            if item.forced and item.signal in skip or any(
                    run.values[s] not in (None, v) for s, v in item.given):
                continue
            run.at(step.at + item.after, item.signal, item.value, step.text, item.hold,
                   item.lasts, item.forced)
        for move in step.moves if done else ():
            run.move(step.at, move.valve, move.to, step.text, move.lasts)
    run.until(horizon)
    return run, lines, findings


class _Runs:
    """The runs a check is made of: the steps as they are, the same without one of their
    holds, and each hold turned over. After an earlier check each goes on from where that
    one's ended, so nothing before it is worked out twice."""

    def __init__(self, model: Model, steps: tuple, horizon: float, before=None):
        self.steps = (*before.steps, *steps) if before else steps
        self._model, self._new, self._horizon = model, steps, horizon
        self._before, self._made = before._made if before else {}, {}

    def carried_out(self, skip=()) -> tuple:
        """The steps carried out, as _run gives it."""
        since = self._before.get(skip, ())
        self._made[skip] = _run(self._model, self._new if since else self.steps, self._horizon, skip, since)
        return self._made[skip]

    def turned(self, signal: int, value):
        """The run in which nothing is done but `signal` held at `value`."""
        run = self._before[signal, value].copy() if (signal, value) in self._before else None
        if run is None:
            run = _set_out(self._model)
            run.at(1.0, signal, value, hold=True, forced=True)
        run.until(self._horizon)
        self._made[signal, value] = run
        return run


def _perform(run, step: Step, net, lines: list, findings: list) -> bool:
    """Whether the logic lets the step through; what it says either way."""
    opposed = [n for n in step.needs if run.values[n.signal] not in (None, n.value)]
    if opposed:
        why = tuple(n.text + (f" ({', '.join(behind(net, run.values, n.signal))})" if n.why else "")
                    for n in opposed)
        lines.append(Line(step.at, BLOCKED, f"{step.text}: not carried out", opposed[0].signal, why,
                          listed=True))
        findings.append(Finding(BLOCKED, f"{step.text}: the DCS refuses it", step.at,
                                opposed[0].signal, why))
        return False
    lines.append(Line(step.at, STEP, step.text))
    for need in step.needs:
        if run.values[need.signal] is None:
            findings.append(Finding(
                UNKNOWN, f"{step.text}: taken as allowed, but it is not known whether “{need.text}”",
                step.at, need.signal,
                tuple(label(net, s) for s in reasons(net, run.values, need.signal))))
    findings += [Finding(NOTE, note.text, step.at, note.signal) for note in step.notes
                 if run.values[note.signal] == note.value]
    for signal in step.against:
        given = next((i.value for i in step.sets if i.signal == signal), None)
        made = run.made(signal)
        if made is not None and made != given:
            findings.append(Finding(
                DIFFERS, f"{label(net, signal)} is held at {given}, the logic gives {_value(made)}",
                step.at, signal))
    return True


# ── reading the run ──────────────────────────────────────────────────────────

def _moved(change) -> bool:
    return change.old is not None and change.new is not None


def _way(run, index: int) -> tuple:
    """What led to a change, the nearest first, by the names the design gives."""
    said = []
    for change in run.causes(index)[1:]:
        name = run.net.name(change.signal)
        if name and change.new is not None and name not in (s.rsplit(" = ", 1)[0] for s in said):
            said.append(f"{name} = {_value(change.new)}")
    return tuple(said[:_WHY])


def _value(value) -> str:
    return f"{value:g}" if isinstance(value, float) else str(value)


def _seen(run, model: Model):
    """(index, change, watch, the last value known before it) of each watched signal
    that changed, left out where what the watch depends on is known to be otherwise."""
    watched = {}
    for watch in model.watches:
        watched.setdefault(watch.signal, []).append(watch)
    now = {s: model.start.values[s] for w in model.watches for s, _v in w.given}
    known = {s: model.start.values[s] for s in watched}
    for index, change in enumerate(run.changes):
        for watch in watched.get(change.signal, ()):
            if all(now[s] in (None, v) for s, v in watch.given):
                yield index, change, watch, known[change.signal]
        if change.signal in known and change.new is not None:
            known[change.signal] = change.new
        if change.signal in now:
            now[change.signal] = change.new


def _told(run, model: Model):
    """(index, change, text, kind) of the changes that have a line of their own. One
    that comes to stand after a while of not being known counts from then on."""
    said = set()
    for index, change, watch, before in _seen(run, model):
        text, kind = (watch.on, watch.kind) if change.new else (watch.off, watch.off_kind)
        if change.new is None or not text or change.new == before or (index, text) in said:
            continue
        if before is None and kind not in _ACTS:
            continue                             # it may have been so all along
        said.add((index, text))
        yield index, change, _filled(run, watch, text, index), kind


def _filled(run, watch: Watch, text: str, index: int = -1) -> str:
    """The text with the value its figure had when change `index` came, at rest without one."""
    if watch.figure < 0:
        return text
    value = next((c.new for c in reversed(run.changes[:index + 1]) if c.signal == watch.figure),
                 run.start.values[watch.figure])
    return text.replace("{}", "not known" if value is None else f"{value:.0f} {watch.unit}".rstrip())


def _timeline(run, model: Model) -> list:
    """The watched signals that moved, and the alarms and commands of each instant."""
    unsure = {r.text for r in model.rules if not r.sure and r.text}
    told = [(index, Line(change.at, kind, text, change.signal, _way(run, index), change.text in unsure))
            for index, change, text, kind in _told(run, model)]
    named = {index for index, _line in told}
    outward, groups = _outward(model.net), {}
    for index, change in enumerate(run.changes):
        if not _moved(change):
            continue
        key = (change.signal, change.new)
        if key in outward.alarms:
            groups.setdefault((change.at, ALARM), []).append((change.signal, outward.alarms[key]))
        if key in outward.commands and index not in named:
            groups.setdefault((change.at, COMMAND), []).extend(
                (change.signal, said) for said in outward.commands[key])
    return [line for _index, line in told] + [_group(at, kind, items) for (at, kind), items in groups.items()]


def _read_out(run, model: Model, lines: list) -> list:
    """The lines with what the gauge read at each; the lines are in order of time."""
    if not model.gauge:
        return lines
    signal, unit = model.gauge
    moves, value, out = [c for c in run.changes if c.signal == signal], model.start.values[signal], []
    for line in lines:
        while moves and moves[0].at <= line.at:
            value = moves.pop(0).new
        out.append(replace(line, reads="" if value is None else f"{value:.0f} {unit}"))
    return out


def _group(at: float, kind: str, items: list) -> Line:
    said = tuple(dict.fromkeys(text for _s, text in items))
    what = "alarm" if kind == ALARM else "command"
    if len(said) == 1:
        return Line(at, kind, f"{what.capitalize()}: {said[0]}", items[0][0])
    return Line(at, kind, f"{len(said)} {what}s", items[0][0], said, listed=True)


def _effects(run, model: Model, steps=()) -> dict:
    """{watched signal: (index of the change, text)} of the first trip or runback of
    each, without those that a step of `steps` was made to bring about."""
    out = {}
    for index, change, text, kind in _told(run, model):
        if kind in _ACTS and not _meant(run, index, steps):
            out.setdefault(change.signal, (index, text))
    return out


def _by_itself(run, model: Model, steps) -> list:
    """What the DCS moves without a trip, each once."""
    first = {}
    for index, change, text, kind in _told(run, model):
        if kind == AUTO and not _meant(run, index, steps):
            first.setdefault(text, Finding(AUTO, text, change.at, change.signal, _way(run, index)))
    return list(first.values())


def _meant(run, index: int, steps) -> bool:
    """Whether the change is what the step at the root of it was for: a pump tripped
    by its button is, the same pump tripped by a lack of flow before that is not."""
    first = run.causes(index)[-1]
    return first.cause < 0 and any(run.changes[index].signal in step.meant and step.text == first.text
                                   for step in steps)


def _held_off(model: Model, runs: _Runs, had: dict) -> list:
    """What each signal held against the logic keeps from happening: in this very
    proposal, and if the signal went to its other side."""
    out, kept, steps = [], {}, runs.steps
    held = dict.fromkeys((s, i.value) for step in steps for s in step.against
                         for i in step.sets if i.signal == s)
    for signal in dict.fromkeys(s for s, _value in held):
        free = _effects(runs.carried_out(skip=(signal,))[0], model, steps)
        kept[signal] = [text for s, (_index, text) in free.items() if s not in had]
        if kept[signal]:
            out.append(Finding(DIFFERS, f"Without the hold on {label(model.net, signal)} the logic would act",
                               0.0, signal, tuple(kept[signal])))
    for signal, value in held:
        if value not in (0, 1):
            continue
        turned = _effects(runs.turned(signal, 1 - value), model)
        lost = [text for _index, text in turned.values() if text not in kept[signal]]
        if lost:
            out.append(Finding(DIFFERS, f"{label(model.net, signal)} held at {value} takes a protection "
                               f"out of service: at {1 - value} it would give", 0.0, signal, tuple(lost)))
    return out


def _undecided(run, model: Model) -> list:
    """The trips and runbacks the run left open at any time, if only for a moment: a
    trip that cannot be excluded for three seconds cannot be excluded."""
    net, came = model.net, {s: run.changes[index].at for s, (index, _text) in _effects(run, model).items()}
    out, said = {}, set()

    def add(watch, at: float, why: list, index: int = -1) -> None:
        text = _filled(run, watch, watch.on if watch.kind in _ACTS else watch.off, index)
        if text and text not in said:
            said.add(text)
            out.setdefault(tuple(label(net, s) for s in why), []).append((at, text, watch.signal))

    ends = [w for w in model.watches if w.kind in _ACTS or w.off_kind in _ACTS]
    for watch in ends:
        if model.start.values[watch.signal] is None:
            add(watch, 0.0, reasons(net, model.start.values, watch.signal))
    for index, change, watch, _before in _seen(run, model):
        if watch in ends and change.new is None and change.at < came.get(watch.signal, inf):
            add(watch, change.at, _doubt(run, index), index)
    return [Finding(UNKNOWN, "Not decided: " + "; ".join(text for _at, text, _s in items),
                    min(at for at, _text, _s in items), items[0][2], why)
            for why, items in out.items()]


def _doubt(run, index: int) -> list:
    """The signals nobody stated that made a change end in "not known"."""
    chain = run.causes(index)
    last = next((n for n, change in enumerate(chain) if change.new is not None), len(chain))
    if last < len(chain) and chain[last].old is None:
        return [chain[last].signal]              # it came from unknown, which may be a rise
    origin = chain[last - 1].signal
    return reasons(run.net, run.values, origin) or [origin]


def _unsettled(run) -> list:
    """What the run did not work out to the end."""
    out = [Finding(UNKNOWN, run.stopped)] if run.stopped else []
    if run.looping:
        nets = [s for number in sorted(run.looping) for _pin, s in run.net.blocks[number].outs]
        out.append(Finding(UNKNOWN, "The logic goes round in a circle here and was not followed to its end",
                           signal=nets[0] if nets else -1,
                           detail=tuple(label(run.net, s) for s in nets[:_LEAVES])))
    return out


def _misfits(model: Model) -> list:
    """Signals of the starting state that the logic gives another value."""
    said = {label(model.net, s): (s, f"{label(model.net, s)} is taken as {_value(kept)}, "
                                     f"the logic gives {_value(got)}")
            for s, kept, got in reversed(model.start.clashes)}
    if not said:
        return []
    return [Finding(UNKNOWN, "The state given before the first step does not fit the logic",
                    signal=next(iter(said.values()))[0], detail=tuple(text for _s, text in said.values()))]


def check(model: Model, steps, horizon: float = 600.0, after: Result = None) -> Result:
    """The steps tried on the model for `horizon` seconds. With `after`, a check of the same
    model, they come after its own and go on from its end, which saves running it again;
    the answer is about all of them."""
    runs = _Runs(model, tuple(steps), horizon, after.runs if after else None)
    steps = runs.steps
    run, step_lines, step_findings = runs.carried_out()
    findings = [*step_findings]
    had = _effects(run, model, steps)
    findings += [Finding(EFFECT, text, run.changes[index].at, signal, _way(run, index))
                 for signal, (index, text) in had.items()]
    findings += _by_itself(run, model, steps)
    findings += _held_off(model, runs, had)
    findings += _undecided(run, model)
    findings += _misfits(model)
    findings += _unsettled(run)
    if model.remarks:
        findings += model.remarks(run)
    findings.sort(key=lambda f: (_ORDER.index(f.kind), f.at))
    lines = _read_out(run, model, sorted(step_lines + _timeline(run, model), key=lambda line: line.at))
    first = findings[0].kind if findings and findings[0].kind != NOTE else CLEAR
    return Result(first, findings, lines, run, model, runs, horizon)
