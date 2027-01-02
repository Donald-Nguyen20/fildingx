"""core/control_blocks.py -- the control functions of the DCS in time: integral, lag, lead/lag,
derivative, rate limiter, bumpless transfer and PID.

core/logic_blocks.py tells what such a block comes to stand at, which is all that the logic
table goes by; on the way there it is not known to them. The bench of a logic
sheet (core/sheet_sim.py) runs it here instead, step by step, so that a time, a gain or a limit
given another value shows what it does.

What each works out is the manual's (VP1-C-L2-I-CB-00019, 6F6S0280, "Control Operation"). The
manual has no formula for the PID, and nothing at all of 0053, 20FD, 20FE and 2107: these follow
the vendor's instruction bodies. Qt-free; knows nothing of signals.

A setting is a parameter's number in quotes, or a pin's number, as in logic_blocks.
"""
from __future__ import annotations

from math import exp
from typing import NamedTuple

from core import logic_blocks as lb

_FAST = lb._NO_LIMIT                # a rate the design writes for "at once"
_THERE = 1e-5                       # how near, of its size, a filter counts as arrived
_NEVER = float("inf")


class _Lag(NamedTuple):
    """(1 + lead s) / (1 + lag s), then held between its limits."""
    x: int
    switch: int | None              # the pin that is 1 while it filters
    lag: object
    lead: object = None
    high: object = None
    low: object = None


class _Integral(NamedTuple):
    x: int
    track: int
    switch: int
    tracks_at: int                  # the side of the switch on which it follows `track`
    time: object
    high: object
    low: object


class _Change(NamedTuple):
    """gain * time s / (1 + time s)"""
    x: int
    switch: int | None              # 0 gives 0
    gain: object
    time: object
    high: object
    low: object


class _Rate(NamedTuple):
    x: int
    switch: int | None              # 0 passes the input on
    up: object
    down: object


class _Bumpless(NamedTuple):
    """Goes over from one input to the other at a rate, and follows it once it is there."""
    switch: int
    one: int
    nought: int
    to_one: object
    to_nought: object


class _Pid(NamedTuple):
    """Velocity PID: what it puts out is the change of one scan. `sign` is 1 for PV-SV."""
    sign: int


_KNOWN = {
    **dict.fromkeys(("4036", "4037"), _Lag(2, 1, "2")), **dict.fromkeys(("4038", "4039"), _Lag(2, 1, 3)),
    "403A": _Lag(1, None, "2"), "403B": _Lag(1, None, 2),
    **dict.fromkeys(("403C", "403D"), _Lag(2, 1, "6", "5", "2", "3")),
    **dict.fromkeys(("403E", "403F"), _Lag(2, 1, 4, 3, "2", "3")),
    "4040": _Lag(1, None, "6", "5", "2", "3"), "4041": _Lag(1, None, 3, 2, "2", "3"),
    "2107": _Lag(1, 2, "4", "3", "1", "2"),
    **dict.fromkeys(("406C", "406D"), _Integral(2, 3, 1, 1, "2", "3", "4")),
    **dict.fromkeys(("406E", "406F"), _Integral(2, 3, 1, 1, "2", 4, 5)),
    **dict.fromkeys(("0053", "20FE"), _Integral(1, 2, 3, 0, "3", "1", "2")),
    **dict.fromkeys(("4070", "4071"), _Change(2, 1, "2", "3", "4", "5")), "4072": _Change(1, None, "2", "3", "4", "5"),
    **dict.fromkeys(("408D", "408E"), _Change(2, 1, "2", "3", 3, 4)), "408F": _Change(1, None, "2", "3", 2, 3),
    **dict.fromkeys(("4057", "4058"), _Rate(2, 1, "2", "3")), "4059": _Rate(1, None, "2", "3"),
    **dict.fromkeys(("405A", "405B"), _Rate(2, 1, 3, 4)), "405C": _Rate(1, None, 2, 3), "20FD": _Rate(1, 2, "1", "2"),
    **dict.fromkeys(("4073", "4074", "4075", "4076", "4090", "4091"), _Bumpless(1, 2, 3, "3", "2")),
    "4095": _Pid(-1), "4096": _Pid(1)}
CODES = frozenset(_KNOWN)


def _held(value: float, high, low) -> float:
    """Between its limits; one that is not known does not limit. The low one counts last."""
    if high is not None:
        value = min(high, value)
    return value if low is None else max(low, value)


def rule(code: str) -> str:
    """What such a block works out, in one line."""
    what = _KNOWN[code]
    if isinstance(what, _Lag):
        return ("Y = (1 + lead·s) / (1 + lag·s) · X, held between its limits" if what.lead is not None else
                "Y = 1 / (1 + T·s) · X: 63 % of a step after the time T")
    if isinstance(what, _Integral):
        return "Y = 1/TI · ∫X dt, held between its limits; it follows T while it tracks"
    if isinstance(what, _Change):
        return "Y = G · TD·s / (1 + TD·s) · X, held between its limits: 0 again once X keeps still"
    if isinstance(what, _Rate):
        return "Y follows X no faster than its rates"
    if isinstance(what, _Bumpless):
        return "Y goes over to the other input at the rate set for that side, then follows it"
    return ("the change of the output in one scan = ±OR/IR · (Gp · (ΔPV + (PV − SV)·dt/Ti + Gd·D) − Gs·ΔSV), "
            + ("− for SV − PV" if what.sign < 0 else "+ for PV − SV"))


def can_start(code: str) -> bool:
    """Whether its output may be told where to set out from."""
    return isinstance(_KNOWN.get(code), _Integral)


def is_pid(code: str) -> bool:
    return isinstance(_KNOWN.get(code), _Pid)


class Control:
    """One such block as it runs. `before` are its inputs, {pin: value}, and `out` its output
    before the change that brought it to life: it stood still then.

    `moving`: its output goes on changing though its inputs keep still. `pace`: the shortest
    time that matters to it, in seconds. `started`: it is an integral nothing says the output
    of, so it set out from 0 (`start` gives another figure). `missing`: the pins and the
    settings it cannot do without that are not known."""

    def __init__(self, code: str, before: dict, out):
        self.what = _KNOWN[code]
        self.moving, self.pace, self.started, self.missing = False, _NEVER, False, ()
        self._at = out                                  # where an output that takes its time stands
        self._seen = None                               # the input a filter has come up to
        self._side = None                               # a transfer: the side it is on
        self._over = False                              # and whether it is still going over to it
        if isinstance(self.what, (_Lag, _Change)):
            self._seen = before.get(self.what.x)
        elif isinstance(self.what, _Bumpless):
            self._side = before.get(self.what.switch)
        elif isinstance(self.what, _Pid):
            self._sv, self._shown = before.get(1), None     # the set value and, its dead band taken off, the
            self._pv = before.get(2)                        # measurement of the step before
            self._slow = self._last = 0.0
            self._limits = [0, 0]

    @property
    def whole_steps(self) -> bool:
        """Whether its output is an amount for each step, not a figure that stands."""
        return isinstance(self.what, _Pid)

    def start(self, value: float) -> None:
        self._at, self.started = value, False

    def step(self, pins: dict, setting, seconds: float) -> dict:
        """{pin: value} after `seconds` with the inputs as they are; none pass with 0.
        `setting` gives a parameter's figure by its number."""
        self._pins, self._setting, self._wanted = pins, setting, []
        self.moving, self.pace = False, _NEVER
        made = self._STEPS[type(self.what)](self, self.what, seconds)
        self.missing = tuple(self._wanted)
        return made if isinstance(made, dict) else {0: made}

    def _get(self, where):
        """A figure it cannot do without."""
        value = self._may(where)
        if value is None:
            self._wanted.append(where)
        return value

    def _may(self, where):
        return None if where is None else self._pins.get(where) if isinstance(where, int) else self._setting(where)

    def _lag(self, w: _Lag, seconds: float):
        on = 1 if w.switch is None else self._get(w.switch)
        x, lag = self._get(w.x), self._get(w.lag)
        lead = 0.0 if w.lead is None else self._get(w.lead)
        if None in (on, x, lag, lead):
            self._seen = None
            return None
        value = x
        if not on or lag <= 0 or self._seen is None:
            self._seen = x
        else:
            self._seen = self._come(self._seen, x, lag, seconds)
            value = x * (lead / lag) + self._seen * (1 - lead / lag)
        return _held(value, self._may(w.high), self._may(w.low))

    def _come(self, seen: float, x: float, time: float, seconds: float) -> float:
        """A first order lag on its way to x."""
        seen = x + (seen - x) * exp(-seconds / time)
        if abs(seen - x) <= max(_THERE * max(abs(x), abs(seen)), 1e-9):
            return x
        self.moving, self.pace = True, time
        return seen

    def _integral(self, w: _Integral, seconds: float):
        side = self._get(w.switch)
        if side is None:
            return None
        high, low = self._may(w.high), self._may(w.low)
        if side == w.tracks_at:
            value = self._get(w.track)
            if value is None:
                return None
            self.start(_held(value, high, low))
            return self._at
        x, time = self._get(w.x), self._get(w.time)
        if x is None or not time or time < 0:
            return None
        if self._at is None:
            self._at, self.started = 0.0, True
        was = self._at
        self._at = _held(was + x * seconds / time, high, low)
        ahead = _held(self._at + x, high, low)
        if ahead != self._at:
            self.moving, self.pace = True, time
        return self._at

    def _change(self, w: _Change, seconds: float):
        on = 1 if w.switch is None else self._get(w.switch)
        x, gain, time = self._get(w.x), self._get(w.gain), self._get(w.time)
        if None in (on, x, gain, time):
            self._seen = None
            return None
        if not on or time <= 0 or self._seen is None:
            self._seen = x
            return 0.0
        self._seen = self._come(self._seen, x, time, seconds)
        return _held(gain * (x - self._seen), self._may(w.high), self._may(w.low))

    def _rate(self, w: _Rate, seconds: float):
        on = 1 if w.switch is None else self._get(w.switch)
        x = self._get(w.x)
        up, down = (self._get(w.up), self._get(w.down)) if on else (_NEVER, _NEVER)
        if None in (on, x, up, down):
            self._at = None
        elif self._at is None:
            self._at = x
        else:
            self._at = self._climb(self._at, x, up if x > self._at else down, seconds)
        return self._at

    def _climb(self, at: float, to: float, rate: float, seconds: float) -> float:
        if rate >= _FAST or abs(to - at) <= rate * seconds:
            return to
        if at != to and rate > 0:
            self.moving = True
        return at + (rate if to > at else -rate) * seconds

    def _bumpless(self, w: _Bumpless, seconds: float):
        side = self._get(w.switch)
        if side is None:
            one, nought = self._may(w.one), self._may(w.nought)
            self._at, self._side = one if one == nought else None, None
            return self._at
        to = self._get(w.one if side else w.nought)
        if self._side is not None and side != self._side:
            self._over = True
        self._side = side
        rate = self._get(w.to_one if side else w.to_nought) if self._over else _NEVER
        if to is None or rate is None:
            self._at, self._over = None, False
        elif self._at is None:
            self._at, self._over = to, False
        else:
            self._at = self._climb(self._at, to, rate, seconds)
            self._over = self._over and self._at != to
        return self._at

    @staticmethod
    def _banded(off: float, band: float) -> float:
        return off - band if off > band else off + band if off < -band else 0.0

    def _pid(self, w: _Pid, seconds: float) -> dict:
        sv, pv = self._get(1), self._get(2)
        if None in (sv, pv):
            self._sv = self._pv = self._shown = None
            return {7: None, 8: None, 9: None}
        off = pv - sv
        spots = [(self._setting(str(10 + 2 * i)), self._setting(str(11 + 2 * i))) for i in range(6)]
        share = None if any(None in spot for spot in spots) else \
            _held(lb.along(spots, off), self._setting("22"), self._setting("23"))
        sv_gain, time, rate_gain, gain, band, rate_time, out_range, in_range = map(
            self._get, (3, 4, 5, 6, "2", "3", "8", "9"))
        if None in (sv_gain, time, rate_gain, gain, band, rate_time, out_range, in_range) or not time or not in_range:
            return {7: None, 8: share, 9: off}
        counted = self._banded(off, band)
        shown = counted + sv
        if self._shown is None:                         # the first it hears of them: no kick
            known = None not in (self._sv, self._pv)
            self._shown = self._banded(self._pv - self._sv, band) + self._sv if known else shown
            self._sv = self._sv if known else sv
        if not seconds:                                 # an amount for a step: none has passed
            self.moving = True
            return {7: self._last, 8: share, 9: off}
        moved = shown - self._shown
        if rate_time > 0:
            self._slow = moved + (self._slow - moved) * exp(-seconds / rate_time)
        else:
            self._slow = moved
        scale = w.sign * out_range / in_range
        change = scale * (gain * (counted * seconds / time + moved + rate_gain * (moved - self._slow))
                          + (self._sv - sv) * sv_gain)
        self._sv, self._shown = sv, shown
        at = [self._setting(no) for no in ("4", "5", "6", "7")]
        if None not in at:                              # both on: the way it is told to go is not let through
            above, below = self._limits
            above = 1 if change >= at[0] else 0 if change < at[1] else above
            error = scale * off
            below = 1 if error <= at[2] else 0 if error > at[3] else below
            self._limits = [above, below]
            if above and below:
                change = 0.0
        self.moving = change != 0 or abs(self._slow) > 1e-9
        self._last = change
        return {7: change, 8: share, 9: off}

    _STEPS = {_Lag: _lag, _Integral: _integral, _Change: _change, _Rate: _rate, _Bumpless: _bumpless, _Pid: _pid}
