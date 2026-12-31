"""core/proposal_case.py — an operating proposal written as one line.

    running A,B,M; load 600; 0 a.trip; 300 b.trip
    running A,B; mills A,B,D,E; load 510; hold on; pes on; 0 u.target 400; 900 pa.stop

The state of the plant before it, then its steps: when (seconds), what (the keys of
ACTIONS in feed_pumps and mills), the value it takes, and for how long. A line that
speaks of mills, of the Hold button or the pulveriser executive (PES), or that takes one
of their steps, is run with the mills (core/mills.py), any other with the feedwater pumps
alone. Data Brain writes this line from what the user said in their own words
(proposal_check.py runs it), and the Check Proposal window shows the same line as
fields: both read, check and run it here, so that they cannot disagree.

`Checker` runs a case and asks the question nobody should have to think of: which
pump or mill can be lost after it, and what the logic does then. Qt-free.
"""
from __future__ import annotations

import itertools
import re
import threading
from dataclasses import dataclass, field, replace

from core import feed_pumps, logic_net, logic_sim, mills, proposal as pr

LONGEST = 7200                          # s: the latest step and the longest duration
MAX_STEPS = 12
AFTER = 600.0                           # s followed after the last step, and after a loss
AFTER_MILLS = 7200.0                    # with the mills: a load change waits for each of them
GAP = 10.0                              # s between two pumps lost one after the other
RANGE = {"MW": (0.0, 752.0, 0), "rpm": (0.0, 7000.0, 0), "t/h": (0.0, 1500.0, 0),
         "mm": (-4000.0, 2000.0, 0), "MPag": (0.0, 1.0, 3), "°C": (0.0, 200.0, 0)}     # lowest, highest, decimals
STATE_RANGE = {"load": (0, 752, "MW"), "speed": (3000, 6300, "rpm"), "travel": (5, 600, "s")}
NAMES = {"a": "T-BFP A", "b": "T-BFP B", "m": "M-BFP"}
SWITCHES = {"hold": ("ON", "OFF"), "pes": ("in progress", "stopped")}     # words for on and off
GROSS = 716 / 660                       # the DCS counts gross load; "net" after a figure in MW is turned into it
BY_KEY = {**feed_pumps.BY_KEY, **mills.BY_KEY}

_PUMP_WORDS, _MILL_WORDS = ("running", *STATE_RANGE), ("mills", *SWITCHES)
_LOSS = {"a": "a.trip", "b": "b.trip", "m": "m.motor", **{m: f"p{m.lower()}.motor" for m in mills.LETTERS}}
_NUMBER = r"[-+]?\d+(?:\.\d+)?"
_STEP = re.compile(rf"(?P<at>{_NUMBER})\s*s?\s+(?P<key>[a-z]+\.\w+)(?P<rest>.*?)"
                   rf"(?:\s+for\s+(?P<lasts>{_NUMBER})\s*s?)?", re.I | re.S)
_VALUE = re.compile(rf"({_NUMBER})\s*(.*)")


class CaseError(ValueError):
    """The line does not say a proposal that can be tried; the text says why."""


@dataclass(frozen=True)
class Pick:
    """A step as chosen: the arguments of feed_pumps.step and mills.step."""
    key: str
    at: float
    value: float = 0.0
    lasts: float = 0.0
    ref: str = ""


@dataclass(frozen=True)
class Case:
    state: feed_pumps.State              # or a mills.State, which is one with more to it
    picks: tuple
    unsaid: tuple = field(default=(), compare=False)     # parts of the state the line leaves out


def system(state: feed_pumps.State):
    """The module that runs a case of that state."""
    return mills if isinstance(state, mills.State) else feed_pumps


# ── the line ─────────────────────────────────────────────────────────────────

def parse(text: str) -> Case:
    """The case a line says. Raises CaseError with what is wrong in it."""
    said, picks = {}, []
    for part in (p.strip() for p in text.split(";")):
        if not part:
            continue
        word, _space, rest = part.partition(" ")
        if word.lower() in (*_PUMP_WORDS, *_MILL_WORDS):
            if word.lower() in said:
                raise CaseError(f"“{word}” is given twice")
            said[word.lower()] = rest.strip()
        else:
            picks.append(_pick(part))
    state = _state(said, any(pick.key not in feed_pumps.BY_KEY for pick in picks))
    picks.sort(key=lambda p: p.at)
    wrong = problem(state, picks)
    if wrong:
        raise CaseError(wrong)
    words = (*_PUMP_WORDS, *_MILL_WORDS) if system(state) is mills else _PUMP_WORDS
    return Case(state, tuple(picks), tuple(word for word in words if word not in said))


def _state(said: dict, mill_steps: bool) -> feed_pumps.State:
    """The plant before the first step, with the mills when the line speaks of them."""
    given = {**(_running(said["running"]) if "running" in said else {}),
             **{name: _amount(name, said[name]) for name in STATE_RANGE if name in said}}
    if not mill_steps and not any(word in said for word in _MILL_WORDS):
        return feed_pumps.State(**given)
    state = mills.State(**given, **{word: _switch(word, said[word]) for word in SWITCHES if word in said})
    return replace(state, mills=_mills(said["mills"]) if "mills" in said else mills.usual(state.load))


def _names(text: str) -> list:
    return [n for n in re.split(r"[\s,+&]+", text.lower()) if n]


def _running(text: str) -> dict:
    names = _names(text)
    strange = [n for n in names if n not in NAMES]
    if strange or not names:
        raise CaseError(f"running takes A, B and M, as in “running A,B”, not “{text}”")
    return {key: key in names for key in NAMES}


def _mills(text: str) -> str:
    names = {n.upper() for n in _names(text)}
    if not names or not names <= {*mills.LETTERS}:
        raise CaseError(f"mills takes the mills in service, as in “mills A,B,D,E”, not “{text}”")
    return "".join(sorted(names))


def _switch(word: str, text: str) -> bool:
    if text.lower() not in ("on", "off"):
        raise CaseError(f"{word} is on or off, not “{text}”")
    return text.lower() == "on"


def _figure(text: str, unit: str):
    """The number a text gives in that unit, or None; a net load is turned into gross."""
    m = _VALUE.fullmatch(text)
    if not m:
        return None
    said, value = m.group(2).lower().strip(), float(m.group(1))
    if unit == "MW" and said.split()[-1:] in (["net"], ["gross"]):
        value = round(value * GROSS, 3) if said.endswith("net") else value     # 330 net is 358, a limit of the logic
        said = said.rsplit("net" if said.endswith("net") else "gross", 1)[0].strip()
    return value if said in ("", unit.lower(), unit.lower().lstrip("°")) else None


def _amount(name: str, text: str) -> float:
    low, high, unit = STATE_RANGE[name]
    value = _figure(text, unit)
    if value is None:
        raise CaseError(f"{name} takes a number in {unit}, not “{text}”")
    return _within(name, value, low, high, 0, unit)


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
    action = BY_KEY.get(key)
    if action is None:
        raise CaseError(f"There is no step “{key}”; there are {', '.join(BY_KEY)}")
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
    value = _figure(rest, action.unit)
    if value is None:
        raise CaseError(f"{action.key} needs a value in {action.unit}" + (f", not “{rest}”" if rest else ""))
    low, high, decimals = RANGE[action.unit]
    return _within(action.key, value, low, high, decimals, action.unit)


def write(case: Case) -> str:
    """The line that says the case; parse() reads it back."""
    return "; ".join([*(_said(case.state, word) for word in _PUMP_WORDS),
                      *(_said(case.state, word) for word in _MILL_WORDS if system(case.state) is mills),
                      *(_written(p) for p in case.picks)])


def _said(state: feed_pumps.State, word: str) -> str:
    """One part of the state as the line writes it."""
    if word == "running":
        return f"running {','.join(k.upper() for k in NAMES if getattr(state, k))}"
    if word == "mills":
        return f"mills {','.join(state.mills)}"
    if word in SWITCHES:
        return f"{word} {'on' if getattr(state, word) else 'off'}"
    return f"{word} {getattr(state, word):g}"


def unsaid_text(case: Case) -> list:
    """The parts of the state the line left out, with what they were taken as."""
    return [_said(case.state, word) + (f" {STATE_RANGE[word][2]}" if word in STATE_RANGE else "")
            for word in case.unsaid]


def _written(pick: Pick) -> str:
    value = f" {pick.value:g}" if BY_KEY[pick.key].unit else f" {pick.ref}" if pick.ref else ""
    return f"{pick.at:g} {pick.key}{value}" + (f" for {pick.lasts:g}" if pick.lasts else "")


# ── what makes sense ─────────────────────────────────────────────────────────

def problem(state: feed_pumps.State, picks) -> str:
    """Why the steps cannot be tried from that state, or ""."""
    if not (state.a or state.b or state.m):
        return "At least one pump must be running before the first step."
    if system(state) is mills and len(state.mills) < 2:
        return "At least two mills must be in service before the first step."
    if not picks:
        return "There is no step: say what is done, and when."
    if len(picks) > MAX_STEPS:
        return f"{len(picks)} steps: {MAX_STEPS} are the most."
    before = []
    for pick in sorted(picks, key=lambda p: p.at):
        action = BY_KEY[pick.key]
        if pick.key not in system(state).BY_KEY:         # u.load is the one: the pumps alone have it
            return f"“{action.text}” sets the load at once; with the mills it takes its time: use u.target."
        if not _fits(action, state, before):
            runs = "already runs" if action.needs.startswith("!") else "does not run"
            what = "mill" if action.group.startswith("Mill") else "pump"
            return f"“{action.group}: {action.text}” does not fit at {pick.at:g} s: the {what} {runs}."
        if action.signal and not pick.ref:
            return f"“{action.text}” needs a signal."
        before.append(pick.key)
    return ""


def _fits(action, state: feed_pumps.State, before: list) -> bool:
    """Whether the step makes sense there; the M-BFP may have been started or stopped by
    a step before it, and a mill by any: the DCS starts and stops them itself. A T-BFP is
    never started here: running it up is not in the model."""
    moved = [key for key in before if key in ("m.start", "m.stop", "m.motor")]
    if action.group == NAMES["m"] and moved:
        return feed_pumps.fits(action, feed_pumps.State(m=moved[-1] == "m.start"))
    if action.group.startswith("Mill") and before:
        return True
    return system(state).fits(action, state)


def start_text(state: feed_pumps.State) -> str:
    """The plant before the first step, in words."""
    running = ", ".join(name for key, name in NAMES.items() if getattr(state, key))
    text = f"{running} running, {state.load:g} MW gross, {state.speed:g} rpm"
    if system(state) is not mills:
        return text
    hold, pes = (words[0 if getattr(state, word) else 1] for word, words in SWITCHES.items())
    return f"{text}; mills {', '.join(state.mills)} in service, Hold {hold}, PES {pes}"


# ── the check ────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Loss:
    """A pump, two, or a mill lost after the proposal, and what the logic makes of it."""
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

    def check(self, case: Case, after: float = 0.0) -> pr.Result:
        """Follows the case for `after` seconds from the end of its last step, for as long as
        its system takes to settle unless given. Raises feed_pumps.ModelError when the plant
        cannot be as the case says."""
        for pick in case.picks:
            if pick.ref and self.net.by_ref(pick.ref) is None:
                raise CaseError(f"There is no signal “{pick.ref}”: take the ref logic_query gives")
        with self._lock:
            return pr.check(self._plant(case.state), self._steps(case.state, case.picks),
                            _end(case.picks) + (after or _settles(case.state)))

    def _steps(self, state, picks) -> list:
        return [system(state).step(self.net, state, p.key, p.at, p.value, p.lasts, p.ref) for p in picks]

    def losses(self, case: Case, result: pr.Result) -> list:
        """What follows when a pump that still runs at the end of the case is lost, each
        and, of three, each two: one after the other and at once, which the logic can take
        differently (it holds "both T-BFPs run" for 1 s). With the mills, each mill too.
        `result` is what check() gave for the case: every loss goes on from its end."""
        runs = feed_pumps.running(self.net, result.run.values)
        left = [key for key in NAMES if runs[key]]
        known = {(f.kind, f.text) for f in result.findings}
        out = [self._loss(case, result, known, NAMES[key], (key,)) for key in left] if len(left) > 1 else []
        for a, b in itertools.combinations(left, 2) if len(left) > 2 else ():
            first, second = NAMES[a], NAMES[b]
            out += _merged(f"{first} and {second}", (
                self._loss(case, result, known, f"{first}, then {second}", (a, b), GAP),
                self._loss(case, result, known, f"{second}, then {first}", (b, a), GAP),
                self._loss(case, result, known, f"{first} and {second} at once", (a, b))))
        return out + self._mill_losses(case, result, known)

    def _mill_losses(self, case: Case, result: pr.Result, known: set) -> list:
        on = mills.in_service(self.net, result.run.values) if system(case.state) is mills else ""
        if len(on) < 2:
            return []
        return _merged(f"any one of the mills {', '.join(on)}",
                       tuple(self._loss(case, result, known, f"Mill {mill}", (mill,)) for mill in on))

    def _loss(self, case: Case, result: pr.Result, known: set, lost: str, keys: tuple, gap: float = 0.0) -> Loss:
        """The pumps or the mill `keys` lost where the case ended, `gap` seconds apart."""
        first = result.horizon
        picks = tuple(Pick(_LOSS[key], first + i * gap) for i, key in enumerate(keys))
        with self._lock:
            got = pr.check(result.model, self._steps(case.state, picks), _end(picks) + AFTER, result)
        names = tuple(NAMES.get(key, f"Mill {key}") for key in keys)
        return Loss(lost, first + gap * (len(keys) - 1),
                    tuple(line for line in got.lines if line.kind in (pr.TRIP, pr.RUNBACK)
                          and line.at >= first and not line.text.startswith(names)),
                    tuple(f for f in got.findings
                          if f.kind not in (pr.EFFECT, pr.AUTO) and (f.kind, f.text) not in known))

    def _plant(self, state):
        if self._state != state:
            self._model = system(state).model(self.net, state, self._place)
            self._state = state
        return self._model


def _merged(both: str, losses: tuple) -> list:
    """The ways to lose two pumps, or one mill of several, those that end alike as one;
    `both` when all do."""
    alike: dict = {}
    for loss in losses:
        ends = tuple(act.text for act in loss.acts), tuple(f.text for f in loss.notes)
        alike.setdefault(ends, []).append(loss)
    if len(alike) == 1:
        return [replace(losses[0], lost=both)]
    return [replace(same[0], lost="; or ".join(loss.lost for loss in same)) for same in alike.values()]


def _end(picks) -> float:
    return max(p.at + p.lasts for p in picks)


def _settles(state: feed_pumps.State) -> float:
    return AFTER_MILLS if system(state) is mills else AFTER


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
