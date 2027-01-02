"""core/unit_case.py -- the unit in service, as a case of core/bench_case.py states it.

    load = 660 net; mills = A,B,D,E; feed pumps = A,B; hold = on; at 0 u.target = 264 net

A line that says one of these words, or takes one of the steps of core/mills.py and
core/feed_pumps.py, is run with the unit at that load: nothing tripped, its big machines
running, and its pumps, its mills and its load doing what the logic asks of them. Qt-free.
"""
from __future__ import annotations

import re
from dataclasses import replace
from typing import NamedTuple

from core import feed_pumps, mills

GROSS = 716 / 660                       # the DCS counts gross load; "net" after a figure in MW is turned into it
RANGE = {"MW": (0.0, 752.0, 0), "rpm": (0.0, 7000.0, 0), "t/h": (0.0, 1500.0, 0),
         "mm": (-4000.0, 2000.0, 0), "MPag": (0.0, 1.0, 3), "°C": (0.0, 200.0, 0)}     # lowest, highest, decimals
AMOUNTS = {"load": (0, 752, "MW"), "speed": (3000, 6300, "rpm"), "travel": (5, 600, "s")}
PUMPS = {"a": "T-BFP A", "b": "T-BFP B", "m": "M-BFP"}
SWITCHES = {"hold": ("ON", "OFF"), "pes": ("in progress", "stopped")}     # words for on and off
WORDS = ("load", "mills", "feed pumps", *SWITCHES, "speed", "travel")

# What runs at load besides the pumps and the mills; the other of a pair stands in reserve.
RUNNING = ("IDF-1A MOTOR", "IDF-1B MOTOR", "FDF A", "FDF B", "PAF A", "PAF B", "CWP 1", "CWP 2", "CEP A", "CBP A")
_NUMBER = re.compile(r"([-+]?\d+(?:\.\d+)?)\s*(.*)")
_STEP = re.compile(r"(?P<key>[a-z]+\.\w+)(?: *=? *(?P<value>[-+\d].*?))?(?: +for +(?P<lasts>[\d.]+)(?: *s)?)?")


class UnitError(ValueError):
    """The unit cannot be as the line says; the text says why."""


class Act(NamedTuple):
    """A step of the unit: a key of mills.BY_KEY."""
    key: str
    value: float = 0.0
    lasts: float = 0.0


# ── the line ─────────────────────────────────────────────────────────────────

def state(said: dict) -> mills.State:
    """The unit before the first step, from {word: what the line gives it}."""
    given = {name: _within(name, _figure(said[name], unit, name), low, high, 0, unit)
             for name, (low, high, unit) in AMOUNTS.items() if name in said}
    given.update({word: _switch(word, said[word]) for word in SWITCHES if word in said})
    if "feed pumps" in said:
        names = _letters(said["feed pumps"])
        if not names or not names <= PUMPS.keys():
            raise UnitError('feed pumps takes A, B and M, as in "feed pumps = A,B", not "%s"' % said["feed pumps"])
        given.update({key: key in names for key in PUMPS})
    out = mills.State(**given)
    letters = {n.upper() for n in _letters(said["mills"])} if "mills" in said else {*mills.usual(out.load)}
    if len(letters) < 2 or not letters <= {*mills.LETTERS}:
        raise UnitError('mills takes two or more of A to E, as in "mills = A,B,D,E", not "%s"' % said["mills"])
    return replace(out, mills="".join(sorted(letters)))


def written(unit: mills.State) -> list:
    """The parts of the line that say it, whole."""
    return ["load = %g" % unit.load, "mills = " + ",".join(unit.mills),
            "feed pumps = " + ",".join(key.upper() for key in PUMPS if getattr(unit, key)),
            *("%s = %s" % (word, "on" if getattr(unit, word) else "off") for word in SWITCHES),
            "speed = %g" % unit.speed, "travel = %g" % unit.travel]


def words(unit: mills.State) -> str:
    """The unit in words."""
    hold, pes = (said[0 if getattr(unit, word) else 1] for word, said in SWITCHES.items())
    return "%g MW gross, mills %s, %s, Hold %s, PES %s" % (
        unit.load, "+".join(unit.mills), " + ".join(name for key, name in PUMPS.items() if getattr(unit, key)), hold, pes)


def act(text: str) -> Act | None:
    """The step a part of the line is; None where it is none of the unit's."""
    found = _STEP.fullmatch(text)
    action = mills.BY_KEY.get(found["key"].lower()) if found else None
    if action is None:
        return None
    lasts, value = float(found["lasts"] or 0), 0.0
    if lasts and not action.lasting:
        raise UnitError("%s takes no duration" % action.key)
    if action.unit:
        value = _within(action.key, _figure(found["value"] or "", action.unit, action.key), *RANGE[action.unit], action.unit)
    elif found["value"]:
        raise UnitError("%s takes no value" % action.key)
    return Act(action.key, value, lasts)


def write(step: Act) -> str:
    return step.key + (" = %g" % step.value if mills.BY_KEY[step.key].unit else "") + (
        " for %g" % step.lasts if step.lasts else "")


def said(step: Act) -> str:
    return feed_pumps.said(mills.BY_KEY[step.key], step.value, step.lasts)


def takes_long(step: Act) -> bool:
    """Whether the load or a mill is set going by it."""
    return step.key in ("u.target", "u.mft") or step.key[0] in "phf"


def problem(unit: mills.State, steps: list) -> str:
    """Why the steps make no sense there, or "". The M-BFP may have been started or stopped by a
    step before, and a mill by any: the DCS does it itself. A T-BFP is never started here:
    running it up is not in the model."""
    motor = unit.m
    for number, step in enumerate(steps):
        action = mills.BY_KEY[step.key]
        mill = action.group.startswith("Mill")
        fits = bool(number) or mills.fits(action, unit) if mill else mills.fits(action, replace(unit, m=motor))
        if not fits:
            return "%s: the %s %s" % (said(step), "mill" if mill else "pump",
                                      "already runs" if action.needs.startswith("!") else "does not run")
        motor = step.key == "m.start" or motor and step.key not in ("m.stop", "m.motor")
    return ""


def _letters(text: str) -> set:
    return {n for n in re.split(r"[\s,+&]+", text.lower()) if n}


def _switch(word: str, text: str) -> bool:
    if text.lower() not in ("on", "off"):
        raise UnitError('%s is on or off, not "%s"' % (word, text))
    return text.lower() == "on"


def _figure(text: str, unit: str, what: str) -> float:
    """The number a text gives in that unit; a net load is turned into gross."""
    found = _NUMBER.fullmatch(text)
    if found:
        value, said_unit = float(found[1]), found[2].lower().strip()
        if unit == "MW" and said_unit.split()[-1:] in (["net"], ["gross"]):
            if said_unit.endswith("net"):
                value = round(value * GROSS, 3)         # 330 net is 358, a limit of the logic
            said_unit = said_unit.rsplit(None, 1)[0] if " " in said_unit else ""
        if said_unit in ("", unit.lower(), unit.lower().lstrip("°")):
            return value
    raise UnitError('%s takes a number in %s, not "%s"' % (what, unit, text))


def _within(what: str, value: float, low: float, high: float, decimals: int, unit: str) -> float:
    if not low <= value <= high:
        raise UnitError("%s: %g %s is outside %g to %g %s" % (what, value, unit, low, high, unit))
    return float(round(value, decimals))
