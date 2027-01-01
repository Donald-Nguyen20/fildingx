"""
ui/chat.py — a conversation: each question in a bubble at the right, its answer on a card under it.

Data Brain and NotebookLM show theirs in it. It is one document, and what stands in it is
written as HTML; the bubbles and the cards are painted round the words (ui/paper.py says
how). ask() writes a question, and all that write() puts after one lies on its card.

A conversation not begun yet says what can be asked: greet(). Under it stands the card the
questions are written in (AskCard).
"""
from __future__ import annotations

import re
from contextlib import contextmanager

from PySide6.QtCore import QPointF, QRectF, Qt, QUrl, Signal
from PySide6.QtGui import (QColor, QFont, QImage, QLinearGradient, QPainter, QPainterPath, QTextBlockFormat, QTextCharFormat,
                           QTextCursor, QTextDocument)
from PySide6.QtWidgets import QApplication, QLineEdit

from ui import icons, kit, themes
from ui.paper import ASKED, Marked, copied, esc, mark

LETTERS = 15                                # how high the text is, in pixels
_MARGIN, _PAD = 21, 18                      # from the edge to the text; the words of a bubble to its side
_ROOM = 16                                  # between a card's edge and what stands on it, and between two turns
_LONG = 110                                 # letters of a question that is given a wide bubble
_NEAR_END = 60                              # so near its end the chat follows what is written there
_PICTURE = 320                              # how large a picture in a bubble is at most


def is_picture(mime) -> bool:
    """A picture and no text: Excel puts a picture of the copied cells beside
    their text, and there the text is what is wanted in a question."""
    return (mime is not None and mime.hasImage()
            and not (mime.hasFormat("text/plain") and mime.text().strip()))


class Chat(Marked):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setUndoRedoEnabled(False)          # nothing here is undone, and an answer is drawn over as it grows
        font = QFont(self.font())
        font.setPixelSize(LETTERS)
        self.setFont(font)
        self.document().setDocumentMargin(_MARGIN)
        self._greeting = "", "", "", ""
        self.restyle()

    def restyle(self) -> None:
        self.document().setDefaultStyleSheet(f"a {{ color: {themes.now().accent}; text-decoration: none }}")
        super().restyle()

    def greet(self, picture: str, tint: str, title: str, words: str) -> None:
        """What an empty conversation says."""
        self._greeting = picture, tint, title, words
        self.viewport().update()

    # ── the turns ────────────────────────────────────────────────────────
    def ask(self, text: str, *under: str, picture: QImage | None = None) -> None:
        """Write a question; `under` it in small letters what goes with it: how it is asked,
        the files attached. A picture asked about stands there too."""
        small = "".join(f"<br><span style='font-size:12px'>{esc(line)}</span>" for line in under if line)
        if picture is not None:
            if max(picture.width(), picture.height()) > _PICTURE:
                picture = picture.scaled(_PICTURE, _PICTURE, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            name = f"asked:{self.asked()}"
            self.document().addResource(QTextDocument.ImageResource, QUrl(name), picture)
            small += f"<p style='margin:7px 0 0 0'><img src='{name}' width='{picture.width()}' height='{picture.height()}'></p>"
        wide = " width='78%'" if len(text) > _LONG else ""
        words = esc(text).replace("\n", "<br>")
        above = 0 if self.document().isEmpty() else 2 * _ROOM - 7       # the bubble is 7 lower than its table begins
        self.write(
            f"<table align='right'{wide} cellspacing='0' cellpadding='{_PAD}' bgcolor='{mark(themes.now().accent, ASKED)}'"
            f" style='margin-top:{above}px; margin-bottom:{_ROOM + 3}px'>"
            f"<tr><td style='color:#ffffff'>{words}{small}</td></tr></table>")
        self.moveCursor(QTextCursor.End)

    def end(self) -> int:
        """Where the next thing is written."""
        return self.document().characterCount() - 1

    def write(self, text: str, at: int | None = None) -> None:
        """Put this at the end, on a line of its own, or in place of all that stands from `at` on."""
        with self._view_kept():
            cursor = QTextCursor(self.document())       # one of its own: the chat's holds what the user has selected
            cursor.movePosition(QTextCursor.End)
            if at is not None:
                cursor.setPosition(at, QTextCursor.KeepAnchor)
                cursor.removeSelectedText()
            if cursor.block().text().strip():
                cursor.insertBlock(QTextBlockFormat(), QTextCharFormat())
            else:                                       # it keeps the list or the indent of what stood there
                if cursor.currentList() is not None:
                    cursor.currentList().remove(cursor.block())
                cursor.setBlockFormat(QTextBlockFormat())
                cursor.setCharFormat(QTextCharFormat())
            start = cursor.position()
            cursor.insertHtml(text)
            if tag := re.match("<p [^>]*>", text):      # Qt gives the first paragraph the spacing of the line it is put on
                own = QTextDocument()
                own.setHtml(f"{tag[0]}x</p>")
                cursor.setPosition(start)
                cursor.setBlockFormat(own.begin().blockFormat())
            if "float:" in text:                        # Qt puts one too low the first time
                self.document().markContentsDirty(start, self.end() - start)

    @contextmanager
    def _view_kept(self):
        """Change what may be being read: the chat follows its end only for a reader who is
        there and has nothing selected."""
        bar = self.verticalScrollBar()
        at = bar.value()
        follow = at >= bar.maximum() - _NEAR_END and not self.textCursor().hasSelection()
        self.setUpdatesEnabled(False)
        try:
            yield
        finally:
            if follow:
                self.moveCursor(QTextCursor.End)
            else:
                bar.setValue(at)
            self.setUpdatesEnabled(True)

    def bring_up(self, number: int) -> None:
        """Go back to a question that what has come under it has pushed out of sight."""
        top, bar = int(self._bubble(self._asked()[number]).top()) - _ROOM, self.verticalScrollBar()
        if bar.value() > top:
            bar.setValue(top)

    def room(self) -> int:
        """How wide what stands on a card may be, beside the scroll bar that a longer chat will have."""
        bar = self.verticalScrollBar()
        return self.viewport().width() - 2 * _MARGIN - (0 if bar.isVisible() else bar.sizeHint().width())

    def _asked(self) -> list:
        """The tables that hold the questions, in their order."""
        return [table for table in self.document().rootFrame().childFrames()
                if table.frameFormat().background().color().alpha() == ASKED]

    def asked(self) -> int:
        """How many questions stand here; the next one has this number."""
        return len(self._asked())

    def copy_answer(self, number: int) -> None:
        """All that stands under the question of that number, to the clipboard."""
        QApplication.clipboard().setMimeData(copied(self._under(self._asked(), number)))

    def _under(self, asked: list, number: int) -> QTextCursor:
        """What stands under a question, selected."""
        cursor = QTextCursor(self.document())
        cursor.movePosition(QTextCursor.End)
        if number + 1 < len(asked):
            cursor.setPosition(asked[number + 1].firstPosition() - 1)
        cursor.setPosition(asked[number].lastPosition() + 1, QTextCursor.KeepAnchor)
        return cursor

    # ── painting ─────────────────────────────────────────────────────────
    def paint_under(self, p: QPainter, seen: QRectF) -> None:
        asked, wide = self._asked(), self.viewport().width()
        if not asked and self.document().isEmpty():
            self._paint_greeting(p)
        edge, end = kit.Card.EDGE, self.document().size().height() + _ROOM - _MARGIN
        boxes = [self._bubble(table) for table in asked]
        for i, box in enumerate(boxes):
            below = boxes[i + 1].top() - _ROOM if i + 1 < len(boxes) else end
            card = QRectF(edge, box.bottom() + 10, wide - 2 * edge, below - box.bottom() - 10)
            if card.intersects(seen) and self._under(asked, i).hasSelection():
                kit.paint_card(p, card)
            if box.intersects(seen):
                self._paint_bubble(p, box)

    def _bubble(self, table) -> QRectF:
        """Round the words of a question: of a table at the right Qt gives a box that leaves
        out the padding on two sides."""
        lay = self.document().documentLayout()
        first, last = (lay.blockBoundingRect(end.block()) for end in (table.firstCursorPosition(), table.lastCursorPosition()))
        beside = _MARGIN - kit.Card.EDGE - 3        # so that it ends where the cards do
        return first.united(last).adjusted(-beside, -11, beside, 11)

    @staticmethod
    def _paint_bubble(p: QPainter, box: QRectF) -> None:
        c = themes.now()
        first, last = c.bubble or (c.accent, c.accent)
        fill = QLinearGradient(box.topLeft(), box.topRight())
        fill.setColorAt(0, QColor(first))
        fill.setColorAt(1, QColor(last))
        shape = QPainterPath()
        shape.setFillRule(Qt.WindingFill)
        shape.addRoundedRect(box, 14, 14)
        shape.addRoundedRect(QRectF(box.right() - 18, box.bottom() - 18, 18, 18), 4, 4)     # said from there
        p.fillPath(shape, fill)

    def _paint_greeting(self, p: QPainter) -> None:
        picture, tint, title, words = self._greeting
        if not title:
            return
        tint = themes.colour(tint)
        c, room = themes.now(), QRectF(self.viewport().rect())
        middle = QPointF(room.center().x(), room.height() * 0.42)
        tile, thin = QRectF(middle.x() - 30, middle.y() - 92, 60, 60), QColor(tint)
        thin.setAlpha(60 if c.dark else 34)
        p.setPen(Qt.NoPen)
        p.setBrush(thin)
        p.drawRoundedRect(tile, 17, 17)
        p.drawPixmap(tile.center() - QPointF(15, 15), icons.pixmap(picture, tint, 30))
        wide = min(620.0, room.width() - 60)
        font = QFont(themes.FONT_BIG[0])
        font.setPixelSize(24)
        font.setWeight(QFont.DemiBold)
        p.setFont(font)
        p.setPen(QColor(c.ink))
        p.drawText(QRectF(middle.x() - wide / 2, middle.y() - 20, wide, 36), Qt.AlignCenter, title)
        p.setFont(self.font())
        p.setPen(QColor(c.ink2))
        p.drawText(QRectF(middle.x() - wide / 2, middle.y() + 22, wide, 120), Qt.AlignHCenter | Qt.AlignTop | Qt.TextWordWrap, words)


class AskCard(kit.Card):
    """The card under a conversation: the question, and over it what goes with it. While an answer
    is worked on, a dot pulses in the place of the button that adds something."""
    sent = Signal()                             # Enter, or the Send button
    attach = Signal()                           # the button at the left

    def __init__(self, picture: str, tip: str):
        """`picture` and `tip` are for the button at the left."""
        super().__init__(margins=(10, 9, 10, 9), gap=8)
        self._chips = kit.FlowBox()
        self._chips.hide()
        self._clip = kit.button("", picture, self.attach.emit, tip, "quiet")
        self._pulse = kit.Pulse()
        self._pulse.hide()
        self.input = QLineEdit()
        self.input.setProperty("bare", "true")
        self.input.setStyleSheet("font-size: 15px")
        self.input.returnPressed.connect(self.sent)
        self._send = kit.button("Send", "send", self.sent.emit, kind="primary")
        self._send.setMinimumSize(96, 36)
        for b in (self._clip, self._pulse):
            b.setFixedSize(36, 36)
        self._line = kit.line(self._clip, self._pulse, (self.input, 1), self._send, gap=4)
        self.col.addWidget(self._chips)
        self.col.addLayout(self._line)

    def set_busy(self, busy: bool) -> None:
        for part in (self._chips, self.input, self._send):
            part.setEnabled(not busy)
        self._clip.setVisible(not busy)
        self._pulse.setVisible(busy)

    def show_chips(self, chips: list) -> None:
        """What goes with the question, as [(words, picture, tooltip, what a click does)]."""
        self._chips.clear()
        for words, picture, tip, call in chips:
            self._chips.add(kit.button(f"{words}  ×".replace("&", "&&"), picture, call, tip, "chip"))
        self._chips.setVisible(bool(chips))
