"""core/dcs_links.py — what a register carries, by its address.

A register (DJ5103, AR1066) is a place in a controller's memory. What a block of that
controller writes there is what all its sheets read there, whatever else goes by the
same name: EHC's TURBINE TRIPPED is DJ5103, and the net that hands it on to the other
controllers bears the name too. One that no block writes is filled from outside: by the
plant, by an operator, or by another controller, and for the last the design gives the
address:

- Windows. Each controller keeps a window of registers for each of the others and opens
  it with that one's cycle counter: AR2000 of UCS is "CPU03 CYCLIC COUNTER", so AR2000
  and DR2000 on come from CPU03 (BMS_A), whose window for UCS starts at 1000. A
  controller writes for another in its window for it, letters DX and AX, and the other
  reads the same place of its window for the sender, letters DR and AR: DR2070 of UCS is
  DX1070 of BMS_A. The second network, to the controllers of the turbines and the
  generator, has windows of its own on the DCS side, written DY / AY and read DP / AP.
- BPS_A and BPS_B are read together: the words RR3500 on and RR4000 on are put together
  by OR into RB3500 on, whose bits are BR3500 on. BR3509 is on when either sends it.
- Buffers, where there are no windows: EHC writes DM0017 for its other two CPUs, which
  read it as DA0017, DB0017 and DC0017; GACP reads MD0011 of the AVR as DH0011. Nothing
  says so but the names, dozens of them at one shift, on registers nobody reads at home.

Until 2026-12-29 a register was joined with whatever bore its name, its own controller
first. Of 2,547 received ones that was wrong for 405, and for 163 it gave the OR of every
controller with such a name; 1,130 that their own controller works out were read from a
namesake. The addresses: 243 windows, 3,112 names the same at both ends and 91 spelt
another way ("BFPT A CV CLS", "BFPT CV CLS"), none another signal's.

Qt-free; the design databases are only read.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict

from ui.dcs_logic import cond_tree, dbreader, sheet_render, signal_graph

REGISTER = re.compile(r"^[A-Z]{2}\d{4}$")
FRAME = "E0B1"                       # the frame a signal enters or leaves a sheet by
DIGITAL_IN, ANALOG_IN = "40E2", "40E4"
INPUTS = (DIGITAL_IN, ANALOG_IN)     # a point of the plant: its value on pin 1, its quality on 2
_SENT = {"R": "X", "P": "Y"}         # second letter of a register read -> of the one sent
_READ = {sent: read for read, sent in _SENT.items()}
_COUNTER = "CYCLIC COUNTER"
_CPU = re.compile(r"CPU ?(\d+)")
_IN_BRACKETS = re.compile(r"\(([^)]+)\)")
_WORDS = re.compile(r"[A-Z0-9]+")
_WIDEST = 500                        # registers in the widest window
_BITS = 16                           # of a word
_ENOUGH = 3                          # names at one shift that make a buffer
_LINES = ("FQ", "MQ")                # quality of the figures and of the contacts read over Modbus
NO_NAME = {"", "-", "SPARE", "NOT USED", "(NOT USED)"}


def _tidy(text: str) -> str:
    return " ".join((text or "").upper().split())


def _letters(text: str) -> str:
    return "".join(_WORDS.findall((text or "").upper()))


def _name(db: str, register: str) -> str:
    """The name of a register; "" when it has none of its own."""
    name = _tidy(signal_graph._dbc(db)["sysname"].get(register))
    return "" if name in NO_NAME or _COUNTER in name else name


# ── what a controller writes and reads ───────────────────────────────────────

_REGISTERS: dict = {}


def _registers(db: str) -> tuple:
    """({register: the sheet whose block writes it}, {register: sheets a block reads it on},
    the registers a point of the plant fills) of one controller."""
    if db not in _REGISTERS:
        written, read, plant, pins = {}, defaultdict(set), set(), defaultdict(list)
        for bid, sheet, symbol, code, pin, net in dbreader.connect(db).execute(
                "SELECT b.BLOCK_ID, b.ID, b.SYMBOL, b.MACROCODE, p.PINNO, p.SIGNALID "
                "FROM CAD_BLOCK b JOIN CAD_BLOCK_PIN p ON p.BLOCK_ID = b.BLOCK_ID "
                "WHERE b.MACROCODE <> ? ORDER BY b.BLOCK_ID, p.PINNO", (FRAME,)):
            pins[bid, sheet, symbol or "", (code or "").upper()].append((pin, dbreader._clean(net)))
        specs = sheet_render._macro_pins() or {}
        for (_bid, sheet, symbol, code), legs in pins.items():
            spec = specs.get(symbol)
            for i, (pin, net) in enumerate(legs):
                if not REGISTER.match(net):
                    continue
                if not signal_graph._pin_out(spec if isinstance(spec, dict) else {}, pin, i, len(legs)):
                    read[net].add(sheet)
                elif code in INPUTS:
                    plant.add(net)
                else:
                    written.setdefault(net, sheet)
        _REGISTERS[db] = (written, dict(read), plant)
    return _REGISTERS[db]


def written(db: str) -> dict:
    """{register: the sheet whose block writes it} of one controller."""
    return _registers(db)[0]


def _behind(db: str, sheet, net: str) -> set:
    """Every net of its sheet a signal is worked out from."""
    producers, seen, ahead = cond_tree._producers(db, sheet), set(), [net]
    while ahead:
        for feed, _inverted in (producers.get(ahead.pop()) or {"ins": []})["ins"]:
            if feed and feed not in seen:
                seen.add(feed)
                ahead.append(feed)
    return seen


# ── the windows two controllers keep for each other ──────────────────────────

def _counters(db: str, letters) -> dict:
    """{(second letter, first register): what its counter is called} of the windows a
    controller opens."""
    return {(net[1], int(net[2:])): name.upper()
            for net, name in signal_graph._dbc(db)["sysname"].items()
            if net[0] == "A" and REGISTER.match(net) and net[1] in letters
            and _COUNTER in name.upper()}


def _controller(name: str, paths: dict):
    """Whose counter it is: "CPU03 CYCLIC COUNTER", "CYCLIC COUNTER (TSQ-A)"."""
    number, said = _CPU.search(name), _IN_BRACKETS.search(name)
    if number:
        return paths.get(int(number.group(1)))
    if not said:
        return None
    said = _letters(said.group(1))
    called = {_letters(signal_graph._dbc(path).get("cpuname")): path for path in paths.values()}
    return called.get(said) or next((path for name, path in called.items()
                                     if name and said.startswith(name)), None)


_WINDOWS: dict = {}


def _key(paths: dict) -> tuple:
    return tuple(sorted(paths.values()))


def _windows(paths: dict) -> dict:
    """{controller: {(R or P, first register): the controller it is kept for}}."""
    key = _key(paths)
    if key not in _WINDOWS:
        named = {db: {at: _controller(name, paths) for at, name in _counters(db, _SENT).items()}
                 for db in key}
        # UCS and SOE call some counters no more than that. All who keep a window at that
        # place keep it for one and the same controller.
        said = defaultdict(set)
        for windows in named.values():
            for at, whose in windows.items():
                said[at].update([whose] if whose else [])
        _WINDOWS[key] = {
            db: {at: whose or next(iter(said[at])) for at, whose in windows.items()
                 if whose or len(said[at]) == 1}
            for db, windows in named.items()}
    return _WINDOWS[key]


def _names(db: str, letter: str, first: int, width: int) -> dict:
    """{(D or A, place in the window): name}."""
    named = {(sort, place): _name(db, "%s%s%04d" % (sort, letter, first + place))
             for place in range(width) for sort in "DA"}
    return {at: name for at, name in named.items() if name}


def _alike(one: str, other: str) -> bool:
    """Whether two names may be one signal's: "T BFP DEHC SPD CMD" and "T-BFP EHC SPD CMD"."""
    one, other = set(_WORDS.findall(one)), set(_WORDS.findall(other))
    return 2 * len(one & other) >= min(len(one), len(other))


_LINKS: dict = {}


def _link(db: str, at: tuple, paths: dict):
    """(width, sender, X or Y, first register there) of a window a controller reads; None
    when nobody writes for it."""
    key = (db, at, _key(paths))
    if key in _LINKS:
        return _LINKS[key]
    letter, first = at
    windows = _windows(paths)
    sender = windows[db][at]
    width = min([start - first for other, start in windows[db] if other == letter and start > first]
                + [_WIDEST])
    kept = next(((_SENT[l], start) for (l, start), whose in windows.get(sender, {}).items()
                 if whose == db), None)
    best = None
    if kept:
        own = any("%s%s%04d" % (sort, kept[0], kept[1] + place) in written(sender)
                  for sort in "DA" for place in range(width))
        # BPS_A and BPS_B read one window: nobody writes a second for BPS_B. Which one it is
        # the names say, as they say whether a window is the right one at all.
        tried = [kept] if own else [w for w in _counters(sender, _READ) if w[0] == kept[0]]
        here = _names(db, letter, first, width)
        for sent, start in tried:
            far = _names(sender, sent, start, width)
            both = [_alike(here[place], far[place]) for place in here.keys() & far.keys()]
            same = both.count(True)
            if (own or same) and 2 * same >= len(both) and (best is None or same > best[0]):
                best = (same, (width, sender, sent, start))
    _LINKS[key] = best and best[1]
    return _LINKS[key]


def _window(db: str, register: str, paths: dict):
    """(R or P, first register) of the window a register is in; None when in none."""
    letter, number = register[1], int(register[2:])
    at = max(((l, first) for l, first in _windows(paths).get(db, ())
              if l == letter and first <= number), default=None)
    return at if at and number - at[1] < _WIDEST else None


def _words(db: str, word: str) -> list:
    """The words another one is put together from: RR3500 and RR4000 for RB3500."""
    sheet = written(db).get(word)
    return [] if sheet is None else sorted(
        net for net in _behind(db, sheet, word) if net[:2] == "RR" and REGISTER.match(net))


def _from_window(db: str, register: str, at: tuple, paths: dict) -> list:
    found, nets, place = [], [register], int(register[2:]) - at[1]
    if register[0] == "B":
        nets = []
        for word in _words(db, "RB%04d" % (at[1] + place // _BITS)):
            of = _window(db, word, paths)
            if of:
                nets.append("DR%04d" % (of[1] + (int(word[2:]) - of[1]) * _BITS + place % _BITS))
    for net in nets:
        of = _window(db, net, paths)
        link = of and _link(db, of, paths)
        if link:
            width, sender, sent, start = link
            place = int(net[2:]) - of[1]
            there = "%s%s%04d" % (net[0], sent, start + place)
            if place < width and there in written(sender):
                found.append((sender, there))
    return sorted(set(found))


# ── the buffers of controllers without windows ───────────────────────────────

_BUFFERS: dict = {}


def _votes(db: str, called: dict, paths: dict):
    """(two letters, the named registers among them, {(sender, letters there, shift): names
    the same}) of each group of registers nothing here fills."""
    made, read, plant = _registers(db)
    votes, named = defaultdict(Counter), Counter()
    for net in read:
        name = _name(db, net)
        if not name or net in made or net in plant or _window(db, net, paths):
            continue
        named[net[:2]] += 1
        for sender, there in called.get(name, ()):
            # BFPT A writes AM0000 from its AJ1504, so AM0000 of BFPT B, its twin, is a
            # namesake and no source.
            if there[:2] != net[:2] and not (there in made and net in _behind(db, made[there], there)):
                votes[net[:2]][sender, there[:2], int(there[2:]) - int(net[2:])] += 1
    return [(group, named[group], count) for group, count in sorted(votes.items())]


def _first(named: int, count: Counter, least: int) -> list:
    """The senders most of a group's names point to, all with the same letters and shift;
    [] when the names do not settle it."""
    most = max(count.values())
    first = [at for at, n in count.items() if n == most]
    rest = max([n for at, n in count.items() if at[1:] != first[0][1:]], default=0)
    return first if (most >= least and 2 * most >= named and 2 * rest <= most
                     and len({at[1:] for at in first}) == 1) else []


def _buffers(paths: dict) -> dict:
    """{(controller, two letters): [(sender, two letters there, shift)]}: which registers
    of another controller, or of its own other CPUs, fill a group no block writes."""
    key = _key(paths)
    if key in _BUFFERS:
        return _BUFFERS[key]
    called = defaultdict(list)               # what is written, and read on no other sheet at home
    for db in key:
        made, read, _plant = _registers(db)
        for net, sheet in made.items():
            if _name(db, net) and not read.get(net, set()) - {sheet}:
                called[_name(db, net)].append((db, net))
    asked = [(db, *group) for db in key for group in _votes(db, called, paths)]
    found = {(db, group): _first(named, count, _ENOUGH) for db, group, named, count in asked}
    # Its own CPUs are three, A, B and C, and read the same buffer.
    for (db, group), first in found.items():
        if any(sender == db for sender, *_there in first) and any(
                found.get((db, group[0] + cpu)) != first for cpu in "ABC"):
            found[db, group] = []
    # Where two controllers have one such group, the shift is known for what else they send.
    pairs = {pair for (db, _group), first in found.items() for sender, _there, shift in first
             for pair in ((db, sender, shift), (sender, db, -shift))}
    for db, group, named, count in asked:
        first = found[db, group] or _first(named, count, 1)
        if all((db, sender, shift) in pairs for sender, _there, shift in first):
            found[db, group] = first
    _BUFFERS[key] = {at: first for at, first in found.items() if first}
    return _BUFFERS[key]


def _from_buffer(db: str, register: str, paths: dict) -> list:
    found = []
    for sender, letters, shift in _buffers(paths).get((db, register[:2]), []):
        there = "%s%04d" % (letters, int(register[2:]) + shift)
        if there in written(sender):
            found.append((sender, there))
    return found


# ── who fills a register, and which ones a register fills ────────────────────

def sent_by(db: str, register: str, paths: dict) -> list:
    """[(controller, register)] another controller fills a register from. None when its own
    controller writes it or the plant does; two for what both boiler protections send."""
    made, _read, plant = _registers(db)
    if not REGISTER.match(register) or register in made or register in plant:
        return []
    at = _window(db, register, paths) if register[1] in _SENT else None
    return _from_window(db, register, at, paths) if at else _from_buffer(db, register, paths)


def sent_to(db: str, register: str, paths: dict) -> list:
    """[(controller, register)] that a register a block writes here fills elsewhere."""
    if register not in written(db):
        return []
    found = set()
    if register[1] in _READ:
        for other in _key(paths):
            for at, whose in _windows(paths).get(other, {}).items():
                link = _link(other, at, paths) if whose == db else None
                if link and link[2] == register[1] and 0 <= int(register[2:]) - link[3] < link[0]:
                    found.update((other, net) for net in _landed(
                        other, register[0], at, int(register[2:]) - link[3]))
    if not found:
        for (other, group), senders in _buffers(paths).items():
            found.update((other, "%s%04d" % (group, int(register[2:]) - shift))
                         for sender, letters, shift in senders
                         if sender == db and letters == register[:2])
    return sorted((other, net) for other, net in found if (db, register) in sent_by(other, net, paths))


def _landed(db: str, sort: str, at: tuple, place: int) -> list:
    """The registers a place of a window can be read at: DR3509, and BR3509 of the words
    put together."""
    letter, first = at
    nets = ["%s%s%04d" % (sort, letter, first + place)]
    if sort == "D" and letter == "R":
        word = place // _BITS
        nets += ["BR%04d" % (start + place) for start in _firsts(db)
                 if "RR%04d" % (first + word) in _words(db, "RB%04d" % (start + word))]
    return nets


def _firsts(db: str) -> list:
    return [first for letter, first in _counters(db, "R")]


# ── the fault that marks a line of points bad ────────────────────────────────

def fault(db: str, register: str) -> tuple:
    """(sheet, net) of the signal the quality of a Modbus line is: FQ1001, on pin 2 of every
    point BSQ_B reads from the wall sootblowers, is MODBUS-TCP (WSB) CMUN ERROR of sheet
    010-11. () for any other register; a point wired in has a quality of its own."""
    if register[:2] in _LINES and register not in written(db):
        name = signal_graph._dbc(db)["sysname"].get(register, "")
        for sheet, net in signal_graph._dbc(db)["name2"].get(name.upper(), []) if _tidy(name) else []:
            if net in cond_tree._producers(db, sheet) and register not in _behind(db, sheet, net):
                return sheet, net
    return ()


def faulted(db: str, sheet, net: str) -> list:
    """The quality registers a signal is the fault of."""
    name = _tidy(signal_graph._name_of(db, sheet, net))
    return [register for register in _registers(db)[2]
            if register[:2] in _LINES and _name(db, register) == name and name
            and fault(db, register) == (sheet, net)]
