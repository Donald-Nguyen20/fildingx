"""core/logic_devices.py — what is inside the DCS blocks the operator works from the screen.

On the logic sheets the block that drives a motor, a valve or a breaker is one box with
some twenty pins: "F-SP" and "Auto ST" go in, "ST DMD" and "Tripped" come out. What it does
with them is in no database, only in the vendor's manual: 6F6S0281 Rev.11, TAG Macro
Instructions (VP1-C-L2-I-CB-00018), one diagram a block. Those diagrams are written here as
they are drawn, one line a gate, so that the logic can be followed through a device instead
of ending at it. So are those of the blocks that drive nothing themselves (`SCREENS`): the
sequences and their steps, the selectors, the stations of a controller.

A line reads `signal = expression`: ~ not, & and, | or, and

    reset_first(s, r)       a flip-flop, reset stronger (the circled R)
    set_first(s, r)         a flip-flop, set stronger (the circled S)
    after(T, x)             x, once it has lasted the time in parameter T
    came(x)                 a pulse as x comes on, one sample long
    pick(x, a, b)           a figure: a while x is on, else b
    tracked(x, a, h, l)     an integral: a, between h and l, while x is on; else not known
    apart(a, b, D)          two figures as far apart as parameter D

`push_…` is the operator pressing that button on the screen. A pin left open on the sheet
is 0. What a diagram does not show (the SP DMD of MOV2-SH) is left unknown.

What the plant does about a command is not in here: a stop command is not a stopped pump.
Qt-free.
"""
from __future__ import annotations

import ast
from functools import lru_cache
from typing import NamedTuple

from core import logic_blocks as lb
from core.logic_limits import endless
from core.logic_net import Block

_MODE = """
auto = reset_first(push_auto | to_auto, push_manual | to_manual | ~ready)
"""
# Pages 58-60 (SWGR) and 61-63 (SWGR-L); both share the ends.
_MOTOR_MODE = """
ready = ~local & ~fail
auto = reset_first(push_auto | to_auto, push_manual | to_manual | ~ready | tripped | locked)
locked = set_first(push_lock & ~auto | lock, push_unlock)
may_start = ready & (~start_inhibit | late_stop) & ~tripped
may_stop = ready & (~stop_inhibit | late_start)
by_hand = push_stop & ~auto
ask_start = push_start & ~auto | auto & auto_start | start_anyway
ask_stop = by_hand | auto & auto_stop
"""
_MOTOR_END = """
stop = own_stop | forced_stop
start_cmd = start & ~running
stop_cmd = stop & ~stopped
stopping = reset_first(own_stop, stopped)
was_on = reset_first(running, by_hand | stopping | trip_reset)
tripped = was_on & stopped
told_start = reset_first(start_cmd, local | stop | run_bad | running)
told_stop = reset_first(stop_cmd, local | start | stop_bad | stopped)
late_start = after(T_START, told_start) & ~running
late_stop = after(T_STOP, told_stop) & ~stopped
abnormal = tripped | fail | racked_out | late_start | late_stop
"""
_SWGR = _MOTOR_MODE + """
own_stop = locked | outside_stop | may_stop & ask_stop
start = ~locked & ~stop & ~fail & may_start & ask_start
""" + _MOTOR_END
_SWGR_L = _MOTOR_MODE + """
link_stop = reset_first(may_stop & ask_stop, ~may_stop | stopped | after(T_LINK_STOP, link_stop))
own_stop = locked | outside_stop | link_stop & ~link_stop_inhibit
link_start = reset_first(ask_start, ~may_start | ask_stop | locked | running | fail | stop | after(T_LINK_START, link_start))
start = link_start & ~link_start_inhibit
""" + _MOTOR_END

_ASK = """
ask_open = push_open & ~auto | auto & auto_open | forced_open
ask_close = push_close & ~auto | auto & auto_close | forced_close
"""
# A motor valve is closed by its position, or by its torque (`by_torque`, a setting of the
# block): then, once it has met its closed contact, it is driven on until the torque comes.
_ASK_MOTOR_VALVE = _ASK.rstrip() + """ | seating
seating = by_torque & reset_first(came(closed), over_torque)
"""
# Page 35: the command ends with the request.
_MOV_NSH = """
ready = ~local & ~fail
may_open = ready & ~open_inhibit & ~forced_close
may_close = ready & ~close_inhibit & ~forced_open
open_cmd = ask_open & may_open & ~fail & ~opened & ~(over_torque & ~closed) & ~close_cmd
close_cmd = ask_close & may_close & ~fail & ~over_torque & (by_torque | ~closed) & ~open_cmd
abnormal = fail | over_torque & (~closed | ~by_torque & ~open_cmd)
""" + _MODE + _ASK_MOTOR_VALVE
# Page 45: the same, the command held until the valve is there.
_MOV_SH = """
ready = ~local & ~fail
may_open = ready & ~open_inhibit & ~forced_close
may_close = ready & ~close_inhibit & ~forced_open
ask_stop = push_stop & ~auto | auto & auto_stop | local
open_cmd = reset_first(ask_open & may_open, fail | ask_stop | opened | over_torque & ~closed | close_cmd)
close_cmd = reset_first(ask_close & may_close, open_cmd | ask_stop | fail | ~by_torque & closed | over_torque)
late_open = after(T_OPEN, open_cmd) & ~open_bad & ~opened & ~local
late_close = after(T_CLOSE, close_cmd) & ~close_bad & ~closed & ~local
abnormal = over_torque & (~closed | ~by_torque & ~open_cmd) | fail | late_open | late_close
""" + _MODE + _ASK_MOTOR_VALVE
# Page 51: two solenoids.
_D_SOV = """
ready = ~fail
may_open = (~open_inhibit | late_close) & ~forced_close & ready
may_close = (~close_inhibit | late_open) & ~forced_open & ready
open_cmd = ask_open & may_open & ~close_cmd
close_cmd = ask_close & may_close & ~open_cmd
told_open = reset_first(open_cmd, close_cmd | open_bad | opened)
told_close = reset_first(close_cmd, open_cmd | close_bad | closed)
late_open = after(T_OPEN, told_open) & ~opened
late_close = after(T_CLOSE, told_close) & ~closed
abnormal = fail | late_open | late_close
""" + _MODE + _ASK
# Pages 53 and 55: one solenoid, energized to open or to close.
_S_SOV = """
ready = ~fail
may_open = ~open_inhibit & ~forced_close & ready
may_close = ~close_inhibit & ~forced_open & ready
late_open = after(T_OPEN, {opening}) & ~open_bad & ~opened
late_close = after(T_CLOSE, {closing}) & ~close_bad & ~closed
abnormal = fail | late_open | late_close
""" + _MODE + _ASK
_SOV_EO = _S_SOV.format(opening="open_cmd", closing="~open_cmd") + """
open_cmd = reset_first(ask_open & may_open, ask_close & may_close)
"""
_SOV_EC = _S_SOV.format(opening="~close_cmd", closing="close_cmd") + """
close_cmd = reset_first(ask_close & may_close, ask_open & may_open)
"""
# Page 67: a breaker, worked by hand only.
_BREAKER = """
close_cmd = push_close & ~inhibit & ~fail & ~open_cmd
open_cmd = push_open & ~inhibit & ~close_cmd
told_close = reset_first(close_cmd, inhibit | open_cmd | close_bad | closed)
told_open = reset_first(open_cmd, inhibit | close_cmd | open_bad | opened)
late_close = after(T_CLOSE, told_close) & ~closed
late_open = after(T_OPEN, told_open) & ~opened
abnormal = racked_out | fail | late_close | late_open
"""


# Page 77: the master of a sequence. "PAS" is the plant's automatic start and stop, "OPS" the operator.
_SEQUENCE = """
pas = reset_first(push_pas | to_pas, push_ops | to_ops | fault)
ops = ~pas
start = push_start
reset = push_reset
may_start = auxiliaries_auto & ~start_inhibit & ~(other_proceeding | auxiliaries_fail)
hindered = ~may_start | step_fault
ended = ops & push_reset | complete
proceeding = reset_first(pas & start_demand | ops & push_start, ops & push_pause | ended | hindered)
steps_proceeding = reset_first(proceeding, ended)
fault = steps_proceeding & hindered
abnormal = fault
"""
# Page 111: one step of it.
_STEP = """
may = ~start_inhibit | going
going = master & sequence & previous & may & ~done
late = after(T_STEP, going)
proceeding = going & ~late
fault = reset_first(late | ~may & previous & ~done | going & auxiliaries_fail, done | start | reset | complete)
done = reset_first(sequence & (push_bypass | step_complete), ~(previous & sequence))
"""
# Pages 84, 117, 118 and 123: the stations of a controller. The figure put out is an integral: what it
# is worked out from in Auto is not in the block (but for a set point, which goes after its Auto SV).
_STATION_MODE = """
auto = reset_first(push_auto | to_auto, push_manual | to_manual | drive_abnormal)
"""
_SV = """
auto = reset_first(push_auto | to_auto, push_manual | to_manual)
value = tracked(override | auto, pick(override, override_value, auto_value), high, low)
"""
_MV = _STATION_MODE + """
value = tracked(override, override_value, high, low)
"""
_OFF_POSITION = """
off_position = after(T_OFF, ~position_bad & apart(position, pick(external, external_value, value), OFF))
abnormal = off_position | drive_abnormal | control_abnormal
"""
_MV_ONLY = _MV + """
abnormal = drive_abnormal | control_abnormal
"""
_MV_POS = _MV + _OFF_POSITION
_MV_FF_POS = _STATION_MODE + """
forced_1 = override_1 & ~drive_abnormal
forced_2 = auto & ~forced_1 & (override_2 | hold) & ~drive_abnormal
value = tracked(forced_1 | forced_2, pick(override_1 | override_2, pick(override_1, override_value_1, override_value_2), value), high, low)
""" + _OFF_POSITION


class Device(NamedTuple):
    """One kind of block: its pins by the names used above, its diagram, its settings."""
    kind: str                        # "motor", "valve" or "breaker"; of `SCREENS` what it is
    pins: dict                       # {name: pin number}, inputs and outputs
    times: dict                      # {name: parameter number}, in seconds or as `apart` has it
    logic: str
    switch: tuple = ()               # (name, parameter number): on where that parameter is 1


def _numbered(names: str) -> dict:
    return {name: i + 1 for i, name in enumerate(names.split())}


_VALVE_IN = "to_auto to_manual auto_open forced_open open_inhibit auto_close forced_close close_inhibit "
_SOV_IN = _VALVE_IN + "fail opened closed open_bad close_bad auto "

DEVICES = {
    "SWGR_TG": Device("motor", _numbered(
        "to_auto to_manual lock auto_start start_anyway start_inhibit auto_stop forced_stop stop_inhibit "
        "outside_stop local racked_out fail running stopped run_bad stop_bad trip_reset "
        "auto locked start_cmd stop_cmd tripped late_start late_stop abnormal"),
        {"T_START": "9", "T_STOP": "10"}, _SWGR),
    "SWGRL_TG": Device("motor", _numbered(
        "to_auto to_manual lock auto_start start_anyway start_inhibit link_start_inhibit auto_stop forced_stop "
        "stop_inhibit link_stop_inhibit outside_stop local racked_out fail running stopped run_bad stop_bad "
        "trip_reset auto locked start_cmd link_start stop_cmd link_stop tripped late_start late_stop abnormal"),
        {"T_START": "11", "T_STOP": "12", "T_LINK_START": "9", "T_LINK_STOP": "10"}, _SWGR_L),
    "M2NSH_TG": Device("valve", _numbered(
        _VALVE_IN + "local fail over_torque opened closed position auto open_cmd close_cmd abnormal"),
        {}, _MOV_NSH, ("by_torque", "7")),
    "M2SH_TG": Device("valve", _numbered(
        "to_auto to_manual auto_open forced_open open_inhibit auto_stop auto_close forced_close close_inhibit "
        "local fail over_torque opened closed open_bad close_bad position "
        "auto open_cmd stop_cmd close_cmd late_open late_close abnormal"),
        {"T_OPEN": "9", "T_CLOSE": "10"}, _MOV_SH, ("by_torque", "8")),
    "DSOV_TG": Device("valve", _numbered(_SOV_IN + "open_cmd close_cmd late_open late_close abnormal"),
                      {"T_OPEN": "7", "T_CLOSE": "8"}, _D_SOV),
    "SSEO_TG": Device("valve", _numbered(_SOV_IN + "open_cmd late_open late_close abnormal"),
                      {"T_OPEN": "7", "T_CLOSE": "8"}, _SOV_EO),
    "SSEC_TG": Device("valve", _numbered(_SOV_IN + "close_cmd late_open late_close abnormal"),
                      {"T_OPEN": "7", "T_CLOSE": "8"}, _SOV_EC),
    "CIRB_TG": Device("breaker", _numbered(
        "inhibit racked_out fail closed opened close_bad open_bad close_cmd open_cmd late_close late_open abnormal"),
        {"T_OPEN": "5", "T_CLOSE": "6"}, _BREAKER),
}


def _selector(count: int) -> Device:
    """Page 89: one out of several, by a button or on request; what is asked for puts the others out."""
    each = [str(i + 1) for i in range(count)]
    logic = [line for i in each for line in (
        "asked_%s = (push_%s | request_%s) & ~inhibit_%s" % (i, i, i, i),
        "selected_%s = reset_first(asked_%s, %s)" % (i, i, " | ".join("asked_" + j for j in each if j != i)))]
    return Device("selector", _numbered(" ".join(
        "%s_%s" % (pin, i) for pin in ("request", "inhibit", "selected") for i in each)), {}, "\n".join(logic))


# The blocks with a face on the operator's screen that drive nothing themselves.
SCREENS = {
    "SEQM_TG": Device("sequence", _numbered(
        "start_demand to_pas to_ops complete auxiliaries_auto start_inhibit other_proceeding auxiliaries_fail step_fault "
        "pas ops start proceeding steps_proceeding reset fault may_start abnormal"), {}, _SEQUENCE),
    "SEQS_TG": Device("step", _numbered(
        "master sequence previous start_inhibit auxiliaries_fail step_complete start reset complete "
        "proceeding fault done"), {"T_STEP": "4"}, _STEP),
    "SV_TG": Device("station", _numbered(
        "to_auto to_manual auto_value override override_value high low measured auto value"), {}, _SV),
    "MV_TG": Device("station", _numbered(
        "to_auto to_manual change override override_value high low external_value shown_1 shown_2 shown_3 "
        "control_abnormal drive_abnormal auto value abnormal"), {}, _MV_ONLY),
    "MVPOS_TG": Device("station", _numbered(
        "to_auto to_manual change override override_value high low external_value position position_bad shown_1 shown_2 "
        "control_abnormal drive_abnormal auto value off_position abnormal"),
        {"OFF": "14", "T_OFF": "15"}, _MV_POS, ("external", "16")),
    "MVFP_TG": Device("station", _numbered(
        "to_auto to_manual change override_1 override_2 hold override_value_1 override_value_2 high low external_value "
        "position position_bad shown_1 shown_2 feed_forward control_abnormal drive_abnormal "
        "forced_1 forced_2 auto value off_position abnormal"),
        {"OFF": "14", "T_OFF": "15"}, _MV_FF_POS, ("external", "16")),
    **{"SEL%d_TG" % count: _selector(count) for count in range(2, 9)}}
_DIAGRAMS = {**DEVICES, **SCREENS}

# What a pin does to the device, in the order it matters to whoever looks the device up.
ROLES = {
    "motor": (("forced_stop", "Stops when"), ("outside_stop", "Stops when"),
              ("start_inhibit", "Cannot start when"), ("link_start_inhibit", "Waits to start while"),
              ("start_anyway", "Starts when"), ("auto_start", "In Auto, starts when"),
              ("auto_stop", "In Auto, stops when"), ("stop_inhibit", "Cannot be stopped when"),
              ("link_stop_inhibit", "Waits to stop while"), ("lock", "Locked when")),
    "valve": (("forced_close", "Closes when"), ("forced_open", "Opens when"),
              ("close_inhibit", "Cannot close when"), ("open_inhibit", "Cannot open when"),
              ("auto_close", "In Auto, closes when"), ("auto_open", "In Auto, opens when"),
              ("auto_stop", "In Auto, stands still when")),
    "breaker": (("inhibit", "Cannot be switched when"),),
}
# The two things a device can have come to, first the one a trip sends it to; and the words the
# name of a contact ends with that says so.
STATES = {"motor": ("stopped", "running"), "valve": ("closed", "opened"), "breaker": ("opened", "closed")}
STATE_WORDS = {"RUN": "running", "RUNNING": "running", "STPD": "stopped", "STOPPED": "stopped",
               **dict.fromkeys(("OPN", "OPND", "OPEN", "OPENED"), "opened"),
               **dict.fromkeys(("CLS", "CLSD", "CLOSE", "CLOSED"), "closed")}
# The outputs, as they are told when their net has no name of its own.
OUTPUTS = {"auto": "AUTO", "locked": "LOCKED", "start_cmd": "START COMMAND", "stop_cmd": "STOP COMMAND",
           "link_start": "LINK START", "link_stop": "LINK STOP", "tripped": "TRIPPED",
           "late_start": "DID NOT START", "late_stop": "DID NOT STOP", "abnormal": "ABNORMAL",
           "open_cmd": "OPEN COMMAND", "close_cmd": "CLOSE COMMAND",
           "late_open": "DID NOT OPEN", "late_close": "DID NOT CLOSE"}


def title(block) -> str:
    """What the DCS calls the device: "CEP A"."""
    return " ".join(str(block.par.get("2", "")).split()) or str(block.par.get("1", ""))


PUSHED = " BUTTON"                   # what the name of such a signal ends with
_PUSHES = {"push_auto": "AUTO", "push_manual": "MANUAL", "push_lock": "LOCK", "push_unlock": "UNLOCK",
           "push_start": "START", "push_stop": "STOP", "push_open": "OPEN", "push_close": "CLOSE",
           "push_pas": "PAS", "push_ops": "OPS", "push_reset": "RESET", "push_pause": "PAUSE",
           "push_bypass": "STEP BYPASS"}


def button(block, name: str) -> str:
    """The word on the button `push_…` stands for: of a selector the one its parameters give."""
    number = name.removeprefix("push_")
    if not number.isdigit():
        return _PUSHES[name]
    return str(block.par.get(str(int(number) + 2), "")).strip() or "No. " + number


@lru_cache(maxsize=None)
def _lines(symbol: str) -> tuple:
    """The diagram as ((name, expression), …)."""
    body = ast.parse(_DIAGRAMS[symbol].logic).body
    return tuple((line.targets[0].id, line.value) for line in body)


_SAMPLE = "0.1"                      # s, one cycle of the controller
# Macro codes of the DCS that do this, so an opened block is made of ordinary ones.
_CODES = {"and": "4001", "or": "4007", "latch_reset": "4011", "latch_set": "4012", "on_delay": "4013", "pulse": "4016",
          "transfer": "4048", "integral": "406E", "minus": "4021", "size": "4064", "above": "404E"}


class _Opener:
    """Writes one such block out as ordinary blocks. A value is 0, 1 or (signal, inverted)."""

    def __init__(self, block, number):
        self.block, self.number, self.made = block, number, []
        self.device = device = _DIAGRAMS[block.symbol]
        wired = {pin: (signal, bool(inverted)) for pin, signal, inverted in block.ins}
        outs = dict(block.outs)
        self.known = {name: wired.get(pin, 0) for name, pin in device.pins.items() if pin not in outs}
        if device.switch:
            name, parameter = device.switch
            self.known[name] = int(str(block.par.get(parameter, "")).strip() == "1")
        # Every name first: the diagrams go round, "tripped" stands before its own line.
        self.own = {}
        for name, _expression in _lines(block.symbol):
            out = outs.get(device.pins.get(name))
            self.own[name] = number(name) if out is None else out

    def run(self) -> list:
        for name, expression in _lines(self.block.symbol):
            self._drive(self.own[name], expression)
        return self.made

    def _add(self, what: str, ins: list, out=None, par: dict = None) -> tuple:
        out = self.number("") if out is None else out
        pins = tuple((i + 1, signal, inverted) for i, (signal, inverted) in enumerate(ins))
        self.made.append(Block(_CODES[what], self.block.sheet, pins, ((len(pins) + 1, out),), par or {}))
        return out, False

    def _drive(self, out: int, expression) -> None:
        """Make `out` what the expression says."""
        value = self._value(expression, out)
        if value in (0, 1):
            self._add("and" if value else "or", [], out)     # an AND of nothing is 1, an OR 0
        elif value != (out, False):
            self._add("and", [value], out)

    def _value(self, node, out=None):
        if isinstance(node, ast.Name):
            return self._named(node.id)
        if isinstance(node, ast.UnaryOp):
            value = self._value(node.operand)
            return 1 - value if value in (0, 1) else (value[0], not value[1])
        if isinstance(node, ast.BinOp):
            return self._gate(isinstance(node.op, ast.BitAnd), self._terms(node, type(node.op)), out)
        what, args = node.func.id, node.args
        if what == "came":
            return self._add("pulse", [self._value(args[0])], out, {"2": _SAMPLE})
        if what == "after":
            wait = self._set_at(args[0])
            if endless(lb.number(wait) or 0.0):
                return 0                         # how the design writes that it never comes
            return self._add("on_delay", [self._value(args[1])], out, {"2": wait})
        if what == "pick":
            side = self._value(args[0])
            if side in (0, 1):
                return self._figure(args[2 - side])
            return self._add("transfer", [side, self._figure(args[1]), self._figure(args[2])], out)
        if what == "tracked":
            on, value, high, low = self._value(args[0]), *map(self._figure, args[1:])
            on = self._constant(on) if on in (0, 1) else on
            return self._add("integral", [on, (self.number(""), False), value, high, low], out)
        if what == "apart":
            between = self._add("size", [self._add("minus", [self._figure(args[0]), self._figure(args[1])])])
            limit = self._set_at(args[2])
            return self._add("above", [between], out, {"2": limit, "3": limit, "4": "%"})
        setting, reset = map(self._value, args)
        if setting == 0:
            return 0                         # nothing ever sets it
        ins = [value if value not in (0, 1) else self._constant(value) for value in (setting, reset)]
        return self._add("latch_reset" if what == "reset_first" else "latch_set", ins, out)

    def _named(self, name: str):
        if name in self.own:
            return self.own[name], False
        if name.startswith("push_"):
            return self.number(name), False
        return self.known.get(name, 0)

    def _figure(self, node) -> tuple:
        """The signal of a figure; one of its own, never known, for a pin left open."""
        value = self._value(node)
        return (self.number(""), False) if value in (0, 1) else value

    def _set_at(self, name) -> str:
        return str(self.block.par.get(self.device.times[name.id], ""))

    def _constant(self, value: int) -> tuple:
        return self._add("and" if value else "or", [])

    def _terms(self, node, op) -> list:
        """a & b & c as one gate of three, as it is drawn."""
        if isinstance(node, ast.BinOp) and isinstance(node.op, op):
            return self._terms(node.left, op) + self._terms(node.right, op)
        return [node]

    def _gate(self, all_of: bool, terms: list, out):
        settles, left = (0 if all_of else 1), []
        for term in terms:                   # one at a time: what a constant settles is not built
            value = self._value(term)
            if value == settles:
                return settles
            if value != 1 - settles:
                left.append(value)
        if len(left) < 2:
            return left[0] if left else 1 - settles
        return self._add("and" if all_of else "or", left, out)


def opens(block) -> bool:
    """Whether what is inside a block is written here."""
    return block.symbol in _DIAGRAMS


def opened(block, number) -> list:
    """The ordinary blocks such a block stands for. `number(name)` gives the signal of
    a name inside it: the same one for the same name, a new one for ""."""
    return _Opener(block, number).run()


def left_unknown(block) -> tuple:
    """The outputs of such a block its diagram does not show, as (pin, signal)."""
    device = _DIAGRAMS[block.symbol]
    drawn = {device.pins.get(name) for name, _expression in _lines(block.symbol)}
    return tuple(out for out in block.outs if out[0] not in drawn)
