"""
ui/notebooklm_tab.py — the NotebookLM tab: the notebooks of the user's Google account, asked from here.

The list of them is at the left (ui/notebook_list.py), beside it the conversation with the one that
is open, or with several that are ticked (ui/notebook_talk.py), and at the right, when asked for,
the sources of the notebook and its Studio (ui/notebook_side.py). This is where the three are put
together, and what is no business of one of them is done: signing in, the language NotebookLM
writes in, making, merging and deleting notebooks, and adding files, also for the other tabs.
"""
from __future__ import annotations

import asyncio
import os
from datetime import datetime
from itertools import islice
from urllib.parse import urlsplit

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QActionGroup
from PySide6.QtWidgets import QFileDialog, QInputDialog, QMenu, QMessageBox, QSplitter, QVBoxLayout, QWidget

from ui import kit, notebook_list
from ui.notebook_list import Book, NotebookCard, count
from ui.notebook_side import SideCard
from ui.notebook_talk import NotebookTalk
from ui.notebooklm_window import (SOURCES, AddSourceWorker, BatchAddSourceWorker, CreateNotebookWorker, DeleteNotebookWorker,
                                  GetLanguageWorker, ListNotebooksWorker, ListSourcesWorker, LoginWorker, MergeNotebooksWorker,
                                  PageFindWorker, RenameNotebookWorker, SetLanguageWorker, TempChatWorker, _load_source_map,
                                  _lookup_source_path, _upsert_source_map, is_auth_error, is_nlm_logged_in, run)

# How it stands with the account: what is said of it, in which ink, and the button after it.
_STATES = {
    "in": ("signed in", "3", "Switch account"),
    "out": ("not signed in", "amber", "Log in"),
    "expired": ("the sign-in has expired", "amber", "Log in"),
    "browser": ("Sign in to Google in the browser, then", "amber", "Save login"),
    "saving": ("saving the login…", "3", ""),
}
_LANGUAGES = {"en": "English", "vi": "Tiếng Việt", "ko": "한국어", "ja": "日本語"}
_NAMES = 12                                     # of a long list of files a message names so many


def _names(files: list) -> str:
    more = f"\n  … and {len(files) - _NAMES} more" if len(files) > _NAMES else ""
    return "\n".join(f"  • {os.path.basename(name)}" for name in files[:_NAMES]) + more


def _notebook_with(path: str) -> str:
    """The id of a notebook this file was added to from here, by its path or its name; "" when there is none."""
    known = [entry for entry in _load_source_map().values() if entry.get("notebooks") and path
             and os.path.basename(entry.get("path", "")) == os.path.basename(path)]
    known.sort(key=lambda entry: entry["path"] != path)
    return known[0]["notebooks"][0] if known else ""


class NotebookLMWidget(QWidget):
    open_preview = Signal(str)                  # show this PDF
    goto_page = Signal(int)                     # and turn to this page of it, counted from 0
    mind_map = Signal(str)                      # have one made of this PDF
    mind_map_online = Signal(str, str, str)     # have one made in a notebook: its id, the source's id, its title
    show_map = Signal(str, str, str)            # show this one: its page, its title, the id of its notebook

    def __init__(self):
        super().__init__()
        self._books: list[Book] = []            # what a question goes to: the notebook that is open, or all ticked
        self._page = ""                         # the page of the side card that is open: "sources", "studio"
        self._state = ""                        # a key of _STATES
        self._login: LoginWorker | None = None
        self._files: list = []                  # waiting to be added: (notebook, path, whether with Vision AI)
        self._added: list = []                  # those that were, (notebook, path, why not or "")
        self._temporary: list[str] = []         # ids of the notebooks made to ask about one file

        self._build_ui()
        self._on_picked([])
        if is_nlm_logged_in():
            self._on_signed_in()
        else:
            self._say_state("out")
            self._list.can_make(False)
            self._list.say("Log in with your Google account to see your notebooks here.", "Log in", self._log_in)

    # ── What it is made of ───────────────────────────────────────────────
    def _build_ui(self) -> None:
        self._list = NotebookCard()
        self._list.picked.connect(self._on_picked)
        self._list.new_asked.connect(self._new)
        self._list.folder_asked.connect(self._upload_folder)
        self._list.refresh_asked.connect(self._load)
        self._list.rename_asked.connect(self._rename)
        self._list.delete_asked.connect(self._delete)

        self._talk = NotebookTalk()
        self._talk.open_source.connect(self._open_source)

        self._side = SideCard()
        self._side.hide()
        self._talk.note_saved.connect(self._side.studio.changed)
        sources = self._side.sources
        sources.files_asked.connect(lambda paths: self._add(self._books[0], paths))
        sources.counted.connect(self._on_counted)
        sources.mind_map.connect(self.mind_map)
        sources.mind_map_online.connect(self.mind_map_online)
        self._side.studio.show_map.connect(self.show_map)

        self._beside = QSplitter(Qt.Horizontal)
        self._beside.setHandleWidth(kit.GAP)
        self._beside.setChildrenCollapsible(False)
        self._beside.addWidget(self._talk)
        self._beside.addWidget(self._side)
        self._beside.setStretchFactor(0, 1)

        right = QWidget()
        col = QVBoxLayout(right)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(kit.GAP - kit.Card.EDGE)
        col.addLayout(self._build_header())
        col.addWidget(self._beside, 1)

        splitter = kit.FoldSplitter(share=0.2, least=270, most=360)
        splitter.addWidget(self._list)
        splitter.addWidget(right)
        splitter.setCollapsible(1, False)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.addWidget(splitter)

    def _build_header(self):
        """What is asked, at the left, and what there is to see of it; the account at the right."""
        self._name, self._several = kit.Elided(), kit.Elided()
        self._name.setProperty("ink", "title")
        self._several.setProperty("ink", "3")
        self._pages = {
            "sources": kit.button("Sources", "file-text", lambda: self._turn("sources"),
                                  "The documents it answers from: see them, add some, take some out", "quiet", checkable=True),
            "studio": kit.button("Studio", "presentation", lambda: self._turn("studio"),
                                 "Have a mind map, a report, slides… made of them; the notes of the notebook", "quiet", checkable=True),
        }
        self._btn_merge = kit.button("Merge…", "combine", self._merge, "Make one new notebook of the files of these")

        self._language = kit.Pill("globe")
        self._language.setToolTip("What NotebookLM writes in. It counts for all your notebooks.")
        menu, group = QMenu(self), QActionGroup(self)
        self._spoken = {}
        for code, name in _LANGUAGES.items():
            action = self._spoken[code] = group.addAction(name)
            action.setCheckable(True)
            action.triggered.connect(lambda _checked=False, code=code: self._set_language(code))
            menu.addAction(action)
        self._language.setMenu(menu)
        self._on_language("en")

        self._who = kit.Elided()
        self._account = {
            "Log in": kit.button("Log in", "log-in", self._log_in, "Sign in to Google in a browser window", "primary"),
            "Switch account": kit.button("Switch account", "log-in", self._log_in, "Sign in again, or with another Google account"),
            "Save login": kit.button("Save login", "check", self._save_login,
                                     "Click it once the browser shows your notebooks", "primary"),
        }
        edge = kit.Card.EDGE
        return kit.line(self._name, self._several, *self._pages.values(), self._btn_merge, None, self._language, self._who,
                        *self._account.values(), gap=8, margins=(edge + 4, edge, edge, 0))

    def restyle(self) -> None:
        self._talk.restyle()

    def _box(self, title: str):
        """Say what went wrong in a box."""
        return lambda why: QMessageBox.critical(self, title, why)

    # ── Signing in ───────────────────────────────────────────────────────
    def _say_state(self, state: str) -> None:
        self._state = state
        words, ink, act = _STATES[state]
        self._who.setText(words)
        self._who.setToolTip("")
        kit.set_ink(self._who, ink)
        for name, button in self._account.items():
            button.setVisible(name == act)

    def _on_signed_in(self) -> None:
        self._say_state("in")
        self._list.can_make(True)
        self._load()
        run(GetLanguageWorker(), done=self._on_language)

    def _log_in(self) -> None:
        before = self._state
        self._say_state("browser")
        self._login = run(LoginWorker(), done=self._on_signed_in, needs_action=self._on_google_asks,
                          error=lambda why: (self._say_state(before), self._box("Log in")(why)))

    def _save_login(self) -> None:
        self._say_state("saving")
        self._login.confirm()

    def _on_google_asks(self, url: str) -> None:
        """Google shows a page of its own in the browser, not NotebookLM: a step that is still to be done."""
        self._say_state("browser")
        where = urlsplit(url)
        QMessageBox.information(
            self, "Log in", f"Google opened a page of its own instead of NotebookLM:\n\n{where.netloc}{where.path}\n\n"
            "Finish what it asks in the browser window (signing in, or verifying the account, for example with a selfie) "
            "until your notebooks show, then click Save login again.\n\n"
            "If that step cannot be done in this window, do it in your Google account on another device, then click "
            "Save login again. Closing the browser cancels the login.")

    # ── The language ─────────────────────────────────────────────────────
    @property
    def language(self) -> str:
        """The code of what NotebookLM writes in, for whoever has something made by it."""
        return self._side.studio.language

    def _on_language(self, code: str) -> None:
        self._side.studio.language = code or "en"
        self._language.say(_LANGUAGES.get(self.language, self.language))
        self._language.setEnabled(True)
        for known, action in self._spoken.items():
            action.setChecked(known == self.language)

    def _set_language(self, code: str) -> None:
        before = self.language
        self._language.setEnabled(False)
        run(SetLanguageWorker(code), done=self._on_language,
            error=lambda why: (self._on_language(before), self._box("Language")(why)))

    # ── The notebooks ────────────────────────────────────────────────────
    def _load(self) -> None:
        if not self._list.books():
            self._list.say("Loading your notebooks…")
        run(ListNotebooksWorker(), done=lambda listed: self._show([Book.of(notebook) for notebook in listed]), error=self._on_no_list)

    def _show(self, books: list) -> None:
        self._list.show_books(books)
        self._on_picked(self._list.asked())

    def _on_no_list(self, why: str) -> None:
        if is_auth_error(why):
            self._say_state("expired")
            self._who.setToolTip(why)
            self._list.can_make(False)
            self._list.say("Your sign-in to NotebookLM has expired.", "Log in", self._log_in)
        else:
            self._list.say(f"Your notebooks could not be read: {why}", "Try again", self._load)

    def _on_picked(self, ids: list) -> None:
        """Another notebook was opened, or others are ticked: show what belongs to them."""
        self._books = books = [self._list.book(book_id) for book_id in ids]
        one = books[0] if len(books) == 1 else None
        self._name.setText(one.title if one else f"{len(books)} notebooks" if books else "")
        self._name.setToolTip("\n".join(book.title for book in books))
        self._several.setText(", ".join(book.title for book in books) if len(books) > 1 else "")
        self._btn_merge.setVisible(len(books) > 1)
        self._pages["sources"].setText(f"Sources  {one.sources}" if one else "Sources")
        self._talk.show_books(books, "Open a notebook in the list, or tick several to ask them together." if self._list.books() else "")
        self._side.show_book(one)
        self._show_side()

    def _on_counted(self, book_id: str, sources: int) -> None:
        book = self._list.book(book_id)
        if book is not None and book.sources != sources:
            self._list.put(book._replace(sources=sources))
            self._on_picked(self._list.asked())

    def _turn(self, page: str) -> None:
        """One of the two buttons was clicked: open its page, or close the one that is open."""
        self._page = "" if page == self._page else page
        self._show_side()

    def _show_side(self) -> None:
        """The side card belongs to one notebook: it gives way while several are asked."""
        one = len(self._books) == 1
        for page, button in self._pages.items():
            button.setVisible(one)
            button.setChecked(page == self._page)
        if not one or not self._page:
            return self._side.hide()
        self._side.turn_to(self._page)
        if self._side.isHidden():
            wide = self._beside.width()
            self._side.show()
            self._beside.setSizes([int(wide * 0.64), int(wide * 0.36)])

    def _new(self) -> None:
        title, ok = QInputDialog.getText(self, "New notebook", "Its name:")
        if ok and title.strip():
            run(CreateNotebookWorker(title.strip()), done=self._on_new, error=self._box("New notebook"))

    def _on_new(self, notebook) -> None:
        """Open it at its sources: it has none yet."""
        self._page = "sources"
        self._list.add(Book.of(notebook))
        self._list.open(notebook.id)

    def _rename(self, book_id: str) -> None:
        book = self._list.book(book_id)
        title, ok = QInputDialog.getText(self, "Rename the notebook", "Its new name:", text=book.title)
        if ok and title.strip() not in ("", book.title):
            run(RenameNotebookWorker(book_id, title.strip()), error=self._box("Rename the notebook"),
                done=lambda named: (self._list.put(book._replace(title=named)), self._on_picked(self._list.asked())))

    def _delete(self, book_id: str) -> None:
        book = self._list.book(book_id)
        if QMessageBox.question(self, "Delete the notebook", f"Delete “{book.title}” with its {count(book.sources)}?\n"
                                "This cannot be undone.", QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes:
            run(DeleteNotebookWorker(book_id), done=lambda: self._on_deleted(book_id), error=self._box("Delete the notebook"))

    def _on_deleted(self, book_id: str) -> None:
        self._talk.forget(book_id)
        self._show([book for book in self._list.books() if book.id != book_id])

    def _on_made(self, book_id: str, title: str) -> None:
        """An upload or a merge has made this one, and goes on filling it."""
        now = datetime.now().astimezone()
        self._list.add(Book(book_id, title, 0, now, now))

    def _merge(self) -> None:
        names = [book.title for book in self._books]
        title, ok = QInputDialog.getText(self, "Merge notebooks", "Name of the new notebook. It gets the text of all their files:",
                                         text=" + ".join(names[:3]) + " + …" * (len(names) > 3))
        if not ok or not title.strip():
            return
        self._btn_merge.setEnabled(False)
        run(MergeNotebooksWorker({book.id: book.title for book in self._books}, title.strip()),
            progress=lambda what: self._list.progress("merge", what), notebook_created=self._on_made,
            done=lambda files, parts: (self._load(), QMessageBox.information(
                self, "Merge notebooks", f"“{title.strip()}” is there, made of {files} files, in {parts} part{'s' if parts > 1 else ''}.")),
            error=self._box("Merge notebooks"),
            finished=lambda: (self._list.progress("merge"), self._btn_merge.setEnabled(True)))

    # ── Adding files ─────────────────────────────────────────────────────
    def add_files(self, paths: list) -> None:
        """Ask for a notebook, and add these files to it."""
        if notebook_list.signed_in(self) and (paths := self._taken(paths)):
            words = f"Add {os.path.basename(paths[0]) if len(paths) == 1 else f'{len(paths)} files'} to which notebook?"
            book_id = notebook_list.pick(self, words, self._list.books() or None)
            if book_id:
                self._add(self._list.book(book_id) or Book(book_id, "the notebook"), paths)

    def _taken(self, paths: list) -> list:
        """Those of the files that NotebookLM takes; says which it does not."""
        good = [path for path in paths if path.lower().endswith(SOURCES)]
        if len(good) < len(paths):
            QMessageBox.warning(self, "NotebookLM", f"NotebookLM takes only {' '.join(SOURCES)}. Left out:\n\n"
                                + _names([path for path in paths if path not in good]))
        return good

    def _add(self, book: Book, paths: list) -> None:
        """Add files to a notebook, those that it has not got."""
        vision = self._side.sources.chk_vision.isChecked()

        def add(sources: list) -> None:
            there = {(source.title or "").strip().casefold() for source in sources}
            new = [path for path in paths if os.path.basename(path).casefold() not in there]
            if len(new) < len(paths):
                QMessageBox.information(self, "Add files", f"Already in “{book.title}”, so left out:\n\n"
                                        + _names([path for path in paths if path not in new]))
            idle = not self._files
            self._files += [(book, path, vision) for path in new]
            if new and idle:
                self._add_next()
        run(ListSourcesWorker(book.id), done=add, error=lambda _why: add([]))

    def _add_next(self) -> None:
        """Add the first of the files that wait; one after another, and at the end say how it went."""
        if not self._files:
            return self._on_all_added()
        book, path, vision = self._files[0]
        said = []
        self._list.progress("files", f"Adding {os.path.basename(path)} to {book.title}{', with Vision AI' if vision else ''}…",
                            len(self._added), len(self._added) + len(self._files))

        def ended() -> None:
            self._added.append((book, path, said[0] if said else ""))
            del self._files[0]
            if not any(other.id == book.id for other, _path, _vision in self._files):
                self._side.sources.changed(book.id)
            self._add_next()
        run(AddSourceWorker(book.id, path, use_vision=vision), error=lambda why: said.append(why), finished=ended)

    def _on_all_added(self) -> None:
        added, self._added = self._added, []
        failed = [f"{os.path.basename(path)}: {why}" for _book, path, why in added if why]
        books = {book.title for book, _path, why in added if not why}
        self._list.progress("files")
        self._load()
        if books:
            n = len(added) - len(failed)
            kit.say(self.window(), f"{n} file{'s' if n > 1 else ''} added to {', '.join(books)}", 8000)
        if failed:
            QMessageBox.warning(self, "Add files", "Not added:\n\n" + _names(failed))

    def _upload_folder(self) -> None:
        """Make new notebooks of all the documents in a folder."""
        folder = QFileDialog.getExistingDirectory(self, "Upload a folder")
        if not folder:
            return
        yes_no, name, size = QMessageBox.Yes | QMessageBox.No, os.path.basename(folder), BatchAddSourceWorker.BATCH_SIZE
        deep = any(entry.is_dir() for entry in os.scandir(folder)) and QMessageBox.question(
            self, "Upload a folder", f"“{name}” has folders in it. Take their files too?", yes_no, QMessageBox.No) == QMessageBox.Yes
        files = [os.path.join(at, file) for at, _below, found in islice(os.walk(folder), None if deep else 1)
                 for file in sorted(found) if os.path.splitext(file)[1].lower() in BatchAddSourceWorker.SUPPORTED]
        if not files:
            QMessageBox.information(self, "Upload a folder", f"“{name}” has no file that NotebookLM takes:\n"
                                    + " ".join(sorted(BatchAddSourceWorker.SUPPORTED)))
            return
        parts = [f"  • {name}{f' (Part {i // size + 1})' if i else ''}: {len(files[i:i + size])} files" for i in range(0, len(files), size)]
        if QMessageBox.question(self, "Upload a folder", f"{len(files)} files go to {len(parts)} new notebook{'s' if len(parts) > 1 else ''}:\n\n"
                                + "\n".join(parts) + "\n\nThose that were uploaded before are left out. Upload them now?",
                                yes_no, QMessageBox.Yes) != QMessageBox.Yes:
            return
        failed = []
        self._list.progress("folder", f"Uploading {name}…")
        run(BatchAddSourceWorker(name, files), notebook_created=self._on_made,
            progress=lambda n, total, file, title: self._list.progress("folder", f"{file}, to {title}", n, total),
            relogin_status=lambda what: self._list.progress("folder", what),
            file_error=lambda file, why: failed.append(f"{file}: {why}"),
            done=lambda good, _bad, before: self._on_folder(name, good, before, failed),
            finished=lambda: self._list.progress("folder"))

    def _on_folder(self, name: str, good: int, before: int, failed: list) -> None:
        self._load()
        said = [f"{good} files of “{name}” were uploaded."] + [f"{before} had been uploaded before."] * bool(before)
        QMessageBox.information(self, "Upload a folder", "\n".join(said) + ("\n\nNot uploaded:\n\n" + _names(failed) if failed else ""))

    # ── Asked for by the other tabs ──────────────────────────────────────
    def ask_about_file(self, path: str) -> None:
        """Make a notebook of this one file and open it. It is deleted when the app closes."""
        if not notebook_list.signed_in(self) or not self._taken([path]):
            return
        self._list.progress(path, f"Uploading {os.path.basename(path)}, to ask about it…")
        run(TempChatWorker(path), done=self._on_temporary, error=self._box("NotebookLM"), finished=lambda: self._list.progress(path))

    def _on_temporary(self, book_id: str, title: str) -> None:
        self._temporary.append(book_id)
        now = datetime.now().astimezone()
        self._list.add(Book(book_id, title, 1, now, now))
        self._list.open(book_id)
        self._talk.input.setFocus()
        kit.say(self._talk.chat, "Ask about the file. Its notebook is deleted when the app closes.", 6000)

    def delete_temporary(self) -> None:
        """The app closes."""
        if not self._temporary:
            return
        from notebooklm import NotebookLMClient

        async def delete() -> None:
            async with await NotebookLMClient.from_storage() as client:
                await asyncio.gather(*map(client.notebooks.delete, self._temporary), return_exceptions=True)
        try:
            asyncio.run(delete())
        except Exception:                       # no network: they stay, as notebooks named "[Chat] …"
            pass

    def ask_about_node(self, node: str, path: str, book_id: str) -> None:
        """Ask about a node of a mind map, in the notebook `book_id` it was made in or one that has the
        file at `path`; where neither is known, in the one that is open."""
        book = self._list.book(book_id or _notebook_with(path))
        if book is not None:
            self._list.open(book.id)
        if self._books:
            self._talk.ask(f'Explain "{node}" in detail based on the document.')
        else:
            QMessageBox.information(self, "NotebookLM", "No notebook is known to have this file. Open the one to ask, and click the node again.")

    def _open_source(self, title: str, passage: str, book_id: str) -> None:
        """Open a document that an answer cites, a PDF at the passage."""
        path = _lookup_source_path(title)
        if path is None:
            if QMessageBox.question(self, "NotebookLM", f"Where “{title}” is on this PC is not known. Choose its file now?",
                                    QMessageBox.Yes | QMessageBox.No) != QMessageBox.Yes:
                return
            path, _ = QFileDialog.getOpenFileName(self, f"Choose the file of {title}")
            if not path:
                return
            _upsert_source_map(title, path, book_id)
        if not path.lower().endswith(".pdf"):
            return os.startfile(path)
        self.open_preview.emit(path)            # at once; the page is looked for meanwhile
        if passage.strip():
            run(PageFindWorker(path, passage), found=self.goto_page)
