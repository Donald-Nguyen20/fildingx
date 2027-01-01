"""ui/claude_assistant/create_file_dialog.py -- the Create File dialog.

What the file should say, and which of the user's forms to say it in. The list
of forms re-ranks as the request is typed (form_fill.rank), best match first,
so the form is usually picked by the time the sentence is finished. A form the
user clicks stays picked while they go on typing. The only button over the list
adds a form; a right-click on one edits its words, shows it in its folder or
removes it, since those are seldom needed.
"""
from __future__ import annotations

import os
import subprocess

from PySide6.QtCore import QFile, Qt, QTimer, QUrl
from PySide6.QtGui import QCursor, QDesktopServices
from PySide6.QtWidgets import QFileDialog, QInputDialog, QListWidget, QListWidgetItem, QMenu, QMessageBox, QPlainTextEdit

from ui import icons, kit, rows
from ui.claude_assistant import form_fill

_KIND = {"docx": ("file-text", "#1e6fd0"), "xlsx": ("sheet", "#2d8c47"), "pdf": ("file-text", "#c2453a")}

_KIND_HINT = {
    "docx": "Word form: a copy is filled in. The form itself is never changed.",
    "xlsx": ("Excel form: a copy is filled in. The form itself is never changed. "
             "Rows added to a table do not update the formulas below it."),
    "pdf": ("PDF form: a PDF cannot be filled, so its layout is rebuilt as a Word "
            "file and filled in. Compare its fixed text with the original before "
            "use. For an exact copy, open the PDF in Word, save it as .docx and "
            "add that file instead."),
}

_COMMON_HINT = ("The content is researched in the selected DB. Permit, work order "
                "and lock numbers, names, dates and signatures are left blank.")

_KEYWORDS_PROMPT = ("Words you would type to find {} (any language),\n"
                    "e.g. cô lập, LOTO, isolation certificate:")


def _recycles(path: str) -> bool:
    """Whether a delete there goes to the Recycle Bin. Windows keeps one only on
    fixed drives: on a network share or a USB stick a delete is for good, and a
    release run from a shared drive keeps its forms beside it."""
    if os.name != "nt":
        return True
    drive = os.path.splitdrive(os.path.abspath(path))[0]
    if not drive or drive.startswith("\\\\"):        # a UNC path is a share
        return False
    import ctypes
    DRIVE_FIXED = 3
    return ctypes.windll.kernel32.GetDriveTypeW(drive + "\\") == DRIVE_FIXED


def show_in_folder(path: str, folder: str) -> None:
    """Explorer with the file selected in it, or the library folder itself."""
    if path and os.name == "nt" and os.path.isfile(path):
        try:
            # /select takes the path glued to its comma, as one argument.
            subprocess.Popen(f'explorer /select,"{os.path.normpath(path)}"')
            return
        except OSError:
            pass
    QDesktopServices.openUrl(QUrl.fromLocalFile(folder))


def remove_file(parent, path: str, title: str, library: str, program: str) -> bool:
    """Ask, then take a file out of a library folder. True when it is gone."""
    name = os.path.basename(path)
    recycles = _recycles(path)
    where = ("It is moved to the Recycle Bin." if recycles else
             "It is deleted for good: the drive it is on has no Recycle Bin.")
    if QMessageBox.question(
            parent, title, f"Remove {name} from {library}?\n\n{where}",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
        return False
    try:
        if recycles:
            QFile.moveToTrash(path)
        else:
            os.remove(path)
    except OSError:
        pass
    # Checked by the file, not by what the call returned: the shell can report
    # success for a file Word holds open and leave it where it was.
    if os.path.exists(path):
        QMessageBox.warning(
            parent, title, f"Could not remove {name}.\n"
            f"If it is open in {program}, close it and try again.")
        return False
    return True


class _Form(QListWidgetItem):
    """A form of the library, as a row of the list."""

    def __init__(self, row: rows.Row, path: str):
        super().__init__(row.title)
        self.row, self.path = row, path


class CreateFileDialog(kit.Window):
    def __init__(self, parent=None, request: str = ""):
        super().__init__("Create a file from a form", parent)
        self.resize(660, 600)
        self._templates: list[form_fill.Template] = []
        self._picked = ""

        self.inp_request = QPlainTextEdit(request)
        self.inp_request.setPlaceholderText(
            "e.g. Isolate HP heater 6 for repair\n"
            "     Cô lập bình gia nhiệt cao áp số 6 để sửa chữa")
        self.inp_request.setFixedHeight(76)
        self.inp_request.setTabChangesFocus(True)

        self.list = QListWidget()
        rows.dress(self.list)
        self.list.itemClicked.connect(self._on_pick)
        self.list.itemDoubleClicked.connect(lambda _item: self._on_ok())
        self.list.currentItemChanged.connect(lambda *_: self._update_hint())
        self._none = kit.label("No forms yet. Add a Word, Excel or PDF form of yours.", "3", wrap=True)
        self._none.setContentsMargins(20, 6, 20, 0)
        self._none.setAlignment(Qt.AlignTop)
        for shown in (self.list, self._none):
            shown.setContextMenuPolicy(Qt.CustomContextMenu)
            shown.customContextMenuRequested.connect(self._on_menu)
        self.lbl_hint = kit.label("", "3", wrap=True)

        sheet = kit.Card(margins=(0, 10, 0, 10), gap=6)
        sheet.col.addLayout(kit.line(
            kit.label("Form", "title"), kit.label("best match first", "3"), None,
            kit.button("Add form…", "plus", self._on_add, "Copy a Word, Excel or PDF form into your library", "quiet"),
            margins=(16, 0, 8, 0)))
        sheet.col.addWidget(self.list, 1)
        sheet.col.addWidget(self._none, 1)
        sheet.col.addWidget(kit.rule())
        sheet.col.addLayout(kit.line((self.lbl_hint, 1), margins=(16, 2, 16, 0)))
        ok = kit.button("Create", "file-plus", self._on_ok, kind="primary")
        ok.setDefault(True)
        self.col.addWidget(kit.label("What should the file contain?", "title"))
        self.col.addWidget(self.inp_request)
        self.col.addWidget(sheet, 1)
        self.col.addLayout(kit.line(None, kit.button("Cancel", slot=self.reject), ok))

        self._timer = QTimer(self, singleShot=True, interval=250, timeout=self._refresh)
        self.inp_request.textChanged.connect(self._timer.start)

        self._reload()
        self.inp_request.setFocus()

    # ── the list ──

    def _reload(self) -> None:
        try:
            self._templates = form_fill.list_templates()
        except OSError as exc:
            self._templates = []
            QMessageBox.warning(self, "Forms", f"Could not read the form library:\n{exc}")
        self._refresh()

    def _refresh(self) -> None:
        ranked = form_fill.rank(self._templates, self.inp_request.toPlainText())
        best, select = ranked[0][0] if ranked else 0, None
        self.list.blockSignals(True)
        self.list.clear()
        for score, t in ranked:
            item = _Form(rows.Row(os.path.splitext(t.name)[0], t.desc, *_KIND[t.kind],
                                  badge="best match" if score == best > 0 else "",
                                  side=os.path.splitext(t.name)[1][1:].upper()), t.path)
            item.setToolTip(f"{t.path}\nRight-click: edit keywords, show in folder, remove.")
            self.list.addItem(item)
            if t.name == self._picked or (select is None and not self._picked):
                select = item
        self.list.setCurrentItem(select or self.list.item(0))
        self.list.blockSignals(False)
        self.list.setVisible(bool(ranked))
        self._none.setVisible(not ranked)
        self._update_hint()

    def _on_pick(self, item: _Form) -> None:
        self._picked = os.path.basename(item.path)

    def _selected(self) -> str:
        item = self.list.currentItem()
        return item.path if item is not None else ""

    def _update_hint(self) -> None:
        path = self._selected()
        kind = form_fill.kind_of(path) if path else ""
        self.lbl_hint.setText(
            (_KIND_HINT[kind] + "\n" if kind in _KIND_HINT else "") + _COMMON_HINT)

    # ── the library ──

    def _on_add(self) -> None:
        src, _ = QFileDialog.getOpenFileName(self, "Add a form", "", form_fill.FILE_FILTER)
        if not src:
            return
        if not form_fill.kind_of(src):
            QMessageBox.information(
                self, "Add a form",
                "Only Word (.docx), Excel (.xlsx, .xlsm) and PDF forms can be used.\n"
                "Save an older .doc or .xls form in the new format first.")
            return
        first = " ".join(form_fill.head_text(src, 90).split()[:12])
        desc, ok = QInputDialog.getText(
            self, "Keywords for the form", _KEYWORDS_PROMPT.format("this form"),
            text=first)
        if not ok:
            return
        try:
            dest = form_fill.add_template(src, desc)
        except OSError as exc:
            QMessageBox.warning(self, "Add a form", f"Could not copy the form:\n{exc}")
            return
        self._picked = os.path.basename(dest)
        self._reload()

    def _on_menu(self, pos) -> None:
        item = self.list.itemAt(pos)
        path = item.path if item is not None else ""
        menu = QMenu(self)

        def act(picture: str, words: str):
            return menu.addAction(icons.icon(picture), words)

        if path:
            # The form the menu is for is the one picked, as a left click picks it.
            self.list.setCurrentItem(item)
            self._picked = os.path.basename(path)
            actions = {act("square-pen", "Edit keywords…"): self._on_keywords,
                       act("folder-open", "Show in folder"): self._show_in_folder}
            menu.addSeparator()
            actions[act("trash-2", "Remove from library…")] = self._on_remove
        else:
            # Below the forms, or with none yet: the folder, to copy forms into.
            actions = {act("folder-open", "Open the forms folder"): self._show_in_folder}
        chosen = menu.exec(QCursor.pos())
        if chosen in actions:
            actions[chosen](path)

    def _on_keywords(self, path: str) -> None:
        name = os.path.basename(path)
        current = next((t.desc for t in self._templates if t.name == name), "")
        desc, ok = QInputDialog.getText(
            self, "Keywords for the form", _KEYWORDS_PROMPT.format(name), text=current)
        if not ok:
            return
        try:
            form_fill.set_description(name, desc)
        except OSError as exc:
            QMessageBox.warning(self, "Keywords for the form", f"Could not save:\n{exc}")
            return
        self._picked = name
        self._reload()

    def _show_in_folder(self, path: str) -> None:
        show_in_folder(path, form_fill.templates_dir())

    def _on_remove(self, path: str) -> None:
        if not remove_file(self, path, "Remove a form", "your forms", "Word or Excel"):
            return
        name = os.path.basename(path)
        form_fill.forget(name)
        if self._picked == name:
            self._picked = ""
        self._reload()

    # ── result ──

    def _on_ok(self) -> None:
        if not self.inp_request.toPlainText().strip():
            QMessageBox.information(self, "Create File", "Say what the file should contain.")
            self.inp_request.setFocus()
            return
        if not self._selected():
            QMessageBox.information(self, "Create File", "Add a form first.")
            return
        self.accept()

    def values(self) -> tuple[str, str]:
        """(what the file should contain, the form's path)."""
        return " ".join(self.inp_request.toPlainText().split()), self._selected()
