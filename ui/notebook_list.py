"""
ui/notebook_list.py — the notebooks of the Google account: the list at the left of the NotebookLM
tab (NotebookCard), and the window that asks for one of them (pick).

A click on a notebook opens it. A click on its picture ticks it: a question then goes to all
that are ticked, and several can be merged.
"""
from __future__ import annotations

import re
from datetime import date, datetime
from typing import NamedTuple

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QLineEdit, QMenu, QMessageBox, QProgressBar, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget

from core.obsidian_note import slugify
from ui import icons, kit, rows, ui_state
from ui.notebooklm_window import ListNotebooksWorker, is_nlm_logged_in, run

_ORDERS = {"seen": "Last opened", "title": "Name", "made": "Newest"}
_ORDER_KEY = "notebooks_sort"

# What a notebook is about, by its title in plain small letters ("13-fire-protection-hvac-cranes"):
# the picture and the colour of the first line that fits.
_SUBJECTS = [(re.compile(words), look) for words, *look in (
    (r"fire-protection|\bhvac|crane|safety|hazard|\ban-toan", "shield", "#c2453a"),
    (r"flue-gas|\b(esp|fgd|ash)\b", "wind", "#7c8798"),
    (r"\bcoal|\bfuel", "truck", "#a05a1d"),
    (r"boiler|firing|furnace|burner|\blo-hoi\b", "flame", "#c58208"),
    (r"turbine|generator|rotor", "cog", "#1e6fd0"),
    (r"switchyard|transformer|power|cable|lighting|electric|\bdien\b", "zap", "#c58208"),
    (r"\bi-c\b|\bdcs\b|instrument|control", "cpu", "#6d52cf"),
    (r"water|steam|cooling|chemi|\bnuoc\b", "droplets", "#2f86a8"),
    (r"auxiliary|pump|valve|\bbom\b", "wrench", "#566a80"),
    (r"civil|building|layout", "building", "#8b5f8f"),
    (r"commissioning|\btest", "flask", "#2d8c47"),
    (r"manual|training|procedure|course|\bquy-trinh\b|\bdao-tao\b", "book", "#bb3f7c"),
)]


class Book(NamedTuple):
    id: str
    title: str
    sources: int = 0
    seen: datetime | None = None                # when it was opened last, in this PC's time
    made: datetime | None = None

    @classmethod
    def of(cls, notebook) -> Book:
        """From what the library tells of one."""
        seen, made = (when and when.astimezone() for when in (notebook.last_viewed_at, notebook.created_at))
        return cls(notebook.id, notebook.title or "Untitled", notebook.sources_count or 0, seen, made)


def look(title: str) -> tuple:
    """The picture of a notebook and its colour."""
    plain = slugify(title, 200)
    return tuple(next((look for words, look in _SUBJECTS if words.search(plain)), ("notebook", "accent")))


def count(sources: int) -> str:
    return f"{sources} source{'' if sources == 1 else 's'}"


def signed_in(parent) -> bool:
    """Whether there is an account to ask; says what to do when there is none."""
    if is_nlm_logged_in():
        return True
    QMessageBox.warning(parent, "Not logged in", "Log in to NotebookLM first: open the NotebookLM tab and click Log in.")
    return False


def _order() -> tuple:
    """(how the list is ordered, whether backwards), as it was left."""
    key, backwards = (ui_state.get(_ORDER_KEY) or ["seen", False])[:2]
    return key if key in _ORDERS else "seen", bool(backwards)


# ── The rows ─────────────────────────────────────────────────────────────────

class _Item(QTreeWidgetItem):
    def __init__(self, book: Book, when: datetime | None):
        super().__init__([book.title])
        self.book, today = book, date.today()
        end = "" if when is None else f"{when:%H:%M}" if when.date() == today else rows.day(when, today)
        self.row = rows.Row(book.title, count(book.sources), *look(book.title), side="\n" + end)
        self.setToolTip(0, "\n".join(filter(None, (
            book.title, book.seen and f"Last opened {book.seen:%d-%m-%Y %H:%M}", book.made and f"Made {book.made:%d-%m-%Y}"))))


class _Tree(QTreeWidget):
    def __init__(self):
        super().__init__()
        rows.dress(self)

    def items(self) -> list:
        return [self.topLevelItem(i) for i in range(self.topLevelItemCount())]

    def find(self, book_id: str) -> _Item | None:
        return next((item for item in self.items() if item.book.id == book_id), None)

    def fill(self, books: list, order: str, backwards: bool) -> None:
        """`books` come as Google lists them, the one opened last first."""
        if order == "title":
            books = sorted(books, key=lambda book: rows.natural(book.title))
        elif order == "made":
            books = sorted(books, key=lambda book: book.made.timestamp() if book.made else 0, reverse=True)
        self.clear()
        self.addTopLevelItems([_Item(book, book.made if order == "made" else book.seen)
                               for book in (reversed(books) if backwards else books)])

    def narrow(self, words: str) -> None:
        """Show only those with all these words in their titles."""
        for item in self.items():
            item.setHidden(not all(word in item.book.title.casefold() for word in words.casefold().split()))


class _Find(QLineEdit):
    """Narrows the list under it. Down goes into the list, and Enter takes its first row."""

    def __init__(self, tree: _Tree):
        super().__init__()
        self._tree = tree
        self.setPlaceholderText("Find a notebook")
        self.addAction(icons.icon("search", "ink3"), QLineEdit.LeadingPosition)
        self.setClearButtonEnabled(True)
        self.textChanged.connect(tree.narrow)

    def keyPressEvent(self, event):
        first = next((item for item in self._tree.items() if not item.isHidden()), None)
        if event.key() == Qt.Key_Down and first is not None:
            self._tree.setFocus()
            self._tree.setCurrentItem(first)
        elif event.key() in (Qt.Key_Return, Qt.Key_Enter):
            if first is not None:
                self._tree.itemActivated.emit(first, 0)
        else:
            super().keyPressEvent(event)


# ── The card ─────────────────────────────────────────────────────────────────

class NotebookCard(kit.Card):
    picked = Signal(list)                       # the ids of those asked from now on: the one opened, or all ticked
    new_asked = Signal()
    folder_asked = Signal()
    refresh_asked = Signal()
    rename_asked = Signal(str)
    delete_asked = Signal(str)

    def __init__(self):
        super().__init__(margins=(0, 14, 0, 8), gap=10)
        self._books: list[Book] = []
        self._opened = ""                       # the notebook on the screen, or the last one before several were ticked
        self._only_ticked = False               # the click that is going on was on a picture

        self._btn_new = kit.button("New notebook", "plus", self.new_asked.emit, kind="primary")
        self._tree = _Tree()
        self._tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self._tree.customContextMenuRequested.connect(self._menu)
        self._tree.itemPressed.connect(self._on_press)
        self._tree.itemChanged.connect(self._on_tick)
        self._tree.itemClicked.connect(self._on_click)
        self._tree.itemActivated.connect(lambda item, _column: self.open(item.book.id))
        for key, asked in ((Qt.Key_F2, self.rename_asked), (Qt.Key_Delete, self.delete_asked)):
            QShortcut(QKeySequence(key), self._tree, context=Qt.WidgetShortcut, activated=lambda asked=asked: self._ask_of_marked(asked))
        self._find = _Find(self._tree)
        self._find.textChanged.connect(lambda _words: self._all.count())
        for widget in (self._btn_new, self._find):
            self.col.addLayout(kit.line(widget, margins=(16, 0, 16, 0)))

        self._all = rows.TickAll(self._tree, "notebook")
        self._all.setToolTip("Tick them all. A question goes to every notebook that is ticked;\n"
                             "a click on the picture of one ticks it.")
        self._all.changed.connect(self._on_tick)
        self._sort = kit.SortButton(_ORDERS, *_order())
        self._sort.changed.connect(self._on_order)
        self.col.addLayout(kit.line(self._all, None, self._sort, gap=2, margins=(25, 0, 10, 0)))
        self.col.addWidget(self._tree, 1)

        self._nothing = kit.label("", "3", wrap=True)
        self._act, self._call = kit.button("", slot=lambda: self._call()), None
        self._instead = QWidget()               # what stands there when there is no list
        inside = QVBoxLayout(self._instead)
        inside.setContentsMargins(20, 6, 20, 0)
        inside.setSpacing(12)
        inside.addWidget(self._nothing)
        inside.addLayout(kit.line(self._act, None))
        inside.addStretch(1)
        self.col.addWidget(self._instead, 1)

        self._works: dict[str, tuple] = {}      # what is under way: (what it is doing, how many are done, of how many)
        self._doing, self._bar = kit.Elided(), QProgressBar()
        self._doing.setProperty("ink", "2")
        self._bar.setTextVisible(False)
        self._bar.setFixedHeight(12)
        for widget in (self._doing, self._bar):
            self.col.addLayout(kit.line((widget, 1), margins=(20, 0, 20, 0)))
        self._btn_folder = kit.button("Upload a folder…", "folder-plus", self.folder_asked.emit,
                                      "Make new notebooks of all the documents in a folder, 100 in each", "quiet")
        self._btn_refresh = kit.button("", "refresh-cw", self.refresh_asked.emit, "Read the list anew", "quiet")
        self.col.addLayout(kit.line(self._btn_folder, None, self._btn_refresh, margins=(10, 0, 10, 0)))
        self.progress()
        self.say("")

    # ── What it shows ────────────────────────────────────────────────────
    def show_books(self, books: list) -> None:
        self._books = books
        if not books:
            return self.say("No notebooks yet. Make one here, and add documents to it.")
        self.say("")
        self._fill()

    def add(self, book: Book) -> None:
        """One that has just been made."""
        self.show_books([book, *(other for other in self._books if other.id != book.id)])

    def put(self, book: Book) -> None:
        """One of them has another name, or more sources."""
        self.show_books([book if other.id == book.id else other for other in self._books])

    def say(self, why: str, act: str = "", call=None) -> None:
        """Why there is no list, and a button that does something about it; without words the list is there."""
        for part in (self._tree, self._all, self._sort, self._find):
            part.setVisible(not why)
        self._instead.setVisible(bool(why))
        self._nothing.setText(why)
        self._act.setText(act)
        self._act.setVisible(bool(act))
        self._call = call

    def can_make(self, on: bool) -> None:
        """Notebooks can only be made in an account."""
        for part in (self._btn_new, self._btn_folder, self._btn_refresh):
            part.setEnabled(on)

    def progress(self, work: str = "", what: str = "", done: int = 0, total: int = 0) -> None:
        """What a `work` -- an upload, a merge -- is doing; without a total the bar only says that it
        goes on, and without words it is over. Of several, the one that spoke last is shown."""
        self._works.pop(work, None)
        if what:
            self._works[work] = what, done, total
        what, done, total = next(reversed(self._works.values()), ("", 0, 0))
        for part in (self._doing, self._bar):
            part.setVisible(bool(what))
        for part in (self._btn_folder, self._btn_refresh):
            part.setVisible(not what)
        self._doing.setText(what)
        self._doing.setToolTip(what)
        self._bar.setRange(0, total)
        self._bar.setValue(done)

    def _fill(self) -> None:
        """Write the rows anew; the ticks, the marked row and the place in the list stay."""
        ticked, at = self._ticked(), self._tree.verticalScrollBar().value()
        self._tree.blockSignals(True)
        self._tree.fill(self._books, self._sort.key, self._sort.backwards)
        for item in self._tree.items():
            item.setCheckState(0, Qt.Checked if item.book.id in ticked else Qt.Unchecked)
        self._tree.narrow(self._find.text())
        self._tree.blockSignals(False)
        self._all.count()
        self._mark()
        self._tree.doItemsLayout()
        self._tree.verticalScrollBar().setValue(at)

    def _on_order(self, order: str, backwards: bool) -> None:
        ui_state.put(_ORDER_KEY, [order, backwards])
        self._fill()
        self._tree.scrollToTop()

    # ── Which are asked ──────────────────────────────────────────────────
    def book(self, book_id: str) -> Book | None:
        return next((book for book in self._books if book.id == book_id), None)

    def books(self) -> list[Book]:
        return self._books

    def asked(self) -> list[str]:
        """The ids of those a question goes to: all that are ticked, or the one opened."""
        return self._ticked() or [self._opened] * (self.book(self._opened) is not None)

    def _ticked(self) -> list[str]:
        return [item.book.id for item in self._all.ticked()]

    def open(self, book_id: str) -> None:
        """Show this one, and take the ticks off."""
        self._opened = book_id
        self._tree.blockSignals(True)
        for item in self._all.ticked():
            item.setCheckState(0, Qt.Unchecked)
        self._tree.blockSignals(False)
        self._all.count()
        self._mark()
        self.picked.emit(self.asked())

    def _on_press(self, _item, _column) -> None:
        self._only_ticked = False

    def _on_tick(self, *_what) -> None:
        self._only_ticked = True
        ticked = self._ticked()
        if len(ticked) == 1:                    # one that is ticked is as one opened
            self._opened = ticked[0]
        self._mark()
        self.picked.emit(self.asked())

    def _on_click(self, item, _column) -> None:
        if not self._only_ticked:               # a click on the picture has done its work already
            self.open(item.book.id)

    def _mark(self) -> None:
        """Mark the row of the notebook on the screen; several that are asked together have their ticks."""
        item = self._tree.find(self._opened) if len(self._ticked()) < 2 else None
        self._tree.setCurrentItem(item)
        if item is None:
            self._tree.clearSelection()

    def _ask_of_marked(self, asked) -> None:
        """A key was pressed that is for the row the keyboard is on."""
        if (item := self._tree.currentItem()) is not None:
            asked.emit(item.book.id)

    def _menu(self, at) -> None:
        item = self._tree.itemAt(at)
        if item is None:
            return
        self._mark()                            # the click has moved it
        book, menu = item.book, QMenu(self)
        menu.addAction(icons.icon("message-circle"), "Open").triggered.connect(lambda: self.open(book.id))
        menu.addAction(icons.icon("square-pen"), "Rename…").triggered.connect(lambda: self.rename_asked.emit(book.id))
        menu.addAction(icons.icon("trash-2"), "Delete…").triggered.connect(lambda: self.delete_asked.emit(book.id))
        menu.exec(self._tree.viewport().mapToGlobal(at))


# ── The window that asks for one ─────────────────────────────────────────────

class _Picker(kit.Window):
    def __init__(self, parent, words: str, books: list | None):
        super().__init__("NotebookLM", parent, large=False)
        self.resize(460, 580)
        self.chosen = ""
        self._tree = _Tree()
        self._tree.itemActivated.connect(lambda item, _column: self._take(item))
        self._tree.currentItemChanged.connect(lambda item, _before: self._ok.setEnabled(item is not None))
        self._find = _Find(self._tree)
        self._nothing = kit.label("Loading your notebooks…", "3", wrap=True)
        self._nothing.setContentsMargins(20, 6, 20, 0)
        self._nothing.setAlignment(Qt.AlignTop)
        self._ok = kit.button("Choose", slot=lambda: self._take(self._tree.currentItem()), kind="primary")
        self._ok.setEnabled(False)

        sheet = kit.Card(margins=(0, 12, 0, 8), gap=8)
        sheet.col.addLayout(kit.line(self._find, margins=(14, 0, 14, 0)))
        sheet.col.addWidget(self._tree, 1)
        sheet.col.addWidget(self._nothing, 1)
        self._tree.hide()
        self.col.addWidget(kit.label(words, wrap=True))
        self.col.addWidget(sheet, 1)
        self.col.addLayout(kit.line(None, kit.button("Cancel", slot=self.reject), self._ok))
        if books is None:
            run(ListNotebooksWorker(), done=self._on_listed, error=self._on_error)
        else:
            self._show(books)
        self._find.setFocus()

    def _on_listed(self, listed: list) -> None:
        self._show([Book.of(notebook) for notebook in listed])

    def _on_error(self, why: str) -> None:
        self._nothing.setText(f"The notebooks could not be read: {why}")

    def _show(self, books: list) -> None:
        if not books:
            return self._nothing.setText("No notebooks yet. Make one in the NotebookLM tab.")
        self._nothing.hide()
        self._tree.show()
        self._tree.fill(books, *_order())
        self._tree.narrow(self._find.text())

    def _take(self, item: _Item | None) -> None:
        if item is not None:
            self.chosen = item.book.id
            self.accept()


def pick(parent, words: str, books: list | None = None) -> str:
    """Ask for one of the notebooks, by `words`: its id, or "" for none. Without `books` they are read
    from Google first."""
    window = _Picker(parent, words, books)
    window.exec()
    window.deleteLater()
    return window.chosen
