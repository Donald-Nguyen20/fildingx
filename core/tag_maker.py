"""
core/tag_maker.py — who made a valve, and the maker's drawing of it.

DB Search shows this (ui/equipment_panel.py) among the values core/tag_data.py reads from the
lists. Qt-free; the database and the PDFs are only read.

The valve lists of all lots have a column for the maker, and those of Lots 1 and 2 and of the
FGD one for the number of the maker's drawing. The drawings themselves are in documents titled
"Outline Drawing for Manual Valves" and the like: a table of every valve of a system, then the
drawings, one for many valves. That table is read too, and first, since it is the one that goes
with the drawings: the instrument air valve list says 912-C20032 where the drawing is L10-087141.
A Lot 3 list has a "DRAWING No." beside its "MANUFACTURE" that is something else, the P&ID, the
list's own number or the model, and is passed over (_drawing_of).

Which page is the drawing:
- where the table gives a page, that one (_Document.sheet);
- else one that has the number on it and is no table of valves (is_table), in the documents that
  hold the drawings of the valve's system before any other (_rank); of several the one that names
  the valve (best).
Of a long number the first _TELLS characters do: OCR has "CA4 2556-20-9974453794-17" right on no
page of 50. A number whose drawing is not found links to the list that gives it. Some are not in
the library, and PK Valves' pages are pictures no OCR has read; the page that names the valve is
no answer there, as often the drawing of its actuator or its neighbour.

Measured on 2027-01-01 on the 9,975 valves of the lists, both units: 6,215 have a maker, 2,940 a
drawing number and 2,458 the drawing's page. Every page was looked at, 305 of them: check a change
in the same way, there is no test for it.
"""
import os
import re

from core import fts_search, tag_data
from core.doc_category import title_of
from core.hit_preview import FITZ_LOCK, Spot
from core.tag_spares import Place

_VALVES = re.compile(r"VALVE|DAMPER", re.I)
_DRAWINGS = re.compile(r"DRAWING", re.I)
_NOT_ITS = re.compile(r"ACTUATOR|SPARE|PROCEDURE|TRAINING|CALCULATION|REPORT|P\s?&\s?ID", re.I)
_MAKER = re.compile(r"^(Q\W?TY\s+)?(VALVE\s+)?(MAKER|MANUFACT\s?UR\s?E?\s?R?|BRAND)(\s+NAME)?$", re.I)
_MAKERS_DRAWING = re.compile(r"(MAKER|MANUFACTURER|VENDOR)\W*S?\W+(DRAWING|DWG)", re.I)
_DRAWING = re.compile(r"^(DRAWING|DWG)\W*N(O|UMBER)\b", re.I)
_PAGE = re.compile(r"\bPAGE\s+N(O|UMBER)\b", re.I)
_NO_NUMBER = re.compile(r"^(LATER|TB[AD]|APPENDIX|ATTACHMENT|PAGE)\b", re.I)
# What a page of a table says and a drawing does not: the headings beside a drawing's number.
_TABLE = re.compile(r"(MAKER|MANUFACTURER)\W*S?\W+DR\s?AW|Q\W?TY\W+(MAKER|DWG)|CLASS\W+Q\W?TY\W+DWG|"
                    r"INSCRIPTION\W+(\w+\W+){0,2}DWG|MAKER\W+DRAWING|VENDOR\W?S\s+CRITERIA|SUPPLIER\W?S\s+DOCUMENT|"
                    r"VALVE\s+LIST\s+FOR|HEAVIEST\s+PART|TABLE\s+OF\s+CONTENTS|SPECIFICATION\s+SHEET|"
                    r"UN[IL]T\s*[12]?\s*TA?G\b", re.I)
# The Lot 1 lists leave the spaces out of a name: "KITZCORPO", "OKANOVALVE", "SPX.FLOW".
_RUN_TOGETHER = re.compile(r"(?<=[A-Za-z]{3})(?=(?:LTD|CORPO|STEEL|DENKI|VALVE|SEISAKU)\b|Japan\b)")
_APART = re.compile(r"(?<=\d{3})(?=[A-Z]{1,2}$)")
# How often a drawing says its own number at most, OCR's repeats included, and the tags on it.
_SAID, _SAID_BY_TAGS, _TAGS, _ALL_TAGS = 8, 4, 15, 60
_TELLS = 24             # characters of a number that do: OCR cuts the long ones off
_TABLE_PAGES = 2        # pages of a drawing document read for the valve's row
_NEVER = 9


def _text(value: str) -> str:
    return " ".join(value.replace("\u2010", "-").split())


def _makers(rows) -> list:
    """[(maker, row)], each once: "KSB Ltd" of one list is "KSB Valves" of the next."""
    found = {}
    for row in rows:
        name = re.sub(r"^\d\s+", "", _text(tag_data._cell(row, _MAKER)))
        if re.search(r"[A-Za-z]{2}", name) and not _NO_NUMBER.match(name):
            name = _RUN_TOGETHER.sub(" ", re.sub(r"(?<=\w)\.\s?(?=[A-Z]{3})", " ", name))
            name = re.sub(r"\bCORPO$", "CORPORATION", name)
            found.setdefault(re.match(r"\W*(\w*)", name)[1].upper(), (name, row))
    return list(found.values())


def _drawing_of(row) -> tuple:
    """(the number of the maker's drawing a row gives, the page it says that is on)."""
    makers = any(h == "MAKER" for h, _v in row.cells) or not re.search(r"LIST", title_of(row.doc) or row.doc, re.I)
    for heading, value in row.cells:
        value = _text(value)
        if (_MAKERS_DRAWING.search(heading) or makers and _DRAWING.search(heading)) \
                and re.search(r"\d", value) and len(re.sub(r"\W", "", value)) > 3 \
                and not _NO_NUMBER.match(value) and not tag_data._DOC_NO.search(value):
            page = re.search(r"\d+", tag_data._cell(row, _PAGE))
            return re.sub(r"\s*-\s*", "-", value), int(page[0]) if page else 0
    return "", 0


def _rows_of(base: str, name: str, path: str, pages, tag: str) -> list:
    """The rows of a document's pages for a tag, or every row for ""."""
    import fitz
    with FITZ_LOCK:
        try:
            with fitz.open(os.path.join(base, path)) as doc:
                return [tag_data.Row(name, path, page, norm, cells) for page in pages
                        for norm, cells in tag_data.read_rows(doc[page - 1], tag)]
        except Exception:                       # noqa: BLE001 -- moved or damaged: the lists still tell
            return []


def _drawing_tables(conn, base: str, tag: str, latest: str) -> tuple:
    """The documents that hold the drawings and name the valve: ([the valve's rows in their
    tables], [(name, path)]), a scanned one without rows."""
    pages = {}
    for name, path, page in conn.execute(
            f"""SELECT DISTINCT f.name, f.path, k.page FROM kks_tags k JOIN files f ON f.id = k.file_id
                WHERE k.tag_norm GLOB ? AND k.page IS NOT NULL AND f.name LIKE '%drawing%'
                  AND lower(f.path) LIKE '%.pdf' {latest} ORDER BY f.name, k.page""", (tag + "*",)):
        title = title_of(name) or name
        if _VALVES.search(title) and _DRAWINGS.search(title) and not _NOT_ITS.search(title) \
                and not tag_data._DATA_DOC.search(title):       # a list with drawings has been read
            pages.setdefault((name, path), []).append(page)
    return ([row for (name, path), numbers in pages.items()
             for row in _rows_of(base, name, path, numbers[:_TABLE_PAGES], tag)], list(pages))


def _squashed(number: str) -> str:
    return re.sub(r"[\W_]", "", number).upper()


class _Document:
    """The text of a document's pages as indexed, OCR's included, and the tags on them."""

    def __init__(self, conn, path: str):
        self.text, self.tags = {}, {}
        fid, = conn.execute("SELECT id FROM files WHERE path = ?", (path,)).fetchone()
        for page, text in conn.execute("SELECT page_start, content FROM chunks WHERE file_id = ? "
                                       "AND page_start IS NOT NULL ORDER BY id", (fid,)):
            self.text[page] = f"{self.text.get(page, '')} {text}"
        for page, norm in conn.execute("SELECT page, tag_norm FROM kks_tags WHERE file_id = ?", (fid,)):
            self.tags.setdefault(page, set()).add(norm)
        self.flat = {page: _squashed(text) for page, text in self.text.items()}

    def is_table(self, page: int, number: str) -> bool:
        """Whether a page that has a drawing's number on it is a table of valves and no drawing."""
        text, tags = self.text.get(page, ""), len(self.tags.get(page, ()))
        few = tags < _TAGS or re.search(rf"DRAWING\s+NO\W*{re.escape(number)}", text, re.I)
        return bool(_TABLE.search(text)) or tags > _ALL_TAGS \
            or self.flat.get(page, "").count(_squashed(number)[:_TELLS]) > (_SAID if few else _SAID_BY_TAGS)

    def drawn_on(self, number: str) -> list:
        """The pages that have the number on them and are no table."""
        flat = _squashed(number)[:_TELLS]
        return [p for p, text in self.flat.items() if flat in text and not self.is_table(p, number)]

    def best(self, number: str, tag: str) -> int:
        """Of those, the one that names the valve, and of several the one that names the fewest: a
        sheet for each size of it, and a rack's assembly before the valve's own."""
        def order(page):
            tags = self.tags.get(page, ())      # "10/20HFE71 AA001" is indexed as Unit 2's alone
            return (0, len(tags), page) if any(t.startswith(tag[2:], 2) for t in tags) else (1, 0, page)
        drawn = self.drawn_on(number)
        page = min(drawn, key=order, default=0)
        written, of = re.escape(number), r"([2-9])\s*/\s*[2-9]"  # "2/2" only lists the valves
        sheet = re.search(rf"{written}\W+{of}\b|\b{of}\W+(?:S/N\W+)?{written}", self.text.get(page, ""))
        first = page - int(sheet[1] or sheet[2]) + 1 if sheet else page
        return first if first in drawn else page

    def sheet(self, number: str, sheet: int, row, table: list) -> int:
        """The page a table means by a drawing's page number.

        Lot 1's is the one printed on the sheet, a page or two behind the PDF's and not
        always the same: the drawings that have their number on them tell by how much, and
        where none does ("( 6 / 9 )" on a page of lines) the numbers printed do. Lot 2's
        counts from the end of the table."""
        votes = {}
        for other, at in {_drawing_of(r) for r in table}:
            pages = self.drawn_on(other) if at else ()
            for page in pages:                  # a number on one page alone tells the most
                votes.setdefault(page - at, []).append(1 / len(pages))
        by = max(votes, key=lambda k: (round(sum(votes[k]), 3), -abs(k)), default=0)
        if len(votes.get(by, ())) < 2:
            by = self._printed()
        if by is None:
            by = row.page
            while self.is_table(by + 1, number):
                by += 1
            return by + sheet if by + sheet in self.text else 0
        page, drawn = by + sheet, self.drawn_on(number)
        return next((p for p in (page, page + 1, page - 1) if p in drawn), page if page in self.text else 0)

    def _printed(self):
        """By how much the printed page numbers ("7 / 46") are behind the PDF's, or None."""
        by = {}
        for page, text in self.text.items():
            for k in {page - int(n) for n in re.findall(r"(?<![\d.,/-])\(?\s*(\d{1,3})\s*/(?!\s*\d+\s*[\"”/])", text)}:
                by[k] = by.get(k, 0) + 1
        most = max(by, key=by.get, default=None)
        return most if most is not None and by[most] > len(self.text) / 2 else None


def _with_number(conn, number: str, tag: str, own, row, latest: str) -> tuple:
    """(name, path, page) of the drawing that has the number on it, or (). own: the documents
    that hold the drawings of the valve's system."""
    found = {(0, name, path) for name, path in own}
    for written in dict.fromkeys((number, _APART.sub(" ", number))):    # "612X GB 4739EA" is "4739 EA" there
        found.update((_rank(name, number, row), name, path) for name, path in conn.execute(
            f"""SELECT DISTINCT f.name, f.path FROM chunks_fts
                JOIN chunks c ON c.id = chunks_fts.rowid JOIN files f ON f.id = c.file_id
                WHERE chunks_fts MATCH ? AND c.page_start IS NOT NULL AND lower(f.path) LIKE '%.pdf' {latest}""",
            (f"content : ({fts_search.phrase(written).rstrip('*').strip()})",)))
    for rank, name, path in sorted(found):
        if rank == _NEVER:
            break
        page = _Document(conn, path).best(number, tag)
        if page:
            return name, path, page
    return ()


def _rank(name: str, number: str, row) -> int:
    """Which document to look in first for the drawing of a row: the one it cites, then those of
    other valves' drawings, the pictures behind a spare part list, other drawings, a manual."""
    title = title_of(name) or name
    if name.upper().startswith(tag_data.cited([row]) or ("\0",)):
        return 0
    if len(_squashed(number)) < 6:              # "1227" is on a page of anything
        return _NEVER
    if "SPARE" in title.upper():
        return 2
    if _NOT_ITS.search(title):
        return _NEVER
    if _DRAWINGS.search(title) or "ASSEMBLY" in title.upper():
        return 1 if "VALVE" in title.upper() else 3
    return 4 if re.search(r"(INSTRUCTION|MAINTENANCE)\s+MANUAL|\bIM\b", title, re.I) else _NEVER


def keys(conn, base: str, tag: str, rows, latest: str) -> list:
    """[Key] of who made the valve and the maker's drawing. rows: the list rows tag_data.gather
    read for it."""
    listed = [r for r in rows if r.tag.startswith(tag) and _VALVES.search(title_of(r.doc) or r.doc)
              and not _NOT_ITS.search(title_of(r.doc) or r.doc)]
    drawn, own = _drawing_tables(conn, base, tag, latest)
    out = [tag_data.Key("Maker", name, "", row) for name, row in _makers(listed) or _makers(drawn)]
    given = {}
    for row in drawn + listed:                  # the table of the drawings' own document first
        number, sheet = _drawing_of(row)
        flat = _squashed(number)
        if number and not any(flat.startswith(k) or k.startswith(flat) for k in given):  # "4739 E", "4739 EA"
            given[flat] = number, sheet, row
    found = {}
    for number, sheet, row in given.values():
        page = sheet and _Document(conn, row.path).sheet(
            number, sheet, row, _rows_of(base, row.doc, row.path, [row.page], ""))
        at = (row.doc, row.path, page) if page else _with_number(conn, number, tag, own, row, latest)
        if at:                                  # seen whole: a frame round its number would show a corner
            whole = Spot(at[2], (), False),
            found.setdefault(at, tag_data.Key("Maker's drawing", number, "", Place(*at, whole, number)))
    return out + (list(found.values())[:2] or [tag_data.Key("Maker's drawing", number, "", row)
                                               for number, _s, row in list(given.values())[:1]])
