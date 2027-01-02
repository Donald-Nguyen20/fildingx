"""core/block_info.py -- what one block of a logic sheet is and what it is set to.

For the card a click on a block opens (ui/block_card.py): the manual's description, what
each of its settings means, its limits, and the shape of what it does where it has one (a
function generator's curve, a timer's wave).

The names of the settings and the pins are the manuals' own (dcs_words/block_names.txt); those
of timers, comparisons and alarms say what the simulation does with them, from the tables it
works with (core/logic_blocks.py). The ranges and
defaults are the vendor's (DEF/SR21E/macro_param.csv, read by
ui/dcs_logic/block_params.py). The descriptions are copied from the two macro manuals
(ui/dcs_logic/macro_manual.json, manual_index.json, module_docs.json). All of those are
the vendor's, and DEF/ is not in git: without it the card shows what it can. Qt-free.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import unicodedata
from functools import lru_cache
from typing import NamedTuple

import paths
from core import control_blocks, logic_blocks as lb, logic_devices
from core.logic_net import Block
from ui.dcs_logic import block_params, dbreader, def_sim, macro_def, sheet_render, signal_graph

_DATA = os.path.dirname(def_sim.__file__)

# What the simulation makes of a block (ui/block_card.py says it in so many words).
WORKED = "worked"           # by the rules of core/logic_blocks.py
CONTROL = "control"         # an integral, a filter, a PID: in time, by core/control_blocks.py
STATION = "station"         # an operator station, by the vendor's instruction body
CONVERT = "convert"         # a register turned into signals or back (core/sheet_sim.py)
OPENED = "opened"           # a device block, replaced by what is inside it
UNKNOWN = "unknown"         # nobody has written it down: its outputs stay unknown

_ENDLESS = 99999999.0       # what the vendor writes for "no limit" on a setting
# A letter of a formula, which the manuals' pages give twice over.
_DOUBLED = re.compile("([\U0001d400-\U0001d7ff])\\1")
# What a setting in letters is, by the default the vendor gives it.
_WORDS = (("-", "Block label"), ("Unit", "Unit"), ("AUT", "Button label"), ("MAN", "Button label"),
          ("INC", "Button label"), ("DEC", "Button label"))

# The operator stations def_sim runs from TAG_MCR.DEF.
STATIONS = frozenset(("820A", "820B", "820C", "820D", "820E", "820F", "8210", "8211", "8304", "8305"))
# Integer to sixteen signals, sixteen signals to an integer, a figure rounded to an integer.
TO_BITS, FROM_BITS, ROUND = "40B6", "40B7", "1020"
CONVERTERS = frozenset((TO_BITS, FROM_BITS, ROUND))


# A setting the design takes from a signal of the same controller: it holds the register's address.
_REGISTER = re.compile(r"[A-Z]{2}\d{4}")


class Setting(NamedTuple):
    number: str             # the parameter's number in the design database
    name: str               # what it means; "" where no paper says
    value: str              # as the drawing holds it
    default: str
    low: str
    high: str
    figure: bool            # a number, which a simulation can be given another of
    register: bool          # the value is the address of the signal that gives the figure


class Pin(NamedTuple):
    number: int
    name: str               # as the vendor calls it; "" where nobody does
    out: bool
    net: str                # the net of the sheet it is on; "" where it is not connected
    inverted: bool


class About(NamedTuple):
    code: str
    name: str
    said: str               # the manual's description, "" without it
    how: str                # WORKED, STATION, ... above
    settings: tuple         # of Setting
    curve: tuple            # ((x, y), …) of a function generator
    wave: tuple             # ((label, ((t, 0/1), …)), …) of a timer, t in its set time
    delay: float | None     # the set time of a timer, in seconds


@lru_cache(maxsize=None)
def _json(name: str) -> dict:
    try:
        with open(os.path.join(_DATA, name), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


@lru_cache(maxsize=None)
def _manual_names() -> dict:
    """{(code, "set" or "pin"): {number: name}}"""
    out: dict = {}
    path = paths.block_names()
    if path is None:
        return out
    with open(path, encoding="utf-8") as f:
        for line in f:
            head, *entries = [part.strip() for part in line.split(" | ")]
            if entries and not head.startswith("#"):
                out[tuple(head.split())] = {int(no): name for no, name in (e.split(" ", 1) for e in entries)}
    return out


@lru_cache(maxsize=None)
def _catalog() -> dict:
    return {str(m.get("code", "")).upper(): m for m in _json("macro_catalog.json").get("macros", ())}


def name_of(code: str, symbol: str = "") -> str:
    """The vendor's name of a block."""
    known = _catalog().get(code, {}).get("name")
    if known:
        return known
    spec = _json("macro_pins.json").get(symbol) or {}
    return spec.get("name") or symbol or code


def _said(code: str) -> str:
    parts = []
    text = (_json("macro_manual.json").get("by_code", {}).get(code, {}).get("explain")
            or _json("manual_index.json").get("codes", {}).get(code, {}).get("explain") or "")
    if code in control_blocks.CODES:            # its formula comes off the page in pieces: control_blocks.rule has it
        text = text.replace("(Example)", "")
        text = text[text.find("NOTE"):] if text.startswith("SW") and "NOTE" in text else \
            "" if text.startswith("SW") else text
    if text.strip():
        parts.append(text.strip())
    card = _json("module_docs.json").get(code)
    if isinstance(card, dict):
        parts += [str(card[key]).strip() for key in ("title", "what", "explain") if card.get(key)]
    return unicodedata.normalize("NFKC", _DOUBLED.sub(r"\1", "\n\n".join(parts)))


def _names(code: str) -> dict:
    """{parameter number: what it means}"""
    out: dict = {}
    card = _json("module_docs.json").get(code)
    for entry in card.get("params", ()) if isinstance(card, dict) else ():
        if entry.get("label"):
            out[str(entry.get("no"))] = entry["label"]
    out.update({str(no): name for no, name in _manual_names().get((code, "set"), {}).items()})
    kind = lb.KINDS.get(code, "")
    if code in lb.TIMERS and code not in lb._TIME_ON_PIN and code != lb._ONE_CYCLE:
        what = {"on_delay": "On delay", "off_delay": "Off delay"}.get(kind, "Pulse length")
        unit = "min" if lb.TIMERS[code][1] == 60.0 else "s"
        out["1" if code in lb._TIME_FIRST else "2"] = f"{what}, {unit}"
    if code == lb._SWITCH:
        out["2"] = "Position (0 or 1)"
    elif code in lb._SETTINGS:
        out[lb._SETTINGS[code]] = "Value"
    if code in lb._COMPARE:
        side, on, off = lb._COMPARE[code]
        if isinstance(on, str):
            out[on] = "Comes on at" + (" or above" if side == "high" else " or below")
        if isinstance(off, str) and off != on:
            out[off] = "Goes off again at"
    if code in lb._APART:
        out.update({"2": "Comes on at a difference of", "3": "Goes off again at"})
    if code in lb._FIXED:
        made = macro_def.pins_of(code).get("out", {})
        for pin, (side, where, wait, band) in lb._FIXED[code][1].items():
            level = made.get(pin) or ("High" if side == "high" else "Low") + f" (pin {pin})"
            out.update({str(where): f"{level} level", str(wait): f"{level} delay, s",
                        str(band): f"{level} dead band"})
    if code in lb._VARIABLE:
        made = macro_def.pins_of(code).get("out", {})
        for pin, (side, _where, wait, band) in lb._VARIABLE[code][1].items():
            level = made.get(pin) or ("High" if side == "high" else "Low") + f" (pin {pin})"
            out.update({str(wait): f"{level} delay, s", str(band): f"{level} dead band"})
    if code in lb._CURVES:
        count, first = lb._CURVES[code]
        if isinstance(count, str):
            out[count] = "Number of points"
        for i in range(16):
            out.setdefault(str(first + 2 * i), f"X{i + 1}")
            out.setdefault(str(first + 1 + 2 * i), f"Y{i + 1}")
    return out


def is_register(value: str) -> bool:
    """Whether a setting is no figure but the address of the signal that gives it."""
    return _REGISTER.fullmatch(value.strip()) is not None


def called(code: str, where, out: bool = False) -> str:
    """The name of a setting (its number as text) or of a pin, one of the outputs with `out`."""
    if isinstance(where, str):
        return _names(code).get(where, f"setting {where}")
    return _pin_name(code, where, out) or f"pin {where}"


def _pin_name(code: str, number: int, out: bool) -> str:
    """What the manuals call a pin, else the vendor's own file; "" where nobody does."""
    return (_manual_names().get((code, "pin"), {}).get(number)
            or macro_def.pins_of(code).get("out" if out else "in", {}).get(number, ""))


def settings(code: str, par: dict) -> tuple:
    """The settings of one block: what the drawing holds ({number: value}) and what the
    vendor says a block of its kind has."""
    meta = block_params.param_meta().get(code, {})
    names = _names(code)
    numbers = sorted({int(n) for n in par if str(n).isdigit()} | set(meta))
    if code in lb._CURVES:                      # a table has room for points it does not use
        count, first = lb._CURVES[code]
        count = count if isinstance(count, int) else int(lb.number(par.get(count, "")) or 0)
        numbers = [n for n in numbers if n < first + 2 * count]
    out = []
    for number in numbers:
        known = meta.get(number, {})
        value = str(par.get(str(number), ""))
        text = known.get("kind") == "1"         # the vendor's word for "in letters"
        default, low, high = known.get("default", ""), known.get("min", ""), known.get("max", "")
        name = names.get(str(number), "")
        if text:
            name = name or next((said for end, said in _WORDS if default.endswith(end)), "")
            default = "" if default == "0" else default
        bounds = (lb.number(low), lb.number(high))
        if all(limit is not None and abs(limit) >= _ENDLESS for limit in bounds):
            low = high = ""
        register = not text and is_register(value)
        out.append(Setting(str(number), name, value, default, low, high,
                           register or not text and lb.number(value or default) is not None, register))
    return tuple(out)


def how(block: Block) -> str:
    if block.code in STATIONS and def_sim.can_simulate(block.code):
        return STATION
    if block.code in CONVERTERS:
        return CONVERT
    if block.code in control_blocks.CODES:
        return CONTROL
    if logic_devices.opens(block):
        return OPENED
    return UNKNOWN if lb.kind(block) == "opaque" else WORKED


def _wave(kind: str) -> tuple:
    """A timer's input and output over an input that goes on for longer than the set time,
    then for shorter: ((label, ((time, value), …)), …), one unit of time being that time."""
    given = ((0.0, 0), (0.5, 1), (2.2, 0), (3.5, 1), (4.0, 0), (6.0, 0))
    rises = [(at, off) for (at, value), (off, _v) in zip(given, given[1:]) if value]
    on = []                                     # [(from, to)] of the output
    for at, off in rises:
        if kind == "on_delay" and off - at >= 1:
            on.append((at + 1, off))
        elif kind == "off_delay":
            on.append((at, off + 1))
        elif kind in ("pulse", "pulse_either"):
            on.append((at, at + 1))
        elif kind == "pulse_cut":
            on.append((at, min(off, at + 1)))
    out = [(0.0, 0)]
    for start, end in on:
        out += [(start, 1), (end, 0)]
    out.append((6.0, 0))
    return (("Input", given), ("Output", tuple(out)))


def pins(db: str, block: int, code: str, symbol: str) -> tuple:
    """The pins of the block of that number in a design database, which is only read."""
    with contextlib.closing(dbreader.connect(db)) as con:
        rows = list(con.execute("SELECT PINNO, SIGNALID, NOT_SIGN FROM CAD_BLOCK_PIN "
                                "WHERE BLOCK_ID = ? ORDER BY PINNO", (block,)))
    spec = (sheet_render._macro_pins() or {}).get(symbol)
    spec = spec if isinstance(spec, dict) else {}
    out = []
    for at, (number, net, sign) in enumerate(rows):
        made = signal_graph._pin_out(spec, number, at, len(rows))
        out.append(Pin(number, _pin_name(code, number, made), made, dbreader._clean(net), dbreader._clean(sign) == "1"))
    return tuple(out)


def about(code: str, par: dict, symbol: str = "") -> About:
    """What the block of that code, set so, is."""
    block = Block(code, (0, 0), (), (), par, symbol)
    kind = lb.KINDS.get(code, "")
    wave, delay = (), None
    if code in lb.TIMERS:
        delay = lb.delay(block, {})
        if code != lb._ONE_CYCLE:
            wave = _wave(kind)
    curve = lb.points(block) if code in lb._CURVES else ()
    return About(code, name_of(code, symbol), _said(code), how(block), settings(code, par), curve, wave, delay)
