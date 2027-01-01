"""The spare parts of a piece of equipment: what each is, who makes it, and its drawing.

The plant's spare part lists, mandatory (contract) and strategic, one pair for each of the four
lots, have one table: an item number, the part, its material or part number, its size, the maker,
the equipment's KKS code, and the documents that draw it. They are read with the equipment
register (core/tag_register.py), into tables of its own, so a card has them at once.

Three things are not plain in the lists. The KKS cell is written in short, in some hundred ways
("*0LAC10AP010 KP01", "=10/20HTD01 AT001/002", "**HFB10~50 AF001"): codes() writes them out. Of
the big pumps only some rows have a code, and hundreds under the same heading do not:
_give_codes() gives those the heading's. And the picture of a part is not in the table but on a
page behind it, beside the item number: _outlines() finds it. The document a row cites is as often
a manual of hundreds of pages as a drawing of one: _Document.find() opens it where the part is.
What has no code and stands under
no machine's heading (the turbine's inside, half the coal conveyors) belongs to no card.
Qt-free.
"""
import json
import math
import os
import re
import sqlite3
from collections import Counter
from typing import NamedTuple

from core import fts_search, tag_data
from core.build_files import fs_path
from core.doc_category import title_of

_LIST = re.compile(r"SPARE\s*PARTS?\b.*\bLIST|LIST\s+OF\b.*\bSPARE\s*PARTS?", re.I)
_COLUMNS = {"part": r"NAME\s+OF\s+PART", "spec": r"DESCR.*(MATERIAL|PART\s+NUMBER)", "size": r"DESCR.*SIZE",
            "purpose": r"^PURPOSE", "maker": r"^MANUFACTURER", "supplier": r"^SUPPLIER", "code": r"^KKS",
            "drawing": r"^EMPLOYER", "unit": r"^UNIT\s*\(", "quantity": r"^Q.?TY", "installed": r"^INSTALLED"}
_COLUMNS = {name: re.compile(rx, re.I) for name, rx in _COLUMNS.items()}
_EMPTY = re.compile(r"[\s\-–—―/.]*|N\s*/?\s*A|NONE|NIL|(PLEASE\s+)?(REFER\s+TO|SEE)\s+(THE\s+)?ATTACH.*", re.I)
_ABOVE = re.compile(r"[\"”〃]|ditto|same\s+as\s+above|[-―]\s*(do|ditto)\s*[-―]", re.I)
_LOOSE_END = re.compile(r"(\s*/\s*(N\s*/?\s*A|[\-–—―])|\s+[\-–—―])\s*$", re.I)
_DRAWING_NO = re.compile(r"(VP1-\w-\w+-\w-\w+-)(\d{5})(?:\s*[~～]\s*(\d{5})\b)?", re.I)
_MACHINE = re.compile(r"A[C-Z]")                # the equipment letters of a pump, a fan, a heater; not a valve's

# ── the code cell ──────────────────────────────────────────────
_CODE = re.compile(r"""
      (?P<any>[A-Z]{2,3}\d?\*)                                          # "00GCF** AA651": no one system
    | (?P<units>\*\s?[*0]|\*?[012]0(?:\s*/\s*[012]0)*|(?<!\d)0)?\s?
      (?<![A-Z])(?P<system>[A-Z]{3})\s?
      (?P<numbers>\d\d(?!\d)(?:(?:\s*[/&,~]\s*|\s+(?=\d\d\s+[A-Z]{2}\d{3}))\d\d(?!\d|\s?[A-Z]{3}\s?\d\d))*(?:\(~\d\d\))?)
    | (?<![A-Z])(?P<letters>[A-Z]{2})\s?\(?
      (?P<items>\d{3}(?:(?!\d)|(?=\d\d…))
        (?:(?:\s?-?\s?[A-Z]{1,2}\d\d(?!\d))?\s*\(?[/,;~\-]\s*\d(?:\s?\d){0,2}(?!\d|\s?[A-Z]{3}\s?\d\d))*)
    """, re.X)
_BOTH_UNITS = ("10", "20")
_MOST_TAGS = 400


def _span(first: int, last: int, step: int = 1) -> list:
    return list(range(first, last + 1, step)) if 0 <= last - first <= 200 * step else [first, last]


def _written_out(text: str, digits: int) -> list:
    """"001/003~005" as 001, 003, 004, 005; of systems "10~50" is 10, 20, 30, 40, 50."""
    out, text = [], re.sub(r"[A-Z]{1,2}\d\d(?!\d)", "", text)         # a component between: "001-M01/002"
    number_rx = r"\d\d" if digits == 2 else r"\d(?:\s?\d){0,2}"
    for mark, number in re.findall(rf"([~\-]?)[\s/&,;()]*({number_rx})", text):
        number = int(re.sub(r"\s", "", number))
        if mark and out and (digits == 3 or mark == "~"):
            step = 10 if digits == 2 and not (out[-1] % 10 or number % 10) else 1
            out += _span(out.pop(), number, step)
        else:
            out.append(number)
    return [f"{n:0{digits}}" for n in dict.fromkeys(out)]


def codes(cell: str, known=frozenset()) -> list:
    """The equipment a KKS cell names, each written out: "10LAC10AP010", and a system's own code,
    "10MAA10", where no equipment follows it. No unit, "**" and "*0" mean both units, or the
    common "00" when that is the one `known` has."""
    text = re.sub(r"[～∼]", "~", cell.upper()).replace("=", " ")
    found, units, systems, alone = [], _BOTH_UNITS, [], False
    past, end = None, 0                     # the code before a "~", which ends at another code

    def add(system: str, item: str) -> None:
        every = [unit + system + item for unit in units]
        if units == _BOTH_UNITS and "00" + system + item in known and not any(t in known for t in every):
            every = ["00" + system + item]
        found.extend(every)

    for m in _CODE.finditer(text):
        if m["any"]:
            systems, alone = [], False
            continue
        if m["system"]:
            if alone:
                for system in systems:
                    add(system, "")
            if m["units"]:
                given = re.findall(r"[012]0", m["units"])
                units = _BOTH_UNITS if "*" in m["units"] and len(m["units"].strip()) < 3 else tuple(dict.fromkeys(given)) or ("00",)
            systems = [m["system"] + n for n in _written_out(m["numbers"], 2)]
            alone = not re.match(r"[\s\-]*[A-Z]{1,2}\d", text[m.end():])     # or its equipment is written wrong
            if not re.fullmatch(r"\s*~\s*", text[end:m.start()]):
                past = None
        elif systems:
            items = _written_out(m["items"], 3)
            if past and past[1:] == (m["letters"], items[0]) and past[0][0][:3] == systems[0][:3]:
                systems = [systems[0][:3] + n for n in _written_out(f"{past[0][0][3:]}~{systems[0][3:]}", 2)]
            elif past and past[:2] == (systems, m["letters"]):
                items = [f"{n:03}" for n in _span(int(past[2]), int(items[0]))] + items[1:]
            for system in systems:
                for item in items:
                    add(system, m["letters"] + item)
            past, alone = (systems, m["letters"], items[-1]), False
        end = m.end()
    if alone:
        for system in systems:
            add(system, "")
    return list(dict.fromkeys(found))[:_MOST_TAGS]


# ── reading a list ─────────────────────────────────────────────
class _Row:
    """A row of a list: what its cells say, and where it stands."""

    def __init__(self, page: int, cells: dict, item: str, box: tuple):
        self.page, self.cells, self.item, self.box = page, cells, item, box
        self.heading, self.tags = "", []
        self.outline = None                         # (page, box) of its picture

    def __getattr__(self, name):                    # the columns by their names
        return self.cells.get(name, "")

    def is_part(self) -> bool:
        said = {text for text in self.cells.values() if text}      # one: a heading merged across the table
        return bool(self.part and len(said) > 1 and (self.maker or self.quantity or self.unit or self.drawing))


def _once(cells: dict) -> None:
    """Say nothing twice: many rows have the part's name in its description too, and hundreds
    the purpose in its name, "GASKET~8.69X10.09X.03 forT-BFP A Minimum Flow Control Valve"."""
    part, purpose, spec = (cells.get(name, "") for name in ("part", "purpose", "spec"))
    if purpose:
        part = re.sub(rf"\s*\bfor\s*{re.escape(purpose)}$", "", part, flags=re.I) or part
    if len(part) > 3:
        spec = re.sub(re.escape(part), " ", spec, flags=re.I).strip(" ,;:-/")
    cells["part"], cells["spec"] = part.rstrip(" ,;"), " ".join(spec.split())


def _clean(text: str) -> str:
    text = _LOOSE_END.sub("", " ".join(text.replace("\u0133", "\u03c6").split()))    # a diameter: their font's own sign
    return "" if _EMPTY.fullmatch(text) else text


def _fraction(box, page) -> tuple:
    w, h = page.rect.width, page.rect.height
    return box[0] / w, box[1] / h, box[2] / w, box[3] / h


def _rows(page, number: int) -> list:
    """The rows of the table on a page, or [] where there is none: one with a KKS column beside
    the name of a part. A cell merged over several rows is each one's."""
    grid = tag_data._Grid(page, [w for _y, line in tag_data._lines(page) for w in line])
    for word in grid.words:
        if "KKS" not in word[4].upper():
            continue
        over = grid.cell((word[0] + word[2]) / 2, (word[1] + word[3]) / 2)
        header = grid.row(over, (over[1] + over[3]) / 2) if over else []
        names = [" ".join(grid.text(cell).split()) for cell in header]
        columns = {name: next((i for i, text in enumerate(names) if rx.search(text)), None)
                   for name, rx in _COLUMNS.items()}
        if None in (columns["part"], columns["code"], columns["maker"]):
            continue
        middle = [(cell[0] + cell[2]) / 2 for cell in header]
        out, y = [], max(cell[3] for cell in header) + 1.5
        while (own := grid.cell(middle[columns["part"]], y)) is not None:
            across = grid.row(own, (own[1] + own[3]) / 2)
            texts = [next((grid.text(c, "\n") for c in across if c[0] <= x <= c[2]), "") for x in middle]
            box = across[0][0], own[1], across[-1][2], own[3]
            cells = {name: texts[i] if name == "code" else _clean(texts[i])
                     for name, i in columns.items() if i is not None}
            _once(cells)
            out.append(_Row(number, cells, texts[0].strip(), _fraction(box, page)))
            y = own[3] + 1.5
        return out
    return []


def _give_codes(rows: list, known) -> list:
    """The parts among the rows, each with the equipment it is for. Those under a heading that
    has a code, or where most of the rows that have one name the same machine, are for that
    machine too; those under a heading without, for the machine of a row that cites the same
    drawing and speaks of what the heading says ("Hydraulic coupling")."""
    groups, above = [[None, []]], {}
    for row in rows:
        if not row.is_part():
            if row.part or _clean(row.item):
                groups.append([row, []])
            continue
        for name in ("purpose", "maker", "spec"):
            if _ABOVE.fullmatch(row.cells.get(name, "")):
                row.cells[name] = above.get(name, "")
            above[name] = row.cells.get(name, "")
        row.tags = codes(row.code, known)
        row.heading = (groups[-1][0].part or _clean(groups[-1][0].item)) if groups[-1][0] else ""
        groups[-1][1].append(row)
    parts = [row for _heading, group in groups for row in group]
    coded = [row for row in parts if row.tags]

    def machine(of: list) -> list:
        """The machines more than half of these rows name."""
        count = Counter(tag for row in of for tag in row.tags if _MACHINE.fullmatch(tag[7:9]))
        return [tag for tag, n in count.items() if n > len(of) / 2]

    for heading, group in groups:
        theirs = codes(heading.code, known) if heading else []
        if theirs:
            group = [row for row in group if not row.tags]
        elif heading:
            theirs = machine([row for row in group if row.tags])
        if not theirs and group and heading:
            name = group[0].heading.upper()
            theirs = machine([row for row in coded if len(name) > 9 and name in f"{row.part} {row.purpose}".upper()
                              and any(row.drawing and row.drawing == other.drawing for other in group)])
            group = [row for row in group if not row.tags]
        for row in group:
            row.tags = list(dict.fromkeys([*row.tags, *theirs]))
    return parts


def _squashed(text: str) -> str:
    return re.sub(r"\s+", "", text).upper()


def _outlines(doc, parts: list, texts: dict) -> None:
    """Find each part's picture: the page behind the table that has its item number, `texts`
    being what those pages say. Of several the one that names the part too."""
    at = {}                                     # page -> its words, read once
    for row in parts:
        lines = [row.item, *row.item.split("\n")]       # one list writes two numbers in a cell
        for item in dict.fromkeys(map(_squashed, lines)):
            if len(item) < 4 or not re.search(r"\d", item):
                continue
            rx = re.compile(re.escape(item) + r"(?![\d])")
            pages = [no for no, text in texts.items() if item in text and rx.search(text)]
            if not pages:
                continue
            named = [no for no in pages if _squashed(row.part) in texts[no]]
            no = (named or pages)[0]
            row.outline = no, _place(doc[no - 1], rx, at, no)
            break


def _place(page, rx, at: dict, number: int) -> tuple:
    """Where an item number stands on a page: its row of the table there, or just itself."""
    import fitz
    if number not in at:
        words = [(*(fitz.Rect(w[:4]) * page.rotation_matrix), w[4]) for w in page.get_text("words")]
        # An A4 leaf is a form of one part per row; a large sheet is a drawing, and its lines are many.
        leaf = max(page.rect.width, page.rect.height) < 1000
        at[number] = words, tag_data._Grid(page, words) if leaf else None
    words, grid = at[number]
    text, starts = "", []
    for w in words:
        starts.append(len(text))
        text += _squashed(w[4])
    found = rx.search(text)
    hit = [w for w, s in zip(words, starts) if found and s < found.end() and s + len(_squashed(w[4])) > found.start()]
    if not hit:
        return ()
    box = min(w[0] for w in hit), min(w[1] for w in hit), max(w[2] for w in hit), max(w[3] for w in hit)
    own = grid.cell((hit[0][0] + hit[0][2]) / 2, (hit[0][1] + hit[0][3]) / 2) if grid else None
    if own:
        across = grid.row(own, (own[1] + own[3]) / 2)
        if len(across) > 2 and own[3] - own[1] < page.rect.height / 3:
            box = across[0][0], own[1], across[-1][2], own[3]
    return _fraction(box, page)


def read_list(path: str, known) -> list:
    """The parts of one list that have equipment to belong to."""
    import fitz
    with fitz.open(fs_path(path)) as doc:
        rows, behind = [], {}
        for no, page in enumerate(doc, 1):
            text = page.get_text()
            table = _rows(page, no) if "KKS" in text.upper() and "PART" in text.upper() else []
            rows += table
            if not table and len(text) > 20:
                behind[no] = _squashed(text)
        parts = [row for row in _give_codes(rows, known) if row.tags]
        _outlines(doc, parts, behind)
    return parts


# ── the drawings they cite ─────────────────────────────────────
_TOKEN = re.compile(r"[^\W_]+(?:[.,/\-][^\W_]+)*")                       # "940.01", "RXM4AB2F7", "1/2"
_SPLIT = re.compile(r"[.,/\-]")
_EVERYWHERE = frozenset("AND FOR THE WITH OF TO PARTS PART NO METAL SET MATERIAL ASTM ISO DIN TYPE EACH".split())
_SURE = 1.2                         # of a page's score: what one word of a page's own comes to


def _cited(row: _Row) -> list:
    """The numbers of a part's documents. Lot 3 writes them with the supplier's."""
    cells = row.drawing if _DRAWING_NO.search(row.drawing) else f"{row.drawing} {row.supplier}"
    return [f"{start.upper()}{n:05}" for start, first, last in _DRAWING_NO.findall(re.sub(r"\s*-\s*", "-", cells))
            for n in _span(int(first), int(last or first))]


class _Document:
    """A document the lists cite: its words page by page, to find a part in it."""

    def __init__(self, conn, fid: int):
        self._said, self._index, self._tags = {}, {}, {}
        for page, text in conn.execute("SELECT page_start, content FROM chunks WHERE file_id = ?", (fid,)):
            self._said.setdefault(page or 1, []).append(text)
            for token in set(_TOKEN.findall(text.upper())):
                for word in {token, *_SPLIT.split(token)}:
                    self._index.setdefault(word, set()).add(page or 1)
        for tag, page in conn.execute("SELECT tag_norm, page FROM kks_tags WHERE file_id = ?", (fid,)):
            self._tags.setdefault(tag, set()).add(page or 1)
        self._many = max(self._said, default=1)

    def _words(self, text: str) -> set:
        """The words of a text as the document has them: "940.01" whole, or else its pieces."""
        return {word for token in _TOKEN.findall(text.upper())
                for word in ([token] if token in self._index else _SPLIT.split(token))
                if len(word) > 1 and word not in _EVERYWHERE}

    def find(self, row: _Row) -> tuple:
        """(the page that tells of a part, what to frame on it), or (1, ""): the one with the
        most of its words and of its equipment's tags, a word counting the more the fewer pages
        have it."""
        own = " ".join(re.findall(r"\(([^()]{6,})\)", row.drawing)), _DRAWING_NO.sub(" ", row.supplier)
        evidence = [("", set().union(*(self._tags.get(tag, ()) for tag in row.tags)), 1.5)]
        evidence += [(word, self._index.get(word, ()), weight * (1.3 if re.search(r"\d", word) else 1))
                     for text, weight in ((row.part, 1), (row.spec, 1), (row.purpose, 0.7), (row.size, 0.4),
                                          (own[0], 1.5), (own[1], 1.5)) for word in self._words(text)]
        score, words = Counter(), []
        for word, pages, weight in evidence:
            if 0 < len(pages) <= max(3, self._many / 2):
                weight *= math.log((self._many + 1) / len(pages))
                words.append((weight, word, pages))
                for page in pages:
                    score[page] += weight
        page = min(score, key=lambda n: (-round(score[n], 3), n), default=1)
        if score[page] < _SURE * math.log(self._many + 1):
            return 1, ""
        said = f" {' '.join(fts_search.words(' '.join(self._said.get(page, ())))).upper()} "
        pieces = [piece for text in (row.spec, *own) for piece in re.split(r";|,\s|[()\[\]]|\bParts No\.", text)
                  if re.search(r"\d", piece)]
        for piece in (*pieces, row.part):
            sought = " ".join(fts_search.words(piece))
            if len(sought) > 3 and f" {sought.upper()} " in said:
                return page, sought
        tag = next((tag for tag in row.tags if page in self._tags.get(tag, ())), "")
        return page, tag or max(((weight, word) for weight, word, pages in words if page in pages))[1]


# ── the tables of the register ─────────────────────────────────
_FIELDS = ("doc", "path", "page", "box", "item", "heading", "part", "spec", "size", "purpose", "maker", "quantity",
           "installed", "supplier", "drawings", "outline", "outline_box")


def write(conn, register, known) -> int:
    """Read the lists of a database (conn) into the register's tables; how many parts."""
    base = conn.execute("SELECT path FROM files WHERE name = 'BASE_PATH'").fetchone()
    register.execute(f"CREATE TABLE spare(id INTEGER PRIMARY KEY, {', '.join(_FIELDS)})")
    register.execute("CREATE TABLE spare_tag(tag TEXT, spare INTEGER, PRIMARY KEY(tag, spare)) WITHOUT ROWID")
    found = {}                                  # its list and what it says -> the part
    for number, name, path in conn.execute(
            "SELECT f.doc_number, f.name, f.path FROM files f WHERE f.name != 'BASE_PATH' AND lower(f.path) LIKE '%.pdf' "
            f"{tag_data.latest_sql(True)} ORDER BY f.page_count DESC, f.path").fetchall():
        if not _LIST.search(title_of(name) or name):
            continue
        try:
            parts = read_list(os.path.join(base[0], path) if base else path, known)
        except Exception:                       # noqa: BLE001 -- moved or damaged: the other lists still tell
            continue
        for row in parts:                       # another copy of a list may be without its pictures
            found.setdefault((number or name, row.item, row.part, row.spec, row.size, row.purpose, tuple(row.tags)),
                             (name, path, row))

    files, cites = {}, {}                       # the documents by their numbers; who cites which
    for number, fid, name, path in conn.execute(
            "SELECT f.doc_number, f.id, f.name, f.path FROM files f WHERE f.doc_number IS NOT NULL "
            f"{tag_data.latest_sql(True)} ORDER BY lower(f.path) LIKE '%.pdf', f.page_count"):
        files[number.upper()] = fid, name, path                 # the last stays: a PDF, the fullest
    for i, (_name, _path, row) in enumerate(found.values()):
        for number in _cited(row):
            cites.setdefault(number, []).append((i, row))
    drawn = {}                                  # part -> [[number, file name, path, page, what to frame]]
    for number, cited in cites.items():         # a document at a time: they are long
        fid, name, path = files.get(number, (0, "", ""))
        document = _Document(conn, fid) if fid else None
        for i, row in cited:
            drawn.setdefault(i, []).append([number, name, path, *(document.find(row) if document else (1, ""))])

    for i, (name, path, row) in enumerate(found.values()):
        page, box = row.outline or (0, ())
        quantity = f"{row.quantity} {row.unit}".strip().lower() if row.quantity else ""
        register.execute(
            f"INSERT INTO spare VALUES ({', '.join('?' * (len(_FIELDS) + 1))})",
            (i, name, path, row.page, json.dumps(row.box), " ".join(row.item.split()), row.heading, row.part,
             row.spec, row.size, row.purpose, row.maker, quantity, row.installed,
             row.supplier, json.dumps(drawn.get(i, [])), page, json.dumps(box)))
        register.executemany("INSERT INTO spare_tag VALUES (?, ?)", [(tag, i) for tag in dict.fromkeys(row.tags)])
    return len(found)


class Place(NamedTuple):
    """A page to open, and what is framed on it."""
    doc: str
    path: str
    page: int
    spots: tuple            # hit_preview.Spot
    seek: str               # what the frame is round or is looked for; "" when only the document is known


class Spare(NamedTuple):
    part: str
    spec: str               # its material or part number
    size: str
    purpose: str
    maker: str
    quantity: str           # "4 sets", for both units
    installed: str
    supplier: str           # the supplier's number of the drawing
    drawings: tuple         # ((number, Place or None for one the library has not), ...)
    outline: Place | None   # its picture behind the list
    heading: str            # what the list puts it under
    row: Place              # where the list has it
    system: str             # the system it is given for as a whole, "" for the equipment itself

    def words(self) -> str:
        """All that is said of it, to look for a word in."""
        return " ".join((self.part, self.spec, self.size, self.purpose, self.maker, self.supplier, self.row.seek,
                         *(number for number, _place in self.drawings))).lower()


def _spots(page: int, box: str) -> tuple:
    from core.hit_preview import Spot
    box = json.loads(box)
    return (Spot(page, (tuple(box),), True),) if box else ()


def find(register: str, tag: str) -> list:
    """The spare parts of a tag, in the order of the lists, the mandatory ones first: those
    given for it, then those given for its whole system. None where the register is not made
    yet, or by a version that did not read them."""
    conn = sqlite3.connect(f"file:{register}?mode=ro", uri=True)
    try:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'spare_tag'").fetchone():
            return None
        asked = [tag] if tag[7:8] in "CDE" else [tag, tag[:7]]      # a system's parts are no instrument's
        rows = conn.execute(f"SELECT t.tag, {', '.join('s.' + f for f in _FIELDS)} FROM spare_tag t "
                            f"JOIN spare s ON s.id = t.spare WHERE t.tag IN ({', '.join('?' * len(asked))})", asked).fetchall()
    finally:
        conn.close()
    found = []
    for of, *values in rows:
        s = dict(zip(_FIELDS, values))
        found.append(Spare(
            s["part"], s["spec"], s["size"], s["purpose"], s["maker"], s["quantity"], s["installed"], s["supplier"],
            tuple((number, Place(name, path, page, (), seek) if path else None)
                  for number, name, path, page, seek in json.loads(s["drawings"])),
            Place(s["doc"], s["path"], s["outline"], _spots(s["outline"], s["outline_box"]), s["item"]) if s["outline"] else None,
            s["heading"], Place(s["doc"], s["path"], s["page"], _spots(s["page"], s["box"]), s["item"] or s["part"]),
            "" if of == tag else of))
    found.sort(key=lambda f: (bool(f.system), "STRATEGIC" in f.row.doc.upper(), f.row.doc, f.row.page, f.row.spots[0].rects[0][1]))
    return found
