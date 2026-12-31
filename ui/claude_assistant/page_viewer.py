"""ui/claude_assistant/page_viewer.py -- the page an answer cites, with the place framed.

Clicking a citation in the chat, or "Show page" beside a diagnosis's evidence,
opens this window (ui/page_window.py) on the page it names and frames in red the
words it rests on (core/cited_place.py finds them).
"""
from __future__ import annotations

import os

from PySide6.QtWidgets import QComboBox

from core import cited_place, hit_preview
from ui.claude_assistant.citations import Cite, DocFile
from ui.page_window import QUIET, WARN, Look, PageWindow

_OCR_NOTE = ("not framed: this page was read by OCR, where only KKS tags keep their place")
_LOST_NOTE = "not framed: the words cited were not found on this page"


class PageViewer(PageWindow):
    BACK = "Cited page", "Back to the page the answer cites"

    def __init__(self, parent=None):
        super().__init__(parent)
        self._db, self._base = "", ""
        self._files: list[DocFile] = []
        self._doc: DocFile | None = None
        self._cite: Cite | None = None
        self._which = QComboBox()                # the document's files, when several
        self._which.setMinimumWidth(180)
        self._which.activated.connect(self._on_file)
        self._bar.insertWidget(self._bar.indexOf(self._btn_back) + 1, self._which, 1)
        self._note.linkActivated.connect(lambda _href: self._load(self._files[0]))

    def show_cite(self, db: str, base: str, files: list[DocFile], file: DocFile,
                  cite: Cite) -> None:
        """Open on a citation. files are all the document's, for the list; file
        the one the citation means."""
        self._db, self._base, self._cite = db, base, cite
        self._files = [f for f in files if cited_place.is_pdf(f.name)] or [file]
        self._which.clear()
        for f in self._files:
            self._which.addItem(self._label(f))
        self._which.setVisible(len(self._files) > 1)
        self._load(file)
        self.bring_up()

    def _label(self, f: DocFile) -> str:
        """The file's name, with its folder when another of the list has the same."""
        twin = sum(o.name.lower() == f.name.lower() for o in self._files) > 1
        folder = os.path.basename(os.path.dirname(f.path)) if twin else ""
        return (f.name + (f"   in {folder}" if folder else "")
                + ("   (superseded)" if f.latest is False else ""))

    def _file(self) -> str:
        path = self._doc.path if self._doc else ""
        return path if os.path.isabs(path) or not self._base else os.path.join(self._base, path)

    def _load(self, doc: DocFile) -> None:
        self._doc = doc
        if doc in self._files:
            self._which.setCurrentIndex(self._files.index(doc))
        rev = f" Rev {doc.revision}" if doc.revision else ""
        self.setWindowTitle(f"{self._cite.code}{rev}")
        db, path, cite = self._db, self._file(), self._cite

        def find() -> Look:
            place = cited_place.find(db, doc.id, path, cite.page, cite.words, cite.tags)
            return Look(path, [hit_preview.Spot(place.page, place.rects, bool(place.rects))],
                        about=place)

        self._open_on(find)

    def _on_file(self, index: int) -> None:
        if 0 <= index < len(self._files) and self._files[index] is not self._doc:
            self._load(self._files[index])

    def _say(self) -> None:
        old, place = self._doc.latest is False, self._look.about
        parts = []
        if old:
            now = self._files[0]
            parts.append(f"<b>Superseded revision {self._doc.revision}.</b>"
                         + (f" The current one is {now.revision or 'another file'}: "
                            '<a href="current">open it</a>.' if now.latest else ""))
        framed = place.rects and place.page == self._page
        if place.page == self._page:
            if place.what == "words":
                if place.cited and place.cited != place.page:
                    parts.append(f"The answer says p. {place.cited}; its words stand on "
                                 f"p. {place.page}, framed.")
                else:
                    parts.append("Framed: the words the answer cites.")
            elif place.what == "tags":
                parts.append("Framed: the tags named in the answer.")
            elif self._cite.words or self._cite.tags:
                parts.append(f"Page {place.page}, "
                             + (_OCR_NOTE if place.ocr else _LOST_NOTE) + ".")
            elif not self._cite.page:
                parts.append("The answer names no page of this document.")
        self._tell(" ".join(parts), WARN if old or parts and not framed else QUIET)
