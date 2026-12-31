"""core/logic_table.py — the DCS logic worked out once, in one file made to be looked up in.

The design databases of a DCS folder are drawings: 21 files, a million rows of them the
corners of lines. "What stops CEP A?" had to be read off them wire by wire at every
question. This module reads them once and writes what they say into one SQLite file of
the app's own, `dcs_logic_<content>.db` in CACHE_DIR, for DB Search and Data Brain alike:

    signal    every signal by number: its name, controller, sheet, and `same`, the signal
              it is a copy of (one contact is read on thirty sheets)
    effect    what a signal at 1, or at 0, brings about for certain, after how long and
              for how long; read the other way round, what brings a signal about
    device    the motors, valves and breakers by KKS tag, `pin` their inputs and outputs,
              `contact` what the plant's contacts read once one has stopped, or is open
    tag       the signals of every other block that carries a KKS tag: a measurement, an
              alarm, a button on the operator's screen
    code      each device command as one binary number, a bit for every case of its inputs
    bound     the limits that stand on a measurement, also through a curve
    part      the network as number arrays (core/logic_gates.py), to work out a new "what if"
    setting   the parameters of the blocks: limits, delays, curves

No guessing in it: a block that is not worked out here (core/logic_blocks.py says which are)
gives "not known", and an effect stands here only when it follows whatever the rest of the
plant does. The file is the app's to make and to remake; the design databases are only read.

The file is known by the content of the folder, not by its path: copied to app_data/cache on
another machine it serves the same databases wherever they lie, and the file of another
revision is never taken for this one's. Qt-free.
"""
from __future__ import annotations

import contextlib
import glob
import hashlib
import json
import os
import re
import sqlite3
import time
from array import array
from collections import Counter, defaultdict
from dataclasses import replace

import logic_query as lq
import paths
from core import dcs_follow, dcs_links, logic_blocks as lb, logic_devices, logic_gates, logic_net, logic_sim
from core.logic_conditions import All, Any, Conditions, Is, Some, cases, opposite, signals
from core.logic_limits import alarm_pins, curve_input, limits, never
from core.logic_net import _GLOBAL, ANY, Block
from ui.dcs_logic import dbreader

VERSION = 9                          # raise when what the file holds, or a rule behind it, changes
_PREFIX = "dcs_logic_"
_PASSES = ("pass", "point")          # blocks whose output is their input, under another name
_HANDS_ON = (*_PASSES, "alarm")      # an alarm too, beside its levels: the operator knows the
                                     # measurement by the name on that output
_NO_UNIT = {"", "0", "-", "Unit"}
# What an unnamed signal is called by the pin it feeds: "CEP A START INHIBIT".
_PIN_WORDS = {"to_auto": "TO AUTO", "to_manual": "TO MANUAL", "lock": "LOCK", "auto_start": "AUTO START",
              "start_anyway": "START OVERRIDE", "start_inhibit": "START INHIBIT",
              "link_start_inhibit": "LINK START INHIBIT", "auto_stop": "AUTO STOP",
              "forced_stop": "FORCED STOP", "stop_inhibit": "STOP INHIBIT",
              "link_stop_inhibit": "LINK STOP INHIBIT", "outside_stop": "OUTSIDE STOP",
              "local": "LOCAL", "racked_out": "RACKED OUT", "fail": "ELEC FAIL", "running": "RUNNING",
              "stopped": "STOPPED", "auto_open": "AUTO OPEN", "forced_open": "FORCED OPEN",
              "open_inhibit": "OPEN INHIBIT", "auto_close": "AUTO CLOSE", "forced_close": "FORCED CLOSE",
              "close_inhibit": "CLOSE INHIBIT", "over_torque": "OVER TORQUE", "opened": "OPENED",
              "closed": "CLOSED", "inhibit": "INHIBIT", "trip_reset": "TRIP RESET"}
# The letters of a contact or a register say whether it is on or off; [JKLX] and MD are the AVR's.
_ON_OFF = re.compile(r"(?:[BD][A-Z]|AQ|[JKLX][IO]|JX|MD)\d{4}$")
_OWN, _CROWD = 2, 15                 # a name this few signals share is good enough; this many, no name at all
_ASIDE = re.compile(r"\s*\([^()]*\)")  # "MFT (BMS CTLR A)" is MFT, sent to one of its readers
BAD = re.compile(r"[A-Z]Q\d{4}$")    # the register that says a measurement or a contact is bad
POINT = re.compile(r"[ABDKL]I\d{4}$")       # a terminal of the controller: what the plant sends it
IDLE = re.compile(r"SPARE|\(?NOT USED\b")   # how the design calls what stands for nothing
# Whether a measurement, a contact, the controllers and the network between them are sound, where a
# contact, a terminal or a status word from outside this logic says so: by the name alone.
_SOUND = ((re.compile(r"\bQB$"), 0), (re.compile(r"-NET\b.*\bFAIL"), 0),
          (re.compile(r"(?:-NET NORMAL|\bCTLR NORM(?: \d)?)$"), 1))
_WORD = re.compile(r"[A-Z0-9]+")
_KIND_WORDS = {"VLV", "MOV", "SOV", "DMPR", "MOT", "PP"}
_BUTTON_PIN = re.compile(r"(\d+) PB ON$")
_KKS = re.compile(r"\d0[A-Z]{3}\d\d[A-Z]{2}\d{3}")
_LEVEL_WORDS = {("high", 1): ("HI",), ("high", 2): ("HI HI", "HI"), ("high", 3): ("HI HI HI", "HI HI", "HI"),
                ("low", 1): ("LO",), ("low", 2): ("LO", "LO LO"), ("low", 3): ("LO", "LO LO", "LO LO LO")}


# ── which file belongs to a folder ───────────────────────────────────────────

def _stamp(dbs: list) -> str:
    """The files as they lie there: enough to tell that nothing changed since last time."""
    facts = [[os.path.normcase(os.path.abspath(db)), os.path.getsize(db), int(os.path.getmtime(db))]
             for db in dbs]
    return hashlib.sha1(json.dumps(facts).encode("utf-8")).hexdigest()


def _fingerprint(dbs: list) -> str:
    """The files by what is in them, wherever they lie: half a second for 213 MB."""
    whole = hashlib.sha1()
    for db in dbs:
        whole.update(os.path.basename(db).lower().encode("utf-8"))
        with open(db, "rb") as f:
            for piece in iter(lambda: f.read(1 << 20), b""):
                whole.update(piece)
    return whole.hexdigest()


def _connect(path: str, write: bool = False) -> sqlite3.Connection:
    mode = "rw" if write else "ro"
    return sqlite3.connect("file:%s?mode=%s" % (path.replace("\\", "/").replace("?", "%3f").replace("#", "%23"), mode),
                           uri=True, check_same_thread=False, timeout=10)


def _facts(path: str) -> dict:
    """The `meta` rows of a file; {} when it is not one of these, or of another version."""
    try:
        with contextlib.closing(_connect(path)) as con:
            facts = dict(con.execute("SELECT name, value FROM meta"))
            facts["seen"] = {row[0] for row in con.execute("SELECT stamp FROM seen")}
    except sqlite3.Error:
        return {}
    return facts if facts.get("version") == str(VERSION) else {}


def ready(folder: str) -> str:
    """The file made for this DCS folder, "" when there is none yet. Quick: a folder seen
    before is told by the size and time of its files, and only a new one is read through."""
    dbs = lq._dcs_dbs(folder)
    stamp = _stamp(dbs)
    held = {path: _facts(path) for path in glob.glob(os.path.join(paths.CACHE_DIR, _PREFIX + "*.db"))}
    for path, facts in held.items():
        if stamp in facts.get("seen", ()):
            return path
    if not any(held.values()):
        return ""
    mark = _fingerprint(dbs)
    for path, facts in held.items():
        if facts.get("fingerprint") == mark:
            with contextlib.suppress(sqlite3.Error), contextlib.closing(_connect(path, write=True)) as con, con:
                con.execute("INSERT OR IGNORE INTO seen VALUES (?)", (stamp,))
            return path
    return ""


def make(folder: str, report=None) -> str:
    """The file for this DCS folder, made now when there is none. `report` gets a line of
    progress now and then."""
    report = report or (lambda _text: None)
    path = ready(folder)
    if path:
        return path
    dbs = lq._dcs_dbs(folder)
    began = time.time()
    _sweep()
    mark = _fingerprint(dbs)
    maker = _Maker(logic_net.open_net(folder, report), report)
    path = os.path.join(paths.CACHE_DIR, "%s%s.db" % (_PREFIX, mark[:12]))
    fresh = "%s.%d.tmp" % (path, os.getpid())
    with contextlib.suppress(OSError):
        os.remove(fresh)
    try:
        maker.write(fresh)
        with contextlib.closing(sqlite3.connect(fresh)) as con, con:
            con.executemany("INSERT INTO meta VALUES (?, ?)", [
                ("version", str(VERSION)), ("fingerprint", mark),
                ("files", json.dumps([os.path.basename(db) for db in dbs])),
                ("project", _project(dbs)), ("made", time.strftime("%Y-%m-%d %H:%M")),
                ("seconds", "%.0f" % (time.time() - began))])
            con.execute("INSERT INTO seen VALUES (?)", (_stamp(dbs),))
        try:
            os.replace(fresh, path)
        except PermissionError:              # another program made it meanwhile, and reads it
            if not _facts(path):
                raise
    finally:
        with contextlib.suppress(OSError):
            os.remove(fresh)
    return path


def _sweep() -> None:
    """Remove what a making cut short left behind, some 50 MB each; one under way is younger."""
    for path in glob.glob(os.path.join(paths.CACHE_DIR, _PREFIX + "*.tmp")):
        with contextlib.suppress(OSError):
            if time.time() - os.path.getmtime(path) > 3600:
                os.remove(path)


def _project(dbs: list) -> str:
    for db in dbs:
        with contextlib.suppress(Exception):
            name = dbreader.db_meta(db).get("projname")
            if name:
                return name
    return ""


# ── making it ────────────────────────────────────────────────────────────────

class _Maker:
    """The network of core/logic_net.py as numbers, with the device blocks opened and
    every copy of a signal put down to the signal it copies."""

    def __init__(self, net, report):
        self.net, self.report = net, report
        self.keys = list(net.keys)
        self.names = [net.name(s) for s in range(len(net.keys))]
        self.devices: list = []              # (block, {pin name: (signal, inverted)}, {output name: signal})
        self.screens: list = []              # the sequences, selectors and stations
        self.pushes: list = []               # the buttons inside all of these
        self.unwired: set = set()            # the alarms no wire takes on, given a signal here
        report("Opening the control blocks")
        self.blocks = [self._with_alarms(block) for block in net.blocks]
        blocks = self._opened()
        self.nought = self._signal((0, 0, ""))       # what a pin left open reads
        self.unknown = self._signal((0, 0, ""))
        self._add_aliases()
        self.same = self._copies(blocks)
        report("Numbering the logic")
        self.rows, self.made_on = [], {}
        self._number(blocks)
        self.gates = self._gates()
        self.logic = self._which_are_logic()
        self._bases()
        self.called = self._best_names()
        self._name_contacts()

    def _signal(self, key: tuple, name: str = "") -> int:
        self.keys.append(key)
        self.names.append(name)
        return len(self.keys) - 1

    def _leads_to(self, block) -> str:
        """A net of the block's own sheet: the address of what is inside it, which has none."""
        ends = [s for _pin, s in block.outs] + [s for _pin, s, _turned in block.ins]
        return next((net for dbi, _sheet, net in map(self.net.keys.__getitem__, ends) if dbi == block.sheet[0]), "")

    def _with_alarms(self, block) -> Block:
        """The block with a signal also for each alarm that only the operator's screen shows: a
        level, or a contact with its title, that no wire takes on into the logic."""
        what, wired = lb.kind(block), {pin for pin, _signal in block.outs}
        pins = [lb._value_pin(block)] if what == "point" else alarm_pins(block) if what == "alarm" else ()
        title = " ".join(str(block.par.get("2", "")).split()) if what == "point" else ""     # a level has its own
        title = "" if IDLE.match(title) else title
        there = (*block.sheet, self._leads_to(block))
        made = [(pin, self._signal(there, title)) for pin in pins if pin not in wired]
        self.unwired.update(s for _pin, s in made)
        return replace(block, outs=tuple(sorted((*block.outs, *made))))

    # ── the device blocks ──
    def _opened(self) -> list:
        out = []
        for block in self.blocks:
            if logic_devices.opens(block):
                out += self._open(block)
            else:
                out.append(block)
        return out

    def _open(self, block) -> list:
        """The gates inside such a block."""
        inside: dict = {}
        called, there = logic_devices.title(block), (*block.sheet, self._leads_to(block))

        def signal(name: str) -> int:
            if name and name in inside:
                return inside[name]
            pushed = name.startswith("push_")
            made = self._signal(there, "%s %s%s" % (
                called, logic_devices.button(block, name), logic_devices.PUSHED) if pushed else "")
            if name:
                inside[name] = made
            if pushed:
                self.pushes.append(made)
            return made

        gates = logic_devices.opened(block, signal)
        left = logic_devices.left_unknown(block)
        if block.symbol in logic_devices.DEVICES:
            self._note_device(block, called)
        else:
            self.screens.append(block)
        return gates + ([Block("", block.sheet, (), left, {})] if left else [])

    def _note_device(self, block, called: str) -> None:
        spec = logic_devices.DEVICES[block.symbol]
        pins, outs = {v: k for k, v in spec.pins.items()}, dict(block.outs)
        self.devices.append((block, {pins[p]: (s, bool(neg)) for p, s, neg in block.ins if p in pins},
                             {pins[p]: s for p, s in outs.items() if p in pins}))
        for pin, s in outs.items():
            word = logic_devices.OUTPUTS.get(pins.get(pin))
            if word and not self.names[s]:
                self.names[s] = "%s %s" % (called, word)

    # ── copies ──
    def _add_aliases(self) -> None:
        """A register or a contact as the controller that receives it writes it is a signal
        here too, a copy of the one that is sent: also where a block for the contact stands
        on the receiver's own sheet and seems to make it."""
        self.aliases = {}
        for key, signal in self.net.alias.items():
            own = self.net.index.get(key)
            own = self._signal(key) if own is None else own
            if own != signal:
                self.aliases[own] = signal

    def _copies(self, blocks: list) -> list:
        """For each signal the one it is a copy of, itself when it is nobody's. What a PLC
        sends over Modbus is drawn as two blocks that read each other: one of them stands
        for both. So does a measurement that comes as a count and is scaled under one name.
        What BPS_A and BPS_B both send comes by a register here and by a contact there, each
        with an ANY block of its own; they are one signal."""
        source, made = self._one_instrument(blocks), set()
        for block in blocks:
            passes = bool(block.outs) and lb.kind(block) in _HANDS_ON
            first = lb._value_pin(block) if passes else None
            for pin, signal in block.outs:
                if signal in made:
                    continue
                made.add(signal)
                if passes and pin == first:
                    feed = next(((s, neg) for p, s, neg in block.ins if p == 1), None)
                    if feed and not feed[1]:
                        source[signal] = feed[0]
        joined = [(block.outs[0][1], block.ins) for block in blocks if block.code == ANY]
        while True:
            same, first, before = self._first_of(source), {}, len(source)
            for signal, ins in joined:
                if signal not in source:
                    sent = frozenset(same[s] for _pin, s, _turned in ins)
                    one = next(iter(sent)) if len(sent) == 1 else first.setdefault(sent, signal)
                    if one != signal:
                        source[signal] = one
            if len(source) == before:
                return same

    def _one_instrument(self, blocks: list) -> dict:
        """{point: the first point that says the same of itself}: a transmitter or a contact
        wired to two controllers is one signal, beside what another controller sends
        (`aliases`). The tag and the name are not enough: what comes over Modbus is called
        "MODBUS ADDRESS", and CWP-1 and IDF B have their vibration under one tag there, at
        addresses and in ranges of their own."""
        source, points = dict(self.aliases), {}
        for block in blocks:
            if block.code in dcs_links.INPUTS and block.outs:
                signal, tag = block.outs[0][1], _plain_tag(block.par.get("3", ""))
                if signal not in source and _KKS.match(tag):
                    said = block.code, tag, *(" ".join(block.par.get(slot, "").split()) for slot in "457")
                    if points.setdefault(said, signal) != signal:
                        source[signal] = points[said]
        return source

    def _first_of(self, source: dict) -> list:
        """For each signal the one at the end of its chain of copies; of a ring, the lowest."""
        same = list(range(len(self.keys)))
        for signal in source:
            at, chain = signal, [signal]
            while at in source and source[at] not in chain:
                at = source[at]
                chain.append(at)
            same[signal] = min(chain[chain.index(source[at]):]) if at in source else at
        return same

    # ── numbers ──
    def _number(self, blocks: list) -> None:
        """Each block as a row (kind, code, inputs, outputs, delay, block), its inputs put
        down to what they copy; a block that only copies leaves none."""
        for block in blocks:
            outs = [(p, s) for p, s in block.outs if self.same[s] == s and s not in self.made_on]
            for _pin, s in block.outs:
                self.made_on.setdefault(s, block.sheet)
            if not outs:
                continue
            first, what = lb._value_pin(block), lb.kind(block)
            outs.sort(key=lambda out: out[0] != first)
            ins = [(p, 2 * self.same[s] + bool(neg)) for p, s, neg in block.ins]
            if what == "alarm" and outs[0][0] == first and (1, 2 * outs[0][1]) in ins:
                outs = outs[1:]              # it reads what it hands on: made outside
                if not outs:
                    continue
            kind = logic_gates.KINDS.get(what, logic_gates.STILL)
            if what in (*_PASSES, "not"):
                feed = next((read for p, read in ins if p == 1), ins[0][1] if ins else None)
                if feed is not None and outs[0][0] == first and feed >> 1 != outs[0][1]:
                    kind, ins = logic_gates.AND, [(1, feed ^ (what == "not"))]
            elif outs[0][0] != first and what != "alarm" or what == "xor" and len(ins) != 2:
                kind = logic_gates.STILL     # an alarm has its levels, whether its value is used or not
            elif what.startswith("latch_"):
                ins = self._pins(ins, (1, 2), self.nought)
            elif what == "transfer":
                ins = self._pins(ins, lb._TRANSFERS[block.code], self.unknown)
            elif kind in logic_gates.TIMERS:
                ins = self._pins(ins, (1, 2) if block.code in lb._TIME_ON_PIN else (1,), self.unknown)
            self.rows.append((kind, block.code, ins, outs, self._wait(block), block))

    @staticmethod
    def _pins(ins: list, wanted: tuple, open_pin: int) -> list:
        """The inputs in the order Gates reads them, a pin left open among them."""
        wired = dict(ins)
        return [(p, wired.get(p, 2 * open_pin)) for p in wanted]

    @staticmethod
    def _wait(block) -> float:
        if lb.kind(block) == "dead_time":
            return (lb.dead_time(block) or (0.0, logic_gates.NO_TIME))[1]
        if block.code not in lb.TIMERS:
            return 0.0
        if block.code in lb._TIME_ON_PIN:
            return -1.0
        wait = lb.delay(block, {})
        return logic_gates.NO_TIME if wait is None else wait

    def _gates(self) -> logic_gates.Gates:
        count = len(self.keys)
        codes = sorted({row[1] for row in self.rows})
        at = {code: i for i, code in enumerate(codes)}
        a = {name: array(code) for name, code in logic_gates._ARRAYS.items()}
        a["in_at"].append(0)
        a["out_at"].append(0)
        maker, reads = array("i", [-1]) * count, defaultdict(list)
        for number, (kind, code, ins, outs, wait, _block) in enumerate(self.rows):
            a["kind"].append(kind)
            a["code"].append(at[code])
            a["wait"].append(wait)
            for pin, read in ins:
                a["ins"].append(read)
                a["in_pin"].append(pin)
            a["in_at"].append(len(a["ins"]))
            for pin, signal in outs:
                a["outs"].append(signal)
                a["out_pin"].append(pin)
                maker[signal] = number
            a["out_at"].append(len(a["outs"]))
            for signal in {read >> 1 for _pin, read in ins}:
                reads[signal].append(number)
        a["maker"], a["same"] = maker, array("i", self.same)
        for signal in range(count):
            a["read_at"].append(len(a["readers"]))
            a["readers"].extend(reads.get(signal, ()))
        a["read_at"].append(len(a["readers"]))
        a["place"] = array("i", logic_sim.order(_Flow(self.rows, reads)))
        return logic_gates.Gates(a, codes, [None] * count, lambda number: self.rows[number][5].par)

    # ── which signals are on or off, and which are figures ──
    def _which_are_logic(self) -> bytearray:
        """1 for a signal that is on or off: by what makes it or reads it, and by the letters
        of a contact or a register, which may have no gate at either end. A transfer passes
        either sort on, so what it joins is of one sort."""
        logic, joined = bytearray(len(self.keys)), defaultdict(list)
        for signal, (_dbi, _sheet, net) in enumerate(self.keys):
            if _ON_OFF.match(net):
                logic[self.same[signal]] = 1
        for kind, _code, ins, outs, _wait, block in self.rows:
            what, switch = lb.kind(block), lb.switch_pin(block)
            for pin, read in ins:
                if pin == switch:
                    logic[read >> 1] = 1
            if kind in logic_gates.LOGIC or kind in logic_gates.TIMERS and what != "dead_time":
                logic[outs[0][1]] = 1
                for _pin, read in ins if kind in logic_gates.LOGIC else ins[:1]:
                    logic[read >> 1] = 1
            elif kind == logic_gates.PICK or what in ("any", "dead_time"):
                for _pin, read in ins[1:] if kind == logic_gates.PICK else ins:
                    joined[read >> 1].append(outs[0][1])
                    joined[outs[0][1]].append(read >> 1)
            elif lb.on_or_off(block):
                logic[outs[0][1]] = 1
            elif what in ("alarm", "point", "select", "plant"):
                first = lb._value_pin(block)
                for pin, signal in outs:
                    if pin != first:
                        logic[signal] = 1
        for signal in self.pushes:
            logic[signal] = 1
        waiting = [s for s in joined if logic[s]]
        while waiting:
            for other in joined[waiting.pop()]:
                if not logic[other]:
                    logic[other] = 1
                    waiting.append(other)
        logic[self.unknown] = logic[self.nought] = 0
        return logic

    # ── names ──
    def _best_names(self) -> list:
        """What each signal is called here: its own name or, when it has none, the one most
        of its copies bear. But a contact is "VLV CLS" on its valve's own sheet and "CEP A
        OTL VLV CLS" where it is read, so a name more signals go by than this one has copies
        of that name gives way to one that says the same and more, and what a crowd is called
        ("MODBUS ADDRESS") to any other. MFT stays MFT: fifty of its copies say so.
        A signal with no name at all goes by the device pin it feeds, or by the alarm, the
        button or the station it comes out of."""
        bearers, known = defaultdict(set), defaultdict(Counter)
        for signal, made in enumerate(self.same):
            if self.names[signal]:
                bearers[self.names[signal]].add(made)
                known[made][self.names[signal]] += 1
        called = [""] * len(self.keys)
        for made, names in known.items():
            main = called[made] = self.names[made] or min(names, key=lambda n: (-names[n], len(bearers[n]), n))
            if len(bearers[main]) <= max(_OWN, names[main]) or len(names) == 1 or made in self.fixed:
                continue
            others = [n for n in names if len(bearers[n]) < len(bearers[main])]
            more = [n for n in others if _says(n, main) and _ASIDE.sub("", n) != _ASIDE.sub("", main) and (
                len(n.split()) > len(main.split()) or 4 * names[n] >= names[main])]
            more = more or (others if len(bearers[main]) > _CROWD else [])
            if more:
                called[made] = min(more, key=lambda n: (len(bearers[n]), -names[n], -len(n), n))
        for block, pins, _outs in self.devices:
            for pin, (signal, _inverted) in pins.items():
                word = _PIN_WORDS.get(pin)
                if word and not called[self.same[signal]]:
                    called[self.same[signal]] = "%s %s" % (logic_devices.title(block), word)
        for _kind, code, ins, outs, _wait, block in self.rows:
            if lb.kind(block) == "alarm":
                self._name_levels(block, dict(outs), called)
                for measured in [read >> 1 for pin, read in ins if pin == 1]:
                    called[measured] = called[measured] or logic_devices.title(block)
            elif code == ANY and not called[outs[0][1]]:
                called[outs[0][1]] = next((called[self.same[s]] for _p, s, _n in block.ins
                                           if called[self.same[s]]), "")
            if block.symbol.endswith("_TG") and logic_devices.title(block):
                for pin, signal in outs:
                    called[signal] = called[signal] or _faceplate_name(block, pin)
        for block in self.screens:
            for pin, signal in block.outs if logic_devices.title(block) else ():
                made = self.same[signal]
                called[made] = called[made] or _faceplate_name(block, pin)
        return called

    def _name_contacts(self) -> None:
        """A contact that opens when what its name says is so goes into a NOT of the same name:
        "IDF A FAN DE BRG X VIB HH TRIP" is 0 at the trip, and the logic and the operator's
        screen go by the NOT. That one keeps the name, the contact is called NOT it. Where the
        screen has a name of its own for the NOT, "POWER LOST" behind "POWER NORMAL", it is
        the NOT that is called otherwise. A switch for simulating may stand between the two."""
        titles, other = {self.same[s]: logic_devices.title(block) for block in self.blocks
                         if block.symbol.endswith("_TG") for s in self._on_screen(block)}, {}
        sent, every = defaultdict(set), sorted(set(self.same))
        for signal in every:
            if self.called[signal] and self._from_plant(signal):
                sent[self.called[signal]].add(signal)
        read = Conditions(self.gates, self.fixed, self.called.__getitem__)
        for out in every:
            name = self.called[out]
            when = read.when(out, most=2) if name in sent and out not in self.fixed else None
            if isinstance(when, Is) and not when.value and when.signal in sent[name]:
                title = titles.get(out, "")
                if set(title.split()) <= set(name.split()):
                    other[when.signal, name] = "NOT " + name
                else:
                    other[out, name] = title
        self.names = [other.get((made, name), name) for made, name in zip(self.same, self.names)]
        for (signal, _name), called in other.items():
            self.called[signal] = called

    def _from_plant(self, signal: int) -> bool:
        """Whether a signal is what a contact or a transmitter sends, and no logic of ours."""
        maker = self.gates.maker[signal]
        return bool(POINT.match(self.keys[signal][2])) if maker < 0 else \
            lb.kind(self.rows[maker][5]) in ("plant", "terminal")

    @staticmethod
    def _name_levels(block, outs: dict, called: list) -> None:
        table = (lb._FIXED.get(block.code) or lb._VARIABLE[block.code])[1]
        title = logic_devices.title(block)
        for side in ("high", "low"):
            pins = [pin for pin, level in table.items() if level[0] == side]
            for pin, word in zip(pins, _LEVEL_WORDS.get((side, len(pins)), ())):
                if title and pin in outs and not called[outs[pin]]:
                    called[outs[pin]] = "%s %s" % (title, word)

    # ── what holds whatever happens ──
    def _bases(self) -> None:
        """`fixed`: what the constants and the switches alone settle. `gates.base`: that, and
        nobody at a button, no measurement bad, every pulse over, the controllers and their
        network `sound`: one takes what another sends only while it is."""
        fixed, still = {self.nought: 0}, {}
        for kind, _code, ins, outs, _wait, block in self.rows:
            what, first = lb.kind(block), outs[0][1]
            if what in ("alarm", "compare"):
                fixed.update(dict.fromkeys(never(block), 0))
            if what == "const":
                fixed[first] = int(lb._one(block, what, {}, None))
            elif what == "setting":
                value = lb._one(block, what, {}, None)
                if value is not None:
                    fixed[first] = int(value) if self.logic[first] and value in (0, 1) else value
            elif kind in (logic_gates.AND, logic_gates.OR):
                reads = {read for _pin, read in ins}
                if not reads:
                    fixed[first] = int(kind == logic_gates.AND)
                elif any(read ^ 1 in reads for read in reads):      # X AND NOT X: "EVER OFF"
                    fixed[first] = int(kind == logic_gates.OR)
            elif kind in logic_gates.PULSES:
                still[first] = 0
            for signal in lb.quiet(block):
                if self.same[signal] == signal:
                    still[signal] = 0
        still.update(dict.fromkeys(self.pushes, 0))
        self.sound = {self.same[s]: 0 for s, (_dbi, _sheet, net) in enumerate(self.keys) if BAD.match(net)}
        self.sound.update((self.same[s], value) for s, name in enumerate(self.names) if name and self.logic[self.same[s]]
                          for said, value in _SOUND if said.search(name))
        still.update(self.sound)
        g = self.gates
        self.fixed = g.settled(fixed)
        for *_row, block in self.rows:       # a limit that comes over a wire may be out of reach too
            if lb.kind(block) in ("alarm", "compare"):
                fixed.update(dict.fromkeys(never(block, self._known(block)), 0))
        self.fixed = g.settled(fixed)
        g.base = [None] * len(self.keys)
        for signal, value in g.settled({**still, **self.fixed}).items():
            g.base[signal] = value

    def _known(self, block) -> dict:
        """{signal: value} of the inputs of a block that never move."""
        return {s: self.fixed[self.same[s]] for _pin, s, _turned in block.ins if self.same[s] in self.fixed}

    # ── on disk ──
    def write(self, path: str) -> None:
        with contextlib.closing(sqlite3.connect(path)) as con, con:
            con.execute("PRAGMA synchronous = OFF")         # a file that is only whole at the end
            con.executescript(_TABLES)
            self.report("Writing the signals")
            self._write_places(con)
            self._write_network(con)
            self._write_devices(con)
            self._write_tags(con)
            self._write_bounds(con)
            self._write_effects(con)
            con.executescript(_INDEXES)

    def _place(self, signal: int) -> tuple:
        """(controller, sheet) a signal is made on, or read on when nothing here makes it."""
        if signal in self.made_on:
            return self.made_on[signal]
        dbi, sheet, _net = self.keys[signal]
        if not sheet:                                       # a point or a register has none
            reader = next(iter(self.gates.read_by(self.same[signal])), None)
            if reader is not None and self.rows[reader][5].sheet[0] == dbi:
                sheet = self.rows[reader][5].sheet[1]
        return dbi, sheet

    def _write_places(self, con) -> None:
        dbs, twins = self.net.dbs, {}
        for block in self.net.blocks:
            if block.code == ANY:            # what two controllers both send: BPS_A and BPS_B
                sent = {self.keys[s][0] for _pin, s, _turned in block.ins}
                twins.update((one, other) for one in sent for other in sent if one != other)
        con.executemany("INSERT INTO controller VALUES (?, ?, ?, ?)", (
            (i, os.path.basename(db), dbreader.db_meta(db).get("cpuname") or "", twins.get(i))
            for i, db in enumerate(dbs)))
        shown = self._only_shown()
        places = [self._place(s) for s in range(len(self.keys))]
        con.executemany("INSERT INTO sheet VALUES (?, ?, ?)", (
            (dbi, sheet, dcs_follow.sheet_label(dbs[dbi], sheet)) for dbi, sheet in sorted(set(places)) if sheet))
        con.executemany("INSERT INTO signal VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (
            (s, self.names[s] or None, self.called[s] if self.called[s] != self.names[s] else None,
             places[s][0], places[s][1], self.keys[s][2], self.same[s],
             _SHOWN if self.same[s] in shown else self.logic[self.same[s]])
            for s in range(len(self.keys)) if s not in (self.nought, self.unknown)))

    def _only_shown(self) -> set:
        """What only the operator's screen has: an alarm level, or a contact with a title there,
        that no other block reads and no register or contact takes elsewhere."""
        shown, read = set(self.unwired), set()
        for block in self.blocks:
            what = lb.kind(block)
            if what == "alarm":
                shown.update(s for pin, s in block.outs if pin != lb._value_pin(block))
            shows = block.symbol.endswith("_TG") and (what == "point" or not block.outs)
            (shown if shows else read).update(s for _pin, s, _turned in block.ins)
        read.update(s for s, (_dbi, _sheet, net) in enumerate(self.keys)
                    if _GLOBAL.match(net) and net[1] not in "IQ" and s not in self.unwired)
        read = {self.same[s] for s in read}
        return {made for made in map(self.same.__getitem__, shown) if self.logic[made] and made not in read}

    def _write_network(self, con) -> None:
        body = {**self.gates.pack(),
                "codes": json.dumps(self.gates.codes).encode("ascii"),
                "base": _packed({s: v for s, v in enumerate(self.gates.base) if v is not None}),
                "fixed": _packed(self.fixed)}
        con.executemany("INSERT INTO part VALUES (?, ?)", body.items())
        con.executemany("INSERT INTO setting VALUES (?, ?)", (
            (number, json.dumps({k: v for k, v in row[5].par.items() if v != ""}, separators=(",", ":")))
            for number, row in enumerate(self.rows)
            if (row[0] in (logic_gates.OTHER, *logic_gates.TIMERS) or row[1] == lb._SWITCH) and row[5].par))

    def _write_devices(self, con) -> None:
        read = Conditions(self.gates, self.fixed, self.called.__getitem__)
        for number, (block, pins, outs) in enumerate(self.devices):
            spec = logic_devices.DEVICES[block.symbol]
            con.execute("INSERT INTO device VALUES (?, ?, ?, ?, ?, ?, ?)", (
                number, _plain_tag(block.par.get("1", "")), logic_devices.title(block), spec.kind,
                block.symbol.removesuffix("_TG"), *block.sheet))
            con.executemany("INSERT INTO pin VALUES (?, ?, ?, ?, 0)", (
                (number, name, self.same[s], int(turned)) for name, (s, turned) in pins.items()))
            con.executemany("INSERT INTO pin VALUES (?, ?, ?, 0, 1)", (
                (number, name, self.same[s]) for name, s in outs.items()))
            for name in dict(logic_devices.ROLES[spec.kind]):
                if name not in pins:
                    continue
                signal, turned = pins[name]
                item = read.when(signal)
                item = opposite(item) if turned else item
                order = signals(item)
                if order and len(order) <= _CODE_INPUTS:
                    con.execute("INSERT INTO code VALUES (?, ?, ?, ?)", (
                        number, name, json.dumps(order), "%0*x" % (max(1, 2 ** len(order) // 4), cases(item, order))))
        self._write_contacts(con, read)

    def _write_contacts(self, con, read) -> None:
        """What the contacts of a device read once it has stopped, runs, is open or is closed: the
        ones on its block, those of the plant that these are made of, since other logic reads
        them too, and what says the same to another controller (`_told_elsewhere`). `tells` is
        the state a contact is there for: CLSD at 0 is so of an open valve, and tells closed."""
        elsewhere = self._told_elsewhere()
        for number, (block, pins, _outs) in enumerate(self.devices):
            states = logic_devices.STATES[logic_devices.DEVICES[block.symbol].kind]
            for state in states:
                told = {}                    # {(signal, its value): the state it tells}
                for pin in sorted(states, key=lambda pin: pin != state):
                    value, reads = int(pin == state), [(signal, int(pin == state)) for signal in elsewhere[number, pin]]
                    if pin in pins:
                        signal, turned = self.same[pins[pin][0]], pins[pin][1]
                        reads += [(signal, value ^ turned), *(
                            one for one in _said_by(read.when(signal), value ^ turned) if self._from_plant(one[0]))]
                    told = {**dict.fromkeys(reads, pin), **told}
                con.executemany("INSERT INTO contact VALUES (?, ?, ?, ?, ?)", (
                    (number, state, signal, value, tells) for (signal, value), tells in told.items()
                    if (signal, 1 - value) not in told and signal not in self.fixed))       # "in REMOTE" is no state of it

    def _told_elsewhere(self) -> dict:
        """{(device number, "running"): [signals]}: contacts of the plant that tell the state of a
        device and are not on its block. BPS_A, which trips the boiler, reads "FDF A RUN" by a
        contact of its own. Known by the name of the device or by its KKS tag, and by the word
        the name of the contact ends with."""
        devices, found = defaultdict(list), defaultdict(list)       # {a name or a tag: [numbers]}
        for number, (block, _pins, _outs) in enumerate(self.devices):
            for known in {logic_devices.title(block).upper(), _plain_tag(block.par.get("1", ""))[:_EQUIPMENT]} - {""}:
                devices[known].append(number)
        tags = {self.same[block.outs[0][1]]: _plain_tag(block.par.get("3", ""))[:_EQUIPMENT] for block in self.blocks
                if block.code in dcs_links.INPUTS and block.outs}
        for signal, name in enumerate(self.called):
            device, _, word = name.upper().rpartition(" ")
            pin = logic_devices.STATE_WORDS.get(word)
            if pin and signal == self.same[signal] and self.logic[signal] and self._from_plant(signal):
                of = devices.get(device) or devices.get(tags.get(signal)) or ()
                if len(of) == 1:             # two valves may bear one name
                    found[of[0], pin].append(signal)
        return found

    def _on_screen(self, block) -> list:
        """The signals a block with a face on the operator's screen stands for."""
        signals = [s for _pin, s in block.outs]
        if not signals:                      # it shows what others do: a pump of the FGD plant
            return [s for _pin, s, _turned in block.ins if self.called[self.same[s]] and self.same[s] not in self.fixed]
        if lb.kind(block) == "point":
            return signals[:1]               # not its "quality bad"
        if lb.kind(block) == "alarm":        # the measurement first, handed on or not
            return [s for pin, s, _turned in block.ins if pin == 1] + [
                s for pin, s in block.outs if pin != lb._value_pin(block) and s not in self.fixed]
        return signals

    def _write_tags(self, con) -> None:
        for block in self.blocks:
            tag = _plain_tag(block.par.get("1", "")) if block.symbol.endswith("_TG") else ""
            if _KKS.match(tag) and block.symbol not in logic_devices.DEVICES:
                con.executemany("INSERT INTO tag VALUES (?, ?, ?, ?)", (
                    (tag, logic_devices.title(block), turn, self.same[s]) for turn, s in enumerate(self._on_screen(block))))

    def _write_bounds(self, con) -> None:
        """Each limit under the measurement it stands on, and under the one that goes into a
        curve ahead of it: "25 % of the curve" is 400 MW."""
        for number, (_kind, _code, ins, _outs, _wait, block) in enumerate(self.rows):
            if lb.kind(block) not in ("alarm", "compare") or not ins:
                continue
            for limit in limits(block, self._known(block)):
                if not isinstance(limit.at, float) or limit.signal in self.fixed:
                    continue
                source, at, back = ins[0][1] >> 1, limit.at, limit.back
                if self.logic[source]:       # a register taken for a level of its own name
                    continue
                con.execute("INSERT INTO bound VALUES (?, ?, ?, ?, ?, ?, ?)", (
                    source, limit.side, at, back, limit.unit, limit.signal, 0))
                for source, side, at, back, unit in self._behind(source, limit.side, at, back, limit.unit):
                    con.execute("INSERT INTO bound VALUES (?, ?, ?, ?, ?, ?, ?)", (
                        source, side, at, back, unit, limit.signal, 1))

    def _behind(self, signal: int, side: str, at: float, back, unit: str):
        """The same limit on what goes into the curves, factors, filters and rate limiters ahead
        of it, in the unit the curve gives for that."""
        seen = {signal}                      # a register scaled in its own place reads itself
        for _step in range(8):
            maker = self.gates.maker[signal]
            if maker < 0 or signal in self.fixed:
                return
            _kind, _code, ins, _outs, _wait, block = self.rows[maker]
            pin = lb.passed_on(block)
            if lb.kind(block) == "curve" and ins:
                turned, at = curve_input(block, side, at)
                _same, back = curve_input(block, side, back) if back is not None else (None, None)
                if at is None:
                    return
                side, pin = turned, 1
                unit = " ".join(str(block.par.get("3", "")).split()) if block.code == "4035" else ""
                unit = "" if unit in _NO_UNIT else unit
            elif block.code == lb._GAIN and lb.number(block.par.get("2", "")):
                factor, pin, unit = lb.number(block.par["2"]), 1, ""
                at, back = (None if figure is None else round(figure / factor, 6) for figure in (at, back))
                side = side if factor > 0 else {"high": "low", "low": "high"}[side]
            elif lb.kind(block) not in lb.TAKES_TIME:
                return
            signal = next((read >> 1 for p, read in ins if p == pin), None)
            if signal is None or signal in seen:
                return
            seen.add(signal)
            yield signal, side, at, back, unit

    def _write_effects(self, con) -> None:
        """What each named signal brings about at 1 and at 0, told of those that have a name."""
        self.report("Working out what each signal brings about")
        gates, called, rows = self.gates, self.called, []
        for cause, made in enumerate(self.same):
            if cause != made or not (called[cause] and self.logic[cause]) or cause in self.fixed \
                    or not len(gates.read_by(cause)):
                continue
            for held in (1, 0):
                turn = 0
                for effect in gates.what_if(dict.fromkeys(gates.together(cause), held)).effects:
                    if called[effect.signal]:
                        rows.append((cause, held, turn, *effect))
                        turn += 1
            if len(rows) > 20000:
                con.executemany(_EFFECT, rows)
                rows.clear()
        con.executemany(_EFFECT, rows)


_CODE_INPUTS = 8                     # signals of a device command kept as a code: 256 cases
_EQUIPMENT = 12                      # letters of a KKS tag that name the equipment: 10HLB11AN001
_SHOWN = 2                           # signal.logic of what is on or off on the operator's screen only
_EFFECT = "INSERT INTO effect VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
_TABLES = """
CREATE TABLE meta (name TEXT PRIMARY KEY, value TEXT);
CREATE TABLE seen (stamp TEXT PRIMARY KEY);
CREATE TABLE controller (id INTEGER PRIMARY KEY, file TEXT, name TEXT, twin INTEGER);
CREATE TABLE sheet (controller INTEGER, sheet INTEGER, label TEXT, PRIMARY KEY (controller, sheet)) WITHOUT ROWID;
CREATE TABLE signal (id INTEGER PRIMARY KEY, name TEXT, called TEXT, controller INTEGER, sheet INTEGER,
                     net TEXT, same INTEGER, logic INTEGER);
CREATE TABLE effect (cause INTEGER, held INTEGER, turn INTEGER, signal INTEGER, value, after REAL, lasts REAL,
                     at_least INTEGER, PRIMARY KEY (cause, held, turn)) WITHOUT ROWID;
CREATE TABLE device (id INTEGER PRIMARY KEY, kks TEXT, name TEXT, kind TEXT, symbol TEXT,
                     controller INTEGER, sheet INTEGER);
CREATE TABLE pin (device INTEGER, name TEXT, signal INTEGER, inverted INTEGER, output INTEGER,
                  PRIMARY KEY (device, name)) WITHOUT ROWID;
CREATE TABLE contact (device INTEGER, state TEXT, signal INTEGER, value INTEGER, tells TEXT,
                      PRIMARY KEY (device, state, signal)) WITHOUT ROWID;
CREATE TABLE tag (kks TEXT, name TEXT, turn INTEGER, signal INTEGER);
CREATE TABLE code (device INTEGER, pin TEXT, inputs TEXT, bits TEXT, PRIMARY KEY (device, pin)) WITHOUT ROWID;
CREATE TABLE bound (source INTEGER, side TEXT, at REAL, back REAL, unit TEXT, signal INTEGER, through INTEGER);
CREATE TABLE part (name TEXT PRIMARY KEY, body BLOB);
CREATE TABLE setting (block INTEGER PRIMARY KEY, par TEXT);
"""
_INDEXES = """
CREATE INDEX signal_name ON signal (name);
CREATE INDEX signal_called ON signal (called) WHERE called IS NOT NULL;
CREATE INDEX signal_net ON signal (controller, net, sheet);
CREATE INDEX effect_signal ON effect (signal, value);
CREATE INDEX device_kks ON device (kks);
CREATE INDEX pin_signal ON pin (signal);
CREATE INDEX contact_signal ON contact (signal);
CREATE INDEX tag_kks ON tag (kks);
CREATE INDEX tag_name ON tag (name);
CREATE INDEX code_bits ON code (bits);
CREATE INDEX bound_source ON bound (source, at);
ANALYZE;
"""


def _said_by(item, value: int):
    """(signal, what it reads) for each signal of a condition all of which says `value`: at 0,
    "NOT VLV CLSD AND VLV OPND" is a valve that is closed."""
    if isinstance(item, Is):
        yield item.signal, item.value if value else 1 - item.value
    elif isinstance(item, (All, Any, Some)):
        for part in item.items:
            yield from _said_by(part, value)


def _says(name: str, other: str) -> bool:
    """Whether a name says all that another says, in whatever spelling: "BFPT CV POSN DMD"
    says "CV POSITION DEMAND". What kind of device it is need not be said again."""
    words, wanted = _WORD.findall(name.upper()), _WORD.findall(other.upper())
    wanted = [word for word in wanted if word not in _KIND_WORDS] or wanted
    return all(any(_same_word(a, b) for a in words) for b in wanted)


def besides(name: str, other: str) -> list:
    """The words of a name that another does not say: ["CONDT"] of "MFT CONDT" beside "MFT"."""
    said = _WORD.findall(other.upper())
    return [word for word in _WORD.findall(name.upper()) if not any(_same_word(word, one) for one in said)]


def _same_word(a: str, b: str) -> bool:
    """CLS and CLOSED, DMD and DEMAND: the short one's letters stand in the long one, in order."""
    short, long = sorted((a, b), key=len)
    if a == b or len(short) < 2 or short[0] != long[0] or not short.isalpha():
        return a == b
    rest = iter(long)
    return all(letter in rest for letter in short)


def _packed(values: dict) -> bytes:
    """{signal: value}: a 1 stays a 1 and a 1.0 a 1.0, which JSON keeps apart."""
    return json.dumps([list(values), list(values.values())], separators=(",", ":")).encode("ascii")


def _faceplate_name(block, pin: int) -> str:
    """What an output of a block with a face on the operator's screen is called when the
    design gives it no name: the title of the block and the label of the pin, or of the
    button: "UNT LD DMD HOLD BY PULV STRT OR SD CYC ON"."""
    title, word = logic_devices.title(block), dcs_follow._pin_label(block.symbol, pin).upper()
    button = _BUTTON_PIN.match(word)
    if button:
        word = str(block.par.get(str(int(button.group(1)) + 2), "")).strip()
        if not word or word.startswith("*"):
            word = "BUTTON %s" % button.group(1)
    return " ".join((title + " " + ("QB" if word == "QTY" else word)).split())


def _plain_tag(text: str) -> str:
    return "".join(str(text).split()).lstrip("=")


class _Flow:
    """The rows as logic_sim.order takes a network."""

    def __init__(self, rows: list, readers: dict):
        self.blocks = [_Outs(row[3]) for row in rows]
        self.readers = readers


class _Outs:
    __slots__ = ("outs",)

    def __init__(self, outs):
        self.outs = outs
