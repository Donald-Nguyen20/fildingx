"""core/picture_pages.py -- what a PDF page says in a picture.

Create DB took a page for a scan by its text layer alone: under PAGE_TEXT_MIN (50)
characters it is one, from 50 on it is text. Two kinds of page hold more than that, in
a picture, and what they said there was in no search.

A picture of a page, with a little text beside it (find): the stamp of the archive it
came from, a document number and "Page 12 of 47", the title of a slide over a pasted
table. The deaerator safety valves' manual has 51 characters on every page, "E
KV602144-a 4/47 ... 2022/08/02", and what 43 of its 47 pages say was found by nobody.
Measured over the library (2026-12-26): 4,869 such pages in 653 files with a picture
over 60% of them or more, and about 3,300 with one over 50-60%, a drawing or a settings
screen pasted between the margins. Such a page is read by OCR whole when pictures cover
SHARE of it, its text layer is under TEXT_MAX characters, and LINES_MIN lines of text
are seen on it where the layer has none (unread). Seeing them reads nothing and takes
0.1 s a page; without it every photograph and slide background would be read too, half
as many pages again.

A picture pasted on a sheet that has text of its own (insets): Table 1 of the feedwater
P&ID, VP1-C-L2-P-LAB-00001 sheet C, names the bypass, balancing and drain valves of
every main valve, 58 tags, and is a picture of 258 x 248 mm on an A0 sheet with 3,103
characters of text beside it; so are the conduit tables of the embedded conduit
layouts and the load lists of the UPS panels. Only the picture is read, and only what
the layer lacks of it. Measured on 8,000 random pages (2026-12-31): 43 are sheets of A3
or larger with a picture beside their text, and of 36 read 12 held words the index
lacked, about 800 sheets of the library.

Not covered: a picture pasted on a smaller page of text. One page in six has one, about
80,000, mostly settings screens and figures among running text: some 20 hours of OCR
for few tags.

Qt-free: fitz pages in, and core/ocr_engine.py finds the lines.
"""
import hashlib

MARK = '[IMG]'          # the line in the index that opens what OCR read of a picture on a
                        # page with text of its own. Not a word: a search for "picture"
                        # would find them all
SHARE = 0.5             # of the page, covered by pictures
TEXT_MAX = 600          # characters of text layer; a page with more speaks for itself
LINES_MIN = 10          # lines of text seen where the layer has none
FIND_PX = 1200          # long side of the picture the lines are looked for in
OVER = 0.25             # of a line under words of the layer: it is the layer's own
STAMP = 0.06            # of the page's long side, both ways: a word this large is a
                        # mark across the page ("FOR REVIEW"), not what lies under it
INSET_SIDES = (113, 71)  # pt, 40 x 25 mm: a pasted picture smaller than that is a logo,
                        # a symbol, a signature
INSET_LINES = 5         # lines seen in one where the layer has none; on slides, those
                        # with fewer are photographs, logos and buttons
INSET_PX, INSET_DPI = 2400, 150     # what one is looked at in: the coarser of the two
TOUCH = 2               # pt between two pieces of one picture: exports cut them up

# Raised when these rules find more, so that an incremental build looks once more at the
# files it has looked at (picture_checks in the database).
#   1  pictures of a page
#   2  those on pages the file holds turned, measured until then as if they were not,
#      so that a picture over the whole of a slide counted for half of it or less (9 of
#      8,000 random pages, mostly training slides); pictures pasted on sheets (insets)
RULES = 2


def _pictures(page) -> list:
    """The rectangles of a page's pictures, on the page as it is shown."""
    import fitz
    if not page.get_images():               # most pages, and quick to tell
        return []
    turn = page.rotation_matrix             # they are given as the file holds the page
    rects = ((fitz.Rect(i['bbox']) * turn).normalize() & page.rect
             for i in page.get_image_info())
    return [r for r in rects if not r.is_empty]


def covered(page) -> float:
    """The share of a page its pictures cover."""
    area = page.rect.width * page.rect.height or 1
    return sum(abs(r.get_area()) for r in _pictures(page)) / area


def layer_words(page) -> list:
    """Where the words of a page's text layer stand on it as it is shown, those of a
    mark across the page left out."""
    import fitz
    turn, side = page.rotation_matrix, max(page.rect.width, page.rect.height, 1)
    words = [(fitz.Rect(word[:4]) * turn).normalize() for word in page.get_text('words')]
    return [tuple(r) for r in words if min(r.width, r.height) < STAMP * side]


def layers_own(line, words) -> bool:
    """Whether a line seen on a page is one of its layer's: words, layer_words, lie
    over a good part of it. Both in the same frame."""
    x0, y0, x1, y1 = line
    under = sum(max(0, min(x1, w[2]) - max(x0, w[0])) * max(0, min(y1, w[3]) - max(y0, w[1]))
                for w in words)
    return under >= OVER * max((x1 - x0) * (y1 - y0), 1e-6)


def _shot(page, zoom, area=None):
    """The page, or an area of it, as an RGB array."""
    import fitz
    import numpy as np
    pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), clip=area,
                          colorspace=fitz.csRGB, alpha=False)
    return np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, 3)


def _lines(image) -> list:
    """Where lines of text stand in a picture. Raises when OCR cannot run."""
    try:
        from core import ocr_engine
    except ImportError:
        import ocr_engine
    return ocr_engine.find_lines(image)


def _unread(lines, words, zoom, at=(0, 0)) -> int:
    """How many of the lines, found in a picture of the page drawn at zoom from the
    point at of it, the layer has no words for."""
    return sum(not layers_own((x0 / zoom + at[0], y0 / zoom + at[1],
                               x1 / zoom + at[0], y1 / zoom + at[1]), words)
               for x0, y0, x1, y1 in lines)


def find(pdf, layers, on_page=None) -> list:
    """The numbers of the pages to read by OCR whole. layers: {page number: text layer}
    of the pages to look at. on_page(done, of) follows along and may raise to stop. A
    page that cannot be drawn is passed over; a failure of OCR is raised, so that no
    file is taken for looked through when it was not."""
    layers = {no: t for no, t in layers.items() if len(t.strip()) < TEXT_MAX}
    out = []
    for k, no in enumerate(sorted(layers), 1):
        try:
            page = pdf[no - 1]
            zoom = FIND_PX / max(page.rect.width, page.rect.height, 1)
            seen = (_shot(page, zoom), layer_words(page)) if covered(page) >= SHARE else None
        except Exception:                   # a damaged page: its text layer stands
            seen = None
        if seen and _unread(_lines(seen[0]), seen[1], zoom) >= LINES_MIN:
            out.append(no)
        if on_page is not None:
            on_page(k, len(layers))
    return out


def _joined(rects) -> list:
    """rects with those that touch made one: a picture is often cut into tiles or
    strips, by the thousand in some drawings."""
    import cv2
    import fitz
    import numpy as np
    if len(rects) < 2:
        return list(rects)
    w = max(r.x1 for r in rects) / TOUCH
    h = max(r.y1 for r in rects) / TOUCH
    grid = np.zeros((int(h) + 2, int(w) + 2), np.uint8)
    corners = [(int(r.x0 / TOUCH), int(r.y0 / TOUCH)) for r in rects]
    for r, at in zip(rects, corners):
        cv2.rectangle(grid, at, (int(r.x1 / TOUCH), int(r.y1 / TOUCH)), 1, -1)
    _, labels = cv2.connectedComponents(grid, connectivity=8)
    whole = {}
    for r, (x, y) in zip(rects, corners):
        label = labels[y, x]
        whole[label] = whole[label] | r if label in whole else fitz.Rect(r)
    return list(whole.values())


def insets(pdf, nos, on_page=None) -> dict:
    """{page number: [(x0, y0, x1, y1)]}: the pictures pasted on the pages nos that hold
    lines of text their layer lacks, in points on the page as it is shown, from the top
    down. One that stands on several pages, a title block or the stamp of a contractor,
    is given on the first alone. on_page and failures as for find."""
    out, given, lines_of = {}, set(), {}
    for k, no in enumerate(sorted(nos), 1):
        looks = []
        try:
            page = pdf[no - 1]
            least, most = min(INSET_SIDES), max(INSET_SIDES)
            for r in _joined(_pictures(page)):
                if min(r.width, r.height) >= least and max(r.width, r.height) >= most:
                    zoom = min(INSET_DPI / 72, INSET_PX / max(r.width, r.height))
                    looks.append((r, zoom, _shot(page, zoom, r)))
            words = layer_words(page) if looks else []
        except Exception:                   # a damaged page: its text layer stands
            looks = []
        for r, zoom, image in sorted(looks, key=lambda s: (s[0].y0, s[0].x0)):
            seen = hashlib.md5(image.tobytes()).digest()
            if seen in given:
                continue
            if seen not in lines_of:
                lines_of[seen] = _lines(image)
            if _unread(lines_of[seen], words, zoom, (r.x0, r.y0)) >= INSET_LINES:
                given.add(seen)
                out.setdefault(no, []).append(tuple(r))
        if on_page is not None:
            on_page(k, len(nos))
    return out
