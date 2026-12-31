"""ui/page_window.py -- a page of a document in a window of its own, the place asked for framed.

Data Brain opens one on what an answer cites (ui/claude_assistant/page_viewer.py), DB
Search on where the keyword is (ui/hit_viewer.py). Each uses its one window again for the
next page, so checking one after another does not leave a pile of them behind, and the
window comes back where it was left.

The page is drawn whole and scrolled to the frame, not cropped to it: a set point is read
off its row, but whose row it is stands in the header above. A sheet too large to read at
the window's width opens at reading size on the frame. The view is in points, so the
frames stay put while Ctrl+wheel zooms; once the wheel stops, or the hand that drags the
page, the part in view is drawn again at the size it is shown, so a label on an A0 sheet
is as sharp as a line of a letter.
"""
from __future__ import annotations

import os
from functools import reduce
from typing import NamedTuple

from PySide6.QtCore import QPointF, QRectF, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QDialog, QGraphicsPixmapItem, QGraphicsScene, QGraphicsView, QHBoxLayout, QLabel,
    QMessageBox, QPushButton, QSplitter, QVBoxLayout,
)

from core import hit_preview

_WIDEST = 2.0           # an A4 page is not blown up past this to fill a wide window
_ROW_PX = 10            # height on screen a frame may shrink to for all of a row to be seen
_CLOSEST = 3.0          # px per point a page opens at, however small its print
_ZOOM = 1.2
_LEAST, _MOST = 0.1, 12.0
_REFINE_MS = 250        # after the wheel or the hand stops
_SLOW_MS = 300          # a page that takes longer is said to be on its way
_FRAME = QColor(220, 38, 38)

QUIET = "color: #475569;"
WARN = "color: #92400e; background: #fffbeb; padding: 4px 6px;"
_WAIT = "color: #64748b;"
_FAILED = "color: #b91c1c;"


class Look(NamedTuple):
    """What the window is on: a file, and the places in it to show."""
    path: str
    spots: list             # [hit_preview.Spot] in page order, never empty
    at: int = 0             # the one shown
    about: object = None    # what the finder knows besides, for the note


class _Job(QThread):
    """Work on a file, off the UI thread, one at a time: PyMuPDF does not take two. It is
    left undone when something else was asked for before its turn came."""
    done = Signal(int, object, str)             # seq, what it gave, what failed

    def __init__(self, seq: int, wanted, work):
        super().__init__()
        self._seq, self._wanted, self._work = seq, wanted, work

    def run(self):
        try:
            with hit_preview.FITZ_LOCK:
                if not self._wanted(self._seq):
                    return
                answer = self._work()
        except Exception as exc:                # noqa: BLE001 -- a damaged file, a DB in use
            self.done.emit(self._seq, None, str(exc) or type(exc).__name__)
        else:
            self.done.emit(self._seq, answer, "")


_RUNNING: set = set()       # held here so that closing a window ends no running thread


class _View(QGraphicsView):
    zoomed = Signal(float)
    turned = Signal(int)
    moved = Signal()                            # another part of the page is in view

    def __init__(self):
        super().__init__()
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setRenderHints(QPainter.RenderHint.SmoothPixmapTransform
                            | QPainter.RenderHint.Antialiasing)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)   # one width for all
        self.setStyleSheet("QGraphicsView { background: #e2e8f0; border: none; }")

    def wheelEvent(self, event):
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.zoomed.emit(_ZOOM ** (event.angleDelta().y() / 120))
            event.accept()
        else:
            super().wheelEvent(event)

    def keyPressEvent(self, event):
        step = {Qt.Key.Key_PageDown: 1, Qt.Key.Key_PageUp: -1}.get(event.key())
        if step:
            self.turned.emit(step)
        else:
            super().keyPressEvent(event)

    def scrollContentsBy(self, dx, dy):
        super().scrollContentsBy(dx, dy)
        self.moved.emit()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.moved.emit()


def _boxes(rects, size: tuple) -> list:
    """The frames round places on a page of this size, in points."""
    w, h = size
    return [QRectF(QPointF(x0 * w, y0 * h), QPointF(x1 * w, y1 * h)).adjusted(-3, -2, 3, 2)
            for x0, y0, x1, y1 in rects]


def _round(boxes: list) -> QRectF:
    """The one box round them all."""
    return reduce(QRectF.united, boxes)


def _fits(drawn: float, wanted: float) -> bool:
    """Whether a picture of so many pixels to a point will do at another scale: not once
    it is blurred, nor so much too fine that a drawing's thin lines break up."""
    return 0.67 <= wanted / drawn <= 1.1


def _put(item: QGraphicsPixmapItem, shown: hit_preview.Picture) -> float:
    """Lay a picture on the page where it belongs; its pixels to a point."""
    item.setPixmap(QPixmap.fromImage(
        QImage(shown.data, shown.w, shown.h, 3 * shown.w, QImage.Format.Format_RGB888)))
    x0, y0, x1, _y1 = shown.part
    item.setPos(x0, y0)
    item.setScale((x1 - x0) / shown.w)
    item.show()
    return shown.w / (x1 - x0)


class PageWindow(QDialog):
    """The window itself. Whose it is says what to find (_open_on), what is told of the
    page (_say), and may put a list beside it (_beside, _show_beside)."""
    WIDTH = 1200
    FRAME_PX = 11           # height on screen a frame needs for its line to be read
    BACK = "Found page", "Back to the page of the place found"

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
        self.setModal(False)
        self._seq = 0
        self._look: Look | None = None
        self._waiting = False                    # for a page asked for
        self._page, self._pages = 0, 0
        self._size = (1.0, 1.0)                  # of the page, in points
        self._drawn = 1.0                        # px per point of its picture
        self._part_drawn, self._part_at = 1.0, QRectF()     # the part drawn over it, or asked for

        self._refine = self._timer(_REFINE_MS, self._draw_part)
        self._slow = self._timer(_SLOW_MS, lambda: self._tell("Opening the page…", _WAIT))
        self._scene = QGraphicsScene(self)
        self._view = _View()
        self._view.setScene(self._scene)
        self._view.zoomed.connect(self._zoom)
        self._view.turned.connect(self._turn)
        self._view.moved.connect(self._refine.start)
        self._picture, self._part = QGraphicsPixmapItem(), QGraphicsPixmapItem()
        for item in (self._picture, self._part):        # the page; over it, what is in view
            item.setTransformationMode(Qt.TransformationMode.SmoothTransformation)
            self._scene.addItem(item)
        self._frames: list = []

        self._lbl_page, self._lbl_place = QLabel(), QLabel()
        self._btn_prev = self._button("◀", "Previous page (Page Up)", lambda: self._turn(-1), 34)
        self._btn_next = self._button("▶", "Next page (Page Down)", lambda: self._turn(1), 34)
        self._btn_before = self._button("◀", "Previous place (Shift+F3)", lambda: self._step(-1), 34)
        self._btn_after = self._button("▶", "Next place (F3)", lambda: self._step(1), 34)
        self._btn_before.setShortcut("Shift+F3")
        self._btn_after.setShortcut("F3")
        self._places = self._btn_before, self._lbl_place, self._btn_after
        self._btn_back = self._button(*self.BACK, self._to_place)
        hint = QLabel("Ctrl + wheel to zoom")
        hint.setStyleSheet("color: #64748b;")
        self._bar = QHBoxLayout()
        for w in (self._btn_prev, self._lbl_page, self._btn_next):
            self._bar.addWidget(w)
        self._bar.addSpacing(14)
        for w in (*self._places, self._btn_back):
            self._bar.addWidget(w)
            w.hide()
        self._bar.addStretch(0)
        self._bar.addWidget(hint)
        self._bar.addWidget(self._button("Open file", "Open the whole file in its own program",
                                         self._open_file))

        self._note = QLabel()
        self._note.setWordWrap(True)
        self._split = QSplitter()
        self._split.setChildrenCollapsible(False)
        self._split.addWidget(self._view)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.addLayout(self._bar)
        lay.addWidget(self._note)
        lay.addWidget(self._split, 1)

        screen = (parent.screen() if parent else QGuiApplication.primaryScreen())
        area = screen.availableGeometry()
        self.resize(min(self.WIDTH, int(area.width() * 0.9)), int(area.height() * 0.85))

    def _timer(self, ms: int, call) -> QTimer:
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.setInterval(ms)
        timer.timeout.connect(call)
        return timer

    def _button(self, text: str, tip: str, slot, width: int = 0) -> QPushButton:
        b = QPushButton(text)
        b.setToolTip(tip)
        b.setAutoDefault(False)
        if width:
            b.setFixedWidth(width)
        b.clicked.connect(lambda: slot())
        return b

    # ── whose window it is ────────────────────────────────────────────────
    def _file(self) -> str:
        """The file shown, on disk."""
        return self._look.path if self._look else ""

    def _say(self) -> None:
        """Tell of the page shown what the reader should know."""
        self._tell("")

    def _beside(self, look: Look, page: int):
        """What the list beside a page needs; called off the UI thread, with the page."""

    def _show_beside(self, given) -> None:
        """Fill the list beside the page with that."""

    # ── what to show ──────────────────────────────────────────────────────
    def bring_up(self) -> None:
        self.show()
        self.raise_()
        self.activateWindow()
        self._view.setFocus()

    def showEvent(self, event):
        super().showEvent(event)
        if self._look and not self._waiting and not event.spontaneous():
            self._lay_out()                      # opened while the window was hidden

    def hideEvent(self, event):
        super().hideEvent(event)
        # Qt puts a dialog back in the middle each time it is shown, unless it was moved
        # by the program: one the user has moved aside is to come back there.
        self.setAttribute(Qt.WidgetAttribute.WA_Moved)

    def _open_on(self, find) -> None:
        """Show the place that find() gives, a Look; it is called off the UI thread."""
        self._look = None
        self._ask(find)

    def _ask(self, find=None, page: int = 0) -> None:
        """Have a page drawn: this one, or else that of the place looked at."""
        self._refine.stop()
        self._slow.start()
        self._seq += 1
        self._waiting = True
        look, dpr = self._look, self.devicePixelRatioF()
        # A window not shown yet has not given the view its size.
        room = self._view.viewport().width() if self.isVisible() else self.width() - 24

        def work():
            on = find() if find else look
            spot = on.spots[on.at]
            rects = spot.rects if page in (0, spot.page) else ()
            shown = hit_preview.picture(on.path, page or spot.page,
                                        lambda size: self._opening(room, size, rects) * dpr)
            return on, shown, self._beside(on, shown.page)

        self._run(work, self._on_page)

    def _run(self, work, slot) -> None:
        job = _Job(self._seq, lambda seq: seq == self._seq, work)
        job.done.connect(slot)
        _RUNNING.add(job)
        job.finished.connect(lambda: _RUNNING.discard(job))
        job.start()

    def _on_page(self, seq: int, answer, failed: str) -> None:
        if seq != self._seq:
            return                               # another page was asked for since
        self._waiting = False
        self._slow.stop()
        self._part.hide()
        self._part_at = QRectF()
        if failed:
            self._picture.hide()
            self._frame(())
            self._show_beside(None)
            self._name_page()
            self._tell(f"This page could not be shown: {failed}", _FAILED)
            return
        self._look, shown, beside = answer
        self._page, self._pages, self._size = shown.page, shown.pages, shown.size
        self._drawn = _put(self._picture, shown)
        self._scene.setSceneRect(0, 0, *self._size)
        self._show_beside(beside)
        self._split.refresh()                    # the view has the width that is left now
        self._point_out()
        self._lay_out()

    def _turn(self, step: int) -> None:
        page = self._page + step
        if self._look is None or not 1 <= page <= self._pages:
            return
        self._page = page                        # held down, the key goes on from here
        self._name_page()
        self._ask(page=page)

    def _step(self, by: int) -> None:
        """The next place found, on this page or another."""
        if self._look is None:
            return
        self._look = self._look._replace(at=(self._look.at + by) % len(self._look.spots))
        self._to_place()

    def _to_place(self) -> None:
        if self._look is None:
            return
        if self._here().page == self._page and not self._waiting:
            self._point_out()
            self._centre()
        else:
            self._ask()

    def _open_file(self) -> None:
        try:
            os.startfile(self._file())  # type: ignore[attr-defined]
        except Exception as exc:                # noqa: BLE001
            QMessageBox.warning(self, "Open file", str(exc))

    # ── the place on the page ─────────────────────────────────────────────
    def _here(self) -> hit_preview.Spot:
        return self._look.spots[self._look.at]

    def _rects(self) -> tuple:
        """The frame of the place looked at, on its own page."""
        return self._here().rects if self._here().page == self._page else ()

    def _point_out(self) -> None:
        """Frame the places on this page, say which one it is and what is to be known."""
        self._frame([s for s in self._look.spots if s.page == self._page])
        self._name_page()
        self._say()

    def _frame(self, spots) -> None:
        """The place looked at in a thick frame, the others on its page in a thin one."""
        for item in self._frames:
            self._scene.removeItem(item)
        self._frames = []
        for spot in spots:
            here = spot is self._here()
            pen = QPen(_FRAME, 2.5 if here else 1.2)
            pen.setCosmetic(True)                # as thick at every zoom
            fill = QColor(_FRAME)
            fill.setAlpha(26 if here else 0)
            self._frames += [self._scene.addRect(b, pen, fill)
                             for b in _boxes(spot.rects, self._size)]

    def _name_page(self) -> None:
        look = self._look                        # None: the file could not be opened
        self._lbl_page.setText(f"Page {self._page} of {self._pages}" if look else "")
        self._btn_prev.setEnabled(bool(look) and self._page > 1)
        self._btn_next.setEnabled(bool(look) and self._page < self._pages)
        places = len(look.spots) if look else 0
        self._lbl_place.setText(f"Place {look.at + 1} of {places}" if places else "")
        for w in self._places:
            w.setVisible(places > 1)
        self._btn_back.setVisible(bool(look) and self._page != self._here().page)

    def _tell(self, text: str, look: str = QUIET) -> None:
        self._note.setText(text)
        self._note.setVisible(bool(text))
        self._note.setStyleSheet(look)

    # ── how large it is shown ─────────────────────────────────────────────
    def _opening(self, room: float, size: tuple, rects) -> float:
        """The pixels to a point a page opens at: the window's width, so that a list's
        whole row is seen, or closer in when the line framed would be too small to read,
        though not so close that a row framed from end to end runs out of the window."""
        scale = min(max(0.05, (room - 4) / size[0]), _WIDEST)
        if rects:
            boxes = _boxes(rects, size)
            line = min(min(b.width(), b.height()) for b in boxes)       # lying or upright
            closer, whole = min(self.FRAME_PX / line, _CLOSEST), (room - 40) / _round(boxes).width()
            scale = max(scale, min(closer, whole) if whole * line >= _ROW_PX else closer)
        return scale

    def _lay_out(self) -> None:
        scale = self._opening(self._view.viewport().width(), self._size, self._rects())
        self._view.resetTransform()
        self._view.scale(scale, scale)
        self._centre()

    def _centre(self) -> None:
        """On the place looked at, its first line when it is larger than the window; or on
        the top of a page without one."""
        boxes, scale = _boxes(self._rects(), self._size), self._view.transform().m11()
        if boxes:
            whole, room = _round(boxes), self._view.viewport().size()
            fits = whole.width() * scale < room.width() and whole.height() * scale < room.height()
            self._view.centerOn((whole if fits else boxes[0]).center())
        else:
            self._view.centerOn(self._size[0] / 2, 0)
        self._draw_part()

    def _zoom(self, factor: float) -> None:
        now = self._view.transform().m11()
        factor = min(max(now * factor, _LEAST), _MOST) / now
        self._view.scale(factor, factor)
        self._refine.start()

    def _draw_part(self) -> None:
        """Draw what is in view again at the size it is shown, and some of the page round
        it, unless a picture of it at that size is there."""
        if self._look is None or self._waiting:
            return
        want = self._view.transform().m11() * self.devicePixelRatioF()
        page = self._scene.sceneRect()
        seen = self._view.mapToScene(self._view.viewport().rect()).boundingRect() & page
        if _fits(self._drawn, want):
            self._part.hide()
            self._part_at = QRectF()
            return
        if seen.isEmpty() or _fits(self._part_drawn, want) and self._part_at.contains(seen):
            return                               # it is there, or on its way
        w, h = seen.width() / 4, seen.height() / 4
        self._part_drawn, self._part_at = want, seen.adjusted(-w, -h, w, h) & page
        path, number, part = self._look.path, self._page, self._part_at.getCoords()
        self._seq += 1
        self._run(lambda: hit_preview.picture(path, number, lambda _size: want, part), self._on_part)

    def _on_part(self, seq: int, shown, failed: str) -> None:
        if seq == self._seq and not failed:
            _put(self._part, shown)
