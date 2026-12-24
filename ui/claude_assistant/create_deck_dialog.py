"""ui/claude_assistant/create_deck_dialog.py -- the 📽 Create PPT dialog.

What the training is about, how long, and which template it is set in. The
template is chosen by its look, so the list stands beside a picture of the
slides it makes. A template of the user's own is an ordinary PowerPoint file:
added with the one button, shown in its folder or removed with a right-click.
"""
from __future__ import annotations

import html
import os

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QComboBox, QDialog, QFileDialog, QHBoxLayout, QLabel, QListWidget,
    QListWidgetItem, QMenu, QMessageBox, QPlainTextEdit, QPushButton, QVBoxLayout,
)

from ui import icons
from ui.claude_assistant import deck
from ui.claude_assistant.create_file_dialog import remove_file, show_in_folder

_PREVIEW = QSize(560, 316)

_HINT = ("The content is researched in the selected DB, with drawings cut from its "
         "documents and their numbers under them. The slides stay editable. The "
         "presenter and the date on the cover are left for you to fill in.")

_NO_PREVIEW = ("No preview for this template.\n\nThe slides take its fonts, colours, "
               "header and footer.")


class CreateDeckDialog(QDialog):
    def __init__(self, parent=None, request: str = "", template: str = ""):
        super().__init__(parent)
        self.setWindowTitle("📽 Create PPT: equipment training")
        self._picked = template

        lay = QVBoxLayout(self)
        lay.setSpacing(6)

        lay.addWidget(QLabel("Which equipment, and for whom?"))
        self.inp_request = QPlainTextEdit()
        self.inp_request.setPlaceholderText(
            "e.g. Turbine-driven boiler feed pump, start-up and trips, for new operators\n"
            "     Bơm cấp nước lò hơi truyền động tuabin, khởi động và bảo vệ, cho vận hành viên mới")
        self.inp_request.setFixedHeight(64)
        self.inp_request.setPlainText(request)
        lay.addWidget(self.inp_request)

        head = QHBoxLayout()
        head.setSpacing(6)
        head.addWidget(QLabel("Length:"))
        self.cmb_size = QComboBox()
        for name, count in deck.SIZES.items():
            self.cmb_size.addItem(f"{name}, about {count} slides", count)
        self.cmb_size.setCurrentIndex(1)
        head.addWidget(self.cmb_size)
        head.addStretch()
        btn_add = QPushButton("➕ Add template…")
        btn_add.setToolTip("Copy a PowerPoint file of your own, such as the company's "
                           "template, into the list.")
        btn_add.clicked.connect(lambda: self._on_add())
        head.addWidget(btn_add)
        lay.addLayout(head)

        body = QHBoxLayout()
        body.setSpacing(8)
        self.list = QListWidget()
        self.list.setFixedWidth(250)
        # Each row is a label with the name in bold, so the selection only tints it.
        self.list.setStyleSheet("QListWidget::item:selected{background:#dbeafe}"
                                "QListWidget::item{border-bottom:1px solid #eef2f7}")
        self.list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._on_menu)
        self.list.currentItemChanged.connect(lambda *_: self._show_preview())
        self.list.itemDoubleClicked.connect(lambda _item: self._on_ok())
        body.addWidget(self.list)
        self.lbl_preview = QLabel()
        self.lbl_preview.setFixedSize(_PREVIEW)
        self.lbl_preview.setAlignment(Qt.AlignCenter)
        self.lbl_preview.setWordWrap(True)
        self.lbl_preview.setStyleSheet(
            "background:#e5e7eb;border:1px solid #cbd5e1;color:#6b7280")
        body.addWidget(self.lbl_preview)
        lay.addLayout(body, 1)

        lbl_hint = QLabel(_HINT)
        lbl_hint.setWordWrap(True)
        lbl_hint.setStyleSheet("color:#6b7280;font-size:11px")
        lay.addWidget(lbl_hint)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        btn_cancel = QPushButton("Cancel")
        btn_cancel.clicked.connect(self.reject)
        btn_ok = QPushButton("📽 Create")
        btn_ok.setDefault(True)
        btn_ok.clicked.connect(lambda: self._on_ok())
        btn_row.addWidget(btn_cancel)
        btn_row.addWidget(btn_ok)
        lay.addLayout(btn_row)

        self._reload()
        self.inp_request.setFocus()

    # ── the list ──

    def _reload(self) -> None:
        try:
            templates = deck.list_templates()
        except OSError as exc:
            templates = []
            QMessageBox.warning(self, "Templates", f"Could not read the templates:\n{exc}")
        self.list.blockSignals(True)
        self.list.clear()
        select = None
        for t in templates:
            item = QListWidgetItem()
            item.setData(Qt.UserRole, t)
            item.setData(Qt.AccessibleTextRole, t.name)
            if t.own:
                item.setToolTip(f"{t.path}\nRight-click: show in folder, remove.")
            row = QLabel(f"<b>{html.escape(t.name)}</b><br>"
                         f"<span style='color:#6b7280'>{html.escape(t.note)}</span>")
            row.setWordWrap(True)
            row.setContentsMargins(8, 6, 8, 6)
            row.setAttribute(Qt.WA_TransparentForMouseEvents)    # clicks are the list's
            self.list.addItem(item)
            self.list.setItemWidget(item, row)
            width = self.list.width() - 2 * self.list.frameWidth() - 2
            item.setSizeHint(QSize(0, row.heightForWidth(width)))
            if os.path.normcase(t.path) == os.path.normcase(self._picked):
                select = item
        self.list.setCurrentItem(select or self.list.item(0))
        self.list.blockSignals(False)
        self._show_preview()

    def _selected(self) -> deck.Template | None:
        item = self.list.currentItem()
        return item.data(Qt.UserRole) if item is not None else None

    def _show_preview(self) -> None:
        t = self._selected()
        pix = QPixmap(t.preview) if t is not None and t.preview else QPixmap()
        if pix.isNull():
            self.lbl_preview.setPixmap(QPixmap())
            self.lbl_preview.setText(_NO_PREVIEW if t is not None else "")
            return
        dpr = self.devicePixelRatioF()
        pix = pix.scaled((_PREVIEW - QSize(12, 12)) * dpr,
                         Qt.KeepAspectRatio, Qt.SmoothTransformation)
        pix.setDevicePixelRatio(dpr)
        self.lbl_preview.setPixmap(pix)

    # ── the user's own templates ──

    def _on_add(self) -> None:
        src, _ = QFileDialog.getOpenFileName(
            self, "Add a template", "", "PowerPoint (*.pptx)")
        if not src:
            return
        try:
            self._picked = deck.add_template(src)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "Add a template", str(exc))
            return
        self._reload()

    def _on_menu(self, pos) -> None:
        item = self.list.itemAt(pos)
        t = item.data(Qt.UserRole) if item is not None else None
        if t is not None and not t.own:
            return                       # the app's own: nothing to manage
        menu = QMenu(self)

        def act(icon_name: str, label: str):
            return menu.addAction(icons.icon(icon_name, icons.INK_NATIVE, 16), label)

        if t is None:
            folder = act("folder-open", "Open the templates folder")
            if menu.exec(self.list.viewport().mapToGlobal(pos)) is folder:
                show_in_folder("", deck.own_dir())
            return
        self.list.setCurrentItem(item)
        show = act("folder-open", "Show in folder")
        menu.addSeparator()
        remove = act("trash-2", "Remove template…")
        chosen = menu.exec(self.list.viewport().mapToGlobal(pos))
        if chosen is show:
            show_in_folder(t.path, deck.own_dir())
        elif chosen is remove and remove_file(self, t.path, "Remove a template",
                                              "your templates", "PowerPoint"):
            self._picked = ""
            self._reload()

    # ── result ──

    def _on_ok(self) -> None:
        if not self.inp_request.toPlainText().strip():
            QMessageBox.information(self, "Create PPT", "Say which equipment it is about.")
            self.inp_request.setFocus()
            return
        if self._selected() is None:
            QMessageBox.information(self, "Create PPT",
                                    "Add a template first: ➕ Add template…")
            return
        self.accept()

    def values(self) -> tuple[str, deck.Template, int]:
        """(what the training is about, the template, about how many slides)."""
        return (" ".join(self.inp_request.toPlainText().split()), self._selected(),
                int(self.cmb_size.currentData()))
