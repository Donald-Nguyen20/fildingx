"""core/logic_net.py — the whole DCS logic as one network of blocks and signals.

ui/dcs_logic/cond_tree.py and core/dcs_follow.py read the logic behind one signal,
sheet by sheet. A proposal ("close the outlet valve of T-BFP A for ten minutes")
asks the opposite: what happens everywhere when several states change, in time.
That needs every block of every controller at hand at once, joined across sheets
and across controllers. This module builds that network and keeps it beside the
other DCS index (`dcs_net_<hash>.db` in CACHE_DIR), so only the first use pays.

A signal is made once and read many times. Its address is (controller file, sheet,
net); a net that carries another sheet's code ("TM824-03") is that sheet's signal,
a register is one signal in its controller, made by the block that writes it, and one
that another controller sends, or a contact it closes, is the signal of that controller,
as core/dcs_follow.py works them out. A signal two controllers both send (FURN PRG
COMPLETED, from BPS_A and BPS_B) is made here by a block of its own, code ANY.

Nothing is worked out here; core/logic_sim.py does that. Qt-free, and the design
databases are only read.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import re
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field, replace

import logic_query as lq
import paths
from core import dcs_follow, dcs_links, dcs_wires
from ui.dcs_logic import dbreader, sheet_render, signal_graph

_LOG = logging.getLogger(__name__)

VERSION = 5                          # raise when what is stored changes, or how signals are joined
ANY = "ANY"                          # one signal sent by several controllers
_GLOBAL = re.compile(r"^(?:[AD][IQ]\d{4}|[A-Z]{2}\d{4})$")   # an I/O point or a register
_NO_SHEET = 0                        # the sheet of a net that is one per controller


@dataclass(frozen=True)
class Block:
    """One block: what it is, what it reads and what it makes."""
    code: str
    sheet: tuple                     # (index of the controller file, sheet id)
    ins: tuple                       # ((pin number, signal, inverted), …)
    outs: tuple                      # ((pin number, signal), …)
    par: dict                        # {parameter number: value}
    symbol: str = ""


@dataclass
class Net:
    """The network: signals by number, blocks by number, and who reads what."""
    dbs: list
    keys: list                       # signal -> (controller index, sheet, net)
    blocks: list
    maker: dict = field(default_factory=dict)      # signal -> block
    readers: dict = field(default_factory=dict)    # signal -> [block, …]
    index: dict = field(default_factory=dict)      # (controller index, sheet, net) -> signal
    alias: dict = field(default_factory=dict)      # a point or register -> the signal it carries

    def __post_init__(self):
        self.index = {key: i for i, key in enumerate(self.keys)}
        readers = defaultdict(list)
        for number, block in enumerate(self.blocks):
            for _pin, signal in block.outs:
                self.maker.setdefault(signal, number)
            for signal in {s for _pin, s, _neg in block.ins}:
                readers[signal].append(number)
        self.readers = dict(readers)

    # ── addresses ──
    def signal(self, db_name: str, sheet, net: str):
        """The number of a signal given as the design writes it; None when the
        network has no such signal."""
        dbi = next((i for i, db in enumerate(self.dbs)
                    if os.path.basename(db).lower() == db_name.lower()), None)
        if dbi is None:
            return None
        key = (dbi, _NO_SHEET if _GLOBAL.match(net) else int(sheet), net)
        return self.alias.get(key, self.index.get(key))

    def by_ref(self, ref: str):
        """The signal at an address `ref` gives; None when it is not one."""
        db_name, _, rest = ref.lstrip("#").partition("|")
        sheet, _, net = rest.partition("|")
        db = lq.file_named(self.dbs, db_name)       # "01" is written for "01 UCS.db" too
        return (self.signal(os.path.basename(db), sheet, net)
                if db and net and sheet.isdigit() else None)

    def by_tag(self, db_name: str, tag: str):
        """The signal written "TM824-03" on the sheets of one controller."""
        dbi = next((i for i, db in enumerate(self.dbs)
                    if os.path.basename(db).lower() == db_name.lower()), None)
        if dbi is None:
            return None
        if _GLOBAL.match(tag):
            return self.signal(db_name, _NO_SHEET, tag)
        book = signal_graph._dbc(self.dbs[dbi])
        sheet, net = dbreader._parse_tag(tag, book["pacodes"], book["code2sheet"])
        return None if sheet is None else self.index.get((dbi, sheet, net))

    def ref(self, signal: int) -> str:
        """The address logic_query.py takes: "12 TSQ B.db|1093|03"."""
        dbi, sheet, net = self.keys[signal]
        if sheet == _NO_SHEET:
            block = self.maker.get(signal)
            sheet = self.blocks[block].sheet[1] if block is not None else ""
        return f"{os.path.basename(self.dbs[dbi])}|{sheet}|{net}"

    def name(self, signal: int) -> str:
        dbi, sheet, net = self.keys[signal]
        db = self.dbs[dbi]
        if _GLOBAL.match(net):
            said = dcs_wires.point(db, net)[1]
            if said:
                return said
            block = self.maker.get(signal)
            sheet = self.blocks[block].sheet[1] if block is not None else sheet
        said = signal_graph._name_of(db, sheet, net)
        return " ".join(said.split()) if said and said != net else ""

    def sheet_label(self, signal: int) -> str:
        """The controller and the sheet as the drawings number it: "TSQ_B 165-22"."""
        dbi, sheet, _net = self.keys[signal]
        block = self.maker.get(signal)
        if block is not None:
            dbi, sheet = self.blocks[block].sheet
        return dcs_follow.sheet_label(self.dbs[dbi], sheet)


# ── reading the design databases ─────────────────────────────────────────────

class _Raw:
    """What one controller's file holds, read in three queries instead of three
    per sheet: 16,179 sheets take 44 s one by one."""

    def __init__(self, dbi: int, db: str):
        self.dbi, self.db = dbi, db
        cur = dbreader.connect(db).cursor()
        clean = dbreader._clean
        self.blocks = {bid: (sheet, clean(symbol), clean(code).upper()) for bid, sheet, symbol, code
                       in cur.execute("SELECT BLOCK_ID, ID, SYMBOL, MACROCODE FROM CAD_BLOCK "
                                      "ORDER BY BLOCK_ID")}
        self.pins = defaultdict(list)
        for bid, pin, net, sign in cur.execute(
                "SELECT BLOCK_ID, PINNO, SIGNALID, NOT_SIGN FROM CAD_BLOCK_PIN "
                "ORDER BY BLOCK_ID, PINNO"):
            self.pins[bid].append((pin, clean(net), clean(sign) == "1"))
        self.params = defaultdict(dict)
        for bid, number, value in cur.execute(
                "SELECT BLOCK_ID, PARAMNO, PARAMVALUE FROM CAD_BLOCK_PARAM"):
            self.params[bid][str(number)] = " ".join(clean(value).split())

    def sides(self, bid) -> tuple:
        """(inputs, outputs) of a block, as (pin, net, inverted)."""
        _sheet, symbol, _code = self.blocks[bid]
        spec = (sheet_render._macro_pins() or {}).get(symbol)
        spec = spec if isinstance(spec, dict) else {}
        pins, ins, outs = self.pins[bid], [], []
        for i, pin in enumerate(pins):
            (outs if signal_graph._pin_out(spec, pin[0], i, len(pins)) else ins).append(pin)
        return ins, outs


class _Builder:
    def __init__(self, dbs: list, cpu_paths: dict, report=None):
        self.dbs, self.cpu_paths = dbs, cpu_paths
        self.report = report or (lambda _text: None)
        self.keys, self.index, self.blocks = [], {}, []
        self.made: set = set()               # every (dbi, sheet, net) a block makes
        self.alias: dict = {}
        self.dbi = {db: i for i, db in enumerate(dbs)}

    def number(self, key: tuple) -> int:
        if key not in self.index:
            self.index[key] = len(self.keys)
            self.keys.append(key)
        return self.index[key]

    def build(self) -> Net:
        raws = []
        for i, db in enumerate(self.dbs):
            self.report(f"Reading {os.path.basename(db)} ({i + 1}/{len(self.dbs)})")
            raws.append(_Raw(i, db))
        read = [(raw, bid, *raw.sides(bid)) for raw in raws for bid in raw.pins
                if bid in raw.blocks and raw.blocks[bid][2] != dcs_follow.TERMINAL]
        for raw, bid, _ins, outs in read:
            sheet = raw.blocks[bid][0]
            self.made.update(self._key(raw.dbi, sheet, net) for _p, net, _n in outs if net)
        self.report("Joining the controllers")
        for raw, bid, ins, outs in read:
            self._add(raw, bid, ins, outs)
        self._written_in_turn()
        net = Net(self.dbs, self.keys, self.blocks)
        net.alias = {k: self.index[v] for k, v in self.alias.items() if v in self.index}
        return net

    @staticmethod
    def _key(dbi: int, sheet, net: str) -> tuple:
        return (dbi, _NO_SHEET if _GLOBAL.match(net) else sheet, net)

    def _add(self, raw: _Raw, bid, ins: list, outs: list) -> None:
        sheet, symbol, code = raw.blocks[bid]
        self.blocks.append(Block(
            code, (raw.dbi, sheet),
            tuple((pin, self.number(self._source(raw.dbi, sheet, net)), neg)
                  for pin, net, neg in ins if net),
            tuple((pin, self.number(self._key(raw.dbi, sheet, net)))
                  for pin, net, _neg in outs if net),
            raw.params.get(bid, {}), symbol))

    def _written_in_turn(self) -> None:
        """A register that several blocks write, each while it is told to: which of them was
        the last none of them says, so what it holds is not worked out (no macro code). A
        point of the plant that one block scales in its own place is not such a one."""
        writers = defaultdict(set)
        for number, block in enumerate(self.blocks):
            if block.code not in dcs_links.INPUTS:
                for _pin, signal in block.outs:
                    writers[signal].add(number)
        for numbers in writers.values():
            if len(numbers) > 1:
                for number in numbers:
                    self.blocks[number] = replace(self.blocks[number], code="")

    def _source(self, dbi: int, sheet, net: str) -> tuple:
        """The address of the signal a pin reads, on whatever sheet makes it."""
        key = self._key(dbi, sheet, net)
        if key in self.alias:
            return self.alias[key]
        if key in self.made and key[1] != _NO_SHEET:
            return key
        found = self._elsewhere(dbi, sheet, net, key)
        self.alias[key] = found
        return found

    def _elsewhere(self, dbi: int, sheet, net: str, key: tuple) -> tuple:
        db = self.dbs[dbi]
        if key[1] != _NO_SHEET:
            book = signal_graph._dbc(db)
            made_on, signal = dbreader._parse_tag(net, book["pacodes"], book["code2sheet"])
            there = (dbi, made_on, signal)
            if made_on is not None and there in self.made:
                return there
        makers = [self._key(self.dbi[path], on, signal) for path, on, signal
                  in dcs_follow.makers(db, sheet, net, self.cpu_paths) if path in self.dbi]
        makers = [m for m in dict.fromkeys(makers) if m in self.made and m != key]
        if not makers:
            return key
        return makers[0] if len(makers) == 1 else self._any(key, makers)

    def _any(self, key: tuple, makers: list) -> tuple:
        """A signal several controllers send, as one block that is on when any is. It stands on
        the sheet of the first of them."""
        joined = (key[0], _NO_SHEET, "+".join("%d.%s.%s" % m for m in sorted(makers)))
        if joined not in self.index:
            dbi, sheet, net = makers[0]
            self.blocks.append(Block(
                ANY, (dbi, sheet if sheet != _NO_SHEET else dcs_links.written(self.dbs[dbi]).get(net, sheet)),
                tuple((i + 1, self.number(m), False) for i, m in enumerate(makers)),
                ((len(makers) + 1, self.number(joined)),), {}))
        return joined


# ── the stored copy ──────────────────────────────────────────────────────────

def _stamp(dbs: list) -> str:
    facts = [[os.path.basename(db), os.path.getsize(db), int(os.path.getmtime(db))] for db in dbs]
    return json.dumps([VERSION, facts])


def store_path(folder: str) -> str:
    digest = hashlib.md5(os.path.normcase(os.path.abspath(folder)).encode("utf-8")).hexdigest()
    return os.path.join(paths.CACHE_DIR, "dcs_net_%s.db" % digest[:12])


def _save(net: Net, path: str, stamp: str) -> None:
    """Written whole beside the old file, then put in its place."""
    fresh = "%s.%d.tmp" % (path, os.getpid())        # two copies of the app may build at once
    if os.path.exists(fresh):
        os.remove(fresh)
    try:
        _write(net, fresh, stamp)
        os.replace(fresh, path)
    except (OSError, sqlite3.Error) as error:
        # The network itself is good; without its file the next start builds it again.
        _LOG.warning("DCS network not stored in %s: %s", path, error)
        with contextlib.suppress(OSError):
            os.remove(fresh)


def _write(net: Net, path: str, stamp: str) -> None:
    con = sqlite3.connect(path)
    try:
        with con:
            con.execute("CREATE TABLE part (name TEXT PRIMARY KEY, body TEXT)")
            con.executemany("INSERT INTO part VALUES (?, ?)", [
                ("stamp", stamp), ("keys", json.dumps(net.keys)),
                ("alias", json.dumps([[*k, v] for k, v in net.alias.items()])),
                ("blocks", json.dumps([[b.code, b.sheet, b.ins, b.outs, b.par, b.symbol]
                                       for b in net.blocks]))])
    finally:
        con.close()


def _load(path: str, dbs: list, stamp: str):
    """The stored network, or None when there is none for these files."""
    if not os.path.exists(path):
        return None
    try:
        con = sqlite3.connect("file:%s?mode=ro" % path.replace("\\", "/"), uri=True)
        try:
            part = dict(con.execute("SELECT name, body FROM part"))
        finally:
            con.close()
        if part.get("stamp") != stamp:
            return None
        blocks = [Block(code, tuple(sheet), tuple(map(tuple, ins)), tuple(map(tuple, outs)),
                        par, symbol)
                  for code, sheet, ins, outs, par, symbol in json.loads(part["blocks"])]
        net = Net(dbs, [tuple(k) for k in json.loads(part["keys"])], blocks)
        net.alias = {(d, s, n): v for d, s, n, v in json.loads(part["alias"])}
        return net
    except (sqlite3.Error, ValueError, KeyError, TypeError):
        return None                          # damaged or half written: built again


def stored(folder: str) -> bool:
    """Whether the network of the folder, as its files are now, is there to be read."""
    dbs = lq._dcs_dbs(folder)
    try:
        con = sqlite3.connect("file:%s?mode=ro" % store_path(folder).replace("\\", "/"), uri=True)
        try:
            row = con.execute("SELECT body FROM part WHERE name = 'stamp'").fetchone()
        finally:
            con.close()
    except sqlite3.Error:
        return False
    return bool(dbs) and row is not None and row[0] == _stamp(dbs)


_OPEN: dict = {}


def open_net(folder: str, report=None) -> Net:
    """The network of a DCS folder: from memory, from its stored copy, or built and
    stored. `report` is called with a line of progress while it is built."""
    dbs = lq._dcs_dbs(folder)
    if not dbs:
        raise ValueError("No DCS database in %s" % folder)
    path, stamp = store_path(folder), _stamp(dbs)
    held = _OPEN.get(path)
    if held and held[0] == stamp:
        return held[1]
    net = _load(path, dbs, stamp)
    if net is None:
        net = _Builder(dbs, lq._cpu_paths(dbs), report).build()
        _save(net, path, stamp)
    _OPEN[path] = (stamp, net)
    return net
