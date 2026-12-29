"""core/dcs_wires.py — the signals wired from one controller to another.

The trips do not go over the network. A controller closes a contact, or gives a current,
and a wire takes it to an input of the other. The design draws both ends on sheets of
their own and joins them nowhere, but each end says what it carries and where the other
one is: an output of BPS "HLO / BSO (UCS)", to UCS, and an input of UCS "HLO / BSO", from
BPS. An output and an input are one signal when each may be the other end the other one
speaks of and

- they are called the same, whatever the spaces and dashes; or the same but for the
  controller that reads it, which one end adds and the other does not ("HLO (MT DEHC)",
  "HLO"; "BFPT A TRIP", which BFPT_A calls "BFPT TRIP"); or
- they bear one KKS tag and nearly the same name ("HTR HTWL RNBK A", "HTR HHWL RNBK A").
  A tag alone will not do: those of the fans are one off, 10CBF10EA011 being FDF A at one
  end and FDF B at the other.

A current is joined only where both ends give one range: UCS gives a speed in per cent
that BFPT_A reads in rpm.

The controllers of the turbines and the generator (EHC, BFPT, GACP) have no blocks for
their points, only names, and there the other end's word is enough. EHC opens its trip
contacts to trip, "TURB TRIP 1(OFF TO TRIPPED)": what BPS reads as TURB TRIP 1 is the
signal before that is turned round, TURBINE TRIPPED.

MFT goes over relays. BPS_A and BPS_B give them "MFT RST", and each controller has a contact
of theirs, from BPS, "MFT (BMS CTLR A)": MFT itself.

209 inputs of Unit 1 are joined, 66 of them only since 2026-12-29: until then no trip of
the turbine reached the boiler here, and MFT stopped mills B, C and E but not A and D.

Qt-free; the design databases are only read.
"""
from __future__ import annotations

import re
from collections import defaultdict
from functools import lru_cache
from typing import NamedTuple

from core import dcs_links
from ui.dcs_logic import cond_tree, dbreader, signal_graph

OUTPUTS = ("40E3", "40E5")           # a contact, a current
ALARMED = {"822E", "822F"}           # a signal with a KKS tag of its own, as the operator sees it
_POINT = re.compile(r"^[AD][IO]\d{4}$")
_IN_BRACKETS = re.compile(r"\(([^)]*)\)")
_WORDS = re.compile(r"[A-Z]+|\d+")
_OFF_TO = re.compile(r"\(OFF TO [^)]*\)")
_ALSO = {"DEHC": "EHC", "BFP": "BFPT"}               # another word for a controller
_BESIDE = {"CTLR", "MT", "A", "B"}                   # what stands beside its name in brackets
_RELAYED = "MFT"
_KKS = 12                                            # letters of a tag up to its equipment


class End(NamedTuple):
    """One end of a wire, as its controller describes it."""
    db: str
    sheet: object                    # None for an input: a register, the same on every sheet
    net: str
    tag: str = ""
    name: str = ""
    other: str = ""                  # where the other end is: "BPS", "MT DEHC", "LOCAL"
    span: str = ""                   # of a current: "0-400degC"


def _tidy(text) -> str:
    return " ".join((text or "").upper().split())


# ── what each controller says of its inputs and outputs ──────────────────────

_ENDS: dict = {}


def _ends(db: str) -> tuple:
    """({net: End} of the inputs, [End] of the outputs) of one controller."""
    if db not in _ENDS:
        slots, places = defaultdict(dict), {}
        cur, codes = dbreader.connect(db).cursor(), (*dcs_links.INPUTS, *OUTPUTS)
        for bid, sheet, code, net in cur.execute(
                "SELECT b.BLOCK_ID, b.ID, b.MACROCODE, p.SIGNALID FROM CAD_BLOCK b JOIN CAD_BLOCK_PIN p "
                "ON p.BLOCK_ID = b.BLOCK_ID WHERE b.MACROCODE IN (?, ?, ?, ?) AND p.PINNO = 1", codes):
            places[bid] = (sheet, code, dbreader._clean(net))
        for bid, number, value in cur.execute(
                "SELECT p.BLOCK_ID, p.PARAMNO, p.PARAMVALUE FROM CAD_BLOCK_PARAM p "
                "JOIN CAD_BLOCK b ON b.BLOCK_ID = p.BLOCK_ID WHERE b.MACROCODE IN (?, ?, ?, ?)", codes):
            slots[bid][str(number)] = " ".join(dbreader._clean(value).split())
        inputs, outputs = {}, []
        for bid, (sheet, code, net) in places.items():
            said = [slots[bid].get(slot, "") for slot in "3457"]
            if code in dcs_links.INPUTS:
                inputs[net] = End(db, None, net, *said)
            else:
                outputs.append(End(db, sheet, net, *said))
        _ENDS[db] = (inputs, outputs) if inputs else _undescribed(db)
    return _ENDS[db]


def _undescribed(db: str) -> tuple:
    """The same of a controller that has no blocks for its points, by their names."""
    names = {net: " ".join(name.split()) for net, name in signal_graph._dbc(db)["sysname"].items()
             if _POINT.match(net) and _tidy(name) not in dcs_links.NO_NAME}
    made = dcs_links.written(db) if names else {}
    return ({net: End(db, None, net, name=name) for net, name in names.items() if net[1] == "I"},
            [End(db, made[net], net, name=name) for net, name in names.items() if net[1] == "O" and net in made])


def point(db: str, net: str) -> tuple:
    """(tag, name, where it is wired from) of an input: 10HNC01EA001XB01, IDF A FAN DE BRG X
    VIB HH TRIP, VMS. The block that says so is on a sheet of its own."""
    end = _ends(db)[0].get(net)
    return (end.tag, end.name, end.other) if end else ("", "", "")


# ── which output goes to which input ─────────────────────────────────────────

@lru_cache(maxsize=None)
def _station(db: str) -> tuple:
    """("BFPT", "A") of BFPT_A, ("EHC", "") of EHC-MC."""
    words = _WORDS.findall(_tidy(signal_graph._dbc(db).get("cpuname"))) or [""]
    return words[0], words[-1] if words[-1] in ("A", "B") else ""


@lru_cache(maxsize=None)
def _may_be(db: str, said: str) -> bool:
    """Whether what a block says of its other end can be this controller: "MT DEHC" is
    EHC-MC, "BFPT A DEHC" BFPT_A, "BPS" either of two."""
    words = {_ALSO.get(word, word) for word in _WORDS.findall(said.upper())}
    if "BFPT" in words:                              # its controller is a DEHC as well
        words.discard("EHC")
    station, letter = _station(db)
    return station in words and (not letter or not words & {"A", "B"} or letter in words)


@lru_cache(maxsize=None)
def _called(name: str, reader: str = "", sender: str = "") -> str:
    """A name by its letters and figures; between two controllers, without what only says
    which of them it is about."""
    name = _tidy(_OFF_TO.sub("", name.upper()))
    for said in _IN_BRACKETS.findall(name) if reader else ():
        about = {_ALSO.get(word, word) for word in _WORDS.findall(said)}
        if _station(reader)[0] in about and about <= {_station(reader)[0]} | _BESIDE:
            name = name.replace("(%s)" % said, " ")
    for station, letter in (_station(db) for db in (reader, sender) if db):
        if station == "BFPT":                        # each names the pump, not which of two
            name = " ".join(word for word in name.split() if word != letter)
    return "".join(_WORDS.findall(name))


def _same(end: End, out: End) -> int:
    """How surely an output and an input are one signal: 3 by the name, 2 by the name but for
    the reader's, 1 by the tag, 0 not at all."""
    if end.net[0] != out.net[0] and out.net[0] in "AD" and _POINT.match(out.net):
        return 0
    if end.net[0] == "A" and (not end.span or "".join(end.span.split()) != "".join(out.span.split())):
        return 0
    if _called(end.name) == _called(out.name):
        return 3
    if _called(end.name, end.db, out.db) == _called(out.name, end.db, out.db):
        return 2
    return int(bool(end.tag) and end.tag[:_KKS] == out.tag[:_KKS]
               and dcs_links._alike(_tidy(end.name), _tidy(out.name)))


def _sent(end: End, dbs: tuple) -> list:
    """[(controller, sheet, net)] of what another controller gives an input."""
    if _tidy(end.name) in dcs_links.NO_NAME:
        return []
    from_whom = [db for db in dbs if db != end.db and (not end.other or _may_be(db, end.other))]
    said = [(_same(end, out), out) for db in from_whom for out in _ends(db)[1]
            if (end.other or out.other) and (not out.other or _may_be(end.db, out.other))
            and _tidy(out.name) not in dcs_links.NO_NAME]
    best = max((how for how, _out in said), default=0)
    found = [_upright(out) if _OFF_TO.search(out.name.upper()) else (out.db, out.sheet, out.net)
             for how, out in said if best and how == best]
    if not best and end.other and _called(end.name, end.db) == _RELAYED:
        found = [_relayed(db) for db in from_whom]
    return [at for at in dict.fromkeys(found) if at and at[2] in cond_tree._producers(*at[:2])]


def _relayed(db: str) -> tuple:
    """The signal a controller works the relays by: its MFT that has a tag."""
    for sheet, net in signal_graph._dbc(db)["name2"].get(_RELAYED, []):
        if (cond_tree._producers(db, sheet).get(net) or {}).get("code") in ALARMED:
            return db, sheet, net
    return ()


def _upright(out: End) -> tuple:
    """The signal an output that goes off for it is made of: TURBINE TRIPPED for "TURB TRIP
    1(OFF TO TRIPPED)", which is that turned round, and held off while the controller starts."""
    db, sheet, net, seen = out.db, out.sheet, out.net, set()
    while net and net not in seen:
        seen.add(net)
        sheet = dcs_links.written(db).get(net, sheet)
        producer = cond_tree._producers(db, sheet).get(net) or {"code": "", "ins": []}
        feeds = [feed for feed, inverted in producer["ins"] if feed and not inverted]
        if feeds and (cond_tree._sem().get(producer["code"]) or {}).get("op") == "NOT":
            return db, dcs_links.written(db).get(feeds[0], sheet), feeds[0]
        net = next((feed for feed in feeds
                    if _OFF_TO.search(signal_graph._name_of(db, sheet, feed).upper())), "")
    return ()


# ── one way and the other ────────────────────────────────────────────────────

_FROM: dict = {}
_TO: dict = {}


def wired_from(db: str, net: str, paths: dict) -> list:
    """[(controller, sheet, net)] of the signal another controller gives an input."""
    dbs = tuple(sorted(paths.values()))
    if (db, net, dbs) not in _FROM:
        end = _ends(db)[0].get(net)
        _FROM[db, net, dbs] = _sent(end, dbs) if end else []
    return _FROM[db, net, dbs]


def wired_to(db: str, sheet, net: str, paths: dict) -> list:
    """[(controller, input)] a signal is wired to."""
    dbs = tuple(sorted(paths.values()))
    if dbs not in _TO:
        _TO[dbs] = defaultdict(list)
        for reader in dbs:
            for point_net in _ends(reader)[0]:
                for path, on, sent in wired_from(reader, point_net, paths):
                    _TO[dbs][path, None if dcs_links.REGISTER.match(sent) else on, sent].append((reader, point_net))
    return _TO[dbs].get((db, None if dcs_links.REGISTER.match(net) else sheet, net), [])
