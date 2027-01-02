"""core/bench_case.py -- something supposed about the plant, run on the DCS logic in time.

The line a case is written in, and the run of it on the bench of the logic sheets
(core/sheet_sim.py): the whole logic of the plant with its PIDs, integrals and filters. Data
Brain's agent writes the line from what the user said, logic_run.py runs it, and the sheet
window takes the same line to show the sheets as the run left them.

    "load = 660 net; mills = A,B,D,E; hold = on; at 0 u.target = 264 net; watch FW FLOW DMD"
    "recorded = 2023-10-12 07:30; at 10 CEP A = tripped; watch CONDR HTWL LVL"
    "LP HTR 4 LVL = 0; GEN MW(%) = 90; at 10 LP HTR 4 LVL = 50 over 20; watch LP HTR 4 LCV MV; run 120"

    <thing> = <value>                       so before it, and for long
    start <signal> = <figure>               where the output of a station or an integral stands
    set <signal> <no> = <figure>            a setting of the block that makes the signal
    at <s> <thing> = <value> [over <s>] [for <s>]
    watch <signal>                          what is wanted to be seen
    devices stay                            no motor or valve does what the logic tells it
    load, mills, feed pumps, hold, pes ...  the unit in service at a load (core/unit_case.py): its
    at <s> <step of the unit> [= <value>]   pumps, mills and load then do what the logic asks of them
    recorded = <date> <time>                the unit as the plant recorded it at that moment, by the plant's
                                            clock (core/recorded_state.py), in the place of both of these
    run <s>                                 how long it is followed

A thing is named as in core/logic_ask.py: a signal, a measurement, a KKS tag, an address, or
a device that is stopped, tripped, running, opened or closed. What nothing states is 0 when it
is on or off; a figure is not known, and `needs` names those a watched signal hangs on. With the
unit in service nothing that trips it stands, and its big machines run; what was recorded stands
as recorded. Qt-free.
"""
from __future__ import annotations

import math
import re
import time
from collections import Counter
from dataclasses import replace
from typing import NamedTuple

from core import (block_info, logic_blocks as lb, mills, plant_history, plant_model, recorded_state, sheet_sim,
                  unit_case)
from core.logic_gates import Effect
from core.logic_lookup import Device
from core.logic_net import Block

MOST_STEPS, MOST_WATCHED, LONGEST = 20, 8, 10800.0
_AFTER = 60.0                           # s a run goes on behind its last step where it does not say
_AFTER_UNIT = 600.0                     # the same with the unit in service
_AFTER_LOAD = 7200.0                    # and once its load or its mills move: each waits for the other
_RAMP = 120                             # moves a figure takes on its way, at most
_PIECE = 0.5                            # s: how soon a device answers
_SHUT, _WIDE, _CLOSE = 0.0, 100.0, 5.0  # %: how far a control valve goes, and how near its output it stands where it obeys
_INSTANT = 1e-3                         # s let go by for what is due at this very moment
_PATIENCE = 150.0                       # s a run may take to work out
_KEPT = 240                             # points of a curve
_AGAIN = 60.0                           # s within which what comes again is the same event
_EVENTS, _FIGURES, _NEEDS = 50, 12, 12  # lines told
_NOTED = 8
_PLAIN = 8                              # of the lines told those of a unit's run that move no device and not the unit
_WORDED = -2                            # comes before what moves the whole unit, -1
_FIRST = (plant_model.TRIP, plant_model.RUNBACK, plant_model.AUTO)
_SPARE = "SPARE"                        # what the design calls an output nobody uses
_SELECTS = "SELECT"                     # a choice, though as much hangs on it as on a trip
_LEFT_OUT = re.compile(r" \(left out, of the same name: .*\)$")
_NEAR = 4                               # blocks gone back through from a contact to the plant's own
_BACK = 400                             # signals gone back through for what is missing
_RECORDED = "recorded"
_STANDS = ("The plant stands as it was recorded, %s. What is said below of how it stands before the first step holds "
           "only for what was not recorded")
_TO_A_DEVICE = ("start_cmd", "stop_cmd", "open_cmd", "close_cmd")
_VALUE = re.compile(r"(?P<value>\S+)(?: +over +(?P<over>[\d.]+))?(?: +for +(?P<lasts>[\d.]+))?")
_NAMED = re.compile(r"(?P<word>start|set|watch|run|devices) +(?P<rest>.+)")
_AT = re.compile(r"at +(?P<at>[\d.]+)(?: *s)? +(?P<rest>.+)")


class CaseError(ValueError):
    """A line that cannot be run, with what to put right."""


class Step(NamedTuple):
    at: float
    thing: str
    value: str
    over: float = 0.0
    lasts: float = 0.0                  # 0: for good
    act: unit_case.Act | None = None    # a step of the unit, in the place of a thing and its value


class Setting(NamedTuple):
    signal: str
    number: str
    value: float


class Case(NamedTuple):
    before: tuple                       # ((thing, value), …)
    starts: tuple                       # ((signal, figure), …)
    settings: tuple
    steps: tuple
    watch: tuple
    obey: bool
    run: float
    unit: mills.State | None = None     # the unit in service; None: nothing is said of it
    recorded: float | None = None       # the moment of the record it starts from, seconds since 1970, GMT


class Track(NamedTuple):
    """One signal as it went."""
    name: str
    sheet: str
    ref: str
    unit: str
    on_off: bool
    points: tuple                       # ((s, value or None), …) from 0 to the end, to be joined by straight lines
    note: str = ""


class Event(NamedTuple):
    at: float
    text: str                           # "CEP A F-STP = 1 [stops CEP A]"
    sheet: str
    ref: str


class Played(NamedTuple):
    """A case as it was run."""
    case: Case
    taken: tuple                        # what the names were read as, where that is not plain
    tracks: tuple                       # the signals watched, those the steps move, then the unit's that moved
    still: dict                         # {ref: value} of the unit's that did not
    moved: tuple                        # Track of other figures that moved, the nearest first
    events: tuple
    events_left: int
    needs: tuple                        # (name, unit, sheet, ref) of figures nothing states
    notes: tuple                        # what was taken to be so
    until: float                        # s it was followed
    assumed: tuple                      # what the unit's model takes for granted, where the case has one
    limits: tuple                       # and what it does not follow
    bench: object


# ── the line ─────────────────────────────────────────────────────────────────

def parse(text: str) -> Case:
    try:
        return _parsed(text)
    except unit_case.UnitError as exc:
        raise CaseError(str(exc)) from None


def _parsed(text: str) -> Case:
    before, starts, settings, steps, watch, obey, run, unit, recorded = [], [], [], [], [], True, 0.0, {}, None
    for part in filter(None, (" ".join(p.split()) for p in text.split(";"))):
        at, named = _AT.fullmatch(part), _NAMED.fullmatch(part)
        if at:
            steps.append(_step(_number(at["at"], part), at["rest"]))
        elif not named:
            thing, value = _sides(part)
            if thing.lower() == _RECORDED:
                try:
                    recorded = plant_history.moment(value)
                except ValueError:
                    raise CaseError('"%s": write the moment as "recorded = 2023-10-12 07:30"' % part) from None
            elif thing.lower() in unit_case.WORDS:
                unit[thing.lower()] = value
            else:
                before.append((thing, value))
        elif named["word"] == "watch":
            watch.append(named["rest"])
        elif named["word"] == "run":
            run = _number(named["rest"].removesuffix("s"), part)
        elif named["word"] == "devices":
            if named["rest"] not in ("stay", "answer"):
                raise CaseError("write \"devices stay\" when no motor or valve is to do what the logic tells it")
            obey = named["rest"] == "answer"
        elif named["word"] == "start":
            thing, value = _sides(named["rest"])
            starts.append((thing, _number(value, part)))
        else:
            thing, value = _sides(named["rest"])
            signal, _, number = thing.rpartition(" ")
            if not signal or not number.isdigit():
                raise CaseError('"%s": write "set <signal> <number of the setting> = <figure>"; --block lists them' % part)
            settings.append(Setting(signal, number, _number(value, part)))
    steps.sort(key=lambda step: step.at)
    last = max((step.at + step.over + step.lasts for step in steps), default=0.0)
    acts = [step.act for step in steps if step.act]
    if recorded is not None and (before or unit):
        raise CaseError('the record says how the plant stood: leave out "%s", or have it happen, "at 0 ..."' % (
            before[0][0] if before else next(iter(unit))))
    plant = unit_case.state(unit) if unit or acts and recorded is None else None
    _check(plant, acts)
    run = run or last + (_AFTER if plant is None and recorded is None else _AFTER_LOAD if any(map(unit_case.takes_long, acts)) else _AFTER_UNIT)
    if not steps and not settings and not starts:
        raise CaseError('nothing happens in it: give a step, "at 10 <signal> = <value>"')
    if len(steps) > MOST_STEPS or len(watch) > MOST_WATCHED:
        raise CaseError("at most %d steps and %d signals to watch" % (MOST_STEPS, MOST_WATCHED))
    if not last <= run <= LONGEST:
        raise CaseError("the run has to last from its last step, %g s, to %g s at most" % (last, LONGEST))
    return Case(tuple(before), tuple(starts), tuple(settings), tuple(steps), tuple(watch), obey, run, plant,
                recorded)


def _check(unit: mills.State | None, acts: list) -> None:
    """Refuse steps that make no sense with the unit so."""
    wrong = unit_case.problem(unit, acts) if unit else ""
    if wrong:
        raise CaseError(wrong)


def write(case: Case) -> str:
    """The same line again, whole."""
    parts = ["%s = %s" % (_RECORDED, plant_history.clock(case.recorded))] if case.recorded is not None else \
        unit_case.written(case.unit) if case.unit else []
    parts += ["%s = %s" % one for one in case.before]
    parts += ["start %s = %g" % one for one in case.starts]
    parts += ["set %s %s = %g" % one for one in case.settings]
    parts += ["at %g %s" % (s.at, unit_case.write(s.act)) if s.act else
              "at %g %s = %s%s%s" % (s.at, s.thing, s.value, " over %g" % s.over if s.over else "",
                                     " for %g" % s.lasts if s.lasts else "") for s in case.steps]
    parts += ["watch %s" % name for name in case.watch] + ([] if case.obey else ["devices stay"])
    return "; ".join([*parts, "run %g" % case.run])


def said(case: Case) -> tuple:
    """(what stood before, what was done) in words."""
    before = [as_recorded(case.recorded, case.unit)] if case.recorded is not None else \
        [unit_case.words(case.unit)] if case.unit else []
    before += ["%s %s" % (name, value if _is_state(value) else "= " + value) for name, value in case.before]
    before += ["%s set out from %g" % one for one in case.starts]
    done = ["setting %s of %s = %g" % (s.number, s.signal, s.value) for s in case.settings]
    done += ["%g s: %s" % (s.at, unit_case.said(s.act)) if s.act else
             "%g s: %s %s%s%s" % (s.at, s.thing, s.value if _is_state(s.value) else "→ " + s.value,
                                  " over %g s" % s.over if s.over else "", " for %g s" % s.lasts if s.lasts else "")
             for s in case.steps]
    return ", ".join(before), "; ".join(done)


def as_recorded(when: float, unit: mills.State | None) -> str:
    """Such a start in words."""
    return "as recorded %s" % plant_history.clock(when) + (" (%s)" % unit_case.words(unit) if unit else "")


def _is_state(value: str) -> bool:
    return value[:1].isalpha()


def _sides(part: str) -> tuple:
    thing, _, value = part.rpartition("=")
    if not thing.strip() or not value.strip():
        raise CaseError('"%s" gives no value: write "<signal> = <value>"' % part)
    return thing.strip(), value.strip()


def _step(at: float, rest: str) -> Step:
    act = unit_case.act(rest)
    if act:
        return Step(at, act.key, "", 0.0, act.lasts, act)
    thing, value = _sides(rest)
    found = _VALUE.fullmatch(value)
    if found is None:
        raise CaseError('"%s" is no value: write "= 50", "= 50 over 20" or "= 1 for 5"' % value)
    return Step(at, thing, found["value"], _number(found["over"] or "0", rest), _number(found["lasts"] or "0", rest))


def _number(text: str, part: str) -> float:
    try:
        value = float(text)
    except ValueError:
        value = math.nan
    if not math.isfinite(value):
        raise CaseError('"%s": %r is no figure' % (part, text))
    return value


# ── the run ──────────────────────────────────────────────────────────────────

class _Names:
    """The signals of the logic table and those of the bench's network: one goes by what a
    signal is called and does, the other runs. They meet in the address."""

    def __init__(self, ask, plant):
        self.ask, self.table, self.words, self.plant = ask, ask.table, ask.words, plant
        self._there: dict = {}
        self._ties: dict = {}

    def here(self, signal: int):
        """The bench's number of a signal of the table; None when it has none."""
        found = self.table.signal(signal)
        return self.plant.net.signal(found.file, found.sheet_id, found.net) if found.net else None

    def there(self, signal: int):
        """The table's number of a signal of the bench; None for one inside a device's block."""
        if signal not in self._there:
            file, sheet, net = self.plant.net.ref(signal).split("|", 2)
            self._there[signal] = None if net.startswith("~") or not sheet else self.table.at(file, int(sheet), net)
        return self._there[signal]

    def taken(self, thing: str, value: str) -> tuple:
        """({signal of the bench: value}, what the name was read as) of a fact."""
        come, said = self._asked(lambda: self.ask.taken_as("%s=%s" % (thing, value)))
        facts = {self.here(signal): figure for signal, figure in come.items()}
        facts.pop(None, None)
        if not facts:
            raise CaseError("%s stands nowhere in the logic that is run" % thing)
        if "|" not in thing and not _is_state(value):
            facts.update(dict.fromkeys(self._namesakes(thing, facts), float(value)))
            said = _LEFT_OUT.sub("", said)          # the lookup's word: here they are given it too
        return facts, said

    def _namesakes(self, name: str, facts: dict) -> list:
        """The other figures called so that do not follow by themselves from those told: each
        controller works GEN MW(%) out for its own PIDs. Not what those are made of, which is
        the count the transmitter sends."""
        like = [self.here(s) for s in self.table.named(name) if not self.table.signal(s).logic]
        like = [s for s in like if s is not None and s not in facts and not self.plant.is_on_off(s)]
        return [s for s in like if s not in self._tied(facts)] if like else []

    def _tied(self, facts: dict) -> set:
        key = frozenset(facts)
        if key not in self._ties:
            self._ties[key] = self.plant.ahead(facts).keys() | self.plant.behind(facts).keys()
        return self._ties[key]

    def found(self, name: str) -> list:
        """The signals of the bench a name to watch, to start or to set stands for."""
        things = self._asked(lambda: self.ask.things(name))
        signals = [things[0].outputs[pin] for pin in _TO_A_DEVICE if pin in things[0].outputs] \
            if isinstance(things[0], Device) else things[:1]
        found = [s for s in map(self.here, signals) if s is not None]
        if not found:
            raise CaseError("%s stands nowhere in the logic that is run" % name)
        return found

    @staticmethod
    def _asked(question):
        try:
            return question()
        except LookupError as exc:
            raise CaseError(str(exc)) from None

    def name(self, signal: int) -> str:
        there = self.there(signal)
        found = self.table.signal(there).name if there is not None else ""
        return found or self.plant.net.name(signal)

    def unit(self, signal: int) -> str:
        there = self.there(signal)
        units = Counter(limit.unit for limit in self.table.bounds(there) if limit.unit not in ("", "-")) \
            if there is not None and not self.table.signal(there).logic else None
        return units.most_common(1)[0][0] if units else ""

    def place(self, signal: int) -> tuple:
        return self.plant.net.sheet_label(signal), self.plant.net.ref(signal)


def play(folder: str, case: Case, ask, report=None, until: float = None) -> Played:
    """Run a case, to its end or `until` a time; `ask` (logic_ask.Ask) reads its names."""
    plant = sheet_sim.plant(folder, report)
    names, taken, facts = _Names(ask, plant), [], {}
    for thing, value in case.before:
        come, said_so = names.taken(thing, value)
        facts.update(come)
        taken.append(said_so)
    unit = _unit(names, plant, case.unit) if case.unit else None
    if case.recorded is not None:
        state, unit = _recorded(names, plant, case.recorded, [step.act for step in case.steps if step.act])
        case = case._replace(unit=state)
    steps = []
    for step in case.steps:
        if step.act:
            steps.append((step, mills.step(plant.net, case.unit, *step.act)))
            continue
        come, said_so = names.taken(step.thing, step.value)
        steps.append((step, come))
        taken.append(said_so)
    watched = list(dict.fromkeys(s for name in case.watch for s in names.found(name)))
    led = list(dict.fromkeys(next(iter(come)) for step, come in steps if not step.act))
    by = {s for step, come in steps for s in ((one.signal for one in come.sets) if step.act else come)}
    bench = sheet_sim.Bench(folder, facts=facts, toward=watched, unit=unit, by=by)
    started = {_set_out(bench, plant, names, name, figure) for name, figure in case.starts}
    for setting in case.settings:
        _set(bench, plant, names, setting)
    run = _Run(bench, names, case, facts, steps, by)
    run.drives()
    bench.run.changes.clear()
    bench.mark = bench._seen = 0
    first, at_work = list(bench.run.values), set(bench.live)
    standing = _standing(case.unit, unit, first) if case.unit else []
    until = run.through(case.run if until is None else min(until, case.run))
    curves = _curves(bench, first)
    shown = list(dict.fromkeys([*watched, *led]))
    told = {names.name(signal) for signal in shown}
    shown += [s for s in unit.shows if s in curves and names.name(s) not in told] if unit else []
    tracks = [_track(bench, names, s, curves, first, until) for s in shown]
    needs = _needs(bench, plant, names, watched, run.moved_by_hand)
    still = {names.place(s)[1]: first[s] for s in unit.shows if s not in shown} if unit else {}
    return Played(case, tuple(dict.fromkeys(filter(None, taken))), tuple(tracks), still,
                  _others(bench, names, curves, first, until, {*shown, *run.moved_by_hand}),
                  *_events(bench, names, {*watched, *led, *run.moved_by_hand}, at_work,
                           plant_model.told(bench.run, unit.watches, first) if unit else []), needs,
                  tuple(standing + run.notes + (unit.remarks(bench.run) if case.unit else [])
                        + _notes(bench, plant, names, watched, started) + run.followed()),
                  until, *((unit.assumed, unit.limits) if unit else ((), ())), bench)


def _unit(names: _Names, plant, state: mills.State):
    """The unit in service: what its model says, and where nothing else does that none of the
    events that trip it stands and that its big machines run."""
    table, stands = names.table, []
    for there in table.events():
        signal = names.here(there)
        if signal is not None and _SELECTS not in plant.net.name(signal):
            stands.append((signal, 0))
    for name in unit_case.RUNNING:
        for device in table.device_named(name):
            stands += [(names.here(s), value) for s, value in table.contacts(device, "running").items()
                       if names.here(s) is not None]
    return replace(mills.model(plant.net, state), stands=tuple(stands))


def _recorded(names: _Names, plant, when: float, acts: list = ()) -> tuple:
    """(mills.State or None, the plant_model.Model) of the plant as it was recorded. Where the unit is none
    that core/mills.py describes, nothing but the logic answers, and no step of it can be taken."""
    try:
        found = recorded_state.at(plant, when)
    except LookupError as exc:
        raise CaseError(str(exc)) from None
    state, why_not = recorded_state.unit(plant, found)
    if state is None and acts:
        raise CaseError("%s: at that moment %s" % (unit_case.said(acts[0]), why_not))
    _check(state, acts)
    unit = recorded_state.model(found, _unit(names, plant, state) if state else None)
    left = () if state else ("No pump, mill or load answers to the logic: at that moment %s" % why_not,)
    return state, replace(unit, assumed=(_STANDS % plant_history.clock(when), *left, *unit.assumed))


def stood(folder: str, when: float, ask) -> tuple:
    """(a bench that stands as the plant was recorded, that in words)."""
    plant = sheet_sim.plant(folder)
    state, unit = _recorded(_Names(ask, plant), plant, when)
    return sheet_sim.Bench(folder, facts={}, unit=unit), as_recorded(when, state)


def _standing(state: mills.State, unit, first: list) -> list:
    """The trips that stand before anything is done, but for those of pumps that do not run:
    the case asks for a unit that cannot run so."""
    still = tuple(name for key, name in unit_case.PUMPS.items() if not getattr(state, key))
    said = [watch.on.replace("{}", "").strip() for watch in unit.watches
            if watch.kind in (plant_model.TRIP, plant_model.RUNBACK) and first[watch.signal] == 1
            and not watch.on.startswith(still or ("\n",)) and all(first[s] in (None, v) for s, v in watch.given)]
    return ["STANDS FROM THE START, before anything is done: " + "; ".join(said[:_NOTED])] if said else []


class _Run:
    """The steps of a case carried out on a bench."""

    def __init__(self, bench, names: _Names, case: Case, facts: dict, steps: list, by: set):
        self.bench, self.names, self.case, self.facts = bench, names, case, facts
        self.moved_by_hand = by
        self.notes: list = []
        self._seen, self._answered = 0, {}
        self._follow: dict = {}         # {signal of a position: the output it follows}
        self._todo = []                 # [(when, turn, step, {signal: value}, kind)], in order
        for turn, (step, come) in enumerate(steps):
            self._todo.append((step.at, turn, step, come, "act" if step.act else "begin"))
            if step.lasts and not step.act:
                self._todo.append((step.at + step.over + step.lasts, turn, step, come, "end"))
        self._todo.sort(key=lambda one: one[:2])

    def through(self, end: float) -> float:
        bench, began = self.bench, time.monotonic()
        while True:
            acts = bool(self._todo) and self._todo[0][0] <= end + 1e-9
            due = self._todo[0][0] if acts else end
            if due <= bench.now + 1e-9:
                if not acts:
                    return bench.now
                self._do(*self._todo.pop(0))
                continue
            ahead = bench.next_due()
            piece = _PIECE if bench.going else math.inf if ahead is None else max(ahead - bench.now, _INSTANT)
            bench.advance(min(piece, due - bench.now), anew=False)
            self._answer()
            if bench.run.stopped or time.monotonic() - began > _PATIENCE:
                self.notes.append("The run ended at %.4g s: %s" % (
                    bench.now, bench.run.stopped or "it took too long to work out; ask for a shorter one"))
                return bench.now

    def _do(self, _at: float, turn: int, step: Step, come, what: str) -> None:
        bench = self.bench
        if what == "act":
            self._act(come)
        elif what == "end":
            back = {s: self.facts[s] for s in come if s in self.facts}
            for signal in come:
                if signal not in back:
                    bench.let_go(signal)
            if back:
                bench.hold_all(back)
        elif what == "begin" and step.over:
            stood = {s: bench.value(s) for s in come}
            if None in stood.values():
                raise CaseError('%s: say where it stood before, "%s = <figure>", or it cannot go from there' % (
                    step.thing, step.thing))
            count = max(1, min(_RAMP, math.ceil(step.over / _PIECE)))
            self._todo += [(step.at + step.over * i / count, turn, step,
                            {s: stood[s] + (to - stood[s]) * i / count for s, to in come.items()}, "on")
                           for i in range(1, count + 1)]
            self._todo.sort(key=lambda one: one[:2])
        else:
            bench.hold_all(come)
        self._answer()

    def _act(self, step: plant_model.Step) -> None:
        """A step of the unit, where the logic lets it through."""
        bench, run = self.bench, self.bench.run
        opposed = [need for need in step.needs if run.values[need.signal] not in (None, need.value)]
        if opposed:
            self.notes.append("%.4g s: %s: NOT CARRIED OUT, the DCS refuses it: %s" % (bench.now, step.text, "; ".join(
                need.text + (" (%s)" % ", ".join(plant_model.behind(run.net, run.values, need.signal)) if need.why else "")
                for need in opposed)))
            return
        self.notes += ["%.4g s: %s" % (bench.now, note.text) for note in step.notes
                       if run.values[note.signal] == note.value]
        for one in step.sets:
            if all(run.values[s] in (None, value) for s, value in one.given):
                run.at(bench.now + one.after, one.signal, one.value, step.text, one.hold, one.lasts)
        for move in step.moves:
            run.move(bench.now, move.valve, move.to, step.text, move.lasts)
        bench.advance(0.0, anew=False)

    def drives(self) -> None:
        """Have each control valve stand where its station puts it: one whose position nothing states, and
        one that was recorded where its station had it, once that gives something else."""
        if not self.case.obey:
            return
        bench, moved = self.bench, {}
        for told, given in bench.positions():
            stands, output, before = bench.value(told), bench.value(given), bench.run.start.values[given]
            if output is None:
                continue
            if told not in self._follow and told not in bench.held and (
                    stands is None or before is not None and abs(stands - _travel(before)) <= _CLOSE):
                self._follow[told] = given
                self.moved_by_hand.add(told)
            if self._follow.get(told) == given and _travel(output) != stands and (
                    stands is None or told in bench.held or output != before):
                moved[told] = _travel(output)
        if moved:
            bench.hold_all(moved)

    def followed(self) -> list:
        """What is to be said of it."""
        names = list(dict.fromkeys(filter(None, map(self.names.name, self._follow.values()))))
        more = " and %d more" % (len(names) - _NOTED) if len(names) > _NOTED else ""
        return ["The valve is taken to stand at once where it is told to: " + ", ".join(names[:_NOTED]) + more] \
            if names else []

    def _answer(self) -> None:
        """Have the devices do what they were told since the last time: their contacts move."""
        self.drives()
        changes, names = self.bench.run.changes, self.names
        told = [change for change in changes[self._seen:] if change.new in (0, 1) and self.bench.is_on_off(change.signal)]
        self._seen = len(changes)
        if not self.case.obey or not told:
            return
        effects = [Effect(there, change.new, 0.0, 0.0) for change in told
                   if (there := names.there(change.signal)) is not None]
        for number, way in names.table.told_to(effects).items():
            if self._answered.get(number) == way:
                continue
            self._answered[number] = way
            device = names.table.device(number)
            contacts = {names.here(s): v for s, v in names.table.contacts(device, way).items()}
            if any(map(self._ruled, contacts)):
                continue                        # the unit's model says what it does, and when
            contacts = {s: v for s, v in contacts.items() if s is not None and self.bench.value(s) != v}
            if contacts:
                self.bench.hold_all(contacts)
                self.moved_by_hand |= contacts.keys()
                self.notes.append("%.4g s: %s is taken to be %s at once, as told" % (
                    self.bench.now, names.table.known_by(device), way))

    def _ruled(self, signal) -> bool:
        """Whether a contact is one the unit's model moves, or made of such: a pair of dampers
        tells of itself by one signal."""
        net, ruled, level = self.bench.plant.net, self.bench.run.ruled, {signal}
        for _turn in range(_NEAR if ruled else 0):
            if level & ruled:
                return True
            level = {s for at in level if at in net.maker for _pin, s, _neg in net.blocks[net.maker[at]].ins}
        return False


def _travel(output: float) -> float:
    """Where a control valve stands on an output, which goes a little beyond both its ends."""
    return min(max(output, _SHUT), _WIDE)


def _maker(bench, plant, signal: int, wanted) -> int | None:
    """The signal of the block that makes one, where it is a block `wanted`; gone back to
    through what only hands a figure on."""
    for _turn in range(12):
        here, made = plant.makes.get(signal), plant.net.maker.get(signal)
        if here is not None and wanted(plant.worked[here].code):
            return signal
        if made is None or lb.kind(plant.net.blocks[made]) not in ("pass", "point", "hold", "any"):
            return None
        signal = plant.net.blocks[made].ins[0][1] if plant.net.blocks[made].ins else signal
    return None


def _set_out(bench, plant, names: _Names, name: str, figure: float) -> int:
    def begins(code: str) -> bool:
        return code in block_info.STATIONS or sheet_sim.control_blocks.can_start(code)

    signal = _maker(bench, plant, names.found(name)[0], begins)
    if signal is None or not bench.start_at((signal,), plant.worked[plant.makes[signal]].code, figure):
        raise CaseError('"start %s": neither a station nor an integral makes it. Give it as "%s = %g" to hold it, or '
                        "start the station before it" % (name, name, figure))
    return plant.makes[signal]


def _block(plant, signal: int) -> Block | None:
    """The block that makes a signal, as the design has it."""
    here, made = plant.makes.get(signal), plant.net.maker.get(signal)
    return plant.worked[here] if here is not None else plant.net.blocks[made] if made is not None else None


def _set(bench, plant, names: _Names, setting: Setting) -> None:
    signal = names.found(setting.signal)[0]
    block = _block(plant, signal)
    if block is None or setting.number not in block.par or not bench.set_setting(
            (signal,), block.code, setting.number, "%r" % setting.value):
        raise CaseError("setting %s of what makes %s cannot be given another value here; --block lists its settings" % (
            setting.number, setting.signal))


# ── what came of it ──────────────────────────────────────────────────────────

def _curves(bench, first: list) -> dict:
    """{signal: [(s, value)]} of all that moved, each from its value at the start: a figure's
    last of each moment, and every turn of what is on or off, whose pulse may take no time."""
    out: dict = {}
    for change in bench.run.changes:
        points = out.setdefault(change.signal, [(0.0, first[change.signal])])
        same = points[-1][0] >= change.at - 1e-6
        if same and not (change.new in (0, 1) and points[-1][1] in (0, 1) and bench.is_on_off(change.signal)):
            points[-1] = (points[-1][0], change.new)
        else:
            points.append((change.at, change.new))
    return out


def _drawn(points: list, until: float) -> list:
    """The points of a curve such that straight lines between them are right: a value that
    stood for a while stands until it is another, where one that moves goes from step to step,
    the first of them as well."""
    out = points[:1]
    for before, point, after in zip(points, points[1:], [*points[2:], (math.inf, None)]):
        if point[0] - before[0] > 1.5 * _PIECE:
            moving = after[0] - point[0] < 1.5 * _PIECE and None not in (before[1], point[1], after[1]) \
                and abs(point[1] - before[1]) <= 2 * abs(after[1] - point[1])
            out.append((point[0] - _PIECE * moving, before[1]))
        out.append(point)
    return _to_the_end(out, until)


def _to_the_end(points: list, until: float) -> list:
    return points if points[-1][0] >= until else [*points, (until, points[-1][1])]


def _thinned(points: list, until: float) -> tuple:
    """A curve in no more than _KEPT points, its lowest and highest among them."""
    if len(points) <= _KEPT:
        return tuple(points)
    width, out, at = until / (_KEPT / 3) or 1.0, [], 0
    while at < len(points):
        end = at
        while end < len(points) and points[end][0] < points[at][0] + width:
            end += 1
        part = points[at:end]
        known = [p for p in part if p[1] is not None]
        kept = {part[0], part[-1], *((min(known, key=lambda p: p[1]), max(known, key=lambda p: p[1])) if known else ())}
        out += sorted(kept, key=lambda p: p[0])
        at = end
    return tuple(out)


def _track(bench, names: _Names, signal: int, curves: dict, first: list, until: float) -> Track:
    on_off = bench.is_on_off(signal)
    points = curves.get(signal) or [(0.0, first[signal])]
    points = tuple(_to_the_end(points[:_KEPT], until)) if on_off else _thinned(_drawn(points, until), until)
    here = bench.plant.makes.get(signal)
    amount = here is not None and bench.plant.worked[here].code in ("4095", "4096") and \
        dict((s, pin) for pin, s in bench.plant.worked[here].outs)[signal] == 7
    sheet, ref = names.place(signal)
    return Track(names.name(signal) or "unnamed signal " + ref.rpartition("|")[2], sheet, ref, names.unit(signal), on_off,
                 points, "change of the output at each 0.5 s, not where it stands" if amount else "")


def _others(bench, names: _Names, curves: dict, first: list, until: float, but: set) -> tuple:
    """The other figures with a name that moved from where they stood, one of each name."""
    out, seen = [], {_SPARE, *(names.name(signal) for signal in but)}
    for signal, points in curves.items():
        if signal in but or points[0][1] is None or bench.is_on_off(signal) or len(out) >= _FIGURES:
            continue
        name = names.name(signal)
        if name and name not in seen and points[-1][1] != points[0][1]:
            seen.add(name)
            out.append(_track(bench, names, signal, curves, first, until))
    return tuple(out)


def _events(bench, names: _Names, but: set, at_work: set, told: list) -> tuple:
    """([Event], how many more) of what went on or off and has a name: first what the unit's
    model has words for (`told`), then what moves a device or the whole unit, then the rest by
    time, of which a change of load turns hundreds. What a station says of itself the first time
    something reaches it (`at_work`: those at work before) is no event. One that comes again
    within `_AGAIN` is told where it came first, with how often."""
    found, seen, again, said, events, makes = [], set(), {}, {}, names.table.events(), bench.plant.makes
    waking = {s for s, number in makes.items()
              if number not in at_work and bench.plant.worked[number].code in block_info.STATIONS}
    worded = {one.index for one in told}
    for one in told:
        change = bench.run.changes[one.index]
        found.append((_WORDED - (one.kind in _FIRST), change.at, len(found), Event(change.at, one.text, *names.place(change.signal))))
    for index, change in enumerate(bench.run.changes):
        if change.new not in (0, 1) or change.old == change.new or change.signal in but or index in worded \
                or change.old is None or not bench.is_on_off(change.signal):
            continue
        if change.signal in waking:
            waking.discard(change.signal)
            continue
        there = names.there(change.signal)
        name = names.name(change.signal)
        if there is None or not name or (name, round(change.at, 1)) in seen:
            continue                            # a command that ends as it is obeyed is told once
        seen.add((name, round(change.at, 1)))
        place, times, last = again.get((name, change.new), (0, 0, -_AGAIN))
        if change.at - last < _AGAIN:
            again[name, change.new] = place, times + 1, change.at
            found[place] = (*found[place][:3], found[place][3]._replace(text="%s, %d times until %.4g s%s" % (
                said[place][0], times + 1, change.at, said[place][1])))
            continue
        again[name, change.new] = len(found), 1, change.at
        acts, weight = names.words.acts(there, change.new)
        weight = -1 if change.new and there in events else weight
        said[len(found)] = "%s = %d" % (name, change.new), " [%s]" % ", ".join(acts) if acts else ""
        found.append((weight, change.at, len(found), Event(change.at, "".join(said[len(found)]),
                                                           *names.place(change.signal))))
    found.sort(key=lambda one: one[:3])
    kept = found[:_EVENTS]
    if told:
        plain = [one for one in kept if one[0] >= 0 and not one[3].text.endswith("]")]
        kept = [one for one in kept if one not in plain[_PLAIN:]]
    return tuple(event for *_order, event in sorted(kept, key=lambda one: one[1:3])), len(found) - len(kept)


def _unknown_behind(bench, plant, signal: int) -> list:
    """The signals that keep one from being known: those its block cannot do without."""
    values = bench.run.values
    here, made = plant.makes.get(signal), plant.net.maker.get(signal)
    if here is not None:
        block = plant.worked[here]
        if block.code in sheet_sim.control_blocks.CODES:
            pins = lb.read(block, values)
            control = sheet_sim.control_blocks.Control(block.code, pins, None)
            control.step(pins, sheet_sim._setting(block, {}, plant.taken[here], values), 0.0)
            wanted = {plant.taken[here].get(at) for at in control.missing if isinstance(at, str)}
            return [s for pin, s, _neg in block.ins if pin in control.missing] + [s for s in wanted if s is not None]
        return [s for _pin, s, _neg in block.ins if values[s] is None and not bench.is_on_off(s)]
    if made is None:
        return []
    block = plant.net.blocks[made]
    sources = [(pin, s) for pin, s, _neg in block.ins if values[s] is None]
    if lb.kind(block) == "transfer":
        way = lb.read(block, values).get(lb.switch_pin(block) or 1)
        chosen = [(pin, s) for pin, s in sources if way is not None and pin == (2 if way else 3)]
        sources = chosen or sources
    return [s for _pin, s in sources]


def _needs(bench, plant, names: _Names, watched: list, moved: set) -> tuple:
    """The figures nothing states that keep the watched signals from being known. Of a way back
    the first with a name is told, since to state it is enough -- but for one the steps act on:
    stated, it would no longer move."""
    missing = [s for s in watched if bench.value(s) is None]
    ahead = plant.ahead(moved) if missing else {}
    out, seen, waiting = [], set(missing), list(missing)
    while waiting and len(out) < _NEEDS and len(seen) < _BACK:
        signal = waiting.pop(0)
        behind = [s for s in _unknown_behind(bench, plant, signal) if s not in seen]
        name = names.name(signal)
        if signal not in missing and (not behind or name and signal not in ahead):
            out.append((name or "a signal with no name", names.unit(signal), *names.place(signal)))
            continue
        seen.update(behind)
        waiting += behind
    return tuple(dict.fromkeys(out))


def _notes(bench, plant, names: _Names, watched: list, started: set) -> list:
    """What the stations and the integrals behind the watched signals were taken to have."""
    notes, behind = [], plant.behind(watched)
    away = {number: [behind[s] for _pin, s in plant.worked[number].outs if s in behind and s not in bench.held]
            for number in bench.live}           # what the case holds, no station gives
    for _away, number in sorted((min(far), number) for number, far in away.items() if far):
        if len(notes) >= _NOTED:
            break
        block = plant.worked[number]
        signals = tuple(s for _pin, s in block.outs)
        name = next(filter(None, map(names.name, signals)), "") or names.place(signals[0])[0]
        if number not in started and bench.from_nought(signals, block.code):
            notes.append('%s set out from 0: nothing says where it stood. "start %s = <figure>" does' % (
                name, names.plant.net.ref(signals[0])))
        if block.code in block_info.STATIONS:
            left = bench.missing(signals, block.code)
            said = [] if bench.found(number) else ["is in automatic"]
            said += ["takes as 0 or as no limit: " + ", ".join(left)] if left else []
            notes += ["The station of %s %s" % (name, "; ".join(said))] if said else []
    return notes


# ── one block ────────────────────────────────────────────────────────────────

class Wire(NamedTuple):
    pin: int
    called: str                         # what the manual calls the pin
    inverted: bool
    name: str                           # of the signal on it, "" where it has none
    sheet: str
    ref: str
    value: object                       # of a figure that is known with nothing stated: a constant mostly


class Made(NamedTuple):
    """What makes a signal."""
    name: str
    sheet: str
    ref: str
    about: block_info.About | None      # None: no block of the design makes it
    ins: tuple                          # of Wire
    outs: tuple


def made_by(folder: str, name: str, ask) -> tuple:
    """The block behind each signal a name stands for: its settings as the DCS has them, its pins."""
    plant = sheet_sim.plant(folder)
    names = _Names(ask, plant)

    def wire(block, pin: int, signal: int, inverted: bool, made: bool = False) -> Wire:
        return Wire(pin, block_info.called(block.code, pin, made), inverted, names.name(signal), *names.place(signal),
                    None if made or plant.is_on_off(signal) else plant.start.values[signal])

    out = []
    for signal in names.found(name):
        block = _block(plant, signal)
        out.append(Made(names.name(signal) or name, *names.place(signal),
                        *((None, (), ()) if block is None else (
                            block_info.about(block.code, block.par, block.symbol),
                            tuple(wire(block, *one) for one in block.ins),
                            tuple(wire(block, pin, s, False, True) for pin, s in block.outs)))))
    return tuple(out)
