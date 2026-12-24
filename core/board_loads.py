"""
core/board_loads.py — what a switchboard feeds, breaker by breaker, and what
feeds the board.

DB Search shows it in the Properties panel when the search is a board: its
code ("10BFD01"; "10BFD04" is one of its sections) or its name
("MCC-STG-1B"). It is core/tag_supply.py the other way round, read from the
same documents:

- The loads: the Electrical Load List gives each board pages of its own, the
  board in the title block and a row per load, with its rating and duty.
- The breaker of each: a single line diagram stands each load over its CB
  NO., matched by where tag_boxes or the text layer has them, as tag_supply
  matches them. A breaker of the board with no load read above it is a
  spare, the incomer, or a load whose tag OCR misread: listed apart, never
  given a load.
- Loads another list puts on the board: the Motor List's connected
  switchgear, the power cables of the cable lists that start at it, and a
  load the diagram stands over one of its breakers. Each says which list
  puts it here and, when the load list has it under another board, which.
  The lists do not always agree, and none is picked: someone may isolate by
  any of them. The drawer a cable list gives ("10BFD04.GA130") goes with
  the load.
- What feeds the board: the other board whose load list rows hold it, or the
  transformer named after it (10BFA01GT001 feeds LV-STG-1A, 10BFA01), with
  that board's breaker, and the power cables that end at it.

Click a load for its own card: tag_supply reads every list that names its
supply, where this module reads the board's pages only.

Measured on the plant library (2026-12-23): the load lists give 184 boards
and 2,655 loads; 1,548 of those (58%) have a breaker read on a diagram, on
130 boards. MCC-STG-1B: 46 of its 50; its 6 free breakers are SPARE on the
sheet; of the 4 without one, one stands over a breaker whose label OCR did
not place, and three are not read on its sheets at all. Other lists add 205
loads, 58 of them under another board in the load list. A board is
read in 0.6 s, 1.5 s at most; the first search of a database reads the load
lists' title blocks, 0.3 s more.

Qt-free; the database and the PDFs are only read.
"""
import collections
import os
import re
import sqlite3
import threading
from typing import NamedTuple

from core import kks, tag_data, tag_supply
from core.doc_category import title_of
from core.hit_preview import FITZ_LOCK

Row = tag_data.Row

_CODE = re.compile(r"(?:00|10|20)[A-Z]{3}\d\d(?:[A-Z]{2}\d{3})?")
_DUTY = {"I": "intermittent", "S": "standby"}
_UNITS = {"KW": "kW", "KVA": "kVA", "W": "W", "VA": "VA", "MW": "MW", "MVA": "MVA"}
# Cable lists of signals, not of power: not read for a board.
_NOT_POWER = re.compile(r"INSTRUMENT|C\s*&\s*I|CONTROL\s+CABLE|FIRE\s+DETECTION", re.I)
_CONNECTED = re.compile(r"CONNECTED|FED\s+FROM", re.I)
_OVERVIEW = re.compile(r"\bOVERALL\b|\bKEY\b", re.I)
# A breaker on a board's diagrams is its switchgear, GS: 2,843 of the 3,194
# board codes of that shape the diagrams' tag places hold. Its transformers
# (GT), panels (GH, GP) and sockets (GQ) are loads, or the board's own.
_CB = re.compile(r"^\d\dB[A-Z]{2}\d\dGS\d{3}$")
SLD_PAGES = 30          # diagram pages read for one board
CABLE_PAGES = 40        # cable list pages read for one board

_INDEX: dict = {}       # (database, its time, latest only) -> the boards of its load lists
_INDEX_LOCK = threading.Lock()


class Load(NamedTuple):
    tag: str            # normalised; a board's code when the load is a board
    motor: str          # "M02" as the list writes it, else ""
    description: str
    rating: str         # "55 kW", "150 kVA"
    duty: str           # "standby", "intermittent" or ""
    breakers: tuple     # (code, Row): the board's breaker under it on a single line diagram
    feeder: tuple       # (drawer, Row): where its power cable starts, from a cable list
    rows: tuple         # Row: where the load is listed on this board, the load list's first
    listed: str         # "" when the load list puts it here; else the lists that do
    elsewhere: tuple    # (board, Row): the load list has it under another board


class Feed(NamedTuple):
    board: str          # "LV-STG-1B (10BFB01)"
    via: str            # "TR-STG-1A (10BFA01GT001)" through a transformer, else ""
    breaker: tuple      # (code, Row) of the feeding board, or ()
    rating: str
    row: tuple          # tag_data.Row
    source: str         # "Electrical Load List", "cable list"


class Board(NamedTuple):
    code: str
    name: str
    typed: str          # the section searched, when it is not the board's own code
    pages: tuple        # Row (cells empty): the board's own load list pages
    fed_from: tuple     # Feed
    where: str          # its compartment, from a cable list
    loads: tuple        # Load: the load list's in its order, then those only other lists give
    spares: tuple       # (breaker, Row): of the board, with no load read above it
    written: tuple      # (breaker, board): a code the diagram writes with a sibling board's code


def _plain(text: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", (text or "").upper())


def _named(text: str, name: str) -> bool:
    """Whether text names the board name as a whole: "MCC-COM" is not in
    "EMCC-COM"."""
    parts = re.findall(r"[A-Z0-9]+", (name or "").upper())
    if not parts:
        return False
    rx = r"(?<![A-Z0-9])" + r"[\s\-_]*".join(map(re.escape, parts)) + r"(?![A-Z0-9])"
    return re.search(rx, (text or "").upper()) is not None


def _open_rows(base: str, doc_name: str, path: str, page: int, tag: str) -> list:
    """read_rows of one page as Rows, codes with I and O read too; [] when
    the file has moved or is damaged (the search itself says so)."""
    import fitz
    with FITZ_LOCK:                     # a page at a time, so a preview can go between
        try:
            with fitz.open(os.path.join(base, path)) as doc:
                if not 1 <= page <= doc.page_count:
                    return []
                found = tag_data.read_rows(doc[page - 1], tag, kks.LOOSE_RE)
        except Exception:
            return []
    return [Row(doc_name, path, page, norm, cells) for norm, cells in found]


# ── the boards ───────────────────────────────────────────────────────────────

def _index(conn, db_path: str, base: str, latest_only: bool) -> tuple:
    """((code, name, ((doc, path, page), ...)), ...): every board the load
    lists give pages of their own, from each page's title block. Read once
    per database and kept: 0.3 s for the plant's 227 pages."""
    try:
        stamp = os.path.getmtime(db_path)
    except OSError:
        stamp = None
    key = (os.path.abspath(db_path), stamp, latest_only)
    with _INDEX_LOCK:
        if key in _INDEX:
            return _INDEX[key]
    import fitz
    boards, seen = {}, set()
    for doc_name, path, size, count in conn.execute(
            f"""SELECT f.name, f.path, f.file_size_kb, f.page_count FROM files f
                WHERE f.name LIKE '%Load List%' AND lower(f.path) LIKE '%.pdf'
                {tag_data.latest_sql(latest_only)} ORDER BY f.name""").fetchall():
        if (doc_name.lower(), size, count) in seen \
                or not tag_supply._LOAD_LIST.search(title_of(doc_name) or doc_name):
            continue
        seen.add((doc_name.lower(), size, count))
        with FITZ_LOCK:
            try:
                with fitz.open(os.path.join(base, path)) as doc:
                    titles = [tag_supply._title_board(doc[i]) for i in range(doc.page_count)]
            except Exception:
                continue
        for i, (name, code) in enumerate(titles):
            if code:
                boards.setdefault(code, [name, []])[1].append((doc_name, path, i + 1))
    out = tuple((code, name, tuple(pages)) for code, (name, pages) in boards.items())
    with _INDEX_LOCK:
        _INDEX[key] = out
    return out


def _match(index, keyword: str) -> list:
    """[(entry, section searched or "")] of the boards keyword names: a code,
    a section's code ("10BFD04" of MCC-STG-1B, 10BFD01), or a name."""
    plain = _plain(keyword)
    if _CODE.fullmatch(plain):
        exact = [(b, "") for b in index if b[0] == plain]
        if exact or len(plain) != 7:
            return exact
        return [(b, plain) for b in index if len(b[0]) == 7 and b[0][:5] == plain[:5]]
    return [(b, "") for b in index if b[1] and _plain(b[1]) == plain] if plain else []


# ── a row's values ───────────────────────────────────────────────────────────

def _motor(text: str, tag: str) -> str:
    """"M02" when text writes the tag with its motor ("=10HFC20AJ001-M02")."""
    if len(tag) < 12:
        return ""
    m = re.search(re.escape(tag[7:12]) + r"\s?-?\s?M(\d\d)\b", (text or "").upper())
    return f"M{m.group(1)}" if m else ""


def _rating(row) -> str:
    """"55 kW", "150 kVA": the RATED cell, with the UNIT beside it or in its heading."""
    for heading, value in row.cells:
        heading, value = heading.strip(), value.strip()
        if re.match(r"RATED\b", heading, re.I) and re.fullmatch(r"\d+(\.\d+)?", value):
            unit = tag_data._cell(row, tag_data._UNIT)
            if unit.upper() not in _UNITS:
                m = re.search(r"\((K?V?A|K?W|MW|MVA)\)", heading, re.I)
                unit = m.group(1) if m else "kW"
            return f"{float(value):g} {_UNITS.get(unit.upper(), unit)}"
    return ""


def _duty(row) -> str:
    value = next((v.strip().upper() for h, v in row.cells if re.match(r"DUTY", h.strip(), re.I)), "")
    return _DUTY.get(value, "")


def _equipment(cells, code: str) -> tuple:
    """(tag, motor) of the equipment a Motor List row is for: its EQUIP. cell,
    else the first whole tag that is not the board's."""
    ordered = sorted(cells, key=lambda c: not re.search(r"EQUIP", c[0], re.I))
    for _heading, value in ordered:
        for m in kks.LOOSE_RE.finditer(value.upper()):
            tag = kks.norm(m.group(0))[:12]
            if len(tag) == 12 and tag[:7] != code[:7]:
                return tag, _motor(value, tag)
    return "", ""


# ── the single line diagrams ─────────────────────────────────────────────────

def _diagram_pages(conn, base: str, code: str, siblings: set, latest: str):
    """(Row, [(load, breaker, motor)], [breaker]) of each single line diagram
    page with breakers of the code's family: each breaker under the load
    straight above it, as tag_supply matches a load to its breaker, and the
    breakers in a column with no load (spares, the incomer, or under a tag
    OCR did not read). A breaker in a column whose other breaker has a load
    is a second device of that feeder (the 10.5 kV boards' GS2xx), and is
    neither. A load is a whole tag or another board's code, a sibling's too
    (siblings: the boards whose code begins as this one's). The overall key
    diagram is left out: it draws a board under what feeds it."""
    glob = code[:5] + "[0-9][0-9]G[A-Z][0-9][0-9][0-9]"
    pages = "SELECT file_id, page FROM kks_tags WHERE tag_norm GLOB ? AND page IS NOT NULL"
    sql = f"""SELECT DISTINCT f.id, f.name, f.path, k.page FROM ({{pages}}) k JOIN files f ON f.id = k.file_id
              WHERE {tag_supply._DIAGRAM} AND lower(f.path) LIKE '%.pdf' {latest}
              ORDER BY f.name, k.page"""
    try:                                # the places too: OCR misreads a page's text, not only its labels
        found = conn.execute(sql.format(pages=pages + " UNION SELECT file_id, page FROM tag_boxes "
                                                      "WHERE tag_norm GLOB ?"), (glob, glob)).fetchall()
    except sqlite3.OperationalError:    # a database from before tag_boxes
        found = conn.execute(sql.format(pages=pages), (glob,)).fetchall()
    for fid, name, path, page in found[:SLD_PAGES * 2]:
        if _OVERVIEW.search(name):
            continue
        tags = tag_supply._page_tags(conn, fid, page, os.path.join(base, path))
        mine = [t for t in tags if _CB.match(t[0]) and t[0][:5] == code[:5]]
        if not mine:
            continue
        places, taken, pairs = {}, {}, []
        for t in sorted(tags, key=lambda t: (round(t[2], 2), t[1])):
            if (len(t[0]) == 7 or len(t[0]) >= 12) and not _CB.match(t[0]) \
                    and (t[0][:5] != code[:5] or t[0] in siblings):
                places.setdefault(t[0][:12], []).append(t)
        for tag, at in places.items():
            motors = tag_supply._motors_named(conn, fid, page, tag) if len(tag) == 12 else []
            if len(motors) != len(at):
                motors = [""] * len(at)
            for (_t, x, y), motor in zip(at, motors):
                below = [(abs(bx - x), b, bx) for b, bx, by in mine
                         if abs(bx - x) <= tag_supply._BESIDE
                         and tag_supply._BELOW[0] <= by - y <= tag_supply._BELOW[1]]
                if below and min(below)[1] not in taken:
                    _d, b, bx = min(below)
                    taken[b] = bx
                    pairs.append((tag, b, motor))
        free = list(dict.fromkeys(
            b for b, bx, _y in mine
            if b not in taken and not any(abs(bx - x) <= tag_supply._BESIDE for x in taken.values())))
        yield Row(name, path, page, "", ()), pairs, free


def _breakers(conn, base: str, code: str, siblings: set, placed, latest: str) -> tuple:
    """({load: [(breaker, motor, Row)]}, [(breaker, Row)], {sections},
    {breaker: sibling}) of a board: its breakers under their loads, those
    with no load, the codes its breakers carry ("10BFD02" ... "10BFD07" of
    MCC-STG-1B, 10BFD01), and those written with a sibling's code.

    The diagrams' breakers are taken by the first five characters of the
    board's code, which a sibling board can share: ACDB-CCB-11 (10BJL01) and
    ACDB-CCB-12 (10BJL02). The sheet of ACDB-CCB-12 even writes its breakers
    10BJL01GS1xx. So when the board has siblings, a page whose loads the load
    list mostly puts on a sibling (placed: tag -> board code) is the
    sibling's sheet, and is passed over. The breakers are given as the
    drawing writes them, and those that carry a sibling's code say so: a
    reader looking for 10BJL01GS102 in ACDB-CCB-11 finds another breaker."""
    under, free, used, sections = {}, {}, set(), {code}
    for row, pairs, loose in _diagram_pages(conn, base, code, siblings, latest):
        if siblings:
            where = [placed(tag) for tag, _b, _m in pairs]
            if sum(w in siblings for w in where) > sum(w == code for w in where):
                continue
        for tag, b, motor in pairs:
            found = under.setdefault(tag, [])
            if not any(o[0] == b for o in found):
                found.append((b, motor, row._replace(tag=b)))
            used.add(b)
        for b in loose:
            free.setdefault(b, row._replace(tag=b))
        sections.update(b[:7] for _t, b, _m in pairs)
        sections.update(b[:7] for b in loose)
    # A sibling's code is never a section, though a sheet writes it so.
    written = {b: b[:7] for b in used | set(free) if b[:7] in siblings}
    return (under, [(b, row) for b, row in free.items() if b not in used],
            sections - siblings, written)


# ── the other lists ──────────────────────────────────────────────────────────

def _motor_list(conn, base: str, code: str, name: str, latest: str) -> list:
    """[(tag, motor, description, rating, Row)] of the Motor List rows whose
    connected switchgear is the board."""
    out, seen = [], set()
    for doc_name, path, page in conn.execute(
            f"""SELECT DISTINCT f.name, f.path, k.page FROM kks_tags k JOIN files f ON f.id = k.file_id
                WHERE k.tag_norm = ? AND k.page IS NOT NULL AND lower(f.path) LIKE '%.pdf' {latest}
                ORDER BY f.name, k.page""", (code,)).fetchall():
        if (doc_name.lower(), page) in seen \
                or not tag_supply._MOTOR_LIST.search(title_of(doc_name) or doc_name):
            continue
        seen.add((doc_name.lower(), page))
        for row in _open_rows(base, doc_name, path, page, code):
            feeds = " ".join(v for h, v in row.cells if _CONNECTED.search(h))
            if code not in _plain(feeds) and not _named(feeds, name):
                continue
            tag, motor = _equipment(row.cells, code)
            if tag:
                out.append((tag, motor, tag_data._cell(row, tag_data._DESCRIPTION),
                            _rating(row), row))
    return out


def _cables(conn, base: str, code: str, name: str, sections: set, latest: str) -> tuple:
    """([(tag, motor, drawer, description, Row)], [(name, code, Row)], where):
    the power cables of the cable lists that start at the board, those that
    end at it, and its compartment. An end is the board when it names the
    board, or one of its sections (the codes its breakers carry): a code
    that only begins as the board's may be another board's, as 10BRA50, a
    distribution panel, is not UDP-CCB-1 (10BRA01)."""
    def ours(text):
        plain = _plain(text)
        return any(s in plain for s in sections) or _named(text, name)

    loads, feeds, where, seen, pages = [], [], collections.Counter(), set(), []
    for doc_name, path, page, size, count in conn.execute(
            f"""SELECT DISTINCT f.name, f.path, k.page, f.file_size_kb, f.page_count
                FROM kks_tags k JOIN files f ON f.id = k.file_id
                WHERE k.tag_norm GLOB ? AND k.page IS NOT NULL AND lower(f.path) LIKE '%.pdf' {latest}
                ORDER BY f.name, k.page""", (code[:5] + "*",)).fetchall():
        title = title_of(doc_name) or doc_name
        if tag_supply._CABLE_LIST.search(title) and not _NOT_POWER.search(title) \
                and (doc_name.lower(), size, count, page) not in seen:
            seen.add((doc_name.lower(), size, count, page))
            pages.append((doc_name, path, page))
    for doc_name, path, page in pages[:CABLE_PAGES]:
        for row in _open_rows(base, doc_name, path, page, code[:5]):
            if any(tag_supply._NOT_FEED.search(v) for _h, v in row.cells if len(v) < 80) \
                    or not tag_supply._is_power(row.cells):
                continue
            source, target = tag_supply._ends(row.cells)
            if not source or not target or ours(source) == ours(target):
                continue
            if ours(source):
                feeder, compartment = "", ""
                for heading, value in row.cells:
                    drawer = tag_supply._DRAWER.match(value.strip())
                    if drawer and drawer.group(1) in sections and not feeder:
                        feeder = f"{drawer.group(1)}.{drawer.group(2)}"
                    if tag_supply._WHERE.match(heading.strip()) and value.strip() and not compartment:
                        compartment = value.strip()
                desc, tag = tag_supply._split(target)
                m = kks.LOOSE_RE.search(target.upper())
                tag = kks.norm(m.group(0))[:12] if m else tag
                if tag:
                    loads.append((tag, _motor(target, tag), feeder, desc, row))
                    if compartment:
                        where[compartment] += 1
            else:
                feed_name, feed_code = tag_supply._split(source)
                if feed_name or feed_code:
                    feeds.append((feed_name, feed_code, row))
    return loads, feeds, (where.most_common(1)[0][0] if where else "")


def _feeds(conn, base: str, code: str, index, latest: str) -> list:
    """[(board entry, Row)] of the load list rows, on another board's pages,
    for this board or the transformer named after it."""
    by_page = {(p[1], p[2]): b for b in index for p in b[2]}
    docs = {(p[0], p[1]) for b in index for p in b[2]}
    out = []
    for doc_name, path in sorted(docs):
        fid = conn.execute("SELECT id FROM files WHERE path = ?", (path,)).fetchone()
        if fid is None:
            continue
        pages = set()
        for a, b in conn.execute("SELECT DISTINCT page_start, page_end FROM chunks "
                                 "WHERE file_id = ? AND content LIKE ? AND page_start IS NOT NULL",
                                 (fid[0], f"%{code}%")):
            pages.update(range(a, (b or a) + 1))
        for page in sorted(pages):
            up = by_page.get((path, page))
            if up is None or up[0] == code:
                continue
            for row in _open_rows(base, doc_name, path, page, code):
                kks_cell = next((v for h, v in row.cells if re.search(r"\bKKS\b", h, re.I)), "")
                if _plain(kks_cell).startswith(code) and row.tag[:len(code)] == code:
                    out.append((up, row))
    return out


def _placed(conn, tag: str, by_page: dict, latest: str):
    """(board entry, Row) of the load list page that has tag, or None."""
    for doc_name, path, page in conn.execute(
            f"""SELECT DISTINCT f.name, f.path, k.page FROM kks_tags k JOIN files f ON f.id = k.file_id
                WHERE k.tag_norm GLOB ? AND k.page IS NOT NULL AND f.name LIKE '%Load List%' {latest}
                ORDER BY f.name, k.page""", (tag + "*",)).fetchall():
        board = by_page.get((path, page))
        if board is not None and board[0] != tag:     # not a board's own pages
            return board, Row(doc_name, path, page, tag, ())
    return None


# ── together ─────────────────────────────────────────────────────────────────

def _same(a: tuple, b: tuple) -> bool:
    """Whether (tag, motor, description) and another are one load: a motor
    not written is the machine's own, and a board's code with a transformer's
    name is that transformer ("10BFA01 TR-STG-1A", 10BFA01GT001)."""
    if a[0] == b[0]:
        return a[1] == b[1] or not a[1] or not b[1]
    return a[0][:7] == b[0][:7] and 7 in (len(a[0]), len(b[0])) \
        and _plain(a[2]) != "" and _plain(a[2]) == _plain(b[2])


def _read(conn, base: str, entry, typed: str, index, latest: str) -> Board:
    code, name, pages = entry
    by_page = {(p[1], p[2]): b for b in index for p in b[2]}
    known = {}

    def placed(tag):
        """The code of the board the load list puts tag on, or ""."""
        if tag not in known:
            got = _placed(conn, tag, by_page, latest)
            known[tag] = got[0][0] if got else ""
        return known[tag]

    def siblings(of):
        return {b[0] for b in index if len(b[0]) == 7 and b[0] != of and b[0][:5] == of[:5]}

    loads = []                          # [dict], in the order shown

    def find(key):
        return next((d for d in loads if _same((d["tag"], d["motor"], d["description"]), key)), None)

    def add(tag, motor, description, rating, row, listed):
        d = dict(tag=tag, motor=motor, description=description, rating=rating, duty="",
                 breakers=[], feeder=[], rows=[row], listed=listed)
        loads.append(d)
        return d

    for doc_name, path, page in pages:
        for row in _open_rows(base, doc_name, path, page, ""):
            tag = row.tag[:12] if len(row.tag) >= 12 else row.tag
            description, rating = tag_data._cell(row, tag_data._DESCRIPTION), _rating(row)
            if tag == code or not (description or rating):
                continue                # the board's own title block
            motor = _motor(" ".join(v for _h, v in row.cells), tag)
            if find((tag, motor, description)) is None:
                add(tag, motor, description, rating, row, "")["duty"] = _duty(row)
    for tag, motor, description, rating, row in _motor_list(conn, base, code, name, latest):
        if find((tag, motor, description)) is None:
            add(tag, motor, description, rating, row, "Motor List")
    under, spares, sections, written = _breakers(conn, base, code, siblings(code), placed, latest)
    outgoing, incoming, where = _cables(conn, base, code, name, sections, latest)
    for tag, motor, drawer, description, row in outgoing:
        d = find((tag, motor, description))
        if d is None:
            d = add(tag, motor, description, "", row, "cable list")
        elif d["listed"] and "cable list" not in d["listed"]:
            d["listed"] += ", cable list"
        if drawer and not d["feeder"]:
            d["feeder"] = [(drawer, row)]
    for tag, found in under.items():
        for b, motor, row in found:
            d = find((tag, motor, ""))
            if d is None and len(tag) == 12:
                d = add(tag, motor, "", "", Row(row.doc, row.path, row.page, tag, ()),
                        "single line diagram")
            if d is not None:
                d["breakers"].append((b, row))
    out = []
    for d in loads:
        elsewhere = ()
        if d["listed"]:
            got = _placed(conn, d["tag"], by_page, latest)
            if got is not None and got[0][0] != code:
                elsewhere = (f"{got[0][1]} ({got[0][0]})" if got[0][1] else got[0][0], got[1])
        out.append(Load(d["tag"], d["motor"], d["description"], d["rating"], d["duty"],
                        tuple(d["breakers"]), tuple(d["feeder"]), tuple(d["rows"]),
                        d["listed"], elsewhere))
    feeds = []
    for up, row in _feeds(conn, base, code, index, latest):
        tag = row.tag[:12] if len(row.tag) >= 12 else row.tag
        via = ""
        if len(tag) == 12:
            desc = tag_data._cell(row, tag_data._DESCRIPTION)
            via = f"{desc} ({tag})" if desc else tag
        up_under, _free, _sections, up_written = _breakers(conn, base, up[0], siblings(up[0]),
                                                           placed, latest)
        breaker = next(iter(up_under.get(tag, ())), None)
        if breaker is not None and breaker[0] in up_written:
            written[breaker[0]] = up_written[breaker[0]]
        feed = Feed(f"{up[1]} ({up[0]})" if up[1] else up[0], via,
                    (breaker[0], breaker[2]) if breaker else (), _rating(row), row,
                    "Electrical Load List")
        twin = next((i for i, f in enumerate(feeds) if (f.board, f.via, f.breaker[:1])
                     == (feed.board, feed.via, feed.breaker[:1])), None)
        if twin is None:
            feeds.append(feed)
        elif feed.rating:               # two rows of one board for it: 1 kVA and 0.8 kVA
            feeds[twin] = feeds[twin]._replace(rating="; ".join(
                r for r in (feeds[twin].rating, feed.rating) if r))
    for feed_name, feed_code, row in incoming:
        if any(feed_code and feed_code[:5] in f.board for f in feeds):
            continue                    # the load list says so already
        text = f"{feed_name} ({feed_code})" if feed_name and feed_code else feed_name or feed_code
        if not any(f.board == text for f in feeds):
            rating = tag_data._cell(row, re.compile(r"RATE", re.I))
            unit = tag_data._cell(row, tag_data._UNIT)
            feeds.append(Feed(text, "", (), f"{rating} {unit}".strip() if rating else "", row,
                              "cable list"))
    names = {b[0]: f"{b[1]} ({b[0]})" if b[1] else b[0] for b in index}
    return Board(code, name, typed, tuple(Row(d, p, n, code, ()) for d, p, n in pages),
                 tuple(feeds), where, tuple(out), tuple(spares),
                 tuple((b, names.get(c, c)) for b, c in written.items()))


def find(db_path: str, keyword: str, latest_only: bool = True) -> list:
    """[Board] of the boards keyword names, each read whole; [] when it names
    none. The first search of a database reads its load lists' title blocks."""
    if len(_plain(keyword)) < 4:
        return []
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        base = conn.execute("SELECT path FROM files WHERE name = 'BASE_PATH'").fetchone()
        base = base[0] if base else ""
        index = _index(conn, db_path, base, latest_only)
        latest = tag_data.latest_sql(latest_only)
        return [_read(conn, base, entry, typed, index, latest)
                for entry, typed in _match(index, keyword)]
    finally:
        conn.close()


def looks_like(keyword: str) -> bool:
    """Whether keyword has the shape of a board's code ("10BFD01"), so DB
    Search says it is reading before it knows."""
    return bool(re.fullmatch(r"(?:00|10|20)B[A-Z]{2}\d\d", _plain(keyword)))
