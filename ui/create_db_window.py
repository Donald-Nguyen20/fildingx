"""
ui/create_db_window.py — Create DB: the documents of a folder read into one database.

At the left what is read and how; at the right how far that is, and what the database
holds: a search of it, or the pages as they are read. The reading itself is
core/create_index_v3.py's, on threads of its own. A build goes on for hours, also with
this window closed: the main window keeps it, with its thread, and brings it up again.
"""
from __future__ import annotations

import os
import sqlite3
from collections import defaultdict
from contextlib import suppress

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFileDialog, QLineEdit, QListWidget, QListWidgetItem, QMenu,
                               QMessageBox, QProgressBar, QSizePolicy, QStackedWidget, QVBoxLayout, QWidget)

from core import build_files, create_index_v3 as builder, doc_category, doc_source, long_paths, semantic
from core.workers import Job
from ui import icons, kit, rows, themes
from ui.paper import Marked, esc, muted

_DB_FILES = "Database (*.db)"
_MOST = 500                                 # rows a search gives (create_index_v3.search_db)

# What a scan sorts the files of a folder into: name, picture, its colour, and the file endings,
# which are together those a build reads (build_files.SUPPORTED).
_KINDS = (
    ("PDF", "file-text", "#c2453a", {".pdf"}),
    ("Word", "file-text", "#1e6fd0", {".docx"}),
    ("Excel", "sheet", "#2d8c47", {".xlsx"}),
    ("PowerPoint", "presentation", "#a05a1d", {".pptx"}),
    ("Pictures", "image", "#6d52cf", {".jpg", ".jpeg", ".png", ".tif", ".tiff"}),
    ("Text", "list", "#566a80", {".txt", ".csv", ".json", ".html", ".htm", ".md"}),
)
_DISCIPLINES = ("Architectural", "Civil", "Electrical", "F – Commissioning", "General", "Instrumentation", "Mechanical",
                "Piping", "Quality", "R – Process")


def _read_only(db_file: str) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{db_file}?mode=ro", uri=True)


def _base_of(db_file: str) -> str:
    """The folder a database was built from, "" while it is empty."""
    conn = _read_only(db_file)
    try:
        base = conn.execute("SELECT path FROM files WHERE name = 'BASE_PATH'").fetchone()
        return base[0] if base else ""
    finally:
        conn.close()


def _held(db_file: str) -> tuple:
    """How many files a database holds, and what else there is to say of it. In the plant's
    library, 3.5 million chunks, counting takes 20 s the first time."""
    conn = _read_only(db_file)
    try:
        one = lambda sql: conn.execute(sql).fetchone()[0]
        files = one("SELECT COUNT(*) FROM files WHERE name != 'BASE_PATH'")
        if not files:
            return 0, "Nothing has been read into it yet."
        facts = [f"{one('SELECT COUNT(*) FROM files WHERE is_scanned = 1'):,} scanned", f"{one('SELECT COUNT(*) FROM chunks'):,} chunks"]
        if bare := one("SELECT COUNT(*) FROM files WHERE name != 'BASE_PATH' AND length(trim(coalesce(content, ''))) = 0"):
            facts.append(f"{bare:,} without text")
        text = "  ·  ".join(facts)
        # A database can be searched by meaning only as far as its vectors go.
        if one("SELECT COUNT(*) FROM sqlite_master WHERE type = 'table' AND name = 'chunk_vectors'"):
            have, of = semantic.coverage(conn)
            text += f"\nSemantic for {'none' if not have else 'all' if have == of else f'{have:,}'} of the chunks"
        return files, text
    finally:
        conn.close()


class _File(QListWidgetItem):
    """A file of a list, with its path."""

    def __init__(self, row: rows.Row, path: str, tip: str = ""):
        super().__init__()
        self.row, self.path = row, path
        self.setToolTip(tip or path)


class _Page(QWidget):
    """A page as it was read, as large as there is room for."""

    def __init__(self):
        super().__init__()
        self._picture, self._instead = QPixmap(), ""

    def show_page(self, png: bytes, instead: str = "") -> None:
        """The page, or the words to say where there is none."""
        self._picture, self._instead = QPixmap(), instead
        if png:
            self._picture.loadFromData(png)
        self.update()

    def paintEvent(self, event):
        p, c = QPainter(self), themes.now()
        if self._picture.isNull():
            p.setPen(QColor(c.ink3))
            p.drawText(self.rect(), Qt.AlignCenter | Qt.TextWordWrap, self._instead)
            return
        size = self._picture.size().scaled(self.size(), Qt.KeepAspectRatio)
        at = QRectF((self.width() - size.width()) / 2, 0, size.width(), size.height())
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        p.drawPixmap(at, self._picture, QRectF(self._picture.rect()))
        p.setPen(QPen(QColor(c.line), 1))
        p.drawRect(at.adjusted(0.5, 0.5, -0.5, -0.5))


class CreateDbWindow(kit.Window):
    """Without a parent: an entry of its own in the taskbar, for a job of eighteen hours."""

    def __init__(self):
        super().__init__("Create DB")
        self.setWindowFlag(Qt.WindowMinimizeButtonHint)
        self.resize(1320, 820)
        self.db_file = ""
        self.worker = None                  # the last build
        self._job = None                    # the last thing started: a build, a scan of the folder or the report
        self._running = False               # and whether it is still at it
        self._asked = None                  # the last search
        self._base = ""                     # the folder the database was built from
        self._can_reread = False
        self.col.addLayout(kit.line(self._what_is_read(), (self._what_there_is(), 1), gap=kit.GAP), 1)
        self._show_db()
        self._show_running(False)
        self._say("Make a new database or open one, choose the folder to read, and press Start.")
        # On what the reading and the vectors run: asked for off the window, which it kept waiting.
        Job.begin(None, self._devices, self._on_devices)

    def busy(self) -> bool:
        """Something runs that would end with the app."""
        return self._job is not None and self._job.isRunning()

    def keyPressEvent(self, event):
        if event.key() != Qt.Key_Escape:            # which would close a dialog
            super().keyPressEvent(event)

    # ── how it looks ─────────────────────────────────────────────────────
    def _what_is_read(self) -> QWidget:
        """The card at the left: the database, the folder, and how it is read."""
        card = kit.Card(margins=(16, 14, 16, 14))
        card.setFixedWidth(380)

        menu = QMenu(self)
        menu.setToolTipsVisible(True)
        menu.addAction(icons.icon("file-plus"), "New database…", self.new_db)
        menu.addAction(icons.icon("folder-open"), "Open a database…", self.open_db)
        menu.addSeparator()
        self._of_a_db = (menu.addAction(icons.icon("clipboard-list"), "Library report…", self.library_report),
                         menu.addAction(icons.icon("folder-input"), "Change its base path…", self.change_path))
        self._of_a_db[0].setToolTip(
            "An Excel workbook of what the folder holds twice, what the build passes over,\n"
            "what search cannot find and which files have no document number, each with\n"
            "what to do. It reads the database and the folder; nothing is changed.")
        self._of_a_db[1].setToolTip("For a database whose folder has moved, or one brought from another computer.")
        self.db_pill = kit.Pill("database")
        self.db_pill.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.db_pill.clicked.connect(lambda: menu.exec(self.db_pill.mapToGlobal(self.db_pill.rect().bottomLeft())))
        self.lbl_db = kit.label("", "3", wrap=True)

        self.folder_input = QLineEdit(readOnly=True, placeholderText="The folder to read…")
        self.btn_folder = kit.button("", "folder-open", self.browse_folder, "Choose the folder")
        self.btn_scan = kit.button("Scan", "list-checks", self.scan_folder,
                                   "Count its files by kind, and the PDFs that need OCR.\n"
                                   "Each kind can be listed, or built into a database by itself.")

        self.chk_incr = self._tick("Incremental", "Read only what is new or has changed in the folder, and leave the rest\n"
                                                  "of the database as it is. Without it every file is read again.", True)
        self.chk_ocr = self._tick(
            "OCR for scanned PDFs",
            "Read scanned pages by OCR, and on an NVIDIA graphics card also the text in\n"
            "pictures: a page that is a picture with a little text beside it, a table pasted\n"
            "on a drawing of A3 or larger, the pictures in Word and PowerPoint files.", True)
        # A P&ID exported from AutoCAD draws its tags as SHX strokes, so its text layer holds
        # the title block and nothing else.
        self.chk_drawings = self._tick(
            "OCR drawings",
            "Read whole drawing sheets (P&ID, layouts) by OCR, including tags drawn as\n"
            "AutoCAD SHX strokes, and put two-line tags back together (10MAW85 / AA001).\n"
            "Slow: an A1 sheet with tags takes about 25 s at 600 dpi, 11 s at 300 dpi on an\n"
            "RTX 4060; one whose quick look finds no new tag, about 3 s.")
        self.cmb_dpi = QComboBox()
        self.cmb_dpi.addItem("600 dpi (most tags)", 600)
        self.cmb_dpi.addItem("300 dpi (faster)", 300)
        self.cmb_dpi.setToolTip(
            "600 dpi reads each sheet at 300 dpi as well and keeps the tags of both:\n"
            "on the 25007 P&ID 567 tags, against 485 at 600 alone and 525 at 300.\n"
            "With Incremental, drawings read at 300 dpi are read again when 600 is\n"
            "chosen later, and sheets older builds passed over are read once.")
        # Pages an earlier version read with a weaker reader: hours of work, so only when
        # asked for, and never lost to a stop.
        self.chk_reread = self._tick(
            "Read old scans again",
            "With Incremental: scanned pages read by the older OCR model are read again\n"
            "with PP-OCRv6 and put in place. Drawings and text pages stay as they are.\n"
            "About 2,000 pages an hour on an RTX 4060. Press Stop whenever you like: the\n"
            "pages read are kept, and the next build with this ticked carries on.")
        self.chk_semantic = self._tick(
            "Semantic",
            "Also embed every chunk for meaning-based search (multilingual-e5-large).\n"
            "Uses the GPU when available, else the CPU (slower to build; search stays fast).")
        for chk in (self.chk_ocr, self.chk_incr, self.chk_drawings):
            chk.toggled.connect(self._settle_ticks)
        self.lbl_ocr, self.lbl_semantic = (kit.label("Looking for a graphics card…", "3", wrap=True) for _ in range(2))

        self.btn_start = kit.button("Start", "play", self.start_index, kind="primary")
        self.btn_stop = kit.button("Stop", "square", self.stop_index,
                                   "Stop after the file being read. What is read is kept:\n"
                                   "a build with Incremental ticked goes on from there.", "danger")

        card.col.addWidget(kit.label("Database", "2"))
        card.col.addWidget(self.db_pill)
        card.col.addWidget(self.lbl_db)
        card.col.addWidget(kit.label("Folder", "2"))
        card.col.addLayout(kit.line((self.folder_input, 1), self.btn_folder, self.btn_scan, gap=6))
        card.col.addWidget(kit.rule())
        note = (24, 0, 0, 4)                # under the words of the tick it belongs to
        card.col.addWidget(self.chk_incr)
        card.col.addWidget(self.chk_ocr)
        card.col.addLayout(kit.line((self.lbl_ocr, 1), margins=note))
        card.col.addLayout(kit.line(self.chk_drawings, None, self.cmb_dpi))
        card.col.addWidget(self.chk_reread)
        card.col.addWidget(self.chk_semantic)
        card.col.addLayout(kit.line((self.lbl_semantic, 1), margins=note))
        card.col.addStretch(1)
        card.col.addWidget(self.btn_start)
        card.col.addWidget(self.btn_stop)
        return card

    @staticmethod
    def _tick(text: str, tip: str, on: bool = False) -> QCheckBox:
        chk = QCheckBox(text, checked=on)
        chk.setToolTip(tip)
        return chk

    def _what_there_is(self) -> QWidget:
        """At the right: how far a build is, and what the database holds."""
        way = kit.Card(margins=(16, 8, 16, 10), gap=6)
        self._pulse, self.lbl_way = kit.Pulse(), kit.label("", "2", wrap=True)
        self.lbl_way.setMinimumHeight(38)       # two lines: the card stays as high from file to file
        self.lbl_far = kit.label("", "2")
        self.progress_bar = QProgressBar(textVisible=False)
        self.progress_bar.setFixedHeight(12)
        self.counts = kit.FlowBox()
        self.counts.hide()
        way.col.addLayout(kit.line(self._pulse, (self.lbl_way, 1), self.lbl_far))
        way.col.addWidget(self.progress_bar)
        way.col.addWidget(self.counts)

        self.shown = kit.Segments([("search", "Search", "What the database holds"),
                                   ("pages", "Pages being read", "The first page of each file as it is read, and what goes into the database")])
        self.shown.picked.connect(self._show_part)
        self.lbl_results = kit.label("", "3")
        self._parts = QStackedWidget()
        self._parts.addWidget(self._search_part())
        self._parts.addWidget(self._pages_part())
        held = kit.Card(margins=(0, 12, 0, 8))
        held.col.addLayout(kit.line(self.shown, None, self.lbl_results, margins=(16, 0, 16, 0)))
        held.col.addWidget(self._parts, 1)

        side = QWidget()
        col = QVBoxLayout(side)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(kit.GAP)
        col.addWidget(way)
        col.addWidget(held, 1)
        return side

    def _search_part(self) -> QWidget:
        self.search_input = QLineEdit(placeholderText="Words, a document number or a KKS tag")
        self.search_input.returnPressed.connect(self.search_files)
        self.cmb_lot, self.cmb_disc, self.cmb_source = QComboBox(), QComboBox(), QComboBox()
        self.cmb_lot.addItem("All lots", "")
        for lot in ("L1", "L2", "L3", "L4"):
            self.cmb_lot.addItem(lot, lot)
        self.cmb_disc.addItem("All disciplines", "")
        for name in _DISCIPLINES:
            self.cmb_disc.addItem(name if "–" in name else f"{name[0]} – {name}", name[0])
        for name, key in (("All files", ""), ("Text only", "text"), ("OCR only", "ocr"), ("Scanned (no OCR)", "scanned")):
            self.cmb_source.addItem(name, key)
        self.cmb_source.setToolTip(doc_source.SOURCE_HELP.replace("  |  ", "\n"))
        self.results = QListWidget()
        rows.dress(self.results)
        self.results.setUniformItemSizes(True)
        self.results.itemActivated.connect(self._open_file)         # a double-click, or Enter
        part = QWidget()
        col = QVBoxLayout(part)
        col.setContentsMargins(0, 0, 0, 0)
        col.addLayout(kit.line((self.search_input, 1), self.cmb_lot, self.cmb_disc, self.cmb_source,
                               kit.button("Search", "search", self.search_files, kind="primary"), margins=(16, 0, 16, 0)))
        col.addWidget(self.results, 1)
        return part

    def _pages_part(self) -> QWidget:
        self.lbl_page = kit.label("", "title", wrap=True)
        self._page, self._chunks = _Page(), Marked()
        self._page.show_page(b"", "The next file that is read shows here.")
        part = QWidget()
        col = QVBoxLayout(part)
        col.setContentsMargins(16, 0, 10, 4)
        col.addWidget(self.lbl_page)
        col.addLayout(kit.line((self._page, 1), (self._chunks, 1), gap=16), 1)
        return part

    def _show_part(self, part: str) -> None:
        """The pages are drawn only while they are looked at: a build that shows none is not slowed."""
        self._parts.setCurrentIndex(part == "pages")
        self.lbl_results.setVisible(part == "search")
        if self.worker is not None:
            self.worker.set_detail(part == "pages")

    def _say(self, text: str, ink: str = "2") -> None:
        self.lbl_way.setText(text)
        kit.set_ink(self.lbl_way, ink)

    # ── how it is read ───────────────────────────────────────────────────
    @staticmethod
    def _devices() -> tuple:
        """What OCR and the vectors run on, and whether this computer can read old scans again."""
        from core import ocr_engine
        engine, of_ocr = ocr_engine.advice()
        status, of_semantic = semantic.advice()
        return (("green" if engine == "PaddleOCR" else "amber", of_ocr),
                ({"GPU": "green", "CPU": "amber"}.get(status, "red"), of_semantic),
                builder.ocr_reader() >= builder.REREAD_READER)

    def _on_devices(self, _about, found, error: str) -> None:
        ocr, vectors, self._can_reread = found or (("red", error), ("red", ""), False)
        for shown, (ink, text) in ((self.lbl_ocr, ocr), (self.lbl_semantic, vectors)):
            shown.setText(text)
            kit.set_ink(shown, ink)
        self._settle_ticks()

    def _settle_ticks(self, _on: bool = False) -> None:
        """What a tick needs: drawings need OCR, and old scans PP-OCRv6 and Incremental with it."""
        free, ocr = not self._running, self.chk_ocr.isChecked()
        self.chk_drawings.setEnabled(free and ocr)
        self.cmb_dpi.setEnabled(free and ocr and self.chk_drawings.isChecked())
        self.chk_reread.setEnabled(free and ocr and self._can_reread and self.chk_incr.isChecked())

    def _ways(self) -> dict:
        """The ticks as IndexWorker takes them."""
        ocr = self.chk_ocr.isChecked()
        return {"use_ocr": ocr, "incremental": self.chk_incr.isChecked(), "semantic": self.chk_semantic.isChecked(),
                "drawing_dpi": self.cmb_dpi.currentData() if ocr and self.chk_drawings.isChecked() else 0,
                "reread": self.chk_reread.isEnabled() and self.chk_reread.isChecked()}

    # ── the database and the folder ──────────────────────────────────────
    def new_db(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "New database", "", _DB_FILES)
        if path:
            path += "" if path.endswith(".db") else ".db"
            builder.init_db(path).close()
            self._take_db(path)

    def open_db(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Open a database", "", _DB_FILES)
        if path:
            try:
                _base_of(path)
            except sqlite3.Error as e:
                QMessageBox.critical(self, "Open a database", f"This is no database of documents:\n{path}\n\n{e}")
                return
            self._take_db(path)

    def _take_db(self, path: str) -> None:
        """Work with this database from here on."""
        self._use_db(path)
        if self._base and os.path.isdir(self._base):
            self._set_folder(self._base)
            self._say("The folder it was built from is set. Start reads what is new in it, as long as Incremental is ticked.")
        elif self._base:
            self._say(f"The folder this database was built from is not on this computer: {self._base}. "
                      "Choose the folder, or change the base path.", "amber")
        else:
            self._say("The database is empty: choose the folder to read and press Start.")
        cut = builder.interrupted_build(path)
        if cut:                             # carry on from it, unless told otherwise
            self.chk_incr.setChecked(True)
            self._say(f"The last build of this database did not finish ({builder.where_cut_off(cut)}). "
                      "Incremental is ticked: Start carries on from where it stopped.", "amber")

    def _use_db(self, path: str) -> None:
        if path != self.db_file:
            self._asked = None
            self.results.clear()
            self.lbl_results.setText("")
        self.db_file = path
        self._show_db()

    def _show_db(self) -> None:
        """The database in use and the folder it was built from; what it holds is counted
        meanwhile."""
        self._base = ""
        for action in self._of_a_db:
            action.setEnabled(bool(self.db_file))
        self.db_pill.setToolTip(self.db_file)
        there = os.path.isfile(self.db_file)
        self.lbl_db.setVisible(there)
        if not there:
            self.db_pill.say(*((os.path.basename(self.db_file), "new") if self.db_file else ("No database", "new, or open one", "3")))
            return
        self.db_pill.say(os.path.basename(self.db_file))
        self.lbl_db.setText("Counting what it holds…")
        kit.set_ink(self.lbl_db, "3")
        with suppress(sqlite3.Error):       # the count says it
            self._base = _base_of(self.db_file)
        db_file = self.db_file
        Job.begin(db_file, lambda: _held(db_file), self._on_held)

    def _on_held(self, db_file: str, held, error: str) -> None:
        if db_file != self.db_file:
            return
        files, text = held or (None, f"It could not be read. {error}")
        self.db_pill.say(os.path.basename(db_file), {None: "", 0: "empty", 1: "1 file"}.get(files, f"{files or 0:,} files"))
        self.lbl_db.setText(text)
        kit.set_ink(self.lbl_db, "red" if files is None else "3")

    def browse_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "The folder to read", self.folder_input.text())
        if folder:
            self._set_folder(folder)

    def _set_folder(self, folder: str) -> None:
        self.folder_input.setText(folder)
        self.folder_input.setCursorPosition(0)
        self.folder_input.setToolTip(folder)
        self.counts.hide()                  # of another folder

    def _folder(self) -> str:
        """The folder to read, or "" once it is said that there is none."""
        folder = self.folder_input.text()
        if folder and os.path.isdir(folder):
            return folder
        QMessageBox.warning(self, "Create DB", "Choose the folder to read first.")
        return ""

    def change_path(self) -> None:
        """Write another folder into the database in place of the one it was built from."""
        ask = kit.Window("Change the base path", self, large=False)
        ask.setMinimumWidth(620)            # as high as its text needs
        old, new = QLineEdit(self._base), QLineEdit(placeholderText="Where the same folder is now…")
        old.setCursorPosition(0)

        def browse() -> None:
            folder = QFileDialog.getExistingDirectory(ask, "Where the folder is now", new.text())
            if folder:
                new.setText(os.path.normpath(folder))
                new.setCursorPosition(0)

        def change() -> None:
            was, now = old.text().strip(), new.text().strip()
            if not was or not now:
                kit.say(ask, "Fill in both.")
                return
            try:
                n = self._write_base(was, now)
            except sqlite3.Error as e:
                QMessageBox.critical(ask, "Change the base path", str(e))
                return
            ask.accept()
            self._take_db(self.db_file)
            kit.say(self, f"{n:,} path{'' if n == 1 else 's'} changed" if n else f"No path begins with {was}: nothing was changed.")

        ask.col.addWidget(kit.label("For a database whose folder has moved, or one brought from another computer: "
                                    "the documents are looked for in the new place.", "2", wrap=True))
        for name, field, *more in (("Old", old), ("New", new, kit.button("", "folder-open", browse, "Choose the folder"))):
            shown = kit.label(name, "2")
            shown.setMinimumWidth(30)
            ask.col.addLayout(kit.line(shown, (field, 1), *more))
        ask.col.addLayout(kit.line(None, kit.button("Cancel", slot=ask.reject),
                                   kit.button("Change", "check", change, kind="primary")))
        ask.exec()

    def _write_base(self, was: str, now: str) -> int:
        """Every path that begins with `was` begins with `now`; how many they are."""
        conn = sqlite3.connect(self.db_file)
        try:
            found = [(path.replace(was, now, 1), fid) for fid, path in conn.execute("SELECT id, path FROM files")
                     if path and path.startswith(was)]
            conn.executemany("UPDATE files SET path = ? WHERE id = ?", found)
            conn.commit()
            return len(found)
        finally:
            conn.close()

    # ── what the folder holds ────────────────────────────────────────────
    def scan_folder(self) -> None:
        folder = self._folder()
        if folder:
            self._say("Scanning the folder: each PDF is opened, to see whether its pages are scans…")
            job = builder.ScanWorker(folder)
            job.progress.connect(self._on_far)
            job.finished.connect(self._on_scanned)
            self._run(job)

    def _on_scanned(self, _counts, _need_ocr, scans: list, files: list) -> None:
        self._show_running(False)
        if not files:
            self._say("The scan was stopped." if self._job_stopped else "There are no files in the folder.")
            return
        ending = {end: kind[0] for kind in _KINDS for end in kind[3]}
        by_kind = defaultdict(list)
        for path in files:
            by_kind[ending.get(os.path.splitext(path)[1].lower())].append(path)
        # Which files a build of that kind alone reads, as IndexWorker takes it; None for what it cannot read.
        parts = [("All files", "folders", "accent", files, {})]
        parts += [(name, picture, tint, by_kind[name], {"ext_filter": ends}) for name, picture, tint, ends in _KINDS]
        parts += [("Need OCR", "image", "#c58208", scans, {"path_filter": set(scans)}),
                  ("Others, not read", "file", "ink3", by_kind[None], None)]
        self.counts.clear()
        for name, picture, tint, found, only in parts:
            if found:
                self.counts.add(self._count(name, picture, tint, found, only))
        self.counts.show()
        self._say(f"{len(files):,} files in the folder. Click a kind to list it, or to build a database of it alone.")

    def _count(self, name: str, picture: str, tint: str, files: list, only: dict | None) -> QWidget:
        chip = kit.button(f"{name}  {len(files):,}", tip="List them" + (", or build a database of them alone" if only else ""), kind="chip")
        chip.setIcon(icons.icon(picture, tint, tint))
        chip.setIconSize(QSize(18, 15))
        menu = QMenu(chip)
        menu.addAction(icons.icon("list"), "List them…").triggered.connect(lambda _checked=False: self._list_files(name, files))
        if only is not None:
            action = menu.addAction(icons.icon("database"), "Build a database of them alone…")
            action.triggered.connect(lambda _checked=False: self._build_only(only))
            menu.aboutToShow.connect(lambda: action.setEnabled(not self._running))
        chip.setMenu(menu)
        return chip

    def _list_files(self, name: str, files: list) -> None:
        folder = self.folder_input.text()
        win = kit.Window(f"{name}: {len(files):,} files", self)
        win.setAttribute(Qt.WA_DeleteOnClose)
        win.resize(780, 620)
        field, shown = QLineEdit(placeholderText="Part of a name or a folder…"), QListWidget()
        rows.dress(shown)
        shown.setUniformItemSizes(True)
        for path in sorted(files, key=rows.natural):
            under, name = os.path.split(os.path.relpath(path, folder))
            kind = doc_category.BY_KEY[doc_category.classify_name(name, path)]
            shown.addItem(_File(rows.Row(name, under, kind.picture, kind.tint), path))

        def narrow(text: str) -> None:
            text = text.strip().casefold()
            for i in range(shown.count()):
                shown.item(i).setHidden(text not in shown.item(i).path.casefold())

        field.textChanged.connect(narrow)
        shown.itemActivated.connect(self._start_file)
        sheet = kit.Card(margins=(0, 6, 0, 6))
        sheet.col.addWidget(shown)
        win.col.addWidget(field)
        win.col.addWidget(sheet, 1)
        win.show()

    # ── a build ──────────────────────────────────────────────────────────
    def start_index(self) -> None:
        if not self.db_file:
            QMessageBox.warning(self, "Create DB", "Make a new database or open one first.")
            return
        self._build(self.db_file, {})

    def _build_only(self, only: dict) -> None:
        """One kind of files into a database of its own. One that exists is added to, never
        replaced, so the dialog does not ask to overwrite it; with Incremental ticked the
        database of a build that was stopped carries on where it stopped."""
        path, _ = QFileDialog.getSaveFileName(self, "The database to build", "", _DB_FILES, options=QFileDialog.DontConfirmOverwrite)
        if path:
            self._build(path + ("" if path.endswith(".db") else ".db"), only)

    def _build(self, db_file: str, only: dict) -> None:
        folder = self._folder()
        if not folder or not self._carry_on(db_file):
            return
        self._use_db(db_file)
        self.worker = worker = builder.IndexWorker(folder, db_file, **self._ways(), **only)
        worker.progress.connect(self._on_progress)
        worker.finished.connect(self._on_built)
        worker.error.connect(self._on_failed)
        worker.preview.connect(self._on_page)
        worker.set_detail(self.shown.key() == "pages")
        self._say("Starting…")
        self._run(worker)

    def _carry_on(self, db_file: str) -> bool:
        """Where the last build of this database was cut off and Incremental is not ticked, ask
        whether to carry on from it or to read every file again. False to start none."""
        cut = builder.interrupted_build(db_file)
        if not cut or self.chk_incr.isChecked():
            return True
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle("The last build did not finish")
        box.setText(
            f"The last build of {os.path.basename(db_file)} stopped unexpectedly ({builder.where_cut_off(cut)}).\n\n"
            "Carry on from where it stopped? The files already in the database are skipped (Incremental). "
            "Reading every file again takes as long as the first build did. Either way, a file the app has "
            "quit on twice is left out until it changes.")
        carry = box.addButton("Carry on", QMessageBox.AcceptRole)
        again = box.addButton("Read every file again", QMessageBox.DestructiveRole)
        box.addButton(QMessageBox.Cancel)
        box.setDefaultButton(carry)
        box.exec()
        if box.clickedButton() is carry:
            self.chk_incr.setChecked(True)
        return box.clickedButton() in (carry, again)

    def _run(self, job) -> None:
        if self._job is not None:
            self._job.wait()                # it has said its last, and goes once its thread has ended
        self._job, self._job_stopped = job, False
        self._on_far(0, 0)
        self._show_running(True)
        job.start()

    def _show_running(self, on: bool) -> None:
        """Nothing it is working with is changed while it works; the search goes on."""
        self._running = on
        if not on:
            self.lbl_far.setText("")
        for part in (self.db_pill, self.btn_folder, self.btn_scan, self.chk_incr, self.chk_ocr, self.chk_semantic):
            part.setEnabled(not on)
        self._settle_ticks()
        for part, shown in ((self.btn_start, not on), (self.btn_stop, on), (self._pulse, on), (self.progress_bar, on)):
            part.setVisible(shown)
        self.btn_stop.setEnabled(on)

    def stop_index(self) -> None:
        if self._running:
            self._job_stopped = True
            self._job.stop()
            self.btn_stop.setEnabled(False)
            self._say("Stopping when the file being read is done…" if self._job is self.worker else "Stopping…")

    def _on_far(self, done: int, of: int) -> None:
        self.progress_bar.setValue(int(done / of * 100) if of else 0)
        self.lbl_far.setText(f"{done:,} of {of:,}  ({done / of:.0%})" if of else "")

    def _on_progress(self, done: int, of: int, what: str) -> None:
        self._on_far(done, of)
        if not self._job_stopped:
            self._say(what)

    def _on_page(self, name: str, png: bytes, chunks: list, total: int) -> None:
        """The first page of a file that was read, and the chunks of its text."""
        self.lbl_page.setText(name)
        self._page.show_page(png, "No picture of this page." if name.lower().endswith(".pdf") else "Not a PDF: it has no page to show.")
        parts = [f"<p>{muted(str(i))}&nbsp; " + (f"<b>{esc(head)}</b> &nbsp;" if head else "")
                 + esc((body or "")[:220].replace("\n", " ")) + "</p>" for i, (head, body) in enumerate(chunks, 1)]
        more = total - len(chunks)
        self._chunks.setHtml(f"<p>{muted(f'{total:,} chunk' + ('' if total == 1 else 's') + ' into the database')}</p>" + "".join(parts)
                             + (f"<p>{muted(f'and {more:,} more')}</p>" if more > 0 else ""))

    def _on_built(self, added: int, skipped: int) -> None:
        stopped = self._job_stopped
        self._show_running(False)
        self._show_db()
        head = "The build was stopped." if stopped else "The build is done."
        facts = f"{added:,} file{'' if added == 1 else 's'} added, {skipped:,} skipped."
        self._say(f"{head} {facts}")
        notes = [note for note in dict.fromkeys((self.worker.semantic_note, *self.worker.build_notes)) if note]
        if self.worker.skip_log:
            notes.append(f"What was left out is listed in:\n{self.worker.skip_log}")
        QMessageBox.information(self, "Create DB", "\n\n".join([f"{head}\n{facts}", *notes]))

    def _on_failed(self, error: str) -> None:
        self._show_running(False)
        self._say(f"The build stopped on an error: {error}", "red")
        QMessageBox.critical(self, "Create DB", error)

    # ── the library report ───────────────────────────────────────────────
    def library_report(self) -> None:
        """Write the library report (core/library_report.py) of the database where the user
        chooses, and open it."""
        folder = self._base if os.path.isdir(self._base) else self.folder_input.text()
        if not os.path.isdir(folder):
            QMessageBox.warning(self, "Library report", "The folder this database was built from is not on this computer:\n"
                                                        f"{self._base or '(none)'}\n\nChoose the folder first.")
            return
        out, _ = QFileDialog.getSaveFileName(self, "Save the library report", build_files.library_report(self.db_file),
                                             "Excel workbook (*.xlsx)")
        if not out:
            return
        job = builder.ReportWorker(self.db_file, folder, out + ("" if out.lower().endswith(".xlsx") else ".xlsx"))
        job.progress.connect(self._on_progress)
        job.done.connect(self._on_report)
        job.failed.connect(self._on_no_report)
        self._say("Writing the library report…")
        self._run(job)

    def _on_report(self, path: str, lines: list) -> None:
        self._show_running(False)
        self._say(f"The library report is written: {path}")
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Information)
        box.setWindowTitle("Library report")
        box.setText("\n".join(lines) + f"\n\nWritten to:\n{path}")
        opened = box.addButton("Open", QMessageBox.AcceptRole)
        box.addButton(QMessageBox.Close)
        box.setDefaultButton(opened)
        box.exec()
        if box.clickedButton() is opened:
            self._start(path)

    def _on_no_report(self, error: str) -> None:
        self._show_running(False)
        stopped = error == "Stopped."
        self._say("The library report was stopped." if stopped else f"No library report: {error}", "2" if stopped else "red")
        if not stopped:
            QMessageBox.critical(self, "Library report", error)

    # ── the search ───────────────────────────────────────────────────────
    def search_files(self) -> None:
        if not self.db_file:
            QMessageBox.warning(self, "Create DB", "Open a database first.")
            return
        asked = self._asked = (self.db_file, self.search_input.text().strip(), self.cmb_lot.currentData(),
                               self.cmb_disc.currentData(), self.cmb_source.currentData())
        self.lbl_results.setText("Searching…")
        Job.begin(asked, lambda: self._search(*asked), self._on_found)

    @staticmethod
    def _search(db_file: str, *what) -> list:
        conn = _read_only(db_file)
        try:
            return builder.search_db(conn, *what)
        finally:
            conn.close()

    def _on_found(self, asked: tuple, found, error: str) -> None:
        if asked != self._asked:                    # another was asked for since
            return
        self.results.clear()
        self.lbl_results.setText("")
        if error:
            QMessageBox.critical(self, "Search", error)
            return
        for hit in found:
            self.results.addItem(self._found(*hit))
        self.results.scrollToTop()
        n, apart = len(found), sum(hit[-1] for hit in found)
        self.lbl_results.setText((f"The first {_MOST} files" if n == _MOST else f"{n} file{'' if n == 1 else 's'}")
                                 + (f", {apart} of them in grey: every word, not together" if apart else ""))

    @staticmethod
    def _found(name, path, _kind, lot, disc, system, _number, revision, scanned, ocr, page_count, pages, loose) -> _File:
        side = "\n".join((" ".join(filter(None, (lot, disc, system))), doc_source.source_label(scanned, ocr)))
        return _File(rows.document(name, path, doc_category.classify(name, path, disc or ""), revision,
                                   chips=tuple(filter(None, pages.split(", "))), side=side, faint=loose),
                     path, "\n\n".join(doc_source.about(path, scanned, ocr, page_count, pages, loose)))

    def _open_file(self, item: _File) -> None:
        """A document of the database, from the folder that was built or the one it is in now."""
        full = os.path.join(self._base, item.path)
        if self._base and long_paths.exists(full):
            self._start(full)
        else:
            QMessageBox.warning(self, "Open the file", f"The file is not there:\n{full}\n\nIf the folder has moved, change the base path "
                                                       "(in the menu of the database).")

    def _start_file(self, item: _File) -> None:
        self._start(item.path)

    def _start(self, path: str) -> None:
        try:
            long_paths.start(path)
        except OSError as e:
            QMessageBox.warning(self, "Open the file", f"Windows could not open it:\n{path}\n\n{e}")
