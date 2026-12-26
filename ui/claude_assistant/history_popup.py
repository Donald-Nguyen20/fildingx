"""ui/claude_assistant/history_popup.py -- the 🕘 list of saved questions.

The list shows questions only, one line each, under day headings; the answer
appears when a question is clicked, in the chat pane, without asking Claude
again. Searching reads the answers too, and a row found only in its answer
gets a grey line quoting where, so it is clear why the row is there.

A popup rather than a panel: it is consulted, not kept open, and the chat
column it drops over has no width to spare. It is parented into the themed
tab, so it carries its own stylesheet throughout -- the theme QSS would
otherwise paint the tree dark under five of the eight themes.
"""
from __future__ import annotations

from datetime import date, datetime

from PySide6.QtCore import QEvent, QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QGuiApplication
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMenu, QMessageBox,
    QPushButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

import paths
from ui.claude_assistant import history

MODE_ICONS = {
    "chat": "💬", "diagnose": "🔬", "trend": "📈", "report": "📝",
    "quickcard": "📇", "workpackage": "🔧", "form": "📄", "deck": "📽", "web": "🌐",
}

_MONTHS = ("January", "February", "March", "April", "May", "June", "July",
           "August", "September", "October", "November", "December")

_TEXT = "#1e293b"
_MUTED = "#64748b"
_SNIPPET = "#94a3b8"
_HEAD = "#475569"
_ERROR = "#b45309"

_ID_ROLE = Qt.UserRole

_STYLE = f"""
    QFrame#historyPopup {{
        background: #ffffff; border: 1px solid #cbd5e1; border-radius: 8px;
    }}
    QLabel {{ background: transparent; color: {_MUTED}; font-size: 11px; }}
    QLabel#historyTitle {{ color: #4f46e5; font-size: 12px; font-weight: 600; }}
    QLineEdit {{
        background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 6px;
        color: {_TEXT}; padding: 4px 8px; font-size: 12px;
    }}
    QLineEdit:focus {{ border-color: #6366f1; }}
    QTreeWidget {{
        background: #ffffff; border: none; color: {_TEXT}; font-size: 12px;
        outline: 0;
    }}
    QTreeWidget::item {{ padding: 3px 2px; border: none; }}
    QTreeWidget::item:hover {{ background: #f1f5f9; }}
    QTreeWidget::item:selected {{ background: #e0e7ff; color: #312e81; }}
    QScrollBar:vertical {{ background: #ffffff; width: 8px; margin: 0; }}
    QScrollBar::handle:vertical {{ background: #cbd5e1; border-radius: 4px; min-height: 24px; }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
    QPushButton#historyClear {{
        background: transparent; color: #b91c1c; border: none; font-size: 11px;
        padding: 2px 4px;
    }}
    QPushButton#historyClear:hover {{ text-decoration: underline; }}
    QPushButton#historyClear:disabled {{ color: #cbd5e1; }}
"""


def turn_icon_and_text(mode: str, question: str,
                       prefixes: tuple[tuple[str, str], ...] = ()) -> tuple[str, str]:
    """The icon and the words a row shows for one question.

    A mode button's instruction ("Find in document DB about: ") is dropped from
    the words and shown as that button's icon instead: it is the same on every
    such row and would take most of a line that has room for little else."""
    text = " ".join((question or "").split())
    for prefix, icon in prefixes:
        if text.startswith(prefix.strip()):
            return icon, text[len(prefix.strip()):].strip() or text
    return MODE_ICONS.get(mode, "💬"), text


def _bucket(day: date, today: date) -> str:
    delta = (today - day).days
    if delta <= 0:
        return "Today"
    if delta == 1:
        return "Yesterday"
    if delta < 7:
        return "Last 7 days"
    if (day.year, day.month) == (today.year, today.month):
        return "Earlier this month"
    return f"{_MONTHS[day.month - 1]} {day.year}"


def _time_label(when: datetime, today: date) -> str:
    if (today - when.date()).days <= 1:
        return when.strftime("%H:%M")
    if when.year == today.year:
        return when.strftime("%d-%m")
    return when.strftime("%d-%m-%y")


class HistoryPopup(QFrame):
    """Drop-down list of saved turns. ``opened(id)`` when one is clicked."""

    opened = Signal(int)

    _W_MIN, _W_MAX, _H = 380, 640, 460

    def __init__(self, prefixes: tuple[tuple[str, str], ...] = (), parent=None):
        super().__init__(parent, Qt.Popup)
        self.setObjectName("historyPopup")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setStyleSheet(_STYLE)
        self._prefixes = prefixes

        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(6)

        head = QHBoxLayout()
        title = QLabel("🕘  History")
        title.setObjectName("historyTitle")
        self._lbl_count = QLabel("")
        head.addWidget(title)
        head.addStretch()
        head.addWidget(self._lbl_count)
        lay.addLayout(head)

        self._search = QLineEdit()
        self._search.setPlaceholderText("Search questions and answers…")
        self._search.setClearButtonEnabled(True)
        lay.addWidget(self._search)

        self._tree = QTreeWidget()
        self._tree.setColumnCount(2)
        self._tree.setHeaderHidden(True)
        self._tree.setRootIsDecorated(False)
        self._tree.setIndentation(0)
        self._tree.setUniformRowHeights(False)
        self._tree.setTextElideMode(Qt.ElideRight)
        self._tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self._tree.customContextMenuRequested.connect(self._context_menu)
        hdr = self._tree.header()
        hdr.setStretchLastSection(False)
        hdr.setSectionResizeMode(0, QHeaderView.Stretch)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        lay.addWidget(self._tree, 1)

        foot = QHBoxLayout()
        where = QLabel("Kept on this PC, beside the program")
        where.setToolTip(paths.DATABRAIN_HISTORY)
        self._btn_clear = QPushButton("Delete all…")
        self._btn_clear.setObjectName("historyClear")
        self._btn_clear.setCursor(Qt.PointingHandCursor)
        self._btn_clear.clicked.connect(lambda: self._delete_all())
        foot.addWidget(where)
        foot.addStretch()
        foot.addWidget(self._btn_clear)
        lay.addLayout(foot)

        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(200)
        self._debounce.timeout.connect(self._reload)
        self._search.textChanged.connect(lambda _t: self._debounce.start())

        # Last, once every widget the filter names exists: installing earlier
        # delivers the layout's own events to it before the tree is built.
        for watched in (self._search, self._tree, self._tree.viewport()):
            watched.installEventFilter(self)

    # ── Showing ─────────────────────────────────────────────────────────
    def show_above(self, anchor: QWidget, width_hint: int) -> None:
        """Open bottom-right-aligned to the top of ``anchor`` (the 🕘 button)."""
        self._search.blockSignals(True)
        self._search.clear()
        self._search.blockSignals(False)
        self._reload()

        w = max(self._W_MIN, min(self._W_MAX, width_hint))
        h = self._H
        top_right = anchor.mapToGlobal(QPoint(anchor.width(), 0))
        x, y = top_right.x() - w, top_right.y() - h - 6
        screen = QGuiApplication.screenAt(top_right) or QGuiApplication.primaryScreen()
        if screen is not None:
            area = screen.availableGeometry()
            x = max(area.left() + 4, min(x, area.right() - w - 4))
            y = max(area.top() + 4, y)
        self.setGeometry(x, y, w, h)
        self.show()
        self._search.setFocus()

    def _reload(self) -> None:
        query = self._search.text().strip()
        self._tree.clear()
        try:
            entries = history.list_turns(query)
            total = history.count()
        except Exception as exc:          # a locked or damaged file: say so, keep going
            self._note(f"Could not read the history: {exc}", _ERROR)
            self._lbl_count.setText("")
            self._btn_clear.setEnabled(False)
            return

        self._btn_clear.setEnabled(total > 0)
        if query:
            more = "+" if len(entries) >= history.LIST_LIMIT else ""
            self._lbl_count.setText(f"{len(entries)}{more} of {total}")
        else:
            self._lbl_count.setText(f"{total} saved" if total else "")

        if not entries:
            self._note(
                f"Nothing matches “{query}”." if query else
                "No saved questions yet. Every answer is kept here from now on.",
                _MUTED)
            return

        today = date.today()
        bucket = None
        for e in entries:
            when = datetime.fromtimestamp(e.asked_at)
            b = _bucket(when.date(), today)
            if b != bucket:
                bucket = b
                self._heading(b)
            icon, text = turn_icon_and_text(e.mode, e.question, self._prefixes)
            mark = "" if e.status == "ok" else "  ■" if e.status == "stopped" else "  ⚠"
            item = QTreeWidgetItem([f"{icon}  {text}{mark}", _time_label(when, today)])
            item.setData(0, _ID_ROLE, e.id)
            item.setToolTip(0, self._tooltip(e, when))
            item.setForeground(1, QBrush(QColor(_MUTED)))
            if e.status != "ok":
                item.setForeground(0, QBrush(QColor(_MUTED)))
            self._tree.addTopLevelItem(item)
            if e.snippet:
                sub = QTreeWidgetItem([f"      {e.snippet}"])
                sub.setData(0, _ID_ROLE, e.id)
                sub.setForeground(0, QBrush(QColor(_SNIPPET)))
                f = sub.font(0)
                f.setItalic(True)
                f.setPointSizeF(max(f.pointSizeF() - 1, 7))
                sub.setFont(0, f)
                self._tree.addTopLevelItem(sub)
                sub.setFirstColumnSpanned(True)

    def _tooltip(self, e: history.Entry, when: datetime) -> str:
        q = e.question if len(e.question) <= 600 else e.question[:600] + "…"
        state = ("" if e.status == "ok" else "\n(stopped before it was finished)"
                 if e.status == "stopped" else "\n(ended with an error)")
        return f"{q}\n\n{when.strftime('%d-%m-%Y %H:%M')}{state}"

    def _heading(self, text: str) -> None:
        item = QTreeWidgetItem([text.upper()])
        item.setFlags(Qt.NoItemFlags)
        item.setForeground(0, QBrush(QColor(_HEAD)))
        f = QFont(item.font(0))
        f.setBold(True)
        f.setPointSizeF(max(f.pointSizeF() - 1.5, 7))
        f.setLetterSpacing(QFont.AbsoluteSpacing, 0.6)
        item.setFont(0, f)
        self._tree.addTopLevelItem(item)
        item.setFirstColumnSpanned(True)

    def _note(self, text: str, colour: str) -> None:
        item = QTreeWidgetItem([text])
        item.setFlags(Qt.NoItemFlags)
        item.setForeground(0, QBrush(QColor(colour)))
        self._tree.addTopLevelItem(item)
        item.setFirstColumnSpanned(True)

    # ── Acting on a row ──────────────────────────────────────────────────
    def _id_of(self, item) -> int | None:
        return item.data(0, _ID_ROLE) if item is not None else None

    def _open(self, item) -> None:
        tid = self._id_of(item)
        if tid is None:
            return
        self.hide()
        self.opened.emit(int(tid))

    def _first_row(self):
        for i in range(self._tree.topLevelItemCount()):
            it = self._tree.topLevelItem(i)
            if self._id_of(it) is not None:
                return it
        return None

    def _delete(self, item) -> None:
        tid = self._id_of(item)
        if tid is None:
            return
        try:
            history.delete(int(tid))
        except Exception as exc:
            self._note(f"Could not delete: {exc}", _ERROR)
            return
        self._reload()

    def _delete_all(self) -> None:
        try:
            total = history.count()
        except Exception:
            total = 0
        self.hide()
        if not total:
            return
        owner = self.parentWidget()
        if QMessageBox.question(
            owner, "Delete all history",
            f"Delete all {total} saved questions and answers?\n\n"
            "This cannot be undone. Reports and cards already written as .docx "
            "files are not touched.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) != QMessageBox.Yes:
            return
        try:
            history.delete_all()
        except Exception as exc:
            QMessageBox.warning(owner, "Delete all history", f"Could not delete: {exc}")

    def _context_menu(self, pos) -> None:
        item = self._tree.itemAt(pos)
        if self._id_of(item) is None:
            return
        self._tree.setCurrentItem(item)
        menu = QMenu(self)
        act_open = menu.addAction("Open")
        act_del = menu.addAction("Delete")
        chosen = menu.exec(self._tree.viewport().mapToGlobal(pos))
        if chosen is act_open:
            self._open(item)
        elif chosen is act_del:
            self._delete(item)

    def eventFilter(self, obj, event):  # noqa: N802 - Qt naming
        et = event.type()
        if obj is self._tree.viewport() and et == QEvent.MouseButtonRelease:
            if event.button() == Qt.LeftButton:
                item = self._tree.itemAt(event.position().toPoint())
                if self._id_of(item) is not None:
                    self._open(item)
                    return True
        elif obj is self._search and et == QEvent.KeyPress:
            key = event.key()
            if key == Qt.Key_Down:
                first = self._first_row()
                if first is not None:
                    self._tree.setFocus()
                    self._tree.setCurrentItem(first)
                return True
            if key in (Qt.Key_Return, Qt.Key_Enter):
                self._open(self._first_row())
                return True
        elif obj is self._tree and et == QEvent.KeyPress:
            key = event.key()
            if key in (Qt.Key_Return, Qt.Key_Enter):
                self._open(self._tree.currentItem())
                return True
            if key == Qt.Key_Delete:
                self._delete(self._tree.currentItem())
                return True
        return super().eventFilter(obj, event)

    def keyPressEvent(self, event):  # noqa: N802 - Qt naming
        if event.key() == Qt.Key_Escape:
            self.hide()
            return
        super().keyPressEvent(event)
