"""
ui/main_window.py — FileSearchApp, the main window, and File Search, the first of its tabs.

The bar at the left (ui/side_bar.py) turns between the four tabs and opens the panels at the
right: containers, tools, add-ons. File Search is written here; the other tabs are widgets of
their own (ui/index_search_window.py, ui/notebooklm_tab.py, ui/claude_assistant/widget.py).
"""
import os
import json
import collections
import stat
import webbrowser
from datetime import datetime
from functools import partial

from PySide6.QtWidgets import (
    QMainWindow, QWidget, QVBoxLayout, QGridLayout,
    QInputDialog, QLineEdit, QFileDialog,
    QTreeWidget, QTreeWidgetItem, QMessageBox,
    QTextEdit, QDialog, QMenu, QApplication,
    QStackedWidget, QSplitter, QToolButton, QSizePolicy,
)
from PySide6.QtCore import Qt, QSize
from PySide6.QtGui import QCursor, QAction, QKeySequence, QShortcut

import paths
from ui import icons, kit, rows, themes, ui_state
import core.search_engine    as search_engine
from core import doc_category, long_paths, loto
import core.container_manager as container_manager
from core.container_manager import get_file_containers
from core.file_stats import record_open
import core.synonym_manager   as synonym_manager
import core.excel_bridge      as excel_bridge
from core.workers import Job

from ui.help_dialog import HelpDialog
from ui.history_window import HistoryWindow
from ui.index_search_window import IndexSearchWidget, dcs_folder
from ui.notebooklm_tab import NotebookLMWidget
from ui.list_files_window import show_list_files_window
from ui.side_bar import SideBar
from ui.sync_folder_window import show_sync_folder_window
from ui.google_sheet_window import show_google_sheet_window
from ui.pdf_preview import PdfPreviewWidget
from ui.container_tree import ContainerOrgChartWidget
from ui.claude_assistant import ClaudeAssistantWidget

# File Search's rows: a file's name, date, type, size, path and containers are the item's six
# texts, as the code that opens, copies and moves files reads them. A row without a path (a
# group of duplicates, "No files found") is no file. What a row is for and how it is ordered:
_KIND_ROLE  = Qt.UserRole + 1           # a key of doc_category
_MTIME_ROLE = Qt.UserRole + 2
_BYTES_ROLE = Qt.UserRole + 3
_ORDERS = {"function": "Function", "name": "Name", "date": "Date modified", "size": "Size", "type": "Type",
           "folder": "Folder"}
_SORT_KEY, _ONE_LINE_KEY, _PREVIEW_KEY = "file_search_sort", "file_search_one_line", "file_search_preview"


class MultiFolderDialog(kit.Window):
    """Dialog chọn nhiều folder để search cùng lúc."""

    def __init__(self, current_folders: list[str], parent=None):
        super().__init__("Select Folders", parent, large=False)
        self.setMinimumWidth(560)

        from PySide6.QtWidgets import QScrollArea, QDialogButtonBox

        outer = self.col

        # Scroll area chứa các hàng folder
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setMinimumHeight(120)
        scroll.setMaximumHeight(400)
        inner_widget = QWidget(objectName="inner")
        self._rows_lay = QVBoxLayout(inner_widget)
        self._rows_lay.setSpacing(6)
        self._rows_lay.setContentsMargins(0, 0, 0, 0)
        self._rows_lay.setAlignment(Qt.AlignTop)
        scroll.setWidget(inner_widget)
        outer.addWidget(scroll)

        self._rows: list[QLineEdit] = []

        # Tạo các hàng từ current_folders, hoặc 3 hàng trống nếu chưa có
        for val in current_folders or ["", "", ""]:
            self._add_row(val)

        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        outer.addLayout(kit.line(kit.button("Add folder", "plus", self._add_row), None, btns))

    def _add_row(self, value: str = ""):
        row_widget = QWidget()
        entry = QLineEdit(value, placeholderText="Folder (leave empty to skip)")
        row_widget.setLayout(kit.line(
            (entry, 1),
            kit.button("", "folder-open", lambda: self._browse(entry), "Browse"),
            kit.button("", "x", lambda: self._remove_row(row_widget, entry), "Remove", kind="quiet"), gap=6))
        self._rows_lay.addWidget(row_widget)
        self._rows.append(entry)

    def _remove_row(self, row_widget: QWidget, entry: QLineEdit):
        if len(self._rows) <= 1:
            return  # giữ ít nhất 1 hàng
        self._rows.remove(entry)
        row_widget.setParent(None)
        row_widget.deleteLater()

    def _browse(self, entry: QLineEdit):
        start_dir = entry.text().strip() or ui_state.get("last_browse_dir", "")
        folder = QFileDialog.getExistingDirectory(self, "Select Folder", start_dir)
        if folder:
            entry.setText(folder)
            ui_state.put("last_browse_dir", folder)

    def get_folders(self) -> list[str]:
        return [e.text().strip() for e in self._rows if e.text().strip()]


class FileSearchApp(QMainWindow):

    def __init__(self):
        super().__init__()
        self.setWindowTitle("File Search and Management")
        self.setGeometry(100, 100, 1280, 800)

        self.containers:         dict = {}
        self.container_parents:  dict = {}
        self.exe_addons:         list = []
        self._files_shown = False       # the list holds the files of a search (not folders or duplicates)
        self._history = None            # the window of Load Data, once it was opened

        self._setup_body()
        self._bind_help_f1()

        self.load_data_from_file()
        self.load_exe_addons()
        self._restore_last_folder()

    def _restore_last_folder(self):
        folder = ui_state.get("last_single_folder", "")
        if folder and os.path.isdir(folder):
            self._folder = folder
            self._show_folders()

    # ══════════════════════════════════════════════════════════════
    #  SETUP HELPERS
    # ══════════════════════════════════════════════════════════════

    def _setup_body(self):
        """The bar at the left, the tab in front, and the panel that is open beside it."""
        page = kit.Page()
        self.setCentralWidget(page)

        self._search_tabs = QStackedWidget()
        self._search_tabs.addWidget(self._build_file_search())
        self.db_search_widget = IndexSearchWidget()
        self._search_tabs.addWidget(self.db_search_widget)
        self.notebooklm_widget = NotebookLMWidget()
        self._search_tabs.addWidget(self.notebooklm_widget)
        self.claude_assistant_widget = ClaudeAssistantWidget()
        self._search_tabs.addWidget(self.claude_assistant_widget)
        for asked, show in ((self.notebooklm_widget.open_preview, self.pdf_preview.load),
                            (self.notebooklm_widget.mind_map, self._map_file),
                            (self.notebooklm_widget.mind_map_online, self.pdf_preview.map_source),
                            (self.notebooklm_widget.show_map, self.pdf_preview.show_map)):
            asked.connect(self._reveal_pdf_preview)
            asked.connect(show)
        self.notebooklm_widget.goto_page.connect(self.pdf_preview.goto_page)
        self.pdf_preview.ask_notebook.connect(self._ask_about_node)

        self._right_stack = QStackedWidget()
        self._right_stack.setVisible(False)
        self._right_stack.setMinimumWidth(300)
        self._right_stack.addWidget(self._build_containers_page())  # 0
        self._right_stack.addWidget(self._build_tools_page())       # 1
        self._right_stack.addWidget(self._build_exe_page())         # 2

        self._outer_splitter = QSplitter(Qt.Horizontal)
        self._outer_splitter.addWidget(self._search_tabs)
        self._outer_splitter.addWidget(self._right_stack)
        self._outer_splitter.setHandleWidth(kit.GAP)

        self._side_bar = bar = SideBar()
        bar.tab_picked.connect(self._search_tabs.setCurrentIndex)
        self._search_tabs.currentChanged.connect(bar.show_tab)
        bar.panel_picked.connect(self._switch_panel)
        bar.settings_asked.connect(self._open_llm_settings)
        bar.colours_picked.connect(self._set_colours)
        for keys, step in (("Ctrl+Tab", 1), ("Ctrl+Shift+Tab", -1)):
            QShortcut(QKeySequence(keys), self, activated=partial(self._turn_tab, step))

        body = kit.line(bar, (self._outer_splitter, 1), gap=kit.GAP, margins=(0, 0, kit.GAP, 0))
        self._outer_splitter.setContentsMargins(0, kit.GAP, 0, kit.GAP)
        page.setLayout(body)

    def _turn_tab(self, step: int):
        self._search_tabs.setCurrentIndex((self._search_tabs.currentIndex() + step) % self._search_tabs.count())

    def _build_file_search(self) -> QWidget:
        """The files found in a card at the left, the pages of the one picked at the right."""
        self._multi_folder_mode = False
        self._folder = ""
        self._multi_folders: list[str] = []
        card = kit.Card(margins=(0, 14, 0, 8))
        side = (16, 0, 16, 0)

        # One row: where to look, and what for. Made in that order, which is the order Tab takes.
        self.btn_folder_toggle = kit.button("Folder", slot=self._toggle_folder_mode, kind="folder", checkable=True)
        self.folder_shown = kit.Shown(most=560)         # room for 99 in 100 of the library's folders
        self.browse_btn = kit.button("", "folder-open", self.browse_folder, "Browse", "folder")
        self.filename_entry = QLineEdit(placeholderText="File name:  A,B either    A*B both    A%B not B")
        self.filename_entry.setMinimumWidth(160)        # a long path gives way to it
        self.filename_entry.returnPressed.connect(self.search_files)
        self.filename_entry.setToolTip(
            "<b>Search syntax:</b><br>"
            "&nbsp;&nbsp;<code>A , B</code> &nbsp;→ contains A <b>or</b> B<br>"
            "&nbsp;&nbsp;<code>A * B</code> &nbsp;→ contains <b>both</b> A and B<br>"
            "&nbsp;&nbsp;<code>A % B</code> &nbsp;→ contains A, <b>excludes</b> B<br>"
            "&nbsp;&nbsp;<code>@keyword</code> → fuzzy search + synonyms<br>"
            "&nbsp;&nbsp;<code>folder:name</code> → search folders instead of files<br>"
            "&nbsp;&nbsp;<code>$stats</code> → view file-open statistics"
        )
        self.search_btn = kit.button("Search", "search", self.search_files, kind="primary")
        card.col.addLayout(kit.line(self.btn_folder_toggle, self.folder_shown, self.browse_btn,
                                    (self.filename_entry, 1), self.search_btn, gap=6, margins=(10, 0, 16, 0)))
        self._show_folders()

        self.chips = kit.Chips()
        self.chips.picked.connect(self._show_kind)
        card.col.addLayout(kit.line((self.chips, 1), margins=side))

        self.result_count = kit.label("", "3")
        order, backwards = (ui_state.get(_SORT_KEY) or ["", False])[:2]
        self.sort_btn = kit.SortButton(_ORDERS, order, backwards)
        self.sort_btn.changed.connect(self._on_order_picked)
        self.btn_one_line = kit.button("", "rows", self._on_one_line, "One line for each file", "quiet", checkable=True)
        self.btn_one_line.setChecked(bool(ui_state.get(_ONE_LINE_KEY)))
        self.btn_preview = kit.button("Preview", "file-text", tip="Show the pages of the file picked beside the list",
                                      kind="quiet", checkable=True)
        self.btn_preview.toggled.connect(self._set_preview_visible)
        card.col.addLayout(kit.line(self.result_count, None, self.sort_btn, self.btn_one_line, self.btn_preview, gap=2,
                                    margins=(16, 0, 10, 0)))

        self.tree_widget = tree = QTreeWidget()
        tree.setColumnCount(6)
        tree.setSelectionMode(QTreeWidget.ExtendedSelection)
        self._rows = rows.dress(tree, self._describe_row, self.btn_one_line.isChecked())
        tree.itemPressed.connect(lambda *_: tree.setFocus())
        tree.itemDoubleClicked.connect(self.open_file)
        tree.itemClicked.connect(self._on_tree_item_clicked)
        tree.setContextMenuPolicy(Qt.CustomContextMenu)
        tree.customContextMenuRequested.connect(self.show_treeview_context_menu)
        tree.viewport().installEventFilter(self)
        tree.installEventFilter(self)
        card.col.addWidget(tree, 1)

        self.pdf_preview = PdfPreviewWidget()
        self._preview_card = kit.Card(margins=(8, 6, 8, 8))
        self._preview_card.col.addWidget(self.pdf_preview)
        self._splitter = kit.FoldSplitter(share=0.42, least=520, most=1300)
        self._splitter.addWidget(card)
        self._splitter.addWidget(self._preview_card)
        self._splitter.setCollapsible(1, False)
        self.btn_preview.setChecked(bool(ui_state.get(_PREVIEW_KEY, True)))
        self._preview_card.setVisible(self.btn_preview.isChecked())
        return self._splitter

    def _set_preview_visible(self, on: bool) -> None:
        """Driven by the button's own state: isVisible() is False on every other tab,
        whatever the preview was last told to do."""
        self._preview_card.setVisible(on)
        if on:
            self._splitter.deal()
        ui_state.put(_PREVIEW_KEY, on)

    def _switch_panel(self, index: int):
        """Open the panel beside the tab, or close it when it is the one that is open."""
        sizes = self._outer_splitter.sizes()
        if self._right_stack.isVisible() and self._right_stack.currentIndex() == index:
            self._right_stack_width = sizes[1]
            self._right_stack.setVisible(False)
            index = -1
        else:
            self._right_stack.setCurrentIndex(index)
            if not self._right_stack.isVisible():
                self._right_stack.setVisible(True)
                wide = getattr(self, "_right_stack_width", 420)
                self._outer_splitter.setSizes([max(self._outer_splitter.width() - wide, 200), wide])
        self._side_bar.show_panel(index)

    def _open_llm_settings(self):
        """LLM models and API keys — one setting for the whole app."""
        from ui.pdf_preview import LLMSettingsDialog
        LLMSettingsDialog(self).exec()

    def _say(self, text: str, msec: int = 5000):
        kit.say(self, text, msec)

    def _tool_button(self, name: str, text: str) -> QToolButton:
        """Tools-panel button: icon stacked over its label."""
        btn = QToolButton()
        btn.setText(text)
        btn.setIcon(icons.icon(name, "accent"))
        btn.setToolButtonStyle(Qt.ToolButtonTextUnderIcon)
        btn.setIconSize(QSize(24, 24))
        btn.setCursor(QCursor(Qt.PointingHandCursor))
        btn.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        btn.setMinimumHeight(72)
        return btn

    def _build_containers_page(self) -> QWidget:
        page = kit.Card(margins=(10, 10, 10, 10))
        self.org_chart = ContainerOrgChartWidget(page)
        self.org_chart.btn_add_file.clicked.connect(self.add_to_container)
        self.org_chart.containers_changed.connect(self._on_containers_changed)
        self.org_chart.file_open_requested.connect(
            lambda fp: (record_open(fp, paths.STATS_FILE), self._start_file(fp))
        )
        self.org_chart.file_clicked.connect(self._on_container_file_clicked)
        self.org_chart.file_context_menu_requested.connect(self._add_contained_to_notebooklm)
        self.org_chart.fullscreen_requested.connect(self._toggle_container_fullscreen)
        page.col.addWidget(self.org_chart)
        return page

    def _build_tools_page(self) -> QWidget:
        page = kit.Card(margins=(16, 14, 16, 14), gap=12)
        page.col.addWidget(kit.label("Tools", "title"))
        self.search_duplicates_button = dup_btn = self._tool_button("copy", "Duplicates")
        self._loto_button = self._tool_button("lock", "LOTO Drawings")
        tools = [
            (self._tool_button("list",       "List Files"),      self.list_files_in_folder),
            (self._tool_button("refresh-cw", "Sync Folders"),    self.sync_folders),
            (dup_btn,                                            self.search_duplicates),
            (self._tool_button("square-pen", "Open Notes"),      self.open_or_create_notes),
            (self._tool_button("link-2",     "Hyperlink Notes"), self.get_hyperlink_from_tree_view),
            (self._tool_button("sheet",      "Google Sheet"),    self.check_google_sheet),
            (self._tool_button("database",   "Create DB"),       self.open_create_db),
            (self._loto_button,                                  self.mark_loto_drawings),
            (self._tool_button("trending-up", "Load Data"),      self.open_history),
        ]
        grid = QGridLayout()
        grid.setSpacing(8)
        for i, (btn, fn) in enumerate(tools):
            btn.clicked.connect(lambda _checked=False, fn=fn: fn())
            grid.addWidget(btn, i // 2, i % 2)
        page.col.addLayout(grid)
        page.col.addStretch()
        return page

    def _build_exe_page(self) -> QWidget:
        page = kit.Card(margins=(16, 14, 16, 14), gap=12)
        page.col.addLayout(kit.line(kit.label("Add-ons", "title"), None,
                                    kit.button("Add a program", "plus", self.add_exe_to_frame_2)))
        self.exe_list_layout = QVBoxLayout()
        page.col.addLayout(self.exe_list_layout)
        page.col.addStretch()
        return page

    def _bind_help_f1(self):
        act = QAction(self)
        act.setShortcut(QKeySequence("F1"))
        act.triggered.connect(lambda: HelpDialog(self).exec())
        self.addAction(act)

    def showEvent(self, event):
        super().showEvent(event)
        kit.tint_title_bar(self)

    def _set_colours(self, palette: themes.Palette):
        """Change the colours of the whole app. A tab whose pages carry colours of their own
        (answers, a card's values) says so by having `restyle`, and writes them again."""
        themes.choose(palette)
        themes.use(QApplication.instance())
        for window in QApplication.topLevelWidgets():
            if window.isWindow() and window.isVisible():
                kit.tint_title_bar(window)
        for part in (*map(self._search_tabs.widget, range(self._search_tabs.count())), self.org_chart, self.pdf_preview):
            restyle = getattr(part, "restyle", None)
            if restyle is not None:
                restyle()

    # ══════════════════════════════════════════════════════════════
    #  FILE UTILS
    # ══════════════════════════════════════════════════════════════

    @staticmethod
    def _size_text(size: int) -> str:
        return f"{size / 1048576:,.1f} MB" if size >= 104858 else f"{max(1, round(size / 1024))} KB"

    def _make_tree_item(self, name: str, path: str) -> QTreeWidgetItem:
        """A file or a folder found, as a row; see _KIND_ROLE for what stands where."""
        mtime, size, folder, date = 0, 0, False, ""
        try:
            found = os.stat(path)
            mtime, size, folder = found.st_mtime, found.st_size, stat.S_ISDIR(found.st_mode)
            date = datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M")
        except (OSError, ValueError, OverflowError):
            pass
        ending = os.path.splitext(path)[1][1:].upper()
        item = QTreeWidgetItem([name, date, "DIR" if folder else ending or "FILE",
                                "" if folder or not mtime else self._size_text(size), path, ""])
        item.setData(0, _KIND_ROLE, "" if folder else doc_category.classify_name(name, path))
        item.setData(0, _MTIME_ROLE, mtime)
        item.setData(0, _BYTES_ROLE, size)
        item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
        item.setCheckState(0, Qt.Unchecked)
        return item

    @staticmethod
    def _make_heading(text: str) -> QTreeWidgetItem:
        """A line of the list that is no file."""
        item = QTreeWidgetItem([text])
        item.setFlags(Qt.ItemIsEnabled)
        return item

    def _describe_row(self, index) -> rows.Row | None:
        item = self.tree_widget.itemFromIndex(index)
        if item is None:
            return None
        path = item.text(4)
        if not path:
            return rows.Row(item.text(0), heading=True)
        kind = doc_category.BY_KEY.get(item.data(0, _KIND_ROLE))
        return rows.Row(item.text(0), os.path.dirname(path), kind.picture if kind else "folder-open",
                        kind.tint if kind else "#c58208", side="\n".join(filter(None, (item.text(1), item.text(3)))),
                        badge=item.text(5))

    # ══════════════════════════════════════════════════════════════
    #  SEARCH
    # ══════════════════════════════════════════════════════════════

    def _toggle_folder_mode(self):
        self._multi_folder_mode = not self._multi_folder_mode
        if self._multi_folder_mode and not self._multi_folders:
            self._multi_folders = [f for f in ui_state.get("last_multi_folders", []) if os.path.isdir(f)]
        self._show_folders()

    def _show_folders(self):
        """Say where is searched: one folder by its path, several by their names."""
        many = self._multi_folder_mode
        self.btn_folder_toggle.setChecked(many)
        self.btn_folder_toggle.setText("Folders" if many else "Folder")
        self.btn_folder_toggle.setToolTip("Search in one folder" if many else "Search in several folders at once")
        where = [os.path.normpath(f) for f in self._get_search_folders()]
        if len(where) > 1:
            names = ", ".join(os.path.basename(f) or f for f in where)
            self.folder_shown.say(f"{len(where)} folders: {names}", "\n".join(where))
        elif where:
            self.folder_shown.say(where[0], where[0], cut=Qt.ElideLeft)     # its last folders say the most
        else:
            self.folder_shown.say("No folder chosen", ink="3")

    def browse_folder(self):
        if self._multi_folder_mode:
            dlg = MultiFolderDialog(self._multi_folders, self)
            if dlg.exec() == QDialog.Accepted:
                self._multi_folders = dlg.get_folders()
                if self._multi_folders:
                    ui_state.put("last_browse_dir", self._multi_folders[-1])
                    ui_state.put("last_multi_folders", self._multi_folders)
        else:
            start_dir = self._folder or ui_state.get("last_browse_dir", "")
            folder = QFileDialog.getExistingDirectory(self, "Select Folder", start_dir)
            if folder:
                self._folder = folder
                ui_state.put("last_browse_dir", folder)
                ui_state.put("last_single_folder", folder)
        self._show_folders()

    def _get_search_folders(self) -> list[str]:
        """Trả về danh sách folder cần search (1 hoặc nhiều)."""
        return [f for f in (self._multi_folders if self._multi_folder_mode else [self._folder]) if f]

    def search_files(self):
        folders = self._get_search_folders()
        keyword = self.filename_entry.text().strip()
        if not folders or not keyword:
            QMessageBox.warning(self, "Input Error", "Please choose a folder and type part of a file name.")
            return

        if keyword == "$synonym":
            self.edit_synonyms()
            return

        if keyword == "$stats":
            from ui.stats_dialog import StatsDialog
            StatsDialog(paths.STATS_FILE, self).exec()
            return

        import re as _re
        _cm = _re.fullmatch(r"@colour(\d{1,2})", keyword, _re.IGNORECASE)
        if _cm:
            self._set_colours(themes.PALETTES[int(_cm.group(1)) % len(themes.PALETTES)])
            return

        self.search_btn.setText("Searching…")
        self.search_btn.setEnabled(False)
        QApplication.setOverrideCursor(Qt.WaitCursor)
        QApplication.processEvents()
        try:
            if keyword.lower().startswith("folder:"):
                q = keyword[7:].strip()
                if not q:
                    return
                results = []
                for folder in folders:
                    results += search_engine.search_folders_by_name(folder, q)
                self.display_results(results, "folder")
            else:
                results = []
                for folder in folders:
                    if keyword.startswith("@"):
                        synonyms = synonym_manager.load_synonyms(paths.SYNONYMS_FILE)
                        results += search_engine.fuzzy_search(folder, keyword[1:], synonyms)
                    else:
                        results += search_engine.search_files_by_name(folder, keyword)
                self.display_results(results)
        finally:
            QApplication.restoreOverrideCursor()
            self.search_btn.setEnabled(True)
            self.search_btn.setText("Search")

    def display_results(self, results: list, what: str = "file"):
        """Show the files, or the folders, that a search found: [(name, path)]."""
        seen: set = set()
        unique = [(n, p) for n, p in results
                  if os.path.normpath(p) not in seen and not seen.add(os.path.normpath(p))]
        self._files_shown = what == "file" and bool(unique)
        self._fill([self._make_tree_item(name, path) for name, path in unique] or
                   [self._make_heading(f"No {what}s found")])
        self._sort_rows()
        self._count_rows()

    def _fill(self, items: list):
        self.tree_widget.clear()
        self.tree_widget.addTopLevelItems(items)
        self._mark_saved_items()

    def _files(self, hidden: bool = True) -> list:
        """The rows that are files or folders; `hidden` False leaves out those that a chip
        has put out of sight."""
        tree = self.tree_widget
        found = (tree.topLevelItem(i) for i in range(tree.topLevelItemCount()))
        return [i for i in found if i.text(4) and (hidden or not i.isHidden())]

    def _count_rows(self):
        """Say how many files are listed, and of which kinds."""
        found = self._files()
        kinds = collections.Counter(i.data(0, _KIND_ROLE) for i in found) if self._files_shown else {}
        self.chips.show_parts([(c, kinds[c.key]) for c in doc_category.CATEGORIES if kinds.get(c.key)])
        what = "folder" if found and found[0].text(2) == "DIR" else "file"
        self.result_count.setText(f"{len(found):,} {what}{'' if len(found) == 1 else 's'}" if found else "")
        self._show_kind(self.chips.key)

    def _show_kind(self, kind: str):
        """Only the files of one kind, or all."""
        for item in self._files():
            item.setHidden(bool(kind) and item.data(0, _KIND_ROLE) != kind)

    def _on_order_picked(self, order: str, backwards: bool):
        ui_state.put(_SORT_KEY, [order, backwards])
        self._sort_rows()

    def _on_one_line(self):
        ui_state.put(_ONE_LINE_KEY, self.btn_one_line.isChecked())
        self._rows.set_one_line(self.btn_one_line.isChecked())

    def _sort_rows(self):
        """Put the list in the order picked. The items stay the same, and so do their ticks.
        Groups of duplicates keep their files together."""
        if any(not i.text(4) for i in map(self.tree_widget.topLevelItem, range(self.tree_widget.topLevelItemCount()))):
            return
        by = {"function": lambda i: (doc_category.RANK.get(i.data(0, _KIND_ROLE), -1), i.text(0).lower()),
              "name": lambda i: i.text(0).lower(),
              "date": lambda i: -i.data(0, _MTIME_ROLE),
              "size": lambda i: -i.data(0, _BYTES_ROLE),
              "type": lambda i: (i.text(2), i.text(0).lower()),
              "folder": lambda i: (os.path.dirname(i.text(4)).lower(), i.text(0).lower())}[self.sort_btn.key]
        front = self.tree_widget.currentItem()
        items = sorted(self.tree_widget.invisibleRootItem().takeChildren(), key=by, reverse=self.sort_btn.backwards)
        self.tree_widget.addTopLevelItems(items)
        if front is not None:
            self.tree_widget.setCurrentItem(front)
        self._show_kind(self.chips.key)

    def _drop_rows(self, gone: list):
        """Files moved or deleted: their rows go."""
        for item in gone:
            self.tree_widget.takeTopLevelItem(self.tree_widget.indexOfTopLevelItem(item))
        self._count_rows()

    def _mark_saved_items(self):
        """Name on each file's row the containers it is saved in."""
        for item in self._files():
            names = ", ".join(get_file_containers(item.text(4), self.containers))
            item.setText(5, names)
            item.setToolTip(0, item.text(4) + (f"\nSaved to: {names}" if names else ""))

    # ── Duplicate search (background thread) ─────────────────────

    def search_duplicates(self):
        folders = self._get_search_folders()
        if not folders:
            QMessageBox.warning(self, "Input Error", "Please choose a folder first.")
            return
        self.search_duplicates_button.setEnabled(False)
        self.search_duplicates_button.setText("Searching…")
        self._files_shown = False
        self._fill([self._make_heading("Searching for duplicates…")])
        self._count_rows()
        self._search_tabs.setCurrentIndex(0)

        # One folder: with several chosen, the first of them.
        Job.begin(None, lambda: search_engine.find_duplicate_files(folders[0]), self._on_duplicates_found)

    def _on_duplicates_found(self, _about, groups, _error: str):
        self.search_duplicates_button.setEnabled(True)
        self.search_duplicates_button.setText("Duplicates")
        items = []
        for idx, g in enumerate(groups or [], start=1):
            items.append(self._make_heading(f"Group {idx}  ·  {len(g['files'])} files"))
            items += [self._make_tree_item(name, path) for name, path in g["files"]]
        self._files_shown = False
        self._fill(items or [self._make_heading("No duplicates found")])
        self._count_rows()

    def _database(self) -> str:
        """The database picked in DB Search, or the first of its list that is there."""
        search = self.db_search_widget
        return next((p for p in (search.db_selector.currentData(), *search.db_paths) if p and os.path.isfile(p)), "")

    def open_history(self):
        """What the plant recorded: DSH files loaded, and their signals drawn (ui/history_window.py)."""
        if self._history is None:
            self._history = HistoryWindow(self)
        self._history.open(self._database(), dcs_folder())

    def mark_loto_drawings(self):
        """An isolation list picked; the drawings with its steps marked on them opened (core/loto.py)."""
        db = self._database()
        if not db:
            QMessageBox.information(self, "LOTO Drawings", "Add a database in DB Search first: the drawings are found in it.")
            return
        source, _ = QFileDialog.getOpenFileName(self, "Isolation list (LOTO)", "", "Isolation list (*.pdf *.xlsx *.xlsm)")
        if not source:
            return
        self._loto_button.setEnabled(False)
        self._loto_button.setText("Marking…")
        Job.begin(None, lambda: loto.make(source, db, paths.REPORTS_DIR), self._on_loto_marked)

    def _on_loto_marked(self, _about, made, error: str):
        self._loto_button.setEnabled(True)
        self._loto_button.setText("LOTO Drawings")
        if not error:
            try:
                long_paths.start(made.path)
            except OSError as e:
                error = f"{made.path}\n\n{e}"
        if error:
            QMessageBox.warning(self, "LOTO Drawings", error.removeprefix("ValueError: "))
            return
        left = [f"{what}: step {', '.join(map(str, numbers))}"
                for what, numbers in (("On no drawing", made.missing), ("Without a tag", made.untagged)) if numbers]
        self._say("  ·  ".join([f"{made.steps} steps, {made.drawings} drawings", *left]), 12000 if left else 5000)

    # ══════════════════════════════════════════════════════════════
    #  TREE CONTEXT MENU / OPEN FILE
    # ══════════════════════════════════════════════════════════════

    def _checked_or_selected_items(self):
        """The files ticked or, with none ticked, those selected. A row that a chip has put
        out of sight is not among them: nothing is deleted that is not seen."""
        seen = self._files(hidden=False)
        return [i for i in seen if i.checkState(0) == Qt.Checked] or [i for i in seen if i.isSelected()]

    def show_treeview_context_menu(self, position):
        item = self.tree_widget.itemAt(position)
        if not item or not item.text(4):     # nothing, or a heading
            return
        file_path = item.text(4)
        is_dir = item.text(2) == "DIR"
        menu = QMenu(self)

        def act(icon_name: str, label: str):
            return menu.addAction(icons.icon(icon_name), label)

        act("folder-open", "Open Folder").triggered.connect(
            lambda: self._open_folder_path(file_path if is_dir else os.path.dirname(file_path))
        )
        act("copy", "Copy Path").triggered.connect(
            lambda: self.get_link_from_tree_view()
        )
        act("clipboard-copy", "Copy Name").triggered.connect(
            lambda: self.get_name_from_tree_view()
        )
        menu.addSeparator()
        act("notebook-pen", "Add to NotebookLM").triggered.connect(
            self._add_selected_to_notebooklm
        )
        act("message-circle", "Ask NbLM about this file").triggered.connect(
            lambda: self._ask_nlm_about_file(file_path)
        )
        menu.addSeparator()
        act("copy-plus", "Copy to folder").triggered.connect(
            lambda: self._copy_files_from_tree(item)
        )
        act("folder-input", "Move to folder").triggered.connect(
            lambda: self._move_files_from_tree(item)
        )
        act("trash-2", "Delete file").triggered.connect(
            lambda: self._delete_file_from_tree(item, file_path)
        )

        # ── Folder search actions (chỉ hiện khi kết quả là folder) ──
        if is_dir:
            # Chỉ lấy folder được CHECK bằng checkbox — không dùng selection
            checked_dirs = [i.text(4) for i in self._files(hidden=False)
                            if i.checkState(0) == Qt.Checked and i.text(2) == "DIR"]
            targets = checked_dirs or [file_path]
            menu.addSeparator()
            act("folder-plus", "Add to search folders").triggered.connect(
                lambda: self._add_to_search_folders(targets)
            )

        menu.exec(QCursor.pos())

    # ══════════════════════════════════════════════════════════════
    #  FOLDER SEARCH NAVIGATION  (tính năng mới — dùng kết quả folder:
    #  để tiếp tục tìm kiếm bên trong)
    # ══════════════════════════════════════════════════════════════

    def _add_to_search_folders(self, folder_paths: list[str]):
        """Đặt folder(s) được chọn làm danh sách search (thay thế hoàn toàn)."""
        seen: set = set()
        valid = [os.path.normpath(p) for p in folder_paths
                 if p and os.path.isdir(p)
                 and os.path.normpath(p) not in seen and not seen.add(os.path.normpath(p))]
        if not valid:
            self._say("No valid folders selected.")
            return
        self._multi_folder_mode, self._multi_folders = True, valid
        self._show_folders()
        ui_state.put("last_multi_folders", valid)
        ui_state.put("last_browse_dir", valid[-1])
        self._say(f"Search folders set: {len(valid)} folder(s).")

    def _ask_nlm_about_file(self, file_path: str):
        self._search_tabs.setCurrentWidget(self.notebooklm_widget)
        self.notebooklm_widget.ask_about_file(file_path)

    def eventFilter(self, obj, event):
        from PySide6.QtCore import QEvent
        tree_widget = getattr(self, "tree_widget", None)
        if tree_widget is not None and obj is tree_widget and event.type() == QEvent.KeyPress:
            if event.key() == Qt.Key_A and event.modifiers() == Qt.ControlModifier:
                self._check_all_items()
                return True
            if event.key() == Qt.Key_A and event.modifiers() == (Qt.ControlModifier | Qt.ShiftModifier):
                self._check_all_items(False)
                return True
        if tree_widget is not None and obj is tree_widget.viewport() and event.type() == QEvent.MouseButtonPress:
            item = tree_widget.itemAt(event.pos())
            if item is None:
                tree_widget.clearSelection()
        return super().eventFilter(obj, event)

    def _check_all_items(self, on: bool = True):
        """Tick every file in sight (Ctrl+A), or no file at all (Ctrl+Shift+A)."""
        for item in self._files(hidden=not on):
            item.setCheckState(0, Qt.Checked if on else Qt.Unchecked)

    def closeEvent(self, event):
        self.notebooklm_widget.delete_temporary()
        # Create DB is a window of its own, and the app goes on for as long as it is open. Closed
        # with this one, but not while it works: a build runs for hours, and quitting would end it
        # in the middle of a document. It is shown then, also where it had been closed.
        create_db = getattr(self, "_create_db_win", None)
        if create_db is not None:
            (create_db.show if create_db.busy() else create_db.close)()
        event.accept()

    def _copy_files_from_tree(self, item):
        """Copy file(s) đã chọn sang thư mục khác."""
        import shutil
        selected = self._checked_or_selected_items()
        targets  = [(i, i.text(4)) for i in (selected if selected else [item])]
        targets  = [(i, p) for i, p in targets if p and os.path.isfile(p)]
        if not targets:
            QMessageBox.warning(self, "File Not Found", "No valid files selected.")
            return
        dest_dir = QFileDialog.getExistingDirectory(self, "Select Destination Folder", "")
        if not dest_dir:
            return
        failed = []
        count  = 0
        for _, path in targets:
            dest = os.path.join(dest_dir, os.path.basename(path))
            if os.path.abspath(path) == os.path.abspath(dest):
                continue
            try:
                shutil.copy2(path, dest)
                count += 1
            except Exception as e:
                failed.append(f"{os.path.basename(path)}: {e}")
        if failed:
            QMessageBox.warning(self, "Error", "Could not copy:\n" + "\n".join(failed))
        if count:
            self._say(f"Copied {count} file(s) to {dest_dir}")

    def _move_files_from_tree(self, item):
        """Di chuyển file(s) đã chọn sang thư mục khác."""
        import shutil
        selected = self._checked_or_selected_items()
        targets = [(i, i.text(4)) for i in (selected if selected else [item])]
        targets = [(i, p) for i, p in targets if p and os.path.isfile(p)]
        if not targets:
            QMessageBox.warning(self, "File Not Found", "No valid files selected.")
            return
        dest_dir = QFileDialog.getExistingDirectory(self, "Select Destination Folder", "")
        if not dest_dir:
            return
        failed = []
        moved_items = []
        for it, path in targets:
            dest = os.path.join(dest_dir, os.path.basename(path))
            if os.path.abspath(path) == os.path.abspath(dest):
                continue
            try:
                shutil.move(path, dest)
                moved_items.append(it)
            except Exception as e:
                failed.append(f"{os.path.basename(path)}: {e}")
        self._drop_rows(moved_items)
        if failed:
            QMessageBox.warning(self, "Error", "Could not move:\n" + "\n".join(failed))
        if moved_items:
            self._say(f"Moved {len(moved_items)} file(s) to {dest_dir}")

    def _delete_file_from_tree(self, item, file_path: str):
        """Xác nhận rồi xóa file(s) khỏi disk và khỏi tree."""
        selected = self._checked_or_selected_items()
        # Nếu không có multi-select, dùng item được click
        targets = [(i, i.text(4)) for i in (selected if selected else [item])]
        targets = [(i, p) for i, p in targets if p and os.path.isfile(p)]
        if not targets:
            QMessageBox.warning(self, "File Not Found", "No valid files selected.")
            return
        if len(targets) == 1:
            msg = f'Delete this file from disk?\n\n"{os.path.basename(targets[0][1])}"'
        else:
            names = "\n".join(f'  • {os.path.basename(p)}' for _, p in targets[:10])
            more = f"\n  … and {len(targets)-10} more" if len(targets) > 10 else ""
            msg = f"Delete {len(targets)} files from disk?\n\n{names}{more}"
        reply = QMessageBox.question(self, "Delete Files", msg, QMessageBox.Yes | QMessageBox.No)
        if reply != QMessageBox.Yes:
            return
        failed = []
        deleted_items = []
        for it, path in targets:
            try:
                os.remove(path)
                deleted_items.append(it)
            except Exception as e:
                failed.append(f"{os.path.basename(path)}: {e}")
        self._drop_rows(deleted_items)
        if failed:
            QMessageBox.warning(self, "Error", "Could not delete:\n" + "\n".join(failed))
        self._say(f"Deleted {len(deleted_items)} file(s)")

    def _add_selected_to_notebooklm(self):
        files = [item.text(4) for item in self._checked_or_selected_items()]
        self.notebooklm_widget.add_files([path for path in files if os.path.isfile(path)])

    def _add_contained_to_notebooklm(self, container: str, file_path: str, all_files: bool):
        files = [path for path, _ in self.containers.get(container, [])] if all_files else [file_path]
        self.notebooklm_widget.add_files([path for path in files if os.path.isfile(path)])

    def _reveal_pdf_preview(self, *_what):
        """Bring the preview in front: it stands in File Search."""
        self._search_tabs.setCurrentIndex(0)
        # Through the button, so the Preview toggle on this page matches what the
        # page is actually showing; opening the panel behind its back would leave
        # the button unlit and its next press would try to open an open panel.
        self.btn_preview.setChecked(True)

    def _map_file(self, file_path: str):
        self.pdf_preview.load(file_path)
        self.pdf_preview.map_file()

    def _ask_about_node(self, node: str, file_path: str, notebook_id: str):
        self._search_tabs.setCurrentWidget(self.notebooklm_widget)
        self.notebooklm_widget.ask_about_node(node, file_path, notebook_id)

    def _open_folder_path(self, folder: str):
        if os.path.exists(folder):
            webbrowser.open(f"file:///{folder}")
        else:
            QMessageBox.warning(self, "Error", "Folder not found.")

    def _on_tree_item_clicked(self, item):
        if not self.pdf_preview.isVisible():
            return
        path = item.text(4)
        if not path:                    # a heading: the preview stays
            return
        if path.lower().endswith(".pdf"):
            self.pdf_preview.load(path)
        else:
            self.pdf_preview.clear()

    def open_file(self, item):
        path = item.text(4)
        if not path:                    # a heading
            return
        if long_paths.exists(path):
            record_open(path, paths.STATS_FILE)
            self._start_file(path)
        else:
            QMessageBox.warning(self, "File Not Found", "The selected file does not exist.")

    def _start_file(self, path: str):
        try:
            long_paths.start(path)
        except OSError as e:
            QMessageBox.warning(self, "Open the file", f"Windows could not open it:\n{path}\n\n{e}")

    # ══════════════════════════════════════════════════════════════
    #  CONTAINER MANAGEMENT
    # ══════════════════════════════════════════════════════════════

    def add_to_container(self):
        selected = self.tree_widget.currentItem()
        if not selected:
            QMessageBox.warning(self, "Select Error", "Please select a file to add.")
            return
        if not self.org_chart.selected_container:
            QMessageBox.warning(self, "Select Error", "Please select a container on the org chart.")
            return
        path = selected.text(4)
        if not path:                    # a heading
            QMessageBox.warning(self, "Select Error", "Please select a file to add.")
            return
        if not self.org_chart.add_file_to_selected(path):
            QMessageBox.warning(self, "File Exists", "This file already exists in the selected container.")

    def _on_containers_changed(self, containers: dict, parents: dict):
        self.containers        = containers
        self.container_parents = parents
        self.save_data_to_file()
        self._mark_saved_items()

    def _toggle_container_fullscreen(self):
        sizes = self._outer_splitter.sizes()
        if sizes[0] > 10:
            self._saved_center_width = sizes[0]
            self._outer_splitter.setSizes([0, sizes[0] + sizes[1]])
            self.org_chart.show_whole(True)
        else:
            saved = getattr(self, "_saved_center_width", 600)
            total = sum(sizes)
            self._outer_splitter.setSizes([saved, total - saved])
            self.org_chart.show_whole(False)

    def _on_container_file_clicked(self, fp: str):
        if self.pdf_preview.isVisible():
            if fp.lower().endswith(".pdf"):
                self.pdf_preview.load(fp)
            else:
                self.pdf_preview.clear()

    # ══════════════════════════════════════════════════════════════
    #  DATA PERSISTENCE
    # ══════════════════════════════════════════════════════════════

    def save_data_to_file(self):
        container_manager.save_containers(self.containers, paths.DATA_FILE)
        container_manager.save_parents(self.container_parents, paths.PARENTS_FILE)

    def load_data_from_file(self):
        self.containers        = container_manager.load_containers(paths.DATA_FILE)
        self.container_parents = container_manager.load_parents(paths.PARENTS_FILE)
        self.org_chart.refresh(self.containers, self.container_parents)

    # ══════════════════════════════════════════════════════════════
    #  SYNONYMS
    # ══════════════════════════════════════════════════════════════

    def edit_synonyms(self):
        syns = synonym_manager.load_synonyms(paths.SYNONYMS_FILE)
        text = "\n".join(f"{k} == {', '.join(v)}" for k, v in syns.items())
        dlg = kit.Window("Edit Synonyms", self)
        dlg.resize(600, 420)
        te = QTextEdit()
        te.setPlainText(text)
        dlg.col.addWidget(kit.label("One word a line, then == and its synonyms with a comma between them. "
                                    "A keyword that begins with @ finds them too.", "2", wrap=True))
        dlg.col.addWidget(te, 1)
        dlg.col.addLayout(kit.line(None, kit.button("Cancel", slot=dlg.reject),
                                   kit.button("Save", slot=lambda: self._save_synonyms(dlg, te), kind="primary")))
        dlg.exec()

    def _save_synonyms(self, dialog: QDialog, te: QTextEdit):
        try:
            syns = {}
            for line in te.toPlainText().strip().splitlines():
                if "==" in line:
                    k, v = map(str.strip, line.split("==", 1))
                    syns[k] = [x.strip() for x in v.split(",")]
            synonym_manager.save_synonyms(syns, paths.SYNONYMS_FILE)
            QMessageBox.information(self, "Success", "Synonyms updated successfully!")
            dialog.accept()
        except Exception as e:
            QMessageBox.critical(self, "Error", f"Failed to save synonyms: {e}")

    # ══════════════════════════════════════════════════════════════
    #  CLIPBOARD / TREE ACTIONS
    # ══════════════════════════════════════════════════════════════

    def get_name_from_tree_view(self):
        items = self._checked_or_selected_items()
        if items:
            QApplication.clipboard().setText("\n".join(i.text(0) for i in items))
            self._say(f"{len(items)} file name(s) copied")
        else:
            QMessageBox.warning(self, "No Selection", "Please select at least one file.")

    def get_link_from_tree_view(self):
        items = self._checked_or_selected_items()
        if items:
            QApplication.clipboard().setText("\n".join(i.text(4) for i in items))
            self._say(f"{len(items)} file path(s) copied")
        else:
            QMessageBox.warning(self, "No Selection", "Please select at least one file.")

    # ══════════════════════════════════════════════════════════════
    #  EXCEL INTEGRATION
    # ══════════════════════════════════════════════════════════════

    def open_or_create_notes(self):
        try:
            excel_bridge.open_or_create_notes(paths.NOTES_FILE)
        except Exception as e:
            QMessageBox.critical(self, "Error", f"Failed to open Notes: {e}")

    def get_hyperlink_from_tree_view(self):
        items = self._checked_or_selected_items()
        if not items:
            QMessageBox.warning(self, "No Selection", "Please select at least one file.")
            return
        if not os.path.exists(paths.NOTES_FILE):
            QMessageBox.warning(self, "Not Found", "Notes.xlsm not found. Create it first.")
            return
        address, ok = QInputDialog.getText(self, "Hyperlinks in Notes", "The Excel cell where the names go (e.g. A1):")
        if not ok or not address.strip():
            return
        try:
            excel_bridge.add_hyperlinks(paths.NOTES_FILE, [i.text(4) for i in items], address.strip())
            QMessageBox.information(self, "Success", "Hyperlinks added to Notes.")
        except Exception as e:
            QMessageBox.critical(self, "Error", f"Failed to add hyperlink: {e}")

    # ══════════════════════════════════════════════════════════════
    #  EXE ADD-ONS
    # ══════════════════════════════════════════════════════════════

    def add_exe_to_frame_2(self):
        files, _ = QFileDialog.getOpenFileNames(
            self, "Select Executable", "", "Executable Files (*.exe)"
        )
        for path in files:
            if path not in self.exe_addons:
                self.exe_addons.append(path)
                self.save_exe_addons()
            self.create_exe_button(path)

    def create_exe_button(self, exe_path: str):
        btn = kit.button(os.path.basename(exe_path), "play", tip=f"Open {exe_path}")
        btn.setContextMenuPolicy(Qt.CustomContextMenu)
        btn.customContextMenuRequested.connect(partial(self._exe_context_menu, btn, exe_path))
        btn.clicked.connect(partial(self.open_exe_file, exe_path))
        self.exe_list_layout.addWidget(btn)

    def _exe_context_menu(self, button, exe_path, _pos):
        menu = QMenu(self)
        menu.addAction("Release").triggered.connect(partial(self._release_exe, button, exe_path))
        menu.exec(QCursor.pos())

    def _release_exe(self, button, exe_path):
        button.setParent(None)
        button.deleteLater()
        if exe_path in self.exe_addons:
            self.exe_addons.remove(exe_path)
            self.save_exe_addons()

    def save_exe_addons(self):
        with open(paths.EXE_ADDON_FILE, "w", encoding="utf-8") as f:
            json.dump(self.exe_addons, f)

    def load_exe_addons(self):
        if os.path.exists(paths.EXE_ADDON_FILE):
            try:
                with open(paths.EXE_ADDON_FILE, "r", encoding="utf-8") as f:
                    self.exe_addons = json.load(f)
                for p in self.exe_addons:
                    self.create_exe_button(p)
            except Exception:
                pass

    def open_exe_file(self, path: str):
        if os.path.exists(path):
            try:
                os.startfile(path)
            except Exception as e:
                QMessageBox.critical(self, "Error", f"Failed to open {path}: {e}")
        else:
            QMessageBox.warning(self, "Not Found", f"{path} does not exist.")

    # ══════════════════════════════════════════════════════════════
    #  OTHER DIALOGS
    # ══════════════════════════════════════════════════════════════

    def list_files_in_folder(self):
        show_list_files_window(self)

    def sync_folders(self):
        show_sync_folder_window(self)

    def check_google_sheet(self):
        show_google_sheet_window(self)

    def open_create_db(self):
        """Create DB (ui/create_db_window.py), a window of its own.

        Kept on self and brought up again rather than made anew: a build runs for hours, and
        an unreferenced window would be thrown away, and the build's thread with it. So the
        folder and the database chosen stay as well, and the progress of a build that goes on
        while the window is closed.
        """
        if getattr(self, "_create_db_win", None) is None:
            try:
                from ui.create_db_window import CreateDbWindow
            except Exception as e:
                QMessageBox.critical(self, "Create DB", f"Could not load the indexer:\n{e}")
                return
            self._create_db_win = CreateDbWindow()

        self._create_db_win.show()
        self._create_db_win.raise_()
        self._create_db_win.activateWindow()
