"""core/logic_blocks.py — what each DCS block does, as core/logic_sim.py needs it.

One table says of what kind a block is; `output` gives what a block makes from its
inputs, `inputs_from` what its inputs must be when its output is known and nothing
moves. A value is 1 or 0, a number, or None where it is not known: an AND with one
input at 0 is 0 whatever the others are, so an unknown stops only where it decides.

The rules are those of the two Toshiba manuals of the plant, not of the names:
6F6S0280 (macro instructions, VP1-C-L2-I-CB-00019) and 6F6S0281 (TAG macros,
VP1-C-L2-I-CB-00018). The turbine, BFPT and excitation controllers have blocks of
their own, codes 00xx, 10xx and 20xx, that neither manual has. For those the rule is
the vendor's name of the block (ui/dcs_logic/macro_pins.json) where this design bears
it out: "TURBINE SPEED > HSS (107%)" is a "Comparator (+)" set at 107 and 107. What two
readings of a name differ in stays unknown.

A block not listed here is "opaque": its output is left unknown rather than guessed.
In the tables below a setting is a parameter's number in quotes, or a pin's number
without them. Qt-free.
"""
from __future__ import annotations

from math import exp, inf, sqrt
from statistics import median

from core.logic_net import ANY
from ui.dcs_logic import cond_tree

GATES = {"AND": "and", "OR": "or", "NOT": "not", "XOR": "xor", "CONST": "const"}

# code -> (what it does with time, seconds in one unit of its setting)
TIMERS = {
    **dict.fromkeys(("4013", "407C", "407D", "407E", "4143", "20F5", "20E1"), ("on_delay", 1.0)),
    **dict.fromkeys(("4014", "407F", "4080", "4081", "4144"), ("on_delay", 60.0)),
    **dict.fromkeys(("4015", "4082", "4083", "4084", "4145", "20F6", "20E2"), ("off_delay", 1.0)),
    # PO runs its whole time once started; TDWO also stops when its input does.
    **dict.fromkeys(("4016", "4085", "4086", "4087", "4146", "40B4"), ("pulse", 1.0)),
    **dict.fromkeys(("4017", "4088", "4089", "408A", "4147"), ("pulse_cut", 1.0)),
    # "One Shot Timer" 1, 12 and 22: which of those two it does, no paper of the plant says.
    **dict.fromkeys(("20F7", "20F8", "20E3"), ("pulse_either", 1.0)),
}
PULSES = ("pulse", "pulse_cut", "pulse_either")
_TIME_ON_PIN = {"407C", "407E", "407F", "4081", "4082", "4084", "4085", "4087", "4088", "408A"}
_TIME_FIRST = {"20F5", "20E1", "20F6", "20E2", "20F7", "20F8", "20E3"}      # parameter 1, not 2
_ONE_CYCLE = "40B4"                  # a pulse one cycle of the controller long

_SWITCH = "4018"                     # its side is parameter 2
_SETTINGS = {_SWITCH: "2", "4052": "2", "0057": "1"}
_TWO_OF_THREE = "400E"
_LATCHES = {"20F9": "either", "003E": "either"}     # set and reset together: not said which wins
_PASS = {"409D", "409E", "40D1", "40D2", "005E", "005F", "1021"}
# Side pin, what comes through while it is on, what while it is off.
_TRANSFERS = {
    **dict.fromkeys(("4048", "4049", "404A", "404B", "404C", "404D", "4073", "4074", "4075", "4076",
                     "4090", "4091", "40D5"), (1, 2, 3)),
    **dict.fromkeys(("1030", "20FA", "0058"), (3, 1, 2))}
# The side it comes on, its limit, and where it goes off again.
_COMPARE = {"404E": ("high", "2", "3"), "404F": ("high", 2, 3), "4050": ("low", "2", "3"), "4051": ("low", 2, 3),
            "20FB": ("high", "1", "2"), "0059": ("high", "1", "2"), "20FC": ("low", "1", "2")}
_APART = {"40A8", "40A9", "40AA"}    # two figures compared: on at parameter 2 apart, off at 3
_POINTS = {"822E", "822F", "823C", "82FD", "82FE", "82FF", "8300", "8227", "82D5"}
_BUTTONS = {"821D", "821E", "821F", "8220", "8221", "8222", "8223", "8224",
            "823E", "823F", "8240", "8242"}      # the last four: what is asked of a device over the network
_CLOCK = "4019"                      # goes on and off while its input is on
# Signals compared, value pin. The pins between them say a signal's quality is bad.
_SELECT = {"8214": ((1, 3), 6), "8215": ((1, 3, 5), 8)}
_PLANT = {"40E2", "40E4"}            # a contact or a measurement coming in
# A valve or motor terminal: the commands go out on its inputs and the contacts come
# back on its outputs, so what it gives is the plant's to change, not the command's.
_TERMINAL = {"40E6", "40E7"}

# Fixed-limit alarms: value pin, {level pin: (side, limit, delay, dead band)}, the
# last three as parameter numbers. With limits on pins the first is a pin instead.
_FIXED = {
    "8228": (5, {6: ("high", 3, 4, 8), 7: ("low", 5, 6, 9)}),
    "822A": (5, {6: ("high", 3, 4, 12), 7: ("high", 5, 6, 13),
                 8: ("low", 7, 8, 14), 9: ("low", 9, 10, 15)}),
    "822C": (5, {6: ("high", 3, 4, 16), 7: ("high", 5, 6, 17), 8: ("high", 7, 8, 18),
                 9: ("low", 9, 10, 19), 10: ("low", 11, 12, 20), 11: ("low", 13, 14, 21)}),
}
_FIXED_CUTOUT = (2, 3)               # the pins that switch the high / low alarms off
_VARIABLE = {
    "8229": (7, {8: ("high", 2, 3, 5), 9: ("low", 3, 4, 6)}, (4, 5)),
    "822B": (9, {10: ("high", 2, 3, 7), 11: ("high", 3, 4, 8),
                 12: ("low", 4, 5, 9), 13: ("low", 5, 6, 10)}, (6, 7)),
    "822D": (11, {12: ("high", 2, 3, 9), 13: ("high", 3, 4, 10), 14: ("high", 4, 5, 11),
                  15: ("low", 5, 6, 12), 16: ("low", 6, 7, 13), 17: ("low", 7, 8, 14)}, (8, 9)),
}

_SUM_BITS = {"405F", "4060", "4061", "4062", "4063"}
# Curves: the parameter with the number of points, or that number; the first point.
_CURVES = {"4035": ("2", 6), "004F": (6, 1), "1005": ("1", 2)}
_LIMITS = {"4053": (min, "2"), "4055": (max, "2"), "2103": (min, "1"), "2104": (max, "1")}
# Rate limiters: switch pin (at 0 the input passes), input pin, rates up and down in units
# a second, and whether those are pins or parameters.
_RAMPS = {**dict.fromkeys(("4057", "4058"), (1, 2, (2, 3), False)), "4059": (None, 1, (2, 3), False),
          **dict.fromkeys(("405A", "405B"), (1, 2, (3, 4), True)), "405C": (None, 1, (2, 3), True)}
_NO_LIMIT = 9999.0                   # a rate the design writes for none: it passes any signal within a second
_DEAD_TIME = "405E"                  # set in cycles of the controller (parameters 2 and 3, multiplied)
_CYCLE = (0.1, 0.5)                  # s, the shortest and the longest: Hardware Specification for DCS,
                                     # VP1-C-L2-I-GEN-00012, p. 38; no database gives a controller's own
# Filters: whatever the switch some of them have, the output comes to stand at the input.
# Input pin, high and low limit, and the time: a time constant, or cycles where it says so.
_LAGS = {
    **dict.fromkeys(("4036", "4037"), (2, None, None, "2")), **dict.fromkeys(("4038", "4039"), (2, None, None, 3)),
    "403A": (1, None, None, "2"), "403B": (1, None, None, 2),
    **dict.fromkeys(("403C", "403D"), (2, "2", "3", "6")), **dict.fromkeys(("403E", "403F"), (2, "2", "3", 4)),
    "4040": (1, "2", "3", "6"), "4041": (1, "2", "3", 3),
    "407A": (1, None, None, "cycles"), **dict.fromkeys(("408B", "408C"), (2, None, None, "cycles")),
    "2107": (1, "1", "2", None), "20FD": (1, None, None, None)}
_THERE = 5                           # time constants after which a filter has arrived (99.3 %)
# What hangs on how the input moves: 0 while it stands still. The time constant of a rate of change.
_CHANGES = {**dict.fromkeys(("4070", "4071", "4072", "408D", "408E", "408F"), "3"), "40B5": None}
# Integrals, high and low limit. Known only while they track: pin 1 on, the value on pin 3.
_INTEGRALS = {**dict.fromkeys(("406C", "406D"), ("3", "4")), **dict.fromkeys(("406E", "406F"), (4, 5))}
_HOLD = "40CA"                       # passes pin 2 on while pin 1 is on, then keeps it
TAKES_TIME = ("ramp", "dead_time", "lag", "change")


def _middle(*figures):
    return median(figures)


_MATHS = {
    **dict.fromkeys(("401A", "401B", "401C", "0042"), lambda a, b: a + b),
    **dict.fromkeys(("4021", "4022", "4023", "4024", "4025", "4026", "0043"), lambda a, b: a - b),
    **dict.fromkeys(("4027", "4028", "4029", "406B"), lambda a, b: a * b),
    **dict.fromkeys(("402A", "402B", "402C", "402D", "402E", "402F"),
                    lambda a, b: a / b if b else None),
    **dict.fromkeys(("401D", "401E", "401F"), lambda a, b: (a + b) / 2),
    "4020": lambda a, b, c: (a + b + c) / 3,
    **dict.fromkeys(("4042", "4043", "4044", "004A"), max),
    **dict.fromkeys(("4045", "4046", "4047", "004B", "210F"), min),
    "4054": min, "4056": max, "4067": max, "4068": min,
    **dict.fromkeys(("4064", "0048"), abs), **dict.fromkeys(("4079", "1015"), lambda a: -a),
    **dict.fromkeys(("4069", "100B"), _middle),
    "4033": lambda a: sqrt(max(a, 0.0)), "405D": exp,
    "2100": lambda a, b, c, d: a + b + c - d, "2101": lambda a, b, c, d: a + b - c - d,
    "2102": lambda a, b, c, d: a - b - c - d,
}
# The same with a setting p. The last two are told by name only, and known where p is 1.
_SCALED = {
    "406A": ("2", lambda p, a: a * p), "4034": ("2", lambda p, a: a ** p if a > 0 else None),
    "4066": ("2", lambda p, a: a if abs(a) >= p else 0.0),
    "0045": ("1", lambda p, a, b: a * b if p == 1 else None),
    "0046": ("1", lambda p, a, b: a / b if p == 1 and b else None)}
_GAIN = "406A"
_CHOICES = {code for code, work in _MATHS.items() if work in (max, min, _middle)}    # one of the figures that go in
_WORD_CHECK = "1027"                 # on when the word is not 0


def number(text):
    """A setting as a number; None when the drawing leaves it empty or in words."""
    try:
        return float(str(text).replace(",", ""))
    except ValueError:
        return None


def _known_kinds() -> dict:
    kinds = {code: GATES[sem["op"]] for code, sem in cond_tree._sem().items()
             if sem.get("op") in GATES}
    kinds.update({code: "latch_" + sem.get("priority", "reset")
                  for code, sem in cond_tree._sem().items() if sem.get("op") == "SR"})
    kinds.update({code: "latch_" + first for code, first in _LATCHES.items()})
    kinds.update({code: kind for code, (kind, _unit) in TIMERS.items()})
    for codes, kind in ((_PASS, "pass"), (_TRANSFERS, "transfer"), (_COMPARE, "compare"), (_APART, "apart"),
                        (_POINTS, "point"), (_BUTTONS, "button"), (_SELECT, "select"), (_SETTINGS, "setting"),
                        (_PLANT, "plant"), (_TERMINAL, "terminal"), (_FIXED, "alarm"), (_VARIABLE, "alarm"),
                        (_SUM_BITS, "sum_bits"), (_MATHS, "maths"), (_SCALED, "scaled"), (_LIMITS, "limit"),
                        (_RAMPS, "ramp"), (_LAGS, "lag"), (_CHANGES, "change"), (_INTEGRALS, "integral"),
                        (_CURVES, "curve")):
        kinds.update(dict.fromkeys(codes, kind))
    kinds.update({ANY: "any", _TWO_OF_THREE: "2oo3", "003F": "xor", _DEAD_TIME: "dead_time", _HOLD: "hold",
                  _CLOCK: "clock", _WORD_CHECK: "word_check"})
    return kinds


KINDS = _known_kinds()


def kind(block) -> str:
    return KINDS.get(block.code, "opaque")


def _set_at(block, pins: dict, where):
    """A setting: a parameter's number in quotes, or a pin's number."""
    return pins.get(where) if isinstance(where, int) else number(block.par.get(where, ""))


def delay(block, pins: dict):
    """The time a timer block is set to, in seconds; None when it is not known."""
    if block.code == _ONE_CYCLE:
        return _CYCLE[0]
    _what, unit = TIMERS[block.code]
    set_to = _set_at(block, pins, 2 if block.code in _TIME_ON_PIN else "1" if block.code in _TIME_FIRST else "2")
    return None if set_to is None else set_to * unit


def dead_time(block):
    """The shortest and the longest a dead time can be, in seconds; None when its setting is not known."""
    cycles, times = (number(block.par.get(p, "")) for p in "23")
    return None if cycles is None or times is None else tuple(cycles * times * cycle for cycle in _CYCLE)


def comes_to(block, pins: dict) -> tuple:
    """(value, seconds): where a filter or a rate of change comes to stand once its inputs
    keep still, and the longest that takes; None for what is not known. Until then its
    output is on its way, and not known."""
    if block.code in _CHANGES:
        time = _CHANGES[block.code]
        constant = None if time is None else number(block.par.get(time, ""))
        return (0, _CYCLE[1]) if time is None else (0.0, None if constant is None else _THERE * constant)
    source, high, low, time = _LAGS[block.code]
    value = pins.get(source)
    if value is not None and high is not None:
        most, least = _set_at(block, pins, high), _set_at(block, pins, low)
        if None in (most, least) or not least <= value <= most:
            value = None                         # with its switch off the limits do not count
    if time == "cycles":
        cycles, times = number(block.par.get("2", "")), number(block.par.get("3", "")) if source == 2 else 1.0
        return value, None if None in (cycles, times) else cycles * times * _CYCLE[1]
    constant = None if time is None else _set_at(block, pins, time)
    return value, None if constant is None else _THERE * constant


def on_or_off(block) -> bool:
    """Whether a block with no gate and no time in it gives on or off, and not a figure."""
    return kind(block) in ("compare", "apart", "clock", "word_check", "button", "const") or block.code == _SWITCH \
        or _CHANGES.get(block.code, "") is None


def switch_pin(block):
    """The pin that is on or off among the figures a block reads; None where there is none."""
    what = kind(block)
    if what in ("transfer", "ramp"):
        return (_TRANSFERS if what == "transfer" else _RAMPS)[block.code][0]
    return 1 if what in ("integral", "hold", "clock") or what == "lag" and _LAGS[block.code][0] == 2 else None


def passed_on(block):
    """The pin whose figure comes out again, sooner or later, of a block that filters, delays
    or limits it; None for any other block."""
    what = kind(block)
    if what in ("ramp", "lag"):
        return _RAMPS[block.code][1] if what == "ramp" else _LAGS[block.code][0]
    return 1 if what in ("dead_time", "limit", "pass", "point") else None


def handed_on(block) -> tuple:
    """The pins whose figure comes out as it went in, sooner or later: also either side of a
    transfer."""
    if kind(block) == "transfer":
        return _TRANSFERS[block.code][1:]
    pin = passed_on(block)
    return () if pin is None else (pin,)


def chosen_among(block) -> tuple:
    """The pins of a block that gives one of the figures that go in, whichever it is: of the
    transmitters of one measurement, the middle or the highest one."""
    if block.code in _SELECT:
        return _SELECT[block.code][0]
    return tuple(pin for pin, *_signal in block.ins) if block.code in _CHOICES else ()


def of_one_measurement(block) -> bool:
    """Whether what goes into such a block is one measurement by the design's own word: the
    gates for two or three sensors (DOUBLE, TRIPLE)."""
    return block.code in _SELECT


def set_rates(block) -> bool:
    """Whether the rates of a rate limiter are settings, and not signals that may change."""
    return not _RAMPS[block.code][3]


def ramp(block, pins: dict) -> tuple:
    """(where a rate limiter is going, its rate up, its rate down); None for what is
    not known. Switched off, or set to no limit, it goes there at once: an endless rate."""
    switch, source, rates, on_pins = _RAMPS[block.code]
    on = 1 if switch is None else pins.get(switch)
    if on is None:
        return None, None, None
    if on == 0:
        return pins.get(source), inf, inf
    up, down = (pins.get(r) if on_pins else number(block.par.get(str(r), "")) for r in rates)
    if None not in (up, down) and min(up, down) >= _NO_LIMIT:
        up = down = inf
    return pins.get(source), up, down


# ── gates ────────────────────────────────────────────────────────────────────

def all_of(values):
    if 0 in values:
        return 0
    return None if None in values else 1


def any_of(values):
    if 1 in values:
        return 1
    return None if None in values else 0


def flip(value):
    return None if value is None else 1 - value


def _any_sent(values):
    """A signal several controllers send: a contact is on when any of them has it on, a
    measurement is known while they agree."""
    if all(value in (0, 1, None) for value in values):
        return any_of(values)
    return values[0] if len(set(values)) == 1 else None


def _two_of_three(values):
    if values.count(1) >= 2:
        return 1
    return 0 if values.count(0) >= 2 else None


_GATHER = {"and": all_of, "or": any_of, "any": _any_sent, "2oo3": _two_of_three}


def latch(first: str, setting, reset, held):
    """A flip-flop: what it holds, from its set and reset inputs and what it held. `first`
    is which of the two wins, "either" where that is not known."""
    outcomes = set()
    for s in (0, 1) if setting is None else (setting,):
        for r in (0, 1) if reset is None else (reset,):
            if s and r:
                outcomes.update({"reset": (0,), "set": (1,)}.get(first, (0, 1)))
            else:
                outcomes.add(1 if s else 0 if r else held)
    return outcomes.pop() if len(outcomes) == 1 else None


def compare(side: str, value, limit, back, held):
    """A limit with its own way back: between the two the output stays as it was."""
    if value is None or limit is None:
        return None
    back = limit if back is None else back
    if value >= limit if side == "high" else value <= limit:
        return 1
    if limit == back or (value < back if side == "high" else value > back):
        return 0
    return held


def points(block) -> tuple:
    """The points ((x, y), …) of a function generator; none when one of them is not set.
    Read from the drawing once and kept on the block: a run asks for them 100,000 times."""
    kept = vars(block)
    if "points" not in kept:
        count, first = _CURVES[block.code]
        count = count if isinstance(count, int) else int(number(block.par.get(count, "")) or 0)
        spots = tuple((number(block.par.get(str(first + 2 * i), "")), number(block.par.get(str(first + 1 + 2 * i), "")))
                      for i in range(count))
        kept["points"] = () if any(None in spot for spot in spots) else spots
    return kept["points"]


def _curve(block, x):
    """A function generator: straight lines between its points, flat beyond them."""
    spots = points(block)
    return None if x is None or len(spots) < 2 else along(spots, x)


def along(spots, x: float) -> float:
    """What a curve through the points ((x, y), …) gives at x, flat beyond them."""
    if x <= spots[0][0]:
        return spots[0][1]
    for (x0, y0), (x1, y1) in zip(spots, spots[1:]):
        if x <= x1:
            return y1 if x1 == x0 else y0 + (y1 - y0) * (x - x0) / (x1 - x0)
    return spots[-1][1]


# ── a block's inputs and outputs ─────────────────────────────────────────────

def read(block, values) -> dict:
    """{pin: value} of a block's inputs, an inverted pin turned over."""
    return {pin: flip(values[signal]) if inverted and values[signal] in (0, 1) else values[signal]
            for pin, signal, inverted in block.ins}


def levels(block, pins: dict, held) -> list:
    """The limits of an alarm block: [(signal, 1/0/None before its delay, delay)].

    `held(signal)` is what the limit was at before, for the dead band. A cut-out pin
    at 1 switches the high or the low limits off."""
    fixed = block.code in _FIXED
    shape = (*_FIXED[block.code], _FIXED_CUTOUT) if fixed else _VARIABLE[block.code]
    _value_pin, table, cutout = shape
    made, out = dict(block.outs), []
    for pin, (side, where, wait, band) in table.items():
        if pin not in made:
            continue
        limit = number(block.par.get(str(where), "")) if fixed else pins.get(where)
        gap = number(block.par.get(str(band), "")) or 0.0
        back = None if limit is None else limit - gap if side == "high" else limit + gap
        off = pins.get(cutout[0 if side == "high" else 1], 0)
        state = compare(side, pins.get(1), limit, back, held(made[pin]))
        out.append((made[pin], all_of([state, flip(off)]),
                    number(block.par.get(str(wait), "")) or 0.0))
    return out


def _value_pin(block) -> int:
    if block.code in _FIXED:
        return _FIXED[block.code][0]
    if block.code in _VARIABLE:
        return _VARIABLE[block.code][0]
    if block.code in _SELECT:
        return _SELECT[block.code][1]
    if block.code in _POINTS:
        return 3
    if block.code in _PLANT:
        return 1
    return min(pin for pin, _signal in block.outs)


def _one(block, what: str, pins: dict, held):
    """The value of a block's first output, for the kinds that have no time in them."""
    values = list(pins.values())
    if what in _GATHER:
        return _GATHER[what](values)
    if what == "not":
        return flip(values[0]) if values else None
    if what == "xor":
        return None if None in values or len(values) != 2 else int(values[0] != values[1])
    if what == "const":
        return cond_tree._sem()[block.code].get("val")
    if what == "setting":
        return number(block.par.get(_SETTINGS[block.code], ""))
    if what in ("pass", "point"):
        return pins.get(1)
    if what.startswith("latch_"):
        return latch(what[6:], pins.get(1, 0), pins.get(2, 0), held)
    if what == "transfer":
        side, one, nought = map(pins.get, _TRANSFERS[block.code])
        if side is None:
            return one if one == nought else None
        return one if side else nought
    if what == "compare":
        side, limit, back = _COMPARE[block.code]
        return compare(side, pins.get(1), _set_at(block, pins, limit), _set_at(block, pins, back), held)
    if what == "hold":
        return pins.get(2) if pins.get(1) == 1 else held if pins.get(1) == 0 else None
    if what == "clock":
        return 0 if pins.get(1) == 0 else None
    return _number_out(block, what, pins, held)


def _agreed(readings: list):
    """What a dual or triple sensor passes on: which reading (high, average, median, A,
    B) is the operator's choice on the screen, so it is known when they agree."""
    if None in readings or max(readings) - min(readings) > 1e-6 * max(1.0, abs(readings[0])):
        return None
    return readings[0]


def _number_out(block, what: str, pins: dict, held):
    if what == "apart":
        apart = None if None in (pins.get(1), pins.get(2)) else abs(pins[1] - pins[2])
        return compare("high", apart, number(block.par.get("2", "")), number(block.par.get("3", "")), held)
    if what == "word_check":
        return None if pins.get(1) is None else int(pins[1] != 0)
    if what == "integral":
        most, least = (_set_at(block, pins, where) for where in _INTEGRALS[block.code])
        if pins.get(1) != 1 or None in (pins.get(3), most, least):
            return None
        return float(max(least, min(most, pins[3])))
    if what == "sum_bits":
        gains = [number(block.par.get(str(pin + 1), "")) for pin in pins]
        if None in gains or None in pins.values():
            return None
        return sum(gain * value for gain, value in zip(gains, pins.values()))
    if what == "curve":
        return _curve(block, pins.get(1))
    if what == "limit":
        nearer, limit = _LIMITS[block.code]
        value, limit = pins.get(1), number(block.par.get(limit, ""))
        return None if value is None or limit is None else nearer(value, limit)
    if what in ("maths", "scaled"):
        values = [pins[pin] for pin in sorted(pins)]
        rule = _MATHS.get(block.code)
        if rule is None:
            where, rule = _SCALED[block.code]
            values.insert(0, number(block.par.get(where, "")))
        try:
            return None if None in values else rule(*values)
        except (TypeError, OverflowError):   # an input the drawing leaves open
            return None
    if what == "select":
        return _agreed([pins.get(pin) for pin in _SELECT[block.code][0]])
    return None


def output(block, pins: dict, held) -> dict:
    """{signal: value} a block makes at once. `held(signal)` is what it made before.
    The levels of an alarm and the output of a timer wait, so they are not here."""
    what = kind(block)
    if (not block.outs or what in ("opaque", "plant", "terminal", "button", *TAKES_TIME)
            or block.code in TIMERS):
        return {}
    first = _value_pin(block)
    made = dict(block.outs)
    if first not in made:
        return {}
    value = pins.get(1) if what == "alarm" else _one(block, what, pins, held(made[first]))
    return {made[first]: value}


def quiet(block) -> list:
    """The outputs that are 0 while nothing is wrong or moves and nobody touches a button:
    a point's "quality bad", a selector's "tripped to manual", an operator's push."""
    what = kind(block)
    if what in ("button", "change"):
        return [signal for _pin, signal in block.outs]
    if what not in ("plant", "point", "alarm", "select"):
        return []
    first = _value_pin(block)
    level_pins = set()
    if block.code in _FIXED:
        level_pins = set(_FIXED[block.code][1])
    elif block.code in _VARIABLE:
        level_pins = set(_VARIABLE[block.code][1])
    return [signal for pin, signal in block.outs if pin != first and pin not in level_pins]


# ── the other way: from what is known to what it takes ───────────────────────

def _last_one(pins: dict, out, settled) -> dict:
    """An AND at 0 (an OR at 1) whose other inputs are all known: the last decides."""
    if out == settled:                       # AND at 1, OR at 0: every input is so
        return dict.fromkeys(pins, settled)
    left = [pin for pin, value in pins.items() if value is None]
    if len(left) == 1 and all(v == settled for p, v in pins.items() if p != left[0]):
        return {left[0]: 1 - settled}
    return {}


def _latch_inputs(first: str, pins: dict, out) -> dict:
    if first == "either":
        return {2: 0} if out == 1 and pins.get(1) == 0 else {1: 0} if out == 0 and pins.get(2) == 0 else {}
    if first == "reset":
        if out == 1:
            return {2: 0}
        return {2: 1} if pins.get(1) == 1 else {1: 0} if pins.get(2) == 0 else {}
    if out == 0:
        return {1: 0}
    return {2: 0} if pins.get(1) == 0 else {1: 1} if pins.get(2) == 1 else {}


def inputs_from(block, pins: dict, out) -> dict:
    """{pin: value} a block's inputs must have for its first output to be `out`, with
    the plant at rest. A steady timer passes its input on; a pulse says nothing."""
    what = kind(block)
    if what == "and":
        return _last_one(pins, out, 1)
    if what in ("or", "any") and out in (0, 1):
        return _last_one(pins, out, 0)
    if what == "not":
        return {pin: flip(out) for pin in pins}
    if what in ("pass", "point", "on_delay", "off_delay", "dead_time"):
        return {1: out}
    if what.startswith("latch_"):
        return _latch_inputs(what[6:], pins, out)
    if what == "transfer":
        side, one, nought = _TRANSFERS[block.code]
        return {one if pins[side] else nought: out} if pins.get(side) in (0, 1) else {}
    if what == "xor" and list(pins.values()).count(None) == 1:
        known = next(v for v in pins.values() if v is not None)
        return {pin: int(known != out) for pin, v in pins.items() if v is None}
    if what == "2oo3" and flip(out) in pins.values():
        odd = next(pin for pin, v in pins.items() if v == 1 - out)
        return {pin: out for pin in pins if pin != odd}
    return {}
