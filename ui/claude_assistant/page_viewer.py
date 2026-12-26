"""ui/claude_assistant/page_viewer.py -- the page an answer cites, with the place framed.

Clicking a citation in the chat, or "Show page" beside a diagnosis's evidence,
opens this window on the page it names and frames in red the words it rests on
(core/cited_place.py finds them). One window, used again for the next citation,
so checking an answer line by line does not leave a pile of them behind.

The page is drawn whole and scrolled to the frame, not cropped to it: a set
point is read off its row, but whose row it is stands in the header above. A
sheet too large to read at the window's width opens at reading size on the
frame. The view is in points, so the frame stays put while Ctrl+wheel zooms and
the page is drawn again finer once the wheel stops.
"""
from __future__ import annotations

import os

from PySide6.QtCore import QPointF, QRectF, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QComboBox, QDialog, QGraphicsPixmapItem, QGraphicsScene, QGraphicsView, QHBoxLayout,
    QLabel, QMessageBox, QPushButton, QVBoxLayout,
)

from core import cited_place, hit_preview
from ui.claude_assistant.citations import Cite, DocFile
from ui.claude_assistant.trend_chart import start

_DRAWN = 1.5            # px per point a page is first drawn at
_WIDEST = 2.0           # an A4 page is not blown up past this to fill a wide window
_LINE_PX = 11           # height on screen a framed line needs to be read
_CLOSEST = 3.0          # px per point a page opens at, however small its print
_ZOOM = 1.2
_FRAME = QColor(220, 38, 38)

_OCR_NOTE = ("not framed: this page was read by OCR, where only KKS tags keep their place")
_LOST_NOTE = "not framed: the words cited were not found on this page"


class _PageJob(QThread):
    """Finds the place of a citation, or takes the page as given, and draws it."""
    done = Signal(int, object, object, str)     # seq, Place, picture, what failed

    def __init__(self, seq: int, db: str, file: DocFile, path: str, cite: Cite | None,
                 place, scale: float):
        super().__init__()
        self._args = seq, db, file, path, cite, place, scale

    def run(self):
        seq, db, file, path, cite, place, scale = self._args
        try:
            with hit_preview.FITZ_LOCK:
                if place is None:
                    place = cited_place.find(db, file.id, path, cite.page, cite.words, cite.tags)
                picture = cited_place.picture(path, place.page, scale)
            self.done.emit(seq, place, picture, "")
        except Exception as exc:                # noqa: BLE001 -- a damaged file, a DB in use
            self.done.emit(seq, None, None, f"{type(exc).__name__}: {exc}")


class _View(QGraphicsView):
    zoomed = Signal(float)
    turned = Signal(int)

    def __init__(self):
        super().__init__()
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setRenderHints(QPainter.RenderHint.SmoothPixmapTransform
                            | QPainter.RenderHint.Antialiasing)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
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


class PageViewer(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
        self.setModal(False)
        self._seq = 0
        self._db, self._base = "", ""
        self._files: list[DocFile] = []
        self._file: DocFile | None = None
        self._cite: Cite | None = None
        self._place = None                       # of the citation, on its page
        self._page, self._pages = 0, 0
        self._drawn = 0.0                        # px per point of the picture held
        self._size = (0.0, 0.0)                  # of the page, in points
        self._capped = False                     # drawn as fine as it goes

        self._scene = QGraphicsScene(self)
        self._view = _View()
        self._view.setScene(self._scene)
        self._view.zoomed.connect(self._zoom)
        self._view.turned.connect(self._turn)
        self._picture = QGraphicsPixmapItem()
        self._picture.setTransformationMode(Qt.TransformationMode.SmoothTransformation)
        self._scene.addItem(self._picture)
        self._frames: list = []

        self._sharpen = QTimer(self)
        self._sharpen.setSingleShot(True)
        self._sharpen.setInterval(250)
        self._sharpen.timeout.connect(self._draw_finer)

        def button(text, tip, slot, width=0):
            b = QPushButton(text)
            b.setToolTip(tip)
            b.setAutoDefault(False)
            if width:
                b.setFixedWidth(width)
            b.clicked.connect(lambda: slot())
            return b

        self._which = QComboBox()                # the document's files, when several
        self._which.setMinimumWidth(180)
        self._which.activated.connect(self._on_file)
        self._lbl_page = QLabel()
        self._btn_prev = button("◀", "Previous page (Page Up)", lambda: self._turn(-1), 34)
        self._btn_next = button("▶", "Next page (Page Down)", lambda: self._turn(1), 34)
        self._btn_back = button("Cited page", "Back to the page the answer cites", self._to_cite)
        hint = QLabel("Ctrl + wheel to zoom")
        hint.setStyleSheet("color: #64748b;")

        bar = QHBoxLayout()
        for w in (self._btn_prev, self._lbl_page, self._btn_next, self._btn_back):
            bar.addWidget(w)
        bar.addWidget(self._which, 1)
        bar.addStretch(0)
        bar.addWidget(hint)
        bar.addWidget(button("Open file", "Open the whole file in its own program",
                             self._open_file))

        self._note = QLabel()
        self._note.setWordWrap(True)
        self._note.linkActivated.connect(lambda _href: self._open_current())

        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.addLayout(bar)
        lay.addWidget(self._note)
        lay.addWidget(self._view, 1)

        screen = (parent.screen() if parent else QGuiApplication.primaryScreen())
        area = screen.availableGeometry()
        self.resize(min(1200, int(area.width() * 0.9)), int(area.height() * 0.85))

    # ── what to show ──────────────────────────────────────────────────────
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
        self.show()
        self.raise_()
        self.activateWindow()

    def _label(self, f: DocFile) -> str:
        """The file's name, with its folder when another of the list has the same."""
        twin = sum(o.name.lower() == f.name.lower() for o in self._files) > 1
        folder = os.path.basename(os.path.dirname(f.path)) if twin else ""
        return (f.name + (f"   in {folder}" if folder else "")
                + ("   (superseded)" if f.latest is False else ""))

    def _path(self) -> str:
        path = self._file.path if self._file else ""
        return path if os.path.isabs(path) or not self._base else os.path.join(self._base, path)

    def _load(self, file: DocFile) -> None:
        self._file, self._place = file, None
        if file in self._files:
            self._which.setCurrentIndex(self._files.index(file))
        rev = f" Rev {file.revision}" if file.revision else ""
        self.setWindowTitle(f"{self._cite.code}{rev}")
        self._start(None)

    def _on_file(self, index: int) -> None:
        if 0 <= index < len(self._files) and self._files[index] is not self._file:
            self._load(self._files[index])

    def _open_current(self) -> None:
        self._load(self._files[0])

    def _to_cite(self) -> None:
        if self._place is not None:
            self._start(self._place)

    def _turn(self, step: int) -> None:
        page = self._page + step
        if self._place is None or not 1 <= page <= self._pages:
            return
        if page == self._place.page:
            self._to_cite()
        else:
            self._start(self._place._replace(page=page, rects=(), what=""))

    def _open_file(self) -> None:
        try:
            os.startfile(self._path())  # type: ignore[attr-defined]
        except Exception as exc:                # noqa: BLE001
            QMessageBox.warning(self, "Open file", str(exc))

    # ── drawing ───────────────────────────────────────────────────────────
    def _start(self, place, scale: float = _DRAWN) -> None:
        self._sharpen.stop()
        self._seq += 1
        self._note.setText("Opening the page…")
        self._note.setStyleSheet("color: #64748b;")
        job = _PageJob(self._seq, self._db, self._file, self._path(), self._cite, place,
                       scale * self.devicePixelRatioF())
        job.done.connect(self._on_page)
        start(job)

    def _on_page(self, seq: int, place, picture, failed: str) -> None:
        if seq != self._seq:
            return                               # another page was asked for since
        if failed:
            self._note.setText(f"This page could not be shown: {failed}")
            self._note.setStyleSheet("color: #b91c1c;")
            return
        data, w, h, page_w, page_h = picture
        same = place.page == self._page and self._size == (page_w, page_h) \
            and self._drawn and self._sharpening
        self._picture.setPixmap(QPixmap.fromImage(
            QImage(data, w, h, 3 * w, QImage.Format.Format_RGB888).copy()))
        asked, self._drawn = self._drawn, w / page_w
        self._picture.setScale(page_w / w)
        if same:                                 # the same view, only finer
            self._capped = self._drawn <= asked * 1.05
            self._sharpening = False
            self._say(place)
            return
        self._capped = self._sharpening = False
        if self._place is None:
            self._place = place
        self._page, self._pages, self._size = place.page, place.pages, (page_w, page_h)
        self._scene.setSceneRect(0, 0, page_w, page_h)
        for item in self._frames:
            self._scene.removeItem(item)
        pen = QPen(_FRAME, 2.5)
        pen.setCosmetic(True)                    # as thick at every zoom
        self._frames = []
        for x0, y0, x1, y1 in place.rects:
            box = QRectF(QPointF(x0 * page_w, y0 * page_h), QPointF(x1 * page_w, y1 * page_h))
            self._frames.append(self._scene.addRect(
                box.adjusted(-3, -2, 3, 2), pen, QColor(220, 38, 38, 26)))
        self._lay_out()
        self._lbl_page.setText(f"Page {place.page} of {place.pages}")
        self._btn_prev.setEnabled(place.page > 1)
        self._btn_next.setEnabled(place.page < place.pages)
        self._btn_back.setVisible(place.page != self._place.page)
        self._say(place)
        self._sharpen.start()

    _sharpening = False

    def _lay_out(self) -> None:
        """The page at the window's width, so that a list's whole row is seen; or
        closer in on the frame, when the framed line would be too small to read."""
        fit = max(0.05, (self._view.viewport().width() - 4) / self._size[0])
        scale = min(fit, _WIDEST)
        if self._frames:
            boxes = [f.rect() for f in self._frames]
            line = min(min(b.width(), b.height()) for b in boxes)       # lying or upright
            scale = max(scale, min(_LINE_PX / max(line, 1.0), _CLOSEST))
        self._view.resetTransform()
        self._view.scale(scale, scale)
        if self._frames:
            self._view.centerOn(self._frames[0].rect().center())
        else:
            self._view.centerOn(QPointF(self._size[0] / 2, 0))

    def _zoom(self, factor: float) -> None:
        now = self._view.transform().m11()
        factor = min(max(now * factor, 0.1), 12.0) / now
        self._view.scale(factor, factor)
        self._sharpen.start()

    def _draw_finer(self) -> None:
        """Draw the page again when it is shown larger than its pixels."""
        want = self._view.transform().m11() * self.devicePixelRatioF()
        if self._file is None or self._capped or want <= self._drawn * 1.1:
            return
        self._sharpening = True
        shown = self._place._replace(page=self._page)
        self._start(shown if shown.page != self._place.page else self._place,
                    want * 1.2 / self.devicePixelRatioF())

    # ── what to say about it ──────────────────────────────────────────────
    def _say(self, place) -> None:
        old = self._file is not None and self._file.latest is False
        parts = []
        if old:
            now = self._files[0]
            parts.append(f"<b>Superseded revision {self._file.revision}.</b>"
                         + (f" The current one is {now.revision or 'another file'}: "
                            '<a href="current">open it</a>.' if now.latest else ""))
        if place.page == self._place.page:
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
        self._note.setText(" ".join(parts))
        self._note.setVisible(bool(parts))
        self._note.setStyleSheet("color: #92400e; background: #fffbeb; padding: 4px 6px;"
                                 if old or not place.rects and parts else "color: #475569;")
