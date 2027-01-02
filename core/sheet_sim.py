"""core/sheet_sim.py -- the logic tried by hand on its own sheets (ui/logic_sheet.py, Simulate).

The user sets a signal to 1, to 0 or to a figure and sees what the logic makes of it, on the
sheet shown and on every other: it is the whole plant's network that runs (core/logic_net.py
through core/logic_sim.py), so what one controller hands another is followed. This is what
T_Designer_Lite's sheet simulation does on the sheets of one file.

As there, what nothing states is taken to stand: a contact, a button or a measurement's
alarm that comes from outside the logic is 0 (what says a controller or the network is
sound says that it is). A figure that comes from outside stays unknown until it is typed.
So this is a bench to try the logic on, not the state of the plant.

The device blocks (motors, valves, breakers) are opened by core/logic_devices.py. What the
plant does about a command is not in the logic: a stop command moves no contact, unless the
bench is given a `unit` (core/plant_model.py), which says what stands and what follows. With
one the regulators are taken to hold what they regulate: a PID, an integral or a station is
worked only where the case moves something it acts on by, toward a signal that is watched
(`Bench.quiet`). The others put out what they did, since a loop whose measurement does not
answer would run away.

Three kinds of block are worked out here, on the bench only: an operator station (MV, SV, ...)
by the vendor's own instruction body (ui/dcs_logic/def_sim.py, DEF/), which takes over from
the part of it the network opens; a control function (integral, lag, lead/lag, derivative, rate
limiter, bumpless transfer, PID) in time, by core/control_blocks.py, where the network knows
only what it comes to stand at; and a register turned into signals or back, which the network
leaves unknown. Such a block is *live* once something the user did reaches it. A limit that
nothing states does not limit; another input that nothing states is 0 for a station, and makes
what a control function puts out not known.

A setting can be given another value for the bench (`set_setting`); the design databases are
never written. A setting the design takes from a signal ("AP0051", MSV A SIM TI) has the
figure of that signal. Qt-free.
"""
from __future__ import annotations

import copy
import heapq
import math
import os
import threading
from collections import deque
from dataclasses import replace
from functools import cached_property

from core import block_info, control_blocks, logic_blocks as lb, logic_devices, logic_net, logic_sim
from core.logic_net import Block, Net
from core.logic_table import _SOUND
from ui.dcs_logic import def_sim, macro_def

# What a block takes a signal to be on a pin, and what it makes: on or off, or a figure.
_ON_OFF = {"and", "or", "not", "2oo3", "xor", "on_delay", "off_delay", "pulse", "pulse_cut",
           "pulse_either", "latch_reset", "latch_set", "latch_either", "clock", "button"}
_FIGURE = {"compare", "apart", "maths", "scaled", "limit", "ramp", "lag", "change", "integral",
           "curve", "select", "sum_bits", "word_check"}
_MAKES_ON_OFF = (_ON_OFF - {"button"}) | {"compare", "apart", "word_check", "button"}
_MAKES_FIGURE = _FIGURE - {"compare", "apart", "word_check"}
_CARRIES = ("pass", "point", "setting", "dead_time", "hold", "any")    # what goes in comes out
_MOST = 12                                  # blocks looked through for what a carried signal is
_SETTLES = 3600.0                           # s the network is given to come to rest before it is shown
_STEP = 0.5                                 # s, the bench's controller period for a station
_MOST_STEPS = 240                           # and how many of them one jump in time is cut into
_ROUNDS = 8                                 # times the live blocks are worked before they are let be
_PARTS = 4                                  # steps to the shortest time of a control function on its way,
_MOST_PARTS = 25                            # and the most a step is cut into for that: one that feeds
                                            # back into itself would swing otherwise
_NO_LIMIT = 1e9
_SET_POINTS = ("820C", "8304")               # stations with no drive: what they are set to is what they put out
_OUTPUTS = ("MV", "SV")                     # of a station, as its pins are called
_SILENT = "40E6"                            # a block that puts nothing out: its signals stay as they are


class _Station:
    """One operator station running by the vendor's instruction body."""

    def __init__(self, block: Block, par: dict):
        self.code = block.code
        self.sim = def_sim.DefSim(block.code, _STEP)
        pins = macro_def.pins_of(block.code)
        self.ins, self.outs = pins.get("in", {}), pins.get("out", {})
        use = def_sim.pin_use(block.code)
        self.open = {self.ins[n]: _NO_LIMIT for n in use["tran"] if n in self.ins}
        self.open.update({self.ins[n]: -_NO_LIMIT for n in use["san"] if n in self.ins})
        self.started = False
        self.moving = True                      # False: it goes on making the same until an input moves
        self.found = False                      # whether it goes on from an output that was recorded
        self.sim.set_params_by_no(par)

    def as_found(self, block: Block, values: list) -> None:
        """Go on from the output and the mode it was recorded with."""
        stood = {self.outs.get(pin): values[signal] for pin, signal in block.outs}
        self.started = stood.get("Auto") == 0           # in manual: nobody presses AUTO
        self.step(block, values, 0.0)
        output = next((stood[name] for name in _OUTPUTS if stood.get(name) is not None), None)
        if output is not None:
            self.sim.warm_start(output)
            self.found = True

    def step(self, block: Block, values: list, seconds: float) -> dict:
        """{signal: value} of what it puts out after `seconds`; none pass with 0."""
        sim, given = self.sim, dict(self.open)
        for pin, signal, inverted in block.ins:
            name, value = self.ins.get(pin), values[signal]
            if name and value is not None:
                given[name] = 1 - value if inverted and value in (0, 1) else value
        sim.inputs = {}
        for name, value in given.items():
            sim.set_input(name, value)
        if not self.started:                    # every station comes up in automatic
            self.started = True
            def_sim.vao_tu_dong(sim)
        sim.freeze_tmr = not seconds
        sim.dt = seconds or _STEP
        if not seconds:                         # the change of the output comes once a period
            sim.inputs.pop("DLT MV", None)
        stood = None if not seconds or sim._dt_buf else dict(sim.state)
        made = sim.step()
        self.moving = stood is None or sim.state != stood or sim.timer_pending()
        return {signal: _tidy(made[self.outs.get(pin)]) for pin, signal in block.outs
                if self.outs.get(pin) in made}


def _tidy(value):
    return int(value) if value in (0.0, 1.0) else value


def _converted(block: Block, values: list) -> dict:
    """{signal: value} of a register turned into signals or back; None where not known."""
    got = lb.read(block, values)
    if block.code == block_info.TO_BITS:          # pin 2 is the highest of sixteen
        word = got.get(1)
        return {signal: None if word is None else (int(round(word)) >> (17 - pin)) & 1
                for pin, signal in block.outs}
    if block.code == block_info.FROM_BITS:        # pin 1 carries the sign
        bits = [got.get(pin) for pin in range(1, 17)]
        word = None if None in bits else sum(
            (-32768 if i == 0 else 1 << (15 - i)) for i, bit in enumerate(bits) if bit == 1)
        return {signal: word for _pin, signal in block.outs}
    figure = got.get(1)
    if figure is not None:                        # half goes away from zero, and it saturates
        figure = max(-32768, min(32767, int(math.copysign(math.floor(abs(figure) + 0.5), figure))))
    return {signal: figure for _pin, signal in block.outs}


class _Plant:
    """What is the same for every bench of one folder: the network with its device blocks
    opened, the order its blocks are worked in, and the state nothing moves in."""

    def __init__(self, folder: str, report=None):
        raw = logic_net.open_net(folder, report)
        self.raw = raw
        self.net = _opened(raw)
        self.place = logic_sim.order(self.net)
        self._kinds: dict = {}
        # The blocks worked out here and not in the network: as the design has them.
        self.worked = [b for b in raw.blocks
                       if block_info.how(b) in (block_info.STATION, block_info.CONTROL, block_info.CONVERT)]
        self.reads: dict = {}                   # signal -> which of them read it
        self.makes: dict = {}                   # signal -> which of them puts it out
        self.taken = [self.registers(b) for b in self.worked]       # the settings each takes from a signal
        for number, block in enumerate(self.worked):
            for signal in {*(s for _pin, s, _neg in block.ins), *self.taken[number].values()}:
                self.reads.setdefault(signal, []).append(number)
            for _pin, signal in block.outs:
                self.makes[signal] = number
        self.turn = [min((self.place[self.net.maker[s]] for _pin, s in b.outs), default=0)
                     for b in self.worked]      # where each comes in the order of signals
        # The network as the bench runs it: what a control function puts out is the bench's to say.
        controls = {id(b) for b in self.worked if b.code in control_blocks.CODES}
        self.blocks = [replace(b, code=_SILENT, ins=()) if id(b) in controls else b for b in self.net.blocks]
        at = {id(b): number for number, b in enumerate(self.net.blocks) if id(b) in controls}
        self.controls = {at[id(b)]: number for number, b in enumerate(self.worked) if id(b) in at
                         and not control_blocks.is_pid(b.code)}         # number there -> number here
        self.links: dict = {}                   # signal -> the blocks of the network that have a setting from it
        for number, block in enumerate(self.blocks):
            for signal in () if block.code == _SILENT else set(self.registers(block).values()):
                self.links.setdefault(signal, []).append(number)
        self.linked = sorted({number for numbers in self.links.values() for number in numbers})
        self.regulators = {number for number, block in enumerate(self.worked)
                           if block.code in block_info.STATIONS or control_blocks.is_pid(block.code)
                           or control_blocks.can_start(block.code)}

    @cached_property
    def start(self) -> logic_sim.Rest:
        """The state nothing moves in while nobody has said anything of the plant."""
        return self.rest({})

    def registers(self, block: Block) -> dict:
        """{parameter number: signal} of the settings a block takes from a signal."""
        if block.code not in lb.KINDS and block.code not in control_blocks.CODES:
            return {}
        db = os.path.basename(self.net.dbs[block.sheet[0]])
        found = {no: self.net.signal(db, block.sheet[1], value) for no, value in block.par.items()
                 if block_info.is_register(value)}
        return {no: signal for no, signal in found.items() if signal is not None}

    def fitted(self, number: int, values: list, changed: dict) -> Block:
        """A block of the network with its settings as they are now: those the design takes
        from a signal, then those the user has changed."""
        block = self.blocks[number]
        given = {no: str(values[signal]) for no, signal in self.registers(block).items() if values[signal] is not None}
        return replace(block, par={**block.par, **given, **changed}) if given or changed else block

    def ahead(self, signals, walls=()) -> dict:
        """{signal: how many figures away}: these and the figures that are made of them, however far
        but not through `walls`."""
        return self._reached(signals, lambda s: [out for number in self.net.readers.get(s, ())
                                                 for _pin, out in self.net.blocks[number].outs]
                             + [out for number in self.reads.get(s, ()) for _pin, out in self.worked[number].outs], walls)

    def behind(self, signals, walls=()) -> dict:
        """{signal: how many figures away}: these and the figures that they are made of."""
        def sources(signal: int) -> list:
            here, made = self.makes.get(signal), self.net.maker.get(signal)
            return ([s for _pin, s, _neg in self.worked[here].ins] + list(self.taken[here].values()) if here is not None else
                    [s for _pin, s, _neg in self.net.blocks[made].ins] if made is not None else [])
        return self._reached(signals, sources, walls)

    def _reached(self, signals, steps, walls) -> dict:
        found, waiting = dict.fromkeys(signals, 0), deque(signals)
        while waiting:
            here = waiting.popleft()
            for signal in steps(here):
                if signal not in found and not self.is_on_off(signal):
                    found[signal] = found[here] + 1
                    if signal not in walls:
                        waiting.append(signal)
        return found

    def between(self, signals, toward, walls=()) -> list:
        """The blocks worked here by which some figures act on others, not through `walls`."""
        on_the_way = self.ahead(signals, walls).keys() & self.behind(toward, walls).keys()
        return sorted((number for number, block in enumerate(self.worked)
                       if any(s in on_the_way for _pin, s in block.outs)
                       and any(s in on_the_way for _pin, s, _neg in block.ins)), key=self.turn.__getitem__)

    def is_on_off(self, signal: int) -> bool:
        """Whether a signal is 1 or 0 rather than a figure: by the block that makes it, and
        where that only carries it or takes it from the plant, by who reads it."""
        known = self._kinds.get(signal)
        if known is None:
            known = self._kinds[signal] = self._says(signal)
        return known

    def _says(self, signal: int) -> bool:
        net = self.net
        made, seen = net.maker.get(signal), 0
        while made is not None and seen < _MOST:
            block = net.blocks[made]
            what = lb.kind(block)
            if block.code in control_blocks.CODES:
                return False
            if what in _MAKES_ON_OFF:
                return True
            if what in _MAKES_FIGURE:
                return False
            if what not in _CARRIES or not block.ins:
                break
            made, seen = net.maker.get(block.ins[0][1]), seen + 1
        on_off, waiting, seen = False, [signal], 0
        while waiting and seen < _MOST:
            now = waiting.pop()
            seen += 1
            for number in net.readers.get(now, ()):
                block = net.blocks[number]
                what = lb.kind(block)
                if what in _FIGURE:
                    return False
                if what in _ON_OFF:
                    on_off = True
                elif what == "alarm":
                    if any(s == now and pin == lb._value_pin(block) for pin, s, _neg in block.ins):
                        return False
                elif what in _CARRIES:
                    waiting += [s for _pin, s in block.outs]
        return on_off

    def rest(self, facts: dict, unit=None) -> logic_sim.Rest:
        """The state nothing moves in once the plant has stood so for long: {signal: value},
        whatever the logic makes of those signals, over what a `unit` says of it. Takes 2-3 s."""
        given, held = {**unit.given, **facts} if unit else facts, frozenset(facts) | (unit.held if unit else frozenset())
        found = unit.found - held if unit else frozenset()
        outside = []                        # what no block works out: the plant, a screen, a dead end
        for signal in range(len(self.net.keys)):
            made = self.net.maker.get(signal)
            if made is not None and lb.kind(self.net.blocks[made]) not in ("plant", "terminal", "opaque", "button"):
                continue
            if self.is_on_off(signal):
                name = self.net.name(signal) if self.net.keys[signal][2][:1] != "~" else ""
                outside.append((signal, next((v for form, v in _SOUND if name and form.search(name)), 0)))
        outside[:0] = unit.stands if unit else ()
        rest = self._filled(self.net, given, held, outside)
        net = copy.copy(self.net)           # once more with the settings that come from a signal
        net.blocks = list(net.blocks)
        for number in self.linked:
            net.blocks[number] = self.fitted(number, rest.values, {})
        rest = self._filled(net, given, held, outside)
        # A few were given 0 before what they hang on was known: let them say what they are,
        # and give what that sets going the time to end.
        net.blocks = list(self.blocks)
        for number in self.linked:
            net.blocks[number] = self.fitted(number, rest.values, {})
        run = logic_sim.Run(net, replace(rest, held=held | found), self.place)
        run.rework(signal for signal, _kept, _logic in rest.clashes if signal not in found)
        run.until(_SETTLES)
        for number in sorted(range(len(self.worked)), key=self.turn.__getitem__):
            self._stand(number, run)
        run.until(run.now + _SETTLES)
        return logic_sim.Rest(run.values, held, [])

    def _filled(self, net: Net, facts: dict, held, outside: list) -> logic_sim.Rest:
        """The state nothing moves in, with what nothing states taken to stand."""
        rest = logic_sim.fill(net, logic_sim.rest(net, facts, held), outside)
        # What is left hangs on a figure nobody gave, or goes round: an alarm or a comparison,
        # then a memory nothing has set or reset. Neither stands.
        for kinds in (("compare", "apart", "alarm"), ("latch_",)):
            left = sorted((self.place[number], signal) for number, block in enumerate(net.blocks)
                          if lb.kind(block).startswith(kinds) for _pin, signal in block.outs
                          if rest.values[signal] is None and self.is_on_off(signal))
            rest = logic_sim.fill(net, rest, [(signal, 0) for _place, signal in left])
        return rest

    def _stand(self, number: int, run) -> None:
        """Put out what a control function stands at while its inputs keep still, where the
        network could not say: an integral that tracks, a PID that has nothing to put right."""
        block = self.worked[number]
        if block.code not in control_blocks.CODES or all(run.values[s] is not None for _pin, s in block.outs):
            return
        pins = lb.read(block, run.values)
        control = control_blocks.Control(block.code, pins, None)
        made = control.step(pins, _setting(block, {}, self.taken[number], run.values), 0.0)
        if control.moving or control.started:
            return
        for signal, value in _on_wires(block, made):
            run.at(run.now, signal, value)
        run.until(run.now)


def _setting(block: Block, changed: dict, registers: dict, values: list):
    """What gives a figure of a block's settings by its number: the user's, a signal's or the design's."""
    def figure(number: str):
        if number in changed:
            return lb.number(changed[number])
        if number in registers:
            return values[registers[number]]
        return lb.number(block.par.get(number, ""))
    return figure


def _on_wires(block: Block, made: dict) -> list:
    """[(signal, value)] of what a control function makes: {pin: value}, or {0: value} for its only one."""
    return [(signal, _tidy(made.get(pin, made.get(0)))) for pin, signal in block.outs]


def _key(block: Block) -> tuple:
    """A block, by what it puts out."""
    return tuple(signal for _pin, signal in block.outs)


def _same(a, b) -> bool:
    if a is None or b is None:
        return a is None and b is None
    return abs(a - b) <= 1e-9 * max(1.0, abs(a), abs(b))


def _opened(raw: Net) -> Net:
    """The network with what is inside each device block in its place."""
    keys, blocks = list(raw.keys), []
    for block in raw.blocks:
        if not logic_devices.opens(block):
            blocks.append(block)
            continue
        inside: dict = {}

        def number(name: str, sheet=block.sheet, inside=inside) -> int:
            if name and name in inside:
                return inside[name]
            keys.append((sheet[0], sheet[1], "~%d" % len(keys)))    # no net of any sheet
            if name:
                inside[name] = len(keys) - 1
            return len(keys) - 1

        blocks += logic_devices.opened(block, number)
        left = logic_devices.left_unknown(block)
        if left:
            blocks.append(Block("", block.sheet, (), left, {}))
    net = Net(raw.dbs, keys, blocks)
    net.alias = raw.alias
    return net


_PLANTS: dict = {}                          # folder -> (the network it was made from, _Plant)
_MAKING = threading.Lock()


def plant(folder: str, report=None) -> _Plant:
    """The network of a folder as its benches share it, made once."""
    key = os.path.normcase(os.path.abspath(folder))
    with _MAKING:
        raw = logic_net.open_net(folder, report)
        held = _PLANTS.get(key)
        if held is None or held[0] is not raw:
            held = _PLANTS[key] = (raw, _Plant(folder, report))
    return held[1]


class _Run(logic_sim.Run):
    """The network with the bench's control functions answering in their turn among its blocks. What goes
    straight through one would otherwise come after all that stands behind it has been worked out: a
    comparison of a figure with the same figure behind a transfer then went on and off at every step."""
    at_once = None                          # f(number of the network's block): whether the bench worked it

    def _work_out(self, number: int) -> None:
        if self._rounds.get(number, 0) >= logic_sim._ROUNDS or self.at_once is None or not self.at_once(number):
            super()._work_out(number)
        else:
            self._rounds[number] = self._rounds.get(number, 0) + 1


class Bench:
    """One sheet simulation: the signals as they stand, what the user holds, and the time.
    It starts from the plant as `reset` has it, or from `facts` {signal: value} (`stand`)."""

    def __init__(self, folder: str, report=None, facts: dict = None, toward=(), unit=None, by=()):
        self.folder = folder
        self.plant = plant(folder, report)
        self._began: tuple = ()             # the start from a record, for reset
        if facts is None:
            self.reset()
        else:
            self.stand(facts, toward, unit, by)

    def reset(self) -> None:
        """Every signal back to the logic, every setting as designed, the time to 0; a bench that
        began with what was recorded goes back to that."""
        if self._began:
            self._from(*self._began)
        else:
            self._from(self.plant.start)

    def stand(self, facts: dict, toward=(), unit=None, by=()) -> None:
        """Begin again from a plant that has stood with `facts` {signal: value} for long, the
        user holding them. The stations and control functions between these and the signals
        `toward` go from there at once; any other waits until something that moves reaches it.
        With a `unit` (plant_model.Model) what it says stands and answers, and of the regulators
        only those are worked that lie between `toward` and the facts or the signals moved `by` the case."""
        start = self.plant.rest(facts, unit)
        if unit:
            self.quiet = self.plant.regulators - self._acted_on({*facts, *by}, unit, toward)
            self.quiet |= {self.plant.makes[s] for s in unit.held if s in self.plant.makes}
            if unit.found:                  # a set point is known then, and only hands on what it is told
                self.quiet -= {n for n in self.quiet if self.plant.worked[n].code in _SET_POINTS}
            start = replace(start, held=start.held | self._as_found(unit, start))
            self._began = (start, unit, self.quiet) if unit.found else ()
        self._from(start, unit, self.quiet if unit else ())
        self.held.update(facts)
        for signal, value in facts.items():
            self.run.hold(signal, value, forced=True)
        for number in self.plant.between(facts, toward):
            if number not in self.quiet:
                self._live(number)
                self._due.add(number)
        self._settle()
        self.mark = self._seen = len(self.run.changes)

    def _acted_on(self, moved: set, unit, toward) -> set:
        """The regulators that have something to answer to: a PID what the case moves, a station
        or an integral what the unit's load does as well. What the plant decides, no logic moves."""
        plant = self.plant
        by_case = set(plant.between(moved, toward, unit.held))
        return by_case | {number for number in plant.between(moved | unit.ramps.keys(), toward, unit.held)
                          if not control_blocks.is_pid(plant.worked[number].code)}

    def _as_found(self, unit, start: logic_sim.Rest) -> frozenset:
        """What the stations that are not worked, and the blocks whose mode the unit keeps, put out."""
        plant = self.plant
        blocks = [plant.worked[n] for n in self.quiet if plant.worked[n].code in block_info.STATIONS]
        blocks += [b for b in plant.raw.blocks if b.code in unit.modes]
        return frozenset(s for b in blocks for _pin, s in b.outs if start.values[s] is not None)

    def _from(self, start: logic_sim.Rest, unit=None, quiet=()) -> None:
        plant = self.plant
        self.unit = unit
        self.quiet = set(quiet)             # numbers of the blocks worked here that stay as they are
        self.net = copy.copy(plant.net)
        self.net.blocks = [*plant.blocks]               # a changed setting replaces one of them
        for number in plant.linked:
            self.net.blocks[number] = plant.fitted(number, start.values, {})
        for signal in unit.ramps if unit else ():   # the network runs these itself
            self.net.blocks[plant.net.maker[signal]] = plant.net.blocks[plant.net.maker[signal]]
            self.quiet.add(plant.makes[signal])
        self.run = _Run(self.net, start, plant.place, *(
            (unit.rules, unit.ramps, unit.lags, unit.follows) if unit else ()))
        self.run.at_once = self._at_once
        self.held: dict = {}                # signal -> what the user holds it at
        self._was: dict = {}                # signal -> what it was when the user first clicked it
        self.changed: dict = {}             # block (its outputs) -> {parameter number: value}
        self.live: dict = {}                # number of a block worked here -> what runs it
        self._due: set = set()              # those of them an input of which has moved
        self._going: set = set()            # control functions that go on though nothing moves
        self._stations: set = set()         # and the stations, worked at each step while they move
        self.mark = 0                       # the changes before this one are of an earlier action
        self._seen = 0                      # and before this one have woken whom they wake

    @property
    def now(self) -> float:
        return self.run.now

    def signal(self, db: str, sheet: int, net: str):
        """The signal a wire or a row of that sheet carries; None when the logic has none."""
        return self.plant.net.signal(os.path.basename(db), sheet, net)

    def value(self, signal: int):
        return self.run.values[signal]

    def is_on_off(self, signal: int) -> bool:
        return self.plant.is_on_off(signal)

    def hold(self, signal: int, value) -> None:
        """Set one by hand: what regulates by it, if quiet until now, answers from here on."""
        if self.quiet:
            self.quiet -= self._answering(signal)
        self.hold_all({signal: value})

    def _answering(self, signal: int) -> set:
        """The quiet blocks a figure acts on, but for those whose output the unit's model gives."""
        unit, plant = self.unit, self.plant
        ahead = plant.ahead((signal,), unit.held)
        return {number for s in ahead for number in plant.reads.get(s, ())
                if not any(out in unit.held or out in unit.ramps for _pin, out in plant.worked[number].outs)}

    def hold_all(self, values: dict) -> None:
        """Hold several signals, {signal: value}, that move in the same moment."""
        self.mark = len(self.run.changes)
        self._seen = self.mark
        for signal, value in values.items():
            self.held[signal] = value
            self.run.hold(signal, value, forced=True)
        self._wake(values)
        self._settle()

    def let_go(self, signal: int) -> None:
        self.mark = len(self.run.changes)
        self._seen = self.mark
        if self.held.pop(signal, None) is not None:
            self.run.let_go(signal)
            if self.plant.makes.get(signal) in self.live:       # what makes it here says it anew
                self._due.add(self.plant.makes[signal])
            self._settle()

    def toggle(self, signal: int) -> None:
        """A click on a signal that is on or off: the other way round, and the next click
        gives it back to the logic. One nothing was known of goes to 1, then to 0, first."""
        if signal not in self.held:
            self._was[signal] = self.value(signal)
            self.hold(signal, 0 if self.value(signal) == 1 else 1)
        elif self._was.get(signal) is None and self.held[signal] == 1:
            self.hold(signal, 0)
        else:
            self.let_go(signal)

    def next_due(self):
        """The time of the next thing a timer or a pulse has waiting; None when none has."""
        due = self.run.next_due()
        if any(self.live[number].sim.timer_pending() for number in self._moving()):
            due = self.now + _STEP if due is None else min(due, self.now + _STEP)
        return due

    def _moving(self) -> set:
        """The stations that make something else as time passes."""
        return {number for number in self._stations if self.live[number].moving}

    @property
    def going(self) -> int:
        """How many control functions are on their way: integrals, filters, PIDs."""
        return len(self._going)

    def advance(self, seconds: float, anew: bool = True) -> None:
        """Let time pass; with `anew` off, what it changes adds to what moved() already tells."""
        if anew:
            self.mark = len(self.run.changes)
            self._seen = self.mark
        run, end = self.run, self.run.now + seconds
        longest = max(_STEP, seconds / _MOST_STEPS)
        while end - run.now > 1e-9 and not run.stopped:
            left = end - run.now
            if self._moving() or self._going or self._due:          # these go on step by step
                self._step(left / math.ceil(left / longest - 1e-9))
                continue
            due = run.next_due()
            run.until(end if due is None else min(max(due, run.now), end))
            self._settle()
        if not run.stopped:
            run.until(max(run.now, end) + 1e-9)     # what is due right now, but for the sums of the steps
            self._settle()

    # ── what is worked here ───────────────────────────────────────────────
    def _at_once(self, at: int) -> bool:
        """Have a control function an input of which has just moved put out what it makes of that
        with no time passing; whether block `at` of the network is one at work here."""
        number = self.plant.controls.get(at)
        if number is None or number in self.quiet:
            return False
        self._make(number, self._live(number, None if number in self.live else self._before()), 0.0)
        return True

    def _before(self) -> dict:
        """{signal: value} of what has moved since the blocks here were last looked at, as it was."""
        before: dict = {}
        for change in self.run.changes[self._seen:]:
            before.setdefault(change.signal, change.old)
        return before

    def _wake(self, signals=()) -> bool:
        """Make live every block worked here that reads something that has moved, and give the
        network the settings that have; whether there were such."""
        plant, set_anew, before = self.plant, set(), self._before()
        self._seen = len(self.run.changes)
        for signal in (*signals, *before):
            for number in plant.reads.get(signal, ()):
                if number not in self.quiet:
                    self._live(number, before)
                    self._due.add(number)
            set_anew.update(plant.links.get(signal, ()))
        for number in set_anew:
            self._fit(number)
        return bool(set_anew)

    def _follow(self) -> None:
        """Let the network answer to what has changed, no time passing."""
        self.run.until(self.run.now)
        while self._wake():
            self.run.until(self.run.now)

    def _live(self, number: int, before=None):
        """What runs a block worked here; `before` has the signals just moved as they were."""
        if number not in self.live:
            block, values, before = self.plant.worked[number], self.run.values, before or {}
            if block.code in block_info.STATIONS:
                self.live[number] = station = _Station(block, {**block.par, **self.changed.get(_key(block), {})})
                self._stations.add(number)
                if self.unit and self.unit.found:
                    station.as_found(block, values)
            elif block.code in control_blocks.CODES:
                was = {signal: before.get(signal, values[signal]) for _pin, signal, _neg in block.ins}
                self.live[number] = control_blocks.Control(block.code, lb.read(block, was),
                                                           values[block.outs[0][1]] if block.outs else None)
            else:
                self.live[number] = None
        return self.live[number]

    def _step(self, seconds: float) -> None:
        """Let a step of time pass: in parts, where a control function moves faster than that."""
        pace = min((self.live[number].pace for number in self._going), default=_STEP)
        parts = min(max(math.ceil(_PARTS * seconds / pace), 1), _MOST_PARTS)
        for part in range(1, parts + 1):
            self.run.until(self.run.now + seconds / parts)
            self._wake()
            self._work(seconds / parts, seconds if part == parts else None)

    def _work(self, part: float, whole) -> bool:
        """Work every live block that has something to do once, in the order of signals, and put
        what it makes on the wires; whether any made something else. Stations and PIDs put out
        an amount for each step: they wait for the `whole` of it (None: not its end yet)."""
        turn, changed, done = self.plant.turn, False, set()
        now = self._due | (self._going if part else set()) | (self._moving() if whole else set())
        queue = [(turn[number], number) for number in now]
        heapq.heapify(queue)
        while queue:
            number = heapq.heappop(queue)[1]
            runs = self.live[number]
            if number in done or whole is None and (number in self._stations or runs and runs.whole_steps):
                continue
            done.add(number)
            self._due.discard(number)
            if self._make(number, runs, whole if number in self._stations or runs and runs.whole_steps else part):
                changed = True
                self._follow()
                for woken in self._due - done - now:
                    now.add(woken)
                    heapq.heappush(queue, (turn[woken], woken))
        return changed

    def _make(self, number: int, runs, seconds: float) -> bool:
        """Work one of them; whether it puts out something else than before."""
        block, values, changed = self.plant.worked[number], self.run.values, False
        if isinstance(runs, control_blocks.Control):
            made = runs.step(lb.read(block, values), _setting(block, self.changed.get(_key(block), {}),
                                                              self.plant.taken[number], values), seconds)
            (self._going.add if runs.moving else self._going.discard)(number)
            for signal, value in _on_wires(block, made):
                if not _same(self.run.made(signal), value):
                    self.run.at(self.run.now, signal, value)
                    changed = True
            return changed
        for signal, value in (runs.step(block, values, seconds) if runs else _converted(block, values)).items():
            if signal in self.held or _same(values[signal], value):
                continue
            self.run.hold(signal, value)
            changed = True
        if changed:
            self._due.add(number)               # a station may take more than one turn to settle
        return changed

    def _settle(self) -> None:
        """Follow an action through, no time passing."""
        self._follow()
        for _round in range(_ROUNDS):
            if not self._due or not self._work(0.0, 0.0):
                break

    # ── a block and its settings ──────────────────────────────────────────
    def _block(self, signals: tuple, code: str):
        """(number here or None, number in the network or None) of the block of that code
        that puts one of the signals out."""
        for signal in signals:
            number = self.plant.makes.get(signal)
            if number is not None and self.plant.worked[number].code == code:
                return number, None
            at = self.net.maker.get(signal)
            if at is not None and self.net.blocks[at].code == code:
                return None, at
        return None, None

    def can_set(self, signals: tuple, code: str) -> bool:
        """Whether a setting of that block can be given another value here: not of a device
        block, which is opened into what is inside it, nor of one nobody has written down."""
        number, at = self._block(signals, code)
        return number is not None or at is not None and lb.kind(self.net.blocks[at]) != "opaque"

    def settings_of(self, signals: tuple, code: str) -> dict:
        """{parameter number: value} the user has given that block."""
        number, at = self._block(signals, code)
        block = self.plant.worked[number] if number is not None else None if at is None else self.net.blocks[at]
        return {} if block is None else self.changed.get(_key(block), {})

    def _fit(self, at: int) -> None:
        """Give a block of the network the settings it has now."""
        block = self.plant.fitted(at, self.run.values, self.changed.get(_key(self.net.blocks[at]), {}))
        if block.par != self.net.blocks[at].par:
            self.net.blocks[at] = block
            self.run.rework(signal for _pin, signal in block.outs)

    def set_setting(self, signals: tuple, code: str, parameter: str, value: str) -> bool:
        """Give a setting of a block another value on the bench; False where it cannot be."""
        if not self.can_set(signals, code):
            return False
        self.mark = len(self.run.changes)
        self._seen = self.mark
        number, at = self._block(signals, code)
        block = self.plant.worked[number] if number is not None else self.net.blocks[at]
        self.changed.setdefault(_key(block), {})[parameter] = value
        if number is None:
            self._fit(at)
        else:
            runs = self._live(number)
            if number in self._stations:
                runs.sim.set_params_by_no({parameter: value})
            self._due.add(number)
        self._settle()
        return True

    def restore(self, signals: tuple, code: str) -> None:
        """Give a block back the settings the design has."""
        number, at = self._block(signals, code)
        block = self.plant.worked[number] if number is not None else None if at is None else self.net.blocks[at]
        if block is None or self.changed.pop(_key(block), None) is None:
            return
        self.mark = len(self.run.changes)
        self._seen = self.mark
        if number is None:
            self._fit(at)
        else:
            if number in self._stations:        # a station begins again with those of the design
                del self.live[number]
                self._live(number)
            self._due.add(number)
        self._settle()

    def missing(self, signals: tuple, code: str):
        """What nothing states of the inputs and settings of a station or a control function,
        by name; None where it is neither, or nothing has reached it."""
        number, _at = self._block(signals, code)
        runs = None if number is None else self.live.get(number)
        if runs is None:
            return None
        if number in self._stations:
            values = self.run.values
            return tuple(runs.ins.get(pin, str(pin)) for pin, signal, _inverted in
                         self.plant.worked[number].ins if values[signal] is None)
        return tuple(block_info.called(code, where) for where in runs.missing)

    def from_nought(self, signals: tuple, code: str) -> bool:
        """Whether a station or an integral set out from 0 because nothing states where its output stood."""
        number, _at = self._block(signals, code)
        runs = self.live.get(number)
        return runs is not None and (not runs.found if number in self._stations else getattr(runs, "started", False))

    def found(self, number: int) -> bool:
        """Whether a station at work goes on from what was recorded of it."""
        return number in self._stations and self.live[number].found

    def start_at(self, signals: tuple, code: str, output: float) -> bool:
        """Have the output of a station or an integral stand at a figure, to go on from there."""
        number, _at = self._block(signals, code)
        if number is None:
            return False
        self.mark = len(self.run.changes)
        self._seen = self.mark
        runs = self._live(number)
        if number in self._stations:
            self._make(number, runs, 0.0)
            runs.sim.warm_start(output)
        elif control_blocks.can_start(code):
            runs.start(output)
        else:
            return False
        self._due.add(number)
        self._settle()
        return True

    def positions(self) -> list:
        """[(the signal a station is told the position by, the signal of the output it gives its
        drive)] of those that are at work here."""
        out = []
        for number in sorted(self._stations):
            block, runs = self.plant.worked[number], self.live[number]
            told = next((s for pin, s, _inverted in block.ins if runs.ins.get(pin) == "POS"), None)
            given = next((s for pin, s in block.outs if runs.outs.get(pin) == "MV"), None)
            if told is not None and given is not None:
                out.append((told, given))
        return out

    def register(self, db: str, address: str):
        """(name, figure) of a signal a setting of that controller is taken from."""
        signal = self.signal(db, 0, address)
        return ("", None) if signal is None else (self.plant.net.name(signal), self.run.values[signal])

    def moved(self) -> list:
        """[(signal, what it was, what it is)] of what the last action changed, in the order it
        moved; only signals a sheet draws."""
        first: dict = {}
        for change in self.run.changes[self.mark:]:
            first.setdefault(change.signal, change.old)
        keys = self.plant.net.keys
        return [(s, old, self.run.values[s]) for s, old in first.items()
                if self.run.values[s] != old and keys[s][2][:1] not in ("~", "")]

    def name(self, signal: int) -> str:
        return self.plant.net.name(signal) or self.plant.net.keys[signal][2]

    def where(self, signal: int):
        """(database, sheet, net) of the sheet that makes the signal; None when none draws it."""
        net = self.plant.net
        dbi, sheet, label = net.keys[signal]
        made = net.maker.get(signal)
        if made is not None:
            dbi, sheet = net.blocks[made].sheet
        if sheet <= 0 or "+" in label:
            return None
        return net.dbs[dbi], sheet, label

    def sheet_label(self, signal: int) -> str:
        return self.plant.net.sheet_label(signal)
