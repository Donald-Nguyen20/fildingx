"""core/proposal_case.py — an operating proposal written as one line.

    running A,B,M; load 600; 0 a.trip; 300 b.trip

The state of the plant before it, then its steps: when (seconds), what (the keys of
feed_pumps.ACTIONS), the value it takes, and for how long. Data Brain writes this
line from what the user said in their own words (proposal_check.py runs it), and the
Check Proposal window shows the same line as fields: both read, check and run it
here, so that they cannot disagree.

`Checker` runs a case and asks the question nobody should have to think of: which
pump can be lost after it, and what the logic does then. Qt-free.
"""
from __future__ import annotations

import itertools
import re
import threading
from dataclasses import dataclass, field, replace

from core import feed_pumps, logic_net, logic_sim, proposal as pr

LONGEST = 3600                          # s: the latest step and the longest duration
MAX_STEPS = 12
AFTER = 600.0                           # s followed after the last step
GAP = 10.0                              # s between two pumps lost one after the other
RANGE = {"MW": (0.0, 700.0, 0), "rpm": (0.0, 7000.0, 0), "t/h": (0.0, 1500.0, 0),
         "mm": (-4000.0, 2000.0, 0), "MPag": (0.0, 1.0, 3)}     # lowest, highest, decimals
STATE_RANGE = {"load": (0, 700, "MW"), "speed": (3000, 6300, "rpm"), "travel": (5, 600, "s")}
NAMES = {"a": "T-BFP A", "b": "T-BFP B", "m": "M-BFP"}

_LOSS = {"a": "a.trip", "b": "b.trip", "m": "m.motor"}      # how each pump is lost
_NUMBER = r"[-+]?\d+(?:\.\d+)?"
_STEP = re.compile(rf"(?P<at>{_NUMBER})\s*s?\s+(?P<key>[abmu]\.\w+)(?P<rest>.*?)"
                   rf"(?:\s+for\s+(?P<lasts>{_NUMBER})\s*s?)?", re.I | re.S)
_VALUE = re.compile(rf"({_NUMBER})\s*(\S*)")


class CaseError(ValueError):
    """The line does not say a proposal that can be tried; the text says why."""


@dataclass(frozen=True)
class Pick:
    """A step as chosen: the arguments of feed_pumps.step."""
    key: str
    at: float
    value: float = 0.0
    lasts: float = 0.0
    ref: str = ""


@dataclass(frozen=True)
class Case:
    state: feed_pumps.State
    picks: tuple
    unsaid: tuple = field(default=(), compare=False)     # parts of the state the line leaves out


# ── the line ─────────────────────────────────────────────────────────────────

def parse(text: str) -> Case:
    """The case a line says. Raises CaseError with what is wrong in it."""
    said, picks = {}, []
    for part in (p.strip() for p in text.split(";")):
        if not part:
            continue
        word, _space, rest = part.partition(" ")
        if word.lower() == "running" or word.lower() in STATE_RANGE:
            if word.lower() in said:
                raise CaseError(f"“{word}” is given twice")
            said[word.lower()] = rest.strip()
        else:
            picks.append(_pick(part))
    state = feed_pumps.State(**(_running(said["running"]) if "running" in said else {}),
                             **{name: _amount(name, said[name]) for name in STATE_RANGE if name in said})
    picks.sort(key=lambda p: p.at)
    wrong = problem(state, picks)
    if wrong:
        raise CaseError(wrong)
    return Case(state, tuple(picks), tuple(n for n in ("running", *STATE_RANGE) if n not in said))


def _running(text: str) -> dict:
    names = [n for n in re.split(r"[\s,+&]+", text.lower()) if n]
    strange = [n for n in names if n not in NAMES]
    if strange or not names:
        raise CaseError(f"running takes A, B and M, as in “running A,B”, not “{text}”")
    return {key: key in names for key in NAMES}


def _amount(name: str, text: str) -> float:
    low, high, unit = STATE_RANGE[name]
    m = _VALUE.fullmatch(text)
    if not m or m.group(2).lower() not in ("", unit.lower()):
        raise CaseError(f"{name} takes a number in {unit}, not “{text}”")
    return _within(name, float(m.group(1)), low, high, 0, unit)


def _within(what: str, value: float, low: float, high: float, decimals: int, unit: str) -> float:
    if not low <= value <= high:
        raise CaseError(f"{what}: {value:g} {unit} is outside {low:g} to {high:g} {unit}")
    return float(round(value, decimals))


def _pick(part: str) -> Pick:
    m = _STEP.fullmatch(part)
    if not m:
        raise CaseError(f"“{part}” is not a step: write “<seconds> <what> [value] [for <seconds>]”, "
                        "as in “60 a.flow 200 for 30”")
    key, rest = m.group("key").lower(), m.group("rest").strip()
    action = feed_pumps.BY_KEY.get(key)
    if action is None:
        raise CaseError(f"There is no step “{key}”; there are {', '.join(feed_pumps.BY_KEY)}")
    if m.group("lasts") and not action.lasting:
        raise CaseError(f"{key} takes no duration")
    at = _within(key, float(m.group("at")), 0, LONGEST, 0, "s")
    lasts = _within(f"{key} for", float(m.group("lasts") or 0), 0, LONGEST, 0, "s")
    if action.signal:
        if rest.count("|") != 2:
            raise CaseError(f"{key} takes the ref of a signal, “<db file>|<sheet>|<net>”, not “{rest}”")
        return Pick(key, at, 0.0, lasts, rest)
    return Pick(key, at, _step_value(action, rest), lasts)


def _step_value(action, rest: str) -> float:
    if not action.unit:
        if rest:
            raise CaseError(f"{action.key} takes no value: “{rest}”")
        return 0.0
    m = _VALUE.fullmatch(rest)
    if not m or m.group(2).lower() not in ("", action.unit.lower()):
        raise CaseError(f"{action.key} needs a value in {action.unit}" + (f", not “{rest}”" if rest else ""))
    low, high, decimals = RANGE[action.unit]
    return _within(action.key, float(m.group(1)), low, high, decimals, action.unit)


def write(case: Case) -> str:
    """The line that says the case; parse() reads it back."""
    state = case.state
    head = [f"running {','.join(k.upper() for k in NAMES if getattr(state, k))}",
            *(f"{name} {getattr(state, name):g}" for name in STATE_RANGE)]
    return "; ".join(head + [_written(p) for p in case.picks])


def _written(pick: Pick) -> str:
    value = f" {pick.value:g}" if feed_pumps.BY_KEY[pick.key].unit else f" {pick.ref}" if pick.ref else ""
    return f"{pick.at:g} {pick.key}{value}" + (f" for {pick.lasts:g}" if pick.lasts else "")


# ── what makes sense ─────────────────────────────────────────────────────────

def problem(state: feed_pumps.State, picks) -> str:
    """Why the steps cannot be tried from that state, or ""."""
    if not (state.a or state.b or state.m):
        return "At least one pump must be running before the first step."
    if not picks:
        return "There is no step: say what is done, and when."
    if len(picks) > MAX_STEPS:
        return f"{len(picks)} steps: {MAX_STEPS} are the most."
    before = []
    for pick in sorted(picks, key=lambda p: p.at):
        action = feed_pumps.BY_KEY[pick.key]
        if not _fits(action, state, before):
            runs = "already runs" if action.needs.startswith("!") else "does not run"
            return f"“{action.group}: {action.text}” does not fit at {pick.at:g} s: the pump {runs}."
        if action.signal and not pick.ref:
            return f"“{action.text}” needs a signal."
        before.append(pick.key)
    return ""


def _fits(action, state: feed_pumps.State, before: list) -> bool:
    """Whether the step makes sense there; the M-BFP may have been started or stopped by
    a step before it. A T-BFP is never started here: running it up is not in the model."""
    moved = [key for key in before if key in ("m.start", "m.stop", "m.motor")]
    if action.group == NAMES["m"] and moved:
        return feed_pumps.fits(action, feed_pumps.State(m=moved[-1] == "m.start"))
    return feed_pumps.fits(action, state)


def start_text(state: feed_pumps.State) -> str:
    """The plant before the first step, in words."""
    running = ", ".join(name for key, name in NAMES.items() if getattr(state, key))
    return f"{running} running, {state.load:g} MW, {state.speed:g} rpm"


# ── the check ────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Loss:
    """A pump, or two, lost after the proposal, and what the logic makes of it."""
    lost: str                        # which, and in what order where it makes a difference
    at: float                        # when the last of them is lost
    acts: tuple                      # what follows, the trips and runbacks: lines of the run
    notes: tuple                     # findings the proposal alone did not give, those acts aside

    def said(self) -> list:
        """What follows, a line each; the seconds count from the last loss."""
        lines = [f"+{round(act.at - self.at, 1):g} s {act.text}" for act in self.acts]
        lines += [f.text + (": " + "; ".join(f.detail) if f.detail else "") for f in self.notes]
        return lines or ["no new runback or MFT: the one the proposal itself caused still stands"]


class Checker:
    """Runs cases on one network; the order of its blocks and the last plant at rest,
    which are most of the work, are kept. One case at a time."""

    def __init__(self, net):
        self.net = net
        self._place = logic_sim.order(net)
        self._state = self._model = None
        self._lock = threading.Lock()

    def check(self, case: Case, after: float = AFTER) -> pr.Result:
        """Raises feed_pumps.ModelError when the plant cannot be as the case says."""
        for pick in case.picks:
            if pick.ref and self.net.by_ref(pick.ref) is None:
                raise CaseError(f"There is no signal “{pick.ref}”: take the ref logic_query gives")
        with self._lock:
            model = self._plant(case.state)
            steps = [feed_pumps.step(self.net, case.state, p.key, p.at, p.value, p.lasts, p.ref)
                     for p in case.picks]
            return pr.check(model, steps, _end(case) + after)

    def losses(self, case: Case, result: pr.Result) -> list:
        """What follows when a pump that still runs at the end of the case is lost, each
        and, of three, each two: one after the other and at once, which the logic can take
        differently (it holds "both T-BFPs run" for 1 s)."""
        runs = feed_pumps.running(self.net, result.run.values)
        left = [key for key in NAMES if runs[key]]
        known = {(f.kind, f.text) for f in result.findings}
        out = [self._loss(case, known, NAMES[key], (key,)) for key in left] if len(left) > 1 else []
        for a, b in itertools.combinations(left, 2) if len(left) > 2 else ():
            first, second = NAMES[a], NAMES[b]
            out += _merged(f"{first} and {second}", (
                self._loss(case, known, f"{first}, then {second}", (a, b), GAP),
                self._loss(case, known, f"{second}, then {first}", (b, a), GAP),
                self._loss(case, known, f"{first} and {second} at once", (a, b))))
        return out

    def _loss(self, case: Case, known: set, lost: str, keys: tuple, gap: float = 0.0) -> Loss:
        """The case again with the pumps `keys` lost after it, `gap` seconds apart."""
        first = _end(case) + AFTER
        got = self.check(Case(case.state, case.picks + tuple(
            Pick(_LOSS[key], first + i * gap) for i, key in enumerate(keys))))
        names = tuple(NAMES[key] for key in keys)
        return Loss(lost, first + gap * (len(keys) - 1),
                    tuple(line for line in got.lines if line.kind in (pr.TRIP, pr.RUNBACK)
                          and line.at >= first and not line.text.startswith(names)),
                    tuple(f for f in got.findings if f.kind != pr.EFFECT and (f.kind, f.text) not in known))

    def _plant(self, state):
        if self._state != state:
            self._model = feed_pumps.model(self.net, state, self._place)
            self._state = state
        return self._model


def _merged(both: str, losses: tuple) -> list:
    """The ways to lose two pumps, those that end alike as one; `both` when all do."""
    alike: dict = {}
    for loss in losses:
        ends = tuple(act.text for act in loss.acts), tuple(f.text for f in loss.notes)
        alike.setdefault(ends, []).append(loss)
    if len(alike) == 1:
        return [replace(losses[0], lost=both)]
    return [replace(same[0], lost="; or ".join(loss.lost for loss in same)) for same in alike.values()]


def _end(case: Case) -> float:
    return max(p.at + p.lasts for p in case.picks)


_CHECKERS: dict = {}                    # the checker of the last network opened
_OPENING = threading.Lock()


def checker(folder: str, report=None) -> Checker:
    """The checker of a DCS folder. The first one reads its databases, a minute or so;
    `report` is called with a line of progress meanwhile."""
    with _OPENING:
        net = logic_net.open_net(folder, report)
        if _CHECKERS.get("net") is not net:
            _CHECKERS.clear()
            _CHECKERS.update(net=net, checker=Checker(net))
        return _CHECKERS["checker"]
