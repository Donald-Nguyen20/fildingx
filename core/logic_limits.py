"""core/logic_limits.py — the limits of comparators and alarm blocks, as figures.

A level is on or off; what it means is "hotwell at or below -480 mm, back above -475".
Those figures are parameters of the block, or come to it over a wire. Behind a curve the
limit stands on what comes out of it ("20 %"), while the reader thinks in what goes in
("143 MW"): `curve_input` reads the curve the other way round. Qt-free.
"""
from __future__ import annotations

from dataclasses import replace
from typing import NamedTuple

from core import logic_blocks as lb

_UNIT = {**dict.fromkeys(("404E", "4050", "40A8", "40A9", "40AA"), "4"), "8228": "7", "822A": "11", "822C": "15"}


class Limit(NamedTuple):
    signal: int                      # that comes at the limit
    side: str                        # "high": at or above it; "low": at or below; "apart": so far from `off`
    at: object                       # a figure, or ("signal", number) when it comes over a wire
    back: object                     # where it goes off again; None where that is not a figure
    unit: str
    wait: float                      # seconds it has to stand there
    cut: tuple = ()                  # (signal, value): the alarm is switched off while it is so
    off: object = None               # what it is compared with, as `at`


def limits(block, known=None) -> list:
    """[Limit] of a comparator or an alarm block, those out of reach left out. `known`
    {signal: figure} are signals that never move: a limit one of them gives is a figure."""
    lost = never(block, known)
    return [limit for limit in _all(block, known or {}) if limit.signal not in lost]


def never(block, known=None) -> list:
    """The levels whose limit is out of reach: they never come."""
    return [limit.signal for limit in _all(block, known or {}) if _out_of_reach(limit)]


def alarm_pins(block) -> list:
    """The output pins of the levels an alarm block has a limit for, wired to something or not."""
    levels = (lb._FIXED.get(block.code) or lb._VARIABLE[block.code])[1]
    return [limit.signal for limit in limits(replace(block, outs=tuple((pin, pin) for pin in levels)))]


def endless(value: float) -> bool:
    """Whether a figure is 99999, 999999 or the like: how the design writes "no limit"."""
    return abs(value) >= 99999 and set("%.0f" % abs(value)) == {"9"}


def _out_of_reach(limit: Limit) -> bool:
    return isinstance(limit.at, float) and endless(limit.at) and (limit.at > 0) == (limit.side == "high")


def _all(block, known: dict) -> list:
    wired = {pin: float(known[signal]) if signal in known else ("signal", signal)
             for pin, signal, _inverted in block.ins}
    unit = str(block.par.get(_UNIT.get(block.code, ""), "")).strip()
    made, found = dict(block.outs), []
    if block.code in lb._COMPARE:
        side, at, back = lb._COMPARE[block.code]
        fixed = isinstance(at, str)
        found.append(Limit(made.get(lb._value_pin(block)), side,
                           lb.number(block.par.get(at, "")) if fixed else wired.get(at),
                           lb.number(block.par.get(back, "")) if fixed else None, unit, 0.0))
    elif lb.kind(block) == "apart" and 2 in wired:
        found.append(Limit(made.get(lb._value_pin(block)), "apart", lb.number(block.par.get("2", "")),
                           lb.number(block.par.get("3", "")), unit, 0.0, (), wired[2]))
    elif lb.kind(block) == "alarm":
        fixed = block.code in lb._FIXED
        shape = (*lb._FIXED[block.code], lb._FIXED_CUTOUT) if fixed else lb._VARIABLE[block.code]
        cuts = {pin: (signal, 0 if inverted else 1) for pin, signal, inverted in block.ins if signal not in known}
        for pin, (side, at, wait, band) in shape[1].items():
            at = lb.number(block.par.get(str(at), "")) if fixed else wired.get(at)
            gap = lb.number(block.par.get(str(band), "")) or 0.0
            back = None if not isinstance(at, float) else at - gap if side == "high" else at + gap
            found.append(Limit(made.get(pin), side, at, back, unit,
                               lb.number(block.par.get(str(wait), "")) or 0.0,
                               cuts.get(shape[2][0 if side == "high" else 1], ())))
    return [limit for limit in found if limit.signal is not None and limit.at is not None]


def curve_input(block, side: str, limit: float) -> tuple:
    """(side, figure) of what goes into a curve when what comes out stands at a limit;
    (side, None) when the curve meets the limit nowhere or at several places."""
    spots, high = lb.points(block), side == "high"
    reached = [y >= limit if high else y <= limit for _x, y in spots]
    turns = [i for i in range(1, len(spots)) if reached[i] != reached[i - 1]]
    if len(turns) != 1:
        return side, None
    i = turns[0]
    (x0, y0), (x1, y1) = spots[i - 1], spots[i]
    x = x1 if y1 == y0 else x0 + (x1 - x0) * (limit - y0) / (y1 - y0)
    return ("high" if reached[-1] else "low"), round(x, 4)
