"""ui/claude_assistant/trend_signals.py -- a trend export read as signals.

trend_import.py turns a file into rows of cells; this finds the time in them,
the heading rows and one signal per column, for the chart (trend_chart.py) and
for the text the diagnosis reads. Qt-free, like trend_import.

Shapes read:
- The plant's Long Term Data viewer (TOSMAP): a title row, then the names
  ("10HAD32CL001XQ01.out"), the descriptions and the units, Date and Time in two
  columns, "*** END OF DATA ***" at the end.
- One heading row over a time column and a column a signal, "TEMP (degC)".
- A list of Time, Tag, Value.

**A blank cell means "as before".** The history records a value only when it
changes, and every signal again at the start of each hour (measured on 2,500 of
its signals: all 2,500 have one there, 2,099 of them only that one), so an export
at 10 s is mostly blanks: 154 values in 6,122 rows for a drain tank's level. The
last value is therefore held, for HOLD at most; past that the data has a gap.
Read as missing, the text handed to the model was nearly empty.
"""
from __future__ import annotations

import datetime
import math
import re
from dataclasses import dataclass, field

from core import kks, tag_data, trend_levels

HOLD = 3900.0               # seconds a value stands for: an hour, and some
_NAN = float("nan")
_EPOCH = datetime.date(1970, 1, 1).toordinal()

_DATE = r"\d{1,4}[/.\-]\d{1,2}[/.\-]\d{1,4}|\d{1,2}[ \-/][A-Za-z]{3}[a-z]*[ \-/,]+\d{2,4}"
_CLOCK = r"(\d{1,2}):(\d{2})(?::(\d{2})(?:[.,:](\d{1,6}))?)?\s*([AaPp][Mm])?"
_DATE_RE = re.compile(rf"\s*({_DATE})\s*")
_CLOCK_RE = re.compile(rf"\s*{_CLOCK}\s*")
_BOTH_RE = re.compile(rf"\s*({_DATE})[ T,]+{_CLOCK}\s*Z?\s*")
_MONTHS = {m: i for i, m in enumerate(
    "jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}

_NUMBER = re.compile(r"[<>]?\s*([+-]?(?:\d[\d,]*(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?)\s*([^\d\s].*)?$")
_STATES = {"on": 1.0, "true": 1.0, "off": 0.0, "false": 0.0}


@dataclass
class Signal:
    name: str                       # the column's heading: "10HAD32CL001XQ01.out"
    label: str = ""                 # its description: "SDT LVL A"
    unit: str = ""
    tag: str = ""                   # its KKS tag, normalised, "" when it has none
    digital: bool = False           # 0 or 1 only
    times: list = field(default_factory=list)       # seconds, as the file's clock has them
    values: list = field(default_factory=list)      # nan where the data has a gap

    @property
    def title(self) -> str:
        return self.label or self.name


@dataclass
class Table:
    """The rows of one file, told apart."""
    names: list
    labels: list
    units: list
    time_cols: tuple                # the columns of the date and the time
    cols: tuple                     # the columns of the signals
    times: list                     # seconds, one per row of body
    body: list                      # the data rows


def dated(seconds: float) -> bool:
    """Whether a time has a date: a file with a clock only counts from day 0."""
    return seconds >= 365 * 86400


def clock(seconds: float, pattern: str = "") -> str:
    """A time of a signal as text: with its date, or "02:00:00 (+1 day)" where
    the file has a clock only and went past midnight."""
    text = (datetime.datetime(1970, 1, 1) + datetime.timedelta(seconds=seconds)).strftime(
        pattern or ("%Y-%m-%d %H:%M:%S" if dated(seconds) else "%H:%M:%S"))
    day = int(seconds // 86400)
    if pattern or dated(seconds) or not day:
        return text
    return f"{text} (+{day} day{'s' if day > 1 else ''})"


# ── time ─────────────────────────────────────────────────────────────────────

def _time_columns(row) -> tuple:
    """The columns that hold a row's time: (both,), (date, clock) or (clock,)."""
    for i, cell in enumerate(row[:4]):
        if _BOTH_RE.fullmatch(cell):
            return (i,)
        if _DATE_RE.fullmatch(cell):
            if i + 1 < len(row) and _CLOCK_RE.fullmatch(row[i + 1]):
                return (i, i + 1)
        elif _CLOCK_RE.fullmatch(cell):
            return (i,)
    return ()


def _day(text: str, day_first: bool):
    """The day number of a date, or None. 2023/10/11, 11/10/2023, 11-Oct-23."""
    a, b, c = [p for p in re.split(r"[/.\-, ]+", text) if p][:3]
    if len(a) == 4:
        y, m, d = int(a), int(b), int(c)
    elif b.isalpha():
        y, m, d = int(c), _MONTHS.get(b[:3].lower(), 0), int(a)
    else:
        y, m, d = int(c), int(b if day_first else a), int(a if day_first else b)
    try:
        return datetime.date(y + 2000 if y < 100 else y, m, d).toordinal() - _EPOCH
    except ValueError:
        return None


def _days(texts) -> dict:
    """{date as written: day number}. 03/04/2026 is read day first, as here,
    unless that is no date somewhere in the file or spreads it over more days
    than month first does."""
    best = {}
    for day_first in (True, False):
        days = {t: _day(t, day_first) for t in texts}
        got = [d for d in days.values() if d is not None]
        rank = (len(days) - len(got), max(got) - min(got) if got else 0)
        if not best or rank < best["rank"]:
            best = {"rank": rank, "days": days}
    return best["days"]


def _clock_seconds(m, at: int) -> float:
    h, mi, s, frac, half = (m.group(at + i) for i in range(5))
    h = int(h)
    if half:
        h = h % 12 + (12 if half.lower() == "pm" else 0)
    return h * 3600 + int(mi) * 60 + int(s or 0) + (float(f"0.{frac}") if frac else 0.0)


def _times(rows, cols) -> list:
    """Seconds of each row, None where it has no time ("*** END OF DATA ***")."""
    split, dates = [], set()
    for row in rows:
        date, seconds = "", None
        cell = row[cols[0]] if cols[0] < len(row) else ""
        if len(cols) == 2:
            d = _DATE_RE.fullmatch(cell)
            c = _CLOCK_RE.fullmatch(row[cols[1]]) if d and cols[1] < len(row) else None
            if c:
                date, seconds = d.group(1), _clock_seconds(c, 1)
        elif (m := _BOTH_RE.fullmatch(cell)):
            date, seconds = m.group(1), _clock_seconds(m, 2)
        elif (m := _CLOCK_RE.fullmatch(cell)):
            seconds = _clock_seconds(m, 1)
        dates.add(date)
        split.append((date, seconds))
    days = _days(dates - {""})
    out, day, before = [], 0, None
    for date, seconds in split:
        if seconds is None or date and days[date] is None:
            out.append(None)
            continue
        if not date:                    # a clock alone goes past midnight
            if before is not None and seconds < before - 43200:
                day += 1
            before = seconds
        out.append((days[date] if date else day) * 86400.0 + seconds)
    return out


# ── headings ─────────────────────────────────────────────────────────────────

def _is_units(row) -> bool:
    cells = [c for c in row if c]
    return bool(cells) and all(len(c) <= 12 and " " not in c.strip() for c in cells) \
        and sum(trend_levels.known_unit(c) for c in cells) * 2 >= len(cells)


def _unit_in(name: str) -> tuple:
    """(the name without it, the unit) of "BRG TEMP (degC)". A lone letter in
    brackets is a train or a phase, not ampere or volt."""
    m = re.match(r"(.*\S)\s*[(\[]\s*([^()\[\]]{1,12}|[^()\[\]]{1,8}\([^()]*\))\s*[)\]]\s*$", name)
    if m and trend_levels.known_unit(m.group(2)) and not re.fullmatch(r"[A-Za-z]", m.group(2)):
        return m.group(1), m.group(2)
    return name, ""


def table(rows) -> Table | None:
    """The rows of a file as a table, or None when no time is found in them."""
    first = cols = None
    for i, row in enumerate(rows[:15]):
        cols = _time_columns(row)
        if cols:
            first = i
            break
    if first is None:
        return None
    times = _times(rows[first:], cols)
    body = [r for r, t in zip(rows[first:], times) if t is not None]
    times = [t for t in times if t is not None]
    width = max((len(r) for r in body[:200]), default=0)
    value_cols = tuple(c for c in range(width) if c not in cols)
    if not value_cols:
        return None

    def cells(row):
        return [row[c].strip() if c < len(row) else "" for c in value_cols]
    # A title row ("Trend","Group1") reaches no signal's column.
    heads = [cells(r) for r in rows[:first] if any(cells(r))]
    names = heads[0] if heads else ["" for _ in value_cols]
    names = [n or f"Column {c + 1}" for n, c in zip(names, value_cols)]
    blank = ["" for _ in value_cols]
    units = next((h for h in heads[1:] if _is_units(h)), blank)
    labels = next((h for h in heads[1:] if h is not units), blank)
    return Table(names, labels, units, cols, value_cols, times, body)


# ── values ───────────────────────────────────────────────────────────────────

def _value(cell: str, thousands: bool):
    """A cell as a number: None when blank, nan when it holds no value ("Bad")."""
    cell = cell.strip()
    if not cell:
        return None
    try:
        return float(cell)
    except ValueError:
        pass
    m = _NUMBER.match(cell)
    if not m:
        return _STATES.get(cell.lower(), _NAN)
    number = m.group(1)
    if "," in number:
        # "1,234.5" and, in a comma separated file, "1,234" group thousands;
        # elsewhere a lone comma is the decimal point of a European locale.
        grouped = "." in number or thousands and re.fullmatch(r"[+-]?\d{1,3}(,\d{3})+", number)
        number = number.replace(",", "" if grouped else ".")
    try:
        return float(number)
    except ValueError:                  # "1,2,3"
        return _NAN


def tag_in(name: str, label: str = "") -> str:
    """The KKS tag in a column's heading or its description, or ""."""
    for text in (name, label):
        for m in kks.KKS_RE.finditer(text.upper()):
            tag = tag_data.tag_of(kks.norm(m.group(0))[:12])
            if tag:
                return tag
    return ""


def _held(times, cells, hold: float) -> tuple:
    """(times, values) of one column: a blank holds the value before it, up to
    hold seconds; a longer one, or a jump in time as long, is a gap."""
    ts, vs = [], []
    since = blank = None                # when the last value came, the last blank row after it
    for t, v in zip(times, cells):
        if v is None:
            if since is not None and t - since <= hold:
                blank = t
            continue
        if since is not None:
            if blank is not None and vs[-1] == vs[-1]:
                ts.append(blank)        # it held until here, then stepped
                vs.append(vs[-1])
            if t - since > hold:
                ts.append(ts[-1])
                vs.append(_NAN)
        ts.append(t)
        vs.append(v)
        since, blank = t, None
    if blank is not None and vs[-1] == vs[-1]:
        ts.append(blank)
        vs.append(vs[-1])
    return ts, vs


def _hold(times) -> float:
    steps = sorted(b - a for a, b in zip(times[:400], times[1:400]) if b > a)
    return max(HOLD, 3 * steps[len(steps) // 2]) if steps else HOLD


def _long(t: Table, thousands: bool) -> list | None:
    """[(tag, unit, times, cells)] of a list of Time, Tag, Value; None when the
    table is not one."""
    if len(t.cols) not in (2, 3) or len(t.body) < 2:
        return None
    sample = t.body[:: max(1, len(t.body) // 200)]
    get = lambda r, c: r[c].strip() if c < len(r) else ""      # noqa: E731
    words = sum(bool(re.search(r"[A-Za-z]", get(r, t.cols[0])))
                and _value(get(r, t.cols[0]), thousands) != _value(get(r, t.cols[0]), thousands)
                for r in sample)
    numbers = sum(bool(_NUMBER.match(get(r, t.cols[1]))) for r in sample)
    if words < len(sample) * .9 or numbers < len(sample) * .5:
        return None
    out = {}                            # {tag: [tag, unit, times, cells]}
    for time, r in zip(t.times, t.body):
        name, cell = get(r, t.cols[0]), get(r, t.cols[1])
        if not name:
            continue
        m = _NUMBER.match(cell)
        part = out.setdefault(name, [name, "", [], []])
        part[1] = part[1] or (get(r, t.cols[2]) if len(t.cols) == 3
                              else (m.group(2) or "").strip() if m else "")
        part[2].append(time)
        part[3].append(_value(cell, thousands))
    return [tuple(part) for part in out.values()]


def signals(tables) -> list:
    """[Signal] of [(Table, whether a comma separates its columns)], in the order
    they are met. A signal in several files (the history's are an hour each) is
    one, its parts put together in time."""
    out = {}
    for t, comma in tables:
        listed = _long(t, comma)
        if listed is not None:
            parts = [(name, "", unit, times, cells) for name, unit, times, cells in listed]
        else:
            parts = [(name, label, unit, t.times,
                      [_value(r[c], comma) if c < len(r) else None for r in t.body])
                     for name, label, unit, c in zip(t.names, t.labels, t.units, t.cols)]
        for name, label, unit, times, cells in parts:
            if not unit:
                name, unit = _unit_in(name)
            if any(b < a for a, b in zip(times, times[1:])):
                order = sorted(range(len(times)), key=times.__getitem__)
                times, cells = [times[i] for i in order], [cells[i] for i in order]
            ts, vs = _held(times, cells, _hold(times))
            if not any(v == v for v in vs):
                continue                # nothing in it
            s = out.setdefault(name, Signal(name, label, unit, tag_in(name, label)))
            if s.times and ts[0] < s.times[-1]:         # the files were picked in any order
                if ts[-1] <= s.times[0]:
                    s.times, s.values, ts, vs = ts, vs, s.times, s.values
                else:                                   # the same hours twice
                    keep = [i for i, x in enumerate(ts) if x > s.times[-1]]
                    ts, vs = [ts[i] for i in keep], [vs[i] for i in keep]
            if s.times and ts and ts[0] - s.times[-1] > HOLD:
                s.times.append(s.times[-1])
                s.values.append(_NAN)
            s.times += ts
            s.values += vs
    for s in out.values():
        s.digital = not s.unit and all(v in (0.0, 1.0) for v in s.values if v == v)
    return list(out.values())


# ── what they say, and the text the model reads ──────────────────────────────

def filled(t: Table) -> list:
    """The table as rows for the prompt: one heading a column, blanks filled
    with the value they stand for."""
    hold, last = _hold(t.times), {}
    head = ["Time"]
    for name, label, unit in zip(t.names, t.labels, t.units):
        head.append(" ".join(p for p in (name, label, f"({unit})" if unit else "") if p))
    rows = [head]
    for time, r in zip(t.times, t.body):
        row = [" ".join(r[c].strip() for c in t.time_cols if c < len(r))]
        for c in t.cols:
            cell = r[c].strip() if c < len(r) else ""
            if cell:
                last[c] = (time, cell)
            elif c in last and time - last[c][0] <= hold:
                cell = last[c][1]
            row.append(cell)
        rows.append(row)
    return rows


def events(found, levels, interlocks: bool = False) -> list:
    """[(signal number, trend_levels.Level or None, trend_levels.Pass or
    (state, when, how often))], what happened first standing first: the levels
    signals passed, and the on/off signals that changed. A level already passed
    when the data begins comes last: when it was passed is not known."""
    out = []
    for i, (s, lv) in enumerate(zip(found, levels)):
        if s.digital:
            out += [(i, None, change) for change in trend_levels.changes(s.times, s.values)]
        for level in lv.drawn:
            if level.kind != "Interlock" or interlocks:
                past = trend_levels.passed(s.times, s.values, level)
                if past:
                    out.append((i, level, past))
    return sorted(out, key=lambda e: (e[1] is not None and e[2].at_start,
                                      e[2].first if e[1] else e[2][1]))


def how_long(seconds: float) -> str:
    s = int(round(seconds))
    if s < 60:
        return f"{s} s"
    if s < 3600:
        return f"{s // 60} min" + (f" {s % 60} s" if s % 60 and s < 600 else "")
    return f"{s // 3600} h {s % 3600 // 60:02d} min"


def summary(found, levels, budget: int) -> str:
    """What every sample of the files says, for the diagnosis prompt: the thinned
    rows beside it cannot tell which signal passed its limit first. Whole lines
    only, the events before the signals, within budget characters. A list's name
    is written once, at the end: each is 50 characters and cited many times."""
    if not found:
        return ""
    name = lambda s: " ".join(p for p in (s.name, s.label) if p)        # noqa: E731
    first, last = min(s.times[0] for s in found), max(s.times[-1] for s in found)
    at = lambda t: clock(t, "%d %b %H:%M:%S") if dated(t) else clock(t)     # noqa: E731
    cited = {}                          # {list: its number}

    def source(level) -> str:
        out = []
        for part in level.source.split("; "):
            doc, _, page = part.partition(".pdf, page ")
            out.append(f"S{cited.setdefault(doc + '.pdf', len(cited) + 1)} p.{page}" if page else part)
        return ", ".join(out)
    lines = ["COMPUTED BY THE APP FROM EVERY SAMPLE, not from the thinned rows. "
             "Passing a level is not proof the alarm or trip acted: delays and "
             "permissives are not in this data.",
             f"The data runs from {clock(first)} to {clock(last)}."]
    happened = events(found, levels)
    before = [e for e in happened if e[1] is not None and e[2].at_start]
    lines.append("In time order (the same time is the same sample: which came first is not known):"
                 if len(happened) > len(before)
                 else "No signal passed an alarm or trip level, no on/off signal changed.")
    for i, level, what in happened:
        s = found[i]
        if level is None:
            state, when, times = what
            lines.append(f"- {at(when)} {name(s)} went to {state}"
                         + (f" ({times} times)" if times > 1 else ""))
            continue
        side = "at or above" if level.side == "H" else "at or below"
        start = "already, when the data begins," if what.at_start else at(what.first)
        lines.append(f"- {start} {name(s)} {side} {level.name} {level.value:g} {s.unit} "
                     f"[{source(level)}{'; ' + level.note if level.note else ''}]; "
                     f"furthest {what.peak:.5g} at {at(what.peak_at)}; "
                     f"past it {how_long(what.total)}"
                     + (f" in {what.times} spells" if what.times > 1 else ""))
    lines.append("Signals (lowest, highest, last; their alarm and trip levels):")
    for s, lv in zip(found, levels):
        if s.digital:
            continue
        (low, low_at), (high, high_at) = extremes(s)
        end = next(v for v in reversed(s.values) if not math.isnan(v))
        text = (f"- {name(s)} [{s.unit or 'no unit given'}]: {low:.5g} at {at(low_at)}, "
                f"{high:.5g} at {at(high_at)}, {end:.5g}")
        limits = [f"{x.name} {x.value:g} [{source(x)}]" for x in lv.drawn if x.kind != "Interlock"]
        lines.append(text + (f"; {', '.join(limits)}" if limits else ""))
    end = "Lists cited: " + "; ".join(f"S{n} = {doc}" for doc, n in cited.items()) if cited else ""
    out, used = [], len(end) + 40
    for n, line in enumerate(lines):
        if used + len(line) + 1 > budget:
            out.append(f"({len(lines) - n} more lines left out)")
            break
        out.append(line)
        used += len(line) + 1
    return "\n".join(out + [end] if end else out)


def extremes(s: Signal) -> tuple:
    """((lowest, when), (highest, when)) of a signal."""
    seen = [(v, t) for t, v in zip(s.times, s.values) if not math.isnan(v)]
    return min(seen, key=lambda x: x[0]), max(seen, key=lambda x: x[0])
