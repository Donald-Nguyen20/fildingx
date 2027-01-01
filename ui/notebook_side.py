"""
ui/notebook_side.py — beside a conversation in the NotebookLM tab: what the notebook answers from,
and what Google makes of it.

SideCard has the two pages. Sources: the documents of the notebook; a tick says which of them
the Studio works from. Studio: a mind map, a report, slides... made of them, and the notes. What
is being made goes on when another notebook is opened, and is told of when it is done.
"""
from __future__ import annotations

import csv
import json
import os
import time
from datetime import date

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import (QCheckBox, QFileDialog, QGridLayout, QInputDialog, QMenu, QMessageBox, QSizePolicy, QStackedWidget,
                               QToolButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from ui import icons, kit, mind_map, rows
from ui.claude_assistant.chat_render import clock, markdown_to_html
from ui.notebook_list import Book, count
from ui.notebook_talk import open_in_excel
from ui.notebooklm_window import (SOURCES, ConvertNoteToSourceWorker, DeleteSourceWorker, GenerateArtifactWorker,
                                  ListArtifactsWorker, ListNotesWorker, ListSourcesWorker, NlmCall, OpenArtifactWorker,
                                  _lookup_source_path, run)
from ui.paper import Marked

# What a source is: its picture, the colour of it, its name.
_SOURCES = {
    "pdf": ("file-text", "#c2453a", "PDF"),
    "docx": ("file-text", "#1e6fd0", "Word"),
    "google_docs": ("file-text", "#1e6fd0", "Google Docs"),
    "powerpoint": ("presentation", "#a05a1d", "PowerPoint"),
    "google_slides": ("presentation", "#a05a1d", "Google Slides"),
    "excel": ("sheet", "#2d8c47", "Excel"),
    "google_spreadsheet": ("sheet", "#2d8c47", "Google Sheets"),
    "csv": ("sheet", "#2d8c47", "CSV"),
    "markdown": ("file-text", "#566a80", "Markdown"),
    "pasted_text": ("clipboard-list", "#566a80", "Text"),
    "web_page": ("globe", "#2f86a8", "Web page"),
    "youtube": ("play", "#c2453a", "YouTube"),
    "image": ("image", "#8b5f8f", "Picture"),
}
# What the Studio makes, those on a button first.
_MADE = {
    "mind_map": ("network", "#6d52cf", "Mind map"),
    "briefing_doc": ("file-text", "#1e6fd0", "Briefing"),
    "study_guide": ("book", "#2d8c47", "Study guide"),
    "flashcards": ("layers", "#c58208", "Flashcards"),
    "quiz": ("help", "#bb3f7c", "Quiz"),
    "data_table": ("sheet", "#0d8a86", "Data table"),
    "infographic": ("image", "#8b5f8f", "Infographic"),
    "slide_deck": ("presentation", "#a05a1d", "Slides"),
    "audio": ("headphones", "#2f86a8", "Audio"),
    "report": ("file-text", "#1e6fd0", "Report"),
    "blog_post": ("square-pen", "#566a80", "Blog post"),
    "video": ("play", "#c2453a", "Video"),
}
_BUTTONS = list(_MADE)[:9]
_ALONE = ("mind_map", "audio")              # made without asking how


def _kind(thing) -> str:
    """The kind the library gives a source or an item of the Studio, as a word."""
    kind = getattr(thing, "kind", None)
    return str(getattr(kind, "value", kind) or "unknown")


def _look(kinds: dict, kind: str) -> tuple:
    return kinds.get(kind) or ("file", "#566a80", kind.replace("_", " ").capitalize())


def _badge(thing) -> str:
    """What is not as it should be with it: it is still being worked on, or it failed."""
    return "failed" if getattr(thing, "is_failed", False) or getattr(thing, "is_error", False) else \
        "in the making" if getattr(thing, "is_processing", False) else ""


# ── The windows that show something ──────────────────────────────────────────

def _window(parent, title: str, inside: QWidget, *buttons) -> kit.Window:
    window = kit.Window(title, parent)
    window.setAttribute(Qt.WA_DeleteOnClose)
    window.resize(840, 680)
    card = kit.Card(margins=(6, 6, 6, 6))
    card.col.addWidget(inside)
    window.col.addWidget(card, 1)
    window.col.addLayout(kit.line(*buttons, None, kit.button("Close", slot=window.close)))
    window.show()
    return window


def _text(words: str, markdown: bool = False) -> Marked:
    shown = Marked()
    shown.document().setDocumentMargin(16)
    if markdown:
        shown.setHtml(markdown_to_html(words))
    else:
        shown.setPlainText(words)
    return shown


def _show_html(parent, title: str, html: str) -> None:
    """A quiz or flashcards: a page with a script of its own."""
    web = QWebEngineView()
    web.setHtml(html)
    _window(parent, title, web)


# ── A page of the card ───────────────────────────────────────────────────────

class _Item(QTreeWidgetItem):
    """A row of either page; `of` is what the library told of it, none for a heading."""

    def __init__(self, row: rows.Row, of=None):
        super().__init__([row.title])
        self.row, self.of = row, of
        self.setToolTip(0, row.title)
        if of is None:
            self.setFlags(Qt.NoItemFlags)


class _Page(QWidget):
    """A list that is read when it is first seen, and again for another notebook."""

    def __init__(self):
        super().__init__()
        self.book: Book | None = None
        self._read = ""                         # the id of the notebook whose list is here, or on its way
        self._tree = QTreeWidget()
        rows.dress(self._tree)
        self._tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self._tree.customContextMenuRequested.connect(self._on_menu)
        self._tree.itemActivated.connect(lambda item, _column: self._open(item))
        self._nothing = kit.label("", "3", wrap=True)
        self._nothing.setContentsMargins(20, 6, 20, 0)
        self._nothing.setAlignment(Qt.AlignTop)
        self._refresh = kit.button("", "refresh-cw", self.load, "Read the list anew", "quiet")
        self.col = QVBoxLayout(self)
        self.col.setContentsMargins(0, 0, 0, 0)
        self.col.setSpacing(10)

    def _add_list(self) -> None:
        self.col.addWidget(self._tree, 1)
        self.col.addWidget(self._nothing, 1)
        self._say("")

    def show_book(self, book: Book | None) -> None:
        self.book = book
        if book is None or book.id != self._read:
            self._tree.clear()
            self._read = ""
        if self.isVisible():
            self._load_once()

    def showEvent(self, event):
        super().showEvent(event)
        self._load_once()

    def _load_once(self) -> None:
        if self.book is not None and self._read != self.book.id:
            self.load()

    def load(self) -> None:
        """Read the list of the notebook that is open."""
        if self.book is not None:
            self._read = self.book.id
            if not self._tree.topLevelItemCount():
                self._say("Loading…")
            self._ask(self.book)

    def changed(self, book_id: str) -> None:
        """Something was added to this notebook or taken out of it: read its list anew, now or when
        it is next seen."""
        if book_id == self._read:
            self._read = ""
            if self.isVisible():
                self._load_once()

    def _hear(self, book: Book, show):
        """`show` for what comes of a question about `book`, unless another notebook is open by then."""
        return lambda *said: show(*said) if self.book is not None and self.book.id == book.id else None

    def _say(self, why: str) -> None:
        """Why there is no list; without words it is there."""
        self._tree.setVisible(not why)
        self._nothing.setVisible(bool(why))
        self._nothing.setText(why)

    def _on_error(self, why: str) -> None:
        self._tree.clear()
        self._read = ""                         # it is asked for again when the page is next opened
        self._say(f"It could not be read: {why}")

    def _on_menu(self, at) -> None:
        item = self._tree.itemAt(at)
        if item is not None and item.of is not None:
            menu = QMenu(self)
            for sign, words, call in self._choices(item):
                menu.addAction(icons.icon(sign), words).triggered.connect(lambda _checked=False, call=call: call())
            menu.exec(self._tree.viewport().mapToGlobal(at))

    def _sure(self, title: str, of: str) -> bool:
        return QMessageBox.question(self, f"Delete a {of}", f"Delete “{title}” from this notebook?\nThis cannot be undone.",
                                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes

    def _box(self, title: str):
        """Say what went wrong in a box."""
        return lambda why: QMessageBox.critical(self, title, why)


# ── The sources ──────────────────────────────────────────────────────────────

class Sources(_Page):
    files_asked = Signal(list)                  # these files are to be added
    counted = Signal(str, int)                  # the notebook of this id has so many
    ticked = Signal()                           # what the Studio works from is another choice now
    mind_map = Signal(str)                      # to be made of this file on this PC
    mind_map_online = Signal(str, str, str)     # to be made by Google: notebook, source, its title

    def __init__(self):
        super().__init__()
        self._left_out: dict[str, set] = {}     # the sources whose tick was taken off, by notebook
        self._folder = ""                       # of the last file added

        self._btn_add = kit.button("Add files…", "file-plus", self._add)
        self.chk_vision = QCheckBox("Vision AI")
        self.chk_vision.setToolTip("Use Vision AI to understand logic in technical diagrams (FBD, P&ID, wiring…).\n"
                                   "Requires an API key (Groq/Gemini/OpenRouter) and Internet. Only applies to PDFs.")
        self.col.addLayout(kit.line(self._btn_add, self.chk_vision, None, self._refresh, gap=12, margins=(16, 0, 10, 0)))
        self._all = rows.TickAll(self._tree, "source")
        self._all.setToolTip("The Studio works from the sources that are ticked. A question always goes to all.")
        self._all.changed.connect(self._on_tick)
        self._tree.itemChanged.connect(self._on_tick)
        self.col.addLayout(kit.line(self._all, None, margins=(25, 0, 16, 0)))
        self._add_list()

    def _ask(self, book: Book) -> None:
        run(ListSourcesWorker(book.id), done=self._hear(book, self._show), error=self._hear(book, self._on_error))

    def _show(self, sources: list) -> None:
        out, at = self._left_out.get(self.book.id, set()), self._tree.verticalScrollBar().value()
        self._tree.blockSignals(True)
        self._tree.clear()
        for source in sorted(sources, key=lambda source: rows.natural(source.title or "")):
            sign, tint, kind = _look(_SOURCES, _kind(source))
            under = " · ".join(filter(None, (kind, f"{source.word_count:,} words" if source.word_count else "")))
            item = _Item(rows.Row(source.title or "Untitled", under, sign, tint, badge=_badge(source)), source)
            item.setCheckState(0, Qt.Unchecked if source.id in out else Qt.Checked)
            self._tree.addTopLevelItem(item)
        self._tree.blockSignals(False)
        self._all.count()
        self._say("" if sources else "No sources yet. Add files here.")
        self._tree.doItemsLayout()
        self._tree.verticalScrollBar().setValue(at)
        self.counted.emit(self.book.id, len(sources))
        self.ticked.emit()

    def _on_tick(self, *_what) -> None:
        self._left_out[self.book.id] = {item.of.id for item in self._items() if item.checkState(0) == Qt.Unchecked}
        self.ticked.emit()

    def _items(self) -> list:
        return [self._tree.topLevelItem(i) for i in range(self._tree.topLevelItemCount())]

    def chosen(self) -> list:
        """The ids of the sources that are ticked; none when it is all of them, or not one."""
        items = self._items()
        ticked = [item.of.id for item in items if item.checkState(0) == Qt.Checked]
        return ticked if len(ticked) < len(items) else []

    # ── What is done with one ────────────────────────────────────────────
    def _choices(self, item: _Item) -> list:
        return [("file-text", "Show its text", lambda: self._open(item)),
                ("network", "Mind map", lambda: self._map(item.of)),
                ("trash-2", "Delete…", lambda: self._delete(item.of))]

    def _open(self, item: _Item) -> None:
        """Its text as Google has read it."""
        book, source = self.book, item.of
        kit.say(self, f"Reading {source.title}…")
        run(NlmCall(lambda client: client.sources.get_fulltext(book.id, source.id)), error=self._box("NotebookLM"),
            done=lambda text: _window(self, source.title, _text(text.content or ""),
                                      kit.label(f"{text.char_count or len(text.content or ''):,} letters, as NotebookLM has read it", "3")))

    def _map(self, source) -> None:
        """Of a PDF that is known on this PC the map is kept with the file."""
        path = _lookup_source_path(source.title or "") or ""
        if path.lower().endswith(".pdf"):
            self.mind_map.emit(path)
        else:
            self.mind_map_online.emit(self.book.id, source.id, source.title)

    def _delete(self, source) -> None:
        if self._sure(source.title, "source"):
            book_id = self.book.id
            run(DeleteSourceWorker(book_id, source.id), done=lambda: self.changed(book_id), error=self._box("Delete a source"))

    def _add(self) -> None:
        kinds = " ".join(f"*{kind}" for kind in SOURCES)
        found, _ = QFileDialog.getOpenFileNames(self, f"Add files to {self.book.title}", self._folder, f"Documents ({kinds})")
        if found:
            self._folder = os.path.dirname(found[0])
            self.files_asked.emit(found)


# ── The Studio ───────────────────────────────────────────────────────────────

class Studio(_Page):
    show_map = Signal(str, str, str)            # a mind map: its page, its title, the id of its notebook
    new_source = Signal(str)                    # a note was made a source of the notebook of this id

    def __init__(self, sources: Sources):
        super().__init__()
        self._sources, self.language = sources, "en"
        self._making: dict[str, tuple] = {}     # (what is being made, since when), by notebook
        self._waiting = ""                      # the item to open once it is in the list
        self._listed: dict = {}                 # what has come of the two lists that are shown as one

        self._of = kit.label("", "2")
        sources.ticked.connect(self._say_of)
        self.col.addLayout(kit.line((self._of, 1), self._refresh, margins=(20, 0, 10, 0)))
        grid = QGridLayout()
        grid.setSpacing(8)
        grid.setContentsMargins(16, 0, 16, 0)
        self._buttons = []
        for i, kind in enumerate(_BUTTONS):
            sign, tint, name = _MADE[kind]
            button = QToolButton()
            button.setText(name)
            button.setIcon(icons.icon(sign, tint))
            button.setToolButtonStyle(Qt.ToolButtonTextUnderIcon)
            button.setIconSize(QSize(20, 20))
            button.setCursor(Qt.PointingHandCursor)
            button.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
            button.setMinimumHeight(58)
            button.clicked.connect(lambda _checked=False, kind=kind: self._make(kind))
            grid.addWidget(button, i // 3, i % 3)
            self._buttons.append(button)
        self.col.addLayout(grid)
        self._pulse, self._doing = kit.Pulse(), kit.label("", "2", wrap=True)
        self.col.addLayout(kit.line(self._pulse, (self._doing, 1), gap=4, margins=(14, 0, 16, 0)))
        self._add_list()
        self._tick = QTimer(self, interval=1000, timeout=self._say_doing)
        self._say_doing()

    def show_book(self, book: Book | None) -> None:
        super().show_book(book)
        self._waiting = ""
        self._say_of()
        self._say_doing()

    def _say_of(self) -> None:
        """What the next thing is made of."""
        if self.book is not None:
            some = len(self._sources.chosen())
            self._of.setText(f"Make of {some} ticked sources" if some > 1 else "Make of the one ticked source" if some else
                             f"Make of all {count(self.book.sources)}" if self.book.sources > 1 else "Make of its sources")

    # ── The lists: what was made, and the notes ──────────────────────────
    def _ask(self, book: Book) -> None:
        self._listed = {}
        run(ListArtifactsWorker(book.id), done=self._hear(book, lambda made: self._show("made", made)),
            error=self._hear(book, self._on_error))
        run(ListNotesWorker(book.id), done=self._hear(book, lambda notes: self._show("notes", notes)),
            error=self._hear(book, self._on_error))

    def _show(self, which: str, listed: list) -> None:
        self._listed[which] = listed
        if len(self._listed) < 2:
            return
        made, notes, today = self._listed["made"], self._listed["notes"], date.today()
        self._tree.clear()
        for heading, listed in (("Made in the Studio", made), ("Notes", notes)):
            if listed:
                self._tree.addTopLevelItem(_Item(rows.Row(heading, heading=True)))
            for thing in listed:
                sign, tint, kind = ("sticky-note", "#c58208", "Note") if listed is notes else _look(_MADE, _kind(thing))
                when = rows.day(thing.created_at.astimezone().date(), today) if getattr(thing, "created_at", None) else ""
                self._tree.addTopLevelItem(_Item(
                    rows.Row(thing.title or kind, " · ".join(filter(None, (kind, when))), sign, tint, badge=_badge(thing)), thing))
        self._say("" if made or notes else "Nothing made of this notebook yet, and no notes.")
        waited = next((item for item in self._items() if item.of.id == self._waiting), None) if self._waiting else None
        self._waiting = ""
        if waited is not None:
            self._open(waited)

    def _items(self) -> list:
        items = (self._tree.topLevelItem(i) for i in range(self._tree.topLevelItemCount()))
        return [item for item in items if item.of is not None]

    def _is_note(self, item: _Item) -> bool:
        return any(item.of is note for note in self._listed["notes"])

    def _choices(self, item: _Item) -> list:
        thing, book = item.of, self.book
        if self._is_note(item):
            return [("file-text", "Open", lambda: self._open(item)),
                    ("file-plus", "Make it a source", lambda: self._with_words(thing, lambda note: self._to_source(book, note))),
                    ("trash-2", "Delete…", lambda: self._delete(thing, "note", book))]
        return [("folder-open", "Open", lambda: self._open(item)),
                ("trash-2", "Delete…", lambda: self._delete(thing, "Studio item", book))]

    def _delete(self, thing, of: str, book: Book) -> bool:
        if not self._sure(thing.title, of):
            return False
        run(NlmCall(lambda client: (client.notes if of == "note" else client.artifacts).delete(book.id, thing.id)),
            done=lambda _done: self.changed(book.id), error=self._box(f"Delete a {of}"))
        return True

    # ── Opening one ──────────────────────────────────────────────────────
    def _open(self, item: _Item) -> None:
        if item.of is None:
            return
        book, thing, kind = self.book, item.of, _kind(item.of)
        if self._is_note(item):
            return self._with_words(thing, lambda note: self._show_note(book, note))
        if _badge(thing) == "in the making":
            return kit.say(self, "It is still in the making.")
        kit.say(self, f"Opening {thing.title}…", 60_000)
        run(OpenArtifactWorker(book.id, thing.id, kind), done=lambda what, data: self._opened(book, thing.title, what, data),
            error=lambda why: self._not_opened(kind, why))

    def _opened(self, book: Book, title: str, what: str, data: str) -> None:
        kit.say(self, f"{title} is open")
        if what in ("file_path", "image_path"):
            os.startfile(data)
        elif what == "csv_path":
            with open(data, encoding="utf-8", newline="") as f:
                open_in_excel([list(csv.reader(f))])
        elif what == "report_md":
            _window(self, title, _text(data, markdown=True))
        elif what == "html_view":
            _show_html(self, title, data)
        elif what == "mind_map_saved":
            self.show_map.emit(mind_map.page(json.loads(data)), title, book.id)

    def _not_opened(self, kind: str, why: str) -> None:
        kit.say(self, "It could not be opened")
        if kind == "infographic":
            why = ("The picture could not be downloaded. It may still be processing on Google's servers: try again in a moment, "
                   f"or look at it on notebooklm.google.com.\n\n({why})")
        QMessageBox.warning(self, _look(_MADE, kind)[2], why)

    def _with_words(self, note, call) -> None:
        """`call` with a note that has its words: the list does not always bring them."""
        if note.content:
            return call(note)
        book = self.book
        run(NlmCall(lambda client: client.notes.get(book.id, note.id)), error=self._box("Note"),
            done=lambda whole: call(whole) if whole is not None else self._box("Note")("It is no longer in the notebook."))

    def _show_note(self, book: Book, note) -> None:
        def delete():
            if self._delete(note, "note", book):
                window.close()
        window = _window(self, note.title or "Note", _text(note.content or ""),
                         kit.button("Make it a source", "file-plus", lambda: self._to_source(book, note)),
                         kit.button("Delete…", "trash-2", delete, kind="danger"))

    def _to_source(self, book: Book, note) -> None:
        kit.say(self, "Making the note a source…", 60_000)
        run(ConvertNoteToSourceWorker(book.id, note.id, note.title, note.content),
            done=lambda _source: (kit.say(self, "The note is a source now"), self.new_source.emit(book.id)),
            error=self._box("Make it a source"))

    # ── Making one ───────────────────────────────────────────────────────
    def _make(self, kind: str) -> None:
        name, book, how = _MADE[kind][2], self.book, ""
        if kind not in _ALONE:
            how, ok = QInputDialog.getText(self, name, "What it should be about, or how it should be written (may stay empty):")
            if not ok:
                return
        self._making[book.id] = name, time.monotonic()
        self._say_doing()
        run(GenerateArtifactWorker(book.id, kind, lang=self.language, instructions=how.strip(), source_ids=self._sources.chosen()),
            done=lambda made: self._made(book, name, made), error=lambda why: self._not_made(book, name, why))

    def _made(self, book: Book, name: str, made: str) -> None:
        """It is there: open it, unless another notebook is open by now."""
        self._making.pop(book.id, None)
        self._say_doing()
        if self.book is not None and self.book.id == book.id:
            self._waiting = made
            self.load()
        else:
            kit.say(self, f"{book.title}: {name} is ready, in its Studio")

    def _not_made(self, book: Book, name: str, why: str) -> None:
        self._making.pop(book.id, None)
        self._say_doing()
        self._box(f"{name} of {book.title}")(why)

    def _say_doing(self) -> None:
        name, since = self._making.get(self.book.id, ("", 0)) if self.book else ("", 0)
        for part in (self._pulse, self._doing):
            part.setVisible(bool(name))
        for button in self._buttons:
            button.setEnabled(self.book is not None and not name)
        if name:
            self._doing.setText(f"Making: {name}…  {clock(time.monotonic() - since)}\nThis takes minutes; you can go on asking.")
            self._tick.start()
        else:
            self._tick.stop()


class SideCard(kit.Card):
    """The two pages, one of them at a time."""

    def __init__(self):
        super().__init__(margins=(0, 14, 0, 8), gap=10)
        self.sources = Sources()
        self.studio = Studio(self.sources)
        self.studio.new_source.connect(self.sources.changed)
        self._stack = QStackedWidget()
        for page in (self.sources, self.studio):
            self._stack.addWidget(page)
        self.col.addWidget(self._stack)

    def show_book(self, book: Book | None) -> None:
        for page in (self.sources, self.studio):
            page.show_book(book)

    def turn_to(self, page: str) -> None:
        """`page` is "sources" or "studio"."""
        self._stack.setCurrentWidget(getattr(self, page))
