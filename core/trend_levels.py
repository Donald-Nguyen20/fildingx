"""
core/trend_levels.py — the alarm, trip and interlock levels of the signals in a
trend export, and when each signal passed them.

Data Brain's Trend Data draws them over the curves (ui/claude_assistant/
trend_chart.py) and tells the diagnosis what passed first, worked out from every
sample instead of read off a thinned table by the model. Levels come from the
set point lists (core/tag_measures.py) and from the fixed alarm blocks of the
DCS (core/tag_dcs.py). Qt-free; everything is only read.

A level drawn on the wrong curve is worse than none, so one is drawn only when:
- the column holds the measured value. The plant's long term data names a
  column "<KKS tag><signal>.<point>", and one controller has a dozen points:
  ".mvs" is its output, ".rf1" its set value, ".mlv" a limit (_measured).
- the units are the same, or convert (MPa and kPa). Gauge and absolute do not:
  17 kPaa is a condenser alarm, 17 kPag is nonsense there.
- both are the value itself, or both a difference, or both an average: the feed
  pump's barrel temperature 10LAC10CT058 is 250 degC full scale and its only
  DCS alarm, on the same tag, is H 20 degC of a top to bottom difference.
- their names do not contradict each other. The boiler's list gives the outlet
  temperature 10HFC20CT021 (0-150 degC) an "INLET TEMPERATURE>=300" as well.
- the list gives a plain figure. "NWL+160 mm", "F(x2) (Refer to Attachment-4)"
  and levels that change with speed or load are named, not drawn.
Two sources that disagree are both drawn, each named: never pick one.

Measured against the plant's own history (26,873 signals, 2023-10-11) on
2026-12-25: 5,825 signals have a unit, 520 of them on a tag with a fixed DCS
alarm block (514 in its unit, 444 under its very name), and 658 tags have points
in a set point list. 740 signals get a level drawn; every one lies in the
signal's display range but two the list itself has wrong (a 1 m tank "low" at
20 m).
"""
import math
import re
from typing import NamedTuple

from core import kks

KINDS = ("Trip", "Interlock", "Alarm")


class Level(NamedTuple):
    kind: str           # "Trip", "Interlock", "Alarm"
    side: str           # "H" passed at or above, "L" at or below, "" not said
    name: str           # "Trip HH"
    value: float        # in the unit of the trend
    text: str           # as its source writes it: "0.5 MPa"
    source: str         # "DCS BSQ A, sheet 12-3"; "<list>, page 14"
    note: str           # the signal it is given for when named otherwise, a condition


class Levels(NamedTuple):
    drawn: tuple        # Level, the most serious first
    left_out: tuple     # "Alarm H NWL+160 mm (<list>, page 3)": given, not drawn


class Pass(NamedTuple):
    first: float        # when it was first past the level
    at_start: bool      # it was already, when the data begins
    times: int          # how often it went past
    total: float        # seconds past it, all together
    peak: float         # the furthest value reached past it
    peak_at: float


NONE = Levels((), ())


# ── units ────────────────────────────────────────────────────────────────────

# {unit as written, plain: (what it measures, how many of the first unit)}
_UNITS = {}
for _kind, _names in {
    "temperature": {"degc": 1, "°c": 1, "℃": 1, "degreec": 1, "degree": 1, "c": 1},
    "pressure": {"kpa": 1, "kpag": 1, "mpa": 1000, "mpag": 1000, "bar": 100, "barg": 100,
                 "mbar": .1, "pa": .001, "psi": 6.894757, "psig": 6.894757,
                 "mmh2o": .00980665, "mmh20": .00980665, "mmaq": .00980665,
                 "kg/cm2": 98.0665, "kg/cm2g": 98.0665},
    "absolute pressure": {"kpaa": 1, "kpaabs": 1, "mpaa": 1000, "bara": 100, "mbara": .1},
    "vibration velocity": {"mm/s": 1, "mm/srms": 1, "cm/s": 10},
    "vibration, peak to peak": {"umpp": 1, "µmpp": 1, "mmpp": 1000},
    "length": {"mm": 1, "cm": 10, "m": 1000},
    "mass flow": {"t/h": 1, "ton/h": 1, "tph": 1, "kg/h": .001, "kg/s": 3.6},
    "flow": {"m3/h": 1, "l/min": .06, "lpm": .06},
    "speed": {"rpm": 1, "r/min": 1, "min-1": 1},
    "current": {"a": 1, "ka": 1000, "ma": .001},
    "voltage": {"v": 1, "kv": 1000},
    "power": {"kw": 1, "mw": 1000},
    "reactive power": {"kvar": 1, "mvar": 1000},
}.items():
    for _name, _factor in _names.items():
        _UNITS[_name] = (_kind, _factor)


def _plain_unit(text: str) -> str:
    t = re.sub(r"[\s.]", "", (text or "").lower()).replace("μ", "µ")
    t = re.sub(r"p-p", "pp", t)
    t = t.replace("³", "3").replace("²", "2")
    t = re.sub(r"[()\[\]]", "", t)
    return re.sub(r"/(hr|sec)(?=$|rms)", lambda m: "/" + m.group(1)[0], t)


def known_unit(text: str) -> bool:
    return _plain_unit(text) in _UNITS or _plain_unit(text) in (
        "%", "hz", "pf", "ph", "ppm", "ntu", "us/cm", "µs/cm", "ug/l", "mg/l", "mg/nm3", "degf")


def factor(unit: str, into: str):
    """What a figure in unit is multiplied by to be in the other, or None when
    the two do not measure the same thing."""
    a, b = _plain_unit(unit), _plain_unit(into)
    if not a or not b:
        return None
    if a == b:
        return 1.0
    a, b = _UNITS.get(a), _UNITS.get(b)
    return a[1] / b[1] if a and b and a[0] == b[0] else None


# ── which signal a level is for ──────────────────────────────────────────────

_POINT = re.compile(r"\.([a-z]\w*)$", re.I)
_MEASURED = re.compile(r"out|spv|rfv|pv|s\dv", re.I)
_NOT_MEASURED = re.compile(
    r"\b(SV|MV|SETP|SETPOINT|SET SIG|BIAS|CMD|DEMAND|POSN|POSITION|HOURS|GAIN)\s*$", re.I)
_DERIVED = (("difference", re.compile(r"\b(DEV|DEVN|DEVIATION|DIF|DIFF|DIFFERENCE|DIFFERENTIAL|DP)\b")),
            ("average", re.compile(r"\b(AVE|AVG|AVERAGE)\b")),
            ("change", re.compile(r"\b(RATE OF CHANGE|CHANGE RATE)\b")))
_ENDS = tuple((re.compile(rf"(?<![A-Z])({a})(?![A-Z])"), re.compile(rf"(?<![A-Z])({b})(?![A-Z])")) for a, b in (
    ("I/L|INL|INLET|SUCT|SCTN|SUCTION", "O/L|OTL|OUTLET|OULET|DSCH|DISCHARGE"),
    ("DE", "NDE"), ("UPR|UPPER|TOP|TP", "LWR|LOWER|BTM|BOTTOM"), ("LEFT", "RIGHT")))


def _measured(name: str, label: str) -> bool:
    """Whether the column is the measurement and not a set value, an output or
    a limit of the controller that has the same tag."""
    point = _POINT.search(name)
    if point and not _MEASURED.fullmatch(point.group(1)):
        return False
    return not (re.search(r"YQ\d\d", name) or _NOT_MEASURED.search(label))


def _of_another(row, tag: str) -> bool:
    """Whether a row found by its TAG NO is another instrument's: the FGD list
    copies 10HTW01AC001 down that column beside a TAG NO (Instrument) of its own."""
    for head, cell in row.cells:
        if "INSTRUMENT" in head.upper():
            m = kks.KKS_RE.search(cell.upper())
            if m and not kks.norm(m.group(0)).startswith(tag):
                return True
    return False


def _derived(text: str) -> set:
    return {name for name, rx in _DERIVED if rx.search(text.upper())}


def _opposite(a: str, b: str) -> bool:
    """Whether one name says inlet where the other says outlet, and so on."""
    a, b = a.upper(), b.upper()
    for one, other in _ENDS:
        in_a = bool(one.search(a)), bool(other.search(a))
        in_b = bool(one.search(b)), bool(other.search(b))
        if in_a in ((True, False), (False, True)) and in_b == in_a[::-1]:
            return True
    return False


def _plain(text: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", (text or "").upper())


# ── the levels ───────────────────────────────────────────────────────────────

_FIGURE = re.compile(r"^\s*(<=|>=|\+/-|[<>≤≥±+\-])?\s*(\d[\d,]*(?:\.\d+)?|\.\d+)\s*(\([^)]*\))?\s*(\D.*|)$")


def _figure(text: str):
    """(sign, figure, condition, unit) of a level as a list writes it, or None
    when it is not one plain figure: "95 degC", "≥650 t/h", "3150 (105%) rpm"."""
    m = _FIGURE.match(text)
    if not m or re.search(r"\d", re.sub(r"(?i)h20|h2o|m3|cm2", "", m.group(4))):
        return None
    sign = m.group(1) or ""
    number = float(m.group(2).replace(",", ""))
    return sign, -number if sign == "-" else number, m.group(3) or "", m.group(4).strip()


def _side(level: str, sign: str, name: str) -> str:
    """The side a level lies on: from "Trip HH", else from the sign its figure
    or its signal's name has ("PULVERIZER B OUTLET TEMPERATURE>=110")."""
    m = re.search(r"\b(H|L)\1*\b", level)
    if m:
        return m.group(1)
    m = re.search(r"(<=|>=|[<>≤≥])\s*\d", name)
    sign = sign or (m.group(1) if m else "")
    return "H" if sign in (">", ">=", "≥") else "L" if sign in ("<", "<=", "≤") else ""


def _from_lists(rows, read_as: str, tag: str, label: str, unit: str) -> tuple:
    """([Level], [(tag_data.Key or None, "given, not drawn")]) of one signal's
    rows in the set point lists."""
    from core import tag_data, tag_measures
    rows = [r for r in rows if not _of_another(r, read_as)]
    keys = [k for k in tag_data.measurement_keys(rows)
            if k.label.split(" ")[0] in KINDS and "reset" not in k.label]
    named = [(k, tag_measures.signal_name(k, read_as)) for k in keys]
    own = {k.row.doc for k, name in named if _plain(name) == _plain(label)}
    drawn, left = [], []
    for k, name in named:
        if k.row.doc in own and _plain(name) != _plain(label):
            continue                    # this list has a row for the very signal
        if _derived(name) != _derived(label):
            continue                    # the alarm of a difference, on the value itself
        source = f"{k.row.doc}, page {k.row.page}"
        if read_as != tag:
            source += f", as Unit 1's {read_as}"
        if _opposite(name, label):
            left.append((k, f'{k.label} {k.value}, given for "{name}" ({source})'))
            continue
        found = _figure(k.value)
        scale = factor(found[3], unit) if found else None
        if found and not unit and known_unit(found[3]):
            scale = 1.0
        if scale is None:
            # Another quantity of the same tag (a generator's MW beside its kV)
            # is not this signal's; a level written as a formula may be.
            if not found or not found[3] or _plain(name) == _plain(label):
                left.append((k, f"{k.label} {k.value} ({source})"))
            continue
        sign, value, condition, _unit = found
        notes = [name] if _plain(name) != _plain(label) and name else []
        notes += [n for n in (condition, k.note if k.label.startswith("Trip") else "") if n]
        if not unit:
            notes.append(f"the file gives no unit: taken to be {found[3]}")
        for side, v in ((("H", value), ("L", -value)) if sign in ("±", "+/-")
                        else ((_side(k.label, sign, name), value),)):
            drawn.append(Level(k.label.split(" ")[0], side, k.label, v * scale, k.value,
                               source, " · ".join(notes)))
    # A high level at or under a low one of the same list: one of them is wrong.
    wrong = {id(x) for a in drawn for b in drawn
             if a.side == "H" and b.side == "L" and a.value <= b.value and a.source == b.source
             and "Interlock" not in (a.kind, b.kind) for x in (a, b)}
    left += [(None, f"{x.name} {x.text}: its high and low levels contradict ({x.source})")
             for x in drawn if id(x) in wrong]
    return [x for x in drawn if id(x) not in wrong], left


def _from_dcs(alarms, label: str, unit: str) -> list:
    own = [a for a in alarms if _plain(a.name) == _plain(label)]
    out = []
    for a in own or alarms:
        if not own and _derived(a.name) != _derived(label):
            continue
        scale = factor(a.unit, unit) if unit else 1.0 if known_unit(a.unit) else None
        if scale is None:
            continue
        note = "" if own else a.name
        if not unit:
            note = " · ".join(n for n in (note, f"the file gives no unit: taken to be {a.unit}") if n)
        for level, value in a.levels:
            out.append(Level("Alarm", level[0], f"Alarm {level}", float(value) * scale,
                             f"{value} {a.unit}".strip(), f"DCS {a.cpu}, sheet {a.sheet}", note))
    return out


def _merged(levels) -> tuple:
    """Each figure once, under its most serious name, with all its sources."""
    out = {}
    for lv in sorted(levels, key=lambda lv: KINDS.index(lv.kind)):
        key = (lv.side, f"{lv.value:.6g}")
        # An interlock keeps its own line: what it starts is not an alarm.
        if lv.kind == "Interlock":
            key += ("Interlock",)
        if key in out:
            first = out[key]
            if lv.source not in first.source:
                out[key] = first._replace(source=f"{first.source}; {lv.source}")
        else:
            out[key] = lv
    return tuple(out.values())


def find(db_path: str, folder: str, signals, latest_only: bool = True) -> list:
    """[Levels] of the signals, in their order. Each signal has .tag, .name (the
    column's heading), .label (its description) and .unit. db_path or folder may
    be "". Reads the set point lists' pages that name the tags: 0.1-0.3 s a tag."""
    from core import tag_dcs, tag_measures
    wanted = [bool(s.tag) and not s.digital and _measured(s.name, s.label or s.name) for s in signals]
    tags = sorted({s.tag for s, w in zip(signals, wanted) if w})
    rows = tag_measures.list_rows(db_path, tags, latest_only) if db_path and tags else {}
    alarms = {}
    if folder:
        for tag in tags:
            try:
                alarms[tag] = [a for a in tag_dcs.alarms(folder, tag) if a.tag == tag]
            except Exception:
                break                   # the DCS folder moved: the lists still speak
    out = []
    for s, w in zip(signals, wanted):
        if not w:
            out.append(NONE)
            continue
        label = s.label or s.name
        listed, read_as = rows.get(s.tag, ((), s.tag))
        drawn, left = _from_lists(listed, read_as, s.tag, label, s.unit)
        drawn = _merged(drawn + _from_dcs(alarms.get(s.tag, ()), label, s.unit))
        # "NWL+160 mm" beside the DCS's own 160 mm says nothing more.
        given = {f"{abs(lv.value):g}" for lv in drawn}
        left = [text for k, text in left if k is None or
                not set(re.findall(r"\d+(?:\.\d+)?", k.value)) & given]
        out.append(Levels(drawn, tuple(dict.fromkeys(left))))
    return out


# ── when they were passed ────────────────────────────────────────────────────

def passed(times, values, level: Level):
    """When a signal was past a level, or None when it never was, or when the
    source does not say on which side it lies. values holds nan where the data
    has a gap, which ends a passage without counting as a return."""
    if not level.side:
        return None
    high = level.side == "H"
    first = peak = peak_at = None
    at_start = past = False
    count, total, before, seen = 0, 0.0, None, False
    for t, v in zip(times, values):
        if past and before is not None:
            total += t - before
        before = t
        if math.isnan(v):
            before = None
            continue
        now = v >= level.value if high else v <= level.value
        if now:
            if not past:
                count += 1
                if first is None:
                    first, at_start = t, not seen
            if peak is None or (v > peak if high else v < peak):
                peak, peak_at = v, t
        past, seen = now, True
    return None if first is None else Pass(first, at_start, count, total, peak, peak_at)


def changes(times, values) -> list:
    """[(state, first time, how often)] of an on/off signal, in time order."""
    found, last = {}, None
    for t, v in zip(times, values):
        if math.isnan(v):
            continue
        if last is not None and v != last:
            first, n = found.get(v, (t, 0))
            found[v] = (first, n + 1)
        last = v
    return sorted(((int(v), t, n) for v, (t, n) in found.items()), key=lambda c: c[1])
