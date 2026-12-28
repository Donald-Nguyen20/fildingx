"""core/mills.py — the five mills, their executive system and the unit load, as
core/proposal.py needs them, beside the feedwater pumps of core/feed_pumps.py.

The load the operator asks for climbs at the rate the unit control allows; on its way
the pulveriser executive system (PES) starts and stops mills, and with the Hold button
(10CJA10EE071) on, the load waits for each. A mill then goes through its own sequence,
step by step, each waiting for what the plant answers.

The logic is read from the DCS databases, this module holds what they do not: the
state the plant starts from and what each device does when commanded. The five mills
have the same sheets, so an address is written once, "BN?640-04", with the mill's
letter for the "?". Every address was read on its sheet (Unit 1, databases of
17/07/2024).

Load is gross, as the unit control counts it: 716 MW gross is 660 MW net.

What nobody documents is assumed and listed as such: how long a device takes, and that
feedwater, fuel, air and turbine follow the load. Qt-free.
"""
from __future__ import annotations

from dataclasses import dataclass, replace

from core import feed_pumps, logic_blocks, logic_sim, proposal as pr
from core.feed_pumps import Action, ModelError
from core.proposal import Need, Set, Step, Watch

LETTERS = "ABCDE"
ORDER = "DEABC"                       # who runs, the last to be stopped by the PES first
_MWD0, _MWD, _TARGET = "HA001G-14", "HA001G-11", "HA001C-a0"
_DEMAND = "HA001S-12"                 # the load asked of boiler and turbine, a runback's own while one stands
_BLOCKS = ("HA121B-20", "HA121B-24", "HA158B-26", "HA158B-22", "HA179-11", "HA179-13", "HA202-29",
           "HA164A-03", "HA143A-09", "HA143A-08", "HA166A-06", "HA167A-02", "HA187C-29")
_FEEDWATER = ("HA158B-26", "HA158B-22")          # the load blocked by the feedwater, up and down
_COAL, _COAL_PROGRAM = "BN301-05", "HA009A-12"   # total coal asked for, and its curve against load
_RUNBACK_LOAD = "HA001Q-11"            # RNBK MWD, the lowest load a runback standing asks for
_TAKES_TARGET = "HA101A-52"           # 0 while the load set point tracks, as in a runback: no target is taken then
_LIMITS_SET = {"HA001M-51": 752.0, "HA001L-51": 0.0}       # the operator's highest and lowest load
_CARRIES = "HA001I-a8"                # UPR LD LM OF RUNNING PULV No: the load so many mills are good for
_OVERLOADED = 300.0                   # s above that before it is told: a runback passes through it
_RUNBACKS = ("HA111B-05", "HA111B-11")           # on loss of a mill, of a feed pump
_SHORT = 8.0                          # MW short of the target at the end before that is told
_FOLLOW = ("HAI02B-11", "HA003O-11", "HA003Q-11", "HA002K-11")   # generator output, boiler demand
_SETTLED = "HA003H-31"                # main steam pressure within 0.1 MPa of a runback's target
_STEP = 1.0                           # MW between two moments of a changing load
_BEFORE, _AGO = "HA001O-a0", 20.0     # the load a mill runback starts from: 100 cycles old, 10 to 50 s

# A mill's measurements: in service, stopped.
_TEMPS, _INLET, _AIR, _FEED = ("BN?301-07", "BN?230-Y2"), "BN?301-06", "BN?301-08", "BN?301-03"
_SET_POINT = 80.0                     # outlet temperature, degC
_NUMBERS = {**dict.fromkeys(_TEMPS, (80.0, 40.0)), _INLET: (230.0, 40.0), _AIR: (110.0, 0.0), _FEED: (45.0, 0.0),
            "BN?301-05": (_SET_POINT, _SET_POINT)}
_STOP_FEED, _COOL = 26.0, (70.0, 120.0)          # what a stop brings feeder and temperatures to
_START_FEED = 30.0                    # t/h of a mill being started
_OPEN = 80.0                          # % of an air register in service

# Contacts and states: in service, stopped.
_MOTOR, _FEEDER = ("BN?839-Z1", "BN?839-Z2"), ("BN?206-Y1", "BN?206-Y2")
_EMPTY_BELT, _GATE = "BN?207-Y3", ("BN?847-Z1", "BN?847-Z2")
_SEAL, _INLET_DAMPER = ("BN?801-Z1", "BN?801-Z2"), ("BN?817-Z1", "BN?817-Z2")
_CUT = {"1. 2": (("BN?200-Y1", "BN?200-Y2"), ("BN?200-Y3", "BN?200-Y4")),       # by burners
        "3": (("BN?200-Y5", "BN?200-Y6"),),
        "4. 5": (("BN?201-Y3", "BN?201-Y4"), ("BN?201-Y5", "BN?201-Y6"))}
_OIL_VALVES = tuple((f"BN?883{n}-Z1", f"BN?883{n}-Z2") for n in "AGM")          # the igniters'
_VENT = ("BN?831-Z1", "BN?831-Z2")                # the inlet damper's blow-off valve: open while that is shut
_REGISTERS = {f"BN?859{n}": place for n, place in
              zip("ADGMP", ("BN?110-Y1", "BN?110-Y2", "BN?110-Y3", "BN?111-Y2", "BN?111-Y3"))}   # burners' air
_FLAMES = tuple(f"BN?{sheet}-Y{n}" for sheet in (210, 211, 212, 214, 215) for n in (1, 3))
_EYES = tuple(f"BN?{sheet}-Y{n}" for sheet in (210, 211, 212, 214, 215) for n in (2, 4))
_SEAL_PRESSURE, _LIT = "BN?699-03", "BN?682-21"
_HOT_SHUT, _HOT_FORCED, _AIR_SHUT = "BN?312-13", "BN?312-15", "BN?312-18"
_OIL = ("BN?843-Z1", "BN?843-Z2")
_IN_SERVICE, _TRIP, _STOPPED = "BN?640-04", "BN?950-07", "BN?645-18"
_START, _STOP, _STARTING, _STOPPING = "BN?635-02", "BN?641-02", "BN?635-03", "BN?641-03"
_PAIRS = (_MOTOR, _FEEDER, _GATE, _SEAL, _INLET_DAMPER, *(pair for pairs in _CUT.values() for pair in pairs))
_CONTACTS = {
    **{on: (1, 0) for on, _off in _PAIRS}, **{off: (0, 1) for _on, off in _PAIRS},
    **{opened: (0, 0) for opened, _shut in _OIL_VALVES}, **{shut: (1, 1) for _opened, shut in _OIL_VALVES},
    _VENT[0]: (0, 1), _VENT[1]: (1, 0), **dict.fromkeys(_FLAMES, (1, 0)),
    **{f"{r}-Z1": (1, 0) for r in _REGISTERS}, **{f"{r}-Z2": (0, 1) for r in _REGISTERS},
    **{p: (_OPEN, 0.0) for p in _REGISTERS.values()},
    "BN?206-Y6": (0, 1), _EMPTY_BELT: (0, 1), _SEAL_PRESSURE: (1, 0), _LIT: (0, 0),
    _HOT_SHUT: (0, 1), _HOT_FORCED: (0, 1), _AIR_SHUT: (0, 1), _OIL[0]: (1, 1), _OIL[1]: (0, 0),
    "BN?845-Z1": (0, 0), "BN?845-Z2": (1, 1), "BN?842-18": (1, 1),      # oil pump 1 selected
    "BN?643-21": (1, 1)}                                                # its pressure drop is steady
_POINTS = {*_CONTACTS, *_NUMBERS}
_READY = ("BN?633-14", "BN?633-16")          # the igniters' conditions for a mill's start and stop: how they
                                             # light is not followed, so these stand (see _assumed)
# In automatic, whatever happens: nobody touches a device while the proposal runs.
_AUTOS = ("BN?839-05", "BN?847-05", "BN?851-05", "BN?801-11", "BN?817-11", "BN?831-11", "BN?805A-11", "BN?805G-01",
          "BN?805M-11", *(f"{r}-04" for r in _REGISTERS), "HA015?D-31", "HA034?I-31",
          *(f"BN?753{n}-{k}" for n in "AGM" for k in ("02", "06")))              # igniters enabled, in automatic
# The masters of boiler, turbine and mills and the calorie correction in automatic, no frequency correction.
_MASTERS = {"HA003O-31": 1, "HA002J-31": 1, "HA173B-18": 1, "HA012L-31": 1, "HA012D-31": 1, "HA012D-11": 1.0,
            "HA105A-03": 0, "HA001K-11": 0.0, "HA001I-11": 0.0,
            # The turbine controller is and stays in the mode that takes the unit control's demand.
            "21 EHC MC.db|563|01": 1, "21 EHC MC.db|139|06": 1, "21 EHC MC.db|139|02": 0, "21 EHC MC.db|139|03": 0}
_STATIONS = ("820D", "820E", "8207", "8226")       # control stations, and the steps of the plant's own sequence (PAS)
_CAUSES = {"01": "outlet temperature at 110 °C or more for 5 s", "02": "lube oil pressure low for 3 s",
           "03": "all burner dampers shut", "04": "coal feeder stopped for 3 s", "05": "coal gate shut for 60 s",
           "12": "primary air flow low", "14": "inlet damper shut", "16": "both primary air fans stopped",
           "17": "MFT", "18": "flame lost on three or more of its burners", "19": "emergency stop button",
           "20": "runback: the DCS trips mills down to what the load needs"}          # BN?950-nn, beside the motor
_STATES = {
    **dict.fromkeys((*_EYES, *_AUTOS, *_READY), (1, 1)),
    **{f"BN?793{r[-1]}-04": (0, 0) for r in _REGISTERS},
    _IN_SERVICE: (1, 0), "BN?640-12": (1, 0), _STOPPED: (0, 1), **dict.fromkeys(
        (_START, _STOP, _STARTING, _STOPPING, _TRIP, "BN?689-04", "BN?630-12", "BN?630-16", "BN?839-Z6",
         "BN?839-ZA", "BN?839-Z7", "BN?700X-09", "BN?709-07", "BN?712-05", "BN?696-07", "BN?695-01",
         "BN?700-09", "BN?639-22"), (0, 0)), "BN?693X-15": (0, 1), **dict.fromkeys(
        ("BN?206-Y4", "BN?630-02", "BN?630-08", "BN?633-04", "BN?631-08", "BN?631-10", "BN?634-15",
         "BN?634-22", "BN?681-03", "BN?841-02", "BN?696-15", "BN?312-17"), (1, 1))}

# Seconds a device takes. No document gives them; the DCS calls each a fault only later.
_TAKES = {"motor": 2.0, "feeder": 1.0, "gate": 40.0, "damper": 8.0, "seal": 15.0, "inlet": 30.0,
          "igniters": 10.0, "air": 60.0, "warm": 300.0, "coal": 30.0, "reduce": 120.0, "cool": 300.0, "belt": 60.0,
          "vent": 5.0, "register": 20.0}


@dataclass(frozen=True)
class State(feed_pumps.State):
    """The plant before the first step: the pumps, the mills in service, the load."""
    mills: str = ""                  # "ABDE"; "" for as many as the load takes
    hold: bool = True                # the Hold button, 10CJA10EE071
    pes: bool = True                 # the pulveriser executive system in progress


def usual(load: float) -> str:
    """The mills that run at a load, as the PES leaves them with Hold on."""
    return "".join(sorted(ORDER[:4 if load >= 465 else 3 if load > 250 else 2]))


# ── the plant at rest ────────────────────────────────────────────────────────

def _of(address: str, mill: str) -> str:
    return address.replace("?", mill)


def _point(net, signal: int) -> int:
    """The contact or measurement a name on a sheet stands for: other sheets, and other
    controllers, read the plant's point itself and not that name."""
    here, seen = signal, set()
    while here in net.maker and here not in seen:
        seen.add(here)
        block = net.blocks[net.maker[here]]
        what = logic_blocks.kind(block)
        if what in ("plant", "terminal"):
            return here
        if what not in ("pass", "point") or not block.ins or block.ins[0][2]:
            return signal
        here = block.ins[0][1]
    return signal


class _Plant(feed_pumps._Address):
    """Addresses of one mill, a contact's or a measurement's being the plant's point."""
    def __init__(self, net, mill: str = ""):
        super().__init__(net)
        self.mill = mill

    def __call__(self, address: str) -> int:
        signal = super().__call__(_of(address, self.mill))
        return _point(self.net, signal) if address in _POINTS else signal


def _mill_facts(net, mill: str, runs: bool) -> dict:
    at, side = _Plant(net, mill), 0 if runs else 1
    return {at(k): v[side] for k, v in {**_STATES, **_CONTACTS, **_NUMBERS}.items()}


def _unit_facts(state: State) -> dict:
    """Coordinated control on automatic, nothing that blocks the load."""
    off = ("HAI01C-Y3", "HAI01F-Y1",                                       # no runback on a heater's level
           "HA107A-09", "HA102A-17", "HA106B-18", "HA110B-26", "HA101B-04", "HA103-11", "HA133B-22",
           "03 BSM_A.db|0|DI4020", f"{feed_pumps.UCS}|0|DI4014",      # no house load operation
           "0102231-01", "0102230-01",                                     # the BPS sends live signals
           "17 SOE.db|408|A",                                              # PES set from the PAS
           *_BLOCKS, *(f"BN{sheet}{mill}-04" for sheet in (552, 557) for mill in LETTERS))
    on = (*(f"03 BSM_A.db|0|DZ002{n}" for n in (0, 1, 3)),                   # the controllers are well
          *(f"04 BSM B.db|0|DZ002{n}" for n in (1, 2, 3)),
          "HAI01E-Y4", "HAI01E-Y5", "HA102A-03", "HA122-18", "BN504-03", _SETTLED,
          "BN629-13")                                                     # flame detectors' panel well
    return {**dict.fromkeys(off, 0), **dict.fromkeys(on, 1), **dict.fromkeys(_FOLLOW, state.load),
            _MWD0: state.load, _MWD: state.load, _TARGET: state.load, _DEMAND: state.load,
            **_MASTERS,
            **_LIMITS_SET, "BN301-06": 0.0,                                # no oil burnt
            "BN546-02": int(state.pes), "HA104C-24": int(state.hold)}


def facts(net, state: State) -> dict:
    """What is known of the plant before the first step: {signal: value}."""
    at = _Plant(net)
    out = {at(k): v for k, v in {**feed_pumps.facts(state), **_unit_facts(state)}.items()}
    for mill in LETTERS:
        out.update(_mill_facts(net, mill, mill in state.mills))
    out[at(_COAL)] = _coal(net, state.load)
    return out


def _coal(net, load: float) -> float:
    """The coal the design asks for at a load, t/h."""
    block = net.blocks[net.maker[feed_pumps._Address(net)(_COAL_PROGRAM)]]
    return next(iter(logic_blocks.output(block, {block.ins[0][0]: load}, lambda _s: None).values()))


def _held(net, state: State) -> set:
    """What the plant and its operator decide, whatever the logic would make of it."""
    at = _Plant(net)
    mine = {_MWD, "HA001N-11", "HA001S-14"}           # the logic makes these from the target
    unit = {*feed_pumps._held(state)} - mine | {_MWD0, _TARGET, _DEMAND, _COAL, "BN301-06", _SETTLED,
                                                *_FOLLOW, *_MASTERS, *_LIMITS_SET, *_BLOCKS}
    return ({at(address) for address in unit}
            | {_Plant(net, mill)(address) for mill in LETTERS for address in (*_POINTS, *_AUTOS, *_READY)})


# ── what the devices do ──────────────────────────────────────────────────────

def _pair(at, contacts: tuple, on: int, wait: float) -> tuple:
    """Both contacts of a device that starts (1) or stops (0) `wait` seconds later."""
    return (wait, at(contacts[0]), on), (wait, at(contacts[1]), 1 - on)


def _valve(at, contacts: tuple, travel: str) -> logic_sim.Valve:
    return logic_sim.Valve(at(contacts[0]), at(contacts[1]), _TAKES[travel])


def _valve_rules(at, contacts: tuple, travel: str, opens: tuple, closes: tuple, text: str) -> list:
    valve = _valve(at, contacts, travel)
    return [logic_sim.Rule(at(command), 1, moves=((valve, to),), text=text, sure=False)
            for to, commands in ((1, opens), (0, closes)) for command in commands]


def _register(at, names: str, on: int) -> tuple:
    """The air registers of some of a mill's burners, opened (1) or closed (0)."""
    leaves, arrives = 3.0, _TAKES["register"]          # it leaves one end well before it is at the other
    return tuple(part for name, place in _REGISTERS.items() if name[-1] in names
                 for part in ((leaves, at(f"{name}-Z{2 if on else 1}"), 0), (leaves, at(place), _OPEN / 2),
                              (arrives, at(f"{name}-Z{1 if on else 2}"), 1), (arrives, at(place), _OPEN * on)))


def _mill_rules(at, mill: str) -> list:
    """What the devices of one mill do about the commands of its sequence."""
    def rule(signal: str, value: int, sets: tuple, text: str, given: tuple = ()) -> logic_sim.Rule:
        return logic_sim.Rule(at(signal), value, sets, given=given, text=f"Mill {mill} {text}", sure=False)

    def valve(contacts: tuple, travel: str, opens: tuple, closes: tuple, text: str) -> list:
        return _valve_rules(at, contacts, travel, opens, closes, f"Mill {mill} {text}")

    def dampers(burners: str, opens: str, closes: str) -> list:
        return [r for pair in _CUT[burners]
                for r in valve(pair, "damper", (opens,), (closes, "BN?684-20"), "burner dampers travel")]

    t, feeder_off = _TAKES, ((at(_FEED), 0.0), (at("BN?206-Y6"), 1))
    feeder_stops = (*_pair(at, _FEEDER, 0, t["feeder"]), *((t["feeder"], s, v) for s, v in feeder_off))
    motor_stops = _pair(at, _MOTOR, 0, 1.0)
    return [
        rule("BN?683-03", 1, ((t["igniters"], at(_LIT), 1),), "igniters light"),
        rule("BN?683-07", 1, ((t["igniters"], at(_LIT), 0),), "igniters go out"),
        rule("BN?842-01", 1, _pair(at, _OIL, 1, t["motor"]), "oil pump starts"),
        rule("BN?842-21", 1, _pair(at, _OIL, 0, t["motor"]), "oil pump stops"),
        *valve(_GATE, "gate", ("BN?687-01",), ("BN?687-04",), "coal gate travels"),
        *dampers("1. 2", "BN?684-01", "BN?684-12"), *dampers("3", "BN?684-03", "BN?684-11"),
        *dampers("4. 5", "BN?684-05", "BN?684-10"),
        *valve(_SEAL, "seal", ("BN?685-03",), ("BN?685-09",), "seal air valve travels"),
        *valve(_INLET_DAMPER, "inlet", ("BN?684-14",), ("BN?817-a1", "BN?817-a5"), "inlet damper travels"),
        *valve(_VENT, "vent", ("BN?667-05",), ("BN?667-11",), "inlet blow-off valve travels"),
        *(rule(command, 1, _register(at, names, 1), "air registers open")
          for command, names in (("BN?683-11", "AD"), ("BN?683-12", "G"), ("BN?683-13", "MP"))),
        rule("BN?643-09", 1, _register(at, "ADGMP", 0), "air registers close"),
        rule(_FEEDER[0], 1, tuple((t["coal"], at(eye), 1) for eye in _FLAMES), "burners fire"),
        rule(_FEEDER[0], 0, tuple((t["belt"], at(eye), 0) for eye in _FLAMES), "burners go out"),
        rule(_SEAL[0], 1, ((5.0, at(_SEAL_PRESSURE), 1),), "seal air pressure"),
        rule(_SEAL[0], 0, ((5.0, at(_SEAL_PRESSURE), 0),), "seal air pressure"),
        # Air first, then heat: the mill is warmed up before its motor starts.
        rule(_INLET_DAMPER[0], 1, ((5.0, at(_HOT_SHUT), 0), (5.0, at(_HOT_FORCED), 0), (5.0, at(_AIR_SHUT), 0),
                                   (t["air"], at(_AIR), 110.0), (t["warm"], at(_INLET), 230.0),
                                   *((t["warm"], at(s), 80.0) for s in _TEMPS)), "warms up"),
        rule(_INLET_DAMPER[1], 1, ((0.0, at(_AIR), 0.0), (0.0, at(_INLET), 40.0), (0.0, at(_HOT_SHUT), 1),
                                   (0.0, at(_HOT_FORCED), 1)), "air shut"),
        rule("BN?839-a2", 1, _pair(at, _MOTOR, 1, t["motor"]), "motor starts"),
        rule("BN?687-12", 1, motor_stops, "motor stops"),
        rule("BN?950-27", 1, (*motor_stops, (30.0, at(_AIR_SHUT), 1)), "motor stops"),
        rule("BN?687-15", 1, (*_pair(at, _FEEDER, 1, t["feeder"]), (t["feeder"], at("BN?206-Y6"), 0),
                              (5.0, at(_EMPTY_BELT), 0), (t["coal"], at(_FEED), _START_FEED)), "feeder starts"),
        rule(_IN_SERVICE, 1, ((t["reduce"], at(_FEED), 45.0),), "takes its share of the coal"),
        rule("BN?687-18", 1, feeder_stops, "feeder stops"),
        rule(_MOTOR[0], 0, feeder_stops, "feeder stops"),
        rule(_GATE[1], 1, ((t["belt"], at(_EMPTY_BELT), 1),), "belt runs empty"),
        rule(_GATE[0], 1, ((5.0, at(_EMPTY_BELT), 0),), "belt carries coal", ((at(_FEEDER[0]), 1),)),
        rule("BN?642-05", 1, ((t["reduce"], at(_FEED), _STOP_FEED), (t["reduce"], at(_HOT_SHUT), 1),
                              (t["reduce"], at(_HOT_FORCED), 1), *((t["cool"], at(s), _COOL[0]) for s in _TEMPS),
                              (t["cool"], at(_INLET), _COOL[1])), "cools down"),
        rule("BN?645-04", 1, ((30.0, at(_AIR_SHUT), 1),), "air damper shuts")]


def _tracking_rules(at) -> list:
    """In a runback the load setpoint tracks (UCS 087-06, pin 5): the load stays there once the runback is reset."""
    return [logic_sim.Rule(at(runback), 1, ((1.0, at(_TARGET), logic_sim.Reading(at(_RUNBACK_LOAD))),),
                           text="load setpoint tracks") for runback in _RUNBACKS]


def _rules(net, state: State) -> tuple:
    return (*feed_pumps._rules(_Plant(net), state), *_tracking_rules(_Plant(net)),
            *(rule for mill in LETTERS for rule in _mill_rules(_Plant(net, mill), mill)))


# ── what is told ─────────────────────────────────────────────────────────────

def _mill_watches(net, mill: str) -> tuple:
    name, m = f"Mill {mill}", _Plant(net, mill)
    going = ((m(_MOTOR[0]), 1),)
    return (Watch(m(f"BN552{mill}-02"), f"{name}: started by the PES", kind=pr.AUTO),
            Watch(m(f"BN557{mill}-02"), f"{name}: stopped by the PES", kind=pr.AUTO),
            Watch(m(_START), f"{name}: start accepted, its sequence begins"),
            Watch(m(_STOP), f"{name}: stop accepted, its sequence begins"),
            Watch(m(_MOTOR[0]), f"{name} motor runs", f"{name} motor stops"),
            Watch(m(_FEEDER[0]), f"{name} feeder runs", f"{name} feeder stops"),
            Watch(m(_IN_SERVICE), f"{name} in service", f"{name} no longer in service"),
            Watch(m(_STOPPED), f"{name} stopped, its sequence is complete"),
            *(Watch(m(f"BN?950-{n}"), f"{name} trip cause: {text}", kind=pr.CAUSE, given=going)
              for n, text in _CAUSES.items()),
            Watch(m(_TRIP), f"{name} trips", kind=pr.TRIP, given=going),
            Watch(m("BN?709-07"), f"{name}: start not finished in time, given up", kind=pr.AUTO),
            Watch(m("BN?712-05"), f"{name}: stop not finished in time, given up", kind=pr.AUTO),
            Watch(m("BN?700X-09"), f"{name}: its motor may not be started again for 20 min",
                  f"{name}: its motor may be started again"))


def _load_watches(at) -> tuple:
    return (Watch(at("HA101D-27"), "The load begins to rise", "The load stops rising"),
            Watch(at("HA101D-29"), "The load begins to fall", "The load stops falling"),
            Watch(at("HA104C-08"), "Load held (Hold ON): a mill is starting or stopping", "The hold on the load ends",
                  kind=pr.AUTO),
            Watch(at("BN547-06"), "PES asks for one mill more"),
            Watch(at("BN547-14"), "PES asks for one mill less"),
            Watch(at("BN546-02"), "PES in progress", "PES drops out: from now on it starts and stops no mill, "
                  "and Hold no longer holds the load", off_kind=pr.AUTO),
            Watch(at(_RUNBACKS[0]), "UNIT RUNBACK on loss of a mill, load target {} MW", "Runback reset",
                  kind=pr.RUNBACK, figure=at("HA001O-11")))


def _watches(net, start) -> tuple:
    at = _Plant(net)
    return (*_load_watches(at), *(w for mill in LETTERS for w in _mill_watches(net, mill)),
            Watch(at(_RUNBACKS[1]), "UNIT RUNBACK on loss of a feed pump, load target 286 MW", "Runback reset",
                  kind=pr.RUNBACK),
            *(w for w in feed_pumps.watches(at, start) if w.kind != pr.RUNBACK))


# ── the steps to choose from ─────────────────────────────────────────────────

def _mill_actions(mill: str) -> tuple:
    key, name, runs, stands = f"p{mill.lower()}", f"Mill {mill}", mill, f"!{mill}"
    return (Action(f"{key}.start", name, "Start by its push button (in MAN)", needs=stands),
            Action(f"{key}.stop", name, "Stop by its push button (in MAN)", needs=runs),
            Action(f"{key}.trip", name, "Emergency stop push button", needs=runs),
            Action(f"{key}.man", name, "Put in MAN: the PES no longer starts or stops it"),
            Action(f"{key}.auto", name, "Put in AUTO"),
            Action(f"{key}.motor", name, "The motor stops (electrical trip)", needs=runs),
            Action(f"{key}.feeder", name, "The coal feeder stops", needs=runs),
            Action(f"{key}.temp", name, "Outlet temperature reaches", "°C", 112.0, True, runs),
            Action(f"{key}.air", name, "Primary air flow falls to", "t/h", 60.0, True, runs))


ACTIONS = (
    Action("u.target", "Unit", "The load target is set to", "MW", 400.0),
    Action("hold.on", "Unit", "Hold button ON (10CJA10EE071)"),
    Action("hold.off", "Unit", "Hold button OFF (10CJA10EE071)"),
    Action("pes.on", "Unit", "PES started"),
    Action("pes.off", "Unit", "PES stopped"),
    Action("fixed.on", "Unit", "FIXED LD MODE on (10CJA10EE052)"),
    Action("fixed.off", "Unit", "FIXED LD MODE off (10CJA10EE052)"),
    Action("u.block", "Unit", "The feedwater blocks the load change", lasting=True),
    *(action for mill in LETTERS for action in _mill_actions(mill)),
    *(action for action in feed_pumps.ACTIONS if action.key != "u.load"))
BY_KEY = {action.key: action for action in ACTIONS}
_BUTTONS = {"hold.on": "HA104C-a9", "hold.off": "HA104C-b0", "pes.on": "BN470-01", "pes.off": "BN470-02",
            "fixed.on": "HA102A-b1", "fixed.off": "HA102A-b0"}
_MODES = {"auto": "BN?456-03", "man": "BN?456-04"}


def fits(action: Action, state: State) -> bool:
    """Whether the step makes sense in that state: a mill that stands cannot be tripped."""
    letter = action.needs[-1:]
    if letter in LETTERS and letter:
        return (letter in state.mills) != action.needs.startswith("!")
    return feed_pumps.fits(action, state)


def _press(at, address: str, after: float = 0.0) -> Set:
    return Set(at(address), 1, after, lasts=1.0)


def _mill_step(at, name: str, what: str, value: float, lasts: float) -> dict:
    if what in _MODES:
        return dict(sets=(_press(at, _MODES[what]),))
    stands = (Need(at(_MOTOR[1]), 1, f"{name} does not run at that moment: the step changes nothing"),)
    if what in ("start", "stop"):
        start = what == "start"
        return dict(sets=(_press(at, _MODES["man"]), _press(at, "BN?458-05" if start else "BN?458-06", 4.0)),
                    needs=(Need(at("BN?635-09" if start else "BN?641-09"), 1,
                                f"{name}: no permit to {what}", why=True),))
    if what == "trip":
        return dict(sets=(_press(at, "BN?458-07"),), meant=(at(_TRIP),), notes=stands)
    if what in ("motor", "feeder"):
        run, stopped = _MOTOR if what == "motor" else _FEEDER
        return dict(sets=(Set(at(run), 0, hold=False), Set(at(stopped), 1, hold=False)), notes=stands)
    return dict(sets=tuple(Set(at(s), float(value), lasts=lasts) for s in (_TEMPS if what == "temp" else (_AIR,))),
                notes=stands)


def _load_step(at, key: str, value: float, lasts: float) -> dict:
    if key in _BUTTONS:
        return dict(sets=(_press(at, _BUTTONS[key]),))
    if key == "u.block":
        return dict(sets=tuple(Set(at(s), 1, lasts=lasts) for s in _FEEDWATER))
    return dict(sets=(Set(at(_TARGET), float(value), hold=False),), needs=(Need(
        at(_TAKES_TARGET), 1, "the load set point tracks: no target can be set until the runback is reset"),))


def step(net, state: State, key: str, when: float, value: float = 0.0, lasts: float = 0.0, ref: str = "") -> Step:
    """One step of a proposal: `key` of an Action, at `when` seconds."""
    if key in feed_pumps.BY_KEY:
        return feed_pumps.step(net, state, key, when, value, lasts, ref)
    action, what = BY_KEY[key], key.split(".")[1]
    if action.group == "Unit":
        parts, said = _load_step(_Plant(net), key, value, lasts), action.text
    else:
        mill = action.group[-1]
        parts = _mill_step(_Plant(net, mill), action.group, what, value, lasts)
        said = f"{action.group}: {action.text[0].lower()}{action.text[1:]}"
    said += f" {value:g} {action.unit}" if action.unit else ""
    return Step(at=when, text=said + (f", for {lasts:g} s" if lasts else ""), **parts)


running = feed_pumps.running


def in_service(net, values) -> str:
    """The mills the DCS counts as in service by the signals' values."""
    return "".join(mill for mill in LETTERS if values[_Plant(net, mill)(_IN_SERVICE)] == 1)


# ── the model ────────────────────────────────────────────────────────────────

def _cleared(net, start, given: dict) -> dict:
    """The memories of the mills' controllers that nothing sets and nobody spoke of are clear."""
    books = {n for n, path in enumerate(net.dbs) if "BSM" in path.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]}
    out = {}
    for block in net.blocks:
        if logic_blocks.kind(block) != "latch_reset":
            continue
        memory, pins = block.outs[0][1], logic_blocks.read(block, start.values)
        if start.values[memory] is None and net.keys[memory][0] in books and pins.get(1) == 0 and memory not in given:
            out[memory] = 0
    return out


def _kept(net, start):
    """The start with its modes held: a station found in automatic stays in it, and the plant's own
    sequence, found to set no load, goes on setting none."""
    modes = {signal for block in net.blocks if block.code in _STATIONS for _pin, signal in block.outs
             if start.values[signal] is not None}
    return replace(start, held=start.held | modes)


def _overloaded(run, at) -> list:
    """The first time the load stays above what the mills in service are good for by the design's own curve."""
    net, load, most_at = run.net, at(_MWD), at(_CARRIES)
    curve = net.blocks[net.maker[most_at]]
    mills = [_Plant(net, mill)(_IN_SERVICE) for mill in LETTERS]
    now = {signal: run.start.values[signal] for signal in (*mills, load)}
    moves = [(c.at, c.signal, c.new) for c in run.changes if c.signal in now]
    since, said = None, ""
    for when, signal, value in ((0.0, load, now[load]), *moves, (run.now, None, None)):
        if since is not None and when - since >= _OVERLOADED:
            return [pr.Finding(pr.NOTE, said, since, most_at)]
        if signal is not None:
            now[signal] = value
        count = sum(now[mill] == 1 for mill in mills)
        most = logic_blocks.output(curve, {curve.ins[0][0]: float(count)}, lambda _s: None)[most_at]
        if now[load] is None or now[load] <= most:
            since = None
        elif since is None:
            since, said = when, (f"The load is above {most:g} MW, the design's upper limit for {count} mills in "
                                 "service. The DCS keeps to it only in AGC with 10CJA10EE059 ON")
    return []


def _short(run, at) -> list:
    """The load that has not come to its target by the end of the check; a runback has its own."""
    load, target = run.values[at(_MWD)], run.values[at(_TARGET)]
    if load is None or target is None or abs(load - target) <= _SHORT or any(
            c.signal in (at(s) for s in _RUNBACKS) and c.new != 0 for c in run.changes):
        return []
    return [pr.Finding(pr.NOTE, f"The load is at {load:.0f} MW when the check ends, not at its target of {target:g} MW",
                       run.now, at(_MWD))]


def remarks(at, state: State):
    """What the load and the mills in service mean here, after what the pumps' module says of a lost pump."""
    pumps = feed_pumps.remarks(at, state)
    return lambda run: [*pumps(run), *_overloaded(run, at), *_short(run, at)]


def _assumed(state: State) -> tuple:
    t = _TAKES
    return ("Feedwater, fuel, air and turbine follow the load: none of them blocks it unless a step says so",
            "The generator gives the load asked of it; in a runback the steam pressure settles at its target",
            "Boiler, turbine and mill masters and every device stay in automatic; no frequency correction, no AGC, "
            "coal of the design heat value, load limits at 0 and 752 MW",
            "The plant's automatic sequence (PAS) sets neither the PES nor the load",
            f"A mill runback is worked out from the load of {_AGO:g} s before: the DCS keeps it for 100 of its "
            "control periods, 10 to 50 s",
            f"A mill's devices take: coal gate {t['gate']:g} s, inlet damper {t['inlet']:g} s, burner dampers "
            f"{t['damper']:g} s, warm-up {t['warm']:g} s, feeder down to its minimum {t['reduce']:g} s, cooling "
            f"{t['cool']:g} s: no document gives the times",
            "Mills stopped before the first step stand cold, purged and ready to start, in AUTO",
            "No oil is burnt, igniters are ready and light; coal flow follows the design's own curve against load",
            *feed_pumps._assumed(state)[1:])


_LIMITS = ("Flows, pressures, temperatures and flames do not follow what happens: give them as steps",
           "Drum level, steam temperature and turbine after a runback are not followed",
           feed_pumps._LIMITS[-1])


def model(net, state: State, place=None) -> pr.Model:
    """The pumps and the mills in `state`, ready for proposal.check."""
    if len(state.mills) < 2:
        raise ModelError("At least two mills must be in service.")
    at, given, held = _Plant(net), facts(net, state), _held(net, state)
    start = logic_sim.rest(net, given, held)
    while clear := _cleared(net, start, given):          # one memory may stand behind another
        given.update(clear)
        start = logic_sim.rest(net, given, held)
    start = _kept(net, start)
    load = {at(_DEMAND): tuple((at(s), 1.0) for s in _FOLLOW), at(_COAL_PROGRAM): ((at(_COAL), 1.0),)}
    return pr.Model(net, place or logic_sim.order(net), start, _rules(net, state), _watches(net, start),
                    _assumed(state), _LIMITS, remarks(at, state),
                    ramps={at(_MWD0): _STEP, at(_DEMAND): _STEP}, lags={at(_BEFORE): _AGO}, follows=load,
                    gauge=(at(_MWD), "MW"))
