"""
core/cited_place.py -- the place in a document that a citation rests on.

Data Brain's answers cite a document, usually its page, and carry the words they
rest on (ui/claude_assistant/citations.py). find() turns that into a page and the
boxes to draw on it; picture() draws the page. Qt-free; callers hold
hit_preview.FITZ_LOCK round both, since PyMuPDF does not take two threads.

The words decide over the page number: an answer that says p. 21 for words
standing on p. 22 is shown p. 22, and Place.cited says what it had claimed. With
no words found, the KKS tags of the sentence are marked on the cited page. With
neither, the page comes back with no box -- which is also every phrase on a page
read by OCR, where only tags keep a position (hit_preview says why).
"""
import os
import sqlite3
from contextlib import closing
from difflib import SequenceMatcher
from typing import NamedTuple

try:
    from core import fts_search, hit_preview, kks
except ImportError:                  # run as a script from inside core/
    import fts_search, hit_preview, kks

# A quote is copied by a model: it may drop a word or join two cells. This much
# of it in one run, and never fewer than three words, is still the quote.
MIN_RUN, MIN_SHARE = 3, 0.5
MAX_PAGES = 6           # pages tried for one quote
MAX_PX = 5000           # long side of the picture; about 70 MB on screen
MAX_DPI = 400


class Place(NamedTuple):
    page: int           # 1-based
    pages: int          # in the document
    rects: tuple        # ((x0, y0, x1, y1), ...) as fractions of the page
    what: str           # "words" | "tags" | "": what the boxes are round
    cited: int          # the page the answer named, 0 for none
    ocr: bool           # the page shown has no text layer to find words in


def _tokens(text: str) -> list:
    return [hit_preview._fold(t) for t in fts_search.words(text)]


def _pages_of(conn, file_id: int, tokens: list) -> list:
    """The pages of a file whose text holds the words: together first, else the
    pages that hold every one of them."""
    out = []
    long = sorted({t for t in tokens if len(t) > 3}, key=len, reverse=True)[:6]
    for match in ('"' + " ".join(tokens) + '"',
                  " AND ".join(f'"{t}"' for t in long)):
        if out or not match or match == '""':
            continue
        try:
            rows = conn.execute(
                "SELECT c.page_start, c.page_end FROM chunks_fts JOIN chunks c "
                "ON c.id = chunks_fts.rowid WHERE chunks_fts MATCH ? AND c.file_id = ? "
                "AND c.page_start IS NOT NULL ORDER BY rank LIMIT 4",
                (match, file_id)).fetchall()
        except sqlite3.Error:
            continue
        for first, last in rows:
            out += [p for p in range(first, min(last or first, first + 3) + 1) if p not in out]
    return out[:MAX_PAGES]


def _runs(words: list, tokens: list) -> list:
    """Where the tokens stand on a page, as lists of word indexes: every place
    they stand whole, or the longest part of them that stands together."""
    whole = hit_preview._find_terms(words, [tokens])
    if whole or len(tokens) < MIN_RUN:
        return whole
    stream = [(i, t) for i, w in enumerate(words) for t in w[1]]
    m = SequenceMatcher(None, [s[1] for s in stream], tokens, False).find_longest_match()
    if m.size < max(MIN_RUN, len(tokens) * MIN_SHARE):
        return []
    return [sorted({stream[m.a + k][0] for k in range(m.size)})]


def _tag_rects(conn, file_id: int, page: int, words: list, tags: tuple) -> list:
    """The boxes of the tags on a page: from its words, and from tag_boxes, which
    has the place of every tag OCR read."""
    if not tags:
        return []
    globs = [t + "*" for t in tags]
    rects = [r for idx in hit_preview._tag_hits(words, globs)
             for r in hit_preview._by_line(words, idx)]
    if not rects:
        rects = [s.rects[0] for s in hit_preview._box_spots(conn, file_id, globs)
                 if s.page == page]
    return rects[:hit_preview.RECTS_MAX]


def _nearest(runs: list, words: list, tags: list) -> list:
    """Of several places a quote stands, the one level with a tag of the
    sentence: "Trip 95" is on every row of a set point list."""
    boxes = [hit_preview._by_line(words, idx) for idx in runs]
    if len(boxes) > 1 and tags:
        boxes.sort(key=lambda rs: min(abs(rs[0][1] - t[1]) for t in tags))
    return boxes


def _tag_page(conn, file_id: int, tags: tuple) -> int:
    for tag in tags:
        row = conn.execute("SELECT MIN(page) FROM kks_tags WHERE tag_norm = ? AND file_id = ?",
                           (tag, file_id)).fetchone()
        if row and row[0]:
            return row[0]
    return 0


def find(db_path: str, file_id: int, abs_path: str, page: int = 0,
         words: tuple = (), tags: tuple = ()) -> Place:
    """Where in the PDF a citation points. page is the one it names, 0 for none."""
    import fitz
    tags = tuple(kks.norm(t) for t in tags)
    quotes = [t for t in (_tokens(w) for w in words) if t]
    with closing(sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)) as conn, \
            fitz.open(abs_path) as pdf:
        count = len(pdf)
        cited = page if 1 <= page <= count else 0
        read = {}

        def words_of(no: int) -> list:
            if no not in read:
                read[no] = hit_preview._page_words(pdf[no - 1])
            return read[no]

        def place(no, rects, what):
            return Place(no, count, tuple(rects), what, page, not words_of(no))

        guess = 0           # holds the words, though not together: better than page 1
        for tokens in quotes:
            tried = [cited] if cited else []
            for no in tried:
                runs = _runs(words_of(no), tokens)
                if runs:
                    near = _tag_rects(conn, file_id, no, words_of(no), tags)
                    return place(no, _nearest(runs, words_of(no), near)[0], "words")
            for no in _pages_of(conn, file_id, tokens):
                if no in tried or not 1 <= no <= count:
                    continue
                runs = _runs(words_of(no), tokens)
                if runs:
                    near = _tag_rects(conn, file_id, no, words_of(no), tags)
                    return place(no, _nearest(runs, words_of(no), near)[0], "words")
                # A page read by OCR holds the words and cannot say where.
                if not cited and not words_of(no):
                    rects = _tag_rects(conn, file_id, no, [], tags)
                    return place(no, rects, "tags" if rects else "")
                guess = guess or no

        no = cited or guess or _tag_page(conn, file_id, tags) or 1
        no = min(max(no, 1), count)
        rects = _tag_rects(conn, file_id, no, words_of(no), tags)
        return place(no, rects, "tags" if rects else "")


def picture(abs_path: str, page: int, px_per_pt: float) -> tuple:
    """(rgb bytes, width, height, page width in points, page height) of a page,
    drawn at px_per_pt or as near as MAX_PX and MAX_DPI let it."""
    import fitz
    with fitz.open(abs_path) as pdf:
        sheet = pdf[min(max(page, 1), len(pdf)) - 1]
        w, h = sheet.rect.width, sheet.rect.height
        zoom = min(px_per_pt, MAX_DPI / 72, MAX_PX / max(w, h, 1))
        pix = sheet.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
        return pix.samples, pix.width, pix.height, w, h


def is_pdf(path: str) -> bool:
    return os.path.splitext(path)[1].lower() == ".pdf"
