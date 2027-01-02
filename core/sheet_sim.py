"""core/sheet_sim.py -- the logic tried by hand on its own sheets (ui/logic_sheet.py, Simulate).

The user sets a signal to 1, to 0 or to a figure and sees what the logic makes of it, on the
sheet shown and on every other: it is the whole plant's network that runs (core/logic_net.py
through core/logic_sim.py), so what one controller hands another is followed. This is what
T_Designer_Lite's sheet simulation does on the sheets of one file.

As there, what nothing states is taken to stand: a contact, a button or a measurement's
alarm that comes from outside the logic is 0 (what says a controller or the network is
sound says that it is). A figure that comes from outside stays unknown until it is typed.
So this is a bench to try the logic on, not the state of the plant: core/proposal.py, which
starts from a plant at rest and says "not known" where that does not tell, is the one to
judge a proposal with.

The device blocks (motors, valves, breakers) are opened by core/logic_devices.py. What the
plant does about a command is not in the logic: a stop command moves no contact.

Two kinds of block are worked out here, on the bench only: an operator station (MV, SV, ...)
by the vendor's own instruction body (ui/dcs_logic/def_sim.py, DEF/), which takes over from
the part of it the network opens, and a register turned into signals or back, which the
network leaves unknown. Such a block
is *live* once something the user did reaches it; from then on an input of it that nothing
states is 0, and a limit that nothing states does not limit. A block nobody has written down
(a PID) gives "not known".

A setting can be given another value for the bench (`set_setting`); the design databases are
never written. Qt-free.
"""
from __future__ import annotations

import copy
import math
import os
import threading
from dataclasses import replace

from core import block_info, logic_blocks as lb, logic_devices, logic_net, logic_sim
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
_NO_LIMIT = 1e9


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
        self.sim.set_params_by_no(par)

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
        made = sim.step()
        return {signal: _tidy(made[self.outs.get(pin)]) for pin, signal in block.outs
                if self.outs.get(pin) in made}


def _tidy(value: float):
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
        self.net = _opened(raw)
        self.place = logic_sim.order(self.net)
        self._kinds: dict = {}
        self.start = self._rest()
        # The blocks worked out here and not in the network: as the design has them.
        self.worked = [b for b in raw.blocks
                       if block_info.how(b) in (block_info.STATION, block_info.CONVERT)]
        self.reads: dict = {}                   # signal -> which of them read it
        self.makes: dict = {}                   # signal -> which of them puts it out
        for number, block in enumerate(self.worked):
            for _pin, signal, _inverted in block.ins:
                self.reads.setdefault(signal, []).append(number)
            for _pin, signal in block.outs:
                self.makes[signal] = number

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

    def _rest(self) -> logic_sim.Rest:
        net = self.net
        outside = []                        # what no block works out: the plant, a screen, a dead end
        for signal in range(len(net.keys)):
            made = net.maker.get(signal)
            if made is not None and lb.kind(net.blocks[made]) not in ("plant", "terminal", "opaque", "button"):
                continue
            if self.is_on_off(signal):
                name = net.name(signal) if net.keys[signal][2][:1] != "~" else ""
                outside.append((signal, next((v for form, v in _SOUND if name and form.search(name)), 0)))
        rest = logic_sim.fill(net, logic_sim.rest(net, {}), outside)
        # What is left hangs on a figure nobody gave, or goes round: an alarm or a comparison,
        # then a memory nothing has set or reset. Neither stands.
        for kinds in (("compare", "apart", "alarm"), ("latch_",)):
            left = sorted((self.place[number], signal) for number, block in enumerate(net.blocks)
                          if lb.kind(block).startswith(kinds) for _pin, signal in block.outs
                          if rest.values[signal] is None and self.is_on_off(signal))
            rest = logic_sim.fill(net, rest, [(signal, 0) for _place, signal in left])
        # A few were given 0 before what they hang on was known: let them say what they are,
        # and give what that sets going the time to end.
        run = logic_sim.Run(net, rest, self.place)
        run.rework(signal for signal, _kept, _logic in rest.clashes)
        run.until(_SETTLES)
        return logic_sim.Rest(run.values, frozenset(), [])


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


class Bench:
    """One sheet simulation: the signals as they stand, what the user holds, and the time."""

    def __init__(self, folder: str, report=None):
        key = os.path.normcase(os.path.abspath(folder))
        with _MAKING:
            raw = logic_net.open_net(folder, report)
            held = _PLANTS.get(key)
            if held is None or held[0] is not raw:
                held = _PLANTS[key] = (raw, _Plant(folder, report))
        self.folder = folder
        self.plant = held[1]
        self.reset()

    def reset(self) -> None:
        """Every signal back to the logic, every setting as designed, the time to 0."""
        plant = self.plant
        self.net = copy.copy(plant.net)
        self.net.blocks = list(plant.net.blocks)        # a changed setting replaces one of them
        self.run = logic_sim.Run(self.net, plant.start, plant.place)
        self.held: dict = {}                # signal -> what the user holds it at
        self._was: dict = {}                # signal -> what it was when the user first clicked it
        self.changed: dict = {}             # block (its outputs) -> {parameter number: value}
        self.live: dict = {}                # number of a block worked here -> its _Station, or None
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
        self.mark = len(self.run.changes)
        self._seen = self.mark
        self.run.let_go(signal)
        self.held[signal] = value
        self.run.at(self.run.now, signal, value, hold=True, forced=True)
        self._wake((signal,))
        self._settle()

    def let_go(self, signal: int) -> None:
        self.mark = len(self.run.changes)
        self._seen = self.mark
        if self.held.pop(signal, None) is not None:
            self.run.let_go(signal)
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
        """The time of the next thing a timer, a pulse or a ramp has waiting; None when all stands."""
        due = self.run.next_due()
        if any(station and station.sim.timer_pending() for station in self.live.values()):
            due = self.now + _STEP if due is None else min(due, self.now + _STEP)
        return due

    def advance(self, seconds: float, anew: bool = True) -> None:
        """Let time pass; with `anew` off, what it changes adds to what moved() already tells."""
        if anew:
            self.mark = len(self.run.changes)
            self._seen = self.mark
        end = self.run.now + seconds
        if any(self.live.values()):                     # a station goes on step by step
            steps = min(max(math.ceil(seconds / _STEP - 1e-9), 1), _MOST_STEPS)
            each = seconds / steps
            for step in range(steps):
                self.run.until(end if step == steps - 1 else self.run.now + each)
                self._wake()
                self._work(each)
        else:
            self.run.until(end)
            self._settle()

    # ── what is worked here ───────────────────────────────────────────────
    def _wake(self, signals=()) -> None:
        """Make live every block worked here that reads something that has moved."""
        changes = self.run.changes
        moved = [*signals, *(change.signal for change in changes[self._seen:])]
        self._seen = len(changes)
        for signal in moved:
            for number in self.plant.reads.get(signal, ()):
                self._live(number)

    def _live(self, number: int):
        if number not in self.live:
            block = self.plant.worked[number]
            station = block.code in block_info.STATIONS
            self.live[number] = _Station(block, {**block.par, **self.changed.get(_key(block), {})}) \
                if station else None
        return self.live[number]

    def _work(self, seconds: float) -> bool:
        """Work every live block once and put what it makes on the wires."""
        values, changed = self.run.values, False
        for number, station in list(self.live.items()):
            block = self.plant.worked[number]
            made = station.step(block, values, seconds) if station else _converted(block, values)
            for signal, value in made.items():
                if signal in self.held or _same(values[signal], value):
                    continue
                self.run.let_go(signal)
                self.run.at(self.run.now, signal, value, hold=True)
                changed = True
        self.run.until(self.run.now)
        self._wake()
        return changed

    def _settle(self) -> None:
        """Follow an action through, no time passing."""
        self.run.until(self.run.now)
        self._wake()
        for _round in range(_ROUNDS):
            if not self._work(0.0):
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

    def set_setting(self, signals: tuple, code: str, parameter: str, value: str) -> bool:
        """Give a setting of a block another value on the bench; False where it cannot be."""
        if not self.can_set(signals, code):
            return False
        self.mark = len(self.run.changes)
        self._seen = self.mark
        number, at = self._block(signals, code)
        if number is not None:
            block = self.plant.worked[number]
            self.changed.setdefault(_key(block), {})[parameter] = value
            self._live(number).sim.set_params_by_no({parameter: value})
        else:
            block = self.net.blocks[at]
            self.changed.setdefault(_key(block), {})[parameter] = value
            self.net.blocks[at] = replace(block, par={**block.par, parameter: value})
            self.run.rework(signal for _pin, signal in block.outs)
        self._settle()
        return True

    def restore(self, signals: tuple, code: str) -> None:
        """Give a block back the settings the design has."""
        number, at = self._block(signals, code)
        if number is None and at is None:
            return
        self.mark = len(self.run.changes)
        self._seen = self.mark
        if number is not None:
            block = self.plant.worked[number]
            if self.changed.pop(_key(block), None) and self.live.pop(number, None):
                self._live(number)
        else:
            block = self.net.blocks[at]
            if self.changed.pop(_key(block), None):
                self.net.blocks[at] = self.plant.net.blocks[at]
                self.run.rework(signal for _pin, signal in block.outs)
        self._settle()

    def station(self, signals: tuple, code: str):
        """The names of the inputs the station of that block takes as 0 or as no limit,
        nothing stating them; None where there is no station or it is not live."""
        number, _at = self._block(signals, code)
        running = None if number is None else self.live.get(number)
        if running is None:
            return None
        values = self.run.values
        return tuple(running.ins.get(pin, str(pin)) for pin, signal, _inverted in
                     self.plant.worked[number].ins if values[signal] is None)

    def start_station(self, signals: tuple, code: str, output: float) -> bool:
        """Have a station's output stand at a figure, to go on from there."""
        number, _at = self._block(signals, code)
        if number is None or code not in block_info.STATIONS:
            return False
        self.mark = len(self.run.changes)
        self._seen = self.mark
        running = self._live(number)
        self._work(0.0)
        running.sim.warm_start(output)
        self._settle()
        return True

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
