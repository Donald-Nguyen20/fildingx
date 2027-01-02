"""core/plant_history.py -- what the plant recorded, loaded once and kept (Tools -> Load Data).

The history of the operator stations (TOSMAP, Long Term Data) is a file an hour,
"HD20231011_150000GMT.DSH", 86 MB, with every signal of one unit: 26,873 of Unit 1. `load` takes
what is in one into paths.PLANT_HISTORY, 14 MB an hour, and the file is not needed again. Qt-free;
the DSH files are only read.

The layout of a DSH was read from files of the plant (2023-10-11): a header, 568 bytes a signal,
24 bytes a record. A signal is recorded when it changes, and once more at the start of every hour,
so an hour stands by itself and what a signal is at any moment is the last record before it.

Times are kept in seconds since 1970 as the file has them, GMT, and given by the clock of the plant
(PLANT_CLOCK). That the files are in GMT is in their names and shows in the air temperature, lowest
at 21:00-23:00 of theirs, 4:00-6:00 here.
"""
from __future__ import annotations

import mmap
import os
import sqlite3
import struct
import zlib
from array import array
from bisect import bisect_right
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
from typing import NamedTuple

PLANT_CLOCK = 7 * 3600              # seconds the plant's clock is ahead of GMT

_MARK = b"DS_HIST_FILE"
_TAGS_AT, _TAG_SIZE = 65536, 568
_RECORDS_AT, _RECORD_SIZE = 22_806_528, 24
_BAD = 0x03000000                   # of a record's status: station bad, or poor
_STEADY = 10.0                      # seconds after which a value is drawn as held, then stepped
_NAN = float("nan")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS signal(id INTEGER PRIMARY KEY, name TEXT UNIQUE, label TEXT, unit TEXT, cpu TEXT);
CREATE TABLE IF NOT EXISTS hour(id INTEGER PRIMARY KEY, plant TEXT, begins INTEGER, ends INTEGER, records INTEGER,
                                UNIQUE(plant, begins));
CREATE TABLE IF NOT EXISTS sample(hour INTEGER, signal INTEGER, data BLOB, PRIMARY KEY(hour, signal)) WITHOUT ROWID;
"""


class Period(NamedTuple):
    """Hours of one unit that follow each other without a gap."""
    plant: str                      # "1" or "2", the unit
    begins: int                     # seconds since 1970, GMT
    ends: int
    hours: tuple                    # the hours' numbers, in time


class Name(NamedTuple):
    id: int
    name: str                       # "10HAD32CL001XQ01.out"
    label: str                      # "SDT LVL A"
    unit: str
    cpu: str                        # the controller it comes from
    moved: bool                     # whether it was recorded more than once in an hour


def _open(db: str) -> sqlite3.Connection:
    con = sqlite3.connect(db, timeout=60)
    con.executescript(_SCHEMA)
    return con


# ── one file ─────────────────────────────────────────────────────────────────

def _text(raw: bytes) -> str:
    return raw.split(b"\0", 1)[0].decode("utf-8", "replace").strip()


def _packed(offsets: list, values: list) -> bytes:
    """Milliseconds into the hour and values. One record, which most signals have, is as it
    stands; more are written as steps of time, like bytes side by side, which packs a third
    better."""
    if len(offsets) == 1:
        return struct.pack("<If", offsets[0], values[0])
    steps = array("I", [offsets[0]] + [b - a for a, b in zip(offsets, offsets[1:])]).tobytes()
    figures = array("f", values).tobytes()
    return zlib.compress(b"".join(part[i::4] for part in (steps, figures) for i in range(4)), 6)


def _unpacked(data: bytes) -> tuple:
    if len(data) == 8:
        offset, value = struct.unpack("<If", data)
        return [offset], [value]
    raw = zlib.decompress(data)
    n = len(raw) // 8
    mixed = bytearray(len(raw))
    for i in range(4):
        mixed[i:4 * n:4] = raw[i * n:(i + 1) * n]
        mixed[4 * n + i::4] = raw[(4 + i) * n:(5 + i) * n]
    offsets, at = [], 0
    for step in array("I", bytes(mixed[:4 * n])):
        at += step
        offsets.append(at)
    return offsets, array("f", bytes(mixed[4 * n:])).tolist()


def _read(path: str) -> tuple:
    """(begins, ends, records, [(name, label, unit, cpu, packed samples)]) of a DSH file."""
    if os.path.getsize(path) < _RECORDS_AT:
        raise ValueError("it is not a history file (DSH), or cut short")
    with open(path, "rb") as file, closing(mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ)) as held:
        if held[:len(_MARK)] != _MARK:
            raise ValueError("it is not a history file (DSH)")
        begins, ends, tags, records = struct.unpack_from("<4I", held, 324)
        raw = held[_RECORDS_AT:_RECORDS_AT + records * _RECORD_SIZE]
        heads = held[_TAGS_AT:_TAGS_AT + tags * _TAG_SIZE]
    if not records or len(raw) < records * _RECORD_SIZE:
        raise ValueError("it is cut short: copy it again")
    words = memoryview(raw).cast("I")
    seconds, status = words[::6].tolist(), words[2::6].tolist()
    thousandths = memoryview(raw).cast("H")[2::12].tolist()
    values = memoryview(raw).cast("d")[2::3].tolist()
    signals = []
    for at in range(0, len(heads), _TAG_SIZE):
        head = heads[at:at + _TAG_SIZE]
        first, count = struct.unpack_from("<2I", head, 468)
        here = range(first, min(first + count, records))
        offsets = [max(0, (seconds[i] - begins) * 1000 + thousandths[i]) for i in here]
        if not offsets:
            continue
        if any(b < a for a, b in zip(offsets, offsets[1:])):
            here = [i for _offset, i in sorted(zip(offsets, here))]
            offsets.sort()
        signals.append((_text(head[:44]), _text(head[72:156]), _text(head[364:384]), _text(head[408:420]),
                        _packed(offsets, [_NAN if status[i] & _BAD else values[i] for i in here])))
    return begins, ends, records, signals


def load(db: str, path: str) -> bool:
    """Take a DSH file in; False when its hour is there already. An hour that was copied while
    the plant still wrote it gives way to one with more in it."""
    begins, ends, records, signals = _read(path)
    plant = Counter(name[:1] for name, *_more in signals if name[:1] in "12").most_common(1)
    plant = plant[0][0] if plant else ""
    with closing(_open(db)) as con, con:
        there = con.execute("SELECT id, records FROM hour WHERE plant = ? AND begins = ?", (plant, begins)).fetchone()
        if there and there[1] >= records:
            return False
        if there:
            _drop(con, [there[0]])
        hour = con.execute("INSERT INTO hour(plant, begins, ends, records) VALUES (?,?,?,?)",
                           (plant, begins, ends, records)).lastrowid
        con.executemany("INSERT INTO signal(name, label, unit, cpu) VALUES (?,?,?,?) ON CONFLICT(name) DO UPDATE SET "
                        "label = excluded.label, unit = excluded.unit, cpu = excluded.cpu", (s[:4] for s in signals))
        ids = dict(con.execute("SELECT name, id FROM signal"))
        con.executemany("INSERT OR REPLACE INTO sample VALUES (?,?,?)",
                        sorted((hour, ids[name], data) for name, _label, _unit, _cpu, data in signals))
    return True


# ── what is there ────────────────────────────────────────────────────────────

def periods(db: str) -> list:
    """[Period], the latest first."""
    if not os.path.isfile(db):
        return []
    out = []
    with closing(_open(db)) as con:
        for plant, begins, ends, hour in con.execute("SELECT plant, begins, ends, id FROM hour ORDER BY plant, begins"):
            if out and out[-1].plant == plant and begins <= out[-1].ends:
                out[-1] = out[-1]._replace(ends=ends, hours=(*out[-1].hours, hour))
            else:
                out.append(Period(plant, begins, ends, (hour,)))
    return sorted(out, key=lambda p: p.begins, reverse=True)


def names(db: str, period: Period) -> list:
    """[Name] of every signal recorded in a period."""
    moved = {}
    with closing(_open(db)) as con:
        for hour in period.hours:
            for signal, size in con.execute("SELECT signal, length(data) FROM sample WHERE hour = ?", (hour,)):
                moved[signal] = moved.get(signal, False) or size != 8
        return [Name(*row, moved[row[0]]) for row in con.execute("SELECT id, name, label, unit, cpu FROM signal")
                if row[0] in moved]


def samples(db: str, period: Period, signal: int) -> tuple:
    """(times, values) of a signal over a period, by the plant's clock; nan where the station
    called the value bad. A value that stood for a while is given again just before the next one,
    so that a line drawn through them steps where the signal did."""
    times, values = [], []

    def hold(until: float) -> None:
        if times and until - times[-1] > _STEADY and values[-1] == values[-1]:
            times.append(until)
            values.append(values[-1])
    with closing(_open(db)) as con:
        for hour in period.hours:
            row = con.execute("SELECT begins, data FROM hour JOIN sample ON sample.hour = hour.id "
                              "WHERE hour.id = ? AND signal = ?", (hour, signal)).fetchone()
            if row is None:
                continue
            for offset, value in zip(*_unpacked(row[1])):
                at = row[0] + PLANT_CLOCK + offset / 1000
                hold(at - 1)
                times.append(at)
                values.append(value)
    hold(period.ends + PLANT_CLOCK)
    return times, values


def state(db: str, plant: str, when: float) -> list:
    """[(name, controller, value)] of all that was recorded of a unit, as it stood at a moment (seconds
    since 1970, GMT): of each signal the last record until then, but for those the station called bad.
    LookupError where no hour that is loaded holds the moment."""
    if not os.path.isfile(db):
        raise LookupError("no history of the plant is loaded (Tools, Load Data)")
    with closing(_open(db)) as con:
        hour = con.execute("SELECT id, begins FROM hour WHERE plant = ? AND begins <= ? AND ends >= ? "
                           "ORDER BY begins DESC", (plant, when, when)).fetchone()
        if hour is None:
            there = ["%s to %s" % (clock(p.begins), clock(p.ends)) for p in periods(db) if p.plant == plant]
            raise LookupError("%s is in no hour loaded of Unit %s; loaded: %s" % (
                clock(when), plant, ", ".join(there) or "nothing"))
        out, until = [], (when - hour[1]) * 1000
        for name, cpu, data in con.execute("SELECT name, cpu, data FROM sample JOIN signal ON signal.id = sample.signal "
                                           "WHERE hour = ?", (hour[0],)):
            offsets, values = _unpacked(data)
            value = values[max(bisect_right(offsets, until) - 1, 0)]
            if value == value:
                out.append((name, cpu, value))
    return out


def clock(when: float) -> str:
    """A moment by the plant's clock: "2023-10-12 07:30"."""
    there = datetime.fromtimestamp(when + PLANT_CLOCK, timezone.utc)
    return there.strftime("%Y-%m-%d %H:%M:%S" if there.second else "%Y-%m-%d %H:%M")


def moment(text: str) -> float:
    """The moment such a text says; ValueError where it says none."""
    return datetime.fromisoformat(text.strip()).replace(tzinfo=timezone.utc).timestamp() - PLANT_CLOCK


def _drop(con: sqlite3.Connection, hours) -> None:
    for hour in hours:
        con.execute("DELETE FROM sample WHERE hour = ?", (hour,))
        con.execute("DELETE FROM hour WHERE id = ?", (hour,))


def remove(db: str, period: Period) -> None:
    """Take a period out, and give its room on the disk back."""
    with closing(_open(db)) as con:
        with con:
            _drop(con, period.hours)
        con.execute("VACUUM")
