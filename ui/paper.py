"""
ui/paper.py — rich text that looks like the rest of the app.

Qt's rich text knows no round corners and no brackets, so they are painted here, under the
words. The HTML says where, with a background that is all but transparent: its alpha says
what is wanted and its colour what to paint it with. chip(), cited(), rows() and grid() write it.

    Marked   a text browser that paints them
    Paper    one that is as high as its text, to lie on a card that scrolls as a whole
    Chat     a conversation (ui/chat.py)

A picture of ui/icons.py stands in the text as picture("lock", "#8a5200").
"""
from __future__ import annotations

import html
import math

from PySide6.QtCore import QMimeData, QPoint, QPointF, QRectF, Qt, QUrl
from PySide6.QtGui import (QAction, QBrush, QColor, QFont, QFontMetricsF, QPainter, QPainterPath, QPen, QTextCharFormat, QTextCursor,
                           QTextDocument, QTextFormat, QTextFrameFormat, QTextTable)
from PySide6.QtWidgets import QTextBrowser

from ui import icons, themes

_CHIP, _BRACKET, _GRID, ASKED = 1, 2, 3, 5  # the alpha of a background that is a mark; ASKED is ui/chat.py's
_WHOLE = 44                                 # letters a chip keeps on one line
CITED = "cite:"                             # how the link of a source's number begins
DO = "do:"                                  # and one that does something: its line is the app's own words


# ── What the HTML says ───────────────────────────────────────────────────────

def mark(colour: str, alpha: int) -> str:
    return "#%02x%s" % (alpha, QColor(colour).name()[1:])


def _plain(colour: QColor) -> QColor:
    """The colour of a mark."""
    return QColor(colour.red(), colour.green(), colour.blue())


def esc(text) -> str:
    return html.escape(str(text), quote=True)


def muted(text) -> str:
    return f"<span style='color:{themes.now().ink3}'>{esc(text)}</span>" if text else ""


def chip(text: str, ink: str, fill: str, inside: str = "") -> str:
    """A few words on a round ground of their own; `inside` is HTML after them, a link."""
    words = esc(text)
    if len(text) <= _WHOLE:
        words = words.replace(" ", "&nbsp;")
    return f"<span style='background-color:{mark(fill, _CHIP)}; color:{ink}'>&nbsp;{words}{inside}&nbsp;</span>"


def cited(number: int, which: str, about: str) -> str:
    """The number of a source after the words that rest on it: a chip that is a link all over, to
    "cite:<which>". Copied it stands in brackets, for "540 °C 3" would be read as a figure."""
    c = themes.now()
    return (f'&#8201;<a href="{CITED}{which}" title="{esc(about)}" style="background-color:{mark(c.soft, _CHIP)}; '
            f'color:{c.accent}; font-size:12px">&nbsp;{number}&nbsp;</a>')


def rows(lines: list, gutter: int, word: str = "", colour: str = "") -> str:
    """A table of [(what stands in the gutter, the cells after it: "<td>…</td>…")]. With a word
    a bracket holds the rows together and says how: "OR", "AND", "2/3". The word stands in
    the gutter unseen, for the painter, and for whoever copies the text."""
    ground = ""
    if word:
        ground = f" bgcolor='{mark(colour, _BRACKET)}'"
        lines = [(f"<span style='color:#01000000; font-size:9px'>{word}</span>", lines[0][1]), *lines[1:]]
    return (f"<table width='100%' cellspacing='0' cellpadding='4'{ground}>" + "".join(
        f"<tr><td width='{gutter}' valign='top'>{first}</td>{cells}</tr>" for first, cells in lines) + "</table>")


def grid(lines: str, ground: str = "", padding: int = 8) -> str:
    """A table within a line of round corners, from its "<tr>…</tr>…"; `ground` is what its
    first row lies on. Not quite as wide as the page: Qt rounds the columns up, and one pixel
    too many puts a scroll bar under all of it."""
    return (f"<table width='99.8%' cellspacing='0' cellpadding='{padding}' style='margin-top:9px; margin-bottom:9px' "
            f"bgcolor='{mark(ground or themes.now().card, _GRID)}'>{lines}</table>")


def picture(name: str, colour: str, size: int = 18) -> str:
    return f"<img src='icon:{name}?{QColor(colour).name()[1:]}.{size}' width='{size}' height='{size}' style='vertical-align:middle'>"


# ── What shows it ────────────────────────────────────────────────────────────

class Marked(QTextBrowser):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setOpenLinks(False)
        self.setProperty("bare", "true")
        self._palette = themes.now()            # what stands in it is written in its colours
        self.choices = lambda link: []          # link -> [(text, call)] on top of its context menu

    def loadResource(self, kind, url: QUrl):
        if kind == QTextDocument.ImageResource and url.scheme() == "icon":
            colour, _, size = url.query().partition(".")
            return icons.pixmap(url.path(), f"#{colour}", int(size), self.devicePixelRatioF())
        return super().loadResource(kind, url)

    def contextMenuEvent(self, event):
        menu = self.createStandardContextMenu(event.pos())
        first = next(iter(menu.actions()), None)
        choices = self.choices(self.anchorAt(event.pos()))
        for text, call in choices:
            action = QAction(text, menu)
            action.triggered.connect(lambda _checked=False, call=call: call())
            menu.insertAction(first, action)
        if choices and first is not None:
            menu.insertSeparator(first)
        menu.exec(event.globalPos())

    def createMimeDataFromSelection(self):
        return copied(self.textCursor())

    # ── painting ─────────────────────────────────────────────────────────
    def paintEvent(self, event):
        p = QPainter(self.viewport())
        p.setRenderHint(QPainter.Antialiasing)
        off = QPoint(self.horizontalScrollBar().value(), self.verticalScrollBar().value())
        p.translate(-off)
        seen = QRectF(event.rect().translated(off))
        self.paint_under(p, seen)
        self._paint_tables(p, self.document().rootFrame(), seen)
        self._paint_chips(p, event.rect(), seen)
        p.end()
        super().paintEvent(event)

    def paint_under(self, p: QPainter, seen: QRectF) -> None:
        """For what lies under the marks themselves."""

    def _paint_chips(self, p: QPainter, rect, seen: QRectF) -> None:
        lay = self.document().documentLayout()
        block = self.cursorForPosition(rect.topLeft()).block()
        last = self.cursorForPosition(rect.bottomRight()).block().blockNumber()
        p.setPen(Qt.NoPen)
        while block.isValid() and block.blockNumber() <= last:
            at = lay.blockBoundingRect(block)
            if at.intersects(seen):
                for start, end, font, fill in _chips(block):
                    p.setBrush(fill)
                    for box in _boxes(block.layout(), start, end, QFontMetricsF(font)):
                        p.drawRoundedRect(box.translated(at.topLeft()), 6, 6)
            block = block.next()

    def _paint_tables(self, p: QPainter, frame, seen: QRectF) -> None:
        lay = self.document().documentLayout()
        for child in frame.childFrames():
            box = lay.frameBoundingRect(child)
            if not box.intersects(seen):
                continue
            ground = child.frameFormat().background().color()
            if isinstance(child, QTextTable) and ground.alpha() == _BRACKET and child.rows() > 1:
                self._paint_bracket(p, child, ground)
            elif isinstance(child, QTextTable) and ground.alpha() == _GRID:
                self._paint_grid(p, child, box, ground)
            self._paint_tables(p, child, seen)

    def _paint_grid(self, p: QPainter, table: QTextTable, box: QRectF, ground: QColor) -> None:
        look = table.format()
        padding = look.cellPadding()        # Qt says where the words of the first cell begin, and counts the margins in
        box = box.adjusted(-padding, -padding, -padding, -padding - look.topMargin() - look.bottomMargin())
        line, head = QPainterPath(), QRectF(box)
        line.addRoundedRect(box.adjusted(0.5, 0.5, -0.5, -0.5), 9, 9)
        if table.rows() > 1:
            second = table.cellAt(1, 0).firstCursorPosition().block()
            head.setBottom(self.document().documentLayout().blockBoundingRect(second).top() - padding)
        p.save()
        p.setClipPath(line)
        p.fillRect(head, _plain(ground))
        p.restore()
        p.setPen(QPen(QColor(themes.now().line), 1))
        p.setBrush(Qt.NoBrush)
        p.drawPath(line)

    def _paint_bracket(self, p: QPainter, table: QTextTable, ground: QColor) -> None:
        lay, stops = self.document().documentLayout(), []
        for r in range(table.rows()):
            block = table.cellAt(r, 1).firstCursorPosition().block()
            line = block.layout().lineAt(0)
            stops.append(lay.blockBoundingRect(block).top() + line.y() + line.height() / 2)
        word = table.cellAt(0, 0).firstCursorPosition().block().text()
        right = lay.blockBoundingRect(table.cellAt(0, 1).firstCursorPosition().block()).left() - 7
        ink = _plain(ground)
        faded = QColor(ink)
        faded.setAlpha(120)
        bend = 7
        spine = right - 14
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(faded, 1.3))
        top, bottom = stops[0], stops[-1]
        p.drawLine(QPointF(spine, top + bend), QPointF(spine, bottom - bend))
        p.drawArc(QRectF(spine, top, 2 * bend, 2 * bend), 90 * 16, 90 * 16)
        p.drawArc(QRectF(spine, bottom - 2 * bend, 2 * bend, 2 * bend), 180 * 16, 90 * 16)
        for y in (top, bottom):
            p.drawLine(QPointF(spine + bend, y), QPointF(right, y))
        for y in stops[1:-1]:
            p.drawLine(QPointF(spine, y), QPointF(right, y))
        font = QFont(self.font())
        font.setPixelSize(11)
        font.setWeight(QFont.Bold)
        wide = QFontMetricsF(font).horizontalAdvance(word) + 12
        pill = QRectF(spine - wide / 2 - 4, (top + bottom) / 2 - 10, wide, 20)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(themes.now().card))   # the spine stops at it
        p.drawRoundedRect(pill, 6, 6)
        faded.setAlpha(34)
        p.setBrush(faded)
        p.drawRoundedRect(pill, 6, 6)
        p.setFont(font)
        p.setPen(ink)
        p.drawText(pill, Qt.AlignCenter, word)

    # ── another palette ──────────────────────────────────────────────────
    def restyle(self) -> None:
        """Give what stands here, written in the colours of another palette, those in use now."""
        turns, self._palette = themes.turns(self._palette), themes.now()
        page = self.document()

        def turn(look: QTextFormat, change: QTextFormat, *which) -> bool:
            for name in which:
                if look.hasProperty(name):
                    colour = look.brushProperty(name).color()
                    to = turns.get(colour.name()[1:])
                    if to and not (name == QTextFormat.ForegroundBrush and colour.name() == "#ffffff"):     # on a dark ground
                        new = QColor("#" + to)
                        new.setAlpha(colour.alpha())
                        change.setProperty(name, QBrush(new))
            return change.propertyCount() > 0

        changes, block, cursor = [], page.begin(), QTextCursor(page)
        cursor.beginEditBlock()
        while block.isValid():
            change = QTextCharFormat()
            if turn(block.charFormat(), change, QTextFormat.ForegroundBrush):       # the number of a list's item
                cursor.setPosition(block.position())
                cursor.mergeBlockCharFormat(change)
            for start, end, look in _pieces(block):
                change, name = QTextCharFormat(), str(look.property(QTextFormat.ImageName) or "")
                if name.startswith("icon:"):
                    colour = name.partition("?")[2][:6]
                    change.setProperty(QTextFormat.ImageName, name.replace(colour, turns.get(colour, colour)))
                if turn(look, change, QTextFormat.ForegroundBrush, QTextFormat.BackgroundBrush):
                    changes.append((start, end, change))
            block = block.next()
        for start, end, change in changes:
            cursor.setPosition(start)
            cursor.setPosition(end, QTextCursor.KeepAnchor)
            cursor.mergeCharFormat(change)
        self._turn_tables(page.rootFrame(), turn)
        cursor.endEditBlock()
        self.viewport().update()

    def _turn_tables(self, frame, turn) -> None:
        for child in frame.childFrames():
            look = child.frameFormat()
            if turn(look, look, QTextFormat.BackgroundBrush, QTextFormat.FrameBorderBrush):
                child.setFrameFormat(look)
            if isinstance(child, QTextTable):
                for r in range(child.rows()):
                    for c in range(child.columns()):
                        cell = child.cellAt(r, c)
                        look = cell.format()
                        if turn(look, look, QTextFormat.BackgroundBrush, QTextFormat.TableCellBottomBorderBrush):
                            cell.setFormat(look)
            self._turn_tables(child, turn)


def copied(cursor: QTextCursor) -> QMimeData:
    """What is selected, for another program: there a table needs lines of its own and a chip a
    ground of its own, for what is painted stays here, and so do the app's own words and pictures."""
    page = QTextDocument()
    at = QTextCursor(page)
    at.insertFragment(cursor.selection())
    for child in page.rootFrame().childFrames():
        if child.frameFormat().position() != QTextFrameFormat.InFlow:       # beside the text: the app's own words
            at.setPosition(child.firstPosition() - 1)
            at.setPosition(child.lastPosition() + 1, QTextCursor.KeepAnchor)
            at.removeSelectedText()
    pieces, block = [], page.begin()
    while block.isValid():
        inside = _pieces(block)
        if any(look.anchorHref().startswith(DO) for _start, _end, look in inside):
            at.setPosition(block.position())
            at.movePosition(QTextCursor.EndOfBlock, QTextCursor.KeepAnchor)
            at.removeSelectedText()
        else:
            pieces += inside
        block = block.next()
    for start, end, look in reversed(pieces):               # what is taken out moves only what is done
        ground, change = look.background().color(), QTextCharFormat()
        at.setPosition(start)
        at.setPosition(end, QTextCursor.KeepAnchor)
        if str(look.property(QTextFormat.ImageName) or "").startswith(("icon:", "asked:")):
            at.removeSelectedText()
        elif look.anchorHref().startswith(CITED):
            for what in (QTextFormat.BackgroundBrush, QTextFormat.IsAnchor, QTextFormat.AnchorHref, QTextFormat.TextToolTip):
                look.clearProperty(what)
            at.insertText(f"[{at.selectedText().strip()}]", look)
        elif look.hasProperty(QTextFormat.BackgroundBrush) and ground.alpha() == _CHIP:
            change.setBackground(_plain(ground))
            at.mergeCharFormat(change)
    _draw_tables(page.rootFrame())
    out = QMimeData()
    out.setHtml(page.toHtml())
    out.setText(page.toPlainText().strip())
    return out


def _draw_tables(frame) -> None:
    for child in frame.childFrames():
        look = child.frameFormat()
        ground = look.background().color()
        if isinstance(child, QTextTable) and ground.alpha() in (_BRACKET, _GRID, ASKED):
            look = child.format()
            look.clearBackground()
            if ground.alpha() == _GRID:
                look.setBorder(1)
                look.setBorderStyle(QTextFrameFormat.BorderStyle_Solid)
                look.setBorderBrush(QColor(themes.now().line))
                look.setBorderCollapse(True)
            child.setFormat(look)
            if ground.alpha() != _BRACKET:
                for c in range(child.columns()):
                    cell = child.cellAt(0, c)
                    look = cell.format()
                    look.setBackground(_plain(ground))
                    cell.setFormat(look)
        _draw_tables(child)


def _pieces(block) -> list:
    """[(start, end, how it looks)] of a block's text."""
    out, it = [], block.begin()
    while not it.atEnd():
        piece = it.fragment()
        out.append((piece.position(), piece.position() + piece.length(), piece.charFormat()))
        it += 1
    return out


def _chips(block) -> list:
    """[(start, end, font, colour)] of the chips in a block, in letters of it. The pieces
    of one chip, a link in it, are told as one."""
    out = []
    for start, end, look in _pieces(block):
        ground = look.background().color()
        if ground.alpha() == _CHIP and look.hasProperty(QTextFormat.BackgroundBrush):
            start, end, fill = start - block.position(), end - block.position(), _plain(ground)
            if out and out[-1][1] == start and out[-1][3] == fill:
                out[-1] = (out[-1][0], end, *out[-1][2:])
            else:
                out.append((start, end, look.font(), fill))
    return out


def _boxes(layout, start: int, end: int, metrics: QFontMetricsF) -> list:
    """The boxes round some letters of a block, one for each line they stand on."""
    out = []
    for i in range(layout.lineCount()):
        line = layout.lineAt(i)
        first, last = max(start, line.textStart()), min(end, line.textStart() + line.textLength())
        if first < last:
            x, right = line.cursorToX(first)[0], line.cursorToX(last)[0]
            top = line.y() + line.ascent() - metrics.ascent() - 1.5
            out.append(QRectF(x, top, right - x, metrics.height() + 3))
    return out


class Paper(Marked):
    """Text that is as high as it needs and scrolls with what it lies on."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.document().setDocumentMargin(0)
        self._shown = None

    def show_html(self, text: str) -> None:
        look = f"a {{ color: {themes.now().accent}; text-decoration: none }}"
        if (look, text) == self._shown:
            return
        self._shown = look, text
        self.document().setDefaultStyleSheet(look)
        self.setHtml(text)
        self._fit()

    def _fit(self) -> None:
        self.document().setTextWidth(self.viewport().width())
        self.setFixedHeight(math.ceil(self.document().size().height()) + 1)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if event.size().width() != event.oldSize().width():
            self._fit()

    def wheelEvent(self, event):
        event.ignore()                          # it is the card's page that scrolls
