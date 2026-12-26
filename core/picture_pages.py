"""core/picture_pages.py -- the PDF pages that are a picture of a page.

Create DB took a page for a scan by its text layer alone: under PAGE_TEXT_MIN (50)
characters it is one, from 50 on it is text. But a scan often carries more than that:
the stamp of the archive it came from, a document number and "Page 12 of 47", the
title of a slide over a pasted table. The deaerator safety valves' manual has 51
characters on every page, "E KV602144-a 4/47 ... 2022/08/02", and what 43 of its 47
pages say was in no search. Measured over the library (2026-12-26): 4,869 such pages in
653 files with a picture over 60% of them or more, and about 3,300 with one over 50-60%,
a drawing or a settings screen pasted between the margins.

A page is read by OCR for this reason when pictures cover SHARE of it, its text layer
is under TEXT_MAX characters, and LINES_MIN lines of text are seen on it where the
layer has none (unread). Seeing them reads nothing and takes 0.1 s a page; without it
every photograph and slide background would be read too, half as many pages again.

Not covered: pictures that take up less of a page. About 15,000 pages have some over
30-50% of them, two in three with text in it, mostly figures among running text.

Qt-free: fitz pages in, and core/ocr_engine.py finds the lines.
"""
SHARE = 0.5             # of the page, covered by pictures
TEXT_MAX = 600          # characters of text layer; a page with more speaks for itself
LINES_MIN = 10          # lines of text seen where the layer has none
FIND_PX = 1200          # long side of the picture the lines are looked for in
OVER = 0.25             # of a line under words of the layer: it is the layer's own
MARK = 0.06             # of the page's long side, both ways: a word this large is a
                        # mark across the page ("FOR REVIEW"), not what lies under it

# Raised when these rules find more, so that an incremental build looks once more at the
# files it has looked at (picture_checks in the database).
RULES = 1


def covered(page) -> float:
    """The share of a page its pictures cover."""
    import fitz
    if not page.get_images():               # most pages, and quick to tell
        return 0.0
    area = page.rect.width * page.rect.height or 1
    return sum(abs((fitz.Rect(i['bbox']) & page.rect).get_area())
               for i in page.get_image_info()) / area


def _seen(page) -> tuple:
    """(a small picture of the page as an RGB array, the rectangles of its text
    layer's words on it)."""
    import fitz
    import numpy as np
    side = max(page.rect.width, page.rect.height, 1)
    zoom = FIND_PX / side
    pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), colorspace=fitz.csRGB, alpha=False)
    words = []
    for word in page.get_text('words'):
        r = (fitz.Rect(word[:4]) * page.rotation_matrix).normalize()
        if min(r.width, r.height) < MARK * side:
            words.append(tuple(v * zoom for v in r))
    return np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, 3), words


def unread(image, words) -> int:
    """How many lines of text are seen in a page's picture where its layer has none
    (_seen). Raises when OCR cannot run."""
    try:
        from core import ocr_engine
    except ImportError:
        import ocr_engine

    def layers_own(x0, y0, x1, y1):
        under = sum(max(0, min(x1, w[2]) - max(x0, w[0])) * max(0, min(y1, w[3]) - max(y0, w[1]))
                    for w in words)
        return under >= OVER * max((x1 - x0) * (y1 - y0), 1)
    return sum(not layers_own(*line) for line in ocr_engine.find_lines(image))


def find(pdf, layers, on_page=None) -> list:
    """The numbers of the pages to read by OCR. layers: {page number: text layer} of
    the pages to look at. on_page(done, of) follows along and may raise to stop. A page
    that cannot be drawn is passed over; a failure of OCR is raised, so that no file is
    taken for looked through when it was not."""
    layers = {no: t for no, t in layers.items() if len(t.strip()) < TEXT_MAX}
    out = []
    for k, no in enumerate(sorted(layers), 1):
        try:
            page = pdf[no - 1]
            seen = _seen(page) if covered(page) >= SHARE else None
        except Exception:                   # a damaged page: its text layer stands
            seen = None
        if seen and unread(*seen) >= LINES_MIN:
            out.append(no)
        if on_page is not None:
            on_page(k, len(layers))
    return out
