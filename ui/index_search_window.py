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

Beside the list, ui/equipment_panel.py shows what is known about a KKS tag or a
switchboard that was searched; a tag clicked there or beside a page shows its own cards.
"""
import collections
import os
import json
import sqlite3
from typing import NamedTuple

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QComboBox,
    QLineEdit, QTreeWidget, QTreeWidgetItem, QFileDialog,
    QMessageBox, QApplication, QCheckBox, QMenu, QStackedWidget, QStyledItemDelegate,
    QToolTip,
)
from PySide6.QtCore import Qt, QTimer, QEvent, QPoint, QRect
from PySide6.QtGui import QCursor

import paths
from core import doc_category, doc_naming, doc_source, fts_search, hit_preview, kks, long_paths, tag_sheets
from core.workers import Job
from ui import icons, kit, logic_panel, rows, themes, ui_state
from ui.equipment_panel import EquipmentPanel
from ui.hit_viewer import Hit, HitViewer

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

_ORDERS = {"function": "Function", "closest": "Closest match", "name": "Name", "system": "System",
           "revision": "Revision", "pages": "Most pages"}
_IMPORT = "import"      # what the last line of the databases' list stands for
_NO_DB = ("No database to search yet.\n"
          "Import one at the end of the list under the search box, or make one with Create DB in Tools.")
_LIST = 0.34, 480, 960  # the list's share of the tab, and the least and the most of it in pixels
_WIDE = 1700            # from here on the list leaves room beside it even when no card is shown
_CARDS_LEAST = 420      # a window over the cards leaves them this much, or covers them
_NAMES_SEEN = 240       # of the list's width, left beside a window where there are no cards
_PAGE_MIN = 900         # the least width a page's window is given so

# Signals of the DCS logic listed for one search; a name as short as "PUMP"
# would otherwise list thousands.
_DCS_LIMIT = 60


class _RemovableDbs(QStyledItemDelegate):
    """Draws a ✕ at the right of each database in the selector's list (the lines that are none
    have none). The click itself is caught by IndexSearchWidget.eventFilter."""

    BOX = 28                                  # width of the ✕ target, in pixels

    def __init__(self, parent=None):
        super().__init__(parent)
        self.hover_row = -1                   # row whose ✕ is under the mouse

    def close_rect(self, rect: QRect) -> QRect:
        return QRect(rect.right() - self.BOX, rect.top(), self.BOX, rect.height())

    def paint(self, painter, option, index):
        super().paint(painter, option, index)
        if index.data(Qt.UserRole) in (None, _IMPORT):
            return
        over = index.row() == self.hover_row
        at = QRect(0, 0, 14, 14)
        at.moveCenter(self.close_rect(option.rect).center())
        painter.drawPixmap(at, icons.pixmap("x", themes.now().red if over else themes.now().ink3, 14))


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


def _dcs_signals(folder: str, text: str) -> list:
    """The DCS signals whose name holds the words, the nearest first: [{"name", "cpu",
    "sheet", "ref"}]. The first search of a folder builds its signal index."""
    found = logic_panel.found(folder, text, _DCS_LIMIT)
    if found is None:                           # no logic table yet
        import logic_query
        found = logic_query.cmd_find(folder, text, _DCS_LIMIT)["matches"]
    return found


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


class _Item(QTreeWidgetItem):
    """A row of the list: a file a search found, or a signal of the DCS logic."""

    def __init__(self, name: str, row: rows.Row, hit: _Hit = None, signal: dict = None):
        super().__init__([name])
        self.row, self.hit, self.signal = row, hit, signal

    @property
    def kind(self) -> str:
        return self.hit.category if self.hit else "dcs"


class IndexSearchWidget(QWidget):
    """The DB Search tab: the list of what was found, and beside it the equipment searched."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.db_paths: list = _load_db_list()
        self._outdated_reported: set = set()   # told about this session already
        self._no_embed_reported: set = set()   # databases without a semantic index
        # The last search: its words, what it found, closest first, and the DCS
        # signals of that name, which come a little later.
        self._keyword, self._semantic = "", False
        self._hits: list = []
        self._signals: list = []
        self._search_no = 0
        # The windows a row opens, each used again for the next: a result's page
        # and the sheet that makes a signal (ui/logic_sheet.py). open_soon opens
        # the page once a click is not a double one.
        self._viewer = None
        self._sheet_window = None
        self._open_soon = QTimer(self, singleShot=True)
        self._open_soon.timeout.connect(lambda: self._viewer.bring_up())
        # The cards move out of the way of a window over them once it stands still.
        self._make_room_soon = QTimer(self, singleShot=True, interval=150)
        self._make_room_soon.timeout.connect(self._make_room)
        self._setup_ui()

    def _setup_ui(self):
        card, side = kit.Card(margins=(0, 14, 0, 8)), (16, 0, 16, 0)

        self.db_selector = QComboBox(minimumWidth=130, maximumWidth=260)
        self.db_selector.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        # Each database in the list carries a ✕ that takes it off the list.
        self._db_delegate = _RemovableDbs(self.db_selector)
        self.db_selector.setItemDelegate(self._db_delegate)
        self.db_selector.view().setMouseTracking(True)
        self.db_selector.view().viewport().installEventFilter(self)
        self.db_selector.activated.connect(self._on_db_picked)
        self._db_picked = 0
        self._refresh_selector()
        self.search_input = QLineEdit()
        self.search_input.returnPressed.connect(self._search)
        self.search_btn = kit.button("Search", "search", self._search, kind="primary")
        card.col.addLayout(kit.line((self.db_selector, 1), (self.search_input, 3), self.search_btn, margins=side))
        self.mode = kit.Segments([
            ("keyword", "Keyword", "The words as a phrase in a name, the text or a KKS tag, then in grey\n"
                                   "the files that hold every word apart (fast)."),
            ("semantic", "Semantic", "Match by meaning, across languages\n"
                                     "(needs a database built with Semantic ticked).")])
        self.mode.picked.connect(self._on_mode_picked)
        self.chk_latest = QCheckBox("Latest revision only")
        self.chk_latest.setToolTip(
            "Hide files that a later revision of the same document supersedes.\n"
            "On by default; turned off, it stays off until you tick it again.")
        # A superseded revision answers with old settings, and 1,087 of the plant
        # library's 7,883 files are one.
        self.chk_latest.setChecked(bool(ui_state.get("db_search_latest_only", True)))
        self.chk_latest.toggled.connect(self._on_latest_toggled)
        card.col.addLayout(kit.line(self.mode, None, self.chk_latest, margins=side))

        self.lbl_semantic_hint = kit.label(wrap=True)       # the device it runs on, in Semantic mode
        self.lbl_semantic_hint.hide()
        card.col.addLayout(kit.line((self.lbl_semantic_hint, 1), margins=side))

        self.chips = kit.Chips()
        self.chips.picked.connect(self._show_kind)
        card.col.addLayout(kit.line((self.chips, 1), margins=side))

        self.lbl_count = kit.label("", "3")
        order, backwards = (ui_state.get("db_search_sort") or ["", False])[:2]
        self.sort_btn = kit.SortButton(_ORDERS, order, backwards)
        self.sort_btn.changed.connect(self._on_order_picked)
        self.btn_one_line = kit.button("", "rows", self._on_one_line, "One line for each document", "quiet", checkable=True)
        self.btn_one_line.setChecked(bool(ui_state.get("db_search_one_line")))
        card.col.addLayout(kit.line((self.lbl_count, 1), self.sort_btn, self.btn_one_line, gap=2, margins=(16, 0, 10, 0)))
        self.lbl_note = kit.label("", "3", wrap=True)       # what else is worth knowing about the result
        self.lbl_note.hide()
        card.col.addLayout(kit.line((self.lbl_note, 1), margins=side))

        self.result_table = table = QTreeWidget()
        table.setUniformRowHeights(True)
        self._rows = rows.dress(table, one_line=self.btn_one_line.isChecked())
        table.itemDoubleClicked.connect(self._open_file)
        table.itemClicked.connect(self._on_click)
        table.currentItemChanged.connect(lambda current, _previous: self._on_current(current))
        table.setContextMenuPolicy(Qt.CustomContextMenu)
        table.customContextMenuRequested.connect(self._show_menu)
        table.installEventFilter(self)
        card.col.addWidget(table, 1)

        self.panel = EquipmentPanel()
        self.panel.page_asked.connect(self._open_row)
        self.panel.sheet_asked.connect(self._draw_logic)
        self.panel.changed.connect(self._settle_right)
        self._hint = kit.label("", "3", wrap=True)
        self._hint.setAlignment(Qt.AlignCenter)
        self._right = QStackedWidget()
        self._right.addWidget(self._hint)
        self._right.addWidget(self.panel)
        self._splitter = kit.FoldSplitter(*_LIST)
        self._splitter.addWidget(card)
        self._splitter.addWidget(self._right)
        self._splitter.setCollapsible(1, False)
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.addWidget(self._splitter)
        self._on_mode_picked("keyword")
        self._settle_right()

    # ── the databases ────────────────────────────────────────────

    def _refresh_selector(self):
        current, box = self.db_selector.currentData(), self.db_selector
        box.clear()
        box.addItem("All databases" if self.db_paths else "No database")
        for p in self.db_paths:
            box.addItem(os.path.basename(p), p)
            box.setItemData(box.count() - 1, p, Qt.ToolTipRole)
        box.addItem(icons.icon("plus", "accent"), "Import a database…", _IMPORT)
        self._db_picked = max(0, box.findData(current)) if current in self.db_paths else 0      # kept across a refresh
        box.setCurrentIndex(self._db_picked)
        # Wide enough for the longest name plus its ✕.
        fm = box.fontMetrics()
        widest = max(fm.horizontalAdvance(box.itemText(i)) for i in range(box.count()))
        box.view().setMinimumWidth(widest + _RemovableDbs.BOX + 40)

    def _on_db_picked(self, index: int):
        if self.db_selector.itemData(index) == _IMPORT:
            self.db_selector.setCurrentIndex(self._db_picked)
            self._import_database()
        else:
            self._db_picked = index

    def _remove_db(self, path: str):
        """Take one database off DB Search's list. The file is not touched."""
        self.db_paths = [p for p in self.db_paths if p != path]
        _save_db_list(self.db_paths)
        self._outdated_reported.discard(path)
        self._no_embed_reported.discard(path)
        self._db_delegate.hover_row = -1
        self.db_selector.hidePopup()
        self._refresh_selector()
        self._settle_right()
        kit.say(self, f"{os.path.basename(path)} is off the list. The file itself is untouched.")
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
            self._settle_right()
            kit.say(self, f"{len(added)} database{'' if len(added) == 1 else 's'} imported, {len(self.db_paths)} in the list.")

    def eventFilter(self, obj, event):
        """The list's keys, Enter to open a row's window and Esc to close it; the ✕ of a
        database, where a click takes it off the list instead of choosing it; and the
        windows over the cards, which make room for them."""
        kind = event.type()
        if obj is getattr(self, "result_table", None) and kind == QEvent.KeyPress:
            item = self.result_table.currentItem()
            if event.key() in (Qt.Key_Return, Qt.Key_Enter) and item is not None:
                if self._show_item(item):
                    self._viewer.bring_up()
                return True
            if event.key() == Qt.Key_Escape and self._page_open():
                self._viewer.close()
                return True
        if obj is self._viewer or obj is self._sheet_window:
            if kind in (QEvent.Move, QEvent.Resize, QEvent.Show, QEvent.Hide, QEvent.WindowStateChange):
                self._make_room_soon.start()
            return False
        view = self.db_selector.view()
        if obj is view.viewport() and kind in (QEvent.MouseMove, QEvent.MouseButtonPress, QEvent.MouseButtonRelease):
            pos = event.position().toPoint()
            index = view.indexAt(pos)
            on_x = (index.isValid() and index.data(Qt.UserRole) not in (None, _IMPORT)
                    and self._db_delegate.close_rect(view.visualRect(index)).contains(pos))
            if kind == QEvent.MouseMove:
                row = index.row() if on_x else -1
                if row != self._db_delegate.hover_row:
                    self._db_delegate.hover_row = row
                    view.viewport().update()
                return False
            if on_x:
                if kind == QEvent.MouseButtonRelease:
                    self._remove_db(index.data(Qt.UserRole))
                return True                       # neither select nor close on the ✕
        return super().eventFilter(obj, event)

    # ── searching ────────────────────────────────────────────────

    def _on_latest_toggled(self, checked: bool):
        ui_state.put("db_search_latest_only", checked)
        # Search again, so the list on screen never disagrees with the box.
        if self.db_paths and self.search_input.text().strip():
            self._search()

    def _on_mode_picked(self, mode: str):
        semantic_mode = mode == "semantic"
        self.search_input.setPlaceholderText(
            "Describe what you mean" if semantic_mode else "Words, KKS tag, switchboard")
        self.lbl_semantic_hint.setVisible(semantic_mode)
        if not semantic_mode:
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
        kit.set_ink(self.lbl_semantic_hint, {"GPU": "green", "CPU": "amber"}.get(status, "red"))
        self.lbl_semantic_hint.setText(f"{status}: {msg}")

    def _search(self):
        if not self.db_paths:
            QMessageBox.information(self, "DB Search", _NO_DB)
            return
        keyword = self.search_input.text().strip()
        if not keyword:
            return

        selected_data = self.db_selector.currentData()
        targets = self.db_paths if selected_data is None else [selected_data]
        latest_only = self.chk_latest.isChecked()
        semantic_mode = self.mode.key() == "semantic"
        search_fn = search_database_semantic if semantic_mode else search_database
        found, capped, outdated, no_embed = [], False, [], []
        # The first search of a session loads what it reads, the model of a semantic
        # one too; the cursor says so, or the pause looks like a freeze.
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            for db in targets:
                try:
                    hits, hit_cap = search_fn(db, keyword, latest_only)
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
                found.extend(hits)
        finally:
            QApplication.restoreOverrideCursor()

        # Across databases too, every phrase hit before any loose one; the sort
        # is stable, so each database's own order holds within each part.
        found.sort(key=lambda hit: hit.loose)
        self._hits, self._signals = found, []
        self._keyword, self._semantic = keyword, semantic_mode
        self._search_no += 1
        self._fill()
        notes = []
        if capped:
            notes.append(f"More than {_RESULT_LIMIT} matched, so only the closest are here. Add another word to narrow it.")
        apart = sum(hit.loose for hit in found)
        if apart:
            notes.append(f"{apart:,} in grey: every word is there, but not together.")
        if outdated:
            notes.append(f"{len(outdated)} database(s) skipped, built by an older Create DB.")
        if no_embed:
            notes.append(f"{len(no_embed)} database(s) have no embeddings; rebuild with Semantic ticked.")
        self.lbl_note.setText("  ".join(notes))
        self.lbl_note.setVisible(bool(notes))
        self._report_outdated(outdated)
        self._report_no_embeddings(no_embed)
        folder = _dcs_folder()
        if folder:
            Job.begin(self._search_no, lambda: _dcs_signals(folder, keyword), self._on_signals)
        self.panel.search("" if semantic_mode else keyword,
                          [db for db in targets if db not in outdated and db not in no_embed], latest_only, folder)
        self._settle_right()

    # ── the list ─────────────────────────────────────────────────

    def _fill(self):
        """Put the last search in the list, in the order picked. Files that are alike in it stay
        in the search's own order, closest first."""
        key, backwards, hits = self.sort_btn.key, self.sort_btn.backwards, self._hits
        by = {"function": lambda hit: doc_category.RANK[hit.category],
              "name": lambda hit: rows.natural(doc_naming.title(hit.name)),
              "system": lambda hit: (not hit.system_code, hit.system_code),
              "revision": lambda hit: rows.natural(hit.revision),
              "pages": lambda hit: -len(doc_source.page_set(hit.pages))}.get(key)
        hits = sorted(hits, key=by, reverse=backwards) if by else hits[::-1] if backwards else hits
        front = self.result_table.currentItem()
        front = (front.hit, front.signal) if front is not None else None
        self.result_table.blockSignals(True)        # to pick a row again is not to open it
        self.result_table.clear()
        self.result_table.addTopLevelItems([self._make_item(hit) for hit in hits])
        self._insert_signals()
        for item in self._items():
            if (item.hit, item.signal) == front:
                self.result_table.setCurrentItem(item)
                break
        self.result_table.blockSignals(False)

    def _items(self) -> list:
        table = self.result_table
        return [table.topLevelItem(i) for i in range(table.topLevelItemCount())]

    def _insert_signals(self):
        """The DCS signals found, after the logic diagrams or, in another order, at the end; and
        what there is of each kind, over the list."""
        if self._signals:
            rank, backwards, at = doc_category.RANK["dcs"], self.sort_btn.backwards, self.result_table.topLevelItemCount()
            if self.sort_btn.key == "function":
                at = next((i for i, item in enumerate(self._items())
                           if item.kind != "dcs" and (doc_category.RANK[item.kind] > rank) != backwards), at)
            self.result_table.insertTopLevelItems(at, [self._make_signal_item(sig) for sig in self._signals])
        kinds = collections.Counter(hit.category for hit in self._hits)
        kinds["dcs"] = len(self._signals)
        self.chips.show_parts([(c, kinds[c.key]) for c in doc_category.CATEGORIES if kinds[c.key]])
        self._show_kind(self.chips.key)
        many, signals = len(self._hits), len(self._signals)
        more = "+" if signals >= _DCS_LIMIT else ""
        folded = sum(len(hit.copies) for hit in self._hits)
        self.lbl_count.setText(
            (f"{many:,} document{'' if many == 1 else 's'}" if many or signals else f"Nothing holds “{self._keyword}”")
            + (f", {signals}{more} DCS signal{'' if signals == 1 else 's'}" if signals else ""))
        self.lbl_count.setToolTip(f"{folded} identical cop{'y' if folded == 1 else 'ies'} in other folders "
                                  "shown once: a row's tooltip names them." if folded else "")

    def _show_kind(self, kind: str):
        """Only the rows of one kind, or all."""
        for item in self._items():
            item.setHidden(bool(kind) and item.kind != kind)

    def _on_signals(self, search: int, signals, _error: str):
        if search == self._search_no and signals:       # no other search since
            self._signals = signals
            self._insert_signals()

    def _on_order_picked(self, order: str, backwards: bool):
        ui_state.put("db_search_sort", [order, backwards])
        self._fill()

    def _on_one_line(self):
        ui_state.put("db_search_one_line", self.btn_one_line.isChecked())
        self._rows.set_one_line(self.btn_one_line.isChecked())

    def _make_item(self, hit: _Hit) -> _Item:
        item = _Item(hit.name, rows.document(
            hit.name, hit.path, hit.category, hit.revision, chips=tuple(filter(None, hit.pages.split(", "))),
            badge="superseded" if hit.superseded else "", faint=hit.loose), hit)
        tip = doc_source.about(hit.path, hit.is_scanned, hit.ocr, hit.page_count, hit.pages, hit.loose)
        if hit.copies:
            tip.append("Identical copies, shown as this one row:\n" + "\n".join(hit.copies))
        if hit.superseded:
            tip.append("A later revision of this document is in the database.")
        item.setToolTip(0, "\n\n".join(tip))
        return item

    def _make_signal_item(self, sig: dict) -> _Item:
        kind, where = doc_category.BY_KEY["dcs"], f"{sig.get('cpu') or ''}, sheet {sig.get('sheet') or ''}"
        item = _Item(sig.get("name") or "", rows.Row(sig.get("name") or "", where, kind.picture, kind.tint), signal=sig)
        item.setToolTip(0, f"{where}\n{sig.get('ref')}\nClick to see the logic behind it.")
        return item

    def _show_menu(self, at: QPoint):
        item = self.result_table.itemAt(at)
        if item is None:
            return
        menu = QMenu(self)

        def act(picture: str, text: str, call):
            menu.addAction(icons.icon(picture), text).triggered.connect(lambda _checked=False: call())

        if item.hit:
            act("file-text", "Show the page", lambda: self._show_item(item) and self._viewer.bring_up())
            act("folder-open", "Open the file", lambda: self._open_file(item))
        else:
            act("gate", "Open the logic sheet", lambda: self._draw_logic(item.signal))
        act("clipboard-copy", "Copy the name", lambda: QApplication.clipboard().setText(item.text(0)))
        menu.exec(self.result_table.viewport().mapToGlobal(at))

    # ── the windows a row opens ──────────────────────────────────

    def _on_current(self, item):
        """Another row is selected: a signal's cards show beside the list, and a window
        that is open goes along with the arrow keys. The mouse says what it wants when
        its button is let go (_on_click)."""
        self._open_soon.stop()
        if item is None:
            return
        if item.signal:
            self.panel.show_signal(_dcs_folder(), item.signal["ref"])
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
        hit = item.hit
        if item.signal:
            self._draw_logic(item.signal, opening)
        if hit is None or not opening and not self._page_open():
            return False
        ext = os.path.splitext(hit.path)[1].lower()
        if ext not in hit_preview.PDF + hit_preview.IMAGES:
            if opening:
                QToolTip.showText(QCursor.pos(), f"No page to show of {ext or 'this'} files: "
                                                 "double-click to open it.", self.result_table)
            return False
        self._page_window().show_hit(Hit(
            hit.db, hit.path, self._keyword, hit.pages, hit.loose,
            unmarked="a meaning match has no single place to frame" if self._semantic else "",
            superseded=(hit.revision or "") if hit.superseded else None))
        return True

    def _page_window(self) -> HitViewer:
        if self._viewer is None:
            self._viewer = HitViewer(self.window())
            self._viewer.tag_clicked.connect(self.panel.show_tag)
            self._stand(self._viewer)
        return self._viewer

    def _stand(self, window):
        """Put a window beside the list, at the right end of what lies there: the cards move
        out of its way as long as there is room for both. Where there is no room for a page
        it opens in the middle, as any window does."""
        window.installEventFilter(self)
        whole = QRect(self._splitter.mapToGlobal(QPoint()), self._splitter.size())
        cards = self.panel.shows()
        start = self._right.mapToGlobal(QPoint()).x() if self._right.isVisible() else whole.left() + _NAMES_SEEN
        room, border = whole.right() - start, 16
        width = min(max(window.width(), self.screen().availableGeometry().width() * 2 // 5), room - border)
        if cards and room - _CARDS_LEAST >= _PAGE_MIN:
            width = min(width, room - _CARDS_LEAST - kit.GAP)
        if width >= _PAGE_MIN:
            area = self.screen().availableGeometry()
            lowest = area.bottom() - window.height() - 40                           # and its title
            window.resize(width, window.height())
            window.move(whole.right() - width - border // 2, max(area.y(), min(whole.top(), lowest)))

    def _make_room(self):
        """Keep the cards in the part of their place that no window covers, as long as they
        can be read there."""
        place, left, right = QRect(self.panel.mapToGlobal(QPoint()), self.panel.size()), 0, 0
        for window in (self._viewer, self._sheet_window):
            if window is None or not window.isVisible() or window.isMinimized():
                continue
            over = window.frameGeometry() & place
            before, after = over.left() - place.left(), place.right() - over.right()
            if over.height() * 3 < place.height() or max(before, after) < _CARDS_LEAST:
                continue
            if before >= after:
                right = max(right, place.right() - over.left() + kit.GAP)
            else:
                left = max(left, over.right() - place.left() + kit.GAP)
        if place.width() - left - right < _CARDS_LEAST:
            left = right = 0
        self.panel.make_room(left, right)

    def _settle_right(self):
        """Beside the list: the cards; with none to show a word of what a click does, or
        nothing where documents are listed that need the width."""
        cards = self.panel.shows()
        self._right.setCurrentWidget(self.panel if cards else self._hint)
        self._hint.setText("Click a document: its page opens here, the words searched framed in red.\n"
                           "Double-click opens the file." if self._hits else _NO_DB if not self.db_paths else
                           "Search words, a KKS tag, equipment by its name or a switchboard.\n"
                           "What is known about a piece of equipment shows here.")
        shown = cards or not self._keyword or self.width() >= _WIDE
        if shown == self._right.isHidden():
            self._right.setVisible(shown)
            self._splitter.deal()
        self._make_room_soon.start()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._settle_right()

    def showEvent(self, event):
        super().showEvent(event)
        self.panel.prepare(self.db_paths)

    def restyle(self):
        self.panel.restyle()

    def _page_open(self) -> bool:
        return self._viewer is not None and self._viewer.isVisible()

    def _draw_logic(self, sig: dict, opening: bool = True):
        """Show the sheet that makes a DCS signal, the signal marked on it; without opening,
        only in a window that is open."""
        folder, window = _dcs_folder(), self._sheet_window
        if not folder or not sig.get("ref") or not opening and not (window is not None and window.isVisible()):
            return
        if window is None:
            try:
                from ui.logic_sheet import LogicSheetWindow
            except Exception as e:              # noqa: BLE001 -- a broken install
                QMessageBox.warning(self, "DCS logic", f"The logic sheet window could not be loaded: {e}")
                return
            window = self._sheet_window = LogicSheetWindow(self.window())
            window.card.connect(lambda ref: self.panel.show_signal(_dcs_folder(), ref))
            window.settled.connect(self.unsetCursor)
            self._stand(window)
        if opening and not window.isVisible():
            self.setCursor(Qt.BusyCursor)       # it opens once drawn, a second the first time
        window.show_signal(folder, sig["ref"], sig.get("name") or "", bring_up=opening)

    def _open_row(self, db: str, source, box: str, opening: bool):
        """Open a list row's page, or a data sheet's first, box framed on it: on that
        page, though the tag may have a place on another."""
        if not opening and not self._page_open():
            return
        if isinstance(source, tag_sheets.Sheet):
            page, spots = source.spots[0].page, tuple(s for s in source.spots if s.marked) or tuple(source.spots[:1])
        else:
            page, spots = source.page, getattr(source, "spots", ())     # of a spare part they are known
        window = self._page_window()
        window.show_hit(Hit(db, source.path, box, str(page), page=page, spots=spots))
        window.bring_up()

    def _open_file(self, item: _Item, _column: int = 0):
        self._open_soon.stop()                  # two clicks: the file, not its page
        if item.hit is None:
            return                              # a signal: the first click drew it
        try:
            abs_path = hit_preview.absolute_path(item.hit.db, item.hit.path)
            if abs_path:
                if long_paths.exists(abs_path):
                    long_paths.start(abs_path)
                else:
                    QMessageBox.warning(self, "Not Found", f"File not found:\n{abs_path}")
            else:
                QMessageBox.warning(self, "Error", "BASE_PATH not found in database.")
        except Exception as e:
            QMessageBox.critical(self, "Error", f"Failed to open file: {e}")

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
