"""core/feed_pumps.py — the feedwater pumps as core/proposal.py needs them.

T-BFP A and B (10LAC10AP010, 10LAC20AP010: turbine driven, their trip in the
turbine's own oil) and M-BFP (10LAC30AP010: two motors on one shaft), their outlet
valves, and the unit runback and the MFT they lead to.

The logic itself is read from the DCS databases; this module holds only what they
do not: the state the plant starts from, what each device does when commanded, the
steps a reader can choose, and which signals are worth telling. Every address was
read on its sheet (Unit 1, databases of 17/07/2024) and is looked up when the model
is built, so a design that moved a net is refused with its address, not misread.

What nobody documents is an assumption and is listed as one: the outlet valves'
travel time, and the wires of the MFT relay panel, which the databases do not hold.
Qt-free.
"""
from __future__ import annotations

from dataclasses import dataclass

from core import logic_sim, proposal as pr
from core.proposal import Need, Set, Step, Watch

TSQ, UCS, BPS = "12 TSQ B.db", "01 UCS.db", "06 BPS A.db"
_LEVELS = tuple(f"11 TSQ A.db|665|0{n}" for n in (1, 2, 3))      # deaerator level A/B/C, mm
_LOADS = ("HA001G-11", "HA001N-11", "HA001S-14", f"{UCS}|360|11")   # MWD, its rate-limited copies, boiler demand
_MFT = f"{BPS}|293|01"
_NO_TURBINE = f"{BPS}|300|07"         # M-BFP runs without a T-BFP above 35 % load: an MFT
_NORMAL_LEVEL = 0.0                  # deaerator level, mm from its normal level
_FLOW = 900.0                        # inlet flow of a running pump, t/h: above every limit
_OIL = 0.25                          # bearing oil of a running turbine, MPag: above every limit
_OIL_TEMP = 41.0                     # its temperature after the cooler, degC: between LO (35) and HI (47)
_RELAY = 0.1                         # s, the MFT relay panel
_RUNBACK, _RUNBACK_FROM = "HA111B-11", "HA001T-34"     # the runback for a feed pump, and the load it needs
RUNBACKS = (                         # each the unit control knows (UCS 086-36, 086-42), the load it goes to, MW
    (_RUNBACK, "HA001Q-a3", "on loss of a feed pump"),
    ("HA111B-05", "HA001O-11", "on loss of a mill"),
    ("HA111B-08", "HA001Q-a6", "on loss of a forced or induced draught fan"),
    ("HA111B-14", "HA001Q-a0", "on loss of a primary air fan"),
    ("HA111D-27", "HA001P-a6", "on loss of a circulating water pump"),
    ("HA111D-31", "HA001P-a3", "on a deaerator or heater level HI HI"))
_HEATERS = (*(f"11 TSQ A.db|{sheet}|21" for sheet in (655, 657, 660, 663)),       # LP heater 1 to 4 level HI HI
            *(f"{TSQ}|{sheet}|21" for sheet in (746, 749, 752)))                  # HP heater 6 to 8
_EDGE = 7.0                          # MW, 1 % of full load: that near, the load's own swing decides
_MFT_POINTS = ((UCS, "DI4013"), (TSQ, "DI2527"), ("11 TSQ A.db", "DI4588"))      # the MFT, where it comes in


class ModelError(ValueError):
    """The DCS databases are not those this model was read from."""


# ── the machines ─────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Turbine:
    """Addresses of one T-BFP; those without a file name are of TSQ_B."""
    name: str
    run: str                         # T-BFP RUN: outlet valve open and pump up to speed
    memory: str                      # "accelerated": the flip-flop behind RUN
    opens: str                       # auto open and auto close of the outlet valve
    closes: str
    contacts: tuple                  # outlet valve: (open, closed)
    remote: str                      # valve selected to remote
    begun: str                       # trip initiated
    tripped: str                     # trip, from the emergency oil
    solenoid: str                    # 0: the oil is let go
    latched: str                     # trip memory
    stopping: str                    # service-out: trip follows once the valve is shut
    button: str                      # manual trip push button
    stop: str                        # stop command of the service-out sequence
    oil: tuple                       # emergency oil pressure switches, as analogue points
    speeds: tuple
    flows: tuple                     # pump inlet flow, t/h
    lube: tuple                      # bearing oil pressure, MPag
    bad: tuple                       # "measurement bad" of those above
    service: str                     # service-in complete, in the unit control
    auto: str                        # its speed follows the feedwater master
    overspeed: tuple                 # contacts of the turbine's own overspeed monitors
    warm: tuple                      # oil temperature after the cooler: its limits move with the speed
    gear: str                        # turning gear in service
    booster: str                     # inlet valve of its booster pump open


A = Turbine("T-BFP A", "TM824-03", "TM824-04", "TM824-01", "TM824-02", ("DI1040", "DI1041"), "DI1043",
            "TM500-01", "TM501-01", "TM501-21", "TM501-a6", "TM501-a7", "TM503-01", "TM495-01",
            ("AI2012", "AI2013"), ("TM160-Y1", "TM160-Y2", "TM160-Y3"), ("TM165-Y1", "TM165-Y2"),
            ("TM105-Y3", "TM105-Y4", "TM105-Y5"),
            ("TM160-11", "TM160-21", "TM160-31", "TM165-11", "TM165-21", "TM105-31", "TM105-41", "TM105-51",
             f"{TSQ}|847|21", f"{TSQ}|847|31"),
            f"{UCS}|1174|11", f"{UCS}|1184|26", ("DI1031", "DI1531"),
            (f"{TSQ}|847|Y2", f"{TSQ}|847|Y3"), f"{TSQ}|1038|01", "DI1048")
B = Turbine("T-BFP B", "TM834-03", "TM834-04", "TM834-01", "TM834-02", ("DI3540", "DI3541"), "DI3543",
            "TM650-01", "TM651-01", "TM651-21", "TM651-a6", "TM651-a7", "TM653-01", "TM495-02",
            ("AI4512", "AI4513"), ("TM161-Y1", "TM161-Y2", "TM161-Y3"), ("TM167-Y1", "TM167-Y2"),
            ("TM108-Y3", "TM108-Y4", "TM108-Y5"),
            ("TM161-11", "TM161-21", "TM161-31", "TM167-11", "TM167-21", "TM108-31", "TM108-41", "TM108-51",
             f"{TSQ}|847|51", f"{TSQ}|847|61"),
            f"{UCS}|1192|11", f"{UCS}|1200|26", ("DI3531", "DI4031"),
            (f"{TSQ}|847|Y5", f"{TSQ}|847|Y6"), f"{TSQ}|1068|01", "DI3548")

# The DCS does not compare the speed itself: two monitors in the turbine's panel do and
# send it a contact. At what speed is from the commissioning test (6.4.10 and 6.4.11).
_OVERSPEED = (6300.0, 6420.0)
_TEST = "VP1-C-L2-F-XA-00007, p. 17"

# M-BFP. Its control block (TM925, SWGR-L) is a macro the simulator does not open:
# the rules below do what the TAG macro manual (p. 63) says of it.
_M_RUN, _M_VALVE = "TM944-03", ("DI2500", "DI2501")
_ASKS = "TM990-b7"                    # the turbine controller asks the unit control for a runback
_M_MOTORS = (("DI1020", "DI1021"), ("DI3520", "DI3521"))        # (running, stopped) of each motor
_M_START, _M_STOP, _M_UNLINK = "TM925-a2", "TM925-a3", "TM925-06"
_M_FLOWS, _M_SERVICE = ("TM163-Y1", "TM163-Y2"), f"{UCS}|1204|11"
_M_SPEED = "TM114-Y8"
_M_COUPLING = f"{UCS}|432|33"         # the fluid coupling is not where it is told to be
_M_BOOSTER_VALVE, _M_AUTO = "DI2510", f"{UCS}|1213|18"


@dataclass(frozen=True)
class State:
    """The plant before the first step."""
    a: bool = True
    b: bool = True
    m: bool = False
    load: float = 600.0              # MW
    speed: float = 5200.0            # rpm of a running T-BFP
    travel: float = 90.0             # s, an outlet valve from end to end


def _controller(tag: str) -> str:
    """Whose databases a tag is of: the mills' are shared by two (A and D; B, C and E)."""
    if tag.startswith(("HA", "01")):
        return UCS
    if tag.startswith("BN"):
        return "04 BSM B.db" if tag[2] in "BCE" else "03 BSM_A.db"
    return TSQ


class _Address:
    """Signals by their address, each looked up once."""

    def __init__(self, net):
        self.net, self.known = net, {}

    def __call__(self, address: str) -> int:
        if address not in self.known:
            signal = (self.net.by_ref(address) if "|" in address else
                      self.net.by_tag(_controller(address), address))
            if signal is None:
                raise ModelError(f"The logic folder has no signal {address}: this check was made for "
                                 "the Unit 1 databases of 17/07/2024.")
            self.known[address] = signal
        return self.known[address]


# ── the plant at rest ────────────────────────────────────────────────────────

def _turbine_facts(t: Turbine, runs: bool, speed: float) -> dict:
    opened, closed = t.contacts
    return {t.run: int(runs), t.latched: int(not runs), t.stopping: 0, t.stop: 0, t.button: 0,
            opened: int(runs), closed: int(not runs), t.service: int(runs), t.auto: int(runs),
            t.opens: int(runs), t.closes: int(not runs),
            **({t.tripped: 0} if runs else dict.fromkeys(t.oil, 0.0)),
            **dict.fromkeys(t.speeds, speed if runs else 0.0),
            **dict.fromkeys(t.flows, _FLOW if runs else 0.0),
            **dict.fromkeys((*t.bad, *t.overspeed), 0),
            **({**dict.fromkeys(t.lube, _OIL), **dict.fromkeys(t.warm, _OIL_TEMP), t.gear: 0, t.booster: 1}
               if runs else {})}


def _motor_facts(runs: bool, speed: float) -> dict:
    out = {_M_RUN: int(runs), "TM944-01": int(runs), "TM944-02": int(not runs), "TM920-01": 0,
           _M_START: 0, _M_STOP: 0, _M_UNLINK: 0,
           _M_VALVE[0]: int(runs), _M_VALVE[1]: int(not runs), _M_BOOSTER_VALVE: 1,
           _M_SERVICE: int(runs), _M_AUTO: int(runs), _M_SPEED: speed if runs else 0.0,
           **dict.fromkeys(_M_FLOWS, _FLOW if runs else 0.0),
           "TM330-01": 0, "TM929-03": 0,            # no water leak, coupling bearings cool
           "DI2552": 0, _M_COUPLING: 0}             # lube oil not LO LO, coupling follows its demand
    for running, stopped in _M_MOTORS:
        out.update({running: int(runs), stopped: int(not runs)})
    return out if runs else {**out, "TM919-01": 1, "TM919-04": 0, "TM321-ZA": 0}


def _unit_facts(state: State) -> dict:
    """The unit in coordinated control with no runback and no MFT standing."""
    quiet = ("HA111B-11", "HA111B-08", "HA111B-14", "HA111B-05", "HA111C-21", "HA111D-27",
             "HA111D-31", "HA106A-20", "HA121A-04", _MFT, f"{BPS}|300|05",
             f"{UCS}|1129|03", f"{UCS}|1130|15",       # a fan runback asked for
             f"{UCS}|1189|16",                         # the start-up feed valve in control
             *_HEATERS)
    return {**dict.fromkeys(quiet, 0), "HA132-18": 1, f"{UCS}|0|DI4029": 1,
            **{f"{db}|0|{point}": 0 for db, point in _MFT_POINTS},
            f"{BPS}|266|Y2": 1,      # a mill's cut-off damper is open: fire in the furnace
            **dict.fromkeys(_LOADS, state.load), **dict.fromkeys(_LEVELS, _NORMAL_LEVEL)}


def facts(state: State) -> dict:
    return {**_turbine_facts(A, state.a, state.speed), **_turbine_facts(B, state.b, state.speed),
            **_motor_facts(state.m, state.speed), **_unit_facts(state)}


def _held(state: State) -> tuple:
    """What the plant and its operator decide, whatever the logic would make of it.

    A M-BFP started in the check stays out of service in the unit control, where its operator puts it
    in: the runback counts the pumps in service (UCS sheet 433). In service or not, 185 proposals drawn
    at random after a start of the M-BFP came to the same trips and runbacks.
    """
    return (*_LOADS, *_LEVELS, *A.speeds, *B.speeds, *A.flows, *B.flows, *A.lube, *B.lube,
            _M_SPEED, _M_COUPLING, *_M_FLOWS, *(() if state.m else (_M_SERVICE,)))


# ── what the devices do ──────────────────────────────────────────────────────

def _valve(at, contacts: tuple, state: State) -> logic_sim.Valve:
    return logic_sim.Valve(at(contacts[0]), at(contacts[1]), state.travel)


def _valve_rules(at, name: str, opens: str, closes: str, contacts: tuple, state: State) -> tuple:
    valve, text = _valve(at, contacts, state), f"{name} outlet valve travels"
    return (logic_sim.Rule(at(closes), 1, moves=((valve, 0),), text=text, sure=False),
            logic_sim.Rule(at(opens), 1, moves=((valve, 1),), text=text, sure=False))


def _motor_rules(at) -> tuple:
    start, stop, unlink = at(_M_START), at(_M_STOP), at(_M_UNLINK)
    rules = [logic_sim.Rule(at("TM920-01"), 1, ((0.0, start, 0), (0.0, stop, 1)), text="M-BFP stop command"),
             logic_sim.Rule(at("TM921-02"), 1, ((0.0, unlink, 1),), text="M-BFP stop command"),
             # A normal stop shuts the outlet valve first: stopping is inhibited while it is open.
             logic_sim.Rule(at("TM919-03"), 0, ((0.0, start, 0), (0.0, stop, 1)), ((unlink, 1),),
                            "M-BFP stop command"),
             logic_sim.Rule(at("TM320-02"), 1, ((0.0, stop, 0), (0.0, unlink, 0))),
             logic_sim.Rule(at("TM320-01"), 1, ((0.0, start, 0),)),
             logic_sim.Rule(at("TM921-01"), 1, ((0.0, stop, 0), (0.0, start, 1)),
                            ((at("TM921-03"), 0), (at("TM921-04"), 0)), "M-BFP start command")]
    orders = (("DO2034", "DO2035"), ("DO4502", "DO4503"))
    for (run, stopped), (start_out, stop_out) in zip(_M_MOTORS, orders):
        rules += [logic_sim.Rule(at(stop_out), 1, ((0.2, at(run), 0), (0.2, at(stopped), 1))),
                  logic_sim.Rule(at(start_out), 1, ((0.2, at(stopped), 0), (0.2, at(run), 1)))]
    return tuple(rules)


def _mft_rule(at) -> logic_sim.Rule:
    """The MFT reaches the other controllers over a relay panel the databases do not hold."""
    return logic_sim.Rule(at(_MFT), 1, tuple((_RELAY, at(f"{db}|0|{point}"), 1) for db, point in _MFT_POINTS),
                          text="MFT relay panel", sure=False)


def _rules(at, state: State) -> tuple:
    out = [_mft_rule(at), *_motor_rules(at),
           *_valve_rules(at, "M-BFP", "TM944-01", "TM944-02", _M_VALVE, state)]
    for t in (A, B):
        out.append(logic_sim.Rule(at(t.solenoid), 0, tuple((0.2, at(p), 0.0) for p in t.oil),
                                  text=f"{t.name} emergency oil drains"))
        out += _valve_rules(at, t.name, t.opens, t.closes, t.contacts, state)
    return tuple(out)


# ── what is told ─────────────────────────────────────────────────────────────

def _valve_watches(at, name: str, opens: str, closes: str, contacts: tuple) -> tuple:
    return (Watch(at(opens), f"{name} outlet valve: auto open command", kind=pr.COMMAND),
            Watch(at(closes), f"{name} outlet valve: auto close command", kind=pr.COMMAND),
            Watch(at(contacts[0]), f"{name} outlet valve fully open", f"{name} outlet valve leaves the open position"),
            Watch(at(contacts[1]), f"{name} outlet valve fully closed", f"{name} outlet valve leaves the closed position"))


def _causes(net, signal: int, given: tuple) -> tuple:
    """What can raise the trip `signal`, told only while the pump has not stopped."""
    return tuple(Watch(s, f"Trip cause: {text}", kind=pr.CAUSE, given=given)
                 for s, text in pr.feeders(net, signal))


def _turbine_watches(at, t: Turbine) -> tuple:
    going = ((at(t.latched), 0),)
    return (*_causes(at.net, at(t.begun), going),
            Watch(at(t.begun), f"{t.name}: turbine trip initiated", given=going),
            Watch(at(t.tripped), f"{t.name} turbine trips", kind=pr.TRIP),
            Watch(at(t.stopping), f"{t.name}: stop accepted, trips once its outlet valve is shut"),
            Watch(at(t.run), f"{t.name} counts as running", f"{t.name} no longer counts as running (T-BFP RUN = 0)"),
            *_valve_watches(at, t.name, t.opens, t.closes, t.contacts))


def _motor_watches(at) -> tuple:
    going = ((at("TM320-02"), 0),)
    return (*_causes(at.net, at("TM920-01"), going),
            Watch(at("TM920-01"), "M-BFP forced stop", kind=pr.TRIP, given=going),
            Watch(at("TM320-01"), "M-BFP motors running"),
            Watch(at("TM320-02"), "M-BFP motors stopped"),
            Watch(at(_M_RUN), "M-BFP counts as running", "M-BFP no longer counts as running (M-BFP RUN = 0)"),
            *_valve_watches(at, "M-BFP", "TM944-01", "TM944-02", _M_VALVE))


def _unit_watches(at) -> tuple:
    return (Watch(at(f"{TSQ}|1126|DO2029"), "BFP runback request to the unit control (10 s pulse)", kind=pr.COMMAND),
            *(Watch(at(stands), f"UNIT RUNBACK {why}, load target {{}}", "Runback reset", kind=pr.RUNBACK,
                    figure=at(load), unit="MW") for stands, load, why in RUNBACKS),
            Watch(at(f"{BPS}|300|05"), "LOSS OF ALL BFP", kind=pr.CAUSE),
            Watch(at(_MFT), "MFT: the boiler trips", "MFT reset", kind=pr.TRIP))


def watches(at) -> tuple:
    return (*_turbine_watches(at, A), *_turbine_watches(at, B), *_motor_watches(at), *_unit_watches(at))


# ── the steps to choose from ─────────────────────────────────────────────────

@dataclass(frozen=True)
class Action:
    key: str
    group: str                       # T-BFP A, T-BFP B, M-BFP, Unit
    text: str
    unit: str = ""                   # of its value; "" when it takes none
    default: float = 0.0
    lasting: bool = False            # it can be given a duration
    needs: str = ""                  # "a", "!m": the state it makes sense in
    signal: bool = False             # it takes the address of a signal


def _turbine_actions(key: str, name: str) -> tuple:
    return (Action(f"{key}.close", name, "Close the outlet valve", lasting=True, needs=key),
            Action(f"{key}.stop", name, "Normal stop", needs=key),
            Action(f"{key}.trip", name, "Trip the turbine", needs=key),
            Action(f"{key}.flow", name, "Pump inlet flow goes to", "t/h", 200.0, True, key),
            Action(f"{key}.speed", name, "Speed reaches", "rpm", 6350.0, True, key),
            Action(f"{key}.lube", name, "Bearing oil pressure goes to", "MPag", 0.07, True, key))


ACTIONS = (
    *_turbine_actions("a", A.name), *_turbine_actions("b", B.name),
    Action("m.start", "M-BFP", "Start", needs="!m"),
    Action("m.stop", "M-BFP", "Normal stop", needs="m"),
    Action("m.motor", "M-BFP", "One of the two motors stops", needs="m"),
    Action("m.close", "M-BFP", "Close the outlet valve", lasting=True, needs="m"),
    Action("m.open", "M-BFP", "Open the outlet valve", needs="!m"),
    Action("m.booster", "M-BFP", "Booster pump inlet valve leaves open", lasting=True),
    Action("m.flow", "M-BFP", "Pump inlet flow goes to", "t/h", 200.0, True, "m"),
    Action("u.level1", "Unit", "One deaerator level transmitter reads", "mm", -2050.0, True),
    Action("u.level", "Unit", "Deaerator level goes to", "mm", -2050.0, True),
    Action("u.load", "Unit", "Unit load is", "MW", 350.0),
    Action("u.mft", "Unit", "MFT"),
    Action("u.hold1", "Unit", "Hold a DCS signal at 1", lasting=True, signal=True),
    Action("u.hold0", "Unit", "Hold a DCS signal at 0", lasting=True, signal=True),
)
BY_KEY = {action.key: action for action in ACTIONS}


def fits(action: Action, state: State) -> bool:
    """Whether the step makes sense in that state: a stopped pump cannot be tripped."""
    return not action.needs or getattr(state, action.needs[-1]) != action.needs.startswith("!")


def _reads(signals, value, at, lasts: float) -> tuple:
    """The measurements at `value`; after `lasts` seconds they are what they were."""
    return tuple(Set(at(s), value, lasts=lasts) for s in signals)


def _close_valve(at, name: str, contacts: tuple, opens: str, state: State, lasts: float) -> dict:
    return dict(moves=(pr.Move(_valve(at, contacts, state), 0, lasts),), notes=(
        Need(at(opens), 1, f"{name}: the auto open command of its outlet valve stands. In AUTO the DCS "
             "drives the valve open again; it stays shut only in MANUAL or LOCAL."),))


def _turbine_step(at, t: Turbine, what: str, value: float, state: State, lasts: float) -> dict:
    if what == "close":
        return _close_valve(at, t.name, t.contacts, t.opens, state, lasts)
    if what == "stop":
        return dict(sets=(Set(at(t.stop), 1, lasts=3.0),), meant=(at(t.tripped),))
    if what == "trip":
        return dict(sets=(Set(at(t.button), 1, lasts=2.0),), meant=(at(t.tripped),))
    sets = _reads({"flow": t.flows, "speed": t.speeds, "lube": t.lube}[what], float(value), at, lasts)
    if what == "speed":
        for contact, limit in zip(t.overspeed, _OVERSPEED):
            sets += _reads((contact,), int(value > limit), at, lasts)
    return dict(sets=sets)


def _motor_step(at, what: str, value: float, state: State, lasts: float) -> dict:
    if what == "start":
        return dict(sets=(Set(at(_M_START), 1, given=((at("TM921-04"), 0),), hold=False),),
                    needs=(Need(at("TM921-03"), 0, "M-BFP start inhibited: " + _START_INHIBIT),
                           Need(at("TM921-04"), 0, "M-BFP start permits (oil, coupling, auxiliaries) not met")))
    if what == "stop":
        return dict(sets=(Set(at(_M_UNLINK), 1, hold=False),))
    if what == "motor":
        run, stopped = (at(p) for p in _M_MOTORS[0])
        return dict(sets=(Set(run, 0, hold=False), Set(stopped, 1, hold=False)))
    if what == "close":
        return _close_valve(at, "M-BFP", _M_VALVE, "TM944-01", state, lasts)
    if what == "open":
        return dict(moves=(pr.Move(_valve(at, _M_VALVE, state), 1),))
    if what == "booster":
        return dict(sets=_reads((_M_BOOSTER_VALVE,), 0, at, lasts))
    return dict(sets=_reads(_M_FLOWS, float(value), at, lasts))


_START_INHIBIT = ("outlet valve not fully closed, booster inlet valve not open, a stop command standing, "
                  "or another start condition missing")


def _unit_step(at, what: str, value: float, lasts: float, ref: str) -> dict:
    if what in ("level", "level1"):
        return dict(sets=_reads(_LEVELS[:1] if what == "level1" else _LEVELS, float(value), at, lasts))
    if what == "load":
        return dict(sets=_reads(_LOADS, float(value), at, 0.0))
    if what == "mft":
        return dict(sets=(Set(at(_MFT), 1),), meant=(at(_MFT),))
    signal = at(ref)
    return dict(sets=(Set(signal, 1 if what == "hold1" else 0, lasts=lasts, forced=True),), against=(signal,))


def step(net, state: State, key: str, when: float, value: float = 0.0, lasts: float = 0.0,
         ref: str = "") -> Step:
    """One step of a proposal: `key` of an Action, at `when` seconds."""
    action, at = BY_KEY[key], _Address(net)
    where, what = key.split(".")
    if where in "ab":
        parts = _turbine_step(at, A if where == "a" else B, what, value, state, lasts)
    elif where == "m":
        parts = _motor_step(at, what, value, state, lasts)
    else:
        parts = _unit_step(at, what, value, lasts, ref)
    said = action.text if where == "u" else f"{action.group}: {action.text[0].lower()}{action.text[1:]}"
    said += f" {value:g} {action.unit}" if action.unit else f": {pr.label(net, at(ref))}" if action.signal else ""
    said += f", for {lasts:g} s" if lasts else ""
    return Step(at=when, text=said, **parts)


def running(net, values) -> dict:
    """{"a", "b", "m": whether the DCS counts the pump as running} by the signals' values."""
    at = _Address(net)
    return {key: values[at(run)] == 1 for key, run in (("a", A.run), ("b", B.run), ("m", _M_RUN))}


# ── the model ────────────────────────────────────────────────────────────────

def _assumed(state: State) -> tuple:
    return ("The unit is in coordinated control, nothing tripped, no runback standing, mills firing",
            "Measurements not named in a step are healthy and away from their limits",
            "The other start conditions of the M-BFP (auxiliary oil pump, lube oil, coupling position and "
            "temperatures, barrel temperature) are met",
            *(() if state.m else ("A M-BFP started here is not yet put in service in the unit control",)),
            f"The turbines' overspeed monitors, outside the DCS, close their contacts at {_OVERSPEED[0]:g} "
            f"and {_OVERSPEED[1]:g} rpm ({_TEST})",
            f"An outlet valve takes {state.travel:g} s from end to end: no document gives the time",
            "The MFT reaches the turbine controllers 0.1 s later over the relay panel, which the DCS "
            "databases do not hold")


_LIMITS = ("Flow, pressure and speed do not follow what happens: give them as steps",
           "Mills, drum level and turbine after a runback are not followed",
           "Protections outside the DCS (electrical relays, the turbine's own mechanical trips) are not in it")


def remarks(at, state: State):
    """What the loss of a pump means here, where the absence of a runback needs telling,
    or that the load was only just high enough for one."""
    def said(run) -> list:
        came = {c.signal for c in run.changes if c.new == 1}
        ran = [(name, at(ref)) for name, ref, on in ((A.name, A.run, state.a), (B.name, B.run, state.b),
                                                     ("M-BFP", _M_RUN, state.m)) if on or at(ref) in came]
        lost = [name for name, signal in ran if run.values[signal] == 0]
        acted = {at(_RUNBACK), at(_MFT)}           # the runback for a feed pump, not for a mill
        if not lost or any(c.signal in acted and c.new != 0 for c in run.changes):     # None: not known
            return _on_the_edge(run, at)
        left = [name for name, _s in ran if name not in lost]
        return [pr.Finding(pr.NOTE, f"{', '.join(lost)} lost and no unit runback: {_why_none(run, at, came, ran, left)}")]
    return said


def _least_load(run, at) -> float:
    """The load from which the unit control takes the runback for a feed pump, MW."""
    return float(run.net.blocks[run.net.maker[at(_RUNBACK_FROM)]].par["2"])


def _on_the_edge(run, at) -> list:
    came = next((i for i, c in enumerate(run.changes) if c.signal == at(_RUNBACK) and c.new == 1), None)
    if came is None:
        return []
    mwd, least = at(_LOADS[0]), _least_load(run, at)
    load = next((c.new for c in reversed(run.changes[:came]) if c.signal == mwd), run.start.values[mwd])
    if load is None or not least <= load < least + _EDGE:
        return []
    return [pr.Finding(pr.NOTE, f"At {load:.0f} MW the load is on the edge of the runback for a feed pump: the unit "
                       f"control takes it from {least:g} MW up, and just below that there is none",
                       run.changes[came].at, at(_RUNBACK_FROM))]


def _why_none(run, at, came: set, ran: list, left: list) -> str:
    if len(left) > 1:
        return "two feed pumps still run"
    if len(ran) < 2:
        return "the logic makes one only when two feed pumps ran and one of them is lost"
    off = [switch for switch, net, other in (("DSW-2", "TM990-a3", A.name), ("DSW-3", "TM990-a7", B.name))
           if run.values[at(net)] == 0 and other in (name for name, _s in ran)]
    if at(_ASKS) not in came and "M-BFP" in (name for name, _s in ran) and off:
        return ("for a T-BFP running with M-BFP it is switched off in the design "
                f"({', '.join(off)} = 0 on TSQ_B sheet TM990)")
    if run.values[at(_RUNBACK_FROM)] == 0:
        return (f"at {run.values[at(_LOADS[0])]:.0f} MW the unit control does not take it "
                f"(from {_least_load(run, at):g} MW up only)")
    return "the unit control did not take it"


def model(net, state: State, place=None) -> pr.Model:
    """The feed pumps in `state`, ready for proposal.check."""
    if not (state.a or state.b or state.m):
        raise ModelError("At least one feed pump must be running.")
    at = _Address(net)
    start = logic_sim.rest(net, {at(k): v for k, v in facts(state).items()}, [at(k) for k in _held(state)])
    if at(_NO_TURBINE) in {signal for signal, _kept, _got in start.clashes}:
        raise ModelError(f"The M-BFP cannot run alone at {state.load:g} MW: the logic holds an MFT "
                         f"({net.name(at(_NO_TURBINE))}, {net.sheet_label(at(_NO_TURBINE))}).")
    return pr.Model(net, place or logic_sim.order(net), start, _rules(at, state), watches(at),
                    _assumed(state), _LIMITS, remarks(at, state))
