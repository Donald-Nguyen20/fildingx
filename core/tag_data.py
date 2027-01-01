"""
core/tag_data.py — what the plant's lists say about one KKS tag.

DB Search shows it beside the results when the search is a whole tag: for a
measurement its set points, for a valve its size and type and who made it
(core/tag_maker.py), for a motor its power, for a machine an equipment list
gives its capacity. Nothing here is typed in by hand or guessed: every value
is a cell of a list document in the database -- a set point list, a motor list, a valve list,
an instrument data sheet -- read with the header of the column it sits in, and
shown with the document and page it came from. Qt-free; the database and the
PDFs are only read.

How a row is read. kks_tags says which pages of which documents carry the
tag; only documents whose title says they are a list, a schedule, a data sheet
or a setting are opened (a drawing carries the tag, not its data). Where the
table is ruled, the row is the cells of its grid (_Grid): the boiler set point
list writes the tag at the top of its cell and the value at the bottom, on two
lines, and the water treatment lists wrap a PURPOSE over several. Where the
lines make no cells, the row is the tag's line of text, split into cells at
the gaps. PyMuPDF's find_tables was tried first and found no table, or one
cell per whole column, in the set point lists. Either way each value goes with
the heading of its column. All coordinates are of the page as shown
(page.rotation_matrix), text and lines alike.

A row the list has struck through or marked "delete" is left out: those lists
keep the withdrawn set points in place.

Limits, measured on the plant library: a scanned list has no text layer and is
skipped (its OCR text has no positions), and a data sheet laid out as a form,
one item to a page, has no row to read.
"""
import bisect
import os
import re
import sqlite3
from typing import NamedTuple

from core import kks
from core.doc_category import title_of
from core.hit_preview import FITZ_LOCK

# Documents worth opening for a tag's data: their title says they are a list,
# a schedule, a data sheet or a setting. Spare parts and consumables lists
# name the tag beside a gasket, and document lists beside a title.
_DATA_DOC = re.compile(
    r"LIST|SCHEDULE|DATA\s*SHEET|SET\s*POINT|SETTING|INDEX|REGISTER", re.I)
_NOT_DATA = re.compile(
    r"SPARE|CONSUMABLE|DOCUMENT\s+LIST|DRAWING\s+LIST|PUNCH|ATTENDANCE|TRANSMITTAL", re.I)

# Which lists answer first, by what the tag is. The rest follow in name order.
_FIRST = {
    "measurement": re.compile(r"SET\s*POINT|ALARM|INSTRUMENT|DATA\s*SHEET|\bI\s*/?\s*O\b", re.I),
    "valve": re.compile(r"VALVE|DATA\s*SHEET|\bI\s*/?\s*O\b", re.I),
    "motor": re.compile(r"MOTOR|LOAD\s+LIST|EQUIPMENT\s+LIST|DATA\s*SHEET", re.I),
    "": re.compile(r"EQUIPMENT\s+(\w+\s+){0,2}(LIST|SCHEDULE)|SET\s*POINT|DATA\s*SHEET", re.I),
}
PAGES_MAX = 24          # list pages read for one tag
PAGES_PER_DOC = 8       # of them from one document

# KKS equipment unit codes (the two letters after the system part) that say
# plainly what a tag is. Codes not listed are shown as they are.
_EQUIPMENT = {
    "AA": ("Valve / damper", "valve"),
    "AB": ("Isolating element", "valve"),
    "AC": ("Heat exchanger", ""),
    "AE": ("Turning or lifting gear", "motor"),
    "AF": ("Conveyor", "motor"),
    "AJ": ("Size reduction machine (mill, crusher)", "motor"),
    "AM": ("Mixer / agitator", "motor"),
    "AN": ("Fan / compressor", "motor"),
    "AP": ("Pump", "motor"),
    "AT": ("Cleaning / filtering equipment", ""),
    "BB": ("Vessel / tank", ""),
    "BP": ("Flow restrictor / orifice", ""),
    "BR": ("Piping / duct", ""),
    "CE": ("Electrical measurement", "measurement"),
    "CF": ("Flow measurement", "measurement"),
    "CG": ("Position measurement", "measurement"),
    "CL": ("Level measurement", "measurement"),
    "CP": ("Pressure measurement", "measurement"),
    "CQ": ("Analysis (quality) measurement", "measurement"),
    "CS": ("Speed measurement", "measurement"),
    "CT": ("Temperature measurement", "measurement"),
    "CY": ("Vibration / expansion measurement", "measurement"),
}
_TAG_PARTS = re.compile(r"^(\d\d)([A-Z]{3})(\d\d)(?:([A-Z]{2})(\d{3}))?([A-Z]{2}\d{2})?")

# The headings a key value is read from, by what the tag is; the first heading
# a row has that matches wins. A numeric value must look like one ("3770",
# "3-3-10500", "NWL+210"): a data sheet's prose lands under a heading too.
# Set points and ranges are read as wholes (measurement_keys), not here.
_KEYS = {
    "valve": (
        ("Type", r"^(?!.*(ACTUAT|OPERAT|CONN|FAIL|SIGNAL|SUB)).*(\bTYPE\b|BODY\s+STYLE)", False),
        ("Size", r"^(?!.*(PIPE|DIA)).*(SIZE|\bDN\b|NPS|\bBORE)", True),
        ("Rating", r"^(?!.*(PIP|LINE|TEMP|PRES)).*(RATING|\bCLASS\b|\bPN\b|ANSI)", False),
        ("Design pressure", r"(DGN|DESIGN).*PRES", True),
        ("Design temperature", r"(DGN|DESIGN).*TEMP", True),
        ("Body material", r"BODY.*MAT|MAT.*BODY", False),
        ("Actuator", r"^(?!.*(PRES|TEMP)).*(ACTUAT|OPERATOR|OPERATI|DRIVE)", False),
        ("Fail position", r"\bFAIL", False),
    ),
    "motor": (
        ("Power", r"^(?!.*(FACTOR|HEATER|OPERAT|VOLT|CURRENT|SPEED|DEMAND)).*"
                  r"(\bKW\b|RATED|RATING|POWER)", True),
        ("Voltage", r"VOLTAGE\s*[\[(]|PH-W-V|\bKV\b|RATED\s+VOLT", True),
        ("Full load current", r"^(?!.*(LOCK|START)).*(CURRENT|\bFLA\b)", True),
        ("Speed", r"SPEED|\bRPM\b", True),
        ("Starting", r"STARTIN\s?G\s+METHOD", False),
    ),
}
# The unit a heading gives its column: "DESIGN PRESS. MPa.g", "FLA (A)".
_HEAD_UNIT = (
    (re.compile(r"\b(MPa|kPa|bar)[ .(]*(g?)\b", re.I),
     lambda m: {"mpa": "MPa", "kpa": "kPa", "bar": "bar"}[m.group(1).lower()] + ("(g)" if m.group(2) else "")),
    (re.compile(r"℃|°\s?C|deg\.?\s?C", re.I), lambda m: "°C"),
    (re.compile(r"\bkW\b", re.I), lambda m: "kW"),
    (re.compile(r"\bmm\b|㎜", re.I), lambda m: "mm"),
    (re.compile(r"\binch", re.I), lambda m: "inch"),
    (re.compile(r"\brpm\b", re.I), lambda m: "rpm"),
    (re.compile(r"[\[(]\s*([AV])\s*[\])]|\bFL(A)\b"), lambda m: m.group(1) or m.group(2)),
)
_NUMBER = re.compile(r"^[A-Z]{0,4}[+\-±~<>≤≥]?\s*\d[\w.,/+\-% \"″’']{0,18}$", re.I)
# "=10HFC30AJ001-M02" is the mill's second motor, its classifier's; M01 the mill's own.
_MOTOR_NO = re.compile(r"-M(\d\d)\b")
_SETPOINT_DOC = re.compile(r"SET\s*POINT|SETTING\s+LIST", re.I)
_NONE = {"", "-", "NA", "N/A", "--", "NIL", "NONE"}
_SET = re.compile(r"SET\s*(POINT|VALUE)|SETTING|ALARM\s+VALUE|TRIP\s+VALUE", re.I)
_RESET = re.compile(r"RESET", re.I)
_UNIT = re.compile(r"\bUNITS?\b", re.I)
_LOW = re.compile(r"RANGE[\s-]*START|LOW\s+EU|RANGE\s+(LOW|MIN)", re.I)
_HIGH = re.compile(r"RANGE[\s-]*END|HIGH\s+EU|RANGE\s+(HIGH|MAX)", re.I)
_PURPOSE = re.compile(r"PURPOSE|FUNCTION|ALARM\s+TYPE", re.I)
_SHEET_NO = re.compile(r"DATA\s*SHEET|^(?!.*P&ID).*DRAWING\s+N", re.I)
_DOC_NO = re.compile(r"\bVP1-\w-\w+-\w-\w+-\d{5}\b", re.I)
_NOTES = re.compile(r"^NOTES?\b|REMARK", re.I)
# What an equipment list gives for a machine's duty: the Lot 3 list writes it
# under "Specification" ("55490 m3/hr D.H.: 19.56 m", "1.2m3", "850 CMH, 3.8
# kW"), others under a heading that says so. Lot 2's "Capacity x No. of
# Equipment" is how many there are ("1 x 100%"), not what one does.
_EQUIPMENT_LIST = re.compile(r"EQUIPMENT\s+(\w+\s+){0,2}(LIST|SCHEDULE)", re.I)
_CAPACITY = re.compile(r"^SPECIFICATIONS?$|^(?!.*\bNO\.?\s+OF\b).*(CAPACITY|RATED\s+FLOW|FLOW\s*RATE)", re.I)
_RATE = re.compile(r"(?<![A-Za-z])(N?m3|N?m³|CMH|LPS|L\s*/\s*(h|hr|min)\b|t\s*/\s*h\b|tons?\b|kg\s*/\s*h\b)",
                   re.I)
CAPACITY_MAX = 120      # characters: a specification can run on into the medium and its pressure
# A list that gives each level a column of its own ("HH Alarm", "L Alarm").
_LEVEL_COLUMN = re.compile(r"\b(H{1,3}|L{1,3})\s*(ALARM|TRIP)\b", re.I)
_LEVELS = ("HHH", "HH", "H", "", "L", "LL", "LLL")      # as a ladder, top down
_KINDS = ("Trip", "Interlock", "Alarm", "Set point")
_DELETED = re.compile(r"^\W*DELETED?\W*$", re.I)
_DESCRIPTION = re.compile(r"DESCRIPTION|SERVICE|\bNAME\b|EQUIPMENT\s+NAME", re.I)
# Several instruments in one cell, as the FGD's set point list writes them:
# "10HTA01 CT001/CT002/CT003 ZV27" stands for each of the three.
_SHARED = re.compile(r"(\d\d[A-Z]{3}\d\d)[ -]?((?:[A-Z]{2}\d{3}[/, ]+)+[A-Z]{2}\d{3})")
_COLUMN_NUMBER = re.compile(r"^\(?\d{1,2}\)?(-\d)?$")
# Words of a list's own headings, which tell its header from a section title
# or a row without a tag.
_HEADING = re.compile(
    r"\b(TAG|KKS|NO|DESCRIPTION|SERVICE|NAME|TYPE|SIZE|UNITS?|VALUE|PURPOSE|RANGE|REV|REMARKS?|"
    r"NOTES?|MATERIAL|MODEL|QTY|KW|POWER|VOLTAGE|CURRENT|SPEED|SIGNAL|LOCATION|SYSTEM|RATING|"
    r"PRESS\w*|TEMP\w*|FLUID|P&ID|DRAWING|DWG|FROM|TO|CABLE|ALARM|LEVEL|MAKER|CONNECTION)\b", re.I)


class Row(NamedTuple):
    doc: str            # the file's name
    path: str           # relative to BASE_PATH
    page: int
    tag: str            # the tag as the row writes it, normalised
    cells: tuple        # ((heading, value), ...) left to right; heading may be ""


class Key(NamedTuple):
    label: str
    value: str
    note: str           # its reset value, and what a trip or interlock acts on
    row: Row


class Card(NamedTuple):
    tag: str            # normalised, as searched
    kind: str           # "Pump", "Level measurement", ... or ""
    description: str
    keys: tuple         # Key, the values that answer "what is it set to / rated at"
    lists: int          # list pages that name the tag
    scans: int          # of them without a text layer, which cannot be read
    cited: tuple        # numbers of the data sheets and drawings its rows give


def describe(tag: str) -> tuple:
    """(what the tag is, its group) from its equipment code: ("Pump",
    "motor"). ("", "") when the code says nothing this module knows."""
    m = _TAG_PARTS.match(kks.norm(tag))
    if not m or not m.group(4):
        return "", ""
    return _EQUIPMENT.get(m.group(4), (f"Equipment code {m.group(4)}", ""))


def tag_of(keyword: str) -> str:
    """The normalised tag a search stands for, or "" when the keyword is not
    one whole tag with its equipment part ("10PAC01AP001", not "10PAC01").
    A tag typed without its unit is not one tag: it stands for every unit."""
    text = (keyword or "").strip().upper()
    if not kks.KKS_RE.fullmatch(text):
        return ""
    tag = kks.norm(text)
    m = _TAG_PARTS.match(tag)
    return tag if m and m.group(4) else ""


# ── which pages ──────────────────────────────────────────────────────────────

def latest_sql(latest_only: bool) -> str:
    return ("AND f.id NOT IN (SELECT file_id FROM doc_revisions WHERE is_latest = 0)"
            if latest_only else "")


def list_pages(conn, tag: str, group: str, latest_only: bool = True) -> list:
    """[(file_id, name, path, page)] of the list documents that carry tag (or
    a longer tag it begins: 10LAD10CL003 is in its lists as ...XQ01), the
    ones that answer best for what the tag is first. A set point list that only
    names the tag's system comes after those: it may hold the tag in a shared
    cell (_SHARED), of which kks_tags has the first instrument only."""
    latest = latest_sql(latest_only)
    sql = f"""SELECT DISTINCT f.id, f.name, f.path, k.page, f.file_size_kb, f.page_count
              FROM kks_tags k JOIN files f ON f.id = k.file_id
              WHERE k.tag_norm GLOB ? AND k.page IS NOT NULL AND f.name != 'BASE_PATH'
                AND lower(f.path) LIKE '%.pdf' {latest} {{more}}
              ORDER BY f.name, k.page"""
    rows = conn.execute(sql.format(more=""), (tag + "*",)).fetchall()
    if group not in _KEYS:
        rows += conn.execute(sql.format(more="AND f.name LIKE '%Set%Point%'"),
                             (tag[:7] + "*",)).fetchall()
    # One of identical copies in two folders (same name, size and pages).
    seen, pages = set(), []
    for fid, name, path, page, size, count in rows:
        title = title_of(name) or name
        if not _DATA_DOC.search(title) or _NOT_DATA.search(title):
            continue
        key = (name.lower(), size, count, page)
        if key in seen:
            continue
        seen.add(key)
        pages.append((fid, name, path, page))
    first = _FIRST.get(group)
    if first is not None:
        pages.sort(key=lambda p: not first.search(title_of(p[1]) or p[1]))
    per_doc, out = {}, []
    for p in pages:
        per_doc[p[0]] = per_doc.get(p[0], 0) + 1
        if per_doc[p[0]] <= PAGES_PER_DOC:
            out.append(p)
    return out


# ── reading a row ────────────────────────────────────────────────────────────

def _lines(page) -> list:
    """The page's words as the page shows them, in visual lines top to bottom:
    [(y, [(x0, y0, x1, y1, text), ...] left to right)]."""
    import fitz
    mat = page.rotation_matrix
    words = []
    for x0, y0, x1, y1, text, *_ in page.get_text("words"):
        r = fitz.Rect(x0, y0, x1, y1) * mat
        if r.y1 - r.y0 > 0:
            words.append((r.x0, r.y0, r.x1, r.y1, text))
    words.sort(key=lambda w: ((w[1] + w[3]) / 2, w[0]))
    lines = []
    for w in words:
        cy, h = (w[1] + w[3]) / 2, w[3] - w[1]
        if lines and abs(lines[-1][0] - cy) < max(1.5, 0.4 * h):
            lines[-1][1].append(w)
        else:
            lines.append([cy, [w]])
    for line in lines:
        line[1].sort(key=lambda w: w[0])
    return lines


def _line_tags(words, rx=None) -> list:
    """[(normalised tag, first word, last word)] of the tags on one line, as
    rx reads them (kks.KKS_RE unless given)."""
    text, starts = "", []
    for w in words:
        starts.append(len(text) + (1 if text else 0))
        text += (" " if text else "") + w[4]
    found = []
    for m in (rx or kks.KKS_RE).finditer(text.upper()):
        idx = [i for i, s in enumerate(starts)
               if s < m.end() and s + len(words[i][4]) > m.start()]
        if idx:
            found.append((kks.norm(m.group(0)), idx[0], idx[-1]))
    return found


def _cells(words) -> list:
    """Words of one line split into cells at the gaps between them:
    [(x0, x1, text)]. A gap wider than about one letter height ends a cell."""
    cells = []
    for w in words:
        h = w[3] - w[1]
        if cells and w[0] - cells[-1][1] <= max(2.5, 0.9 * h):
            x0, _x1, text = cells[-1]
            cells[-1] = (x0, max(w[2], _x1), f"{text} {w[4]}")
        else:
            cells.append((w[0], w[2], w[4]))
    return cells


class _Grid:
    """The ruling lines of a page, and the cells they make."""

    def __init__(self, page, words):
        self.words = words
        self.width = page.rect.width
        self.h, self.v = self._edges(page)
        # The words by the height of their middle, for text(): a cable list
        # page of 3,000 words asked for 65,000 cells' text took 13 s scanning
        # them all.
        self._mid = [(w[1] + w[3]) / 2 for w in words]
        self._by_mid = sorted(range(len(words)), key=self._mid.__getitem__)
        self._mids = [self._mid[i] for i in self._by_mid]
        self._across = {}                   # (left, right) -> the lines across that column

    @staticmethod
    def _edges(page):
        """([(y, x0, x1)], [(x, y0, y1)]) of the horizontal and the vertical
        lines. A table drawn cell by cell has its lines in short pieces: those
        at one height that touch are put together. The dotted lines between the
        rows of a list printed from Excel are filled with a pattern, and only
        the clip paths, hair-thin boxes, say where they are."""
        # The lines and the page's turn in plain numbers: get_drawings() makes
        # Rect and Point objects of the thousands of lines of a page, which took
        # most of a second. get_cdrawings() gives the same as tuples.
        a, b, c, d, e, f = tuple(page.rotation_matrix)
        across, down = {}, {}

        def add(edges, at, start, end):
            edges.setdefault(round(at * 2) / 2, []).append((min(start, end), max(start, end)))

        def add_box(box):
            left, top, right, bottom = box
            x0, x1 = left * a + top * c + e, right * a + bottom * c + e
            y0, y1 = left * b + top * d + f, right * b + bottom * d + f
            if x1 < x0:
                x0, x1 = x1, x0
            if y1 < y0:
                y0, y1 = y1, y0
            width, height = x1 - x0, y1 - y0
            if height <= 1.6 and width > 2:                 # a line drawn as a thin box
                add(across, (y0 + y1) / 2, x0, x1)
            elif width <= 1.6 and height > 2:
                add(down, (x0 + x1) / 2, y0, y1)
            elif width > 2 and height > 2:
                for y in (y0, y1):
                    add(across, y, x0, x1)
                for x in (x0, x1):
                    add(down, x, y0, y1)

        for drawing in page.get_cdrawings(extended=True):
            clip = drawing["type"] == "clip"
            for item in drawing.get("items", ()):
                if clip:
                    if item[0] == "re" and min(abs(item[1][2] - item[1][0]),
                                               abs(item[1][3] - item[1][1])) <= 1.6:
                        add_box(item[1])
                elif item[0] == "l":
                    (x, y), (u, v) = item[1], item[2]
                    px, py = x * a + y * c + e, x * b + y * d + f
                    qx, qy = u * a + v * c + e, u * b + v * d + f
                    if abs(py - qy) < 0.8 and abs(px - qx) > 2:
                        add(across, py, px, qx)
                    elif abs(px - qx) < 0.8 and abs(py - qy) > 2:
                        add(down, px, py, qy)
                elif item[0] == "re":
                    add_box(item[1])

        def joined(edges):
            out = []
            for at in sorted(edges):
                start = end = None
                for a, b in sorted(edges[at]):
                    if end is not None and a <= end + 1.5:
                        end = max(end, b)
                        continue
                    if end is not None:
                        out.append((at, start, end))
                    start, end = a, b
                out.append((at, start, end))
            return out
        return joined(across), joined(down)

    def rules(self) -> list:
        """The y of every horizontal line across at least a quarter of the page."""
        covered = {}
        for y, a, b in self.h:
            covered[y] = covered.get(y, 0.0) + b - a
        return sorted(y for y, w in covered.items() if w > 0.25 * self.width)

    def cell(self, x: float, y: float):
        """The cell round a point, (x0, y0, x1, y1), or None outside a table.
        A line shorter than the cell is wide does not close it: a word struck
        through, or an inner line of the cell beside it."""
        left = max((k for k, a, b in self.v if k <= x and a - 1 <= y <= b + 1), default=None)
        right = min((k for k, a, b in self.v if k > x and a - 1 <= y <= b + 1), default=None)
        if left is None or right is None:
            return None
        lines = self._across.get((left, right))
        if lines is None:                   # the lines that close a column, once per column
            need = 0.8 * (right - left)
            lines = sorted(k for k, a, b in self.h if min(b, right) - max(a, left) >= need)
            self._across[left, right] = lines
        at = bisect.bisect_right(lines, y)
        if not 0 < at < len(lines):
            return None
        return left, lines[at - 1], right, lines[at]

    def text(self, cell, newline: str = " ") -> str:
        """The words in a cell, its lines joined by newline, in the page's
        reading order."""
        x0, y0, x1, y1 = cell
        lo = bisect.bisect_left(self._mids, y0 - 0.5)
        hi = bisect.bisect_right(self._mids, y1 + 0.5)
        out, last = "", None
        for i in sorted(self._by_mid[lo:hi]):
            w = self.words[i]
            if x0 <= (w[0] + w[2]) / 2 <= x1:
                y = self._mid[i]
                if last is not None:
                    out += newline if y - last > 0.4 * (w[3] - w[1]) else " "
                out, last = out + w[4], y
        return out

    def row(self, cell, y: float) -> list:
        """The cells at height y, left to right, of the row that holds cell."""
        cells = [cell]
        while (c := self.cell(cells[-1][2] + 1.5, y)) is not None and len(cells) < 80:
            cells.append(c)
        while (c := self.cell(cells[0][0] - 1.5, y)) is not None and len(cells) < 80:
            cells.insert(0, c)
        return cells

    def struck(self, word) -> bool:
        """Whether a line runs through a word."""
        x0, y0, x1, y1 = word[:4]
        h = y1 - y0
        return any(y0 + 0.25 * h < y < y1 - 0.2 * h and min(b, x1) - max(a, x0) > 0.7 * (x1 - x0)
                   for y, a, b in self.h)


def _shared_tags(grid, word) -> list:
    """The tags a cell of several instruments stands for (_SHARED), or []."""
    cell = grid.cell((word[0] + word[2]) / 2, (word[1] + word[3]) / 2)
    m = _SHARED.search(grid.text(cell).upper()) if cell else None
    return [m.group(1) + part for part in re.findall(r"[A-Z]{2}\d{3}", m.group(2))] if m else []


def _grid_rows(grid, tag_word, rx=None) -> list:
    """The rows of the ruled table a tag's word sits in: [[cell, ...], ...].
    More than one when the tag's cell is merged over several rows (one tag,
    several set points). [] when the lines do not make a row of it."""
    x, y = (tag_word[0] + tag_word[2]) / 2, (tag_word[1] + tag_word[3]) / 2
    own = grid.cell(x, y)
    if own is None or len((rx or kks.KKS_RE).findall(grid.text(own).upper())) != 1:
        return []                       # rows not ruled apart: a cell of many tags
    inner = sorted({k for k, a, b in grid.h
                    if own[1] + 3 < k < own[3] - 3 and b - a > 0.02 * grid.width
                    and not (a <= own[2] and b >= own[0])})
    ys = [own[1]] + inner + [own[3]]
    rows = [grid.row(own, (a + b) / 2) for a, b in zip(ys, ys[1:]) if b - a > 3]
    return [r for r in rows if len(r) >= 4]


def _grid_names(grid, cells, own, rx=None) -> list:
    """The heading of each cell of a ruled row: the text of the cells over it,
    in the header the tag's column leads up to. A heading merged over several
    columns names each of them ("DGN. PRESS." over IN and OUT)."""
    mids = [(c[0] + c[2]) / 2 for c in cells]
    x, y = (own[0] + own[2]) / 2, own[1]
    blank = [""] * len(cells)

    def over(top, bottom):
        """The heading texts between two heights, one per cell, top to bottom."""
        names = []
        for m in mids:
            parts, at = [], top + 1.5
            while at < bottom - 1:
                c = grid.cell(m, at)
                if c is None:
                    break
                text = grid.text(c)
                if text and not _COLUMN_NUMBER.match(text) and text not in parts:
                    parts.append(text)
                at = max(c[3], at) + 1.5
            names.append(" ".join(parts))
        return names

    for _ in range(120):
        c = grid.cell(x, y - 1.5)
        if c is None:
            return blank
        text = grid.text(c)
        y = c[1]
        if not re.search(r"[A-Za-z]{2}", text) or _line_tags([(0, 0, 0, 0, text)], rx):
            continue
        names = over(c[1], c[3])
        if len({n for n in names if _HEADING.search(n)}) < 3:
            continue                    # a section title, or a row without a tag
        up = grid.cell(x, c[1] - 1.5)
        if up is not None and abs(up[0] - c[0]) < 1.5 and abs(up[2] - c[2]) < 1.5:
            above = over(up[1], c[1])   # a header in two ruled rows
            if len(set(above) - {""}) >= 3:
                names = [" ".join(p for p in (a, n) if p) for a, n in zip(above, names)]
        return names
    return blank


def _header_words(lines, top: float, bottom: float) -> list:
    return [(w[0], w[2], w[4]) for y, words in lines if top < y < bottom
            for w in words if not _COLUMN_NUMBER.match(w[4])]


def _header(lines, first_data: int, rules: list, cells: list) -> list:
    """Heading words over the table: [(x0, x1, text)].

    The header is what lies between the rules above the first data row: the
    rule just over that row closes it, and the one above that opens it -- or
    one higher, as long as going higher names cells that had no heading (a
    header in two ruled rows, as the valve lists have). Going higher into the
    title block only adds words to cells already named, and stops there.
    Without rules, the lines just above the first data row, up to a wide gap.
    The "(1) (2) (3)" column numbers are left out."""
    if first_data <= 0:
        return []
    data_top = min(w[1] for w in lines[first_data][1])
    h = max(4.0, max(w[3] - w[1] for w in lines[first_data][1]))
    above = [y for y in rules if y <= data_top + 0.5]
    if len(above) >= 2:
        bottom = above[-1]
        tops = [y for y in above[:-1] if y < bottom - 1.2 * h][-3:]
        best, best_named = [], 0
        for top in reversed(tops):
            words = _header_words(lines, top, data_top)
            named = sum(1 for n in _headings(cells, words) if n)
            if named <= best_named:
                break
            best, best_named = words, named
        if best:
            return best
    out, below = [], lines[first_data][0]
    for y, words in reversed(lines[max(0, first_data - 8):first_data]):
        if below - y > 4.5 * max(max(w[3] - w[1] for w in words), 4.0):
            break
        out = [(w[0], w[2], w[4]) for w in words if not _COLUMN_NUMBER.match(w[4])] + out
        below = y
    return out


def _headings(cells, header) -> list:
    """The heading of each cell: the heading words over it, top to bottom.
    A word goes to the cell it overlaps most; one over no cell, to the
    nearest, if it is close."""
    names = [[] for _ in cells]
    for hx0, hx1, text in header:
        best, score = None, 0.0
        for i, (cx0, cx1, _t) in enumerate(cells):
            overlap = min(hx1, cx1) - max(hx0, cx0)
            if overlap > score:
                best, score = i, overlap
        if best is None:
            mid = (hx0 + hx1) / 2
            dist = [(min(abs(mid - cx0), abs(mid - cx1)), i) for i, (cx0, cx1, _t) in enumerate(cells)]
            d, i = min(dist) if dist else (1e9, None)
            if i is not None and d < 12:
                best = i
        if best is not None:
            names[best].append(text)
    return [" ".join(n) for n in names]


def read_rows(page, tag: str, rx=None) -> list:
    """[(tag as the row writes it, ((heading, value), ...))] of the rows of
    one PDF page that hold tag or a longer tag it begins, without the rows
    the list has withdrawn. tag "" reads every row with a tag. rx: the
    pattern a tag is read with, kks.KKS_RE unless given."""
    lines = _lines(page)
    tagged = [(i, _line_tags(words, rx)) for i, (_y, words) in enumerate(lines)]
    hits = [(i, norm, a, b) for i, tags in tagged for norm, a, b in tags
            if norm.startswith(tag) or tag[7:] and norm[:7] == tag[:7]]
    if not hits:
        return []
    grid = _Grid(page, [w for _y, words in lines for w in words])
    out, done, by_line = [], set(), []
    for i, norm, a, b in hits:
        first, last = lines[i][1][a], lines[i][1][b]
        word = (first[0], first[1], last[2], last[3])
        if grid.struck(first):
            continue
        if not norm.startswith(tag):        # the system's: does its cell hold the tag?
            if tag not in _shared_tags(grid, word):
                continue
            norm = tag
        rows = _grid_rows(grid, word, rx)
        if not rows:
            by_line.append((i, norm, a))
            continue
        x = (first[0] + last[2]) / 2
        for cells in rows:
            at = (round(cells[0][0]), round(cells[0][1]), round(cells[-1][1]))
            if at in done:
                continue                    # the row names its tag twice
            done.add(at)
            own = next(c for c in cells if c[0] <= x <= c[2])
            names = _grid_names(grid, cells, own, rx)
            # A column not ruled across is one tall cell, the text of every row
            # in it: of that, what stands beside the tag.
            tall = 3 * (own[3] - own[1])
            out.append((norm, tuple(
                (n, grid.text(c if c[3] - c[1] <= tall else (c[0], own[1], c[2], own[3]),
                              "; " if _NOTES.search(n) else " "))
                for n, c in zip(names, cells))))
    out += _line_rows(lines, tagged, by_line, grid.rules())
    return [(norm, cells) for norm, cells in out if not any(_DELETED.match(v) for _h, v in cells)]


def cell_under(page, tag: str, heading: str) -> str:
    """The whole text of the first cell in the tag's row whose heading matches,
    or "". For a table whose tag cell lists several tags, which share the row."""
    lines = _lines(page)
    grid = _Grid(page, [w for _y, words in lines for w in words])
    for _y, words in lines:
        for norm, a, b in _line_tags(words):
            if not norm.startswith(tag):
                continue
            x, y = (words[a][0] + words[b][2]) / 2, (words[a][1] + words[b][3]) / 2
            own = grid.cell(x, y)
            if own is None:
                continue
            cells = grid.row(own, y)
            for name, c in zip(_grid_names(grid, cells, own), cells):
                if re.search(heading, name, re.I):
                    return grid.text(c)
    return ""


def _line_rows(lines, tagged, hits, rules) -> list:
    """The rows of a table whose lines do not make cells: each hit's line of
    text, split at the gaps.

    The table's first data row is the first line with a tag where the tag
    column is and about as many cells as the row found: a title block's
    "=10BBA01 PROJECT DOCUMENT No." sits in the tag column of the Electrical
    Load List, in three cells beside the rows' sixteen. A line split into
    fewer than three cells is not a table row (a data sheet's prose that
    names the tag) and is left out."""
    if not hits:
        return []
    column = lines[hits[0][0]][1][hits[0][2]][0]          # x where the tag column starts
    wide = max(3, 0.6 * len(_cells(lines[hits[0][0]][1])))
    first = next((i for i, tags in tagged
                  if any(abs(lines[i][1][a][0] - column) < 15 for _n, a, _b in tags)
                  and len(_cells(lines[i][1])) >= wide),
                 hits[0][0])
    header = _header(lines, first, rules, _cells(lines[first][1]))
    out, done = [], set()
    for i, norm, _a in hits:
        cells = _cells(lines[i][1])
        if i in done or len(cells) < 3:
            continue
        done.add(i)
        names = _headings(cells, header)
        out.append((norm, tuple((n, c[2]) for n, c in zip(names, cells))))
    return out


# ── the card ────────────────────────────────────────────────────────────────

def _cell(row, rx):
    """The first value given under a heading rx matches, or "": a list may
    have two such columns and fill only one ("Input Range Units", "Range Units")."""
    return next((v.strip() for h, v in row.cells
                 if h and rx.search(h) and v.strip().upper() not in _NONE), "")


def _purpose(purpose: str, about: str) -> tuple:
    """("Trip", "HH", "FDF Trip") of a set point: what it is, its level, and
    what it acts on when its PURPOSE cell says ("Alarm(High High), FDF Trip").
    The level comes from the row's description when the purpose has none."""
    p = purpose.upper()
    if re.search(r"\bANN\b", p):
        kind = "Alarm"                      # "ABN TRIP ANN" announces a trip
    elif re.search(r"TRIP|\bMFT\b|SHUT\s*DOWN", p):
        kind = "Trip"                       # "Alarm(High High), FDF Trip" too
    elif "ALARM" in p:
        kind = "Alarm"
    elif re.search(r"\bINT|PERMI|POSSIBLE|INHIBIT|CONDITION|COMPLETE|START|STOP|OPEN|CLOSE|"
                   r"\b(RUN|ON|OFF)\b", p):
        kind = "Interlock"
    else:
        kind = "Set point"
    level = ""
    for text in (p, about.upper()):
        m = re.search(r"\b(HIGH|LOW)\b((?:[\s-]+\1\b)*)", text) \
            or re.search(r"\b(H{1,3}|L{1,3})\b(?=[-)\s]|$)()", text)
        if m:
            word = m.group(1)
            level = (word[0] * min(3, 1 + len(re.findall(word, m.group(2))))
                     if word in ("HIGH", "LOW") else word)
            break
    if "RESET" in p:                        # where the alarm goes off again
        level = f"{level} reset".strip()
    does = re.sub(r"^((HIGH|LOW|ABN|RESET)\b\s*)*((ALARM|ANN|INTERLOCK|INT|TRIP|CONTROL|SIL|HIGH|LOW|RESET)"
                  r"\b\s*/?\s*(\([^)]*\))?[\s.,:;]*)*", "", purpose.strip(), flags=re.I)
    return kind, level, does.strip(" ,.;") if re.search(r"[A-Za-z]{2}", does) else ""


def measurement_keys(rows) -> list:
    """Trip, interlock and alarm points, the most serious first and each kind
    from its highest level down, then the measuring range."""
    points, ranges = [], []
    for row in rows:
        unit = _cell(row, _UNIT)
        unit = "" if unit.upper() in _NONE else unit
        for heading, value in row.cells:
            m = _LEVEL_COLUMN.search(heading)
            if m and value.upper() not in _NONE and _NUMBER.match(value):
                points.append((m.group(2).capitalize(), m.group(1).upper(),
                               Key("", f"{value} {unit}".strip(), "", row)))
        value = _cell(row, _SET)
        if re.search(r"\d", value) and len(value) <= 60:
            kind, level, does = _purpose(_cell(row, _PURPOSE), _cell(row, _DESCRIPTION))
            if not does and kind in ("Trip", "Interlock"):
                does = _cell(row, _NOTES)   # where the turbine list says it
            reset = _cell(row, _RESET)
            note = [f"reset {reset}"] if reset else []
            if re.search(r"[A-Za-z]{2}", does):
                note.append(does[:160])
            points.append((kind, level, Key("", f"{value} {unit}".strip(), " · ".join(note), row)))
        low, high = _cell(row, _LOW), _cell(row, _HIGH)
        if unit and _NUMBER.match(low) and _NUMBER.match(high):
            ranges.append(Key("Range", f"{low} … {high} {unit}", "", row))
    # A bare "set point" column of an I/O or instrument list only when no set
    # point list names the tag: it repeats the value, at times beside the
    # output's unit ("175 mA").
    listed = [p for p in points if p[0] != "Set point" or _SETPOINT_DOC.search(p[2].row.doc)]
    points = listed or points
    points.sort(key=lambda p: (_KINDS.index(p[0]), _LEVELS.index(p[1].replace("reset", "").strip())))
    # One range: the one most lists give, the signal's own 4-20 mA aside.
    counts = {}
    for k in ranges:
        if not re.search(r"\bm?[AV]$", k.value):
            counts[k.value] = counts.get(k.value, 0) + 1
    ranges = [k for k in ranges if k.value in counts]
    ranges.sort(key=lambda k: -counts[k.value])
    return [k._replace(label=f"{kind} {level}".strip()) for kind, level, k in points] + ranges[:1]


def _with_unit(value: str, heading: str, row) -> str:
    """A number with the unit its column's heading gives, "3770" -> "3770 kW"."""
    if re.search(r"\bPH-W-V\b", heading):
        m = re.fullmatch(r"(\d)-(\d)-(\d+)", value)
        return f"{m.group(3)} V, {m.group(1)}-phase" if m else value
    if not re.fullmatch(r"[-+~<>≤≥\d.,/ ]+", value):
        return value                        # it has its own, or is not a number
    if re.search(r"SIZE|\bDN\b", heading, re.I) and re.search(r"\bDN\b", heading):
        return f"DN {value}"
    for rx, unit in _HEAD_UNIT:
        m = rx.search(heading)
        if m:
            return f"{value} {unit(m)}"
    unit = _cell(row, _UNIT)                # a UNIT column beside it
    return f"{value} {unit}" if re.fullmatch(r"kW", unit, re.I) and "RATED" in heading.upper() else value


def _same(a: str, b: str) -> bool:
    """Whether two lists give one value: 3770 kW and 3770.00 kW, 290 A and
    289.72 A (rounded)."""
    if a.upper() == b.upper():
        return True
    m, n = re.match(r"\d+(\.\d+)?", a.replace(",", "")), re.match(r"\d+(\.\d+)?", b.replace(",", ""))
    if not m or not n:
        return False
    x, y = float(m.group(0)), float(n.group(0))
    return abs(x - y) <= 0.02 * max(x, y)


def other_motor(row) -> str:
    """"M02 PULVERIZER C CLASSIFIER VANE" when the row is of a second motor
    under the machine's tag, "" for its main one."""
    numbers = [m.group(1) for _h, v in row.cells for m in _MOTOR_NO.finditer(v)]
    if not numbers or numbers[0] == "01":
        return ""
    return f"M{numbers[0]} {_cell(row, _DESCRIPTION)}".strip()


def _keys(group: str, rows) -> tuple:
    """The values that answer "what is it set to / rated at", each with the
    row it was read from, in a fixed order. For a motor or a valve only the
    lists that answer best for it (_FIRST) speak: a cable schedule has a
    VOLTAGE column too. Two lists that disagree are both shown."""
    out = []
    if group not in _KEYS:                  # a relay or a switch has set points too
        for k in measurement_keys(rows):
            if not any(o.label == k.label and o.value == k.value and k.note in ("", o.note)
                       for o in out):
                out.append(k)
        return tuple(out)
    speak = [r for r in rows if _FIRST[group].search(title_of(r.doc) or r.doc)]
    for label, rx, numeric in _KEYS[group]:
        found = []
        for row in speak:
            for heading, value in row.cells:
                value = value.strip()
                if not heading or not re.search(rx, heading, re.I) or value.upper() in _NONE \
                        or not (_NUMBER.match(value) if numeric else 2 <= len(value) <= 60):
                    continue
                value = _with_unit(value, heading, row)
                other = other_motor(row) if group == "motor" else ""
                if other and label != "Power":
                    break                   # of a second motor, what it is and its power
                if not any(f.note == other and (_same(f.value, value) if numeric
                                                else f.value.upper() == value.upper())
                           for f in found):
                    found.append(Key(label, value, other, row))
                break
        out += found
    return tuple(out)


def capacity(rows, tag: str) -> tuple:
    """What an equipment list gives for the item's duty, each value once:
    ("Capacity", "55490 m3/hr D.H.: 19.56 m"). A specification that gives no
    flow, volume or load (a gate's size and angle) is called that. The
    lists' Chinese fonts turn a full-width colon into "烉" and ℃ into "ć"."""
    out = []
    for row in sorted(rows, key=lambda r: r.tag != tag):
        if not _EQUIPMENT_LIST.search(title_of(row.doc) or row.doc):
            continue
        for heading, value in row.cells:
            heading = (heading or "").strip()
            value = value.replace("烉", ":").replace("：", ":")
            value = re.sub(r"\s+", " ", re.sub(r"(?<=\d)ć", "°C", value)).strip()
            if not heading or not _CAPACITY.search(heading) or value.upper() in _NONE \
                    or not re.search(r"\d", value):
                continue
            if len(value) > CAPACITY_MAX:
                value = value[:CAPACITY_MAX - 1].rstrip(" ,;:") + "…"
            label = ("Specification" if heading.upper().startswith("SPEC") and not _RATE.search(value)
                     else "Capacity")
            if not any(k.value.upper() == value.upper() for k in out):
                out.append(Key(label, value, "", row))
            break
    return tuple(out)


def whole_texts(cells, wanted) -> list:
    """The texts of the cells wanted(heading, value) takes, one a column; the columns that are
    one text cut in two (DESCRIPTION 1, DESCRIPTION 2) put together."""
    columns = {}
    for heading, value in cells:
        value = " ".join(value.split()).strip(" ;,-")
        if value.upper() not in _NONE and wanted(heading, value):
            columns.setdefault(re.sub(r"\W*\d+\s*$", "", heading), {})[value] = None
    return [" ".join(values) for values in columns.values()]


def description(rows, tag: str) -> str:
    """What the lists call the tag: from a row of the tag itself before one
    of its signals (10LAB33AA201, not 10LAB33AA201XB01 "... VALVE OPEN")."""
    for row in sorted(rows, key=lambda r: r.tag != tag):
        named = {}                      # a cable schedule's second EQUIPMENT DESCRIPTION is the tag
        for heading, value in row.cells:
            if _DESCRIPTION.search(heading) and re.search(r"[A-Za-z]{3}", value):
                named.setdefault(heading, value)
        texts = whole_texts(named.items(), lambda _heading, _value: True)
        if texts:
            return texts[0]
    return ""


def cited(rows) -> tuple:
    """The document numbers the rows give for the item's data sheet or
    drawing ("MOTOR DATA SHEET NO.", "Project Drawing Number for Valve"). Only
    a motor or a valve list: the drawings an I/O list cites are wiring."""
    out = []
    for row in rows:
        if not re.search(r"(MOTOR|VALVE)\s+(\w+\s+){0,3}LIST", title_of(row.doc) or row.doc, re.I):
            continue
        for heading, value in row.cells:
            if _SHEET_NO.search(heading):
                out += [n.upper() for n in _DOC_NO.findall(value)]
    return tuple(dict.fromkeys(out))


def gather(db_path: str, tag: str, latest_only: bool = True) -> Card:
    """Read what the database's lists say about tag (normalised, from tag_of)."""
    import fitz
    from core import tag_dcs, tag_maker, tag_place, tag_supply      # which take their rows and types from here
    kind, group = describe(tag)
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        base = conn.execute("SELECT path FROM files WHERE name = 'BASE_PATH'").fetchone()
        pages = list_pages(conn, tag, group, latest_only)
    except BaseException:
        conn.close()
        raise
    rows, scans, by_file = [], 0, {}
    for fid, name, path, page in pages[:PAGES_MAX]:
        by_file.setdefault((fid, name, path), []).append(page)
    for (_fid, name, path), page_nos in by_file.items():
        full = os.path.join(base[0], path) if base else path
        with FITZ_LOCK:                     # one PDF at a time, so a preview can go between
            try:
                doc = fitz.open(full)
            except Exception:
                continue                    # moved or damaged: the search itself says so
            try:
                for p in page_nos:
                    if not 1 <= p <= doc.page_count:
                        continue
                    found = read_rows(doc[p - 1], tag)
                    rows += [Row(name, path, p, norm, cells) for norm, cells in found]
                    if not found and len(doc[p - 1].get_text("words")) < 20:
                        scans += 1
            finally:
                doc.close()
    root, latest = (base[0] if base else ""), latest_sql(latest_only)
    try:
        # After what it is rated at: what feeds it, where it is, what the DCS calls it.
        supply = () if group == "measurement" else tuple(tag_supply.keys(
            conn, root, tag, group, rows, latest))
        io, of = tag_dcs.io_rows(conn, root, tag, rows, latest, Row)
        dcs = tuple(tag_dcs.keys(io, tag, of))
        place = tuple(tag_place.keys(conn, tag, rows, latest, tag_dcs.pid_number(io)))
        maker = tuple(tag_maker.keys(conn, root, tag, rows, latest)) if group == "valve" else ()
    finally:
        conn.close()
    values = _keys(group, rows) if group == "measurement" else capacity(rows, tag) + _keys(group, rows)
    return Card(tag, kind, description(rows, tag), values + maker + supply + place + dcs,
                len(pages), scans, cited(rows) if group in _KEYS else ())
