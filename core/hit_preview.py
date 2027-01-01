"""
core/hit_preview.py -- where a search hit is on its page, and the page as a picture.

DB Search opens a result on the place that was found, framed in red
(ui/hit_viewer.py). Qt-free: locate() finds the spots and picture() returns the
page, or the part of it in view, as RGB bytes; Data Brain's cited pages
(core/cited_place.py) are drawn by it too.

A spot comes from one of two places. A tag on a page that PaddleOCR read --
a drawing sheet, a scan -- is in the tag_boxes table Create DB writes (a
database built before it has none). A tag or a phrase on a text-layer page is
found in the PDF's own words at the moment the result is opened, so it needs
no rebuild. Anything else -- a phrase on an OCR'd page, a semantic match --
shows its page unmarked.
"""
import fnmatch
import math
import os
import sqlite3
import threading
import unicodedata
from typing import NamedTuple

try:
    from core import doc_source, fts_search, kks, text_layer
    from core.build_files import fs_path
except ImportError:                  # run as a script from inside core/
    import doc_source, fts_search, kks, text_layer
    from build_files import fs_path

PDF = ('.pdf',)
# PyMuPDF does not support two threads at once. DB Search draws a page and reads
# a tag's lists (core/tag_data.py) off the UI thread, each holding this.
FITZ_LOCK = threading.Lock()
IMAGES = ('.jpg', '.jpeg', '.png', '.tif', '.tiff')

MAX_PX = 5000          # long side of a picture; about 70 MB on screen
WHOLE_DPI = 200        # a page shown among text, boxes drawn on it, and its long side
WHOLE_MAX_PX = 1600
SCAN_PAGES_MAX = 40    # text-layer pages read looking for the keyword
RECTS_MAX = 60         # boxes drawn on one page, for a common word
MARK = (220, 38, 38)


class Spot(NamedTuple):
    page: int          # 1-based
    rects: tuple       # ((x0, y0, x1, y1), ...) as fractions of the page as rendered
    marked: bool       # False: the page is shown whole, the hit not pinned on it


class Picture(NamedTuple):
    """A page, or the part of one, as drawn."""
    data: bytes        # RGB
    w: int
    h: int
    page: int          # 1-based
    pages: int         # in the file
    size: tuple        # (width, height) of the page in points
    part: tuple        # (x0, y0, x1, y1) of it that was drawn, in points


def _fold(text: str) -> str:
    """Lower case without accents, as the FTS index compares words."""
    text = unicodedata.normalize('NFKD', text.casefold())
    return ''.join(c for c in text if not unicodedata.combining(c))


def _union(rects):
    return (min(r[0] for r in rects), min(r[1] for r in rects),
            max(r[2] for r in rects), max(r[3] for r in rects))


def _covers(a, b) -> bool:
    """True when rectangle b lies mostly inside a."""
    w = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    h = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    area = max((b[2] - b[0]) * (b[3] - b[1]), 1e-12)
    return w * h / area > 0.6


def _box_spots(conn, file_id: int, globs: list) -> list:
    """Spots for a KKS tag from tag_boxes: one per place, a system label inside
    a full tag's box folded into it."""
    if not globs or not conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'tag_boxes'").fetchone():
        return []
    rows = conn.execute(
        "SELECT page, x0, y0, x1, y1 FROM tag_boxes WHERE file_id = ? AND ("
        + " OR ".join(["tag_norm GLOB ?"] * len(globs)) + ") ORDER BY page, y0, x0",
        (file_id, *globs)).fetchall()
    kept = []
    # Largest first, so a full tag's box swallows the system label inside it.
    for page, *r in sorted(rows, key=lambda r: -(r[3] - r[1]) * (r[4] - r[2])):
        if not any(p == page and _covers(k, r) for p, k in kept):
            kept.append((page, tuple(r)))
    kept.sort(key=lambda s: (s[0], s[1][1], s[1][0]))
    return [Spot(page, (r,), True) for page, r in kept]


def _page_words(page):
    """The page's words in reading order: (rect as fractions, folded tokens,
    line key). Text coordinates are of the unrotated page; the rotation matrix
    puts them where the rendered page shows them. A damaged text layer is decoded
    as the build decodes it (text_layer), or its hits would not be found here."""
    import fitz
    mat, w, h = page.rotation_matrix, page.rect.width, page.rect.height
    out = []
    for x0, y0, x1, y1, word, block, line, _n in text_layer.words(page):
        r = fitz.Rect(x0, y0, x1, y1) * mat
        out.append(((r.x0 / w, r.y0 / h, r.x1 / w, r.y1 / h),
                    [_fold(t) for t in fts_search.words(word)], (block, line), word))
    return out


def _by_line(words, idx) -> tuple:
    """The rectangles of words[idx], one per line they run over."""
    lines = {}
    for i in idx:
        lines.setdefault(words[i][2], []).append(words[i][0])
    return tuple(_union(rs) for rs in lines.values())


def _find_terms(words, terms) -> list:
    """For each occurrence of a term -- a run of tokens, the last a prefix --
    the indexes of the words it covers."""
    stream = [(i, t) for i, w in enumerate(words) for t in w[1]]
    found = []
    for term in terms:
        n = len(term)
        for s in range(len(stream) - n + 1):
            toks = [stream[s + k][1] for k in range(n)]
            if toks[:-1] == term[:-1] and toks[-1].startswith(term[-1]):
                found.append(sorted({stream[s + k][0] for k in range(n)}))
    return found


def _tag_hits(words, globs) -> list:
    """Word indexes of every KKS tag on the page that globs stand for, read
    line by line however the tag is spaced or misread."""
    found, lines = [], {}
    for i, w in enumerate(words):
        lines.setdefault(w[2], []).append(i)
    for idx in lines.values():
        text, starts = '', []
        for i in idx:
            starts.append(len(text) + (1 if text else 0))
            text += (' ' if text else '') + words[i][3]
        fixed = kks.fix_ocr_text(text)
        scan = fixed if len(fixed) == len(text) else text
        for m in kks.KKS_RE.finditer(scan):
            if any(fnmatch.fnmatchcase(kks.norm(m.group(0)), g) for g in globs):
                found.append([i for i, s in zip(idx, starts)
                              if s < m.end() and s + len(words[i][3]) > m.start()])
    return found


def _text_spots(path: str, query: str, globs: list, loose: bool, pages: list) -> list:
    """Spots read from a PDF's text layer on the given pages: one per
    occurrence of the tag or phrase; for a loose hit, one per page with every
    term marked."""
    import fitz
    terms = []
    if loose:
        terms = [[_fold(t) for t in fts_search.words(part)] for part in query.split()]
    elif not globs:
        terms = [[_fold(t) for t in fts_search.words(query)]]
    terms = [t for t in terms if t]
    if not terms and not globs:
        return []
    spots = []
    with fitz.open(fs_path(path)) as pdf:
        for no in pages[:SCAN_PAGES_MAX]:
            if not 1 <= no <= len(pdf):
                continue
            words = _page_words(pdf[no - 1])
            hits = _tag_hits(words, globs) if globs else _find_terms(words, terms)
            if loose and hits:
                rects = [r for idx in hits for r in _by_line(words, idx)][:RECTS_MAX]
                spots.append(Spot(no, tuple(rects), True))
            else:
                spots += [Spot(no, _by_line(words, idx), True) for idx in hits[:RECTS_MAX]]
    return spots


def locate(db_path: str, abs_path: str, rel_path: str, query: str,
           pages_text: str, loose: bool = False) -> list:
    """The spots to show for one search hit, in page order -- never empty for
    a file that can be shown: with nothing pinned, its first page with the
    keyword (or page 1) comes back whole. [] for a type with no preview."""
    ext = os.path.splitext(abs_path)[1].lower()
    if ext not in PDF + IMAGES:
        return []
    globs = kks.search_globs(query)
    pages = sorted(doc_source.page_set(pages_text))
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        row = conn.execute("SELECT id FROM files WHERE path = ?", (rel_path,)).fetchone()
        spots = _box_spots(conn, row[0], globs) if row else []
        # A signal tag (...XQ01) is held in the page text, but on a drawing its
        # box is stored under the equipment tag (...AA501). With no box of its
        # own, mark that one -- it is where the instrument sits on the sheet.
        if row and not spots:
            spots = _box_spots(conn, row[0], kks.base_globs(query))
    finally:
        conn.close()
    if ext in PDF:
        seen = {s.page for s in spots}
        # A tag read by OCR is already placed; its page's text layer may hold it too.
        spots += _text_spots(abs_path, query, globs, loose,
                             [p for p in pages if p not in seen])
        spots.sort(key=lambda s: s.page)
    return spots or [Spot(pages[0] if pages else 1, (), False)]


def absolute_path(db_path: str, rel_path: str):
    """Where a file of the database is on disk -- its BASE_PATH joined to the path
    stored for the file -- or None when the database has no BASE_PATH."""
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        row = conn.execute("SELECT path FROM files WHERE name = 'BASE_PATH'").fetchone()
    finally:
        conn.close()
    return os.path.join(row[0], rel_path) if row else None


def picture(abs_path: str, page: int, scale, part: tuple = None) -> Picture:
    """A page of a PDF or a picture file, or only the part (x0, y0, x1, y1) of it, in
    points. scale(size) gives the pixels to a point to draw it at, size being the
    (width, height) of the page in points; the longer side is kept within MAX_PX,
    and a picture file is never drawn finer than its own pixels. An A1 sheet takes
    0.1 to 0.8 s, a part of it that fills a window 0.01 to 0.5."""
    if os.path.splitext(abs_path)[1].lower() in IMAGES:
        return _file_picture(abs_path, page, scale, part)
    import fitz
    with fitz.open(fs_path(abs_path)) as pdf:
        no = min(max(page, 1), len(pdf))
        sheet = pdf[no - 1]
        size = sheet.rect.width, sheet.rect.height
        clip = fitz.Rect(part) & sheet.rect if part else sheet.rect
        zoom = min(scale(size), MAX_PX / max(clip.width, clip.height, 1))
        pix = sheet.get_pixmap(matrix=fitz.Matrix(zoom, zoom), clip=clip, alpha=False)
        # Whole pixels are drawn, so a little more of the page than was asked for.
        drawn = pix.x, pix.y, pix.x + pix.width, pix.y + pix.height
        return Picture(pix.samples, pix.width, pix.height, no, len(pdf), size,
                       tuple(v / zoom for v in drawn))


def _file_picture(abs_path: str, page: int, scale, part) -> Picture:
    """picture() of a .png, .jpg or .tif, by PIL: the OCR read it so. MuPDF turns a
    photograph the way its camera was held, and the places found would be off."""
    from PIL import Image
    with Image.open(fs_path(abs_path)) as src:
        pages = getattr(src, "n_frames", 1)
        no = min(max(page, 1), pages)
        src.seek(no - 1)
        own = float((src.info.get("dpi") or (200, 200))[0] or 200) / 72     # pixels to a point
        frame = src.convert("RGB")
    size = frame.width / own, frame.height / own
    if part:
        x0, y0, x1, y1 = (v * own for v in part)
        left, top = max(0, int(x0)), max(0, int(y0))
        box = left, top, max(left + 1, min(frame.width, math.ceil(x1))), \
            max(top + 1, min(frame.height, math.ceil(y1)))
        frame = frame.crop(box)
    else:
        box = 0, 0, frame.width, frame.height
    fit = min(1.0, scale(size) / own, MAX_PX / max(frame.size))
    if fit < 1:
        frame = frame.resize((max(1, round(frame.width * fit)), max(1, round(frame.height * fit))),
                             Image.LANCZOS)
    return Picture(frame.tobytes(), frame.width, frame.height, no, pages, size,
                   tuple(v / own for v in box))


def render(abs_path: str, spot: Spot) -> tuple:
    """(rgb bytes, width, height) of a spot's whole page with its boxes drawn on it, for
    a picture small enough to stand among text (core/tag_sheets.py)."""
    from PIL import Image, ImageDraw
    shown = picture(abs_path, spot.page,
                    lambda size: min(WHOLE_DPI / 72, WHOLE_MAX_PX / max(*size, 1)))
    img = Image.frombytes("RGB", (shown.w, shown.h), shown.data)
    draw, zoom = ImageDraw.Draw(img), shown.w / (shown.part[2] - shown.part[0])
    width, height = (v * zoom for v in shown.size)
    for x0, y0, x1, y1 in spot.rects:
        draw.rectangle([x0 * width - 5, y0 * height - 5, x1 * width + 5, y1 * height + 5],
                       outline=MARK, width=3)
    return img.tobytes(), img.width, img.height
