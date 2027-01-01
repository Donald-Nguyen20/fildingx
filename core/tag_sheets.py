"""
core/tag_sheets.py — the data sheets of the equipment a KKS tag names.

DB Search shows them (ui/equipment_panel.py) beside the values core/tag_data.py
reads from the lists: a list gives a motor's power, its data sheet the rest.
Nothing is read out of a sheet, whose form differs with every maker; the page
itself is shown. Qt-free; the database and the PDFs are only read.

Which document. One whose title says data sheet and that names the tag
(kks_tags, so a scanned sheet read by OCR is found too), and one the tag's row
in the motor or valve list cites by number ("MOTOR DATA SHEET NO."). A boiler
supplier's data sheets sit in "Specification and Drawings for ...": such a
document counts when the tag stands on a page that reads like a data sheet.
So does a cited outline drawing; most valves are only in the table of tags at
the front of theirs, which is not shown here: the values link to the drawing
itself (core/tag_maker.py).
For a measurement, also the sheets of the machine it sits on: the pump, fan or
mill of the same system section (10PAC02CT009 -> 10PAC02AP001).

Which page. One document often holds the sheets of a whole system behind an
index that names every tag. A data sheet page names few tags and many of the
words data sheets are made of (_WORDS); an index is the other way round. A
divider ("APPENDIX A1, Seawater Booster Pump, =00GCA01 AP003/4") stands for the
page after it.
"""
import os
import re
import sqlite3
from typing import NamedTuple

from core import tag_data
from core.doc_category import title_of
from core.hit_preview import FITZ_LOCK, Spot, locate, render

_SHEET = re.compile(r"DATA\s*-?\s*SHEET", re.I)
_SPECIFICATION = re.compile(r"SPECIFICATION", re.I)
_NOT_ITS = re.compile(r"CABLE|MEDIA|NOISE", re.I)      # they name a tag, but describe something else
_INSTRUMENT = re.compile(r"INSTRUMENT|TRANSMITTER|GAUGE", re.I)
# Which sheet first, by what the tag is.
_FIRST = {
    "measurement": _INSTRUMENT,
    "valve": re.compile(r"VALVE|MOV", re.I),
    "motor": re.compile(r"^(?!.*MOTOR).*(EQUIPMENT|PUMP|FAN|BLOWER|MECHANICAL)", re.I),
}
_WORDS = re.compile(
    r"\b(RATED|RATING|TYPE|MODEL|CAPACITY|FLOW|HEAD|POWER|KW|SPEED|RPM|VOLTAGE|MATERIAL|DESIGN|"
    r"PRESSURE|TEMPERATURE|RANGE|ACCURACY|EFFICIENCY|MANUFACTURER|INSULATION|BEARING|WEIGHT|SEAL|"
    r"CASING|IMPELLER|SIZE|NPSH|FREQUENCY|CURRENT|OUTPUT|ENCLOSURE)\b", re.I)
_ENOUGH = 8             # of those words on a page make it a data sheet
_FEW_TAGS = 8           # tags on it at most; an index has more
_DIVIDER = 60           # a page of fewer words announces the sheet behind it
_OWN_MAX, _RELATED_MAX = 3, 2
_PAGES_MAX = 10         # pages shown of one sheet
_SCORED_MAX = 60        # pages looked at in a document the tag is not on
_IMAGE_WIDTH = 1000     # px; the panel shows it narrower, a click opens the page itself


class Sheet(NamedTuple):
    tag: str            # whose it is, the tag searched or its machine's
    doc: str            # the file's name
    path: str           # relative to BASE_PATH
    spots: tuple        # its pages in order, each a Spot with the tag's boxes on it
    image: tuple        # (rgb bytes, width, height) of the first, margins cut off


def _named_in(conn, tag: str, latest: str) -> list:
    """[(file_id, name, path, [page])] of the data sheets and specifications
    that name tag."""
    found = {}
    for fid, name, path, page in conn.execute(
            f"""SELECT DISTINCT f.id, f.name, f.path, k.page
                FROM kks_tags k JOIN files f ON f.id = k.file_id
                WHERE k.tag_norm GLOB ? AND k.page IS NOT NULL AND f.name != 'BASE_PATH'
                  AND lower(f.path) LIKE '%.pdf' {latest}
                ORDER BY f.name, k.page""", (tag + "*",)):
        title = title_of(name) or name
        if (_SHEET.search(title) or _SPECIFICATION.search(title)) and not _NOT_ITS.search(title):
            found.setdefault((fid, name, path), []).append(page)
    return [(fid, name, path, pages) for (fid, name, path), pages in found.items()]


def _cited_in(conn, tag: str, numbers, latest: str) -> list:
    """The same, of documents given by number."""
    out = []
    for number in numbers:
        row = conn.execute(
            f"""SELECT f.id, f.name, f.path FROM files f
                WHERE f.doc_number = ? AND lower(f.path) LIKE '%.pdf' {latest}
                ORDER BY f.name LIMIT 1""", (number,)).fetchone()
        if row:
            pages = [p for p, in conn.execute(
                "SELECT DISTINCT page FROM kks_tags WHERE file_id = ? AND tag_norm GLOB ? "
                "AND page IS NOT NULL ORDER BY page", (row[0], tag + "*"))]
            out.append((*row, pages))
    return out


def _machines(conn, tag: str, latest: str) -> list:
    """The driven machines of the tag's system section: those with a data
    sheet of their own if there are many (a boiler feed pump's section has its
    oil pumps too), and [] when it still does not say which one is meant."""
    found = {}
    for machine, name in conn.execute(
            f"""SELECT DISTINCT substr(k.tag_norm, 1, 12), f.name
                FROM kks_tags k JOIN files f ON f.id = k.file_id
                WHERE k.tag_norm GLOB ? {latest}""",
            (tag[:7] + "A[CEFJMNP][0-9][0-9][0-9]*",)):
        found[machine] = found.get(machine, False) or bool(
            _SHEET.search(name) and not _NOT_ITS.search(name))
    if len(found) > _RELATED_MAX:
        found = {m: True for m, sheet in found.items() if sheet}
    return sorted(found) if len(found) <= _RELATED_MAX else []


def _cited_by_lists(conn, base: str, tag: str, latest_only: bool) -> tuple:
    """The document numbers a machine's row in the motor list cites."""
    import fitz
    rows = []
    for _fid, name, path, page in tag_data.list_pages(conn, tag, "motor", latest_only):
        if not re.search(r"MOTOR\s+LIST", name, re.I):
            continue
        with FITZ_LOCK:
            try:
                with fitz.open(os.path.join(base, path)) as doc:
                    rows += [tag_data.Row(name, path, page, norm, cells)
                             for norm, cells in tag_data.read_rows(doc[page - 1], tag)]
            except Exception:
                continue
    return tag_data.cited(rows)


def _picture(image: tuple) -> tuple:
    """A rendered page without its white margins, for a narrow panel."""
    from PIL import Image
    img = Image.frombytes("RGB", image[1:], image[0])
    box = img.convert("L").point(lambda v: 255 if v < 235 else 0).getbbox()
    if box:
        img = img.crop((max(0, box[0] - 8), max(0, box[1] - 8), box[2] + 8, box[3] + 8))
    if img.width > _IMAGE_WIDTH:
        img = img.resize((_IMAGE_WIDTH, max(1, img.height * _IMAGE_WIDTH // img.width)),
                         Image.LANCZOS)
    return img.tobytes(), img.width, img.height


def _sheet(conn, db_path: str, base: str, tag: str, found: tuple, cited: bool):
    """The Sheet in one document, or None when no page of it is the tag's."""
    import fitz
    fid, name, path, named = found
    full = os.path.join(base, path)
    tags = {}                               # page -> the equipment it names
    for page, other in conn.execute(
            "SELECT DISTINCT page, substr(tag_norm, 1, 12) FROM kks_tags "
            "WHERE file_id = ? AND length(tag_norm) >= 12 AND page IS NOT NULL", (fid,)):
        tags.setdefault(page, set()).add(other)
    ocr = {}                                # page -> its text as indexed, for a scan
    for first, last, text in conn.execute(
            "SELECT page_start, page_end, content FROM chunks WHERE file_id = ? "
            "AND page_start IS NOT NULL", (fid,)):
        if first == (last or first):
            ocr[first] = ocr.get(first, "") + " " + (text or "")

    with FITZ_LOCK:
        with fitz.open(full) as doc:
            count = doc.page_count

            def text(page):
                # A scan often carries a stamp ("( 3 / 11 )") as its only text.
                return max(doc[page - 1].get_text(), ocr.get(page, ""), key=len)

            def score(page):
                return len({w.upper() for w in _WORDS.findall(text(page))})

            def best(pages):
                return max(pages, key=lambda p: (score(p), -p), default=None)

            named = [p for p in named if 1 <= p <= count]
            few = [p for p in named if len(tags.get(p, ())) <= _FEW_TAGS]
            page = best(few)
            # A divider names the tag and has next to nothing else on it.
            dividers = [p for p in few if p < count and 0 < len(text(p).split()) < _DIVIDER
                        and score(p + 1) >= _ENOUGH]
            if page is not None and score(page) < _ENOUGH and dividers:
                page = dividers[0] + 1
            if page is None or score(page) < _ENOUGH:
                # Not on a page of its own: the whole document may be about it,
                # unless its sheets name the machines of other systems only (a
                # motor list gives a lube oil pump the fan's main motor sheet).
                everything = set().union(*tags.values()) if tags else set()
                machines = {t[2:5] for t in everything if re.match(r"A[CEFJMNP]", t[7:9])}
                if not named and machines and tag[2:5] not in machines:
                    return None
                # Not so for a cited outline drawing: it covers a maker's every valve.
                if cited and (_SHEET.search(name) or _SPECIFICATION.search(name)) \
                        or _SHEET.search(name) and len(everything) <= 4:
                    whole = best(range(min(2, count), min(count, _SCORED_MAX) + 1))
                    if whole is not None and score(whole) >= _ENOUGH:
                        page = whole
                    elif page is None:
                        return None
                elif not _SHEET.search(name):
                    return None             # a specification that only mentions it
                elif page is None and named:
                    page = min(named, key=lambda p: len(tags.get(p, ())))
            if page is None:
                return None
            pages = [page]
            while len(pages) < _PAGES_MAX and pages[-1] < count:
                names = tags.get(pages[-1] + 1)
                if names and tag not in names or not cited and names is None \
                        and 0 < len(text(pages[-1] + 1).split()) < _DIVIDER // 4:
                    break                   # the next item's sheet
                pages.append(pages[-1] + 1)
        boxes = {}
        for spot in locate(db_path, full, path, tag, ", ".join(map(str, pages))):
            boxes[spot.page] = boxes.get(spot.page, ()) + tuple(spot.rects)
        spots = tuple(Spot(p, boxes.get(p, ()), bool(boxes.get(p))) for p in pages)
        image = render(full, spots[0])
    return Sheet(tag, name, path, spots, _picture(image))


def find(db_path: str, tag: str, cited=(), latest_only: bool = True) -> list:
    """[Sheet] of the tag (normalised, from tag_data.tag_of), its own first.
    cited: the document numbers its list rows give (tag_data.Card.cited)."""
    _kind, group = tag_data.describe(tag)
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        row = conn.execute("SELECT path FROM files WHERE name = 'BASE_PATH'").fetchone()
        base = row[0] if row else ""
        latest = ("AND f.id NOT IN (SELECT file_id FROM doc_revisions WHERE is_latest = 0)"
                  if latest_only else "")

        def of(tag, group, cited, limit):
            found = _cited_in(conn, tag, cited, latest)
            numbered = {f[0] for f in found}
            found += [f for f in _named_in(conn, tag, latest) if f[0] not in numbered]
            if group in ("valve", "motor"):     # the sheets of the instruments on it
                found = [f for f in found if not _INSTRUMENT.search(title_of(f[1]) or f[1])
                         or group == "valve" and _FIRST["valve"].search(title_of(f[1]) or f[1])]
            first = _FIRST.get(group)
            found.sort(key=lambda f: (not (_SHEET.search(f[1]) or _SPECIFICATION.search(f[1])),
                                      not (first and first.search(title_of(f[1]) or f[1])),
                                      not _SHEET.search(f[1])))
            out, seen = [], set()
            for f in found:
                if f[1].lower() in seen:
                    continue                # the same file in another folder
                seen.add(f[1].lower())
                try:
                    sheet = _sheet(conn, db_path, base, tag, f, f[0] in numbered)
                except Exception:
                    continue                # moved or damaged
                if sheet:
                    out.append(sheet)
                if len(out) == limit:
                    break
            return out

        sheets = of(tag, group, cited, _OWN_MAX)
        if group == "measurement":
            for machine in _machines(conn, tag, latest):
                sheets += of(machine, "motor", _cited_by_lists(conn, base, machine, latest_only),
                             _RELATED_MAX)
        return sheets
    finally:
        conn.close()
