"""
ui/index_search_window.py — the DB Search tab: search a database built by Create DB.

It reads the core/create_index_v3.py schema -- files, chunks with the pages
they sit on, doc_revisions and kks_tags -- and always opens it read-only. A
database without those tables (one from the old create_index2.1, or from
Create DB before pages, revisions and KKS tags were indexed) is not searched
in part: the tab says it needs rebuilding and offers to drop it from the list.

A click on a result opens its page in a window of its own, the keyword framed in
red (ui/hit_viewer.py), as a citation opens in Data Brain; while that window is
open it goes along as the arrow keys move through the list. A DCS signal's logic
opens in its window the same way. A double-click opens the file itself.

Properties, beside the list, shows what the lists say about a searched KKS tag
(core/tag_data.py and the modules it calls), or what a searched switchboard feeds
(core/board_loads.py). A tag clicked there or beside a page shows its own card, and
◀ goes back to what was searched; a page number opens that page.
"""
import collections
import html
import os
import json
import re
import sqlite3
from typing import NamedTuple

from PySide6.QtWidgets import (
    QDialog, QWidget, QVBoxLayout, QHBoxLayout, QPushButton, QComboBox,
    QLineEdit, QTreeWidget, QTreeWidgetItem, QFileDialog,
    QMessageBox, QApplication, QLabel, QCheckBox, QStyledItemDelegate,
    QSplitter, QTextBrowser, QToolTip,
)
from PySide6.QtCore import Qt, QTimer, QEvent, QPoint, QRect, QThread, Signal
from PySide6.QtGui import QAction, QColor, QCursor, QImage, QTextDocument

import paths
from core import (board_loads, doc_category, doc_source, fts_search, hit_preview, kks,
                  tag_data, tag_dcs, tag_measures, tag_sheets)
from ui import logic_panel, themes
from ui.hit_viewer import Hit, HitViewer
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
_NAME_SHARE = 5         # Name gets this part of a wide screen, where that is more

_SPLIT = 5, 2           # the results and Properties share the tab's width so
_NAMES_SEEN = 240       # of the results' width, left beside the page window
_PAGE_MIN = 1000        # and the least width it is given so

# Pages sorts by how many pages carry the keyword -- the document that mentions
# it most -- rather than by the text "1–7, 9" (which would compare "1" with "3").
_PAGE_COUNT_ROLE = Qt.UserRole + 2
# The _Hit a row shows.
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
        # The DCS signals found for the last search, the search they belong to
        # and the threads still running.
        self._last_dcs: list = []
        self._dcs_seq = 0
        self._dcs_jobs: list = []
        # The windows a row opens, each used again for the next: a result's page
        # and the sheet that makes a signal (ui/logic_sheet.py). open_soon opens
        # the page once a click is not a double one.
        self._viewer = None
        self._sheet_window = None
        self._open_soon = QTimer(self)
        self._open_soon.setSingleShot(True)
        self._open_soon.timeout.connect(lambda: self._viewer.bring_up())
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
        self._props_width = 0               # the width they were last drawn at
        self._props_timer = QTimer(self)    # the sheets are drawn again at a new width
        self._props_timer.setSingleShot(True)
        self._props_timer.setInterval(150)
        self._props_timer.timeout.connect(self._refit_props)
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
            "the keyword come too; click one to see its logic.\n"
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
        head.setToolTip(0, "Click to see where it is on its page; double-click to open the file;\n"
                           "hover for the file's path" + sort_tip)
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
        header.resizeSection(0, max(_COL_WIDTHS[0], self.screen().size().width() // _NAME_SHARE))

        # ── Properties: what the lists say about a KKS tag, and its data
        # sheets, or what a switchboard feeds; shown only when there is one ──
        self.props = _PropsView(lambda link: self._logic_panel.choices(self._shown_view(), link))
        self.props.installEventFilter(self)
        self.props.anchorClicked.connect(self._on_props_link)
        self.props.setMinimumWidth(200)
        self.props.setVisible(False)

        self.splitter = QSplitter(Qt.Horizontal)
        self.splitter.addWidget(self.result_table)
        self.splitter.addWidget(self.props)
        for i, share in enumerate(_SPLIT):
            self.splitter.setStretchFactor(i, share)
        self.splitter.setSizes([200 * share for share in _SPLIT])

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
        self.result_table.itemClicked.connect(self._on_click)
        self.result_table.currentItemChanged.connect(
            lambda current, _previous: self._on_current(current))
        self.result_table.installEventFilter(self)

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
        that database off the list instead of selecting it. Also the results' keys,
        Enter to open a row's window and Esc to close it, and the data sheets in
        Properties, fitted to its width."""
        if obj is getattr(self, "result_table", None) and event.type() == QEvent.KeyPress:
            item = self.result_table.currentItem()
            if event.key() in (Qt.Key_Return, Qt.Key_Enter) and item is not None:
                if self._show_item(item):
                    self._viewer.bring_up()
                return True
            if event.key() == Qt.Key_Escape and self._page_open():
                self._viewer.close()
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
                           "Click to see the logic behind it.")
        return item

    # ── The windows a row opens ──────────────────────────────────

    def _on_current(self, item):
        """Another row is selected: a signal's card shows in Properties, and a window
        that is open goes along with the arrow keys. The mouse says what it wants when
        its button is let go (_on_click)."""
        self._open_soon.stop()
        if item is None:
            return
        sig = item.data(0, _LOGIC_ROLE)
        if sig is not None:
            self._logic_panel.show_found(_dcs_folder(), sig["ref"])
        if not QApplication.mouseButtons():
            self._show_item(item, opening=False)

    def _on_click(self, item, _column: int):
        """A click opens the row's window. One not open yet waits until the click cannot be
        the first of two: it would open under the mouse, and take the second."""
        if self._show_item(item) and not self._viewer.isVisible():
            self._open_soon.start(QApplication.doubleClickInterval())

    def _show_item(self, item, opening: bool = True) -> bool:
        """Turn a window to a row: a result's page with the keyword framed, or a signal's
        logic; without opening, only one that is open. True when the page window has been
        given a page, for the caller to bring it up."""
        sig, hit = item.data(0, _LOGIC_ROLE), item.data(0, _HIT_ROLE)
        if sig is not None:
            self._draw_logic(sig, opening)
        if hit is None or not opening and not self._page_open():
            return False
        ext = os.path.splitext(hit.path)[1].lower()
        if ext not in hit_preview.PDF + hit_preview.IMAGES:
            if opening:
                QToolTip.showText(QCursor.pos(), f"No page to show of {ext or 'this'} files: "
                                                 "double-click to open it.", self.result_table)
            return False
        self._page_window().show_hit(Hit(
            hit.db, hit.path, self._last_keyword, hit.pages, hit.loose,
            unmarked="a meaning match has no single place to frame" if self._last_semantic else "",
            superseded=(hit.revision or "") if hit.superseded else None))
        return True

    def _page_window(self) -> HitViewer:
        if self._viewer is None:
            # A child of the main window, or the theme's stylesheet repaints it.
            self._viewer = HitViewer(self.window())
            self._viewer.tag_clicked.connect(self._show_card)
            self._stand(self._viewer)
        return self._viewer

    def _stand(self, window):
        """Put the page window over the results: clear of Properties, which is read along
        with the page, of the names the results begin with and of the search line above
        them. Where there is no room for that it opens in the middle, as any window does."""
        area, corner = self.screen().availableGeometry(), self.splitter.mapToGlobal(QPoint())
        edge = corner.x() + self.splitter.width() * _SPLIT[0] // sum(_SPLIT) - 16   # for its border
        width = min(max(window.width(), area.width() // 2), edge - corner.x() - _NAMES_SEEN)
        if width >= _PAGE_MIN:
            lowest = area.bottom() - window.height() - 40                           # and its title
            window.resize(width, window.height())
            window.move(edge - width, max(area.y(), min(corner.y(), lowest)))

    def _page_open(self) -> bool:
        return self._viewer is not None and self._viewer.isVisible()

    def _logic_open(self) -> bool:
        return self._sheet_window is not None and self._sheet_window.isVisible()

    def _sheet(self):
        """The window a signal's sheet shows in, made the first time; None when its module
        cannot be loaded, which is told."""
        if self._sheet_window is None:
            try:
                from ui.logic_sheet import LogicSheetWindow
            except Exception as e:              # noqa: BLE001 -- a broken install
                QMessageBox.warning(self, "DCS logic", f"The logic sheet window could not be loaded: {e}")
                return None
            # A child of the main window, as the page window is, or the theme's stylesheet repaints it.
            self._sheet_window = LogicSheetWindow(self.window())
            self._sheet_window.card.connect(lambda ref: self._logic_panel.show_found(_dcs_folder(), ref))
            self._sheet_window.settled.connect(self.unsetCursor)
            self._stand(self._sheet_window)
        return self._sheet_window

    def _draw_logic(self, sig: dict, opening: bool = True):
        """Show the sheet that makes a DCS signal, the signal marked on it; without opening,
        only in a window that is open."""
        folder = _dcs_folder()
        if not folder or not sig.get("ref") or not opening and not self._logic_open():
            return
        window = self._sheet()
        if window is None:
            return
        if opening and not window.isVisible():
            self.setCursor(Qt.BusyCursor)       # it opens once drawn, a second the first time
        window.show_signal(folder, sig["ref"], sig.get("name") or "", bring_up=opening)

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

    def _draw_signal(self, signal, name: str, opening: bool):
        """Draw the logic of a signal named in Properties."""
        cpu, _, sheet = signal.sheet.partition(" ")
        self._draw_logic({"name": name, "ref": signal.ref, "cpu": cpu, "sheet": sheet}, opening)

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
        """A link that opens row's page with box framed on it."""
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
        click draws the logic."""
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
            link = f"<a href='dcs:{i}' title='Draw the logic'>logic</a>" if c.ref else ""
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
        """The first page of each data sheet; a click opens it."""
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
        """A value's page, a data sheet, a board's or a load's row: open it, the
        tag framed, whether or not the document is among the results. A load's
        tag shows its card; ◀ goes back to what was searched. What a link of the
        logic does, ui/logic_panel.py says."""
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
            if self._page_open():               # the card is what was asked for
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
        """Open a list row's page, or a data sheet's first, box framed on it: on that
        page, though the tag may have a place on another."""
        page = source.spots[0].page if is_sheet else source.page
        window = self._page_window()
        window.show_hit(Hit(db, source.path, box, str(page), page=page, spots=tuple(
            s for s in source.spots if s.marked) or tuple(source.spots[:1]) if is_sheet else ()))
        window.bring_up()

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
        self._open_soon.stop()                  # two clicks: the file, not its page
        db_path = item.data(0, Qt.UserRole)
        if not db_path:
            return  # a group's header, or a signal: the first click drew it
        self._open_path(db_path, item.data(0, _PATH_ROLE))

    def _open_path(self, db_path: str, relative_path: str):
        try:
            abs_path = hit_preview.absolute_path(db_path, relative_path)
            if abs_path:
                if os.path.exists(abs_path):
                    os.startfile(abs_path)
                else:
                    QMessageBox.warning(self, "Not Found", f"File not found:\n{abs_path}")
            else:
                QMessageBox.warning(self, "Error", "BASE_PATH not found in database.")
        except Exception as e:
            QMessageBox.critical(self, "Error", f"Failed to open file: {e}")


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
