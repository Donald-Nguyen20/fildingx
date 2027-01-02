"""core/recorded_state.py -- the plant as it was recorded, as the state the logic is run from.

What a history file calls a signal is the tag of a block on the operator's screen and what it
shows of it: "10LCH31AA501.ats", the AUTO of that valve. The design databases carry the same tag as
parameter 1 of the block, so the record gives the value of the wire on that pin: `at` turns the record of a
moment (core/plant_history.py) into {signal: value} of the bench's network (core/sheet_sim.py).

Some 17,000 of the 227,000 signals are recorded; `model` has the others follow from them, and the unit
described by hand (core/mills.py) answer where it is one that model knows. Never match by the name of a
signal: names are shared. Checked on 17 hours of Unit 1 (2023-10-11): a block worked out from the recorded
values before it agrees with the record in 97 % of on-off signals and figures. What a step of a
sequence shows (SEQS_TG) is left out, as the pin it stands for is not known. Qt-free.
"""
from __future__ import annotations

import os
import re
from collections import Counter
from dataclasses import replace
from functools import lru_cache
from typing import NamedTuple

import paths
from core import feed_pumps, logic_devices, logic_sim, mills, plant_history, plant_model

# The controller a history file names -> the first two letters of its database.
_FILES = {"UCS": "01", "BMS_A": "03", "BMS_B": "04", "BPS_A": "06", "BPS_B": "07", "BSQ_A": "08", "BSQ_B": "09",
          "TSQ_A": "11", "TSQ_B": "12", "ECS_A": "13", "ECS_B": "14", "ESP": "15", "CWP": "16", "SOE": "17",
          "MT_DEHC": "21", "GACP": "26"}
# What is shown -> the pin of the block it is the value of, as logic_devices names it; "~" the other way round.
_PINS = {"sts": "running", "sps": "stopped", "ats": "auto", "mns": "~auto", "lks": "locked", "lsl": "local",
         "ros": "racked_out", "elf": "fail", "ste": "start_cmd", "spe": "stop_cmd", "trp": "tripped", "os": "opened",
         "cs": "closed", "ope": "open_cmd", "cle": "close_cmd", "trq": "over_torque", "ofs": "opened", "ons": "closed",
         "pcm": "pas", "ocm": "ops", "msc": "complete", "mvs": "value", "svs": "value", "dab": "drive_abnormal",
         "cab": "control_abnormal", "mhv": "high", "mlv": "low", "ord": "override", "sor": "override"}
# The same of the blocks that ask something of a device over the network, by pin number.
_ASKS = {"8240": {"sts": 1, "sps": 2, "ats": 3, "mns": 4, "lsl": 11, "trp": 12, "elf": 13, "ros": 14},
         "823F": {"os": 1, "cs": 2, "ats": 3, "mns": 4, "lsl": 7, "elf": 8},
         "823E": {"os": 1, "cs": 2, "ats": 4, "mns": 5, "lsl": 11, "elf": 12, "trq": 13}}
_LAMPS = re.compile(r"s(\d+)")          # of a selector: which side it stands on, pin n its lamp
_HAS_LAMPS = ("LBP", "8242")
_BIAS = "8211"                          # what it shows is no pin of its own
_MEASURES = "SV_TG"                     # shows the measurement and not pin 1
_ENOUGH = 0.5                           # of the record found in the logic, or it is that of another unit


class Found(NamedTuple):
    when: float                         # seconds since 1970, GMT
    values: dict                        # {signal of the bench's network: value}


def _plain(tag: str) -> str:
    return re.sub(r"[^A-Z0-9-]", "", tag.upper())


@lru_cache(maxsize=1)
def _blocks(plant) -> dict:
    """{tag: the blocks that carry it}."""
    out: dict = {}
    for block in plant.raw.blocks:
        tag = _plain(block.par.get("1") or "") if block.symbol.endswith("_TG") else ""
        if tag:
            out.setdefault(tag, []).append(block)
    return out


def whose(plant) -> str:
    """"1" or "2": whose logic it is."""
    return Counter(tag[0] for tag in _blocks(plant) if tag[0] in "12").most_common(1)[0][0]


def _places(block, shown: str) -> list:
    """[(signal, whether the other way round)] of what a block shows."""
    if shown == "out" and block.symbol != _MEASURES:
        first = min(block.ins, default=None)
        fits = first and first[0] == 1 and block.code != _BIAS and block.symbol not in logic_devices.SCREENS
        return [(first[1], first[2])] if fits else []
    device = logic_devices.DEVICES.get(block.symbol) or logic_devices.SCREENS.get(block.symbol)
    lamp, turned = _LAMPS.fullmatch(shown), False
    if block.code in _ASKS:
        pin = _ASKS[block.code].get(shown)
    elif lamp and device:
        pin = device.pins.get("selected_" + lamp[1])
    elif lamp and (block.symbol.startswith(_HAS_LAMPS) or block.code in _HAS_LAMPS):
        pin = int(lamp[1])
    else:
        name = "measured" if shown == "out" else _PINS.get(shown, "")
        turned, pin = name[:1] == "~", device.pins.get(name.lstrip("~")) if device else None
    return [(signal, inverted != turned) for at, signal, inverted in block.ins if at == pin] + [
        (signal, turned) for at, signal in block.outs if at == pin]


def at(plant, when: float) -> Found:
    """What was recorded at a moment. LookupError where nothing was, or it is another unit's."""
    blocks, unit = _blocks(plant), whose(plant)
    record = plant_history.state(paths.PLANT_HISTORY, unit, when)
    values, met = {}, 0
    for name, cpu, value in record:
        tag, _, shown = name.rpartition(".")
        there = blocks.get(_plain(tag), ())
        met += bool(there)
        file = _FILES.get(cpu, "")
        here = [b for b in there if file and os.path.basename(plant.net.dbs[b.sheet[0]]).startswith(file)] or there
        for signal, turned in _places(here[0], shown) if here else ():
            if turned and value in (0, 1):
                value = 1 - value
            values.setdefault(signal, int(value) if value in (0, 1) and plant.is_on_off(signal) else value)
    if met < _ENOUGH * len(record):
        raise LookupError("what was recorded is not of the plant this DCS logic folder is of")
    return Found(when, values)


def unit(plant, found: Found) -> tuple:
    """(mills.State or None, why there is none) of the unit as it was recorded."""
    values = logic_sim.rest(plant.net, found.values).values
    try:
        return mills.found(plant.net, values), ""
    except feed_pumps.ModelError as exc:
        return None, str(exc)


def model(found: Found, described: plant_model.Model | None) -> plant_model.Model:
    """What the bench starts from: the record, over what the unit `described` by hand says where
    there is one. What follows a demand there begins at the demand, or it would move by itself."""
    if described is None:
        return plant_model.Model(found.values, frozenset(), (), (), modes=frozenset(mills.STATIONS),
                                 found=frozenset(found.values))
    follow = {*described.ramps, *described.follows, *(s for follows in described.follows.values() for s, _share in follows)}
    mine = {signal: value for signal, value in described.given.items() if signal in follow}
    return replace(described, given={**described.given, **found.values, **mine}, found=frozenset(found.values) - mine.keys())
