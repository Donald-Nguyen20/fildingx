"""ui/hit_viewer.py -- the page of a DB Search result, with what was searched framed.

A click on a result opens this window (ui/page_window.py) on the first place the keyword
stands (core/hit_preview.py finds them), and the arrows go through the others; so does a
value on the cards of the equipment, on the list or the data sheet it comes from.

Beside the page stand the KKS tags on it (core/page_tags.py): a click frames one there,
and the cards of the tab (ui/equipment_panel.py) show what the lists say about it.
"""
from __future__ import annotations

import html
import os
from typing import NamedTuple

from PySide6.QtCore import Signal

from core import hit_preview, kks, long_paths, page_tags, tag_data
from ui import themes
from ui.page_window import Look, PageWindow
from ui.paper import Marked, chip, muted

_LIST_WIDTH = 260


class Hit(NamedTuple):
    """What to open: a file of a database, and what to frame in it."""
    db: str
    path: str               # relative to the database's BASE_PATH
    query: str              # a KKS tag, or words
    pages: str = ""         # where it was found, e.g. "3, 7–8"; "" when unknown
    loose: bool = False     # every word of it is there, but not together
    page: int = 0           # the page to open at, 0 for the first with a place
    spots: tuple = ()       # its places, when they are known already
    unmarked: str = ""      # why nothing can be framed, when that is known already
    superseded: str | None = None   # its revision, "" for one unknown, when there is a later one


def _at_page(spots: list, page: int) -> tuple:
    """(spots, index of the first on page): an unmarked one, the page as it is, goes first
    when none is on it."""
    at = next((i for i, s in enumerate(spots) if s.page == page), None)
    if at is None:
        return [hit_preview.Spot(page, (), False)] + list(spots), 0
    return spots, at


class HitViewer(PageWindow):
    tag_clicked = Signal(str)
    WIDTH = PageWindow.WIDTH + _LIST_WIDTH
    FRAME_PX = 18           # a label is looked for, not a figure in a row that is to be seen whole

    def __init__(self, parent=None):
        super().__init__(parent)
        self._hit: Hit | None = None
        self._tags = Marked()                    # hidden when the page has none
        self._tags.anchorClicked.connect(self._on_tag)
        self._tags.hide()
        self._split.addWidget(self._tags)
        self._split.setStretchFactor(0, 1)
        self._split.setStretchFactor(1, 0)
        self._split.setSizes([PageWindow.WIDTH, _LIST_WIDTH])

    def show_hit(self, hit: Hit) -> None:
        """Turn to a hit, whether the window is open or not: bring_up() opens it."""
        if self._hit is None or self._hit[:2] != hit[:2]:
            self._tags.clear()                   # none is to be taken for one of the new page
        self._hit = hit
        self.setWindowTitle(os.path.basename(hit.path))

        def find() -> Look:
            path = hit_preview.absolute_path(hit.db, hit.path)
            if not path or not long_paths.exists(path):
                raise FileNotFoundError(f"there is no file at {path or hit.path}")
            spots, at = list(hit.spots) or hit_preview.locate(
                hit.db, path, hit.path, hit.query, hit.pages, hit.loose), 0
            if hit.page:
                spots, at = _at_page(spots, hit.page)
            return Look(path, spots, at)

        self._open_on(find)

    def _say(self) -> None:
        hit, here, parts = self._hit, self._here(), []
        old = hit.superseded is not None
        if old:
            parts.append(f"<b>Superseded revision{html.escape(' ' + hit.superseded).rstrip()}.</b> "
                         "The database holds a later one.")
        if here.page == self._page:
            query = html.escape(hit.query)
            if here.marked:
                parts.append(f"Framed: the words of “{query}”, not together." if hit.loose
                             else f"Framed: {query}")
            elif not hit.spots:                  # a data sheet need not name its tag
                parts.append(f"Page {here.page}, not framed: {self._why_not()}.")
        self._tell(" ".join(parts), "amber" if old or parts and not here.marked else "2")

    def _why_not(self) -> str:
        hit = self._hit
        if hit.unmarked:
            return hit.unmarked
        if not hit.pages:
            return "it matched the file name"
        if kks.search_globs(hit.query):
            return ("this tag was read by OCR and the database has no position for it; "
                    "rebuild it (with OCR drawings for drawings) to have it framed")
        return "this page's text was read by OCR, where only KKS tags keep their place"

    # ── the tags on the page ──────────────────────────────────────────────
    def _beside(self, look: Look, page: int):
        try:
            return page_tags.find(self._hit.db, self._hit.path, page)
        except Exception:                       # noqa: BLE001 -- the page is shown without
            return None

    def _show_beside(self, found) -> None:
        """The page's tags by what they are, the one framed marked."""
        self._tags.setVisible(bool(found and found.total))
        if not found or not found.total:
            return
        framed, c = tag_data.tag_of(self._hit.query), themes.now()
        parts = [f"<p style='margin:0'><span style='font-size:15px; font-weight:600'>{found.total} "
                 f"tag{'s' if found.total > 1 else ''} on this page</span><br>"
                 + muted("Click one to frame it here and to see what the lists say about it.") + "</p>"]
        for label, tags in found.groups:
            links = []
            for tag in tags:
                ink, ground = (c.on_accent, c.accent) if tag == framed else (c.accent, c.soft)
                links.append(chip("", ink, ground, f"<a href='tag:{tag}' style='text-decoration:none; color:{ink}'>{tag}</a>"))
            parts.append(f"<p style='margin:12px 0 4px 0; font-weight:600'>{html.escape(label)} {muted(len(tags))}</p>"
                         f"<p style='margin:0; line-height:150%'>{' '.join(links)}</p>")
        bar = self._tags.verticalScrollBar()
        where = bar.value()
        self._tags.setHtml("".join(parts))
        bar.setValue(where)

    def _on_tag(self, url) -> None:
        tag = url.toString().partition(":")[2]
        page = self._page
        self.show_hit(self._hit._replace(query=tag, pages=str(page), page=page, loose=False,
                                         spots=(), unmarked=""))
        self.tag_clicked.emit(tag)
