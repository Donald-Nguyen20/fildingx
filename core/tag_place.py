"""
core/tag_place.py — where a tag is: its place in the plant and the P&ID it is
drawn on.

DB Search shows this in the Properties panel, among the values core/tag_data.py
reads from the lists. Qt-free; the database is only read.

- The place: the Lot 2 cable schedules give each end of a cable its
  compartment, building and floor with the grid ("TG-GFL (T8-TF)"), and the
  end that is the tag is where it stands; instrument lists have a PHYSICAL
  LOCATION column. Codes no legend explains (the boiler cable list's
  "F001A") are left out, and so is where a panel or a power source is.
- The P&ID: the drawings named P&ID that carry the tag, latest revision,
  each with its page, so a click opens the sheet with the tag boxed; the one
  the DCS IO list names first.
"""
import collections
import re

from core import kks
from core.doc_category import title_of

_CABLE_LIST = re.compile(r"CABLE\s+(LIST|SCHEDULE)", re.I)
_COMPARTMENT = re.compile(r"COMP\w*T", re.I)
_SIDE = re.compile(r"^\s*(FROM|FRM|TO)\b", re.I)
_KKS = re.compile(r"KKS", re.I)
_LOCATION = re.compile(r"^(PHYSICAL\s+)?LOCATION$|取付場所", re.I)
_WORD = re.compile(r"[A-Za-z]{3}")
_NONE = {"", "-", "NA", "N/A", "TBA", "TBD"}
_PID_DOC = "(f.name LIKE '%P&ID%' OR f.name LIKE '%P & ID%' OR f.name LIKE '%Piping and Instrument%')"
PLACES_MAX = 2
PIDS_MAX = 2


def _place_of_cable(row, tag: str) -> str:
    """The compartment of the end of a cable schedule row that is tag."""
    sides = {}
    for heading, value in row.cells:
        m = _SIDE.match(heading or "")
        if m:
            side = "from" if m.group(1).upper() in ("FROM", "FRM") else "to"
            sides.setdefault(side, []).append((heading, value.strip()))
    for side, cells in sides.items():
        if any(_KKS.search(h) and tag in kks.norm(v.lstrip("=")) for h, v in cells):
            return next((v for h, v in cells if _COMPARTMENT.search(h) and v.upper() not in _NONE), "")
    return ""


def places(rows, tag: str) -> list:
    """[(place, row)], the most often given first."""
    found = collections.OrderedDict()
    for row in rows:
        if _CABLE_LIST.search(title_of(row.doc) or row.doc):
            place = _place_of_cable(row, tag)
        elif row.tag.startswith(tag):
            place = next((v.strip() for h, v in row.cells
                          if h and _LOCATION.search(h.strip()) and v.strip().upper() not in _NONE), "")
        else:
            place = ""
        place = re.sub(r"\s+", " ", place)
        if place and _WORD.search(place):
            # "TG-BFL(TD- T4)" and "TG-BFL (T4-TD)" are one place.
            same = frozenset(re.findall(r"[A-Z0-9]+", place.upper()))
            found.setdefault(same, []).append((place, row))
    ranked = sorted(found.values(), key=len, reverse=True)
    return [collections.Counter(p for p, _r in got).most_common(1)[0][0:1] + (got[0][1],)
            for got in ranked[:PLACES_MAX]]


def pids(conn, tag: str, latest: str, named: str, make_row) -> list:
    """[(document number, title, row)] of the P&IDs the tag is on, the one
    the DCS IO list names (named) first."""
    found = conn.execute(
        f"""SELECT f.name, f.path, MIN(k.page) FROM kks_tags k JOIN files f ON f.id = k.file_id
            WHERE k.tag_norm GLOB ? AND k.page IS NOT NULL AND {_PID_DOC}
              AND lower(f.path) LIKE '%.pdf' {latest}
            GROUP BY f.name ORDER BY f.name""", (tag + "*",)).fetchall()
    out, numbers = [], set()
    for name, path, page in found:
        number = re.match(r"(VP1-\w-\w+-\w-\w+-\d{5})", name, re.I)
        number = number.group(1).upper() if number else name
        if number in numbers:           # two revisions both latest, or two copies
            continue
        numbers.add(number)
        out.append((number, title_of(name) or name, make_row(name, path, page, tag, ())))
    named = (named or "").upper()
    out.sort(key=lambda p: not (named and p[0].startswith(named)))
    return out[:PIDS_MAX]


def keys(conn, tag: str, rows, latest: str, named_pid: str = "") -> list:
    """[Key] of where tag is: its place, then its P&ID."""
    from core import tag_data
    Key = tag_data.Key
    out = [Key("Location", place, "", row) for place, row in places(rows, tag)]
    out += [Key("P&ID", number, title, row)
            for number, title, row in pids(conn, tag, latest, named_pid, tag_data.Row)]
    return out
