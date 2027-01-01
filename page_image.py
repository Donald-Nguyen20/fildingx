"""page_image.py — one page of a document in the DB, as a picture the agent can look at.

Companion to db_query.py. That one hands the agent a document's text, which for
a drawing or a scan is what OCR made of it -- and OCR keeps the words and loses
the drawing: symbols, lines, which value sits beside which tag, half of a table
that came out garbled. This one renders the page itself to a PNG, and the agent
opens the PNG with its Read tool.

Usage:
    python page_image.py "<db path>" <file id | doc_number | file name> <page> [tile]
    python page_image.py --file "<pdf or picture>" <page> [tile]

    tile  "RxC:n" -- the page cut into R rows and C columns, piece n, counted
          left to right, top to bottom. "2x2:1" is the top-left quarter.
          Or "x0,y0,x1,y1" -- a part of the page by its corners, as fractions of
          its width and height: "0,0.5,1,1" is the lower half. With marks
          after it -- "x,y;x,y", fractions of the part shown -- numbered points
          are drawn on it, so the agent sees where its labels will land. "@90"
          after the corners turns the part clockwise ("0,0,1,1@90"), for a
          drawing that lies on its side; marks are then of the turned picture.

The --file form takes a file directly: one the user attached to the question,
which need not be in any DB. Without it, an attached drawing could only be read
whole, at a size where its print is lost, and the agent took to writing its own
render scripts -- one turn per attempt, until a question ran out of turns.

A part of a page the DB has tag places for (tag_boxes) comes with "tags": each
KKS tag that stands on the picture and where, as fractions of it. Small print was
misread off a P&ID: a tank read as 10XAQ20BB001, the label next to it, which the
DB places as 10XAV20BB001.

Prints one JSON object: {"image": "<png path>", "page": .., "pages": .., ...}.
Failures are {"error": ...} with a non-zero exit, as db_query and logic_query do.

Read-only: the database opens with mode=ro and the document is only read. The
picture goes to paths.DATABRAIN_SCRATCH, the one folder the agent's Read gate
opens to it.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from core.build_files import fs_path                        # noqa: E402
from paths import DATABRAIN_SCRATCH                          # noqa: E402

# Long side of the picture, in pixels. Kept near what the model is shown of an
# image: a bigger render is scaled down before the model sees it and buys only
# upload time. Small print on a large sheet is reached with a tile instead.
LONG_SIDE = 1600
# A tile of a small page would otherwise be blown up past anything the scan or
# the vector drawing holds; 600 dpi is where Create DB's own OCR stops.
MAX_DPI = 600
MAX_GRID = 6                # the agent asks for 6x6 on a crowded P&ID; at 4 each such call was lost
PDF = (".pdf",)
IMAGES = (".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".gif", ".webp")
_TILE_RE = re.compile(r"^(\d)x(\d):(\d{1,2})$")
_TURN_RE = re.compile(r"^(.*,.*)@(90|180|270)$")
MIN_PART = 0.02             # of the page's width or height, the least a part may be
TAGS_MAX = 80               # listed with a picture: more say little of where each one is


class Failure(Exception):
    """A reason to give the agent instead of a picture."""

    def __init__(self, message: str, **extra):
        super().__init__(message)
        self.payload = {"error": message, **extra}


def _numbers(text: str, count: int, what: str) -> list[float]:
    try:
        out = [float(v) for v in text.split(",")]
    except ValueError:
        out = []
    if len(out) != count or not all(0 <= v <= 1 for v in out):
        raise Failure("%s takes %d numbers from 0 to 1, not %r." % (what, count, text))
    return out


def _tile(spec: str | None):
    """What of the page to show: (rows, cols, n) from "RxC:n", (x0, y0, x1, y1)
    from "x0,y0,x1,y1", or None for the whole page."""
    if not spec:
        return None
    if _TURN_RE.match(spec):
        spec = _TURN_RE.match(spec).group(1)
    if "," in spec:
        x0, y0, x1, y1 = _numbers(spec, 4, "A part of the page")
        if x1 - x0 < MIN_PART or y1 - y0 < MIN_PART:
            raise Failure("A part of the page is x0,y0,x1,y1: left, top, right, bottom.")
        return x0, y0, x1, y1
    m = _TILE_RE.match(spec.strip().lower())
    if not m:
        raise Failure('Tile must look like "2x2:1" -- rows x columns : piece.')
    rows, cols, n = (int(g) for g in m.groups())
    if not (1 <= rows <= MAX_GRID and 1 <= cols <= MAX_GRID):
        raise Failure("A tile grid goes up to %dx%d." % (MAX_GRID, MAX_GRID))
    if not 1 <= n <= rows * cols:
        raise Failure("A %dx%d grid has pieces 1 to %d." % (rows, cols, rows * cols))
    return rows, cols, n


def _piece(width: float, height: float, tile):
    """(x0, y0, x1, y1) of the tile within a width x height page."""
    if tile is None:
        return 0.0, 0.0, width, height
    if len(tile) == 4:
        return tile[0] * width, tile[1] * height, tile[2] * width, tile[3] * height
    rows, cols, n = tile
    r, c = divmod(n - 1, cols)
    w, h = width / cols, height / rows
    return c * w, r * h, (c + 1) * w, (r + 1) * h


def _fractions(tile) -> tuple:
    """(x0, y0, x1, y1) of the tile as fractions of the page."""
    return _piece(1.0, 1.0, tile)


def _tags_on(db: str, fid: int, page: int, tile, turn: int) -> list:
    """[(tag, x, y)] of the tags the DB places on the part shown, top to bottom,
    x and y of each one's middle as fractions of the picture."""
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        rows = conn.execute("SELECT DISTINCT tag_norm, (x0 + x1) / 2, (y0 + y1) / 2 FROM tag_boxes "
                            "WHERE file_id = ? AND page = ? AND length(tag_norm) >= 12",
                            (fid, page)).fetchall()
    except sqlite3.OperationalError:            # a DB from before tag_boxes
        return []
    finally:
        conn.close()
    x0, y0, x1, y1 = _fractions(tile)
    out = []
    for tag, x, y in rows:
        if x0 <= x <= x1 and y0 <= y <= y1:
            x, y = (x - x0) / (x1 - x0), (y - y0) / (y1 - y0)
            x, y = {90: (1 - y, x), 180: (1 - x, 1 - y), 270: (y, 1 - x)}.get(turn, (x, y))
            out.append((tag, round(x, 2), round(y, 2)))
    return sorted(out, key=lambda t: (t[2], t[1]))


def _with_tags(result: dict, db: str, fid: int, page: int, tile_spec: str | None) -> dict:
    """The picture's JSON with the tags that stand on it. A whole sheet is only
    told how many: its print is too small to match them to."""
    turn = _TURN_RE.match(tile_spec or "")
    tags = _tags_on(db, fid, page, _tile(tile_spec), int(turn.group(2)) if turn else 0)
    if not tags:
        return result
    if tile_spec is None or len(tags) > TAGS_MAX:
        result["tags_placed"] = len(tags)
        result["next"] += " A smaller part comes with the tags the DB places on it."
    else:
        result["tags"] = " | ".join(f"{t} {x:.2f},{y:.2f}" for t, x, y in tags)
        result["tags_note"] = ("Each tag the DB places on this picture, with x,y from its top "
                               "left corner. Take a tag's spelling from here, not from the print. "
                               "A label that is not listed was not read: it may still be there.")
    return result


def _resolve(db: str, doc: str) -> tuple[int, str, str]:
    """(file id, name, path on disk) of the one file `doc` names."""
    if not os.path.isfile(db):
        raise Failure("No database at %s" % db)
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        cur = conn.cursor()
        row = cur.execute("SELECT path FROM files WHERE name='BASE_PATH'").fetchone()
        base = (row[0] or "") if row else ""
        if doc.strip().isdigit():
            rows = cur.execute(
                "SELECT id, name, path FROM files WHERE id=? AND name!='BASE_PATH'",
                (int(doc),)).fetchall()
        else:
            try:
                rows = cur.execute(
                    "SELECT id, name, path FROM files WHERE (doc_number=? OR name=?)"
                    " AND name!='BASE_PATH' LIMIT 20", (doc, doc)).fetchall()
            except sqlite3.OperationalError:        # a DB without doc_number
                rows = cur.execute(
                    "SELECT id, name, path FROM files WHERE name=?"
                    " AND name!='BASE_PATH' LIMIT 20", (doc,)).fetchall()
    finally:
        conn.close()
    if not rows:
        raise Failure("No file in the DB is %r. Pass files.id, doc_number or the "
                      "file name exactly as stored." % doc)
    if len(rows) > 1:
        # Several revisions of one drawing share its number. Picking one would
        # put a superseded sheet in front of the agent without it knowing.
        raise Failure("%d files match %r -- pass the id of the one you mean."
                      % (len(rows), doc),
                      candidates=[{"id": i, "name": n, "path": p} for i, n, p in rows])
    fid, name, rel = rows[0]
    path = fs_path(rel if os.path.isabs(rel or "") else os.path.join(base, rel or ""))
    if not os.path.isfile(path):
        raise Failure("The file is listed in the DB but is not on this machine: %s"
                      % path, file_id=fid)
    return fid, name, path


def _render_pdf(path: str, page: int, tile, out: str) -> tuple[int, int, int]:
    import fitz
    with fitz.open(path) as pdf:
        pages = len(pdf)
        if not 1 <= page <= pages:
            raise Failure("Page %d is outside this document (1-%d)." % (page, pages),
                          pages=pages)
        pg = pdf[page - 1]
        R = pg.rect                         # a clip is in the rotated, visible frame
        x0, y0, x1, y1 = _piece(R.width, R.height, tile)
        clip = fitz.Rect(R.x0 + x0, R.y0 + y0, R.x0 + x1, R.y0 + y1)
        zoom = min(LONG_SIDE / max(clip.width, clip.height, 1), MAX_DPI / 72)
        pix = pg.get_pixmap(matrix=fitz.Matrix(zoom, zoom), clip=clip, alpha=False)
        pix.save(out)
        return pages, pix.width, pix.height


def _render_image(path: str, page: int, tile, out: str) -> tuple[int, int, int]:
    from PIL import Image
    with Image.open(path) as src:
        pages = getattr(src, "n_frames", 1) or 1
        if not 1 <= page <= pages:
            raise Failure("Page %d is outside this file (1-%d)." % (page, pages),
                          pages=pages)
        src.seek(page - 1)
        img = src.convert("RGB")
    x0, y0, x1, y1 = (int(round(v)) for v in _piece(img.width, img.height, tile))
    img = img.crop((x0, y0, x1, y1))
    side = max(img.size)
    if side > LONG_SIDE:
        fit = LONG_SIDE / side
        img = img.resize((max(1, int(img.width * fit)), max(1, int(img.height * fit))),
                         Image.Resampling.LANCZOS)
    img.save(out, "PNG")
    return pages, img.width, img.height


def _draw_marks(path: str, marks: str) -> int:
    """Number the points of "x,y;x,y" on a picture. Returns how many."""
    from PIL import Image, ImageDraw, ImageFont
    points = [_numbers(m, 2, "A mark") for m in marks.split(";") if m.strip()]
    with Image.open(path) as src:
        img = src.convert("RGB")
    draw, r = ImageDraw.Draw(img), max(10, max(img.size) // 90)
    font = ImageFont.load_default(size=int(r * 1.3))
    for n, (fx, fy) in enumerate(points, 1):
        x, y = fx * img.width, fy * img.height
        draw.ellipse((x - 3, y - 3, x + 3, y + 3), fill="red")
        # The number beside the point: over it, it would hide what it marks.
        cx = x + 2.2 * r if x < img.width - 4 * r else x - 2.2 * r
        cy = y - 2.2 * r if y > 4 * r else y + 2.2 * r
        draw.line((x, y, cx, cy), fill="red", width=2)
        draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill="white", outline="red", width=2)
        draw.text((cx, cy), str(n), fill="red", font=font, anchor="mm")
    img.save(path, "PNG")
    return len(points)


def _page_no(page: str) -> int:
    try:
        return int(page)
    except ValueError:
        raise Failure("The page must be a number, counted from 1.")


def _picture(path: str, name: str, page_no: int, tile_spec: str | None,
             stem: str, ident: dict, instead: str, marks: str | None = None) -> dict:
    """Render one page of `path` into the scratch folder and describe it."""
    tile = _tile(tile_spec)
    ext = os.path.splitext(path)[1].lower()
    if ext not in PDF + IMAGES:
        raise Failure("%s is a %s file: it has no page to show. %s"
                      % (name, ext or "extension-less", instead), **ident)

    folder = os.path.join(DATABRAIN_SCRATCH, "pages")
    os.makedirs(folder, exist_ok=True)
    suffix = ""
    if tile and len(tile) == 3:
        suffix = "_%dx%d-%d" % tile
    elif tile:
        suffix = "_" + hashlib.sha1(f"{tile_spec} {marks}".encode()).hexdigest()[:8]
    out = os.path.join(folder, "%s_p%d%s.png" % (stem, page_no, suffix))
    render = _render_pdf if ext in PDF else _render_image
    pages, w, h = render(path, page_no, tile, out)
    turn = _TURN_RE.match(tile_spec or "")
    if turn:
        from PIL import Image
        with Image.open(out) as src:
            img = src.rotate(-int(turn.group(2)), expand=True)
        img.save(out, "PNG")
        w, h = img.size
    if marks:
        _draw_marks(out, marks)

    result = {"image": out, **ident, "doc": name, "page": page_no,
              "pages": pages, "tile": tile_spec or None, "size": [w, h]}
    if tile is None:
        result["next"] = ("Open the image with the Read tool. If its print is too "
                          "small to read, re-run with a tile: 2x2:1 to 2x2:4, or "
                          "3x3:1 to 3x3:9, left to right, top to bottom.")
    else:
        result["next"] = "Open the image with the Read tool."
    return result


def page_image(db: str, doc: str, page: str, tile_spec: str | None = None,
               marks: str | None = None) -> dict:
    """A page of a document the DB lists."""
    page_no = _page_no(page)
    _tile(tile_spec)                        # a bad tile fails before the DB is opened
    fid, name, path = _resolve(db, doc)
    result = _picture(path, name, page_no, tile_spec, "f%d" % fid, {"file_id": fid},
                      "Read its text from chunks instead.", marks)
    return _with_tags(result, db, fid, page_no, tile_spec)


def page_image_file(path: str, page: str, tile_spec: str | None = None,
                    marks: str | None = None) -> dict:
    """A page of a file named directly -- an attachment, in or out of any DB."""
    page_no = _page_no(page)
    _tile(tile_spec)
    path = os.path.abspath(path)
    if not os.path.isfile(path):
        raise Failure("No file at %s" % path)
    # Named after the path and its modification time, so two attachments that
    # share a file name do not overwrite each other's pictures.
    key = path.lower() + str(os.path.getmtime(path))
    stem = "a" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:10]
    return _picture(path, os.path.basename(path), page_no, tile_spec, stem,
                    {"file": path}, "Open it with the Read tool instead.", marks)


def main() -> None:
    # File names come out of the plant's document tree, not out of this
    # program; one accented character must not end the command in a traceback.
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    args = sys.argv[1:]
    direct = bool(args) and args[0] == "--file"
    if len(args) < 3:
        _emit({"error": "Usage: page_image.py <db path> <file id | doc_number | "
                        "file name> <page> [RxC:n | x0,y0,x1,y1[@90] [marks]]   or   "
                        "page_image.py --file <pdf or picture> <page> [...]"}, 1)
    try:
        if direct:
            _emit(page_image_file(*args[1:5]), 0)
        else:
            _emit(page_image(*args[:5]), 0)
    except Failure as e:
        _emit(e.payload, 1)
    except Exception as e:                       # noqa: BLE001 -- report, don't crash
        _emit({"error": "%s: %s" % (type(e).__name__, e)}, 1)


def _emit(payload: dict, code: int) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    sys.exit(code)


if __name__ == "__main__":
    main()
