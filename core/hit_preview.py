"""
core/hit_preview.py -- where a search hit is on its page, as a picture.

When a result is selected, DB Search shows the spot beside the list: the part
of the page around the KKS tag or the phrase, the hit boxed in red. Measured on
an A1 P&ID, a 200-dpi crop renders in under 0.04 s, so it can follow the
selection. Qt-free: locate() finds the spots and render() returns RGB bytes,
which the tab turns into an image.

A spot comes from one of two places. A tag on a page that PaddleOCR read --
a drawing sheet, a scan -- is in the tag_boxes table Create DB writes (a
database built before it has none). A tag or a phrase on a text-layer page is
found in the PDF's own words at the moment the result is selected, so it needs
no rebuild. Anything else -- a phrase on an OCR'd page, a semantic match --
shows its page whole, unmarked.

The part of the page shown round a hit is shaped like the panel showing it
(render(room=), _crop): at least CONTEXT on each side, the same lines above
the hit, and as much more as the panel holds at the usual scale -- below the
hit, where a list's next rows are, and across when the panel is wider. A
fixed margin gave a short wide strip: on an alarm set point list it showed 6
rows in a panel with room for 16, the rest of the panel left empty.
"""
import fnmatch
import os
import sqlite3
import threading
import unicodedata
from typing import NamedTuple

try:
    from core import doc_source, fts_search, kks, text_layer
except ImportError:                  # run as a script from inside core/
    import doc_source, fts_search, kks, text_layer

PDF = ('.pdf',)
# PyMuPDF does not support two threads at once. DB Search reads a preview and
# a tag's lists (core/tag_data.py) off the UI thread, each holding this.
FITZ_LOCK = threading.Lock()
IMAGES = ('.jpg', '.jpeg', '.png', '.tif', '.tiff')

PREVIEW_DPI = 200      # a crop; a tag's letters are about 25 px tall at this
CONTEXT = (150, 100)   # pt of page shown at least either side of a hit, across and down
WHOLE_MAX_PX = 1600    # long side of a whole-page view
# A view zoomed in past those is drawn again, finer, up to these: drawings are
# OCR'd at 600 dpi at most, and 5000 px is about 70 MB once on screen.
ZOOM_MAX_DPI = 600
ZOOM_MAX_PX = 5000
SCAN_PAGES_MAX = 40    # text-layer pages read looking for the keyword
RECTS_MAX = 60         # boxes drawn on one page, for a common word
MARK = (220, 38, 38)


class Spot(NamedTuple):
    page: int          # 1-based
    rects: tuple       # ((x0, y0, x1, y1), ...) as fractions of the page as rendered
    marked: bool       # False: the page is shown whole, the hit not pinned on it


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
    with fitz.open(path) as pdf:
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


def _draw(img, rects, to_px):
    from PIL import ImageDraw
    d = ImageDraw.Draw(img)
    for r in rects:
        x0, y0, x1, y1 = to_px(r)
        d.rectangle([x0 - 5, y0 - 5, x1 + 5, y1 + 5], outline=MARK, width=3)


def _crop(box, context, bounds, room=None, unit: float = 1.0) -> tuple:
    """The part of the page shown round box, (x0, y0, x1, y1) in page units:
    context more on each side, across and down, cut at the page's edge.

    Given room, the (width, height) in pixels of the panel it is shown in, at
    unit pixels to a page unit, it is shaped like the panel and fills it at
    that scale: as wide as the panel when that is wider than the context, and
    as tall as the panel then holds -- shown smaller when the context is the
    wider, so taller still. The lines above box are the same; the rest goes
    below it. It is moved rather than cut at the page's edge, so the panel
    stays filled. bounds is the page, (x0, y0, x1, y1)."""
    x0, y0, x1, y1 = box
    bx0, by0, bx1, by1 = bounds
    across, down = context
    if not room or min(room) <= 0:
        return (max(bx0, x0 - across), max(by0, y0 - down),
                min(bx1, x1 + across), min(by1, y1 + down))
    room_w, room_h = room
    w = min(max(x1 - x0 + 2 * across, room_w / unit), bx1 - bx0)
    shown = min(1.0, room_w / (w * unit))
    h = min(max(y1 - y0 + 2 * down, room_h / (unit * shown)), by1 - by0)
    left = min(max((x0 + x1) / 2 - w / 2, bx0), bx1 - w)
    top = min(max(y0 - down, by0), by1 - h)
    return (left, top, left + w, top + h)


def _long_side(room) -> int:
    """The longest side a picture is drawn at: a whole page's, or the panel's
    when a crop is shaped like a panel larger than that, so it still fills it."""
    return max(WHOLE_MAX_PX, *room) if room and min(room) > 0 else WHOLE_MAX_PX


def render(abs_path: str, spot: Spot, whole: bool = False, scale: float = 1.0,
           room=None) -> tuple:
    """(rgb bytes, width, height) of the spot: the page around its first box,
    every box on it drawn in red -- or the whole page, for whole=True or a spot
    with nothing pinned. room, the (width, height) in pixels of the panel the
    picture is shown in, shapes the part round the box like it (_crop); the
    same room draws the same part. scale > 1 draws it that much finer, for a
    zoomed-in view, within ZOOM_MAX_DPI and ZOOM_MAX_PX; an image file is never
    drawn finer than its own pixels."""
    from PIL import Image
    ext = os.path.splitext(abs_path)[1].lower()
    if ext in PDF:
        import fitz
        with fitz.open(abs_path) as pdf:
            page = pdf[min(max(spot.page, 1), len(pdf)) - 1]
            R = page.rect
            pts = [(r[0] * R.width, r[1] * R.height, r[2] * R.width, r[3] * R.height)
                   for r in spot.rects]
            if whole or not pts:
                clip, longest = fitz.Rect(R), WHOLE_MAX_PX
            else:
                # & R: MuPDF's own rounding, so a crop without room is drawn
                # to the pixel as before
                clip = fitz.Rect(_crop(pts[0], CONTEXT, tuple(R), room, PREVIEW_DPI / 72)) & R
                longest = _long_side(room)
            side = max(clip.width, clip.height, 1)
            zoom = min(PREVIEW_DPI / 72, longest / side)
            if scale > 1:
                zoom = min(zoom * scale, ZOOM_MAX_DPI / 72, ZOOM_MAX_PX / side)
            pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), clip=clip, alpha=False)
            img = Image.frombytes('RGB', (pix.width, pix.height), pix.samples)
            _draw(img, pts, lambda r: ((r[0] - clip.x0) * zoom, (r[1] - clip.y0) * zoom,
                                       (r[2] - clip.x0) * zoom, (r[3] - clip.y0) * zoom))
    else:
        with Image.open(abs_path) as src:
            try:
                src.seek(max(spot.page, 1) - 1)
            except EOFError:
                src.seek(0)
            dpi = float((src.info.get('dpi') or (200, 200))[0] or 200)
            page = src.convert('RGB')
        W, H = page.size
        px = [(r[0] * W, r[1] * H, r[2] * W, r[3] * H) for r in spot.rects]
        if whole or not px:
            left, top, longest = 0, 0, WHOLE_MAX_PX
        else:
            context = (CONTEXT[0] * dpi / 72, CONTEXT[1] * dpi / 72)
            x0, y0, x1, y1 = _crop(px[0], context, (0, 0, W, H), room)
            left, top, longest = int(x0), int(y0), _long_side(room)
            page = page.crop((left, top, int(x1), int(y1)))
        _draw(page, px, lambda r: (r[0] - left, r[1] - top, r[2] - left, r[3] - top))
        side = max(page.size)
        fit = min(1.0, longest / side * max(scale, 1.0), ZOOM_MAX_PX / side)
        img = page.resize((max(1, int(page.width * fit)), max(1, int(page.height * fit))),
                          Image.LANCZOS) if fit < 1 else page
    return img.tobytes(), img.width, img.height
