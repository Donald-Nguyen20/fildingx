"""
core/tag_measures.py — the measurements on a machine, and what they trip,
interlock and alarm at.

A pump, a fan or a mill is watched by the instruments of its own system
section, the first seven characters of its KKS tag (10LCB10 of CEP A,
10LCB10AP010): bearing and winding temperatures, vibration, pressures. DB
Search lists them in the Properties panel under the machine's DCS logic, each
with its trip, interlock and alarm points read from the set point lists as
core/tag_data.py reads a measurement's own. A measurement no list gives whose
DCS alarm block holds fixed settings (core/tag_dcs.py) shows those; one whose
block and lists disagree shows both. Qt-free; the database, its PDFs and the
DCS databases are only read.

Measured on the library (2026-12-22), Unit 1:
- CEP A 14 measurements, FDF A 8 (each a trip: "FDF Trip"), pulveriser A 10,
  turbine-driven feed pump A 31; circulating water pump 1 two from the lists
  and seven more, its vibration, from its DCS alarm blocks.
- A section can hold more than one machine: 10LAC10 is the feed pump and its
  booster pump. What is listed is the section's, and the panel says so.
- One measurement can feed several signals, each its own row: the feed pump's
  barrel temperature an average and a difference, its bearing vibration
  "T-BFP A BRG VIB DE" (HH 14, H 11; only in the vendor's Rev.3 alarm list)
  beside "T-BFP A BRG VIB X (DE SID)" (HH 9.5, H 6.3; in both Lot 2 lists).
  When one level has two values, the points are shown signal by signal, each
  named, never run together. Otherwise they make one line: the boiler's list
  gives each level a row of its own ("... HIGH HIGH", "... HIGH(ANN)"), and
  two lists can name one signal two ways ("CEP A MOT WDG-V TEMP").
- The set point lists of Lots 1-3 give Unit 1's tags only (the Lot 2
  equipment list: Unit 2's equipment "is the same as Unit 1"), so a Unit 2
  machine whose section no list names is given its Unit 1 twin's, and says
  so. The DCS folder is one unit's, and is not read for the twin.
"""
import collections
import os
import re
import sqlite3
from typing import NamedTuple

from core import doc_naming, tag_data
from core.doc_category import title_of
from core.hit_preview import FITZ_LOCK

# The lists that give a measurement's trip and alarm points, by their title.
# A "Protection Relay Setting Calculation" is not one, nor the fire alarm
# drawings "Detection and Alarm for ESP" (3.5 s a page to read for nothing).
_SETPOINT_LIST = re.compile(r"SET\s*POINT|\b(ALARM|TRIP|SETTING)\b.*\bLIST\b", re.I)
_KINDS = ("Trip", "Interlock", "Alarm")
_LEADING = re.compile(r"^\s*([+\-±~<>≤≥]?\s*\d[\d.,]*)\s*(.*)$")
PAGES_MAX = 16          # list pages read for one section: CEP A's take 11, 2 s


class Measure(NamedTuple):
    tag: str            # normalised, as the list or the DCS writes it
    description: str    # "" when its points are shown signal by signal
    keys: tuple         # tag_data.Key: trip, interlock and alarm points, most serious first
    signals: tuple      # ((signal, keys), ...): one, named "", unless a level has two values
    dcs: str            # its DCS alarm settings, when no list gives them or a list differs
    dcs_where: str      # "TSQ A, sheet 155-19"
    also: tuple = ()    # ((doc, path, page), ...): the other list pages that carry it


class Measures(NamedTuple):
    section: str        # the system section read: the machine's, or its Unit 1 twin's
    twin: bool          # the twin's: the lists give Unit 1's tags only
    items: tuple        # Measure, those with a trip first


def wanted(tag: str) -> bool:
    """Whether a tag is equipment with measurements of its own: not a
    measurement, nor a valve (the measurements of its section are the line's)."""
    kind, group = tag_data.describe(tag)
    return bool(kind) and group not in ("measurement", "valve")


def _pages(conn, section: str, latest: str) -> list:
    """[(name, path, page)] of the set point lists' pages that name a tag of
    the section, one of identical copies. The lists with a VP1 number come
    first: a point two lists give alike is shown from the first, and that has to
    be the as-built list, not the vendor's Rev.3 beside it."""
    found = conn.execute(
        f"""SELECT DISTINCT f.name, f.path, k.page, f.file_size_kb, f.page_count
            FROM kks_tags k JOIN files f ON f.id = k.file_id
            WHERE k.tag_norm GLOB ? AND k.page IS NOT NULL AND f.name != 'BASE_PATH'
              AND lower(f.path) LIKE '%.pdf' {latest}
            ORDER BY f.name, k.page""", (section + "*",)).fetchall()
    seen, out = set(), []
    for name, path, page, size, count in found:
        if not _SETPOINT_LIST.search(title_of(name) or name):
            continue
        key = (name.lower(), size, count, page)
        if key not in seen:
            seen.add(key)
            out.append((name, path, page))
    out.sort(key=lambda p: doc_naming.parse(p[0]) is None)       # stable: by name and page within
    return out[:PAGES_MAX]


def _rows(base: str, pages, section: str, machine: str) -> dict:
    """{measurement tag: [tag_data.Row]} of the section's rows on those
    pages, without the machine's own and those of other machines or valves."""
    import fitz
    rows = collections.defaultdict(list)
    for name, path, page in pages:
        with FITZ_LOCK:                 # a page at a time, so a preview can go between
            try:
                with fitz.open(os.path.join(base, path)) as doc:
                    found = tag_data.read_rows(doc[page - 1], section) \
                        if 1 <= page <= doc.page_count else []
            except Exception:
                continue                # moved or damaged: the search itself says so
        for norm, cells in found:
            tag = tag_data.tag_of(norm[:12])
            if tag and tag != machine and tag_data.describe(tag)[1] not in ("motor", "valve"):
                rows[tag].append(tag_data.Row(name, path, page, norm, cells))
    return rows


def signal_name(key, tag: str) -> str:
    """The signal a point's row describes: "T-BFP A BRG VIB X (DE SID)"."""
    return tag_data.description([key.row], tag).strip().upper()


def _once(keys) -> tuple:
    """Each point once: two lists of the turbine island give the same rows."""
    out, seen = [], set()
    for k in keys:
        if (k.label, k.value.upper()) not in seen:
            seen.add((k.label, k.value.upper()))
            out.append(k)
    return tuple(out)


def _points(rows, tag: str) -> tuple:
    """(the trip, interlock and alarm points of one measurement, each once,
    ((signal, points), ...)): one group, named "", unless a level has two
    values. A group giving what another does is the same signal named
    otherwise by another list, and goes; from the same list, it stays."""
    keys = [k for k in tag_data.measurement_keys(rows) if k.label.split(" ")[0] in _KINDS]
    merged = _once(keys)
    labels = [k.label for k in merged]
    if len(labels) == len(set(labels)):
        return merged, (("", merged),)
    groups = collections.OrderedDict()
    for k in keys:
        groups.setdefault(signal_name(k, tag), []).append(k)
    out = []
    for name, ks in groups.items():
        ks = _once(ks)
        points, docs = {(k.label, k.value.upper()) for k in ks}, {k.row.doc for k in ks}
        if not any(points == p and not docs & d for _n, _k, p, d in out):
            out.append((name, ks, points, docs))
    if len(out) <= 1:                   # one signal with two interlocks at one level
        return merged, (("", merged),)
    return merged, tuple((name, ks) for name, ks, _p, _d in out)


def _listed(keys) -> set:
    """The figures the lists give, as numbers."""
    out = set()
    for k in keys:
        m = re.search(r"[+\-]?\d+(?:\.\d+)?", k.value.replace(",", ""))
        if m:
            out.add(float(m.group(0)))
    return out


def _also(rows, keys) -> tuple:
    """The list pages that carry a measurement beside the one it is cited from:
    without them the as-built list was said not to have what the vendor's gives."""
    first = (keys[0].row.doc, keys[0].row.path, keys[0].row.page) if keys else None
    return tuple(p for p in dict.fromkeys((r.doc, r.path, r.page) for r in rows) if p != first)


def _dcs_text(alarms) -> str:
    """"HH 95 · H 85 degC"; each block named when the tag has several (the
    feed pump's barrel temperature: its average and its difference)."""
    parts = []
    for a in alarms:
        text = " · ".join(f"{level} {value}" for level, value in a.levels) + (f" {a.unit}" if a.unit else "")
        parts.append(f"{a.name}: {text}" if len(alarms) > 1 and a.name else text)
    return "; ".join(parts)


def _rank(m: Measure) -> int:
    kinds = {k.label.split(" ")[0] for k in m.keys}
    return 0 if "Trip" in kinds else 1 if "Interlock" in kinds else 2 if m.keys else 3


def find(db_path: str, tag: str, latest_only: bool = True, folder: str = "") -> Measures:
    """The measurements of a machine's system section and their points, from
    the database's set point lists and, when a DCS folder is given, its
    alarm blocks."""
    from core import tag_dcs
    section = tag[:7]
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        base = conn.execute("SELECT path FROM files WHERE name = 'BASE_PATH'").fetchone()
        base, latest = (base[0] if base else ""), tag_data.latest_sql(latest_only)
        rows, twin = _rows(base, _pages(conn, section, latest), section, tag), False
        if not rows and tag.startswith("20"):
            other = "10" + section[2:]
            got = _rows(base, _pages(conn, other, latest), other, "10" + tag[2:])
            if got:
                rows, section, twin = got, other, True
    finally:
        conn.close()
    alarms = collections.defaultdict(list)
    if folder and not twin:
        try:
            for a in tag_dcs.alarms(folder, section, tag):
                alarms[a.tag].append(a)
        except Exception:
            pass                        # the DCS folder moved: the lists still speak
    items = []
    for t in sorted(set(rows) | set(alarms)):
        (keys, signals), dcs = _points(rows.get(t, ()), t), alarms.get(t, [])
        if keys and dcs and all(float(v) in _listed(keys) for a in dcs for _l, v in a.levels):
            dcs = []                    # the DCS agrees with the lists
        if not keys and not dcs:
            continue
        name = "" if len(signals) > 1 else \
            tag_data.description(rows.get(t, ()), t) or (dcs[0].name if dcs else "")
        items.append(Measure(t, name, keys, signals, _dcs_text(dcs),
                             f"{dcs[0].cpu}, sheet {dcs[0].sheet}" if dcs else "",
                             _also(rows.get(t, ()), keys)))
    items.sort(key=lambda m: (_rank(m), m.tag))
    return Measures(section, twin, tuple(items))


def list_rows(db_path: str, tags, latest_only: bool = True) -> dict:
    """{tag: ([tag_data.Row], the tag they were read as)} of single measurements
    in the set point lists: a Unit 2 tag no list gives is read as its Unit 1
    twin. Tags without a row are left out. A page naming several is read once."""
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    out = {}
    try:
        base = conn.execute("SELECT path FROM files WHERE name = 'BASE_PATH'").fetchone()
        base, latest = (base[0] if base else ""), tag_data.latest_sql(latest_only)

        def read(wanted):
            pages = collections.defaultdict(set)        # {page: system sections on it}
            for t in wanted:
                for page in _pages(conn, t, latest):
                    pages[page].add(t[:7])
            rows = collections.defaultdict(list)
            for page, sections in pages.items():
                for section in sorted(sections):
                    for t, found in _rows(base, [page], section, "").items():
                        rows[t] += found
            return {t: rows[t] for t in wanted if rows.get(t)}

        out = {t: (rows, t) for t, rows in read(sorted(set(tags))).items()}
        twins = {t: "10" + t[2:] for t in tags if t.startswith("20") and t not in out}
        found = read(sorted(set(twins.values()))) if twins else {}
        out.update({t: (found[of], of) for t, of in twins.items() if of in found})
    finally:
        conn.close()
    return out


def points_text(keys) -> list:
    """[(kind, label, value)] of a measurement's points, each kind named once
    and a unit they all share said once, at the end: [("Trip", "Trip HH",
    "95"), ("Alarm", "Alarm H", "90"), ("Alarm", "L", "56 degC")]."""
    split = []
    for k in keys:
        m = _LEADING.match(k.value)
        split.append((k.label, m.group(1), m.group(2)) if m else (k.label, k.value, None))
    units = {unit for _label, _n, unit in split}
    shared = units.pop() if len(units) == 1 and None not in units else None
    out, before = [], None
    for i, (label, n, unit) in enumerate(split):
        kind = label.split(" ")[0]
        short = label if kind != before else (label[len(kind):].strip() or label)
        before = kind
        if shared is not None:
            value = f"{n} {shared}".strip() if i == len(split) - 1 else n
        else:
            value = n if unit is None else f"{n} {unit}".strip()
        out.append((kind, short, value))
    return out


def acts_on(keys) -> str:
    """What the trips and interlocks act on, each once: "FDF Trip"."""
    out = []
    for k in keys:
        for part in k.note.split(" · "):
            if part and not part.startswith("reset ") and part not in out:
                out.append(part)
    return "; ".join(out)
