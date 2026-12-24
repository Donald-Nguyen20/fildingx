"""
core/tag_supply.py — what feeds a motor or a valve: its board and breaker, or
its instrument air and solenoid.

DB Search shows this in the Properties panel, among the values core/tag_data.py
reads from the lists. Most of it is in the rows tag_data has read already; the
rest is opened here. Qt-free; the database and the PDFs are only read.

- The board: the Motor List has a column for it, the Electrical Load List gives
  each board pages of its own with the board in the title block, and a cable
  schedule names both ends of the power cable. Only a power cable counts: the
  same schedules list the signal cables, the CTs and the motor's space heater.
- The breaker: a single line diagram stands each load in a column over its "CB
  NO." The diagrams are drawings read by OCR, so the two are matched by where
  tag_boxes, or the text layer, has them: straight below, one table apart. A
  load whose breaker OCR misread shows none, rather than its neighbour's.
- A pneumatic valve: the pressure and quantity from the instrument air
  consumption list, what it does when the air fails, and the panel its
  solenoid is wired to.

Two lists that name different boards are both shown, each with its page.
"""
import os
import re
import sqlite3

from core import kks
from core.doc_category import title_of
from core.hit_preview import FITZ_LOCK

_MOTOR_LIST = re.compile(r"MOTOR\s+LIST", re.I)
_LOAD_LIST = re.compile(r"LOAD\s+LIST", re.I)
_CABLE_LIST = re.compile(r"CABLE\s+(LIST|SCHEDULE)", re.I)
# "Cable Schedule for Unit1 (Power cable)" is not one: its rows say which they are.
_ALL_POWER = re.compile(r"^(ELECTRICAL\s+)?POWER\s+CABLE", re.I)
_AIR_LIST = re.compile(r"CONSUMPTION\s+LIST.*INSTRUMENT\s+AIR", re.I)
_DIAGRAM = "(f.name LIKE '%SLD%' OR f.name LIKE '%Single Line%')"

_TITLE_BLOCK = (0.30, 0.17)     # of the page, across and down: where a load list page has its board
_CODE = re.compile(r"=?\s*((?:00|10|20)[A-Z]{3}\d{2}(?:\s?[A-Z]{2}\d{3})?)(?:\s?-?[A-Z]\d{2})?(?![A-Z0-9])")
_ELECTRICAL = re.compile(r"^\d\dB|^\d\d[A-Z]{3}\d\dG[HF]")     # a board, or a panel (GH, GF)

# The two ends of a cable. "FROM NO", "FROM T.B." and "FROM ... AREA" are not its name.
_FROM = re.compile(r"^(ROUTING\s+)?(FROM|FRM)\b", re.I)
_TO = re.compile(r"^(ROUTING\s+)?(TO|DESTINATION)\b", re.I)
_NOT_NAME = re.compile(
    r"\bT\.?\s?B\.?(\s|$)|\bNO\.?$|\bAREA\b|BUILDING|DRAWING|\bDWG|SCHEMATIC|COMP\w*T|TRAY|CONDUIT|LENG",
    re.I)
_WHERE = re.compile(r"^(FROM|FRM)\b.*COMP\w*T", re.I)
_NOT_FEED = re.compile(r"SPACE\s*HEAT|HE\s+T/BOX|\bCT\b|\bRTD\b|SIGNAL", re.I)
_SOLENOID = re.compile(r"\bSV\b|\bSOV\b|SOLENOID", re.I)
_DRAWER = re.compile(r"^(\d\d[A-Z]{3}\d\d)\.\s?(GA\d{3})")      # "10BFD06.GA112"

_PNEUMATIC = re.compile(r"^.{7}AA[456]")       # as this plant numbers its valves; AA2xx has a motor
_BREAKER = re.compile(r"^\d\dB[A-Z]{2}\d\dG[A-Z]\d{3}$")
_BELOW = (0.035, 0.05)          # of the page height, from a load down to its CB NO.
_BESIDE = 0.008                 # of the page width, their centres at most apart


class _Board:
    def __init__(self, name: str, code: str, row, source: str, motor: str = "", where: str = ""):
        self.name, self.code, self.row = name, code, row
        self.source = source            # the kind of document that says so
        self.motor = motor              # "M02 ..." when it feeds the machine's second motor
        self.where = where

    def same(self, other) -> bool:
        """One board under two writings: "MCC-STG-1B =10BFD01" and its section
        "10BFD06"; the first letters of the code are one board's own, but a
        main and an auxiliary board can share them, by different names."""
        if self.code and self.code[:7] == other.code[:7]:
            return True
        if self.name and other.name:
            return _plain(self.name) == _plain(other.name)
        return bool(self.code) and self.code[:5] == other.code[:5]

    def __str__(self):
        return f"{self.name} ({self.code})" if self.name and self.code else self.name or self.code


def _plain(name: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", name.upper())


def _split(text: str) -> tuple:
    """(name, code) of a cell such as "MCC-CHLOR-0 (=00BHW01)" """
    codes = [kks.norm(m.group(1)) for m in _CODE.finditer(text)]
    name = re.sub(r"[\s=()+]+$|^[\s=()+]+", "", re.sub(r"\(\s*\)", "", _CODE.sub("", text)))
    if re.fullmatch(r"\W*[A-Z]{2}\d{3}", name):         # "+00BHZ01.WC012": a place in the panel
        name = ""
    return re.sub(r"\s+", " ", name), codes[0] if codes else ""


# ── the board ────────────────────────────────────────────────────────────────

def _title_board(page) -> tuple:
    """(name, code) in the title block of a load list page: "MCC-STG-1B" over
    "=10BFD01", at its top left."""
    w, h = page.rect.width * _TITLE_BLOCK[0], page.rect.height * _TITLE_BLOCK[1]
    words = sorted((x for x in page.get_text("words") if x[0] < w and x[1] < h),
                   key=lambda x: (round(x[1] / 4), x[0]))
    name, code = _split(" ".join(x[4] for x in words))
    return (name, code) if code and len(name) <= 30 else ("", "")


def _ends(cells) -> tuple:
    """(from, to) of a cable list row, each the text of the columns that name
    that end. A plain "Tag No" or "DESCRIPTION" belongs to the end before it."""
    ends, side = {"from": [], "to": []}, None
    for heading, value in cells:
        heading, value = heading.strip(), value.strip()
        if _FROM.match(heading):
            side = "from"
        elif _TO.match(heading):
            side = "to"
        elif heading.startswith("EQUIPCD"):             # the boiler's list: its two name columns
            if "Name" in heading:
                ends["to" if heading.startswith("EQUIPCD_1") else "from"].append(value)
            continue
        elif re.match(r"EQUIPMENT$", heading, re.I):    # with a DESTINATION further on
            side = "from"
        elif side and re.match(r"TAG\s*NO|DESCRIPTION", heading, re.I):
            heading = ""
        else:
            continue
        if value and value.upper() not in ("NA", "N/A", "-") and not _NOT_NAME.search(heading):
            ends[side].append(value)
    return " ".join(ends["from"]), " ".join(ends["to"])


def _is_power(cells):
    """True for a power cable, False for another, None when the row does not say."""
    for heading, value in cells:
        if re.match(r"(ROUTING\s+)?FOR\b|FUNCTION", heading.strip(), re.I):
            return "POWER" in value.upper()
    for heading, value in cells:
        if re.match(r"TYPE\b|CIRCUIT", heading.strip(), re.I):
            value = value.strip().upper()
            if re.fullmatch(r"[LMH]P?", value) or re.search(r"POWER|VOLTAGE", value):
                return True
            if re.fullmatch(r"[A-Z]{1,2}|CONTROL|INSTRUMENT.*", value):
                return False
    return None


def _cable_board(row, tag: str):
    """The board a power cable row feeds the tag from, or None."""
    if any(_NOT_FEED.search(v) for _h, v in row.cells if len(v) < 80):
        return None
    source, target = _ends(row.cells)
    if source:
        if not _is_power(row.cells) or tag in kks.norm(source):
            return None                                 # not a feed, or the tag feeds this
        name, code = _split(source)
        where = next((v.strip() for h, v in row.cells if _WHERE.match(h.strip()) and v.strip()), "")
        return _Board(name, code, row, "cable list", where=where) if name or code else None
    # A page whose columns have no headings. Its cells still say what they are:
    # beside a voltage, only a power cable has an earth core, "1C-2.5(E)".
    values = [v.strip() for _h, v in row.cells]
    if not _ALL_POWER.search(title_of(row.doc) or row.doc) and not (
            any(re.fullmatch(r"\d{3}\s?VAC", v) for v in values)
            and any(re.search(r"\d\s?\(E\)", v) for v in values)):
        return None
    for i, value in enumerate(values):
        name, code = _split(value)
        if code and _ELECTRICAL.match(code) and not re.search(r"\d\d[A-Z]{3}\d{2}\s?\d{4}", value):
            return _Board(name or (values[i - 1] if i else ""), code, row, "cable list")
    for value in values:                                # "=00BKH061845": a cable out of 00BKH06
        m = re.fullmatch(r"=?(\d\dB[A-Z]{2}\d\d)\s?\d{4}", value)
        if m:
            return _Board("", m.group(1), row, "cable list")
    return None


def _board_of(conn, base: str, breaker: str, latest: str) -> tuple:
    """(name, code) of the board a breaker's code belongs to, from the title of
    the load list page of that board: 10BMD05GS101 -> EMCC-1B, 10BMD01. The
    diagrams give it too, but OCR misreads their thin title lettering."""
    import fitz
    for path, page in conn.execute(
            f"""SELECT DISTINCT f.path, k.page FROM kks_tags k JOIN files f ON f.id = k.file_id
                WHERE k.tag_norm GLOB ? AND k.page IS NOT NULL AND f.name LIKE '%Load List%'
                  AND lower(f.path) LIKE '%.pdf' {latest} LIMIT 8""", (breaker[:5] + "*",)).fetchall():
        with FITZ_LOCK:
            try:
                with fitz.open(os.path.join(base, path)) as doc:
                    name, code = _title_board(doc[page - 1])
            except Exception:
                continue
        if code[:5] == breaker[:5]:
            return name, code
    return "", breaker[:7]


def _boards(conn, base: str, tag: str, rows, other_motor, breakers, latest: str) -> list:
    """The boards the documents feed the tag from, the best source first."""
    import fitz
    found = []

    def add(board):
        for seen in found:
            if seen.same(board) and seen.motor[:3] == board.motor[:3]:
                seen.where = seen.where or board.where
                seen.name = seen.name or board.name
                return
        found.append(board)

    for row in rows:
        if _MOTOR_LIST.search(title_of(row.doc) or row.doc):
            cells = [v for h, v in row.cells if re.search(r"CONNECTED|FED\s+FROM", h, re.I)]
            name, code = _split(" ".join(cells))
            if name or code:
                add(_Board(name, code, row, "Motor List", other_motor(row)))
    titles = {}
    for row in rows:
        if _LOAD_LIST.search(title_of(row.doc) or row.doc):
            if (row.path, row.page) not in titles:
                with FITZ_LOCK:
                    with fitz.open(os.path.join(base, row.path)) as doc:
                        titles[row.path, row.page] = _title_board(doc[row.page - 1])
            name, code = titles[row.path, row.page]
            if code and code[:7] != tag[:7]:
                add(_Board(name, code, row, "Electrical Load List", other_motor(row)))
    for breaker, motor, row in breakers:
        board = _Board("", breaker[:7], row, "single line diagram", motor)
        if not any(b.same(board) for b in found):
            board.name, board.code = _board_of(conn, base, breaker, latest)
            add(board)
    for row in rows:
        if _CABLE_LIST.search(title_of(row.doc) or row.doc):
            board = _cable_board(row, tag)
            if board is not None:
                board.motor = other_motor(row)
                add(board)
    # A second motor on the machine's own board adds nothing to it.
    return [b for b in found if not b.motor or not any(o.same(b) for o in found if not o.motor)]


# ── the breaker ──────────────────────────────────────────────────────────────

def _page_tags(conn, fid: int, page_no: int, path: str) -> list:
    """[(tag, centre across, top)] of a diagram page, as fractions of it: from
    tag_boxes when OCR read it, else from its text layer."""
    try:
        boxes = conn.execute("SELECT tag_norm, (x0 + x1) / 2, y0 FROM tag_boxes "
                             "WHERE file_id = ? AND page = ?", (fid, page_no)).fetchall()
    except Exception:                                   # a database from before tag_boxes
        boxes = []
    if boxes:
        return boxes
    import fitz
    out = []
    with FITZ_LOCK:
        try:
            with fitz.open(path) as doc:
                page = doc[page_no - 1]
                mat, w, h = page.rotation_matrix, page.rect.width, page.rect.height
                for x0, y0, x1, y1, word, *_rest in page.get_text("words"):
                    m = kks.KKS_RE.search(word.upper())
                    if m and len(kks.norm(m.group(0))) >= 12:
                        r = fitz.Rect(x0, y0, x1, y1) * mat
                        out.append((kks.norm(m.group(0)), (r.x0 + r.x1) / 2 / w, r.y0 / h))
        except Exception:
            return []
    return out


def _diagram_pages(conn, tag: str, latest: str) -> list:
    """[(file id, name, path, page)] of the single line diagram pages that
    carry tag, in their text or as a place: OCR can misread a label in a
    page's text that it read right where it stands (the 10.5 kV diagram has
    "=1OHFE11ANO E11ANO01" for 10HFE11AN001)."""
    pages = "SELECT file_id, page FROM kks_tags WHERE tag_norm GLOB ? AND page IS NOT NULL"
    sql = f"""SELECT DISTINCT f.id, f.name, f.path, k.page FROM ({{pages}}) k JOIN files f ON f.id = k.file_id
              WHERE {_DIAGRAM} AND lower(f.path) LIKE '%.pdf' {latest}
              ORDER BY f.name, k.page LIMIT 6"""
    try:
        return conn.execute(sql.format(pages=pages + " UNION SELECT file_id, page FROM tag_boxes "
                                                     "WHERE tag_norm GLOB ?"),
                            (tag + "*", tag + "*")).fetchall()
    except sqlite3.OperationalError:            # a database from before tag_boxes
        return conn.execute(sql.format(pages=pages), (tag + "*",)).fetchall()


def _breakers(conn, base: str, tag: str, latest: str, make_row) -> list:
    """[(breaker, M02 or "", row)] off the single line diagrams."""
    out = []
    for fid, name, path, page in _diagram_pages(conn, tag, latest):
        tags = _page_tags(conn, fid, page, os.path.join(base, path))
        loads = sorted((t for t in tags if t[0].startswith(tag)), key=lambda t: (round(t[2], 2), t[1]))
        motors = _motors_named(conn, fid, page, tag)
        if len(motors) != len(loads):
            motors = [""] * len(loads)
        for (_load, x, y), motor in zip(loads, motors):
            under = [(abs(bx - x), b) for b, bx, by in tags
                     if _BREAKER.match(b) and abs(bx - x) <= _BESIDE and _BELOW[0] <= by - y <= _BELOW[1]]
            if under and not any(o[0] == min(under)[1] for o in out):
                out.append((min(under)[1], motor, make_row(name, path, page, tag, ())))
    if len(out) == 1 and out[0][1] == "M01":            # its only motor needs no name
        out = [(out[0][0], "", out[0][2])]
    return out


def _motors_named(conn, fid: int, page_no: int, tag: str) -> list:
    """["M01", "M02"] as a diagram page names them, left to right: a damper
    with two motors stands on it twice, and the boiler feed pump on the sheets
    of two boards, under one tag in the index; only the page's text keeps the
    "-M02". OCR reads the 0 as an O at times."""
    text = kks.fix_ocr_text(" ".join(t for t, in conn.execute(
        "SELECT content FROM chunks WHERE file_id = ? AND page_start = ? AND page_end = ? ORDER BY id",
        (fid, page_no, page_no))))
    spaced = r"\s?".join((tag[:7], tag[7:]))
    found = [f"M0{n}" for n in re.findall(spaced + r"\s?-?\s?M[0O](\d)", text)]
    return list(dict.fromkeys(found))


def _feeder(rows, tag: str, other_motor) -> list:
    """[(feeder, row)], one at most: where on the board the power cable starts,
    as a cable list gives it -- a drawer ("10BFD06.GA112") or a 10.5 kV
    cubicle, which has a code of its own ("10BBB14") or a number ("K13")."""
    for row in rows:
        if not _CABLE_LIST.search(title_of(row.doc) or row.doc) or other_motor(row) \
                or _cable_board(row, tag) is None:
            continue
        for heading, value in row.cells:
            drawer = _DRAWER.match(value.strip())
            if drawer:
                return [(f"{drawer.group(1)}.{drawer.group(2)}", row)]
            if heading.strip() == "FROML1" and re.fullmatch(r"K\d\d", value.strip()):
                return [(value.strip(), row)]
        code = _split(_ends(row.cells)[0])[1]
        if re.fullmatch(r"\d\dB[BC][A-Z](?!01)\d\d", code):
            return [(code, row)]
    return []


# ── a pneumatic valve ────────────────────────────────────────────────────────

def _air(rows) -> list:
    """[(value, row)]: "700 kPa, 0.026 Nm3/min" off the consumption list."""
    out = []
    for row in rows:
        if not _AIR_LIST.search(title_of(row.doc) or row.doc):
            continue
        pressure = quantity = ""
        for heading, value in row.cells:
            if not re.fullmatch(r"\d+(\.\d+)?", value.strip()):
                continue
            number = f"{float(value):g}"
            if not pressure and re.search(r"REQUIRED\s+PRESSURE", heading, re.I):
                pressure = f"min. {number} kPa"
            elif not quantity and re.search(r"CONSUMPTION\s+PER\s+VALVE", heading, re.I):
                quantity = f"{number} Nm³/min"
        if pressure or quantity:
            out.append((", ".join(p for p in (pressure, quantity) if p), row))
    return out


def _air_failure(conn, base: str, tag: str, latest: str, make_row) -> list:
    """[(what the actuator does when its air fails, row)] off the boiler's fail
    safe concept. Its KKS cell holds the tags of ten valves over one row of
    text, which read_rows would cut to the line beside the tag."""
    import fitz
    from core import tag_data
    out = []
    for name, path, page_no in conn.execute(
            f"""SELECT DISTINCT f.name, f.path, k.page FROM kks_tags k JOIN files f ON f.id = k.file_id
                WHERE k.tag_norm GLOB ? AND k.page IS NOT NULL AND f.name LIKE '%Fail Safe%'
                  AND lower(f.path) LIKE '%.pdf' {latest} LIMIT 3""", (tag + "*",)).fetchall():
        with FITZ_LOCK:
            try:
                with fitz.open(os.path.join(base, path)) as doc:
                    action = tag_data.cell_under(
                        doc[page_no - 1], tag, r"^(SUPPLY\s+AIR\s+FAILURE\s+)?ACTUATOR\s+ACTION")
            except Exception:
                continue
        if action and len(action) <= 60 and not any(a == action for a, _r in out):
            out.append((action, make_row(name, path, page_no, tag, ())))
    return out


def _wiring(rows, tag: str) -> list:
    """[(label, panel, row)] for a valve no board feeds: where its solenoid is
    wired to when a list says which cable is the solenoid's, else the panel
    its control cables run to."""
    solenoid, control = [], []
    for row in rows:
        if not _CABLE_LIST.search(title_of(row.doc) or row.doc) or _is_power(row.cells):
            continue
        source, target = _ends(row.cells)
        other = target if tag in kks.norm(source) or not source else source
        name, code = _split(other)
        if not (name or code) or code[:12] == tag or not source and not code:
            continue
        text = f"{name} ({code})" if name and code else name or code
        its = solenoid if any(_SOLENOID.search(v) for _h, v in row.cells) else control
        terminal = next((v for h, v in row.cells if h.strip() == "FROML1" and its is solenoid), "")
        text += f", {terminal}" if terminal else ""
        if not any(t == text for t, _r in its):
            its.append((text, row))
    if solenoid:
        return [("Solenoid from", t, r) for t, r in solenoid[:2]]
    return [("Control panel", t, r) for t, r in control[:2]]


# ── together ─────────────────────────────────────────────────────────────────

def keys(conn, base: str, tag: str, group: str, rows, latest: str) -> list:
    """[Key] of what feeds tag. rows: the list rows tag_data.gather read for
    it; latest: its SQL condition on the revision."""
    from core import tag_data
    Key = tag_data.Key
    breakers = _breakers(conn, base, tag, latest, tag_data.Row)
    boards = _boards(conn, base, tag, rows, tag_data.other_motor, breakers, latest)
    out = []
    for b in boards:
        notes = [b.motor, f"at {b.where}" if b.where else ""]
        if sum(x.motor[:3] == b.motor[:3] for x in boards) > 1:     # two boards for one motor
            notes.append(f"in the {b.source}")
        out.append(Key("Fed from", str(b), " · ".join(n for n in notes if n), b.row))
    for code, motor, row in breakers:
        out.append(Key("Breaker", code, motor, row))
    if not breakers:
        out += [Key("Feeder", feeder, "", row) for feeder, row in _feeder(rows, tag, tag_data.other_motor)]
    if group != "valve":
        return out
    for row in rows:                                    # a motor's own are among its ratings
        if _LOAD_LIST.search(title_of(row.doc) or row.doc):
            cells = {h.strip().upper(): v.strip() for h, v in row.cells}
            # A long description runs into the voltage's column.
            volts = next((m for _h, v in row.cells
                          if (m := re.search(r"(?<![\w-])(\d)-\d-(\d{3,5})$", v.strip()))), None)
            power = cells.get("RATED", "")
            text = ", ".join(t for t in (
                f"{volts.group(2)} V, {volts.group(1)}-phase" if volts else "",
                f"{float(power):g} {cells.get('UNIT') or 'kW'}" if re.fullmatch(r"\d+(\.\d+)?", power) else "",
            ) if t)
            if text:
                out.append(Key("Supply", text, "", row))
                break
    if not boards:
        out += [Key("Air supply", value, "", row) for value, row in _air(rows)[:1]]
        out += [Key("On air failure", value, "", row)
                for value, row in _air_failure(conn, base, tag, latest, tag_data.Row)]
        if _PNEUMATIC.match(tag) or out:
            out += [Key(label, panel, "", row) for label, panel, row in _wiring(rows, tag)]
    return out
