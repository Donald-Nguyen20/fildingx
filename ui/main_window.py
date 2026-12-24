"""
ui/main_window.py — FileSearchApp (main window).

Bugs đã fix so với Finding7.1.py gốc:
  1. load_data_from_file() chỉ gọi 1 lần (gốc gọi 2 lần + reset containers ở giữa)
  2. DATA_FILE / IMAGE_DIR / os.makedirs định nghĩa 2 lần → dùng paths.py
  3. Import trùng lặp đã xoá (hud_widgets x2, os/sys x2, QIcon/QPixmap x2, QTextEdit x2)
  4. add_exe_to_frame_2 định nghĩa 2 lần → giữ phiên bản đúng (create_exe_button)
  5. Dòng lạc `self.main_widget.setStyleSheet(...)` ở cuối IndexSearchWindow.open_file đã xoá
  6. search_duplicates chạy trên QThread → UI không bị đóng băng
  7. display_results dùng statusBar thay vì QMessageBox blocking
"""
import os
import json
import collections
import webbrowser
from datetime import datetime
from functools import partial

from PySide6.QtWidgets import (
    QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QFrame,
    QLabel, QLineEdit, QPushButton, QFileDialog,
    QTreeWidget, QTreeWidgetItem, QListWidget, QListWidgetItem, QMessageBox, QCheckBox,
    QTextEdit, QDialog, QMenu, QApplication,
    QStackedWidget, QSplitter, QTabWidget, QToolButton, QSizePolicy,
)
from PySide6.QtCore import Qt, QSize
from PySide6.QtGui import QCursor, QColor, QAction, QKeySequence, QBrush

import paths
from ui import themes as _themes
from ui import icons as _icons
from ui import count_pill
import core.search_engine    as search_engine
from core import doc_category
import core.container_manager as container_manager
from core.container_manager import get_file_containers
from core.file_stats import record_open
import core.synonym_manager   as synonym_manager
import core.excel_bridge      as excel_bridge
from core.workers import DuplicateSearchWorker

from ui.hud_widgets import qss_hud_metal_header_feel, qss_white_results
from ui.tree_sorter import TreeSortHelper
from ui.help_dialog import HelpDialog
from ui.index_search_window import IndexSearchWindow, IndexSearchWidget
from ui.notebooklm_window import NotebookLMWidget
from ui.list_files_window import show_list_files_window
from ui.sync_folder_window import show_sync_folder_window
from ui.google_sheet_window import show_google_sheet_window
from ui.pdf_preview import PdfPreviewWidget
from ui.container_tree import ContainerOrgChartWidget, _fs_icon
from ui.claude_assistant import ClaudeAssistantWidget


def _load_ui_state() -> dict:
    try:
        with open(paths.UI_STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _save_ui_state(state: dict):
    try:
        tmp = paths.UI_STATE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
        os.replace(tmp, paths.UI_STATE_FILE)
    except Exception:
        pass


# File Search's "Group by function", kept in ui_state.json and on unless
# turned off, as DB Search keeps its own. Groups open as DB Search's do: all
# of them for a short list, else those of a few files.
_FS_GROUP_KEY = "file_search_group_by_function"
_GROUP_OPEN_MAX = 15
_GROUP_ALL_OPEN = 60


class _FunctionGroup(QTreeWidgetItem):
    """The header of one of File Search's groups by function. The groups keep
    the order of doc_category.CATEGORIES whichever column is clicked: Qt
    reverses what __lt__ says for a descending sort, so the answer is reversed
    here first. Only the files inside are sorted. It has no path and no box to
    tick: it is not a file."""

    def __init__(self, category, count: int):
        super().__init__([""])
        self.category, self.rank = category, doc_category.RANK[category.key]
        self.set_count(count)
        self.setToolTip(0, category.tip)
        font = self.font(0)
        font.setBold(True)
        self.setFont(0, font)

    def set_count(self, count: int):
        self.setText(0, f"{self.category.icon}  {self.category.label}  ({count})")

    def __lt__(self, other):
        theirs = other.rank if isinstance(other, _FunctionGroup) else -1
        tree = self.treeWidget()
        descending = tree is not None and \
            tree.header().sortIndicatorOrder() == Qt.SortOrder.DescendingOrder
        return (self.rank < theirs) != descending


class MultiFolderDialog(QDialog):
    """Dialog chọn nhiều folder để search cùng lúc."""

    def __init__(self, current_folders: list[str], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Select Folders")
        self.setMinimumWidth(560)
        self.setModal(True)

        from PySide6.QtWidgets import QScrollArea, QDialogButtonBox

        outer = QVBoxLayout(self)
        outer.setSpacing(8)

        # Scroll area chứa các hàng folder
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setMinimumHeight(120)
        scroll.setMaximumHeight(400)
        inner_widget = QWidget()
        self._rows_lay = QVBoxLayout(inner_widget)
        self._rows_lay.setSpacing(6)
        self._rows_lay.setContentsMargins(0, 0, 0, 0)
        scroll.setWidget(inner_widget)
        outer.addWidget(scroll)

        self._rows: list[QLineEdit] = []

        # Tạo các hàng từ current_folders, hoặc 3 hàng trống nếu chưa có
        init = current_folders if current_folders else ["", "", ""]
        for i, val in enumerate(init):
            self._add_row(val, i + 1)

        # Nút Add source
        btn_add = QPushButton("Add source")
        btn_add.setIcon(_icons.icon("plus", _icons.INK_NATIVE, 14))
        btn_add.setFixedHeight(32)
        btn_add.clicked.connect(self._add_empty_row)
        outer.addWidget(btn_add)

        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        outer.addWidget(btns)

    def _add_row(self, value: str = "", index: int | None = None):
        n = index if index is not None else len(self._rows) + 1
        row_widget = QWidget()
        row = QHBoxLayout(row_widget)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        entry = QLineEdit()
        entry.setPlaceholderText(f"Folder {n} (leave empty to skip)")
        entry.setFixedHeight(34)
        entry.setText(value)
        # This dialog hangs off the main window, while the theme is set on
        # main_widget, so it stays a light native dialog and needs a dark ink.
        btn_browse = QPushButton()
        btn_browse.setIcon(_icons.icon("folder-open", _icons.INK_NATIVE, 18))
        btn_browse.setFixedSize(34, 34)
        btn_browse.setToolTip("Browse")
        btn_browse.clicked.connect(lambda _=False, e=entry: self._browse(e))
        btn_remove = QPushButton()
        btn_remove.setIcon(_icons.icon("x", _icons.INK_NATIVE, 14))
        btn_remove.setFixedSize(28, 34)
        btn_remove.setToolTip("Remove")
        btn_remove.clicked.connect(lambda _=False, w=row_widget, e=entry: self._remove_row(w, e))
        row.addWidget(entry, 1)
        row.addWidget(btn_browse)
        row.addWidget(btn_remove)
        self._rows_lay.addWidget(row_widget)
        self._rows.append(entry)

    def _add_empty_row(self):
        self._add_row("", len(self._rows) + 1)

    def _remove_row(self, row_widget: QWidget, entry: QLineEdit):
        if len(self._rows) <= 1:
            return  # giữ ít nhất 1 hàng
        self._rows.remove(entry)
        row_widget.setParent(None)
        row_widget.deleteLater()

    def _browse(self, entry: QLineEdit):
        state = _load_ui_state()
        start_dir = entry.text().strip() or state.get("last_browse_dir", "")
        folder = QFileDialog.getExistingDirectory(self, "Select Folder", start_dir)
        if folder:
            entry.setText(folder)
            state["last_browse_dir"] = folder
            _save_ui_state(state)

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
        self._dup_worker           = None
        self._last_results:   list = []
        self._files_shown = False       # the tree holds the files of a search (not folders or duplicates)
        self._sidebar_btns:   list = []
        self._sidebar_icons:  list = []
        self._sidebar_captions: list = []
        # (widget, icon name, size) for every icon painted in the theme ink, so
        # _apply_theme can redraw the whole set when the palette changes.
        self._themed_icons:   list = []
        self._right_stack          = None

        self.main_widget = QWidget()
        self.setCentralWidget(self.main_widget)
        self.main_widget.setStyleSheet(qss_hud_metal_header_feel() + qss_white_results())

        self.root_layout = QVBoxLayout(self.main_widget)
        self.root_layout.setContentsMargins(8, 8, 8, 8)
        self.root_layout.setSpacing(6)

        self._setup_body()
        self._bind_help_f1()

        self.load_data_from_file()
        self.load_exe_addons()
        self._restore_last_folder()

        os.makedirs(paths.IMAGE_DIR, exist_ok=True)

    def _restore_last_folder(self):
        state = _load_ui_state()
        if self._multi_folder_mode:
            folders = state.get("last_multi_folders", [])
            folders = [f for f in folders if os.path.isdir(f)]
            if folders:
                self._multi_folders = folders
                self.folder_entry.setText(" | ".join(folders))
        else:
            folder = state.get("last_single_folder", "")
            if folder and os.path.isdir(folder):
                self.folder_entry.setText(folder)

    # ══════════════════════════════════════════════════════════════
    #  SETUP HELPERS
    # ══════════════════════════════════════════════════════════════

    def _setup_toolbar(self):
        """Compact toolbar: folder + keyword + search + grouping + preview."""
        toolbar = QFrame()
        toolbar.setObjectName("toolbarFrame")
        toolbar.setFixedHeight(62)
        self._toolbar_frame = toolbar
        toolbar.setStyleSheet(_themes.chrome()["toolbar"])
        h = QHBoxLayout(toolbar)
        h.setContentsMargins(14, 0, 14, 0)
        h.setSpacing(8)

        self._multi_folder_mode = False
        self._multi_folders: list[str] = []

        self.btn_folder_toggle = QPushButton("Folder:")
        self.btn_folder_toggle.setFixedWidth(82)
        self.btn_folder_toggle.setMinimumHeight(40)
        self.btn_folder_toggle.setToolTip("Click to switch to multi-folder mode")
        self.btn_folder_toggle.clicked.connect(self._toggle_folder_mode)
        h.addWidget(self.btn_folder_toggle)

        self.folder_entry = QLineEdit()
        self.folder_entry.setPlaceholderText("Select folder…")
        h.addWidget(self.folder_entry, 2)

        self.browse_btn = QPushButton("Browse")
        self.browse_btn.setMinimumWidth(90)
        self.browse_btn.setMinimumHeight(40)
        self.browse_btn.clicked.connect(self.browse_folder)
        h.addWidget(self.browse_btn)

        sep = QFrame(); sep.setFrameShape(QFrame.VLine)
        sep.setFixedHeight(28)
        self._toolbar_sep = sep
        sep.setStyleSheet(_themes.chrome()["separator"])
        h.addWidget(sep)

        lbl_k = QLabel("Keyword:")
        lbl_k.setFixedWidth(60)
        h.addWidget(lbl_k)
        self.filename_entry = QLineEdit()
        self.filename_entry.setPlaceholderText("Search by name… ($stats, @fuzzy, A,B=or, A*B=and, A%B=not, folder:name)")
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
        h.addWidget(self.filename_entry, 3)
        self.search_btn = QPushButton("Search")
        self._themed_icon(self.search_btn, "search")
        self.search_btn.setMinimumWidth(120)
        self.search_btn.setMinimumHeight(40)
        self.search_btn.clicked.connect(self.search_files)
        h.addWidget(self.search_btn)

        self.result_count = count_pill.make(
            "How many items the last search returned")
        h.addWidget(self.result_count)

        # The groups of DB Search (core/doc_category.py), told from the name
        # and the folder alone: no file is opened.
        self.chk_group_fn = QCheckBox("Group by function")
        self.chk_group_fn.setToolTip(
            "Group the files found by what each document is for: P&ID, piping, logic,\n"
            "instruments & control, manuals, equipment, electrical, tests, layout --\n"
            "the groups of DB Search, told from the file name and folder alone.\n"
            "Off: one list.")
        self.chk_group_fn.setChecked(bool(_load_ui_state().get(_FS_GROUP_KEY, True)))
        self.chk_group_fn.toggled.connect(self._on_group_fn_toggled)
        h.addWidget(self.chk_group_fn)

        # In the toolbar rather than the sidebar, because the panel it opens is
        # part of this page: it sits in the File Search splitter and exists on no
        # other tab. From the sidebar the button was reachable from all four tabs
        # and did nothing on three of them.
        self.btn_preview = QPushButton("Preview")
        self._themed_icon(self.btn_preview, "file-text")
        self.btn_preview.setMinimumWidth(110)
        self.btn_preview.setMinimumHeight(40)
        self.btn_preview.setCheckable(True)
        self.btn_preview.setToolTip(
            "Show or hide the PDF preview beside the results")
        # Only the checked state is styled here; the rest of the button is left to
        # the app theme, which has no :checked rule of its own and would otherwise
        # give a pressed toggle the same face as an idle one.
        self.btn_preview.setStyleSheet("""
            QPushButton:checked {
                background: qlineargradient(x1:0,y1:0,x2:1,y2:0,
                    stop:0 rgba(70,190,140,255), stop:1 rgba(40,155,110,255));
                border: 1.5px solid rgba(35,140,95,200);
                color: white;
            }
        """)
        self.btn_preview.toggled.connect(self._set_preview_visible)
        h.addWidget(self.btn_preview)

        h.addStretch(1)

        return toolbar

    def _make_sidebar_button(self, icon_name: str, label: str, tooltip: str):
        """One 72x72 sidebar button: a large icon over a small caption.

        Returns the button and its icon label, because a button that can have a
        panel open needs its icon re-tinted later by _paint_sidebar_icons().
        """
        from PySide6.QtGui import QFont as _QFont

        btn = QPushButton()
        btn.setFixedSize(72, 72)
        btn.setToolTip(tooltip)
        btn.setCursor(QCursor(Qt.PointingHandCursor))
        btn.setStyleSheet("""
            QPushButton {
                background: transparent;
                border: none;
                border-radius: 8px;
            }
            QPushButton:hover {
                background: rgba(255,255,255,30);
                border: 1px solid rgba(255,255,255,70);
            }
            QPushButton:checked {
                background: rgba(40,180,110,50);
                border-left: 3px solid rgba(60,210,140,220);
            }
        """)

        # Layout bên trong button: icon lớn + label nhỏ
        v = QVBoxLayout(btn)
        v.setContentsMargins(0, 6, 0, 4)
        v.setSpacing(1)

        lbl_icon = QLabel()
        lbl_icon.setPixmap(_icons.pixmap(icon_name, _icons.INK_SIDEBAR, 26))
        lbl_icon.setAlignment(Qt.AlignCenter)
        lbl_icon.setAttribute(Qt.WA_TransparentForMouseEvents)

        lbl_text = QLabel(label)
        lbl_text.setAlignment(Qt.AlignCenter)
        lbl_text.setFont(_QFont("Segoe UI", 7))
        lbl_text.setStyleSheet(_themes.chrome()["sidebar_caption"])
        self._sidebar_captions.append(lbl_text)
        lbl_text.setAttribute(Qt.WA_TransparentForMouseEvents)

        v.addWidget(lbl_icon)
        v.addWidget(lbl_text)
        return btn, lbl_icon

    def _setup_body(self):
        """Sidebar (left) + TabWidget (center) + QStackedWidget (right)."""
        toolbar = self._setup_toolbar()

        body = QHBoxLayout()
        body.setSpacing(6)

        # ── Sidebar ──────────────────────────────────────────────
        sidebar = QFrame()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(80)
        self._sidebar_frame = sidebar
        sidebar.setStyleSheet(_themes.chrome()["sidebar"])
        sb_lay = QVBoxLayout(sidebar)
        sb_lay.setContentsMargins(4, 16, 4, 8)
        sb_lay.setSpacing(4)
        sb_lay.setAlignment(Qt.AlignTop)

        for icon_name, tip, idx in [("folders","Containers",0),("wrench","Tools",1),
                                    ("puzzle","Add-ons",2)]:
            btn, lbl_icon = self._make_sidebar_button(icon_name, tip, tip)
            btn.setCheckable(True)
            btn.clicked.connect(lambda _, i=idx, b=btn: self._switch_panel(i, b))
            self._sidebar_icons.append((lbl_icon, icon_name))
            self._sidebar_btns.append(btn)
            sb_lay.addWidget(btn)

        # The LLM models and keys are shared by every tab — translate in the
        # PDF preview, NotebookLM, Google Sheet's Auto Compare — so the button
        # belongs beside the panels rather than inside one tab's header. It opens a
        # dialog instead of a panel, so it is deliberately kept out of
        # _sidebar_btns and _sidebar_icons: it never checks and never lights up.
        btn_llm, _ = self._make_sidebar_button(
            "settings", "Config LLM", "Config LLM models & API keys")
        btn_llm.clicked.connect(self._open_llm_settings)
        sb_lay.addWidget(btn_llm)

        sb_lay.addStretch()
        body.addWidget(sidebar)

        # ── Tree ─────────────────────────────────────────────────
        self.tree_widget = QTreeWidget()
        self.sort_helper = TreeSortHelper(self.tree_widget)
        self.tree_widget.setStyleSheet(_themes.chrome()["tree"])
        self.tree_widget.setFocusPolicy(Qt.StrongFocus)
        self.tree_widget.itemPressed.connect(lambda *_: self.tree_widget.setFocus())
        self.tree_widget.itemClicked.connect(lambda *_: self.tree_widget.setFocus())
        self.tree_widget.setColumnCount(6)
        self.tree_widget.setHeaderLabels(["FILE NAME","DATE MODIFIED","TYPE","SIZE (MB)","PATH","IN CONTAINERS"])
        self.tree_widget.setColumnWidth(0, 700)
        self.tree_widget.setColumnWidth(1, 129)
        self.tree_widget.setColumnWidth(2, 80)
        self.tree_widget.setColumnWidth(3, 90)
        self.tree_widget.setColumnWidth(4, 350)
        self.tree_widget.setColumnWidth(5, 200)
        self.tree_widget.itemDoubleClicked.connect(self.open_file)
        self.tree_widget.itemClicked.connect(self._on_tree_item_clicked)
        self.tree_widget.setSelectionMode(QTreeWidget.ExtendedSelection)
        self.tree_widget.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree_widget.customContextMenuRequested.connect(self.show_treeview_context_menu)
        self.tree_widget.viewport().installEventFilter(self)
        self.tree_widget.installEventFilter(self)

        # ── PDF Preview ───────────────────────────────────────────
        self.pdf_preview = PdfPreviewWidget()
        self.pdf_preview.hide()

        # ── Tab: File Search | DB Search ─────────────────────────
        self._search_tabs = QTabWidget()
        self._search_tabs.setStyleSheet(_themes.chrome()["tabs"])
        # ── File Search page (toolbar + tree + pdf preview) ──────
        file_search_page = QWidget()
        fs_lay = QVBoxLayout(file_search_page)
        fs_lay.setContentsMargins(0, 0, 0, 0)
        fs_lay.setSpacing(4)
        fs_lay.addWidget(toolbar)

        self._splitter = QSplitter(Qt.Horizontal)
        self._splitter.addWidget(self.tree_widget)
        self._splitter.addWidget(self.pdf_preview)
        self._splitter.setSizes([10000, 0])
        self._splitter.setHandleWidth(4)
        self._splitter.setStyleSheet(_themes.chrome()["splitter"])
        fs_lay.addWidget(self._splitter, 1)

        self._tab_icons = ["search", "database", "notebook-pen", "brain"]
        self._search_tabs.setIconSize(QSize(16, 16))
        self._search_tabs.addTab(file_search_page,       "File Search")
        self.db_search_widget = IndexSearchWidget()
        self._search_tabs.addTab(self.db_search_widget,  "DB Search")
        self.notebooklm_widget = NotebookLMWidget()
        self._search_tabs.addTab(self.notebooklm_widget, "NotebookLM")
        self.claude_assistant_widget = ClaudeAssistantWidget()
        self._search_tabs.addTab(self.claude_assistant_widget, "Data Brain")
        self._search_tabs.currentChanged.connect(lambda _i: self._paint_tab_icons())
        self._paint_tab_icons()
        self.notebooklm_widget.open_preview.connect(self._open_preview_from_nlm)
        self.notebooklm_widget.goto_page_signal.connect(self.pdf_preview.goto_page)
        self.notebooklm_widget.request_mindmap.connect(self._mindmap_from_nlm_source)
        self.notebooklm_widget.request_mindmap_online.connect(self._mindmap_online_in_preview)

        # ── Right stack ──────────────────────────────────────────
        self._right_stack = QStackedWidget()
        self._right_stack.setVisible(False)
        self._right_stack.setMinimumWidth(300)
        self._right_stack.addWidget(self._build_containers_page())  # 0
        self._right_stack.addWidget(self._build_tools_page())       # 1
        self._right_stack.addWidget(self._build_exe_page())         # 2

        # Outer splitter: tabs (center) | right stack
        self._outer_splitter = QSplitter(Qt.Horizontal)
        self._outer_splitter.addWidget(self._search_tabs)
        self._outer_splitter.addWidget(self._right_stack)
        self._outer_splitter.setHandleWidth(5)
        self._outer_splitter.setStyleSheet(_themes.chrome()["splitter"])
        self._outer_splitter.setSizes([10000, 0])
        body.addWidget(self._outer_splitter, 1)

        self.root_layout.addLayout(body)

    def _set_preview_visible(self, on: bool) -> None:
        """Open or close the PDF preview beside the results tree.

        Driven by the button's own checked state. The old sidebar version read
        pdf_preview.isVisible() instead, and that answers False whenever another
        tab is in front no matter what the preview was last told to do -- so from
        any tab but this one the toggle took the "turn it on" branch forever, left
        the button stuck lit, and showed nothing.
        """
        if on:
            total = self._splitter.width()
            self._splitter.setSizes([total // 2, total // 2])
            self.pdf_preview.show()
        else:
            self.pdf_preview.hide()
            self._splitter.setSizes([10000, 0])

    def _switch_panel(self, index: int, clicked_btn: QPushButton):
        already_visible = self._right_stack.isVisible()
        already_same    = self._right_stack.currentIndex() == index
        if already_visible and already_same:
            # Lưu kích thước hiện tại rồi collapse
            sizes = self._outer_splitter.sizes()
            self._right_stack_saved_width = sizes[1]
            self._outer_splitter.setSizes([sizes[0] + sizes[1], 0])
            self._right_stack.setVisible(False)
            clicked_btn.setChecked(False)
        else:
            self._right_stack.setCurrentIndex(index)
            if not already_visible:
                self._right_stack.setVisible(True)
                saved = getattr(self, "_right_stack_saved_width", 420)
                total = self._outer_splitter.width()
                self._outer_splitter.setSizes([max(total - saved, 200), saved])
            for btn in self._sidebar_btns:
                btn.setChecked(False)
            clicked_btn.setChecked(True)
        self._paint_sidebar_icons()

    def _paint_sidebar_icons(self):
        """Light the icon of whichever sidebar button has its panel open."""
        for (lbl, name), btn in zip(self._sidebar_icons, self._sidebar_btns):
            colour = _icons.INK_SIDEBAR_ON if btn.isChecked() else _icons.INK_SIDEBAR
            lbl.setPixmap(_icons.pixmap(name, colour, 26))

    def _open_llm_settings(self):
        """LLM models and API keys — one setting for the whole app."""
        from ui.pdf_preview import LLMSettingsDialog
        LLMSettingsDialog(self).exec()

    def _paint_tab_icons(self):
        """The selected tab's label changes colour, so its icon follows it.

        The two inks come from the theme's chrome rather than from ui.icons:
        the pale blue pair there reads on a dark tab bar and disappears on a
        white one.
        """
        if not getattr(self, "_tab_icons", None):
            return
        idle, active = _themes.chrome()["tab_ink"]
        current = self._search_tabs.currentIndex()
        for i, name in enumerate(self._tab_icons):
            colour = active if i == current else idle
            self._search_tabs.setTabIcon(i, _icons.icon(name, colour, 16))

    def _themed_icon(self, widget, name: str, size: int = 18):
        """Give `widget` an icon that follows the theme ink from now on."""
        self._themed_icons.append((widget, name, size))
        widget.setIcon(_icons.icon(name, _themes.ink(), size))

    def _tool_button(self, name: str, text: str) -> QToolButton:
        """Tools-panel button: icon stacked over its label, where the emoji sat."""
        btn = QToolButton()
        btn.setText(text)
        btn.setToolButtonStyle(Qt.ToolButtonTextUnderIcon)
        btn.setIconSize(QSize(24, 24))
        btn.setCursor(QCursor(Qt.PointingHandCursor))
        btn.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self._themed_icon(btn, name, 24)
        return btn

    def _build_containers_page(self) -> QFrame:
        page = QFrame()
        page.setObjectName("rightFrame")
        lay = QVBoxLayout(page)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(4)

        self.org_chart = ContainerOrgChartWidget(page)
        self.org_chart.btn_add_file.clicked.connect(self.add_to_container)
        self.org_chart.containers_changed.connect(self._on_containers_changed)
        self.org_chart.file_open_requested.connect(
            lambda fp: (record_open(fp, paths.STATS_FILE), webbrowser.open(fp))
        )
        self.org_chart.file_clicked.connect(self._on_container_file_clicked)
        self.org_chart.file_context_menu_requested.connect(self._on_container_file_nlm)
        self.org_chart.fullscreen_requested.connect(self._toggle_container_fullscreen)
        lay.addWidget(self.org_chart)
        return page

    def _build_tools_page(self) -> QFrame:
        page = QFrame()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(6)
        lay.setAlignment(Qt.AlignTop)

        dup_btn = self._tool_button("copy", "Duplicates")
        dup_btn.clicked.connect(self.search_duplicates)
        self.search_duplicates_button = dup_btn

        tools = [
            (self._tool_button("list",       "List Files"),      self.list_files_in_folder),
            (self._tool_button("refresh-cw", "Sync Folders"),    self.sync_folders),
            (dup_btn,                                            None),
            (self._tool_button("square-pen", "Open Notes"),      self.open_or_create_notes),
            (self._tool_button("link-2",     "Hyperlink Notes"), self.get_hyperlink_from_tree_view),
            (self._tool_button("sheet",      "Google Sheet"),    self.check_google_sheet),
            (self._tool_button("database",   "Create DB"),       self.open_create_db),
        ]

        grid = QGridLayout()
        grid.setSpacing(6)
        for i, (btn, fn) in enumerate(tools):
            if fn:
                btn.clicked.connect(fn)
            btn.setMinimumHeight(68)
            grid.addWidget(btn, i // 2, i % 2)

        lay.addLayout(grid)
        lay.addStretch()
        return page

    def _build_exe_page(self) -> QFrame:
        page = QFrame()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(6)

        add_exe_btn = QPushButton("ADD ON")
        add_exe_btn.setIcon(_icons.icon("plus", "#FFFFFF", 16))
        f = add_exe_btn.font(); f.setPointSize(12); add_exe_btn.setFont(f)
        add_exe_btn.setStyleSheet("""
            QPushButton { background:#4CAF50; color:white; border-radius:8px; padding:5px; }
            QPushButton:hover { background:#45a049; }
        """)
        add_exe_btn.clicked.connect(self.add_exe_to_frame_2)
        lay.addWidget(add_exe_btn)

        self.exe_list_layout = QVBoxLayout()
        lay.addLayout(self.exe_list_layout)
        lay.addStretch()
        return page

    def _bind_help_f1(self):
        act = QAction(self)
        act.setShortcut(QKeySequence("F1"))
        act.triggered.connect(lambda: HelpDialog(self).exec())
        self.addAction(act)

    def _apply_chrome(self):
        """Restyle the widgets that carry a stylesheet of their own.

        The QSS on main_widget cannot reach them -- a widget's own stylesheet
        wins over an inherited one -- so each is re-set by hand here. Every
        lookup is guarded: _apply_theme is reachable from the keyword box long
        after setup, but the first call arrives while the window is still
        being built and half of these do not exist yet.
        """
        c = _themes.chrome()
        for attr, key in (("_toolbar_frame",  "toolbar"),
                          ("_toolbar_sep",    "separator"),
                          ("_sidebar_frame",  "sidebar"),
                          ("tree_widget",     "tree"),
                          ("_search_tabs",    "tabs"),
                          ("_splitter",       "splitter"),
                          ("_outer_splitter", "splitter")):
            widget = getattr(self, attr, None)
            if widget is not None:
                widget.setStyleSheet(c[key])
        for lbl in getattr(self, "_sidebar_captions", ()):
            lbl.setStyleSheet(c["sidebar_caption"])
        # A tab that styles widgets of its own says so by having apply_chrome.
        # Asking rather than naming the classes keeps this from being one more
        # place to edit when a tab is added.
        tabs = getattr(self, "_search_tabs", None)
        for i in range(tabs.count() if tabs is not None else 0):
            hook = getattr(tabs.widget(i), "apply_chrome", None)
            if callable(hook):
                hook()
        self._paint_tab_icons()

    def _apply_theme(self, index: int):
        _themes.set_index(index)
        t = _themes.get_current()
        self.main_widget.setStyleSheet(t["qss"])
        self._apply_chrome()
        for widget, name, size in self._themed_icons:
            widget.setIcon(_icons.icon(name, t["ink"], size))
        self.main_widget.repaint()
        from ui.hud_widgets import HudPanel
        for panel in self.findChildren(HudPanel):
            panel.repaint()
        self.statusBar().showMessage(f"Theme: {t['name']}", 3000)

    # ══════════════════════════════════════════════════════════════
    #  TOGGLE PANELS
    # ══════════════════════════════════════════════════════════════

    def toggle_hidden_frame(self):
        self._switch_panel(1, self._sidebar_btns[1])

    def toggle_hidden_frame_2(self):
        self._switch_panel(2, self._sidebar_btns[2])

    # ══════════════════════════════════════════════════════════════
    #  FILE UTILS
    # ══════════════════════════════════════════════════════════════

    def format_mtime(self, path: str) -> str:
        try:
            return datetime.fromtimestamp(os.path.getmtime(path)).strftime("%Y-%m-%d %H:%M")
        except Exception:
            return ""

    def get_file_type(self, path: str) -> str:
        ext = os.path.splitext(path)[1].lower()
        return ext[1:].upper() if ext else "FILE"

    def get_file_size_mb(self, path: str) -> str:
        try:
            return f"{os.path.getsize(path) / (1024 * 1024):.2f}"
        except Exception:
            return ""

    def _make_tree_item(self, name: str, path: str):
        try:    mtime_ts  = os.path.getmtime(path)
        except OSError: mtime_ts  = None
        try:    size_bytes = os.path.getsize(path)
        except OSError: size_bytes = None
        return self.sort_helper.make_item(
            name       = name,
            date_text  = self.format_mtime(path),
            type_text  = self.get_file_type(path),
            size_text  = self.get_file_size_mb(path),
            path       = path,
            mtime_ts   = mtime_ts,
            size_bytes = size_bytes,
        )

    # ══════════════════════════════════════════════════════════════
    #  SEARCH
    # ══════════════════════════════════════════════════════════════

    def _toggle_folder_mode(self):
        self._multi_folder_mode = not self._multi_folder_mode
        if self._multi_folder_mode:
            self.btn_folder_toggle.setText("Folders:")
            self.btn_folder_toggle.setToolTip("Click to switch back to single folder mode")
            self.btn_folder_toggle.setStyleSheet(
                "background: qlineargradient(x1:0,y1:0,x2:1,y2:0,"
                "stop:0 rgba(251,146,60,230),stop:1 rgba(234,88,12,230));"
                "color: white; border: 1.5px solid rgba(194,65,12,160);"
                "border-radius: 10px; font-weight: 900;"
            )
            self.folder_entry.setPlaceholderText(
                " | ".join(self._multi_folders) if self._multi_folders
                else "Multiple folders — click Browse to select…"
            )
            self.folder_entry.setReadOnly(True)
        else:
            self.btn_folder_toggle.setText("Folder:")
            self.btn_folder_toggle.setToolTip("Click to switch to multi-folder mode")
            self.btn_folder_toggle.setStyleSheet("")  # reset về theme mặc định
            self.folder_entry.setReadOnly(False)
            self.folder_entry.setPlaceholderText("Select folder…")

    def browse_folder(self):
        if self._multi_folder_mode:
            dlg = MultiFolderDialog(self._multi_folders, self)
            if dlg.exec() == QDialog.Accepted:
                self._multi_folders = dlg.get_folders()
                if self._multi_folders:
                    self.folder_entry.setText(" | ".join(self._multi_folders))
                    state = _load_ui_state()
                    state["last_browse_dir"] = self._multi_folders[-1]
                    state["last_multi_folders"] = self._multi_folders
                    _save_ui_state(state)
                else:
                    self.folder_entry.clear()
        else:
            state = _load_ui_state()
            start_dir = self.folder_entry.text().strip() or state.get("last_browse_dir", "")
            folder = QFileDialog.getExistingDirectory(self, "Select Folder", start_dir)
            if folder:
                self.folder_entry.setText(folder)
                state["last_browse_dir"] = folder
                state["last_single_folder"] = folder
                _save_ui_state(state)


    def _get_search_folders(self) -> list[str]:
        """Trả về danh sách folder cần search (1 hoặc nhiều)."""
        if self._multi_folder_mode:
            return [f for f in self._multi_folders if f]
        folder = self.folder_entry.text().strip()
        return [folder] if folder else []

    def search_files(self):
        folders = self._get_search_folders()
        keyword = self.filename_entry.text().strip()
        if not folders or not keyword:
            QMessageBox.warning(self, "Input Error", "Please provide the folder path and keyword.")
            return

        if keyword == "$synonym":
            self.edit_synonyms()
            return

        if keyword == "$stats":
            from ui.stats_dialog import StatsDialog
            StatsDialog(paths.STATS_FILE, self).exec()
            return

        import re as _re
        _cm = _re.fullmatch(r"@colour(\d)", keyword, _re.IGNORECASE)
        if _cm:
            self._apply_theme(int(_cm.group(1)))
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
                self.display_folder_results(results)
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

    def display_results(self, results: list):
        self.tree_widget.clear()
        seen: set = set()
        unique = [(n, p) for n, p in results
                  if os.path.normpath(p) not in seen and not seen.add(os.path.normpath(p))]
        self._last_results = unique
        self._files_shown = True
        if unique:
            groups = 0
            if self.chk_group_fn.isChecked():
                groups = self._add_function_groups(unique)
            else:
                for name, path in unique:
                    self.tree_widget.addTopLevelItem(self._make_tree_item(name, path))
            self._mark_saved_items()
            count_pill.set_count(self.result_count, len(unique))
            self.statusBar().showMessage(
                f"Found {len(unique)} file(s)." + (f" {groups} group(s) by function." if groups else ""))
        else:
            count_pill.set_count(self.result_count, 0)
            self.statusBar().showMessage("No files found.")
            self.tree_widget.addTopLevelItem(
                self.sort_helper.make_item("No matches found", "", "", "", "",
                                           mtime_ts=None, size_bytes=None)
            )

    def _add_function_groups(self, files: list) -> int:
        """Put the files found under a header for each kind of document, in the
        order of doc_category.CATEGORIES, and say how many headers there are."""
        kinds = collections.defaultdict(list)
        for name, path in files:
            kinds[doc_category.classify_name(name, path)].append((name, path))
        count = 0
        for cat in doc_category.CATEGORIES:
            found = kinds.get(cat.key)
            if not found:
                continue
            header = _FunctionGroup(cat, len(found))
            header.addChildren([self._make_tree_item(name, path) for name, path in found])
            self.tree_widget.addTopLevelItem(header)
            # Once in the tree: before, Qt ignores both.
            header.setFirstColumnSpanned(True)
            header.setExpanded(len(files) <= _GROUP_ALL_OPEN or len(found) <= _GROUP_OPEN_MAX)
            count += 1
        return count

    def _on_group_fn_toggled(self, checked: bool):
        state = _load_ui_state()
        state[_FS_GROUP_KEY] = checked
        _save_ui_state(state)
        if self._files_shown:           # show the same files the other way
            self.display_results(self._last_results)

    def _forget_files(self, gone: list):
        """Files moved or deleted from the results: out of the last search, so
        regrouping does not bring them back, and their group counted again
        (or dropped, empty)."""
        gone = {os.path.normpath(p) for p in gone}
        self._last_results = [(n, p) for n, p in self._last_results if os.path.normpath(p) not in gone]
        root = self.tree_widget.invisibleRootItem()
        for i in reversed(range(root.childCount())):
            header = root.child(i)
            if isinstance(header, _FunctionGroup):
                if header.childCount():
                    header.set_count(header.childCount())
                else:
                    root.removeChild(header)

    def display_folder_results(self, results: list):
        self.tree_widget.clear()
        self._files_shown = False
        seen: set = set()
        unique = [(n, p) for n, p in results
                  if os.path.normpath(p) not in seen and not seen.add(os.path.normpath(p))]
        if unique:
            for name, path in unique:
                try:    mtime_ts = os.path.getmtime(path)
                except OSError: mtime_ts = None
                item = self.sort_helper.make_item(
                    name       = f"📁 {name}",
                    date_text  = self.format_mtime(path),
                    type_text  = "DIR",
                    size_text  = "",
                    path       = path,
                    mtime_ts   = mtime_ts,
                    size_bytes = None,
                )
                self.tree_widget.addTopLevelItem(item)
            count_pill.set_count(self.result_count, len(unique))
            self.statusBar().showMessage(f"Found {len(unique)} folder(s).")
        else:
            count_pill.set_count(self.result_count, 0)
            self.statusBar().showMessage("No folders found.")
            self.tree_widget.addTopLevelItem(
                self.sort_helper.make_item("No matches found", "", "", "", "",
                                           mtime_ts=None, size_bytes=None)
            )

    def _mark_saved_items(self):
        """Tô màu vàng nhạt và hiện tên container ở cột 5 cho file đã lưu."""
        highlight = QBrush(QColor(255, 248, 200))   # vàng nhạt
        normal    = QBrush(QColor(Qt.transparent))

        def _mark(item):
            path = item.text(4)   # cột PATH — không thay đổi
            if not path:          # a group's header: not a file
                return
            names = get_file_containers(path, self.containers)
            if names:
                for col in range(self.tree_widget.columnCount()):
                    item.setBackground(col, highlight)
                name0 = item.text(0)
                if not name0.startswith("📌"):
                    item.setText(0, f"📌 {name0}")
                item.setToolTip(0, "Saved to: " + ", ".join(names))
                item.setText(5, ", ".join(names))   # cột riêng, không đụng PATH
            else:
                for col in range(self.tree_widget.columnCount()):
                    item.setBackground(col, normal)
                item.setText(5, "")

        root = self.tree_widget.invisibleRootItem()
        for i in range(root.childCount()):
            parent = root.child(i)
            _mark(parent)
            for j in range(parent.childCount()):   # group duplicate
                _mark(parent.child(j))

    # ── Duplicate search (background thread) ─────────────────────

    def search_duplicates(self):
        folders = self._get_search_folders()
        if not folders:
            QMessageBox.warning(self, "Input Error", "Please provide the folder path.")
            return
        # DuplicateSearchWorker nhận 1 folder — dùng folder đầu tiên
        folder = folders[0]

        self.search_duplicates_button.setEnabled(False)
        self.search_duplicates_button.setText("Searching…")
        self.tree_widget.clear()
        self._files_shown = False
        self.statusBar().showMessage("Searching for duplicates…")

        self._dup_worker = DuplicateSearchWorker(folder)
        self._dup_worker.finished.connect(self._on_duplicates_found)
        self._dup_worker.start()

    def _on_duplicates_found(self, groups: list):
        self.search_duplicates_button.setEnabled(True)
        self.search_duplicates_button.setText("Duplicates")

        if not groups:
            count_pill.set_count(self.result_count, 0)
            self.statusBar().showMessage("No duplicates found.")
            self.tree_widget.addTopLevelItem(
                self.sort_helper.make_item("No duplicates found", "", "", "", "",
                                           mtime_ts=None, size_bytes=None)
            )
            return

        total = 0
        for idx, g in enumerate(groups, start=1):
            total += len(g["files"])
            parent = self.sort_helper.make_item(
                name=f"GROUP {idx}  •  {len(g['files'])} files",
                date_text="", type_text="DUP", size_text="", path="",
                mtime_ts=None, size_bytes=None,
            )
            self.tree_widget.addTopLevelItem(parent)
            parent.setExpanded(True)
            for name, path in g["files"]:
                parent.addChild(self._make_tree_item(name, path))

        self._mark_saved_items()
        count_pill.set_count(self.result_count, total)
        self.statusBar().showMessage(
            f"Found {len(groups)} duplicate group(s), {total} files total."
        )

    # ══════════════════════════════════════════════════════════════
    #  TREE CONTEXT MENU / OPEN FILE
    # ══════════════════════════════════════════════════════════════

    def _checked_or_selected_items(self):
        """Trả về items được check (nếu có), ngược lại trả về items được select."""
        checked = []
        root = self.tree_widget.invisibleRootItem()
        for i in range(root.childCount()):
            parent = root.child(i)
            if parent.checkState(0) == Qt.Checked:
                checked.append(parent)
            for j in range(parent.childCount()):
                child = parent.child(j)
                if child.checkState(0) == Qt.Checked:
                    checked.append(child)
        items = checked if checked else self.tree_widget.selectedItems()
        return [i for i in items if i.text(4)]      # a group's header is not a file

    def show_treeview_context_menu(self, position):
        item = self.tree_widget.itemAt(position)
        if not item or not item.text(4):     # nothing, or a group's header
            return
        file_path = item.text(4)
        is_dir = item.text(2) == "DIR"
        menu = QMenu(self)

        def act(icon_name: str, label: str):
            """No theme styles QMenu, so it keeps the light native look and a dark ink."""
            return menu.addAction(_icons.icon(icon_name, _icons.INK_NATIVE, 16), label)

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
            root = self.tree_widget.invisibleRootItem()
            checked_dirs = [
                root.child(i).text(4)
                for i in range(root.childCount())
                if root.child(i).checkState(0) == Qt.Checked
                and root.child(i).text(2) == "DIR"
                and root.child(i).text(4)
            ]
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
            self.statusBar().showMessage("No valid folders selected.")
            return
        if not self._multi_folder_mode:
            self._toggle_folder_mode()
        self._multi_folders = valid
        # Tắt ReadOnly tạm để clear + setText luôn áp dụng lên widget
        self.folder_entry.setReadOnly(False)
        self.folder_entry.clear()
        self.folder_entry.setText(" | ".join(valid))
        self.folder_entry.setReadOnly(True)
        state = _load_ui_state()
        state["last_multi_folders"] = valid
        state["last_browse_dir"]    = valid[-1]
        _save_ui_state(state)
        self.statusBar().showMessage(f"Search folders set: {len(valid)} folder(s).")

    def _ask_nlm_about_file(self, file_path: str):
        """Tạo notebook tạm, upload file, switch sang NbLM tab để chat."""
        from ui.notebooklm_window import is_nlm_logged_in, NotebookLMWidget, TempChatWorker
        if not is_nlm_logged_in():
            QMessageBox.warning(self, "Not Logged In",
                "Please log in to NotebookLM first.\n\nGo to the NotebookLM tab and click 🔑 Switch Account.")
            return
        NLM_SUPPORTED = {".pdf", ".txt", ".doc", ".docx", ".pptx", ".md"}
        if os.path.splitext(file_path)[1].lower() not in NLM_SUPPORTED:
            QMessageBox.warning(self, "Unsupported Format",
                "NotebookLM chỉ hỗ trợ: .pdf .txt .doc .docx .pptx .md")
            return
        # Switch to NbLM tab
        for i in range(self._search_tabs.count()):
            if isinstance(self._search_tabs.widget(i), NotebookLMWidget):
                self._search_tabs.setCurrentIndex(i)
                break
        fname = os.path.basename(file_path)
        self.statusBar().showMessage(f"⏳ Uploading {fname} to NbLM…")
        self.notebooklm_widget.lbl_nb_name.setText(f"⏳ Uploading {fname}…")
        w = TempChatWorker(file_path)
        w.done.connect(self._on_temp_chat_ready)
        w.error.connect(lambda e: (
            self.statusBar().showMessage(f"NbLM upload error: {e}"),
            QMessageBox.critical(self, "Error", e),
        ))
        if not hasattr(self, "_temp_chat_workers"):
            self._temp_chat_workers = []
        self._temp_chat_workers.append(w)
        w.finished.connect(lambda: self._temp_chat_workers.remove(w) if w in self._temp_chat_workers else None)
        w.finished.connect(w.deleteLater)
        w.start()

    def _on_temp_chat_ready(self, nb_id: str, nb_title: str):
        self.statusBar().showMessage(f"✅ Ready — '{nb_title}' (will be deleted on close)")
        if not hasattr(self, "_temp_nb_ids"):
            self._temp_nb_ids = []
        self._temp_nb_ids.append(nb_id)
        self.notebooklm_widget.open_temp_chat_notebook(nb_id, nb_title)

    def eventFilter(self, obj, event):
        from PySide6.QtCore import QEvent
        from PySide6.QtGui import QMouseEvent, QKeyEvent
        tree_widget = getattr(self, "tree_widget", None)
        if tree_widget is not None and obj is tree_widget and event.type() == QEvent.KeyPress:
            if event.key() == Qt.Key_A and event.modifiers() == Qt.ControlModifier:
                self._check_all_items()
                return True
            if event.key() == Qt.Key_A and event.modifiers() == (Qt.ControlModifier | Qt.ShiftModifier):
                self._uncheck_all_items()
                return True
        if tree_widget is not None and obj is tree_widget.viewport() and event.type() == QEvent.MouseButtonPress:
            item = tree_widget.itemAt(event.pos())
            if item is None:
                tree_widget.clearSelection()
        return super().eventFilter(obj, event)

    def _check_all_items(self):
        """Check tất cả items trong tree (Ctrl+A)."""
        root = self.tree_widget.invisibleRootItem()
        for i in range(root.childCount()):
            parent = root.child(i)
            if parent.data(0, Qt.CheckStateRole) is not None:   # a group by function has no box
                parent.setCheckState(0, Qt.Checked)
            for j in range(parent.childCount()):
                parent.child(j).setCheckState(0, Qt.Checked)

    def _uncheck_all_items(self):
        """Uncheck tất cả items trong tree (Ctrl+Shift+A)."""
        root = self.tree_widget.invisibleRootItem()
        for i in range(root.childCount()):
            parent = root.child(i)
            if parent.data(0, Qt.CheckStateRole) is not None:
                parent.setCheckState(0, Qt.Unchecked)
            for j in range(parent.childCount()):
                parent.child(j).setCheckState(0, Qt.Unchecked)

    def closeEvent(self, event):
        self._cleanup_temp_notebooks()
        # The indexer is a top-level window of its own, so leaving it open keeps
        # the application alive after this one closes. Closed here -- but not
        # while it is indexing. That job runs for hours, and quitting would end
        # it mid-document with nothing said; the window is left open instead,
        # still showing its progress, so ending the run stays the user's own
        # decision rather than a side effect of closing this window.
        _idx = getattr(self, "_create_db_win", None)
        if _idx is not None and not (_idx.worker and _idx.worker.isRunning()):
            _idx.close()
        event.accept()

    def _cleanup_temp_notebooks(self):
        ids = getattr(self, "_temp_nb_ids", [])
        if not ids:
            return
        import asyncio
        from notebooklm import NotebookLMClient
        async def _delete_all():
            async with await NotebookLMClient.from_storage() as client:
                for nb_id in ids:
                    try:
                        await client.notebooks.delete(nb_id)
                    except Exception:
                        pass
        try:
            asyncio.run(_delete_all())
        except Exception:
            pass
        self._temp_nb_ids = []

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
            self.statusBar().showMessage(f"Copied {count} file(s) to {dest_dir}")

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
        moved_paths = []
        for it, path in targets:
            dest = os.path.join(dest_dir, os.path.basename(path))
            if os.path.abspath(path) == os.path.abspath(dest):
                continue
            try:
                shutil.move(path, dest)
                moved_items.append(it)
                moved_paths.append(path)
            except Exception as e:
                failed.append(f"{os.path.basename(path)}: {e}")
        for it in moved_items:
            parent = it.parent()
            if parent:
                parent.removeChild(it)
            else:
                idx = self.tree_widget.indexOfTopLevelItem(it)
                if idx >= 0:
                    self.tree_widget.takeTopLevelItem(idx)
        self._forget_files(moved_paths)
        if failed:
            QMessageBox.warning(self, "Error", "Could not move:\n" + "\n".join(failed))
        if moved_items:
            self.statusBar().showMessage(f'Moved {len(moved_items)} file(s) to {dest_dir}')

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
        deleted_paths = []
        for it, path in targets:
            try:
                os.remove(path)
                deleted_items.append(it)
                deleted_paths.append(path)
            except Exception as e:
                failed.append(f"{os.path.basename(path)}: {e}")
        # Remove from tree
        for it in deleted_items:
            parent = it.parent()
            if parent:
                parent.removeChild(it)
            else:
                idx = self.tree_widget.indexOfTopLevelItem(it)
                if idx >= 0:
                    self.tree_widget.takeTopLevelItem(idx)
        self._forget_files(deleted_paths)
        if failed:
            QMessageBox.warning(self, "Error", "Could not delete:\n" + "\n".join(failed))
        self.statusBar().showMessage(f'Deleted {len(deleted_items)} file(s)')

    def _add_selected_to_notebooklm(self):
        from ui.notebooklm_window import is_nlm_logged_in, NLMNotebookPickerDialog, AddSourceWorker, ListSourcesWorker
        if not is_nlm_logged_in():
            QMessageBox.warning(self, "Not Logged In",
                "Please log in to NotebookLM first.\n\nGo to the NotebookLM tab and click 🔑 Switch Account.")
            return
        selected = self._checked_or_selected_items()
        if not selected:
            return
        nb_id = NLMNotebookPickerDialog.pick(self)
        if not nb_id:
            return
        NLM_SUPPORTED = {".pdf", ".txt", ".doc", ".docx", ".pptx", ".md"}
        all_paths = [it.text(4) for it in selected if os.path.isfile(it.text(4))]
        paths_to_add = [p for p in all_paths if os.path.splitext(p)[1].lower() in NLM_SUPPORTED]
        unsupported = [os.path.basename(p) for p in all_paths if p not in paths_to_add]
        if unsupported:
            QMessageBox.warning(self, "Unsupported Format",
                "NotebookLM only accepts: .pdf, .txt, .doc, .docx, .pptx, .md\n\n"
                "Skipping the following files:\n" + "\n".join(f"  • {n}" for n in unsupported))
        if not paths_to_add:
            return

        # Fetch existing sources trước để kiểm tra trùng
        lw = ListSourcesWorker(nb_id)
        lw.done.connect(lambda sources, nb=nb_id, paths=paths_to_add:
            self._do_add_after_check(nb, paths, sources))
        lw.error.connect(lambda e, nb=nb_id, paths=paths_to_add:
            self._do_add_after_check(nb, paths, []))  # nếu lấy list lỗi thì add luôn
        self._nlm_list_worker = lw
        lw.start()

    def _do_add_after_check(self, nb_id: str, paths_to_add: list, existing_sources: list):
        from ui.notebooklm_window import AddSourceWorker
        existing_titles = set()
        for s in existing_sources:
            t = getattr(s, "title", None) or getattr(s, "name", None) or ""
            if t:
                existing_titles.add(t.strip().lower())

        skipped, to_upload = [], []
        for p in paths_to_add:
            fname = os.path.basename(p)
            if fname.strip().lower() in existing_titles:
                skipped.append(fname)
            else:
                to_upload.append(p)

        if skipped:
            QMessageBox.warning(self, "Duplicate Files",
                "The following files already exist in the notebook and will be skipped:\n" +
                "\n".join(f"  • {n}" for n in skipped))
        if not to_upload:
            return

        # Extract configurations from NotebookLM widget if instantiated
        use_vision_val = False
        main_win = self.window()
        if hasattr(main_win, "notebooklm_widget") and main_win.notebooklm_widget:
            try:
                use_vision_val = main_win.notebooklm_widget.chk_vision.isChecked()
            except AttributeError:
                pass # Fallback in case checkbox is removed

        self._nlm_add_workers = []
        for file_path in to_upload:
            w = AddSourceWorker(nb_id, file_path, use_vision=use_vision_val)
            w.error.connect(lambda e, p=file_path: QMessageBox.warning(
                self, "NotebookLM Error", f"{os.path.basename(p)}:\n{e}"
            ))
            self._nlm_add_workers.append(w)
            w.finished.connect(lambda _w=w: self._nlm_add_workers.remove(_w) if _w in self._nlm_add_workers else None)
            w.finished.connect(w.deleteLater)
            w.start()
        
        msg = f"Adding {len(to_upload)} file(s) to NotebookLM in the background…"
        if use_vision_val:
            msg += "\n\nApplying: [Vision AI]"
            
        QMessageBox.information(self, "NotebookLM", msg)

    def _reveal_pdf_preview(self):
        """Đảm bảo pdf_preview thực sự nhìn thấy được: chuyển _search_tabs về
        tab "File Search" (nơi pdf_preview thực sự nằm trong splitter) rồi mới show."""
        self._search_tabs.setCurrentIndex(0)
        # Through the button, so the Preview toggle on this page matches what the
        # page is actually showing; opening the panel behind its back would leave
        # the button unlit and its next press would try to open an open panel.
        self.btn_preview.setChecked(True)
        self._splitter.setSizes([6000, 4000])

    def _open_preview_from_nlm(self, file_path: str, page_num):
        self._reveal_pdf_preview()
        self.pdf_preview.load(file_path)
        if page_num is not None and page_num > 0:
            self.pdf_preview.goto_page(page_num)

    def _mindmap_from_nlm_source(self, file_path: str):
        """Mở PDF preview và tạo mind map từ source được chọn trong NbLM."""
        self._reveal_pdf_preview()
        self.pdf_preview.load(file_path)
        self.pdf_preview._nlm_mind_map()

    def _mindmap_online_in_preview(self, notebook_id: str, source_id: str, title: str):
        """Tạo mind map online, hiển thị trong panel Notes của pdf_preview."""
        self._reveal_pdf_preview()
        self.pdf_preview.show_mindmap_online(notebook_id, source_id, title)

    def _open_folder_path(self, folder: str):
        if os.path.exists(folder):
            webbrowser.open(f"file:///{folder}")
        else:
            QMessageBox.warning(self, "Error", "Folder not found.")

    def _on_tree_item_clicked(self, item):
        if not self.pdf_preview.isVisible():
            return
        path = item.text(4)
        if not path:                    # a group's header: the preview stays
            return
        if path.lower().endswith(".pdf"):
            self.pdf_preview.load(path)
        else:
            self.pdf_preview.clear()

    def open_file(self, item):
        path = item.text(4)
        if not path:                    # a group's header opens and closes, no more
            return
        if os.path.exists(path):
            record_open(path, paths.STATS_FILE)
            webbrowser.open(path)
        else:
            QMessageBox.warning(self, "File Not Found", "The selected file does not exist.")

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
        if not path:                    # a group's header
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
            self.org_chart._fs_btn.setIcon(_fs_icon(False))
        else:
            saved = getattr(self, "_saved_center_width", 600)
            total = sum(sizes)
            self._outer_splitter.setSizes([saved, total - saved])
            self.org_chart._fs_btn.setIcon(_fs_icon(True))

    def _on_container_file_clicked(self, fp: str):
        if self.pdf_preview.isVisible():
            if fp.lower().endswith(".pdf"):
                self.pdf_preview.load(fp)
            else:
                self.pdf_preview.clear()

    def _on_container_file_nlm(self, container_name: str, file_path: str, all_files: bool):
        from ui.notebooklm_window import is_nlm_logged_in, NLMNotebookPickerDialog, ListSourcesWorker
        if not is_nlm_logged_in():
            QMessageBox.warning(self, "Not Logged In",
                "Please log in to NotebookLM first.\n\nGo to the NotebookLM tab and click 🔑 Switch Account.")
            return
        NLM_SUPPORTED = {".pdf", ".txt", ".doc", ".docx", ".pptx", ".md"}
        if all_files:
            all_paths = [fp for fp, _ in self.containers.get(container_name, [])
                         if os.path.isfile(fp) and os.path.splitext(fp)[1].lower() in NLM_SUPPORTED]
        else:
            ext = os.path.splitext(file_path)[1].lower()
            if ext not in NLM_SUPPORTED:
                QMessageBox.warning(self, "Unsupported Format",
                    "NotebookLM only accepts: .pdf .txt .doc .docx .pptx .md")
                return
            all_paths = [file_path] if os.path.isfile(file_path) else []
        if not all_paths:
            return
        nb_id = NLMNotebookPickerDialog.pick(self)
        if not nb_id:
            return
        lw = ListSourcesWorker(nb_id)
        lw.done.connect(lambda sources, nb=nb_id, p=all_paths:
            self._do_add_after_check(nb, p, sources))
        lw.error.connect(lambda _, nb=nb_id, p=all_paths:
            self._do_add_after_check(nb, p, []))
        self._nlm_list_worker = lw
        lw.start()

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
        dlg = QDialog(self)
        dlg.setWindowTitle("Edit Synonyms")
        dlg.setGeometry(500, 300, 600, 400)
        layout = QVBoxLayout(dlg)
        te = QTextEdit()
        te.setPlainText(text)
        layout.addWidget(te)
        save_btn = QPushButton("Save")
        save_btn.clicked.connect(lambda: self._save_synonyms(dlg, te))
        layout.addWidget(save_btn)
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
            QMessageBox.information(self, "Copied", "File names copied to clipboard.")
        else:
            QMessageBox.warning(self, "No Selection", "Please select at least one file.")

    def get_link_from_tree_view(self):
        items = self._checked_or_selected_items()
        if items:
            QApplication.clipboard().setText("\n".join(i.text(4) for i in items))
            QMessageBox.information(self, "Copied", "File paths copied to clipboard.")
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
        address = self._ask_cell_address()
        if not address:
            QMessageBox.warning(self, "No Address", "Please enter a valid cell address.")
            return
        try:
            excel_bridge.add_hyperlinks(paths.NOTES_FILE, [i.text(4) for i in items], address)
            QMessageBox.information(self, "Success", "Hyperlinks added to Notes.")
        except Exception as e:
            QMessageBox.critical(self, "Error", f"Failed to add hyperlink: {e}")

    def _ask_cell_address(self) -> str:
        dlg = QDialog(self)
        dlg.setWindowTitle("Enter Cell Address")
        dlg.setGeometry(300, 300, 220, 100)
        layout = QVBoxLayout(dlg)
        layout.addWidget(QLabel("Enter the Excel cell address (e.g., A1):"))
        cell_input = QLineEdit()
        layout.addWidget(cell_input)
        ok = QPushButton("OK")
        ok.clicked.connect(dlg.accept)
        layout.addWidget(ok)
        return cell_input.text() if dlg.exec() else ""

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
        btn = QPushButton(f"Open {os.path.basename(exe_path)}")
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

    def open_index_interface(self):
        IndexSearchWindow(self).exec()

    def open_create_db(self):
        """The v3 indexer (core/create_index_v3.py) opened as a window of this app.

        Non-modal, unlike the dialogs above: a full index runs for hours, so the
        rest of the app has to stay usable while it works. That is also why the
        window is kept on self and reused instead of rebuilt -- an unreferenced
        QMainWindow is garbage-collected as soon as this method returns, and it
        would take the running IndexWorker thread with it. Reusing it also keeps
        the folder and database already typed in, and the progress of a run still
        going, when the window is closed and opened again.

        It is deliberately given no parent, so it is a top-level window with its
        own taskbar entry: an eighteen-hour job should not be a child window
        pinned above this one.

        APP_STYLE goes on the window, never on the QApplication. The script's own
        __main__ block sets it application-wide, which from in here would restyle
        every tab of this app -- it carries a bare "QWidget { ... }" rule.
        """
        if getattr(self, "_create_db_win", None) is None:
            try:
                from core.create_index_v3 import MainWindow as _IndexerWindow
                from core.create_index_v3 import APP_STYLE as _INDEXER_STYLE
            except Exception as e:
                QMessageBox.critical(self, "Create DB",
                                     f"Could not load the indexer:\n{e}")
                return
            self._create_db_win = _IndexerWindow()
            self._create_db_win.setStyleSheet(_INDEXER_STYLE)

        self._create_db_win.show()
        self._create_db_win.raise_()
        self._create_db_win.activateWindow()
