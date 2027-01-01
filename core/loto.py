"""
core/loto.py — the drawings of an isolation list (LOTO), its steps marked on them.

    made = make("certificate.pdf", db_path, out_folder)     # Made(path, steps, drawings, missing, untagged)

The steps are the rows of the certificate's table: number, KKS tag, what it is, its position
before and under LOTO. A second run of numbers is the de-isolation, which is listed in its own
order with the numbers of the marks. An Excel list with the same columns reads the same way; a
scanned PDF has no text and gives nothing.

Which drawing (_choose). One that has the tag with its place (tag_boxes): a P&ID, a single line
diagram for a breaker, and only without one of those another electrical drawing, an isometric, a
layout. Of several P&IDs the one of the tag's own system, which carries most of its tags: a damper
is on the instrument air diagram too, as what the air goes to. Then as few sheets as do.
A Unit 2 tag that no such drawing has is looked for as its Unit 1 twin, and the page says so; never
a breaker, whose number feeds something else there (20BFH03GS107 is a spare, 10BFH03GS107 a coal gate).

Where on it. A label OCR ran together with its neighbour has no place, though the page's text
names it: that part of the sheet is read again (_read_again), and if that fails the label of the
same number beside it is framed by a broken line and called approximate. Nothing else is guessed.

The sheets say that they only help to find things: whether the isolation is complete is not
looked at. What is written in the PDF is Vietnamese, as it is carried by the operators.
Qt-free; the documents and the database are only read.
"""
import os
import re
import sqlite3
from typing import NamedTuple

from core import kks, tag_data
from core.build_files import fs_path
from core.doc_category import classify_name, title_of
from core.hit_preview import FITZ_LOCK, absolute_path

_TAG = re.compile(r"[012]0[A-Z]{3}\d{2}[A-Z]{2}\d{3}")
_SINGLE_LINE = re.compile(r"SINGLE\s+LINE|\bSLD\b", re.I)
_RED, _BLUE, _GREEN, _ORANGE = (.82, .1, .1), (.1, .3, .8), (0, .5, .2), (.8, .42, 0)
_ROUND = 15             # radius of a mark on an A1 sheet, in points
_PLACES = 3             # of one tag on one page that are marked
_NOTICE = ("Bộ này chỉ giúp tra vị trí. Nó không xác nhận danh sách cô lập đã đủ hay đúng. "
           "Luôn đối chiếu chứng chỉ LOTO và hiện trường.")


class Step(NamedTuple):
    no: int
    tag: str                # "" for a step that names none
    what: str
    before: str
    after: str


class Spot(NamedTuple):
    """Where a step is marked."""
    sheet: tuple            # (file id, page)
    rects: tuple            # fractions of the page as shown
    tag: str                # as the drawing has it: of a Unit 2 tag it may be the Unit 1 twin
    exact: bool


class Made(NamedTuple):
    path: str
    steps: int
    drawings: int
    missing: list           # the numbers of the steps whose tag is on no drawing
    untagged: list          # those that name no tag


# ── the list ─────────────────────────────────────────────────────────────────
def _tables(path: str) -> tuple:
    """([rows of a table], the text of the first page)."""
    if path.lower().endswith((".xlsx", ".xlsm")):
        import openpyxl
        book = openpyxl.load_workbook(path, read_only=True, data_only=True)
        try:
            tables = [[["" if v is None else str(v) for v in row] for row in sheet.iter_rows(values_only=True)]
                      for sheet in book.worksheets]
        finally:
            book.close()
        return tables, "\n".join(" ".join(filter(None, row)) for row in (tables or [[]])[0][:15])
    import fitz
    with fitz.open(fs_path(path)) as pdf:
        return [table.extract() for page in pdf for table in page.find_tables().tables], \
            pdf[0].get_text() if len(pdf) else ""


def read_steps(path: str) -> tuple:
    """([Step] of the isolation, [Step] of the de-isolation, the words for the title)."""
    tables, text = _tables(path)
    runs, last = [], 0
    for table in tables:
        column = None
        for row in table:
            cells = [" ".join((v or "").split()) for v in row]
            at = next((i for i, v in enumerate(cells) if _TAG.match(kks.norm(v))), None)
            before_it = next((v for v in cells[:at if at is not None else column] if v), "")
            number = re.match(r"(\d{1,3})(?:\.0?)?$", before_it)
            if at is not None and before_it and not number:
                continue            # "LOTO DESCRIPTION | 10HFC10AJ001 Unit 1 Pulverizer A Inspection"
            column = at if at is not None else column
            if column is None or column + 1 >= len(cells):
                continue
            if at is None and not (number and int(number[1]) == last + 1 and cells[column + 1]):
                continue            # a step without a tag only where the next number stands
            no = int(number[1]) if number else last + 1
            if not runs or no < last:
                runs.append([])
            last = no
            what, before, after = (cells[column + 1:] + [""] * 3)[:3]
            tags = _TAG.findall(kks.norm(cells[column])) if at is not None else [""]
            runs[-1] += [Step(no, tag, what or cells[column], before, after) for tag in tags]
    if not runs:
        raise ValueError("No step with a KKS tag was found in this file. A scanned PDF cannot be read; "
                         "use the PDF the system prints, or an Excel list.")
    name = re.search(r"Số LOTO\s+(\S+)", text)
    about = re.search(r"Mô tả LOTO\s*\n\s*(.+)", text)
    return runs[0], runs[1] if len(runs) > 1 else [], \
        " · ".join(filter(None, (f"LOTO {name[1]}" if name else "", about[1].strip() if about else "")))


# ── which drawing ────────────────────────────────────────────────────────────
def _rank(name: str, path: str, breaker: bool):
    """How good a document is to show an item on, 0 the best, or None for one that is no drawing."""
    kind, title = classify_name(name, path), title_of(name) or name
    if kind == "pid":
        return 1 if breaker else 0
    if kind == "electrical":
        return (0 if breaker else 1) if _SINGLE_LINE.search(title) else 3 if "LIST" not in title.upper() else None
    if kind == "piping" and re.search(r"ISOMETRIC|ARRANGEMENT", title, re.I):
        return 2
    return 4 if kind == "layout" else None


def _twin(tag: str) -> str:
    return "10" + tag[2:] if tag.startswith("20") and tag[7:9] != "GS" else ""


def _choose(conn, tags: list) -> tuple:
    """({tag: Spot without its places read}, {file id: (name, path)}): see the module docstring."""
    wanted = sorted(set(tags) | {_twin(t) for t in tags if _twin(t)})
    marks = ",".join("?" * len(wanted))
    places, files, ranks, systems = {}, {}, {}, {}
    latest = tag_data.latest_sql(True)
    for tag, fid, page, *rect in conn.execute(
            f"""SELECT b.tag_norm, b.file_id, b.page, b.x0, b.y0, b.x1, b.y1 FROM tag_boxes b
                JOIN files f ON f.id = b.file_id WHERE b.tag_norm IN ({marks}) {latest}""", wanted):
        places.setdefault((tag, (fid, page)), []).append(tuple(rect))
    for tag, fid, page in conn.execute(
            f"""SELECT DISTINCT k.tag_norm, k.file_id, k.page FROM kks_tags k
                JOIN files f ON f.id = k.file_id WHERE k.tag_norm IN ({marks}) AND k.page IS NOT NULL {latest}""", wanted):
        places.setdefault((tag, (fid, page)), [])
    for fid in {sheet[0] for _tag, sheet in places}:
        files[fid] = conn.execute("SELECT name, path FROM files WHERE id = ?", (fid,)).fetchone()

    def rank(tag, sheet):
        key = sheet[0], tag[7:9] == "GS"
        if key not in ranks:
            name, path = files[sheet[0]]
            ranks[key] = _rank(name, path, key[1]) if path.lower().endswith(".pdf") else None
        return ranks[key]

    def own(tag, sheet):
        """How many tags of the tag's system the sheet has."""
        key = tag[:7], sheet
        if key not in systems:
            systems[key] = conn.execute("SELECT count(DISTINCT tag_norm) FROM tag_boxes WHERE file_id = ? AND page = ? "
                                        "AND tag_norm GLOB ?", (*sheet, tag[:7] + "*")).fetchone()[0]
        return systems[key]

    options = {}
    for tag in dict.fromkeys(tags):
        found = [((rank(as_, sheet), not rects, as_ != tag), as_, sheet) for (as_, sheet), rects in places.items()
                 if as_ in (tag, _twin(tag)) and rank(as_, sheet) is not None]
        if found:
            best = min(key for key, _as, _sheet in found)
            same = [(as_, sheet, own(as_, sheet)) for key, as_, sheet in found if key == best]
            most = max(n for _as, _sheet, n in same)
            options[tag] = {sheet: as_ for as_, sheet, n in same if n * 2 >= most}
    chosen, left = {}, dict(options)
    while left:
        count = {}
        for sheets in left.values():
            for sheet in sheets:
                count[sheet] = count.get(sheet, 0) + 1
        take = max(count, key=lambda s: (count[s], files[s[0]][0], -s[1]))
        for tag in [t for t, sheets in left.items() if take in sheets]:
            as_ = left.pop(tag)[take]
            rects = tuple(places[as_, take][:_PLACES])
            chosen[tag] = Spot(take, rects, as_, bool(rects))
    return chosen, files


def _lower_half(boxes: list, tag: str) -> list:
    """The places of the line "AA032" next to one that has "10QFB11": two labels side by side whose
    upper lines OCR reads as one ("10QFB11 10QFB11"). Under it or over it, since a crop may be read
    upside down; not when the line on the other side names another system."""
    found = []
    for x0, y0, x1, y1, text, *_ in boxes:
        if kks.norm(text) == tag[7:]:
            beside = {system for a in boxes if a[0] < x1 and x0 < a[2]
                      and 0 < abs((y0 + y1) - (a[1] + a[3])) / 2 < 2 * (y1 - y0)
                      for system in re.findall(r"[012]0[A-Z]{3}\d{2}", kks.norm(a[4]))}
            if beside == {tag[:7]}:
                found.append((x0, y0, x1, y1))
    return found


def _read_again(conn, page, spot: Spot) -> Spot:
    """A spot whose label has no place, with the place read from the sheet about the label of
    the same number ("10QFB11BR032" for AA032), or that label's own, as an approximate one."""
    near = conn.execute("SELECT x0, y0, x1, y1 FROM tag_boxes WHERE file_id = ? AND page = ? AND tag_norm GLOB ? "
                        "ORDER BY tag_norm LIKE '%BR%'", (*spot.sheet, f"{spot.tag[:7]}??{spot.tag[9:]}")).fetchall()
    if not near:
        return spot
    from core import ocr_engine
    if ocr_engine.rapidocr_available():
        import fitz
        from PIL import Image
        size = page.rect
        for x0, y0, x1, y1 in near:
            reach = 1.6 * max((x1 - x0) * size.width, (y1 - y0) * size.height)
            clip = fitz.Rect(x0 * size.width - reach, y0 * size.height - reach,
                             x1 * size.width + reach, y1 * size.height + reach) & size
            for dpi in (400, 600):
                pix = page.get_pixmap(dpi=dpi, clip=clip, alpha=False)
                boxes, place = ocr_engine.ocr_image_read(Image.frombytes("RGB", (pix.width, pix.height), pix.samples))
                found = [rect for tag, rect in kks.located_tags(boxes) if kks.norm(tag) == spot.tag]
                for rect in found or _lower_half(boxes, spot.tag):
                    a, b, c, d = place(*rect)
                    return spot._replace(exact=True, rects=((
                        (clip.x0 + a * clip.width) / size.width, (clip.y0 + b * clip.height) / size.height,
                        (clip.x0 + c * clip.width) / size.width, (clip.y0 + d * clip.height) / size.height),))
    return spot._replace(rects=(near[0],))


# ── the pages ────────────────────────────────────────────────────────────────
def _action(step: Step) -> tuple:
    """(colour, what is done)."""
    after, before = (re.sub(r"\W+", " ", v.upper()).strip() for v in (step.after, step.before))
    if re.search(r"EARTH|GROUND|TIẾP ĐỊA|NỐI ĐẤT", step.what.upper()) and after in ("CLOSE", "CLOSED", "ON"):
        return _GREEN, "Đóng dao tiếp địa"
    if "RACK" in after or after in ("OFF", "TEST"):
        return _BLUE, {"RACK OUT": "Kéo ra (rack out)", "RACK IN": "Đẩy vào (rack in)"}.get(after, step.after)
    word = {"CLOSE": "đóng", "CLOSED": "đóng", "OPEN": "mở", "OPENED": "mở"}.get(after)
    colour = _ORANGE if word == "mở" else _RED
    if not word:
        return colour, step.after or "–"
    return colour, f"Kiểm tra đang {word}" if after == before else word.capitalize()


def _crossed(a, b, c, d) -> bool:
    def side(p, q, r):
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
    return side(a, b, c) * side(a, b, d) < 0 and side(c, d, a) * side(c, d, b) < 0


class _Book:
    """The PDF being made."""

    def __init__(self):
        import fitz
        self.fitz, self.pdf, self.links = fitz, fitz.open(), []
        fonts = os.path.join(os.environ.get("WINDIR", "C:/Windows"), "Fonts")
        self.plain, self.bold = (fitz.Font(fontfile=os.path.join(fonts, f)) for f in ("arial.ttf", "arialbd.ttf"))

    def put(self, page, x, y, text, size=9., bold=False, colour=(0, 0, 0)):
        writer = self.fitz.TextWriter(page.rect)
        writer.append((x, y), text, font=self.bold if bold else self.plain, fontsize=size)
        writer.write_text(page, color=colour)

    def wrap(self, text, width, size) -> list:
        lines = [""]
        for word in text.split():
            longer = f"{lines[-1]} {word}".strip()
            if lines[-1] and self.plain.text_length(longer, size) > width:
                lines.append(word)
            else:
                lines[-1] = longer
        return lines

    def ball(self, page, x, y, radius, number, colour):
        page.draw_circle((x, y), radius, color=(1, 1, 1), fill=colour, width=radius / 12)
        size = radius * 1.2
        self.put(page, x - self.bold.text_length(str(number), size) / 2, y + size * .35, str(number), size, True, (1, 1, 1))

    def sheet(self, source, number: int, marks: list, caption: str):
        """A drawing with its marks [(step, Spot)], then the part that has them, larger."""
        fitz = self.fitz
        shown = source[number - 1]
        shown.remove_rotation()             # the places are of the page as it is shown
        w, h = shown.rect.width, shown.rect.height
        unit = max(w, h) / 2384             # a mark is as large on the sheet whatever the sheet's size
        r, scale = _ROUND * unit, .5 / unit
        grey = shown.get_pixmap(matrix=fitz.Matrix(scale, scale), colorspace=fitz.csGRAY, alpha=False)
        page = self.pdf.new_page(width=w, height=h)
        page.show_pdf_page(page.rect, source, number - 1)
        boxes = [(step, spot, fitz.Rect(a * w, b * h, c * w, d * h) + (-3 * unit, -3 * unit, 3 * unit, 3 * unit))
                 for step, spot in marks for a, b, c, d in spot.rects]
        balls, lines = [], []

        def ink(q):
            xs, ys = range(int(q.x0 * scale), int(q.x1 * scale) + 1), range(int(q.y0 * scale), int(q.y1 * scale) + 1)
            dark = [255 - grey.pixel(x, y)[0] for x in xs for y in ys if 0 <= x < grey.width and 0 <= y < grey.height]
            return sum(dark) / max(1, len(dark))

        for step, spot, box in boxes:
            mx, my, best = (box.x0 + box.x1) / 2, (box.y0 + box.y1) / 2, None
            for gap in (r + 4 * unit, r + 14 * unit, r + 28 * unit, r + 44 * unit, r + 70 * unit):
                for x, y in ((mx, box.y0 - gap), (mx, box.y1 + gap), (box.x0 - gap, my), (box.x1 + gap, my),
                             (box.x0 - gap, box.y0 - gap), (box.x1 + gap, box.y0 - gap),
                             (box.x0 - gap, box.y1 + gap), (box.x1 + gap, box.y1 + gap)):
                    ball = fitz.Rect(x - r, y - r, x + r, y + r)
                    if not page.rect.contains(ball) or any(ball.intersects(b) for b in balls) \
                            or any(ball.intersects(b) for _s, _p, b in boxes):
                        continue
                    end = min(max(x, box.x0), box.x1), min(max(y, box.y0), box.y1)
                    over = sum(any(fitz.Point(x + (end[0] - x) * k / 12, y + (end[1] - y) * k / 12) in b for k in range(12))
                               for _s, _p, b in boxes if b is not box)
                    cost = ink(ball) + gap / unit / 2 + 300 * over + 900 * any(_crossed((x, y), end, *l) for l in lines)
                    if best is None or cost < best[0]:
                        best = cost, x, y, ball, end
            colour = _action(step)[0]
            page.draw_rect(box, color=colour, width=2.2 * unit, dashes=None if spot.exact else "[6 4] 0")
            if best:
                _cost, x, y, ball, end = best
                balls.append(ball)
                lines.append(((x, y), end))
                page.draw_line((x, y), end, color=colour, width=1.6 * unit)
                self.ball(page, x, y, r, step.no, colour)
        around = fitz.Rect(boxes[0][2])
        for part in [b for _s, _p, b in boxes] + balls:
            around |= part
        margin = 60 * unit
        around = (around + (-margin, -margin, margin, margin)) & page.rect
        self.put(page, 40 * unit, 26 * unit, caption, 17 * unit, True, _RED)
        whole = len(self.pdf) - 1
        one = fitz.open()
        one.insert_pdf(self.pdf, from_page=whole, to_page=whole)
        wide, high = (1191, 842) if around.width >= around.height else (842, 1191)
        page = self.pdf.new_page(width=wide, height=high)
        k = min((wide - 40) / around.width, (high - 70) / around.height)
        place = fitz.Rect(0, 0, around.width * k, around.height * k) + ((wide - around.width * k) / 2, 50) * 2
        page.show_pdf_page(place, one, 0, clip=around)
        page.draw_rect(place, color=(.6, .6, .6), width=.6)
        for i, line in enumerate(self.wrap("Phóng to: " + caption, wide - 60, 10)[:2]):
            self.put(page, 20, 20 + 13 * i, line, 10, True, _RED)

    def table(self, title: str, about: str, steps: list, where: dict, offset: int, notes: list, order: dict = None):
        """The steps as a list with the pages they are on. where: {tag: (Spot, the page of the
        whole sheet counted from 0)}; offset: the pages that stand before the drawings; order:
        for the de-isolation, {tag: the number it is marked with}."""
        page, y = None, 0
        heads = ("Bước", "KKS", "Thiết bị", "Thao tác", "Trang", "Xong")
        for step in steps:
            lines = self.wrap(step.what, 204, 8.5)
            at = where.get(step.tag)
            if at and at[0].tag != step.tag:
                lines.append(f"(bản vẽ ghi mã Unit 1: {at[0].tag})")
            if at and not at[0].exact:
                lines.append("(vị trí gần đúng, khung nét đứt)" if at[0].rects else "(tờ có ghi mã, chưa rõ vị trí)")
            if order and step.tag in order:
                lines.append(f"(trên bản vẽ là số {order[step.tag]})")
            if page is None or y + 11 * len(lines) + 9 > 800:
                page = self.pdf.new_page(width=595, height=842)
                self.put(page, 36, 48, title, 18, True)
                self.put(page, 36, 66, self.wrap(about, 520, 10)[0], 10)
                for x, head in zip((30, 62, 142, 352, 452, 520), heads):
                    self.put(page, x, 90, head, 8.5, True)
                y = 98
            colour, action = _action(step)
            page.draw_line((36, y), (560, y), color=(.8, .8, .8), width=.5)
            base = y + 13
            self.ball(page, 46, base - 3, 8, step.no, colour)
            self.put(page, 62, base, step.tag or "–", 9, True)
            for i, line in enumerate(lines):
                self.put(page, 142, base + 11 * i, line, 8.5)
            self.put(page, 352, base, self.wrap(action, 96, 8.5)[0], 8.5, True, colour)
            page.draw_rect(self.fitz.Rect(524, base - 9, 535, base + 2), color=(.4, .4, .4), width=.7)
            if at:
                whole = offset + at[1]
                self.put(page, 452, base, f"{whole + 1}, {whole + 2}" if at[0].rects else str(whole + 1), 9, True, _BLUE)
                self.links.append((len(self.pdf) - 1, (450, base - 10, 505, base + 4), whole + bool(at[0].rects)))
            else:
                self.put(page, 452, base, "không thấy" if step.tag else "không có mã", 8.5, True, _RED)
            y += max(20, 11 * len(lines) + 9)
        lines = [line for note in notes for line in self.wrap(note, 520, 9)]
        if y + 20 + 12 * len(lines) > 830:
            page, y = self.pdf.new_page(width=595, height=842), 40
        for i, line in enumerate(lines):
            self.put(page, 36, y + 20 + 12 * i, line, 9)


def make(source: str, db_path: str, folder: str) -> Made:
    """Read the list and write the PDF into folder."""
    steps, back, about = read_steps(source) if source.lower().endswith((".xlsx", ".xlsm")) else _locked(read_steps, source)
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'tag_boxes'").fetchone():
            raise ValueError("This database does not hold where the tags stand on the drawings. "
                             "Build it again with Create DB.")
        chosen, files = _choose(conn, [s.tag for s in steps + back if s.tag])
        pdf, whole = _locked(_drawings, conn, db_path, steps, chosen, files, about)
    finally:
        conn.close()
    missing = [s.no for s in steps if s.tag and s.tag not in whole]
    os.makedirs(folder, exist_ok=True)
    name = re.sub(r'[<>:"/\\|?*\s]+', " ", about.split(" · ")[0] if about.startswith("LOTO")
                  else os.path.splitext(os.path.basename(source))[0]).strip()
    path = _free(os.path.join(folder, f"{name} - marked drawings"))
    _locked(_write, pdf, path, about or name, steps, back, whole)
    return Made(path, len(steps), len({spot.sheet for spot, _page in whole.values()}), missing,
                [s.no for s in steps if not s.tag])


def _free(stem: str) -> str:
    """The PDF's path: the one of before is written over, unless another program has it open."""
    for n in range(1, 100):
        path = f"{stem}{f' ({n})' if n > 1 else ''}.pdf"
        try:
            if os.path.exists(path):
                os.remove(path)
            return path
        except PermissionError:
            continue
    raise PermissionError(f"{stem}.pdf is open in another program")


def _locked(work, *args):
    with FITZ_LOCK:
        return work(*args)


def _drawings(conn, db_path, steps, chosen, files, about) -> tuple:
    """(the book of marked drawings, {tag: (Spot, page)}), in the order of the first step on each."""
    import fitz
    book, whole, sheets = _Book(), {}, {}
    for step in steps:
        if step.tag in chosen:
            sheets.setdefault(chosen[step.tag].sheet, []).append(step)
    for (fid, number), on in sheets.items():
        name, path = files[fid]
        with fitz.open(fs_path(absolute_path(db_path, path))) as source:
            marks = []
            for step in on:
                spot = chosen[step.tag]
                marks.append((step, spot if spot.exact else _read_again(conn, source[number - 1], spot)))
            placed = [m for m in marks if m[1].rects]
            at = len(book.pdf)
            numbers = ", ".join(str(step.no) for step in on)
            twin = "  ·  bản vẽ ghi mã Unit 1" if any(spot.tag != step.tag for step, spot in marks) else ""
            caption = f"{about.split(' · ')[0] + '  ·  ' if about else ''}Bước {numbers}  ·  {os.path.splitext(name)[0]}, trang {number}{twin}"
            if placed:
                book.sheet(source, number, placed, caption + "  ·  chỉ để tra vị trí")
            else:
                shown = source[number - 1]
                shown.remove_rotation()
                page = book.pdf.new_page(width=shown.rect.width, height=shown.rect.height)
                page.show_pdf_page(page.rect, source, number - 1)
                book.put(page, 40, 26, caption + "  ·  có ghi mã, chưa rõ vị trí", 17, True, _RED)
            for step, spot in marks:
                whole[step.tag] = spot, at
    return book, whole


def _write(book: _Book, path: str, about: str, steps: list, back: list, whole: dict) -> None:
    notes = ["Trang: số đầu là cả tờ bản vẽ, số sau là phần phóng to. Bấm vào số để tới trang.",
             "Khung nằm ở chữ ghi mã KKS; ký hiệu thiết bị ở ngay cạnh.", _NOTICE]
    offset = 0
    for _again in range(2):                     # the second time knowing how many pages the lists take
        lists = _Book()
        lists.table("Các bước cô lập trên bản vẽ", about, steps, whole, offset, notes)
        if back:
            lists.table("Gỡ cô lập", about, back, whole, offset, [_NOTICE], {s.tag: s.no for s in steps if s.tag})
        offset = len(lists.pdf)
    lists.pdf.insert_pdf(book.pdf)
    for at, rect, target in lists.links:
        lists.pdf[at].insert_link({"kind": lists.fitz.LINK_GOTO, "from": lists.fitz.Rect(rect), "page": target,
                                   "to": lists.fitz.Point(0, 0)})
    lists.pdf.subset_fonts()
    lists.pdf.save(path, garbage=4, deflate=True)
