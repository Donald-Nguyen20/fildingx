"""ui/claude_assistant/answer_check.py -- are an answer's figures on the pages it cites?

An answer of Ask cites a page beside what it says, and until now only a reader
who clicked the citation found out whether the figure stands there. check() looks
each figure up in the text the DB holds of the page cited on its line, and each
KKS tag in the DB's index of tags; mark() and the line under the answer
(chat_render.check_html) say which were not found. No model is asked: it is the
app reading, 10-30 ms an answer.

What it can say is only that a figure IS on the page, never that it is right: a
trip point given as an alarm passes. So nothing here is called correct, and what
was not found is said to be not found, not wrong. A mark on a figure that is right
teaches the reader to ignore the marks, so wherever there is a plain reason for a
figure not to be there -- worked out or rounded by the answer, read by eye off a
scan OCR may have misread, taken from the DCS logic named on the same line, given
by the user -- it gets the faint mark, "compare by eye", and not the amber one.

A line with no page cited is counted and left alone. Those are mostly timers and
levels from the DCS logic, which has sheets and no pages.

Measured on 39 answers (2026-12-26): of some 680 figures three were marked amber, two
of them cited to the page before the one they stand on and one right; of three tags
marked, two were misread off a drawing (10XAQ20 for 10XAV20). Of 2,819 figures copied
from 1,789 PDFs of the library none was marked but on pages whose font is broken. Of
377 figures changed on purpose 60% were marked amber, 18% faint, and 21% passed, the
wrong value standing elsewhere on the same page. Asking for the figure to stand near
the words quoted would catch a third to two thirds of those and mark a fifth to a
half of the right ones: the text of a table does not keep its rows together.

Qt-free: text and a DB in, a plain dict out, which is kept with the saved answer.
"""
from __future__ import annotations

import re
import sqlite3
import time
from contextlib import closing
from typing import Iterator, NamedTuple

from core import kks
from ui.claude_assistant import citations

# Whether Ask checks its answers, and tells the agent that it does.
ON = False
SECONDS = 1.0           # past this the check is given up: it holds the answer up
_WHOLE_FILE = 200       # chunks read of a Word or Excel file, which has no pages
_LISTED = 40            # marks kept with an answer
# A page with less text than this has none to speak of: a scan nobody read, under the
# stamp of the archive it came from ("E KV602144-a 4/47 ...").
_TEXTLESS = 150

# ── what in a line is a figure ──────────────────────────────────

_UNIT = (r"(?:°\s?[CF]|℃|%|mm/s|m/s|µm|μm|um|mm|cm|km|m[³3]/(?:h|s|min)|m[³3]|m[²2]|m|"
         r"[kM]?Pa(?:g|a|\(g\)|\(a\))?|[mµμ]?bar[ga]?|mmH2O|mmWC|mWC|mmAq|mmHg|kg/cm[²2]g?|"
         r"kg/h|kg/s|t/h|tph|kg|l/min|L/min|l/h|rpm|vòng/phút|v/ph|[kM]?VAr?|[kMG]W|W|kV|mV|V|"
         r"kA|mA|A|[kM]?Hz|k?N[.·]?m|kN|[kM]J(?:/kg)?|ppm|ppb|NTU|[µμ]S/cm|dB(?:\(A\))?|"
         r"[×x]\s?[IU]n|ms|giây|phút|giờ|min|s|h)(?![\w/])")
_NUMBER = r"\d{1,3}(?:[ \u00a0\u202f]\d{3})+(?![\d.,]*\d)|\d+(?:[.,]\d+)*"
_FIGURE = re.compile(
    rf"(?<![\w.,-])(?<![A-Za-z]/)[-−+±≥≤<>~≈=]*\s?(?P<n>{_NUMBER})"
    rf"(?:(?=\s*(?P<unit>{_UNIT}))"
    rf"|(?=\s*[/–-]\s*(?:{_NUMBER})\s*(?P<shared>{_UNIT}))"     # the 130 of "130 / 140 °C"
    r"|(?=\s*[()|/;,–\x00]|\s*$|\s))")
_ON_PAGE = re.compile(_NUMBER)

# Numbers that name something: a page, a sheet, a revision, a standard, a date.
_NAMES = re.compile(
    r"(?<!\w)(?:pp?\.|pages?|trang|tr\.|rev(?:ision)?\.?|sheets?|tờ|unit|units|tổ\s?máy|máy|lot|"
    r"bước|step|mục|điều|chương|section|§|bảng|table|hình|fig(?:ure)?\.?|item|phụ lục|appendix|"
    r"IEC|ISO|ASME|ANSI|IEEE|EN|DIN|JIS|TCVN|NFPA|API|ASTM)"
    r"[\s:]*\d[\w.]*(?:\s?[-–,/&]\s?\d[\w.]*)*"
    r"|(?<!\d)\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}(?!\d)|(?<!\d)\d{1,2}/(?:19|20)\d{2}(?!\d)"
    r"|(?<!\d)(?:19|20)\d{2}-\d{2}-\d{2}(?!\d)|(?<!\d)\d{1,2}:\d{2}(?::\d{2})?(?!\d)", re.I)
_CODE_SPAN = re.compile(r"`[^`]*`")
_URL = re.compile(r"\[[^\[\]\n]*\]\(https?://[^)\s]*\)|https?://\S+")
_NO_FIGURES_HEAD = re.compile(r"^(?:stt|tt|#|no\.?|số tt|item|năm|year|date|ngày)$", re.I)

# The answer says that it worked the figure out, just before or after it.
_WORKED_BEFORE = re.compile(r"(?:khoảng|xấp xỉ|gần|cỡ|tổng(?: cộng)?|trung bình|chênh(?: lệch)?|tương đương|"
                            r"quy đổi|tính ra|about|approx\w*|around|total|average|≈|~|=)\W{0,4}$", re.I)
_WORKED_AFTER = re.compile(r"^[^|;.]{0,30}?(?:quy đổi|tính ra|tôi tính|làm tròn|suy ra|ước tính|"
                           r"convert|calculat|worked out|rounded|estimat)", re.I)
_AS_ABOVE = re.compile(r"như trên|cùng (?:trang|tài liệu|nguồn)|same (?:page|document|source)|"
                       r"as above|\bibid", re.I)
_OTHER_SOURCE = re.compile(r"\bDCS\b|\blogic\b|\bsheet\b", re.I)

# Why a figure that was not on its page gets the faint mark only.
WHY = {
    "elsewhere": "Not on {page}. The answer also gives this figure with another page, where it "
                 "stands.",
    "beside": "Not on {page} but on the page beside it, where the words quoted stand.",
    "worked": "Not on {page} as written: worked out or rounded by the answer.",
    "garbled": "The text of {page} has it with a letter for a digit. Compare by eye.",
    "scan": "Not in the text OCR read from {page}, which can miss or misread. Compare by eye.",
    "mixed": "Not on {page}. The line also rests on a source with no page, which is not checked.",
    "missing": "Not found on {page}. Click to open it.",
    "tag": "This tag is not in the library's index. Either OCR missed it on a drawing or the "
           "answer misread it: click to compare with {page}.",
    "twin": "Only the same tag of another unit is in the library's index.",
}


def values(number: str) -> frozenset:
    """What a written number may stand for: "1,950" is 1950 to one writer and 1.95
    to another, and the pages hold both kinds."""
    text = re.sub(r"[ \u00a0\u202f]", "", number)
    seps = re.findall(r"[.,]", text)
    if not seps:
        return frozenset((float(text),))
    if len(set(seps)) == 2 or len(seps) == 1:
        head, _, tail = text.rpartition(seps[-1])
        out = {float(re.sub(r"[.,]", "", head) + "." + tail)}
        if len(seps) == 1 and len(tail) == 3 and len(head) <= 3 and head.strip("0"):
            out.add(float(head + tail))
        return frozenset(out)
    if all(len(part) == 3 for part in re.split(r"[.,]", text)[1:]):
        return frozenset((float(re.sub(r"[.,]", "", text)),))
    return frozenset()                          # 3.2.1: a clause, an address


def _worked_from(number: str, percent: bool, have: frozenset) -> bool:
    """Is it one of these in another multiple of its unit (6,9 kV of 6900 V, a power
    factor of 0,84 where the page has 84.0 %, a margin of 20 % where it has x 1.2), or
    rounded (6,7 m of EL +6727)?"""
    for v in values(number):
        if v * 1000 in have or round(v / 1000, 9) in have:
            return True
        if (percent and round(1 + v / 100, 9) in have) or (v < 1 and round(v * 100, 9) in have):
            return True
        text = f"{v:g}"
        places = len(text.partition(".")[2])
        if len(text.replace(".", "").strip("0")) >= 2 and any(
                abs(h / scale - v) <= 0.5 * 10 ** -places and h / scale != v
                for h in have for scale in (1, 1000) if len(f"{h:g}") > len(text)):
            return True
    return False


def _garbled(number: str, text: str) -> bool:
    """Does the text have it with a letter in one digit's place? A PDF whose font has
    no 3 says "z50565" for 350565, and OCR reads 1O5."""
    digits = re.sub(r"\D", "", number)
    return any(len(digits) - digits.count(d) >= 2 and re.search(
        rf"(?<!\w){digits.replace(d, '[^\\W\\d_]')}(?!\w)", text) for d in set(digits))


# ── the lines of an answer, with what each cites ────────────────

class _Line(NamedTuple):
    raw: str
    table: bool
    cites: tuple            # Cite: what its figures must stand on
    near: tuple             # Cite: what they may rest on, when it cites nothing
    skip: tuple             # (start, end): cells whose numbers are no figures


def _pages_named(text: str) -> list:
    """The pages in "p. 45-46", "pp. 12, 14"."""
    out = []
    for m in re.finditer(r"(?<![A-Za-z])(?:pp?\.|pages?|trang|tr\.)\s*(\d{1,5})"
                         r"((?:\s?[-–,&]\s?\d{1,5}(?![\d.,]*\s?(?:[A-Za-z°%])))*)", text, re.I):
        first, last = int(m.group(1)), int(m.group(1))
        out.append(first)
        for sep, n in re.findall(r"([-–,&])\s?(\d{1,5})", m.group(2)):
            if sep in "-–" and 0 < int(n) - last <= 10:
                out += range(last + 1, int(n) + 1)
            else:
                out.append(int(n))
            last = int(n)
    return out


def _cells(row: str) -> list:
    """(start, end) of each cell of a table's row."""
    bars = [m.start() for m in re.finditer(r"\|", row)]
    if not row.rstrip().endswith("|"):
        bars.append(len(row))
    return [(a + 1, b) for a, b in zip(bars, bars[1:])]


class _Reading:
    """What each line of an answer cites, read as the chat draws it."""

    def __init__(self, index: citations.DocIndex):
        self._reader = citations.Reader(index)
        self._last: tuple = ()              # the last pages cited, for "as above"

    def cites(self, line: str, context: str = "") -> tuple:
        """Its citations, the further pages named beside them, and "as above"."""
        rest, items = self._reader.read(line, context)
        found = [c for _shown, c in items if c]
        for shown, c in items:
            if c and c.page:
                found += [c._replace(page=p) for p in _pages_named(shown) if p != c.page]
        doc = found[-1] if found else self._reader.before
        rest = re.sub(r"\x02\d+\x02", " ", rest)
        if doc.code and (found or line.lstrip().startswith("|") or _AS_ABOVE.search(rest)):
            found += [doc._replace(page=p, words=()) for p in _pages_named(rest)]
        if not found and _AS_ABOVE.search(rest):
            found = list(self._last)
        out = tuple(dict.fromkeys(found))
        if out:
            self._last = out
        return out

    def lines(self, text: str) -> Iterator[_Line]:
        lines = text.split("\n")
        parents: list = []                  # (indent, cites) of the list item above
        lead: tuple = ()                    # cites of a line that ends in ":"
        i = 0
        while i < len(lines):
            line = lines[i]
            start = line.lstrip()
            if start.startswith("```"):
                i += 1
                while i < len(lines) and not lines[i].lstrip().startswith("```"):
                    i += 1
                i += 1
                continue
            if start.startswith(("|", ">")):
                block = []
                while i < len(lines) and lines[i].lstrip().startswith(start[0]):
                    block.append(lines[i])
                    i += 1
                if start[0] == "|":
                    yield from self._table(block, lead, lines[i:i + 2])
                else:
                    whole = "\n".join(block)
                    cites = tuple(dict.fromkeys(c for ln in block for c in self.cites(ln, whole)))
                    for ln in block:
                        yield _Line(ln, False, cites, (), ())
                continue
            i += 1
            if not start:
                continue
            cites = self.cites(line)
            indent = len(line) - len(start)
            if re.match(r"[-*+]\s|\d+[.)]\s", start):
                parents = [p for p in parents if p[0] < indent]
                near = tuple(c for p in parents for c in p[1]) or lead
                parents.append((indent, cites))
            else:
                parents, near = [], lead
                lead = cites if line.rstrip(" *").endswith(":") else ()
            if not start.startswith("#"):
                yield _Line(line, False, cites, near, ())

    def _table(self, rows: list, lead: tuple, after: list) -> Iterator[_Line]:
        head: list = []
        first = 0
        if len(rows) > 1 and re.fullmatch(r"[\s|:-]+", rows[1]):
            head = [rows[0][a:b].strip("*_ ") for a, b in _cells(rows[0])]
            first = 2
        near = lead + (self.cites(rows[0]) if head else ())
        page_col = citations.page_column(head)
        skip = {i for i, h in enumerate(head) if i == page_col or _NO_FIGURES_HEAD.match(h)}
        read = []
        for row in rows[first:]:
            cites, cells = self.cites(row), _cells(row)
            if 0 <= page_col < len(cells):
                page = re.search(r"\d{1,5}", row[slice(*cells[page_col])])
                if page:
                    cites = tuple(c if c.page else c._replace(page=int(page.group(0)))
                                  for c in cites)
            read.append((row, cites, tuple(cells[i] for i in skip if i < len(cells))))
        if not any(cites for _row, cites, _skip in read):       # "Source: ..." under the table
            under = next((ln for ln in after if ln.strip()), "")
            near += tuple(c for _s, c in citations.read(under, self._reader.index)[1] if c)
        for row, cites, cells in read:
            yield _Line(row, True, cites, near, cells)


def _blank(text: str, rx: re.Pattern, by: str = "\x00") -> str:
    return rx.sub(lambda m: by * len(m.group(0)), text)


def _figures(line: _Line) -> Iterator[tuple]:
    """(start, end, text) of the figures of a line that a page can be asked for."""
    text = _blank(line.raw, citations.LINK_RE)
    for rx in (_CODE_SPAN, _URL, citations.CODE_RE, kks.LOOSE_RE):
        text = _blank(text, rx)
    text = _blank(text, re.compile(r"\*"), " ")
    text = _blank(text, _NAMES)
    for a, b in line.skip:
        text = text[:a] + "\x00" * (b - a) + text[b:]
    for m in _FIGURE.finditer(text):
        got = values(m.group("n"))
        if not got:
            continue
        # In a table the unit often stands in the header; a small bare number there
        # is more often a count or a row's number.
        bare = not (m.group("unit") or m.group("shared"))
        if bare and not (line.table and (re.search(r"[.,]", m.group("n")) or min(got) >= 10)):
            continue
        if bare and re.fullmatch(r"20[12]\d", m.group("n")):
            continue
        yield m.start("n"), m.end("n"), m.group("n")


def _tags(raw: str) -> Iterator[tuple]:
    """(start, end, equipment tag) outside the citations of a line."""
    for m in kks.KKS_RE.finditer(_blank(raw, citations.LINK_RE)):
        tag = kks.norm(m.group(0))
        if len(tag) >= 12:
            yield m.start(), m.end(), tag[:12]


# ── the pages ───────────────────────────────────────────────────

class _Page(NamedTuple):
    numbers: frozenset
    text: str
    scan: bool              # read by OCR, as far as the DB can say


class _Pages:
    """The text of the pages cited, each read once."""

    def __init__(self, conn: sqlite3.Connection, index: citations.DocIndex):
        self._conn, self._index = conn, index
        self._read: dict = {}
        self._scans: dict = {}

    def of(self, cite: citations.Cite) -> _Page | None:
        """The page a citation names, None for a document this DB does not hold or
        one cited without a page that is too long to search whole."""
        file = self._index.pick(cite.code, cite.rev)
        return self._page(file.id, cite.page) if file else None

    def moved(self, cite: citations.Cite) -> _Page | None:
        """The page beside the one cited that holds the words quoted, when the cited
        one does not: the click opens that page too (core/cited_place.py)."""
        file = self._index.pick(cite.code, cite.rev)
        words = [_folded(w) for w in cite.words if len(w.split()) > 2]
        if not (file and cite.page and words):
            return None
        page = self._page(file.id, cite.page)
        if page and any(w in page.text for w in words):
            return None
        for no in (cite.page + 1, cite.page - 1):
            beside = self._page(file.id, no)
            if beside and any(w in beside.text for w in words):
                return beside
        return None

    def _page(self, file_id: int, no: int) -> _Page | None:
        key = file_id, no
        if key not in self._read:
            # A numbered line, "7. Locked rotor current ... 2310", is kept as the heading
            # of what follows it and is in no content.
            sql = "SELECT heading, content FROM chunks WHERE file_id = ? "
            if no:
                rows = self._conn.execute(sql + "AND page_start <= ? AND page_end >= ?",
                                          (file_id, no, no)).fetchall()
            else:
                rows = self._conn.execute(sql + "LIMIT ?", (file_id, _WHOLE_FILE + 1)).fetchall()
            text = "\n".join(part for row in rows for part in row if part)
            if len(rows) > _WHOLE_FILE or len(text.strip()) < _TEXTLESS:
                self._read[key] = None              # nothing here to hold a figure against
            else:
                found = [m.group(0) for m in _ON_PAGE.finditer(text)]
                numbers = {v for n in found for v in values(n)}
                # "10 500" is one number to one page and two to another.
                numbers |= {v for n in found if not n.isdigit()
                            for part in re.split(r"[ \u00a0\u202f]", n) for v in values(part)}
                self._read[key] = _Page(frozenset(numbers), _folded(text), self._scan(file_id, no))
        return self._read[key]

    def _scan(self, file_id: int, no: int) -> bool:
        if file_id not in self._scans:
            try:
                scanned, ocr, pages = self._conn.execute(
                    "SELECT is_scanned, ocr, page_count FROM files WHERE id = ?",
                    (file_id,)).fetchone()
            except (sqlite3.Error, TypeError):      # built before these were kept
                scanned, ocr, pages = 0, 0, 0
            self._scans[file_id] = bool(scanned or (ocr or 0) * 2 >= max(pages or 0, 1)), ocr or 0
        whole, some = self._scans[file_id]
        if whole or not some:
            return whole
        try:                                        # some of its pages: one with placed tags is
            return self._conn.execute("SELECT 1 FROM tag_boxes WHERE file_id = ? AND page = ? "
                                      "LIMIT 1", (file_id, no)).fetchone() is not None
        except sqlite3.Error:
            return False

    def knows_tag(self, tag: str) -> bool:
        return self._conn.execute("SELECT 1 FROM kks_tags WHERE tag_norm GLOB ? LIMIT 1",
                                  (tag + "*",)).fetchone() is not None


def _folded(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.lower()))


# ── the check ───────────────────────────────────────────────────

def check(answer: str, question: str, index: citations.DocIndex, db_path: str,
          attached: bool = False, seconds: float = SECONDS) -> dict | None:
    """What of an answer stands on the pages it cites. question is what the user
    wrote, in earlier questions too: their own figures are not held against a page.

    {"ok": figures found on their page, "nopage": figures of lines that cite none,
     "marks": [{"line", "at", "text": where it stands in the answer; "why": a key of
     WHY; "page": "p. 28"; "href": what a click opens}]}

    None when there is nothing to say: no citation, no figure or tag to look up, or a
    DB that did not answer in time."""
    if not (answer and db_path and index):
        return None
    until = time.monotonic() + seconds
    try:
        with closing(sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=0.3)) as conn:
            conn.set_progress_handler(lambda: time.monotonic() > until, 2000)
            return _check(answer, question, index, _Pages(conn, index), attached)
    except sqlite3.Error:
        return None


def _check(answer: str, question: str, index: citations.DocIndex, pages: _Pages,
           attached: bool) -> dict | None:
    lines = list(_Reading(index).lines(answer))
    cited = [c for ln in lines for c in ln.cites]
    if not cited:
        return None
    asked = {v for m in _ON_PAGE.finditer(_blank(question, kks.LOOSE_RE))
             for v in values(m.group(0))}
    asked_tags = {t for _a, _b, t in _tags(question.upper())}
    ok, nopage, lost, marks = 0, [], [], []
    seen: set = set()           # figures found on a page cited for them

    def mark(line: _Line, a: int, b: int, why: str) -> None:
        paged = [c for c in line.cites if c.page]
        cite = (paged or line.cites or cited)[0]
        where = " or ".join(dict.fromkeys(f"p. {c.page}" for c in paged or [cite] if c.page))
        marks.append({"line": line.raw, "at": a, "text": line.raw[a:b], "why": why,
                      "page": where or "the document cited", "href": citations.href(cite)})

    for line in lines:
        own = [p for p in map(pages.of, line.cites) if p]
        for a, b, number in _figures(line):
            want = values(number)
            if any(want & p.numbers for p in own):
                ok += 1
                seen |= want
                continue
            if own:
                if not want & asked:
                    lost.append((line, a, b, want, number, own))
            elif any(want & p.numbers for p in map(pages.of, line.near) if p):
                ok += 1         # on the page that the lines round it name
                seen |= want
            else:
                nopage.append(want)
        for a, b, tag in _tags(line.raw):
            if tag in asked_tags or pages.knows_tag(tag):
                continue
            twin = any(pages.knows_tag(u + tag[2:]) for u in kks.UNITS)
            mark(line, a, b, "twin" if twin else "tag")

    for line, a, b, want, number, own in lost:
        before, after = line.raw[max(a - 24, 0):a], line.raw[b:b + 60]
        # Being on just any other page cited is no excuse: a set point list has most
        # small numbers somewhere, and one wrong figure in six got off by that.
        if want & seen:
            why = "elsewhere"
        elif any(want & p.numbers for p in map(pages.moved, line.cites) if p):
            why = "beside"
        elif (_WORKED_BEFORE.search(before.replace("*", "")) or _WORKED_AFTER.match(after)
              or any(_worked_from(number, after.lstrip(" *").startswith("%"), p.numbers)
                     for p in own)):
            why = "worked"
        elif attached or _OTHER_SOURCE.search(_blank(line.raw, citations.LINK_RE)):
            why = "mixed"
        elif any(_garbled(number, p.text) for p in own):
            why = "garbled"
        else:
            why = "scan" if any(p.scan for p in own) else "missing"
        mark(line, a, b, why)
    # A figure said again in a summary was looked up where it was cited.
    nopage = [want for want in nopage if not want & seen]
    if not (ok or nopage or marks):
        return None
    return {"ok": ok, "nopage": len(nopage), "marks": marks[:_LISTED]}


# ── the marks ───────────────────────────────────────────────────

_MARK = "\x03{}\x03{}\x04"
MARK_RE = citations.MARK_RE


def faint(mark: dict) -> bool:
    return mark["why"] not in ("missing", "tag")


def why(mark: dict) -> str:
    return WHY.get(mark["why"], "").format(page=mark["page"])


def mark(text: str, checked: dict | None) -> str:
    """The answer with its marks written into it, for chat_render to draw. Found by
    their line, not its number: a saved answer may join several attempts."""
    marks = (checked or {}).get("marks") or []
    by_line: dict = {}
    for i, m in enumerate(marks):
        by_line.setdefault(m["line"], []).append((m["at"], i, m["text"]))
    if not by_line:
        return text
    out = []
    for line in text.replace("\r\n", "\n").split("\n"):
        for at, i, shown in sorted(by_line.get(line, ()), reverse=True):
            line = line[:at] + _MARK.format(i, shown) + line[at + len(shown):]
        out.append(line)
    return "\n".join(out)
