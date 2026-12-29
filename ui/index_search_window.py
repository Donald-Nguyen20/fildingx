"""
ui/index_search_window.py — the DB Search tab: search a database built by Create DB.

It reads the core/create_index_v3.py schema -- files, chunks with the pages
they sit on, doc_revisions and kks_tags -- and always opens it read-only. A
database without those tables (one from the old create_index2.1, or from
Create DB before pages, revisions and KKS tags were indexed) is not searched
in part: the tab says it needs rebuilding and offers to drop it from the list.

Selecting a result shows, beside the list, the part of its page where the
keyword is, boxed in red (core/hit_preview.py), drawn off the UI thread and
shaped like the panel so it fills it; a resize draws it again to the new
shape once it stops. Ctrl+wheel zooms it about the mouse, and draws it again
finer once the wheel stops. Under it, the KKS tags on the page shown
(core/page_tags.py), the list only as tall as they are: a click marks one and
shows its card in Properties.

Properties, beside the preview, shows what the lists say about a searched
KKS tag (core/tag_data.py and the modules it calls), or what a searched
switchboard feeds (core/board_loads.py). A tag clicked there or under the
preview shows its own card, and ◀ goes back to what was searched.
"""
import collections
import html
import math
import os
import json
import re
import sqlite3
from typing import NamedTuple

from PySide6.QtWidgets import (
    QDialog, QWidget, QVBoxLayout, QHBoxLayout, QPushButton, QComboBox,
    QLineEdit, QTreeWidget, QTreeWidgetItem, QFileDialog,
    QMessageBox, QApplication, QLabel, QCheckBox, QStyledItemDelegate,
    QSplitter, QScrollArea, QTextBrowser,
)
from PySide6.QtCore import Qt, QTimer, QEvent, QPoint, QRect, QSize, QThread, Signal
from PySide6.QtGui import QAction, QColor, QImage, QPainter, QPixmap, QTextDocument

import paths
from core import (board_loads, doc_category, doc_source, fts_search, hit_preview, kks,
                  page_tags, tag_data, tag_dcs, tag_measures, tag_sheets)
from ui import logic_panel, themes
from ui.hud_widgets import qss_hud_metal_header_feel, qss_white_results

_DB_LIST_FILE = paths.DB_LIST_FILE

# How many rows one database may contribute to a search.
#
# The old cap of 200, taken in plain alphabetical order, quietly threw away the
# most relevant half of every large result. "VP1-" sorts near the end of the
# alphabet, so on a search for "pump" -- 2642 matches, 2206 of them properly
# numbered VP1 documents -- the first 200 names held just 23 of them. The
# library's own documents were the ones being cut.
_RESULT_LIMIT = 500

# What a database must hold before this tab searches it: the tables Create DB
# writes, and the page columns chunks gained after its first builds.
_REQUIRED_TABLES = ("files", "files_fts", "chunks", "chunks_fts", "doc_revisions", "kks_tags")
_REQUIRED_CHUNK_COLUMNS = ("page_start", "page_end")

# Qt.UserRole on a result item holds its database; this holds its path there.
_PATH_ROLE = Qt.UserRole + 1

# The Create DB search's columns, less Lot, Disc, Type, Source and Path: the
# path and the source (text layer or OCR) are on the Name tooltip, and double-click still opens the file. Every column can be
# resized and dragged to another place, and a click on its header sorts by it.
_COLUMNS = ["Name", "System", "Rev", "Pages"]
_COL_REV = _COLUMNS.index("Rev")
_COL_PAGES = _COLUMNS.index("Pages")
_COL_WIDTHS = {0: 460, 1: 80, 2: 110}   # starting widths; Pages takes the rest

# Pages sorts by how many pages carry the keyword -- the document that mentions
# it most -- rather than by the text "1–7, 9" (which would compare "1" with "3").
_PAGE_COUNT_ROLE = Qt.UserRole + 2
# The _Hit a row shows, for the preview.
_HIT_ROLE = Qt.UserRole + 3
# The DCS signal a row of the "Logic in the DCS" group shows (logic_query's
# find result: name, cpu, sheet, ref).
_LOGIC_ROLE = Qt.UserRole + 4
# Grouped by function, a group opens by itself when it is small, or when the
# whole result is; a larger one shows its header and count, a click away.
_GROUP_OPEN_MAX = 15
_GROUP_ALL_OPEN = 60
# Signals of the DCS logic listed for one search; a name as short as "PUMP"
# would otherwise list thousands.
_DCS_LIMIT = 60
# The preview's caption; amber, readable on the light and the dark themes, when
# the page is shown whole because the hit could not be marked on it.
_CAPTION_PLAIN = "font-size: 12px;"
_CAPTION_UNMARKED = "font-size: 12px; font-weight: 600; color: #D97706;"
# Ctrl+wheel zooms the preview about the mouse, 25% a notch, from 6 notches
# out (a quarter of the panel's width) to 9 in (about 7.5 times it); counting
# notches rather than multiplying keeps the way back to the panel's width exact.
# Once the wheel stops, a picture shown larger than its pixels is drawn again
# finer, so a drawing's letters come out sharp rather than blurred.
_ZOOM_STEP = 1.25
_ZOOM_NOTCHES = (-6, 9)
_SHARPEN_MS = 250
# The part of a page drawn round a hit is shaped like the panel; when the
# panel changes shape -- a splitter dragged, the tag list under it fitted to
# another page's tags -- it is drawn again once the resizing stops.
_RESHAPE_MS = 150
_DIGITS = re.compile(r"(\d+)")

# A file that holds every word of the keyword, but not together, is listed
# after the phrase hits in grey italics.
_LOOSE_INK = "#8A94A3"
# The two set points that matter most, in the Properties panel; both read on a
# white page and on a dark one.
_POINT_INK = {"Trip": "#DC2626", "Alarm": "#D97706"}
_MEASURES_SHOWN = 10    # measurements on a machine shown before "N more"
_LOOSE_TIP = "Has every word of the search, but not together as a phrase"


def _natural(text: str) -> list:
    """Sort key that reads numbers as numbers: "VP1-…-9" before "VP1-…-10"."""
    return [(0, int(p), "") if p.isdigit() else (1, 0, p.casefold())
            for p in _DIGITS.split(text) if p]


class _RemovableDbs(QStyledItemDelegate):
    """Draws a ✕ at the right of each database in the selector's list ("All
    DBs" has none). The click itself is caught by IndexSearchWidget.eventFilter."""

    BOX = 28                                  # width of the ✕ target, in pixels

    def __init__(self, parent=None):
        super().__init__(parent)
        self.hover_row = -1                   # row whose ✕ is under the mouse

    def close_rect(self, rect: QRect) -> QRect:
        return QRect(rect.right() - self.BOX, rect.top(), self.BOX, rect.height())

    def paint(self, painter, option, index):
        super().paint(painter, option, index)
        if index.data(Qt.UserRole) is None:
            return
        painter.save()
        # Mid grey reads on both the light and the dark themes' popups.
        painter.setPen(QColor("#EF4444" if index.row() == self.hover_row else "#9CA3AF"))
        font = painter.font()
        font.setBold(True)
        painter.setFont(font)
        painter.drawText(self.close_rect(option.rect), Qt.AlignCenter, "✕")
        painter.restore()


def _list_title(name: str) -> str:
    """A list document's title without its number, or its file name when the
    number did not come off (rather than that name with its dashes blanked)."""
    stem = os.path.splitext(name)[0]
    title = doc_category.title_of(name)
    return title if title and title != re.sub(r"[_\-]+", " ", stem).strip() else stem


def _descending(item: QTreeWidgetItem) -> bool:
    tree = item.treeWidget()
    return tree is not None and \
        tree.header().sortIndicatorOrder() == Qt.SortOrder.DescendingOrder


class _Row(QTreeWidgetItem):
    """A file row: sorts naturally by text, and by page count in Pages."""

    def __lt__(self, other):
        if isinstance(other, _Group):           # rows above the groups, either way round
            return not _descending(self)
        tree = self.treeWidget()
        col = tree.sortColumn() if tree else 0
        if col == _COL_PAGES:
            return (self.data(col, _PAGE_COUNT_ROLE) or 0) < (other.data(col, _PAGE_COUNT_ROLE) or 0)
        return _natural(self.text(col)) < _natural(other.text(col))


class _Group(QTreeWidgetItem):
    """A group's header row. The groups keep the order of
    doc_category.CATEGORIES whichever column is clicked: Qt reverses what
    __lt__ says for a descending sort, so the answer is reversed here first.
    Only the files inside a group are sorted."""

    def __init__(self, rank: int, text: str):
        super().__init__([text])
        self.rank = rank

    def __lt__(self, other):
        theirs = other.rank if isinstance(other, _Group) else -1
        return (self.rank < theirs) != _descending(self)

# files columns every hit carries besides its id; ocr is spliced in per database.
_FILE_FIELDS = "f.name, f.path, f.type, f.system_code, f.is_scanned"


class _Hit(NamedTuple):
    """One file a search found."""
    name: str
    path: str          # relative to the database's BASE_PATH
    ftype: str
    system_code: str
    is_scanned: int
    ocr: object        # pages read by OCR; None from a database that did not record it
    page_count: int
    db: str
    revision: str
    superseded: bool   # a later revision of the same document is indexed too
    pages: str         # where the keyword is, e.g. "3, 7–8"; "" when unknown
    loose: bool = False   # has every word of the keyword, but not as a phrase
    copies: tuple = ()    # paths of identical copies folded into this row (_fold_copies)
    category: str = "other"   # what the document is for (core/doc_category.py)


def _file_select(conn: sqlite3.Connection) -> str:
    """The files columns a _Hit is built from, after f.id."""
    return (f"{_FILE_FIELDS}, {doc_source.ocr_column(conn, 'f.')}, f.page_count, "
            "f.file_size_kb")


def _hit(row, db_path: str, revision: tuple, pages: str, loose: bool = False,
         copies: tuple = (), category: str = "other") -> _Hit:
    """row starts (id, *the _file_select columns); revision is (revision, superseded)."""
    _fid, name, path, ftype, sysc, scanned, ocr, page_count = row[:8]
    rev, superseded = revision
    return _Hit(name, path, ftype or "", sysc or "",
                scanned or 0, ocr, page_count or 0, db_path, rev, superseded, pages,
                loose, copies, category)


def _fold_copies(rows) -> list:
    """rows -- (id, *the _file_select columns, ...) -- as [(row, copies)]: a file
    that is an identical copy of one before it, the same name, size and page
    count kept in another folder, is folded into that one and its path added
    to the copies. The plant's library holds 432 such second copies, 9% of its
    pages; listed apart they say the same thing twice and push other documents
    off the list. A file of unknown size is never folded."""
    first, out = {}, []
    for row in rows:
        name, path, page_count, size = row[1], row[2], row[7], row[8]
        key = (name.lower(), size, page_count)
        if size and key in first:
            first[key].append(path)
            continue
        copies = []
        if size:
            first[key] = copies
        out.append((row, copies))
    return [(row, tuple(copies)) for row, copies in out]


class _OutdatedDB(Exception):
    """The database lacks part of the Create DB schema; args[0] lists what."""


class _NoEmbeddings(Exception):
    """Semantic search was asked of a database built without the Semantic tick."""


def _load_db_list() -> list:
    try:
        if os.path.exists(_DB_LIST_FILE):
            with open(_DB_LIST_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
    except Exception:
        pass
    return []


def _save_db_list(paths_list: list):
    try:
        with open(_DB_LIST_FILE, "w", encoding="utf-8") as f:
            json.dump(paths_list, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


# Two ticks kept in ui_state.json, both on unless turned off. "Latest revision
# only": a superseded revision answers with old settings, and 1,087 of the
# plant library's 7,883 files are one. "Group by function": see _show_rows.
_LATEST_KEY = "db_search_latest_only"
_GROUP_KEY = "db_search_group_by_function"


def _saved_flag(key: str) -> bool:
    try:
        with open(paths.UI_STATE_FILE, "r", encoding="utf-8") as f:
            return bool(json.load(f).get(key, True))
    except Exception:
        return True


def _save_flag(key: str, on: bool):
    # Read again and merged, as the main window does, so its own keys stay.
    try:
        with open(paths.UI_STATE_FILE, "r", encoding="utf-8") as f:
            state = json.load(f)
    except Exception:
        state = {}
    state[key] = on
    try:
        tmp = paths.UI_STATE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
        os.replace(tmp, paths.UI_STATE_FILE)
    except Exception:
        pass


def _connect_ro(db_path: str) -> sqlite3.Connection:
    # Read-only, and a missing file is an error rather than a new empty one.
    return sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)


def _absolute_path(db_path: str, relative_path: str):
    """Where a result's file is on disk -- the database's BASE_PATH joined to
    the path stored for it -- or None when the database has no BASE_PATH."""
    conn = _connect_ro(db_path)
    try:
        row = conn.execute("SELECT path FROM files WHERE name = 'BASE_PATH'").fetchone()
    finally:
        conn.close()
    return os.path.join(row[0], relative_path) if row else None


def _at_page(spots: list, page: int) -> tuple:
    """(spots, index of the first on page): an unmarked spot, the page shown
    whole, goes first when none is on it."""
    at = next((i for i, s in enumerate(spots) if s.page == page), None)
    if at is None:
        return [hit_preview.Spot(page, (), False)] + list(spots), 0
    return spots, at


class _PreviewJob(QThread):
    """Finds a result's spots and draws one of them, off the UI thread: the
    page has to be opened, and a large drawing takes a moment to read. With
    page, the first spot on that page is drawn: a tag's other places may be
    on other pages, which ◀ ▶ then reach. room, the panel's size, shapes the
    part of the page drawn round a spot like the panel (hit_preview._crop)."""
    # seq, spots or None, index, (rgb, w, h) or error, the scale it was drawn
    # at, the room it was shaped for
    done = Signal(int, object, int, object, float, object)

    def __init__(self, seq: int, hit, query: str, spots=None, index: int = 0,
                 whole: bool = False, scale: float = 1.0, page: int = 0, room=None):
        super().__init__()
        self.seq, self.hit, self.query = seq, hit, query
        self.spots, self.index, self.whole, self.scale = spots, index, whole, scale
        self.page, self.room = page, room

    def run(self):
        try:
            path = _absolute_path(self.hit.db, self.hit.path)
            if not path or not os.path.exists(path):
                raise FileNotFoundError(path or self.hit.path)
            with hit_preview.FITZ_LOCK:
                spots = self.spots
                if spots is None:
                    spots = hit_preview.locate(self.hit.db, path, self.hit.path, self.query,
                                               self.hit.pages, self.hit.loose)
                    if self.page:
                        spots, self.index = _at_page(spots, self.page)
                spot = spots[self.index]
                if self.whole:                  # every place on the page, not just this one
                    spot = spot._replace(rects=tuple(
                        r for s in spots if s.page == spot.page for r in s.rects))
                image = hit_preview.render(path, spot, self.whole, self.scale, self.room)
            self.done.emit(self.seq, spots, self.index, image, self.scale, self.room)
        except FileNotFoundError as e:
            self.done.emit(self.seq, None, 0, f"File not found: {e}", self.scale, self.room)
        except Exception as e:
            self.done.emit(self.seq, None, 0, f"No preview: {type(e).__name__}: {e}",
                           self.scale, self.room)


def _dcs_folder() -> str:
    """The folder of DCS logic databases Data Brain was given (claude_db.json),
    or "" when none is set or it is gone."""
    try:
        with open(paths.CLAUDE_DB_FILE, "r", encoding="utf-8") as f:
            folder = json.load(f).get("dcs_folder") or ""
    except Exception:
        return ""
    return folder if os.path.isdir(folder) else ""


class _DcsFind(QThread):
    """The DCS signals whose name holds the keyword (logic_query find), off
    the UI thread: the first search of a folder builds its signal index."""
    done = Signal(int, object)           # seq, [signal dicts]; [] for none or a failure

    def __init__(self, seq: int, folder: str, text: str):
        super().__init__()
        self.seq, self.folder, self.text = seq, folder, text

    def run(self):
        try:
            found = logic_panel.found(self.folder, self.text, _DCS_LIMIT)
            if found is None:
                import logic_query
                found = logic_query.cmd_find(self.folder, self.text, _DCS_LIMIT)["matches"]
        except Exception:
            found = []
        self.done.emit(self.seq, found)


class _DcsTree(QThread):
    """The logic behind one DCS signal, as the outline logic_query tree prints
    and ui/claude_assistant/logic_diagram.py draws."""
    done = Signal(int, object, object, str)   # seq, signal, outline or None, error

    def __init__(self, seq: int, folder: str, signal: dict):
        super().__init__()
        self.seq, self.folder, self.signal = seq, folder, signal

    def run(self):
        try:
            import logic_query
            tree = logic_query.cmd_tree(self.folder, self.signal["ref"]).get("tree") or ""
            self.done.emit(self.seq, self.signal, tree, "")
        except Exception as e:
            self.done.emit(self.seq, self.signal, None, f"{type(e).__name__}: {e}")


class _TagCardJob(QThread):
    """What the lists say about a searched KKS tag (core/tag_data.py), off the
    UI thread: a dozen list pages are opened and read."""
    done = Signal(int, object, str)      # seq, [(db, Card)], errors

    def __init__(self, seq: int, dbs: list, tag: str, latest_only: bool):
        super().__init__()
        self.seq, self.dbs, self.tag, self.latest_only = seq, dbs, tag, latest_only

    def run(self):
        cards, errors = [], []
        for db in self.dbs:
            try:
                cards.append((db, tag_data.gather(db, self.tag, self.latest_only)))
            except Exception as e:
                errors.append(f"{os.path.basename(db)}: {type(e).__name__}: {e}")
        self.done.emit(self.seq, cards, "; ".join(errors))


class _TagSheetsJob(QThread):
    """The data sheets of the searched tag and of the machine it sits on
    (core/tag_sheets.py), after the card, whose lists cite some by number."""
    done = Signal(int, object)           # seq, [(db, Sheet)]

    def __init__(self, seq: int, cards: list, tag: str, latest_only: bool):
        super().__init__()
        self.seq, self.cards, self.tag, self.latest_only = seq, cards, tag, latest_only

    def run(self):
        sheets, seen = [], set()
        for db, card in self.cards:
            try:
                found = tag_sheets.find(db, self.tag, card.cited, self.latest_only)
            except Exception:
                continue
            for sheet in found:
                if (sheet.tag, sheet.doc) not in seen:      # two databases of one library
                    seen.add((sheet.tag, sheet.doc))
                    sheets.append((db, sheet))
        self.done.emit(self.seq, sheets)


class _TagLogicJob(QThread):
    """What stops, inhibits or starts the searched tag in the DCS logic, off
    the UI thread: from the logic table (ui/logic_panel.py), else, for a tag
    with no control block and while the folder has no table, from the blocks
    themselves, alarm settings among them (core/tag_dcs.py)."""
    done = Signal(int, object, str, object)   # seq, [Condition], why there are none, View or None

    def __init__(self, seq: int, folder: str, tag: str):
        super().__init__()
        self.seq, self.folder, self.tag = seq, folder, tag

    def run(self):
        view, conditions, why = None, [], ""
        try:
            view = logic_panel.tag_view(self.folder, self.tag)
        except Exception:
            pass                        # the drawings still say it
        if view is None or not view.devices:
            try:
                conditions, why = tag_dcs.logic(self.folder, self.tag)
            except Exception as e:
                why = f"{type(e).__name__}: {e}"
        self.done.emit(self.seq, conditions, why, view)


class _TagMeasuresJob(QThread):
    """The measurements on the searched machine and their trip and alarm
    points (core/tag_measures.py), after the card: a dozen set point list
    pages are read, a few seconds the values do not wait for."""
    done = Signal(int, object)           # seq, [(db, Measures)]

    def __init__(self, seq: int, dbs: list, tag: str, latest_only: bool, folder: str):
        super().__init__()
        self.seq, self.dbs, self.tag = seq, dbs, tag
        self.latest_only, self.folder = latest_only, folder

    def run(self):
        found = []
        for db in self.dbs:
            try:
                found.append((db, tag_measures.find(db, self.tag, self.latest_only, self.folder)))
            except Exception:
                continue
        self.done.emit(self.seq, found)


class _BoardJob(QThread):
    """What a searched switchboard feeds and what feeds it
    (core/board_loads.py), off the UI thread: its load list pages, single
    line diagrams and cable lists are read, 1-3 s. For any other keyword it
    finds no board at once, the load lists' title blocks read before."""
    done = Signal(int, object, str)      # seq, [(db, Board)], errors

    def __init__(self, seq: int, dbs: list, keyword: str, latest_only: bool):
        super().__init__()
        self.seq, self.dbs, self.keyword, self.latest_only = seq, dbs, keyword, latest_only

    def run(self):
        boards, errors = [], []
        for db in self.dbs:
            try:
                boards += [(db, b) for b in board_loads.find(db, self.keyword, self.latest_only)]
            except Exception as e:
                errors.append(f"{os.path.basename(db)}: {type(e).__name__}: {e}")
        self.done.emit(self.seq, boards, "; ".join(errors))


class _PageTagsJob(QThread):
    """The KKS tags on the page the preview shows (core/page_tags.py), off
    the UI thread: a drawing book's file holds many."""
    done = Signal(int, object)           # seq, PageTags or None

    def __init__(self, seq: int, db: str, path: str, page: int):
        super().__init__()
        self.seq, self.db, self.path, self.page = seq, db, path, page

    def run(self):
        try:
            found = page_tags.find(self.db, self.path, self.page)
        except Exception:
            found = None                # the page is still shown; its list is not
        self.done.emit(self.seq, found)


def _show_html(browser: QTextBrowser, page: str) -> None:
    """Show page, its links in the blue that reads on the theme's own page colour."""
    browser.document().setDefaultStyleSheet(f"a {{ color: {themes.chrome()['nb_blue']} }}")
    browser.setHtml(page)


class _PropsView(QTextBrowser):
    """The Properties panel. An image "sheet:<n>" is picture n scaled to
    the width the page gives it, in the screen's own pixels."""

    def __init__(self, choices):
        super().__init__()
        self.pictures: list = []            # QImage, as rendered
        self._choices = choices             # link -> [(text, call)] on top of its context menu
        self.setOpenLinks(False)

    def contextMenuEvent(self, event):
        menu = self.createStandardContextMenu(event.pos())
        first = next(iter(menu.actions()), None)
        choices = self._choices(self.anchorAt(event.pos()))
        for text, call in choices:
            action = QAction(text, menu)
            action.triggered.connect(lambda _checked=False, call=call: call())
            menu.insertAction(first, action)
        if choices and first is not None:
            menu.insertSeparator(first)
        menu.exec(event.globalPos())

    def picture_width(self) -> int:
        # The scroll bar is counted whether it shows or not, or the pictures
        # that make it show would then be too wide.
        room = self.width() - 2 * self.frameWidth() - self.verticalScrollBar().sizeHint().width()
        return max(80, room - 2 * round(self.document().documentMargin()) - 2)

    def loadResource(self, kind, url):
        if kind == QTextDocument.ImageResource and url.scheme() == "sheet":
            try:
                picture = self.pictures[int(url.path())]
            except (ValueError, IndexError):
                return None
            return picture.scaledToWidth(round(self.picture_width() * self.devicePixelRatioF()),
                                         Qt.SmoothTransformation)
        return super().loadResource(kind, url)


class _PreviewCanvas(QWidget):
    """The preview's picture, painted at whatever size the zoom asks for.
    Zooming changes the size it is painted at, not the pixmap, so a page shown
    eight times larger costs no more memory -- only the part in view is drawn.
    Centred across when narrower than the panel.

    When it is larger than the panel, the left button drags it about (an open
    hand shows it can). panned says the user moved the view."""
    panned = Signal()

    def __init__(self, scroll: QScrollArea):
        super().__init__()
        self._scroll = scroll
        self._pixmap = None
        self._drawn = None                  # the pixmap, shrunk ahead when shown smaller
        self._shown = QSize()
        self._grab = None                   # (mouse on screen, scroll x, scroll y) at the press

    def set_picture(self, pixmap, shown: QSize, room: QSize):
        """Paint pixmap (None: nothing) at size shown, in a panel of size room."""
        self._pixmap, self._shown = pixmap, QSize(shown)
        # Shrunk ahead with a smooth scale: painting a large pixmap small in one
        # step skips pixels, and the thin lines of a drawing break up.
        self._drawn = (pixmap.scaled(shown, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
                       if pixmap is not None and shown.width() < pixmap.width() else pixmap)
        self.resize(room.expandedTo(shown) if pixmap is not None else room)
        if pixmap is None:
            self._grab = None
        self._show_hand()
        self.update()

    def _pannable(self) -> bool:
        view = self._scroll.viewport()
        return self._pixmap is not None and (self.width() > view.width()
                                             or self.height() > view.height())

    def _show_hand(self):
        if self._grab is not None:
            self.setCursor(Qt.ClosedHandCursor)
        elif self._pannable():
            self.setCursor(Qt.OpenHandCursor)
        else:
            self.unsetCursor()

    # The mouse is followed on screen: the canvas itself moves as it scrolls.
    def mousePressEvent(self, event):
        if event.button() != Qt.LeftButton or not self._pannable():
            event.ignore()
            return
        self._grab = (event.globalPosition().toPoint(),
                      self._scroll.horizontalScrollBar().value(),
                      self._scroll.verticalScrollBar().value())
        self._show_hand()

    def mouseMoveEvent(self, event):
        if self._grab is None:
            event.ignore()
            return
        start, x, y = self._grab
        moved = event.globalPosition().toPoint() - start
        self._scroll.horizontalScrollBar().setValue(x - moved.x())
        self._scroll.verticalScrollBar().setValue(y - moved.y())
        self.panned.emit()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self._grab is not None:
            self._grab = None
            self._show_hand()
        else:
            event.ignore()

    def picture_rect(self) -> QRect:
        return QRect(max(0, (self.width() - self._shown.width()) // 2), 0,
                     self._shown.width(), self._shown.height())

    def paintEvent(self, event):
        if self._drawn is None:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        painter.drawPixmap(self.picture_rect(), self._drawn)


def _missing_parts(conn: sqlite3.Connection) -> list:
    """What this database lacks of the Create DB schema; empty when it has it all."""
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    missing = [t for t in _REQUIRED_TABLES if t not in tables]
    if "chunks" in tables:
        have = {r[1] for r in conn.execute("PRAGMA table_info(chunks)")}
        missing += [f"chunks.{c}" for c in _REQUIRED_CHUNK_COLUMNS if c not in have]
    return missing


def _revisions(conn: sqlite3.Connection, ids: list) -> dict:
    """file id -> (revision, superseded) from the table Create DB rebuilds."""
    marks = ",".join("?" * len(ids))
    return {fid: (rev or "", latest == 0) for fid, rev, latest in conn.execute(
        f"SELECT file_id, revision, is_latest FROM doc_revisions WHERE file_id IN ({marks})",
        ids)}


def search_database(db_path: str, keyword: str, latest_only: bool = False) -> tuple:
    """One database's matches for keyword, closest first, and whether there
    were more than _RESULT_LIMIT of them.

    A file matches when its name contains the keyword or its text holds it as
    a phrase -- the words together and in order, however a line break or a
    dash splits them (core/fts_search.py). A keyword that is a whole KKS tag
    also matches every file the tag was found in, however it is spaced there
    ("10HAC10 AA001", "10HAC10-AA001"), and every longer tag it begins
    ("10HAC10" finds "10HAC10AA001"); typed without its unit ("HAC10 AA001")
    it finds the tag on every unit. After those come, marked loose, the files
    that hold every word of a several-word keyword but not together.
    latest_only leaves out files that a later revision of the same document
    supersedes; a file whose revision could not be ranked is always kept.

    A hit's pages are where the phrase or the tag is, or for a loose one where
    a chunk holds every word. A chunk that joined a short page to the next
    spans both, and the keyword may be on either, so both are listed; a file
    chunked whole (Word, Excel) has no pages, nor does one found by name only.

    Raises _OutdatedDB for a database without the Create DB schema, and
    sqlite3.Error for one that cannot be read.
    """
    conn = _connect_ro(db_path)
    try:
        missing = _missing_parts(conn)
        if missing:
            raise _OutdatedDB(missing)
        globs = kks.search_globs(keyword)
        strict, loose, params = fts_search.conditions(keyword, globs,
                                                      boxes=fts_search.has_boxes(conn))
        params["limit"] = _RESULT_LIMIT + 1
        latest = ("AND f.id NOT IN (SELECT file_id FROM doc_revisions WHERE is_latest = 0)"
                  if latest_only else "")
        # Phrase, name and tag hits before the loose ones, so they survive the
        # cap. Among them, a file whose *name* carries the keyword is a closer
        # match than one that merely mentions it somewhere on page 300. Within
        # each part the order stays alphabetical. One row past the cap is
        # fetched purely to tell "exactly the cap" apart from "more than we
        # are showing".
        rows = conn.execute(
            f"""
            SELECT f.id, {_file_select(conn)}, NOT {strict} AS loose FROM files f
            WHERE ({strict} OR {loose})
              AND f.name != 'BASE_PATH'
              {latest}
            ORDER BY loose, (f.name LIKE :like) DESC, f.name
            LIMIT :limit
            """,
            params,
        ).fetchall()
        capped = len(rows) > _RESULT_LIMIT
        rows = rows[:_RESULT_LIMIT]
        if not rows:
            return [], False
        folded = _fold_copies(rows)
        ids = [r[0] for r, _ in folded]
        revisions = _revisions(conn, ids)
        pages = fts_search.hit_pages(conn, [r[0] for r, _ in folded if not r[-1]],
                                     [r[0] for r, _ in folded if r[-1]], keyword, globs)
        kinds = doc_category.categorize(conn, [r[:3] for r, _ in folded])
        hits = [_hit(r, db_path, revisions.get(r[0], ("", False)),
                     doc_source.page_text(pages.get(r[0])), bool(r[-1]), copies,
                     kinds.get(r[0], "other"))
                for r, copies in folded]
        return hits, capped
    finally:
        conn.close()


def search_database_semantic(db_path: str, keyword: str,
                             latest_only: bool = False) -> tuple:
    """Meaning-based matches for keyword, closest first, in the same (hits, capped)
    shape as search_database so the tab renders them identically.

    The query is embedded and compared against the chunk vectors stored when the
    database was built with Semantic ticked; a file's score is its best chunk, and
    its Pages column lists the pages those chunks sit on. Raises _OutdatedDB for a
    non-Create-DB database and _NoEmbeddings for one built without the vectors.
    """
    import core.semantic as semantic

    conn = _connect_ro(db_path)
    try:
        missing = _missing_parts(conn)
    finally:
        conn.close()
    if missing:
        raise _OutdatedDB(missing)
    if not semantic.has_embeddings(db_path):
        raise _NoEmbeddings(db_path)

    pairs = semantic.search(db_path, keyword, top_k=_RESULT_LIMIT * 4)
    if not pairs:
        return [], False

    conn = _connect_ro(db_path)
    try:
        cids = [c for c, _ in pairs]
        score = dict(pairs)
        marks = ",".join("?" * len(cids))
        chunk_of = {}   # chunk_id -> (file_id, page_start, page_end)
        for cid, fid, ps, pe in conn.execute(
                f"SELECT id, file_id, page_start, page_end FROM chunks "
                f"WHERE id IN ({marks})", cids):
            chunk_of[cid] = (fid, ps, pe)

        order = []                               # file ids, best chunk first
        seen = set()
        fpages = collections.defaultdict(set)
        for cid, _ in pairs:                     # already sorted by score, desc
            m = chunk_of.get(cid)
            if not m:
                continue
            fid, ps, pe = m
            if fid not in seen:
                seen.add(fid)
                order.append(fid)
            if ps is not None:
                fpages[fid].update(range(ps, (pe or ps) + 1))

        if latest_only:
            superseded = {r[0] for r in conn.execute(
                "SELECT file_id FROM doc_revisions WHERE is_latest = 0")}
            order = [f for f in order if f not in superseded]

        capped = len(order) > _RESULT_LIMIT
        order = order[:_RESULT_LIMIT]
        if not order:
            return [], False

        marks2 = ",".join("?" * len(order))
        frows = {r[0]: r for r in conn.execute(
            f"SELECT f.id, {_file_select(conn)} FROM files f WHERE f.id IN ({marks2})",
            order)}
        revisions = _revisions(conn, order)
        ranked = [frows[fid] for fid in order    # keep score order
                  if fid in frows and frows[fid][1] != 'BASE_PATH']
        folded = _fold_copies(ranked)
        kinds = doc_category.categorize(conn, [fr[:3] for fr, _ in folded])
        hits = []
        for fr, copies in folded:
            fid = fr[0]
            hits.append(_hit(fr, db_path, revisions.get(fid, ("", False)),
                             doc_source.page_text(fpages[fid]), copies=copies,
                             category=kinds.get(fid, "other")))
        return hits, capped
    finally:
        conn.close()


class IndexSearchWidget(QWidget):
    """Embedded widget — dùng trong tab hoặc dialog."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.db_paths: list = _load_db_list()
        self._last_rows: list = []
        self._outdated_reported: set = set()   # told about this session already
        self._no_embed_reported: set = set()   # databases without a semantic index
        self._last_keyword = ""
        self._last_semantic = False
        # The DCS signals found for the last search, the search they belong to,
        # the threads still running, and the diagram on show: (ref, Diagram,
        # outline). open_logic is a signal double-clicked before it was drawn.
        self._last_dcs: list = []
        self._dcs_seq = 0
        self._dcs_jobs: list = []
        self._logic_shown = None
        self._open_logic = None
        # The Properties panel: the tag whose card it shows (the one searched,
        # or one clicked since), its cards once read ([(db, Card)], None while
        # reading), the rows its links point at, and the hit made for the link
        # last followed. home_tag is the tag searched, ◀'s way back; a card
        # read whole is kept for the search, so going back shows it at once.
        self._card_seq = 0
        self._card_tag = ""
        self._home_tag = ""
        self._cards = None
        self._card_error = ""
        self._card_rows: list = []
        self._card_latest = True
        self._card_dbs: list = []           # the databases the search read
        self._card_cache: dict = {}         # tag -> its card's parts, read whole
        # A switchboard searched: [(db, Board)], None while reading; board_on
        # says the panel shows it. go_rows are (db, Row, tag to box) its links
        # open, board_loads (db, Load) its loads' tags.
        self._board_seq = 0
        self._boards = None
        self._board_error = ""
        self._board_on = False
        self._go_rows: list = []
        self._board_loads: list = []
        self._props_shown = ""              # what the panel shows: a tag, "board" or ""
        self._props_scroll: dict = {}       # where each was scrolled to, to come back to
        self._sheets = None                 # [(db, Sheet)]; None until looked for
        self._logic = None                  # [tag_dcs.Condition]; None while read
        self._logic_why = ""                # why there are none
        self._logic_on = False              # a DCS folder is set, so it is looked for
        self._logic_view = None             # the tag's logic_panel.View, when the folder has a logic table
        self._logic_panel = logic_panel.LogicPanel(self, self._start_job)
        self._logic_panel.changed.connect(self._render_props)
        self._logic_panel.draw.connect(self._draw_signal)
        self._measures = None               # [(db, tag_measures.Measures)]; None while read
        self._measures_on = False           # the tag is a machine, so they are looked for
        self._measures_all = False          # every one shown, not the first few
        self._measure_rows: list = []       # (db, Row, tag to box) the links point at
        self._linked = None                 # the _Hit of a page opened from the panel
        self._linked_sheet = False          # ... which is a data sheet's
        self._props_width = 0               # the width they were last drawn at
        self._props_timer = QTimer(self)    # the sheets are drawn again at a new width
        self._props_timer.setSingleShot(True)
        self._props_timer.setInterval(150)
        self._props_timer.timeout.connect(self._refit_props)
        # The preview: a running job, at most one waiting (the latest asked
        # for -- keyboard scrolling skips the rows in between), and what the
        # panel shows. seq tells a stale answer from the one wanted. query is
        # what is marked: the keyword, or a tag clicked or linked to.
        self._preview_jobs: list = []
        self._preview_next = None
        self._preview_seq = 0
        self._preview_hit = None
        self._preview_query = ""
        # The tags on the page shown: (db, path, page) they are of, and
        # page_tags.PageTags once read.
        self._tags_seq = 0
        self._tags_key = None
        self._page_tags = None
        self._spots: list = []
        self._spot_index = 0
        self._preview_pixmap = None
        # Zoom, in wheel notches from the panel's width. scale is how much
        # finer than first drawn the pixmap is, and scale_cap the finest the
        # renderer gave. zoom_aim: (mouse, place on the picture) the wheel is
        # zooming about, until the mouse moves or the user scrolls.
        self._preview_base = QSize()            # the picture's size as first drawn
        self._preview_notches = 0.0
        self._zoom_aim = None
        self._preview_scale = 1.0
        self._scale_cap = math.inf
        self._sharpen_timer = QTimer(self)
        self._sharpen_timer.setSingleShot(True)
        self._sharpen_timer.setInterval(_SHARPEN_MS)
        self._sharpen_timer.timeout.connect(self._sharpen_preview)
        # The panel's size the picture was shaped for; it is drawn again to the
        # new shape once a resize of the panel stops.
        self._preview_room = None
        self._reshape_timer = QTimer(self)
        self._reshape_timer.setSingleShot(True)
        self._reshape_timer.setInterval(_RESHAPE_MS)
        self._reshape_timer.timeout.connect(self._reshape_preview)
        self._setup_ui()

    def _setup_ui(self):
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(6, 6, 6, 6)
        main_layout.setSpacing(6)

        # ── Toolbar ──────────────────────────────────────────────
        h_layout = QHBoxLayout()

        self.import_btn = QPushButton("📂 Import DB")
        self.import_btn.setFixedHeight(38)

        self.db_selector = QComboBox()
        self.db_selector.setFixedHeight(38)
        self.db_selector.setMinimumWidth(160)
        # Each database in the list carries a ✕ that takes it off the list.
        self._db_delegate = _RemovableDbs(self.db_selector)
        self.db_selector.setItemDelegate(self._db_delegate)
        self.db_selector.view().setMouseTracking(True)
        self.db_selector.view().viewport().installEventFilter(self)
        self._refresh_selector()

        self.mode_selector = QComboBox()
        self.mode_selector.setFixedHeight(38)
        self.mode_selector.addItem("Keyword", "keyword")
        self.mode_selector.addItem("Semantic", "semantic")
        self.mode_selector.setToolTip(
            "Keyword: the words as a phrase in a name, the text or a KKS tag, then\n"
            "in grey the files that hold every word apart (fast).\n"
            "Semantic: match by meaning, across languages "
            "(needs a database built with Semantic ticked).")
        self.mode_selector.currentIndexChanged.connect(self._on_mode_changed)

        self.search_input = QLineEdit()
        self.search_input.setFixedHeight(38)
        self.search_input.setPlaceholderText("Enter keyword or KKS tag...")

        self.chk_latest = QCheckBox("Latest revision only")
        self.chk_latest.setToolTip(
            "Hide files that a later revision of the same document supersedes.\n"
            "On by default; turned off, it stays off until you tick it again.")
        self.chk_latest.setChecked(_saved_flag(_LATEST_KEY))

        self.chk_group = QCheckBox("Group by function")
        self.chk_group.setToolTip(
            "Group the results by what each document is for: P&ID, piping, logic,\n"
            "instruments & control, manuals, equipment, electrical, tests, layout.\n"
            "With a DCS folder set in Data Brain, the DCS signals whose name holds\n"
            "the keyword come too; click one to draw its logic.\n"
            "Off: one list, closest match first.")
        self.chk_group.setChecked(_saved_flag(_GROUP_KEY))

        self.search_btn = QPushButton("🔍 Search")
        self.search_btn.setFixedHeight(38)

        self.copy_name_btn = QPushButton("📋 Copy")
        self.copy_name_btn.setFixedHeight(38)
        self.copy_name_btn.setToolTip("Copy file name")

        h_layout.addWidget(self.import_btn)
        h_layout.addWidget(self.db_selector)
        h_layout.addWidget(self.mode_selector)
        h_layout.addWidget(self.search_input, 1)
        h_layout.addWidget(self.chk_latest)
        h_layout.addWidget(self.chk_group)
        h_layout.addWidget(self.search_btn)
        h_layout.addWidget(self.copy_name_btn)

        # ── Semantic device / recommendation notice (shown in Semantic mode) ──
        self.lbl_semantic_hint = QLabel("")
        self.lbl_semantic_hint.setWordWrap(True)
        self.lbl_semantic_hint.setStyleSheet("font-size: 12px; padding: 2px 2px;")
        self.lbl_semantic_hint.setVisible(False)

        # ── Result count ─────────────────────────────────────────
        self.lbl_count = QLabel("")
        self.lbl_count.setStyleSheet("color: #888; font-size: 12px;")

        # ── Result table ─────────────────────────────────────────
        self.result_table = QTreeWidget()
        self.result_table.setObjectName("resultsTree")
        self._stripe_rows()
        self.result_table.setUniformRowHeights(True)
        self.result_table.setRootIsDecorated(True)
        self.result_table.setColumnCount(len(_COLUMNS))
        self.result_table.setHeaderLabels(_COLUMNS)
        head = self.result_table.headerItem()
        sort_tip = "\nClick to sort; click again to reverse."
        head.setToolTip(0, "Double-click to open; hover for the file's path" + sort_tip)
        head.setToolTip(1, "System code" + sort_tip)
        head.setToolTip(_COL_REV, "Revision, marked when a later one of the same "
                                  "document is indexed" + sort_tip)
        head.setToolTip(_COL_PAGES,
                        "Pages (PowerPoint: slides) the keyword or KKS tag was found on."
                        "\nClick to sort by how many pages that is; click again to reverse.")
        # Drag a header edge to resize a column, the header itself to move it.
        header = self.result_table.header()
        header.setSectionResizeMode(header.ResizeMode.Interactive)
        header.setSectionsMovable(True)
        header.setStretchLastSection(True)
        for col, width in _COL_WIDTHS.items():
            header.resizeSection(col, width)

        # ── Preview: where the keyword is on the selected result's page ──
        self.preview = QWidget()
        pv = QVBoxLayout(self.preview)
        pv.setContentsMargins(0, 0, 0, 0)
        pv.setSpacing(4)
        bar = QHBoxLayout()
        self.lbl_preview = QLabel("")
        self.lbl_preview.setWordWrap(True)
        self.lbl_preview.setStyleSheet(_CAPTION_PLAIN)
        self.btn_prev_spot = QPushButton("◀")
        self.btn_next_spot = QPushButton("▶")
        # As tall as the toolbar's buttons: the themes pad a button by 8 px top
        # and bottom and 14 px each side, which cut the text off at 28 px.
        for b, tip in ((self.btn_prev_spot, "Previous place"), (self.btn_next_spot, "Next place")):
            b.setFixedSize(46, 38)
            b.setToolTip(tip)
        self.btn_whole = QPushButton("Whole page")
        self.btn_whole.setCheckable(True)
        self.btn_whole.setFixedHeight(38)
        self.btn_whole.setToolTip("Show the whole page, every place marked")
        bar.addWidget(self.lbl_preview, 1)
        bar.addWidget(self.btn_prev_spot)
        bar.addWidget(self.btn_next_spot)
        bar.addWidget(self.btn_whole)
        self.preview_scroll = QScrollArea()
        # Sized by _fit_preview, not the scroll area.
        self.preview_image = _PreviewCanvas(self.preview_scroll)
        self.preview_image.setToolTip(
            "Double-click to open the file; Ctrl+wheel to zoom; drag to move it")
        self.preview_scroll.setWidget(self.preview_image)
        # The user moving the view ends a zoom's aim: actionTriggered is the
        # scroll bars moved by wheel, drag or keys (setValue does not emit it).
        for scroll_bar in (self.preview_scroll.horizontalScrollBar(),
                           self.preview_scroll.verticalScrollBar()):
            scroll_bar.actionTriggered.connect(lambda _action: setattr(self, "_zoom_aim", None))
        self.preview_image.panned.connect(lambda: setattr(self, "_zoom_aim", None))
        pv.addLayout(bar)
        pv.addWidget(self.preview_scroll, 1)
        self.preview_scroll.viewport().installEventFilter(self)
        self.preview_image.installEventFilter(self)
        self._clear_preview()

        # ── Under it, the KKS tags on the page shown, by what they are; a
        # click marks one and shows its card. Hidden when the page has none,
        # and only as tall as its tags (_fit_page_tags): a window made taller
        # gives the room to the page ──
        self.page_tags = QTextBrowser()
        self.page_tags.setOpenLinks(False)
        self.page_tags.anchorClicked.connect(self._on_page_tag)
        self.page_tags.setVisible(False)
        self.preview_split = QSplitter(Qt.Vertical)
        self.preview_split.addWidget(self.preview)
        self.preview_split.addWidget(self.page_tags)
        self.preview_split.setStretchFactor(0, 1)
        self.preview_split.setStretchFactor(1, 0)
        self.preview_split.setChildrenCollapsible(False)
        self.preview_split.setSizes([600, 200])

        # ── Properties: what the lists say about a KKS tag, and its data
        # sheets, or what a switchboard feeds; shown only when there is one ──
        self.props = _PropsView(lambda link: self._logic_panel.choices(self._shown_view(), link))
        self.props.installEventFilter(self)
        self.props.anchorClicked.connect(self._on_props_link)
        self.props.setMinimumWidth(200)
        self.props.setVisible(False)

        self.splitter = QSplitter(Qt.Horizontal)
        self.splitter.addWidget(self.result_table)
        self.splitter.addWidget(self.preview_split)
        self.splitter.addWidget(self.props)
        self.splitter.setStretchFactor(0, 3)
        self.splitter.setStretchFactor(1, 2)
        self.splitter.setStretchFactor(2, 2)
        self.splitter.setSizes([620, 460, 380])

        main_layout.addLayout(h_layout)
        main_layout.addWidget(self.lbl_semantic_hint)
        main_layout.addWidget(self.lbl_count)
        main_layout.addWidget(self.splitter, 1)

        self.import_btn.clicked.connect(self._import_database)
        self.search_btn.clicked.connect(self._search)
        self.search_input.returnPressed.connect(self._search)
        self.chk_latest.toggled.connect(self._on_latest_toggled)
        self.chk_group.toggled.connect(self._on_group_toggled)
        self.copy_name_btn.clicked.connect(self._copy_name)
        self.result_table.itemDoubleClicked.connect(self._open_file)
        self.result_table.currentItemChanged.connect(
            lambda current, _previous: self._preview_item(current))
        self.btn_prev_spot.clicked.connect(lambda: self._step_spot(-1))
        self.btn_next_spot.clicked.connect(lambda: self._step_spot(1))
        self.btn_whole.toggled.connect(lambda _checked: self._render_spot())

    # ── private ──────────────────────────────────────────────────

    def _refill(self, items: list):
        """Replace the table's rows with items, in the order given.

        Sorting is off while they go in -- with it on, every insert re-sorts --
        and comes back with no column chosen, so a new result keeps its own
        order (name matches first, or the groups by function) until a header is clicked.
        """
        table = self.result_table
        table.setSortingEnabled(False)
        table.clear()
        self._stripe_rows()
        table.addTopLevelItems(items)
        # Group headers open, once they are in the tree (before, it is ignored).
        stack = list(items)
        while stack:
            item = stack.pop()
            if item.childCount():
                item.setExpanded(True)
                stack.extend(item.child(i) for i in range(item.childCount()))
        table.header().setSortIndicator(-1, Qt.SortOrder.AscendingOrder)
        table.setSortingEnabled(True)
        self._preview_item(None)

    def _stripe_rows(self):
        """Alternate row colours on a light results page only. No theme sets the
        alternate colour, so Qt's default -- near white -- striped the dark
        themes' tree and their light text could not be read on every other row.
        Checked again on each search, as the theme can change while running."""
        self.result_table.setAlternatingRowColors(themes.light_page())

    def _refresh_selector(self):
        current = self.db_selector.currentData()
        self.db_selector.clear()
        self.db_selector.addItem("All DBs")
        for p in self.db_paths:
            self.db_selector.addItem(os.path.basename(p), p)
            self.db_selector.setItemData(self.db_selector.count() - 1, p, Qt.ToolTipRole)
        if current in self.db_paths:              # keep the choice across a refresh
            self.db_selector.setCurrentIndex(self.db_selector.findData(current))
        # Wide enough for the longest name plus its ✕.
        fm = self.db_selector.fontMetrics()
        widest = max((fm.horizontalAdvance(self.db_selector.itemText(i))
                      for i in range(self.db_selector.count())), default=0)
        self.db_selector.view().setMinimumWidth(widest + _RemovableDbs.BOX + 40)

    def eventFilter(self, obj, event):
        """The ✕ in the database list: hover turns it red, a click on it takes
        that database off the list instead of selecting it. Also the preview:
        it is fitted to the panel's width, and drawn again to its new shape
        once a resize stops; Ctrl+wheel zooms it, and a double-click opens the
        file; and the data sheets in Properties, fitted to its width."""
        scroll = getattr(self, "preview_scroll", None)   # filters run before it is built
        if scroll is not None and obj is scroll.viewport() and event.type() == QEvent.Resize:
            self._fit_preview(*(self._zoom_aim or ()))   # a scroll bar coming or going too
            self._reshape_timer.start()
            return False
        if scroll is not None and event.type() == QEvent.Wheel and \
                obj in (scroll.viewport(), self.preview_image) and \
                event.modifiers() & Qt.ControlModifier:
            pos = event.position().toPoint()
            if obj is self.preview_image:
                pos = self.preview_image.mapTo(scroll.viewport(), pos)
            self._zoom_preview(event.angleDelta().y(), pos)
            return True
        if obj is getattr(self, "preview_image", None) and \
                event.type() == QEvent.MouseButtonDblClick:
            hit = self._preview_hit             # a list page opened from Properties, too
            item = self.result_table.currentItem()
            shown = self._logic_shown           # a drawing, from a row or from Properties
            if shown is not None and self._preview_pixmap is not None:
                from ui.claude_assistant import logic_diagram
                logic_diagram.show_viewer(self, shown[1], shown[2])
            elif hit is not None:
                self._open_path(hit.db, hit.path)
            elif item is not None:
                self._open_file(item, 0)
            return True
        if obj is getattr(self, "props", None) and event.type() == QEvent.Resize:
            self._props_timer.start()           # its sheets are fitted to its width
            return False
        view = self.db_selector.view()
        if obj is view.viewport() and event.type() in (
                QEvent.MouseMove, QEvent.MouseButtonPress, QEvent.MouseButtonRelease):
            pos = event.position().toPoint()
            index = view.indexAt(pos)
            on_x = (index.isValid() and index.data(Qt.UserRole) is not None
                    and self._db_delegate.close_rect(view.visualRect(index)).contains(pos))
            if event.type() == QEvent.MouseMove:
                row = index.row() if on_x else -1
                if row != self._db_delegate.hover_row:
                    self._db_delegate.hover_row = row
                    view.viewport().update()
                return False
            if on_x:
                if event.type() == QEvent.MouseButtonRelease:
                    self._remove_db(index.data(Qt.UserRole))
                return True                       # neither select nor close on the ✕
        return super().eventFilter(obj, event)

    def _remove_db(self, path: str):
        """Take one database off DB Search's list. The file is not touched."""
        self.db_paths = [p for p in self.db_paths if p != path]
        _save_db_list(self.db_paths)
        self._outdated_reported.discard(path)
        self._no_embed_reported.discard(path)
        self._db_delegate.hover_row = -1
        self.db_selector.hidePopup()
        self._refresh_selector()
        self.lbl_count.setText(f"Removed {os.path.basename(path)} from the list "
                               "- the file itself is untouched; Import DB brings it back.")
        if self.db_paths:                         # reopen, to remove another
            QTimer.singleShot(0, self.db_selector.showPopup)

    def _import_database(self):
        selected, _ = QFileDialog.getOpenFileNames(
            self, "Select SQLite Databases", "", "SQLite Files (*.db *.sqlite)"
        )
        if selected:
            added = [p for p in selected if p not in self.db_paths]
            self.db_paths.extend(added)
            _save_db_list(self.db_paths)
            self._refresh_selector()
            self.lbl_count.setText(f"Imported {len(added)} database(s). Total: {len(self.db_paths)}")

    def _on_group_toggled(self, checked: bool):
        _save_flag(_GROUP_KEY, checked)
        if self._last_rows or self._last_dcs:
            self._show_rows()

    def _on_latest_toggled(self, checked: bool):
        _save_flag(_LATEST_KEY, checked)
        # Search again, so the list on screen never disagrees with the box.
        if self.db_paths and self.search_input.text().strip():
            self._search()

    def _search(self):
        if not self.db_paths:
            QMessageBox.warning(self, "No Database", "Please import at least one SQLite database first.")
            return
        keyword = self.search_input.text().strip()
        if not keyword:
            return

        selected_data = self.db_selector.currentData()
        targets = self.db_paths if selected_data is None else [selected_data]
        latest_only = self.chk_latest.isChecked()
        semantic_mode = self.mode_selector.currentData() == "semantic"
        search_fn = search_database_semantic if semantic_mode else search_database
        rows = []
        capped = False
        outdated = []
        no_embed = []
        # The first semantic search of a session loads the model and the vectors;
        # keep the cursor busy so the pause does not look like a freeze.
        if semantic_mode:
            QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            for db in targets:
                try:
                    found, hit_cap = search_fn(db, keyword, latest_only)
                except _OutdatedDB:
                    outdated.append(db)
                    continue
                except _NoEmbeddings:
                    no_embed.append(db)
                    continue
                except Exception as e:
                    QMessageBox.warning(self, "DB Error", f"Failed to search {db}: {e}")
                    continue
                capped = capped or hit_cap
                rows.extend(found)
        finally:
            if semantic_mode:
                QApplication.restoreOverrideCursor()

        # Across databases too, every phrase hit before any loose one; the sort
        # is stable, so each database's own order holds within each part.
        rows.sort(key=lambda hit: hit.loose)
        self._last_rows = rows
        self._last_keyword, self._last_semantic = keyword, semantic_mode
        self._last_dcs = []
        self._dcs_seq += 1
        self._show_rows()
        skipped_note = (
            f" — {len(outdated)} database(s) skipped, built by an older Create DB."
            if outdated else ""
        )
        if no_embed:
            skipped_note += (f" — {len(no_embed)} database(s) have no embeddings; "
                             "rebuild with Semantic ticked.")
        if rows:
            capped_note = (
                f" — more than {_RESULT_LIMIT} matched, so only the closest are "
                "shown. Add another word to narrow it."
                if capped else ""
            )
            latest_note = " (latest revisions only)" if latest_only else ""
            apart = sum(hit.loose for hit in rows)
            apart_note = (f": {len(rows) - apart} with the phrase, {apart} in grey "
                          "with every word but not together" if apart else "")
            folded = sum(len(hit.copies) for hit in rows)
            copies_note = (f" — {folded} identical cop{'y' if folded == 1 else 'ies'} "
                           "in other folders shown once (see a row's tooltip)"
                           if folded else "")
            self.lbl_count.setText(
                f"Found {len(rows)} result(s) for \"{keyword}\"{latest_note}"
                f"{apart_note}{copies_note}{capped_note}{skipped_note}"
            )
        else:
            self.lbl_count.setText(f"No results for \"{keyword}\"{skipped_note}")
        self._report_outdated(outdated)
        self._report_no_embeddings(no_embed)
        folder = _dcs_folder()
        if folder:
            self._start_job(_DcsFind(self._dcs_seq, folder, keyword), self._on_dcs_found)
        # Properties: the card of a whole tag, or what a board feeds. Any
        # other keyword is looked up among the boards too, and finds none at
        # once; only one shaped as a board's code says it is reading.
        self._card_dbs = [db for db in targets if db not in outdated and db not in no_embed]
        self._card_latest, self._card_cache, self._props_scroll = latest_only, {}, {}
        self._home_tag = "" if semantic_mode else tag_data.tag_of(keyword)
        self._board_seq += 1
        self._boards, self._board_error, self._board_on = None, "", False
        if not self._home_tag and not semantic_mode and self._card_dbs:
            self._board_on = board_loads.looks_like(keyword)
            self._start_job(_BoardJob(self._board_seq, self._card_dbs, keyword, latest_only),
                            self._on_boards)
        self._card_tag = ""                 # the last search's card is not kept
        self._show_card(self._home_tag)

    # ── Grouped by function ──────────────────────────────────────

    def _show_rows(self):
        """Put the last search in the list: grouped by what each document is
        for (core/doc_category.py), in the order of its CATEGORIES, or as one
        list, closest match first. Within a group the search's order holds."""
        rows = self._last_rows
        if not self.chk_group.isChecked():
            self._refill([self._make_item(hit) for hit in rows])
        else:
            kinds = collections.defaultdict(list)
            for hit in rows:
                kinds[hit.category].append(hit)
            tops = []
            for cat in doc_category.CATEGORIES:
                hits = kinds.get(cat.key)
                if hits:
                    group = self._make_group(cat, str(len(hits)))
                    group.addChildren([self._make_item(hit) for hit in hits])
                    tops.append(group)
            self._refill(tops)
            total = len(rows)
            for i in range(self.result_table.topLevelItemCount()):
                self._settle_group(self.result_table.topLevelItem(i), total)
        if self._last_dcs:
            self._add_dcs_group()

    def _make_group(self, cat, count: str) -> _Group:
        group = _Group(doc_category.RANK[cat.key], f"{cat.icon}  {cat.label}  ({count})")
        group.setToolTip(0, cat.tip)
        font = group.font(0)
        font.setBold(True)
        group.setFont(0, font)
        return group

    def _settle_group(self, group, total: int):
        """Once in the tree (before, Qt ignores both): the header across every
        column, and open when it is small or the whole result is."""
        if isinstance(group, _Group):
            group.setFirstColumnSpanned(True)
            group.setExpanded(total <= _GROUP_ALL_OPEN or group.childCount() <= _GROUP_OPEN_MAX)

    def _start_job(self, job: QThread, slot):
        """Run a background job (DCS lookup, logic drawing, tag card, data
        sheets); kept referenced until it finishes."""
        self._dcs_jobs = [j for j in self._dcs_jobs if not j.isFinished()]
        job.done.connect(slot)
        self._dcs_jobs.append(job)
        job.start()

    def _on_dcs_found(self, seq: int, signals: list):
        if seq != self._dcs_seq or not signals:
            return                              # another search since, or nothing
        self._last_dcs = signals
        self._add_dcs_group()
        more = "+" if len(signals) >= _DCS_LIMIT else ""
        self.lbl_count.setText(f"{self.lbl_count.text()} — {len(signals)}{more} "
                               "signal(s) in the DCS logic")

    def _add_dcs_group(self):
        """The DCS signals found, as a group of their own: after Logic when the
        list is grouped, at the end when it is not."""
        signals = self._last_dcs
        more = "+" if len(signals) >= _DCS_LIMIT else ""
        group = self._make_group(doc_category.BY_KEY["dcs"],
                                 f"{len(signals)}{more} signal{'' if len(signals) == 1 else 's'}")
        group.addChildren([self._make_signal_item(sig) for sig in signals])
        table = self.result_table
        at = table.topLevelItemCount()
        if self.chk_group.isChecked():
            for i in range(table.topLevelItemCount()):
                other = table.topLevelItem(i)
                if isinstance(other, _Group) and other.rank > group.rank:
                    at = i
                    break
        table.setSortingEnabled(False)          # or the insert lands where the sort says
        table.insertTopLevelItem(at, group)
        self._settle_group(group, len(signals))
        table.setSortingEnabled(True)

    def _make_signal_item(self, sig: dict) -> QTreeWidgetItem:
        cpu, sheet = sig.get("cpu") or "", sig.get("sheet") or ""
        item = _Row([sig.get("name") or "", cpu, "", f"sheet {sheet}"])
        item.setData(0, _LOGIC_ROLE, sig)
        item.setToolTip(0, f"Controller {cpu}, sheet {sheet}\n{sig.get('ref')}\n"
                           "Click to draw the logic behind it; double-click to open it large.")
        return item

    def _preview_logic(self, sig: dict):
        """Draw the logic behind a DCS signal in the preview panel."""
        self._hide_page_tags()
        folder = _dcs_folder()
        if not folder:
            self._clear_preview("No DCS folder is set in Data Brain any more.")
            return
        self._clear_preview(f"Drawing the logic behind {sig.get('name')}…")
        self._logic_shown = None
        self._start_job(_DcsTree(self._preview_seq, folder, sig), self._on_logic_tree)

    def _on_logic_tree(self, seq: int, sig: dict, tree, error: str):
        if seq != self._preview_seq:
            return                              # the selection has moved on
        name = sig.get("name")
        if not tree:
            self._clear_preview(f"No logic to draw for {name}: " + (
                error or "nothing on its sheet produces it - it is an input "
                         "or comes from another sheet."))
            return
        try:
            from ui.claude_assistant import logic_diagram
            diagrams = logic_diagram.parse(tree)
        except Exception:                       # Data Brain's package failed to load
            logic_diagram, diagrams = None, None
        if not diagrams:
            lines = tree.splitlines()
            self._clear_preview(f"{name} - the logic could not be drawn; as text:\n"
                                + "\n".join(lines[:14]) + ("\n…" if len(lines) > 14 else ""))
            return
        diagram = diagrams[0]
        image, _w, _h = logic_diagram.render(diagram, 1.0, 2.0)
        image.setDevicePixelRatio(1.0)
        # A white page under the drawing, which is transparent: the panel is
        # dark under most themes.
        page = QImage(image.size(), QImage.Format_RGB32)
        page.fill(Qt.white)
        painter = QPainter(page)
        painter.drawImage(0, 0, image)
        painter.end()
        self._preview_pixmap = QPixmap.fromImage(page)
        self._preview_base = self._preview_pixmap.size()
        self._preview_notches, self._zoom_aim = 0.0, None
        self._preview_scale, self._scale_cap = 1.0, math.inf
        self._fit_preview()
        self._logic_shown = (sig.get("ref"), diagram, tree)
        self.lbl_preview.setText(f"{name} - {sig.get('cpu')}, sheet {sig.get('sheet')}. "
                                 "Ctrl+wheel to zoom; double-click to open it large.")
        if self._open_logic == sig.get("ref"):
            self._open_logic = None
            logic_diagram.show_viewer(self, diagram, tree)

    # ── Properties ───────────────────────────────────────────────

    def _show_card(self, tag: str):
        """Show tag's card in Properties ("": none, so the board searched if
        there is one): as kept from earlier in the search when it was read
        whole, else read again, its DCS logic and measurements with it."""
        self._stash_card()
        self._logic_panel.clear()
        self._card_seq += 1
        self._card_tag, self._measures_all = tag, False
        folder = _dcs_folder() if tag else ""
        self._logic_on = bool(tag and folder)
        self._measures_on = bool(tag and tag_measures.wanted(tag))
        kept = self._card_cache.get(tag) if tag else None
        if kept is not None:
            (self._cards, self._card_error, self._sheets, self.props.pictures,
             self._logic, self._logic_why, self._logic_view, self._measures) = kept
        else:
            self._cards, self._card_error, self._sheets = None, "", None
            self._logic, self._logic_why, self._logic_view, self._measures = None, "", None, None
            self.props.pictures = []
            if tag:
                self._start_job(_TagCardJob(self._card_seq, self._card_dbs, tag,
                                            self._card_latest), self._on_card)
                if self._logic_on:
                    self._start_job(_TagLogicJob(self._card_seq, folder, tag), self._on_logic)
        self._render_props()
        self._render_page_tags()            # the tag shown is marked in the page's list

    def _stash_card(self):
        """Keep the card shown for the rest of the search, once all of it is in."""
        if not self._card_tag or self._cards is None or self._sheets is None \
                or (self._logic_on and self._logic is None) \
                or (self._measures_on and self._measures is None):
            return
        self._card_cache[self._card_tag] = (
            self._cards, self._card_error, self._sheets, self.props.pictures,
            self._logic, self._logic_why, self._logic_view, self._measures)

    def _on_boards(self, seq: int, boards: list, error: str):
        if seq != self._board_seq:
            return                              # another search since
        self._boards, self._board_error = boards, error
        self._board_on = bool(boards) or (self._board_on and bool(error))
        self._render_props()

    def _on_card(self, seq: int, cards: list, error: str):
        if seq != self._card_seq:
            return                              # another search since
        self._cards, self._card_error = cards, error
        self._render_props()
        self._start_job(_TagSheetsJob(seq, cards, self._card_tag, self._card_latest),
                        self._on_sheets)
        if self._measures_on:
            self._start_job(_TagMeasuresJob(seq, [db for db, _c in cards], self._card_tag,
                                            self._card_latest, _dcs_folder()), self._on_measures)

    def _on_measures(self, seq: int, found: list):
        if seq != self._card_seq:
            return
        self._measures = found
        self._render_props()

    def _on_logic(self, seq: int, conditions: list, why: str, view):
        if seq != self._card_seq:
            return
        self._logic, self._logic_why, self._logic_view = conditions, why, view
        self._render_props()

    def _shown_view(self):
        """The logic Properties shows: a signal's, else the tag's; None when neither is there."""
        trail = self._logic_panel.trail
        return trail[-1] if trail else self._logic_view if self._card_tag else None

    def _draw_signal(self, signal, name: str):
        """Draw the logic of a signal named in Properties in the preview."""
        cpu, _, sheet = signal.sheet.partition(" ")
        self._draw_logic({"name": name, "ref": signal.ref, "cpu": cpu, "sheet": sheet})

    def _draw_logic(self, sig: dict):
        self._preview_seq += 1
        self._preview_next, self._open_logic, self._linked = None, None, None
        self._preview_logic(sig)

    def _on_sheets(self, seq: int, sheets: list):
        if seq != self._card_seq:
            return
        self._sheets = sheets
        self.props.pictures = [
            QImage(data, w, h, 3 * w, QImage.Format_RGB888).copy()
            for data, w, h in (sheet.image for _db, sheet in sheets)]
        self._render_props()

    def _render_props(self):
        """Draw the panel again: a signal of the logic, the card shown, or the board
        searched. Each keeps where it was scrolled to when another is shown."""
        self._card_rows, self._measure_rows, self._go_rows, self._board_loads = [], [], [], []
        self._props_width = self.props.picture_width()
        trail = self._logic_panel.trail
        if trail:
            body = self._back_html() + trail[-1].html()
        elif self._card_tag:
            body = (self._back_html() + self._card_html() + self._logic_html()
                    + self._measures_html() + self._sheets_html())
        else:
            body = self._board_html() if self._board_on else ""
        shown = f"signal {trail[-1].signal}" if trail else self._card_tag or ("board" if body else "")
        bar = self.props.verticalScrollBar()
        where = bar.value()
        if shown != self._props_shown:
            self._props_scroll[self._props_shown] = where
            where, self._props_shown = self._props_scroll.get(shown, 0), shown
        self.props.setVisible(bool(body))
        _show_html(self.props, body)
        bar.setValue(where)

    def _back_html(self) -> str:
        """◀ back to what was searched, over a card that is another tag's, or to
        what a signal was opened from; ✕ to close a card when the search was
        neither a tag nor a board."""
        trail = self._logic_panel.trail
        if len(trail) > 1:
            label = f"◀ {trail[-2].title}"
        elif trail and self._card_tag:
            label = f"◀ {self._card_tag}"
        elif self._home_tag:
            if self._card_tag == self._home_tag:
                return ""
            label = f"◀ {self._home_tag}"
        elif self._board_on and self._boards:
            label = "◀ " + " / ".join(b.name or b.code for _db, b in self._boards)
        else:
            label = "✕ Close"
        return f"<p style='margin:0'><a href='back:'>{html.escape(label)}</a></p>"

    def _go(self, db: str, row, box: str, text: str) -> str:
        """A link that opens row's page in the preview with box marked on it."""
        self._go_rows.append((db, row, box))
        tip = html.escape(_list_title(row.doc), quote=True)
        return f"<a href='go:{len(self._go_rows) - 1}' title='{tip}'>{html.escape(text)}</a>"

    def _board_html(self) -> str:
        """What the searched switchboard feeds, breaker by breaker, and what
        feeds it, each with the page it was read from. A load's tag opens its
        own card, where every list that names its supply speaks."""
        esc = html.escape

        def muted(text):
            return f'<span style="color:{_LOOSE_INK}">{esc(text)}</span>'

        if self._boards is None:
            return (f"<h3 style='margin-bottom:0'>{esc(self._last_keyword.strip().upper())}</h3>"
                    f"<p>{muted('Reading its load list, single line diagrams and cable lists…')}</p>")
        if not self._boards:
            return f"<p>{muted(self._board_error)}</p>" if self._board_error else ""
        out = []
        for db, b in self._boards:
            written = dict(b.written)
            title = _list_title(b.pages[0].doc) if b.pages else ""
            pages = ", ".join(self._go(db, r, b.code, f"p.{r.page}") for r in b.pages)
            out.append(f"<h3 style='margin-bottom:0'>{esc(b.name or b.code)}</h3>"
                       f"<p style='margin-top:2px'>{esc(b.code)} · {muted(title)} {pages}</p>")
            if b.typed:
                out.append(f"<p>{muted(f'{b.typed} is a section of this board: its loads are marked ▸.')}</p>")
            rows = []
            for f in b.fed_from:
                notes = [t for t in (f"via {f.via}" if f.via else "", f.rating,
                                     "in a cable list" if f.source == "cable list" else "") if t]
                line = muted(" · ".join(notes)) if notes else ""
                if f.breaker:
                    link = self._breaker_link(db, f.breaker[0], f.breaker[1], written)
                    line = f"{line} · {link}" if line else link
                rows.append(f"<tr><td><b>Fed from</b></td><td>{esc(f.board)}"
                            f"{'<br>' + line if line else ''}</td><td align='right' valign='top'>"
                            f"{self._go(db, f.row, f.row.tag, f'p.{f.row.page}')}</td></tr>")
            if b.where:
                rows.append(f"<tr><td><b>Location</b></td><td>{esc(b.where)}</td><td></td></tr>")
            if rows:
                out.append("<table width='100%' cellspacing='0' cellpadding='4'>" + "".join(rows)
                           + "</table>")
            listed = [load for load in b.loads if not load.listed]
            others = [load for load in b.loads if load.listed]
            out.append(f"<h3 style='margin-bottom:0'>Loads ({len(listed)})</h3><p style='margin-top:2px'>"
                       + muted("From the board's pages of the load list; each breaker from the "
                               "single line diagrams, each drawer from a cable list.") + "</p>"
                       "<table width='100%' cellspacing='0' cellpadding='3'>"
                       + "".join(self._load_html(db, b, load, written) for load in listed)
                       + "</table>")
            if others:
                out.append(f"<h3 style='margin-bottom:0'>Only in other lists ({len(others)})</h3>"
                           "<p style='margin-top:2px'>"
                           + muted("Another list puts these on this board; the load list does not.")
                           + "</p><table width='100%' cellspacing='0' cellpadding='3'>"
                           + "".join(self._load_html(db, b, load, written) for load in others)
                           + "</table>")
            if b.spares:
                links = ", ".join(self._go(db, r, code, code) for code, r in b.spares)
                out.append("<p>" + muted(
                    f"{len(b.spares)} breaker{'s' if len(b.spares) > 1 else ''} of the board with no "
                    "load read above: spares, the incomer, or under a tag OCR did not read.")
                    + f"<br>{links}</p>")
        out.append(f"<p>{muted('A load’s tag shows what every list says about its supply.')}</p>")
        return "".join(out)

    def _breaker_link(self, db: str, code: str, row, written: dict) -> str:
        """A breaker's link, saying so when its diagram writes it with another
        board's code: someone may look for it on that board."""
        link = self._go(db, row, code, f"CB\u00a0{code}")
        if code in written:
            link += (f' <span style="color:{_POINT_INK["Alarm"]}">'
                     f"(the diagram gives it {html.escape(written[code])}'s code)</span>")
        return link

    def _load_html(self, db: str, board, load, written: dict) -> str:
        """One load of a board: its tag (a link to its card), what it is, its
        rating, breaker and drawer, and the page that lists it."""
        esc = html.escape

        def muted(text):
            return f'<span style="color:{_LOOSE_INK}">{esc(text)}</span>'

        self._board_loads.append((db, load))
        mark = "▸ " if board.typed and any(
            code.startswith(board.typed) for code, _r in load.breakers + load.feeder) else ""
        name = f"{load.tag}-{load.motor}" if load.motor else load.tag
        about = " · ".join(t for t in (load.rating, load.duty) if t)
        parts = [muted(about)] if about else []
        parts += [self._breaker_link(db, code, row, written) for code, row in load.breakers]
        parts += [self._go(db, row, load.tag, f"drawer\u00a0{drawer}") for drawer, row in load.feeder]
        if not load.breakers and not load.feeder:
            parts.append(muted("no breaker read"))
        if load.listed:
            parts.append(muted(f"in the {load.listed}"))
        if load.elsewhere:
            text, row = load.elsewhere
            parts.append(muted("load list: ") + self._go(db, row, load.tag, text))
        source = load.rows[0]
        return (f"<tr><td>{mark}<a href='load:{len(self._board_loads) - 1}' "
                f"title='What the lists say about it'><b>{esc(name)}</b></a> "
                f"{esc(load.description)}<br>{' · '.join(parts)}</td><td align='right' valign='top'>"
                f"{self._go(db, source, load.tag, f'p.{source.page}')}</td></tr>")

    def _refit_props(self):
        if self._sheets and self.props.picture_width() != self._props_width:
            self._render_props()

    def _logic_html(self) -> str:
        """The DCS logic of the tag: what stops, inhibits or starts a motor,
        opens or closes a valve, a measurement's alarm settings and limits. A
        click draws the logic in the preview."""
        if not self._logic_on:
            return ""
        esc = html.escape

        def muted(text):
            return f'<span style="color:{_LOOSE_INK}">{esc(text)}</span>'

        if self._logic is None:
            return f"<p>{muted('Reading the DCS logic…')}</p>"
        view = self._logic_view.html() if self._logic_view else ""
        if not self._logic and not view:
            # Said only of a tag the IO list puts in the DCS: of any other, it goes without saying.
            known = any(k.label == "DCS" for _db, c in self._cards or [] for k in c.keys)
            return f"<p>{muted('DCS logic: ' + self._logic_why)}</p>" if known and self._logic_why else ""
        rows = []
        for i, c in enumerate(self._logic):
            ink = ("#DC2626" if c.label.startswith("Forced") else
                   "#D97706" if "inhibited" in c.label or c.label.startswith("DCS alarm") else "")
            style = f" style='color:{ink}'" if ink else ""
            link = (f"<a href='dcs:{i}' title='Draw the logic in the preview'>logic</a>"
                    if c.ref else "")
            rows.append(f"<tr><td{style}><b>{esc(c.label)}</b></td>"
                        f"<td>{esc(c.text)}<br>{muted(f'{c.cpu}, sheet {c.sheet}')}</td>"
                        f"<td align='right'>{link}</td></tr>")
        return ("<h3 style='margin-bottom:0'>DCS logic</h3>"
                + ("<table width='100%' cellspacing='0' cellpadding='4'>" + "".join(rows) + "</table>"
                   if rows else "") + view)

    def _measures_html(self) -> str:
        """The measurements on a machine, those that trip it first, each
        with its points and the page of the list they come from."""
        if not self._measures_on:
            return ""
        esc = html.escape

        def muted(text):
            return f'<span style="color:{_LOOSE_INK}">{esc(text)}</span>'

        if self._measures is None:
            # Said once the values are in; nothing when there are none.
            return (f"<p>{muted('Reading the measurements on it…')}</p>"
                    if self._cards is not None else "")
        db, found = next(((db, m) for db, m in self._measures if m.items), (None, None))
        if found is None:
            return ""
        items = found.items if self._measures_all else found.items[:_MEASURES_SHOWN]
        sources = "the set point lists" + (" and the DCS alarm blocks"
                                           if any(m.dcs for m in found.items) else "")
        about = (f"Unit 1's, of section {found.section}: the set point lists give Unit 1's tags only"
                 if found.twin else f"System section {found.section}, from {sources}")
        rows = []
        for m in items:
            lines = []
            for signal, keys in m.signals:
                points = []
                for kind, label, value in tag_measures.points_text(keys):
                    ink = _POINT_INK.get(kind, "")
                    style = f" style='color:{ink}'" if ink else ""
                    points.append(f"<b{style}>{esc(label)}</b> {esc(value)}")
                if points:
                    lines.append((muted(signal + ": ") if signal else "") + " · ".join(points))
            notes = [tag_measures.acts_on(m.keys)]
            if m.dcs and m.keys:
                notes.append(f"DCS: {m.dcs} ({m.dcs_where})")
            elif m.dcs:
                lines.append(f"<b>DCS alarm</b> {esc(m.dcs)}")
                notes.append(m.dcs_where)
            link = ""
            if m.keys:
                row = m.keys[0].row
                self._measure_rows.append((db, row, m.tag))
                link = (f"<a href='mrow:{len(self._measure_rows) - 1}' "
                        f"title='{esc(_list_title(row.doc), quote=True)}'>p.{row.page}</a>")
            note = "".join(f"<br>{muted(n)}" for n in notes if n)
            rows.append(f"<tr><td><b>{esc(m.tag)}</b> {muted(m.description)}<br>"
                        f"{'<br>'.join(lines)}{note}</td>"
                        f"<td align='right' valign='top'>{link}</td></tr>")
        more = len(found.items) - len(items)
        if more:
            rows.append(f"<tr><td colspan='2'><a href='more:measures'>{more} more</a></td></tr>")
        return (f"<h3 style='margin-bottom:0'>Measurements on it ({len(found.items)})</h3>"
                f"<p style='margin-top:2px'>{muted(about)}</p>"
                "<table width='100%' cellspacing='0' cellpadding='4'>" + "".join(rows) + "</table>")

    def _sheets_html(self) -> str:
        """The first page of each data sheet; a click opens it in the preview."""
        if not self._sheets:
            # Said while they are looked for; nothing when there are none.
            return (f"<p><span style='color:{_LOOSE_INK}'>Looking for data sheets…</span></p>"
                    if self._cards is not None and self._sheets is None else "")
        out, tag = ["<h3 style='margin-bottom:0'>Data sheet</h3>"], self._card_tag
        for i, (_db, sheet) in enumerate(self._sheets):
            if sheet.tag != tag:
                tag = sheet.tag
                kind, _group = tag_data.describe(tag)
                out.append(f"<p style='margin-bottom:0'><b>{html.escape(tag)}</b> "
                           f"{html.escape(kind)}</p>")
            title = html.escape(_list_title(sheet.doc))
            out.append(f"<p style='margin-bottom:2px'><a href='sheet:{i}'>{title}, "
                       f"p.{sheet.spots[0].page}</a></p>"
                       f"<p style='margin-top:0'><a href='sheet:{i}'>"
                       f"<img src='sheet:{i}' width='{self._props_width}'></a></p>")
        return "".join(out)

    def _card_html(self) -> str:
        """What matters most about the tag searched and nothing else: trip and
        alarm points, a valve's or a motor's data, each with the page of the
        list it was read from."""
        esc = html.escape

        def muted(text):
            return f'<span style="color:{_LOOSE_INK}">{esc(text)}</span>'

        def head(kind, description=""):
            what = " · ".join(t for t in (kind, description) if t)
            return (f"<h3 style='margin-bottom:0'>{esc(self._card_tag)}</h3>"
                    f"<p style='margin-top:2px'>{esc(what)}</p>")

        kind, _group = tag_data.describe(self._card_tag)
        if self._cards is None:
            return head(kind) + f"<p>{muted('Reading the lists…')}</p>"
        cards = [(db, c) for db, c in self._cards if c.keys]
        out = []
        for db, card in cards:
            out.append(head(card.kind, card.description))
            if len(cards) > 1:
                out.append(f"<p>{muted(os.path.basename(db))}</p>")
            rows, sources = [], []
            for key in card.keys:
                self._card_rows.append((db, key.row))
                title = _list_title(key.row.doc)
                if title not in sources:
                    sources.append(title)
                ink = next((c for word, c in _POINT_INK.items() if key.label.startswith(word)), "")
                style = f" style='color:{ink}'" if ink else ""
                note = f"<br>{muted(key.note)}" if key.note else ""
                rows.append(
                    f"<tr><td{style}><b>{esc(key.label)}</b></td>"
                    f"<td><b>{esc(key.value)}</b>{note}</td>"
                    f"<td align='right'><a href='row:{len(self._card_rows) - 1}' "
                    f"title='{esc(title, quote=True)}'>p.{key.row.page}</a></td></tr>")
            out.append("<table width='100%' cellspacing='0' cellpadding='4'>" + "".join(rows)
                       + "</table><p>" + muted("From " + "; ".join(sources)) + "</p>")
        if not cards:
            out.append(head(kind, next((c.description for _db, c in self._cards if c.description), "")))
            scans = sum(c.scans for _db, c in self._cards)
            text = "No set point or rating for it in the lists of this database."
            if scans:
                text += f" {scans} list page{'s' if scans > 1 else ''} naming it could not be read: scanned."
            out.append(f"<p>{muted(text)}</p>")
        if self._card_error:
            out.append(f"<p>{muted(self._card_error)}</p>")
        return "".join(out)

    def _on_props_link(self, url):
        """A value's page, a data sheet, a board's or a load's row: show it in
        the preview, the tag boxed, whether or not the document is among the
        results. A load's tag shows its card; ◀ goes back to what was searched.
        What a link of the logic does, ui/logic_panel.py says."""
        kind, _, number = url.toString().partition(":")
        if kind == "back":
            if not self._logic_panel.back():
                self._show_card(self._home_tag)
            return
        if kind == "logic":
            view = self._shown_view()
            if view is not None:
                self._logic_panel.follow(view, number)
            return
        if kind == "load":
            try:
                db, load = self._board_loads[int(number)]
            except (ValueError, IndexError):
                return
            self._open_row(db, load.rows[0], load.tag)
            self._show_card(load.tag)
            return
        if kind == "more":
            self._measures_all = True
            self._render_props()
            return
        if kind == "dcs":
            try:
                c = (self._logic or [])[int(number)]
            except (ValueError, IndexError):
                return
            self._draw_logic({"name": c.name, "ref": c.ref, "cpu": c.cpu, "sheet": c.sheet})
            return
        box = self._card_tag
        try:
            if kind == "mrow":                  # a measurement's: box that, not the machine
                db, source, box = self._measure_rows[int(number)]
            elif kind == "go":                  # a board's: box what the link names
                db, source, box = self._go_rows[int(number)]
            else:
                db, source = {"row": self._card_rows, "sheet": self._sheets or []}[kind][int(number)]
        except (KeyError, ValueError, IndexError):
            return
        self._open_row(db, source, box, kind == "sheet")

    def _open_row(self, db: str, source, box: str, is_sheet: bool = False):
        """Show a list row's page, or a data sheet, in the preview, box marked:
        on the row's own page, though the tag may have a place on another."""
        page = source.spots[0].page if is_sheet else source.page
        hit = _Hit(source.doc, source.path, ".pdf", "", 0, None, 0, db, "", False, str(page))
        self._preview_seq += 1
        self._preview_next, self._open_logic = None, None
        self._leave_page_tags(hit)
        self._clear_preview(f"Opening page {page} of {_list_title(source.doc)}…")
        self._preview_hit, self._linked, self._linked_sheet = hit, hit, is_sheet
        self._preview_query = box
        self._queue_preview(_PreviewJob(self._preview_seq, hit, box,
                                        list(source.spots) if is_sheet else None,
                                        whole=self._whole(), page=0 if is_sheet else page,
                                        room=self._crop_room()))

    def _on_sheet(self) -> bool:
        """Whether the preview holds a data sheet opened from the panel; ◀ ▶
        then turn its pages."""
        return self._linked_sheet and self._preview_hit is not None \
            and self._preview_hit is self._linked

    def _whole(self) -> bool:
        return self.btn_whole.isChecked() or self._on_sheet()

    def _on_mode_changed(self):
        semantic_mode = self.mode_selector.currentData() == "semantic"
        self.search_input.setPlaceholderText(
            "Describe what you mean (any language)..." if semantic_mode
            else "Enter keyword or KKS tag...")
        if not semantic_mode:
            self.lbl_semantic_hint.setVisible(False)
            return
        # Tell the user which device semantic will run on and whether it is worth it.
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            import core.semantic as semantic
            status, msg = semantic.advice()
        except Exception as e:
            status, msg = "unavailable", f"Semantic unavailable: {e}"
        finally:
            QApplication.restoreOverrideCursor()
        colour = {"GPU": "#15803d", "CPU": "#b45309"}.get(status, "#dc2626")
        icon = {"GPU": "⚡", "CPU": "🐢"}.get(status, "⚠")
        self.lbl_semantic_hint.setStyleSheet(
            f"font-size: 12px; padding: 2px 2px; color: {colour};")
        self.lbl_semantic_hint.setText(f"{icon}  {status}  —  {msg}")
        self.lbl_semantic_hint.setVisible(True)

    def _report_no_embeddings(self, dbs: list):
        """Explain, once a session for each, that a database carries no vectors."""
        new = [db for db in dbs if db not in self._no_embed_reported]
        if not new:
            return
        self._no_embed_reported.update(new)
        listed = "\n".join(f"  • {db}" for db in new)
        QMessageBox.information(
            self, "No Semantic Index",
            "Semantic search needs the embeddings that Create DB writes when "
            "Semantic is ticked, and these databases were built without them:\n\n"
            f"{listed}\n\n"
            "Rebuild them from Tools → Create DB with Semantic ticked (an incremental "
            "run tops up the files already indexed), or use Keyword search instead.",
        )

    def _report_outdated(self, dbs: list):
        """Explain, once a session for each, why a database was skipped, and
        offer to take it off the list."""
        new = [db for db in dbs if db not in self._outdated_reported]
        if not new:
            return
        self._outdated_reported.update(new)
        listed = "\n".join(f"  • {db}" for db in new)
        reply = QMessageBox.question(
            self, "Database Needs Rebuilding",
            "DB Search reads the page numbers, latest revisions and KKS tags that "
            "Create DB indexes, and these databases were built without them:\n\n"
            f"{listed}\n\n"
            "Rebuild them from Tools → Create DB — into a new file, or with "
            "Incremental unticked, because an incremental run leaves the files it "
            "has already indexed as they were. Until then they are skipped.\n\n"
            "Remove them from DB Search's list now? The files themselves are not touched.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if reply == QMessageBox.Yes:
            self.db_paths = [p for p in self.db_paths if p not in new]
            _save_db_list(self.db_paths)
            self._refresh_selector()

    def _make_item(self, hit: _Hit) -> QTreeWidgetItem:
        rev = f"{hit.revision} (superseded)" if hit.superseded else hit.revision
        source = doc_source.source_label(hit.is_scanned, hit.ocr)
        item = _Row([hit.name, hit.system_code, rev, hit.pages])
        item.setData(_COL_PAGES, _PAGE_COUNT_ROLE, len(doc_source.page_set(hit.pages)))
        item.setData(0, Qt.UserRole, hit.db)
        item.setData(0, _PATH_ROLE, hit.path)
        item.setData(0, _HIT_ROLE, hit)
        tip = f"{hit.path}\nSource: {source} - " + \
            doc_source.source_tip(hit.is_scanned, hit.ocr, hit.page_count)
        if hit.copies:
            tip += "\n\nIdentical copies, shown as this one row:\n" + "\n".join(hit.copies)
        item.setToolTip(0, tip)
        if hit.pages:                             # the whole list, however narrow the column
            item.setToolTip(_COL_PAGES, hit.pages)
        if hit.superseded:
            item.setToolTip(_COL_REV, "A later revision of this document is in the database.")
        if hit.loose:
            # Mid grey reads on the light and the dark results trees alike.
            font = item.font(0)
            font.setItalic(True)
            for col in range(len(_COLUMNS)):
                item.setFont(col, font)
                item.setForeground(col, QColor(_LOOSE_INK))
            item.setToolTip(0, f"{tip}\n{_LOOSE_TIP}")
        return item

    def _copy_name(self):
        item = self.result_table.currentItem()
        if item is not None and not isinstance(item, _Group):
            QApplication.clipboard().setText(item.text(0))
            orig = self.copy_name_btn.text()
            self.copy_name_btn.setText("✅ Copied")
            QTimer.singleShot(1200, lambda: self.copy_name_btn.setText(orig))
        else:
            self.lbl_count.setText("Select a file first.")

    def _open_file(self, item: QTreeWidgetItem, _column: int):
        sig = item.data(0, _LOGIC_ROLE)
        if sig is not None:
            shown = self._logic_shown
            if shown is not None and shown[0] == sig.get("ref"):
                from ui.claude_assistant import logic_diagram
                logic_diagram.show_viewer(self, shown[1], shown[2])
            else:
                self._open_logic = sig.get("ref")   # opened once it is drawn
            return
        db_path = item.data(0, Qt.UserRole)
        if not db_path:
            return  # a group's header: nothing to open
        self._open_path(db_path, item.data(0, _PATH_ROLE))

    def _open_path(self, db_path: str, relative_path: str):
        try:
            abs_path = _absolute_path(db_path, relative_path)
            if abs_path:
                if os.path.exists(abs_path):
                    os.startfile(abs_path)
                else:
                    QMessageBox.warning(self, "Not Found", f"File not found:\n{abs_path}")
            else:
                QMessageBox.warning(self, "Error", "BASE_PATH not found in database.")
        except Exception as e:
            QMessageBox.critical(self, "Error", f"Failed to open file: {e}")

    # ── Preview ──────────────────────────────────────────────────

    def _clear_preview(self, text: str = "Select a result to see where the keyword is "
                                         "on its page."):
        self._preview_hit, self._spots, self._spot_index = None, [], 0
        self._preview_pixmap, self._zoom_aim = None, None
        self._logic_shown, self._preview_room = None, None
        self._sharpen_timer.stop()
        self._reshape_timer.stop()
        self._fit_preview()
        self.lbl_preview.setStyleSheet(_CAPTION_PLAIN)
        self.lbl_preview.setText(text)
        self.btn_prev_spot.setEnabled(False)
        self.btn_next_spot.setEnabled(False)
        self.btn_whole.setEnabled(False)

    def _preview_item(self, item):
        """Show where the keyword is on the page of the row just selected."""
        self._preview_seq += 1                  # whatever is still drawing is stale now
        self._preview_next = None               # and so is whatever was waiting
        self._open_logic = None
        sig = item.data(0, _LOGIC_ROLE) if item is not None else None
        if sig is not None:
            self._preview_logic(sig)
            self._logic_panel.show_found(_dcs_folder(), sig["ref"])
            return
        hit = item.data(0, _HIT_ROLE) if item is not None else None
        if hit is None:                         # nothing selected, or a group header
            self._clear_preview()
            self._hide_page_tags()
            return
        ext = os.path.splitext(hit.path)[1].lower()
        if ext not in hit_preview.PDF + hit_preview.IMAGES:
            self._clear_preview(f"No preview for {ext or 'this'} files - double-click to open.")
            self._hide_page_tags()
            return
        self._leave_page_tags(hit)
        self._clear_preview("Finding the keyword on the page…")
        self._preview_hit, self._preview_query = hit, self._last_keyword
        self._queue_preview(_PreviewJob(self._preview_seq, hit, self._last_keyword,
                                        whole=self.btn_whole.isChecked(),
                                        room=self._crop_room()))

    def _step_spot(self, step: int):
        if len(self._spots) > 1:
            self._spot_index = (self._spot_index + step) % len(self._spots)
            self._render_spot()

    def _render_spot(self):
        """Draw the current spot again: another place, Whole page toggled, or
        the panel's new shape."""
        if self._preview_hit is None or not self._spots:
            return
        self._preview_seq += 1
        self._queue_preview(_PreviewJob(self._preview_seq, self._preview_hit,
                                        self._preview_query, self._spots,
                                        self._spot_index, self._whole(),
                                        room=self._crop_room()))

    def _crop_room(self) -> tuple:
        """The (width, height) a crop is shaped for: the panel as it is without
        scroll bars, less the margin _preview_shown keeps."""
        size = self.preview_scroll.maximumViewportSize()
        return (size.width() - 4, size.height() - 4)

    def _reshape_preview(self):
        """Once a resize of the panel stops, draw the crop again shaped like
        the panel, so it fills it again. Not a whole page, which has no more
        to show, nor a view zoomed in, which keeps its zoom."""
        room = self._preview_room
        if room is None or self._preview_pixmap is None or self._preview_hit is None \
                or not self._spots or self._whole() or self._preview_notches \
                or not self._spots[self._spot_index].marked:
            return
        now = self._crop_room()
        if abs(now[0] - room[0]) > 4 or abs(now[1] - room[1]) > 4:
            self._render_spot()

    def _queue_preview(self, job: _PreviewJob):
        """Start job, or keep it as the next one while another runs. PyMuPDF
        is used from one thread at a time."""
        self._preview_jobs = [j for j in self._preview_jobs if not j.isFinished()]
        if self._preview_jobs:
            self._preview_next = job
            return
        job.done.connect(self._on_preview)
        job.finished.connect(self._on_preview_job_finished)
        self._preview_jobs.append(job)
        job.start()

    def _on_preview_job_finished(self):
        job, self._preview_next = self._preview_next, None
        if job is not None:
            QTimer.singleShot(0, lambda: self._queue_preview(job))

    def _on_preview(self, seq: int, spots, index: int, image, scale: float, room):
        if seq != self._preview_seq:
            return                              # the selection has moved on
        if spots is None:
            hit = self._preview_hit
            self._clear_preview(str(image))
            self._preview_hit = hit
            self._hide_page_tags()
            return
        self._spots, self._spot_index = spots, index
        data, w, h = image
        pixmap = QPixmap.fromImage(QImage(data, w, h, 3 * w, QImage.Format_RGB888).copy())
        if scale > 1 and self._preview_pixmap is not None:
            # The same picture drawn finer for the zoom: same place, same size.
            self._preview_scale = w / self._preview_base.width()
            if self._preview_scale < scale * 0.97:      # the renderer's limit
                self._scale_cap = self._preview_scale
            self._preview_pixmap = pixmap
            self._fit_preview()
            return
        self._preview_pixmap = pixmap
        self._preview_base = pixmap.size()
        self._preview_room = room               # drawn finer later, the same part
        self._preview_notches, self._zoom_aim = 0.0, None
        self._preview_scale, self._scale_cap = 1.0, math.inf
        self._fit_preview()
        self.btn_prev_spot.setEnabled(len(spots) > 1)
        self.btn_next_spot.setEnabled(len(spots) > 1)
        self.btn_whole.setEnabled(not self._on_sheet())     # always whole
        # A page shown unmarked looks like a fault unless the reason stands out.
        self.lbl_preview.setStyleSheet(_CAPTION_PLAIN if spots[index].marked or self._on_sheet()
                                       else _CAPTION_UNMARKED)
        caption = self._caption(spots[index], index, len(spots))
        if self._linked is not None and self._preview_hit is self._linked:
            # Not the row selected: say whose page it is.
            caption = f"{_list_title(self._linked.name)} - {caption}"
        elif self._preview_query != self._last_keyword:
            caption = f"{self._preview_query} - {caption}"      # a tag clicked under it
        self.lbl_preview.setText(caption)
        hit = self._preview_hit
        self._update_page_tags(hit.db, hit.path, spots[index].page)

    def _caption(self, spot, index: int, count: int) -> str:
        if self._on_sheet():
            return f"Page {spot.page}" + (f" ({index + 1} of {count})" if count > 1 else "")
        if spot.marked:
            where = f"Page {spot.page}"
            return where + (f" - place {index + 1} of {count}" if count > 1 else "")
        if self._last_semantic and self._preview_query == self._last_keyword:
            why = "a meaning match has no single place to mark"
        elif not self._preview_hit.pages:
            why = "it matched the file name"
        elif kks.search_globs(self._preview_query):
            why = ("this tag was read by OCR and the database has no position for it - "
                   "rebuild it (with OCR drawings for drawings) to mark it")
        else:
            why = ("this page's text was read by OCR, where only KKS tags keep "
                   "their position")
        return f"Page {spot.page}, not marked: {why}."

    # ── The tags on the page shown ───────────────────────────────

    def _update_page_tags(self, db: str, path: str, page: int):
        """List the tags of the page the preview now shows; read again only
        for another page."""
        if (db, path, page) == self._tags_key:
            return
        self._tags_seq += 1
        self._tags_key, self._page_tags = (db, path, page), None
        self._start_job(_PageTagsJob(self._tags_seq, db, path, page), self._on_page_tags)

    def _leave_page_tags(self, hit):
        """A file other than the list's is being opened: the list is emptied
        until its page is shown, so no tag is taken for one on the new page.
        It keeps its room meanwhile: the new page's crop is shaped for the
        panel above it, which then changes only if the new list is taller or
        shorter."""
        if self._tags_key is not None and self._tags_key[:2] != (hit.db, hit.path):
            self._tags_seq += 1
            self._tags_key, self._page_tags = None, None
            self.page_tags.clear()

    def _hide_page_tags(self):
        self._tags_seq += 1
        self._tags_key, self._page_tags = None, None
        self.page_tags.setVisible(False)

    def _on_page_tags(self, seq: int, found):
        if seq != self._tags_seq:
            return                              # the preview has moved on
        self._page_tags = found
        self.page_tags.verticalScrollBar().setValue(0)
        self._render_page_tags()
        if not self.page_tags.isHidden():
            self._fit_page_tags()
        # A list taller or shorter than the last changes the page's room: its
        # crop is drawn again now rather than once the resize timer runs out.
        QTimer.singleShot(0, self._reshape_preview)

    def _fit_page_tags(self):
        """The list only as tall as its tags, a third of the column at most and
        scrolled beyond; the rest is the page's, whose crop is then drawn again
        to fill it (_reshape_preview). Fitted for a new page only, so a list
        dragged taller keeps its height while its tags are clicked."""
        tb = self.page_tags
        frame = 2 * tb.frameWidth()
        doc = tb.document().clone()
        doc.setTextWidth(max(1, self.preview_split.width() - frame))
        total = sum(self.preview_split.sizes())
        need = min(math.ceil(doc.size().height()) + frame + 2, total // 3)
        self.preview_split.setSizes([total - need, need])

    def _render_page_tags(self):
        """The page's tags by what they are, the one Properties shows marked."""
        found = self._page_tags
        if not found or not found.total:
            self.page_tags.setVisible(False)
            return
        esc = html.escape
        parts = [f"<p style='margin:0'><b>Tags on page {found.page}</b> "
                 f"<span style='color:{_LOOSE_INK}'>{found.total} - click one to mark it "
                 "and see what the lists say</span></p>"]
        for label, tags in found.groups:
            links = []
            for tag in tags:
                text = esc(tag)
                if tag == self._card_tag:
                    text = f"<span style='background-color:#FDE68A; color:#111827'>{text}</span>"
                links.append(f"<a href='ptag:{tag}'>{text}</a>")
            parts.append(f"<p style='margin:6px 0 0 0'><b>{esc(label)}</b> "
                         f"<span style='color:{_LOOSE_INK}'>{len(tags)}</span><br>"
                         + " &nbsp; ".join(links) + "</p>")
        bar = self.page_tags.verticalScrollBar()
        where = bar.value()
        _show_html(self.page_tags, "".join(parts))
        bar.setValue(where)
        self.page_tags.setVisible(True)

    def _on_page_tag(self, url):
        """A tag under the preview: mark it on the page shown, and show its card."""
        kind, _, tag = url.toString().partition(":")
        hit = self._preview_hit
        if kind != "ptag" or not tag or self._tags_key is None or hit is None \
                or self._tags_key[:2] != (hit.db, hit.path):
            return
        page = self._tags_key[2]
        shown = hit._replace(pages=str(page), loose=False)
        linked = self._linked is not None and hit is self._linked
        self._preview_seq += 1
        self._preview_next, self._open_logic = None, None
        self._preview_hit, self._preview_query = shown, tag
        if linked:                              # still a list page opened from Properties
            self._linked, self._linked_sheet = shown, False
        self._queue_preview(_PreviewJob(self._preview_seq, shown, tag,
                                        whole=self.btn_whole.isChecked(), page=page,
                                        room=self._crop_room()))
        self._show_card(tag)

    def _preview_shown(self) -> QSize:
        """The size the picture is painted at: the panel's width, never
        enlarged, times the zoom."""
        base = self._preview_base
        room = self.preview_scroll.viewport().width() - 4
        fit = min(1.0, room / base.width()) if room > 0 else 1.0
        zoom = _ZOOM_STEP ** self._preview_notches
        return (base * (fit * zoom)).expandedTo(QSize(1, 1))

    def _fit_preview(self, anchor=None, at=None):
        """Lay the picture out at its zoom. With anchor, a point of the panel,
        the place at of the picture (fractions across and down) is scrolled
        under it."""
        room = self.preview_scroll.viewport().size()
        if self._preview_pixmap is None:
            self.preview_image.set_picture(None, QSize(), room)
            return
        self.preview_image.set_picture(self._preview_pixmap, self._preview_shown(), room)
        if anchor is not None:
            r = self.preview_image.picture_rect()
            self.preview_scroll.horizontalScrollBar().setValue(
                round(r.x() + at[0] * r.width() - anchor.x()))
            self.preview_scroll.verticalScrollBar().setValue(
                round(r.y() + at[1] * r.height() - anchor.y()))

    def _zoom_preview(self, delta: int, anchor):
        """Ctrl+wheel: zoom about the mouse; draw finer once the wheel stops.

        The place under the mouse is taken once and kept until the mouse moves
        or the user scrolls. Taken afresh each notch, it drifts: a picture
        shorter than the panel sits at its top and cannot be scrolled to hold
        it, and a scroll bar appearing narrows the panel and clamps the scroll."""
        if self._preview_pixmap is None or not delta:
            return
        lo, hi = _ZOOM_NOTCHES
        notches = min(max(self._preview_notches + delta / 120, lo), hi)
        if abs(notches) < 0.1:
            notches = 0.0                       # back to the panel's width exactly
        if notches == self._preview_notches:
            return
        if self._zoom_aim is not None and self._zoom_aim[0] == anchor:
            at = self._zoom_aim[1]
        else:
            r = self.preview_image.picture_rect()
            h = self.preview_scroll.horizontalScrollBar().value()
            v = self.preview_scroll.verticalScrollBar().value()
            at = ((anchor.x() + h - r.x()) / max(1, r.width()),
                  (anchor.y() + v - r.y()) / max(1, r.height()))
        self._preview_notches = notches
        self._zoom_aim = (QPoint(anchor), at)
        self._fit_preview(anchor, at)
        self._sharpen_timer.start()

    def _sharpen_preview(self):
        """Draw the picture again finer when it is shown larger than its pixels:
        a whole A1 sheet is first drawn 1600 px across, where a tag's letters
        are a few pixels tall."""
        if self._preview_pixmap is None or self._preview_hit is None or not self._spots:
            return
        want = self._preview_shown().width() / self._preview_base.width()
        if want <= self._preview_scale * 1.1 or self._preview_scale >= self._scale_cap:
            return
        self._preview_seq += 1
        self._queue_preview(_PreviewJob(self._preview_seq, self._preview_hit,
                                        self._preview_query, self._spots,
                                        self._spot_index, self._whole(),
                                        scale=math.ceil(want * 2) / 2,
                                        room=self._preview_room))


class IndexSearchWindow(QDialog):
    """Dialog wrapper — giữ lại cho backward compatibility."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setStyleSheet(qss_hud_metal_header_feel() + qss_white_results())
        self.setWindowTitle("Search Indexed Databases")
        self.resize(960, 560)
        screen = QApplication.primaryScreen().availableGeometry()
        self.move(
            screen.center().x() - self.width() // 2,
            screen.center().y() - self.height() // 2,
        )
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(IndexSearchWidget(self))
