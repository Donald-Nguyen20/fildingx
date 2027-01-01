"""
ui/kit.py — the pieces every tab and window of the app is put together from.

A page (Page) carries cards (Card); a splitter between two cards folds the left one away
(FoldSplitter). A list has chips over it that show one kind of row (Chips) and a menu that
orders it (SortButton); two or three ways of doing one thing stand side by side (Segments).
A dot pulses beside what is being worked on (Pulse). How each of them looks is in ui/themes.py, and the rows of a list are in ui/rows.py.
"""
from __future__ import annotations

import ctypes
import math
import sys

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPalette, QPen, QPixmap
from PySide6.QtWidgets import (QButtonGroup, QDialog, QFrame, QHBoxLayout, QLabel, QLayout, QMainWindow, QMenu, QPushButton,
                               QSizePolicy, QSplitter, QSplitterHandle, QVBoxLayout, QWidget)

from ui import icons, themes

GAP = 12                    # between two cards, and between a card and the window's edge


# ── Buttons and labels ───────────────────────────────────────────────────────

def button(text: str = "", picture: str = "", slot=None, tip: str = "", kind: str = "", checkable: bool = False) -> QPushButton:
    """A push button; `kind` as ui/themes.py knows it (primary, quiet, danger, link, chip, part,
    mode, folder, or none). `slot` is called without the `checked` that Qt hands over."""
    b = QPushButton(text)
    b.setAutoDefault(False)                     # Enter in a field of a dialog presses none
    b.setCursor(Qt.PointingHandCursor)
    b.setCheckable(checkable)
    if kind:
        b.setProperty("kind", kind)
    if picture:
        b.setIcon(icons.icon(picture, {"primary": "on_accent", "danger": "red", "link": "accent", "folder": "amber"}.get(kind, "ink2"),
                             "accent" if kind in ("quiet", "part") else "on_accent"))
        b.setIconSize(QSize(20 if text else 17, 17))        # wider than the picture: room before the text
        b.setProperty("bare", not text)                     # as wide as it is high
    if tip:
        b.setToolTip(tip)
    if slot is not None:
        b.clicked.connect(lambda _checked=False: slot())
    return b


def label(text: str = "", ink: str = "", wrap: bool = False) -> QLabel:
    """A line of text; `ink` is 2 or 3 for what is read second or third, "title" for a card's
    heading, "large" for the name of what a page is about, or green, amber, red."""
    shown = QLabel(text)
    if ink:
        shown.setProperty("ink", ink)
    shown.setWordWrap(wrap)
    return shown


def set_ink(shown: QLabel, ink: str) -> None:
    """Give a label another ink than it was made with."""
    shown.setProperty("ink", ink)
    shown.style().unpolish(shown)
    shown.style().polish(shown)


class Elided(QLabel):
    """A line that gives up its end where there is no room for the whole of it; its beginning,
    with Qt.ElideLeft for `cut`."""
    cut = Qt.ElideRight

    def minimumSizeHint(self):
        return QSize(min(28, self.sizeHint().width()), super().minimumSizeHint().height())

    def paintEvent(self, event):
        p, room = QPainter(self), self.contentsRect()
        p.setPen(self.palette().color(QPalette.WindowText))
        p.drawText(room, Qt.AlignVCenter | Qt.AlignLeft,
                   self.fontMetrics().elidedText(self.text(), self.cut, room.width()))


class Shown(Elided):
    """A box that says what is in use, and is not for typing: as wide as what it says, no wider
    than `most`. Pointed at, it says the `whole` of it."""

    def __init__(self, most: int):
        super().__init__()
        self.setObjectName("shown")
        self.setMaximumWidth(most)
        self.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)

    def say(self, text: str, whole: str = "", ink: str = "", cut=Qt.ElideRight) -> None:
        self.cut = cut
        self.setText(text)
        self.setToolTip(whole)
        set_ink(self, ink)


class Pill(QPushButton):
    """A button that says what is in use: a picture, its name, and in grey what there is to say
    of it. A click opens its menu, to choose something else."""

    def __init__(self, picture: str):
        super().__init__()
        self._picture, self._ink = picture, ""
        self._name, self._more = Elided(), Elided()
        self._name.setStyleSheet("font-weight: 600")
        self._more.setProperty("ink", "2")
        for shown in (self._name, self._more):
            shown.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setLayout(line(self._name, (self._more, 1), gap=8, margins=(36, 0, 30, 0)))
        self.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)      # it gives way where there is little room
        self.setCursor(Qt.PointingHandCursor)
        self.setAutoDefault(False)

    def say(self, name: str, more: str = "", ink: str = "") -> None:
        """`ink` is green, amber or red, for the picture and the name, or 3 for nothing in use."""
        self._ink = ink
        self._name.setText(name)
        set_ink(self._name, ink)
        self._more.setText(more)
        self._more.setVisible(bool(more))
        self.updateGeometry()
        self.update()

    def sizeHint(self):
        return QSize(self.layout().sizeHint().width(), 34)

    def minimumSizeHint(self):
        return QSize(self.layout().minimumSize().width(), 34)

    def paintEvent(self, event):
        super().paintEvent(event)
        ink, p = {"": "accent", "3": "ink3"}.get(self._ink, self._ink), QPainter(self)
        p.drawPixmap(12, (self.height() - 17) // 2, icons.pixmap(self._picture, getattr(themes.now(), ink), 17))
        p.drawPixmap(self.width() - 24, (self.height() - 13) // 2, icons.pixmap("chevron-down", themes.now().ink3, 13))


def rule() -> QFrame:
    """A thin line between two parts of a card."""
    return QFrame(objectName="rule")


def line(*widgets, gap: int = 8, margins: tuple = (0, 0, 0, 0)) -> QHBoxLayout:
    """Widgets side by side; None is where the free room goes, and (widget, n) takes n shares of it."""
    row = QHBoxLayout()
    row.setSpacing(gap)
    row.setContentsMargins(*margins)
    for w in widgets:
        if w is None:
            row.addStretch(1)
        else:
            w, share = w if isinstance(w, tuple) else (w, 0)
            (row.addLayout if isinstance(w, QLayout) else row.addWidget)(w, share)
    return row


class Pulse(QWidget):
    """A green dot that pulses for as long as it is shown: something is being worked on. Its
    timer runs only then: it stops when the tab is left and starts again when it comes back."""

    def __init__(self):
        super().__init__()
        self.setFixedSize(34, 34)
        self._phase = 0.0
        self._timer = QTimer(self, interval=33, timeout=self._tick)     # 30 frames a second

    def showEvent(self, event):
        super().showEvent(event)
        self._timer.start()

    def hideEvent(self, event):
        super().hideEvent(event)
        self._timer.stop()

    def _tick(self):
        self._phase = (self._phase + 0.12) % (2 * math.pi)
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        middle, beat = QPointF(self.width() / 2, self.height() / 2), (math.sin(self._phase) + 1) / 2
        green = QColor(themes.now().green)
        for ring in range(3):
            green.setAlpha(int(90 * (1 - ring / 3) * (0.3 + 0.7 * beat)))
            p.setBrush(green)
            p.drawEllipse(middle, 7 + ring * 3 + beat * 2.5, 7 + ring * 3 + beat * 2.5)
        green.setAlpha(255)
        p.setBrush(green)
        p.drawEllipse(middle, 5, 5)


# ── The page and its cards ───────────────────────────────────────────────────

class Page(QWidget):
    """What the cards lie on. Its lights are drawn once for a size and a palette, because every
    row that is drawn again on a card that lets them through asks for them."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._drawn = self._for = None

    def paintEvent(self, event):
        ratio = self.devicePixelRatioF()
        wanted = self.size(), ratio, themes.now().key
        if wanted != self._for:
            self._drawn, self._for = QPixmap(self.size() * ratio), wanted
            self._drawn.setDevicePixelRatio(ratio)
            p = QPainter(self._drawn)
            themes.paint_page(p, self.rect())
            p.end()
        QPainter(self).drawPixmap(0, 0, self._drawn)


class Card(QFrame):
    """A sheet with round corners and a soft shadow, both inside the widget's own edge, so
    that no effect has to draw what lies on it a second time. `col` stacks what it holds."""
    EDGE = 3                                    # the shadow's room

    def __init__(self, margins: tuple = (0, 0, 0, 0), gap: int = 9):
        super().__init__()
        self.col = QVBoxLayout(self)
        self.col.setContentsMargins(*(m + self.EDGE for m in margins))
        self.col.setSpacing(gap)

    def paintEvent(self, event):
        paint_card(QPainter(self), QRectF(self.rect()).adjusted(self.EDGE, self.EDGE - 1, -self.EDGE, -self.EDGE - 1))


def paint_card(p: QPainter, box: QRectF, radius: int = 12) -> None:
    c = themes.now()
    p.setRenderHint(QPainter.Antialiasing)
    p.setBrush(Qt.NoBrush)
    for spread, alpha in ((0.5, 14), (1.5, 9), (2.5, 5)):
        shade = QColor(c.shadow)
        shade.setAlpha(alpha * (3 if c.dark else 1))
        p.setPen(QPen(shade, 1.2))
        p.drawRoundedRect(box.adjusted(-spread, -spread + 1, spread, spread + 1), radius + spread, radius + spread)
    sheet = QColor(c.card)
    sheet.setAlpha(c.glass)
    p.setPen(QPen(QColor(c.line), 1))
    p.setBrush(sheet)
    p.drawRoundedRect(box.adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)


class FoldSplitter(QSplitter):
    """Cards side by side, a list first. The gap after it is dragged to share the width, and
    the arrow in the gap folds the list away and brings it back. Until it is dragged the list
    has its `share` of the window, whatever size that is given, within `least` and `most`."""

    def __init__(self, share: float = 0.37, least: int = 460, most: int = 900):
        super().__init__(Qt.Horizontal)
        self.setHandleWidth(GAP)
        self._share, self._least, self._most, self._folded = share, least, most, False
        self.splitterMoved.connect(self._dragged)

    def createHandle(self):
        return _Handle(self.orientation(), self)

    def folded(self) -> bool:
        return self._folded

    def fold(self) -> None:
        self._folded = not self._folded
        self.deal()

    def deal(self) -> None:
        """Give the list its share of the width, and the card after it the rest."""
        sizes = self.sizes()
        if len(sizes) < 2 or self.widget(1).isHidden():
            return
        room = sizes[0] + sizes[1]
        sizes[0] = 0 if self._folded else min(max(int(self.width() * self._share), self._least), self._most, room)
        sizes[1] = room - sizes[0]
        self.setSizes(sizes)

    def _dragged(self, at: int, handle: int) -> None:
        if handle == 1:
            self._folded = at == 0
            if at:
                self._share, self._most = at / self.width(), self.width()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.deal()


class _Handle(QSplitterHandle):
    """It asks parentWidget() for the splitter: Qt's own splitter() makes PySide take the splitter for a
    child of the handle, and it was then thrown away with all that stands in it."""
    _pressed = None

    def _arrow(self) -> QRect:
        """Where the arrow is, on the handle after the first card only."""
        if self.parentWidget().indexOf(self) != 1:
            return QRect()
        return QRect(0, self.height() // 2 - 26, self.width(), 52)

    def mousePressEvent(self, event):
        self._pressed = event.globalPosition().toPoint()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        super().mouseReleaseEvent(event)
        held, self._pressed = self._pressed, None
        still = held is not None and (event.globalPosition().toPoint() - held).manhattanLength() < 3
        if still and self._arrow().contains(event.position().toPoint()):
            self.parentWidget().fold()

    def event(self, event):
        if event.type() in (QEvent.HoverEnter, QEvent.HoverMove, QEvent.HoverLeave):
            on = event.type() != QEvent.HoverLeave and self._arrow().contains(event.position().toPoint())
            self.setCursor(Qt.PointingHandCursor if on else Qt.SplitHCursor)
            self.setToolTip(("Show the list again" if self.parentWidget().folded() else "Fold the list away") if on else "")
            self.update()
        return super().event(event)

    def paintEvent(self, event):
        spot = self._arrow()
        if spot.isNull():
            return
        c, p = themes.now(), QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        over = self.underMouse()
        if over:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(c.soft))
            p.drawRoundedRect(QRectF(spot).adjusted(0.5, 0, -0.5, 0), 5, 5)
        p.drawPixmap(spot.center().x() - 6, spot.center().y() - 6,
                     icons.pixmap("chevron-right" if self.parentWidget().folded() else "chevron-left",
                                  c.accent if over else c.ink3, 13))
        p.end()


# ── Over a list ──────────────────────────────────────────────────────────────

class Flow(QLayout):
    """Widgets one after another, on as many lines as the width asks for."""

    def __init__(self, gap: int = 6, down: int = 6):
        super().__init__()
        self._items, self._gap, self._down = [], gap, down
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item): self._items.append(item)
    def count(self): return len(self._items)
    def itemAt(self, i): return self._items[i] if 0 <= i < len(self._items) else None
    def takeAt(self, i): return self._items.pop(i) if 0 <= i < len(self._items) else None
    def hasHeightForWidth(self): return True
    def heightForWidth(self, width): return self._place(QRect(0, 0, width, 0), False)
    def sizeHint(self): return self.minimumSize()

    def minimumSize(self):
        wide = max((i.sizeHint().width() for i in self._items), default=0)
        return QSize(wide, max((i.sizeHint().height() for i in self._items), default=0))

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._place(rect, True)

    def _place(self, rect: QRect, move: bool) -> int:
        """Put the widgets in their places, or only say how high they would stand."""
        x, y, high = rect.x(), rect.y(), 0
        for item in self._items:
            if item.widget() is not None and item.widget().isHidden():
                continue
            size = item.sizeHint()
            if x > rect.x() and x + size.width() > rect.right() + 1:
                x, y, high = rect.x(), y + high + self._down, 0
            if move:
                item.setGeometry(QRect(QPoint(x, y), size))
            x, high = x + size.width() + self._gap, max(high, size.height())
        return y + high - rect.y()


class FlowBox(QWidget):
    """A widget for a Flow: it is as high as its lines."""

    def __init__(self, gap: int = 6, down: int = 6):
        super().__init__()
        self.setLayout(Flow(gap, down))
        policy = QSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

    def add(self, widget: QWidget) -> None:
        self.layout().addWidget(widget)

    def clear(self) -> None:
        while (item := self.layout().takeAt(0)) is not None:
            item.widget().hide()
            item.widget().deleteLater()


class Chips(FlowBox):
    """What the rows of a list are, with how many of each; one picked shows only those."""
    picked = Signal(str)                        # the key of the chip, "" for all

    def __init__(self):
        super().__init__(5, 5)
        self.key = ""
        self._parts, self._group = [], QButtonGroup(self)

    def show_parts(self, parts: list) -> None:
        """`parts` is [(core/doc_category.py's Category, how many)]. The chip that was picked
        stays picked while its kind is among them."""
        if parts == self._parts:
            return
        self._parts = parts
        self.clear()
        if self.key not in {kind.key for kind, _count in parts}:
            self.key = ""
        if len(parts) > 1:
            for kind, count in [(None, sum(count for _kind, count in parts)), *parts]:
                key, name = (kind.key, kind.label) if kind else ("", "All")
                chip = button(f"{name.replace('&', '&&')}  {count:,}", tip=kind.tip if kind else "", kind="chip", checkable=True)
                if kind:
                    chip.setIcon(icons.icon(kind.picture, kind.tint))
                    chip.setIconSize(QSize(18, 15))
                chip.setChecked(key == self.key)
                chip.clicked.connect(lambda _checked=False, k=key: self._pick(k))
                self._group.addButton(chip)
                self.add(chip)
        self.setVisible(len(parts) > 1)
        self.updateGeometry()

    def _pick(self, key: str) -> None:
        self.key = key
        self.picked.emit(key)


class SortButton(QPushButton):
    """The order of a list, in a menu; the one in use picked again runs the other way."""
    changed = Signal(str, bool)                 # its key, and whether it runs backwards

    def __init__(self, orders: dict, key: str = "", backwards: bool = False, parent=None):
        super().__init__(parent)
        self.setProperty("kind", "quiet")
        self.setCursor(Qt.PointingHandCursor)
        self.setIcon(icons.icon("sort", on="accent"))
        self.setToolTip("Order of the list")
        self._orders, menu = orders, QMenu(self)
        for k, name in orders.items():
            menu.addAction(name).triggered.connect(lambda _checked=False, k=k: self._pick(k))
        menu.aboutToShow.connect(self._mark)
        self.setMenu(menu)
        self.set_order(key if key in orders else next(iter(orders)), backwards)

    def set_order(self, key: str, backwards: bool = False) -> None:
        self.key, self.backwards = key, bool(backwards)
        self.setText(self._orders[key])

    def _mark(self) -> None:
        for action, key in zip(self.menu().actions(), self._orders):
            action.setIcon(icons.icon("arrow-up" if self.backwards else "arrow-down", "accent")
                           if key == self.key else icons.icon("blank"))

    def _pick(self, key: str) -> None:
        self.set_order(key, key == self.key and not self.backwards)
        self.changed.emit(self.key, self.backwards)


class Segments(QFrame):
    """A few ways of doing one thing, side by side, one of them in use."""
    picked = Signal(str)

    def __init__(self, parts: list, key: str = "", parent=None):
        """`parts` is [(key, label, tooltip)]."""
        super().__init__(parent, objectName="segments")
        self._buttons, group = {}, QButtonGroup(self)
        row = line(gap=2, margins=(3, 3, 3, 3))
        for k, name, tip in parts:
            b = self._buttons[k] = button(name, tip=tip, kind="part", checkable=True, slot=lambda k=k: self.picked.emit(k))
            group.addButton(b)
            row.addWidget(b)
        self.setLayout(row)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self._buttons[key or parts[0][0]].setChecked(True)

    def key(self) -> str:
        return next(k for k, b in self._buttons.items() if b.isChecked())

    def choose(self, key: str) -> None:
        """As if it had been clicked."""
        if key != self.key():
            self._buttons[key].click()


# ── The window ───────────────────────────────────────────────────────────────

class Window(QDialog):
    """A window beside the app's own; a `large` one can be made as large as the screen. `col`
    stacks what it holds."""

    def __init__(self, title: str = "", parent=None, large: bool = True):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setWindowFlag(Qt.WindowMaximizeButtonHint, large)
        self.col = QVBoxLayout(self)
        self.col.setContentsMargins(16, 14, 16, 14)
        self.col.setSpacing(GAP)

    def showEvent(self, event):
        super().showEvent(event)
        tint_title_bar(self)


class Toast(QLabel):
    """A line in a window that says what was done, and goes by itself."""

    def __init__(self, window: QWidget):
        super().__init__(window)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.hide()
        self._timer = QTimer(self, singleShot=True, timeout=self.hide)

    def say(self, text: str, msec: int, room: QRect) -> None:
        """Over the lower edge of `room`, a part of the window."""
        c = themes.now()
        self.setStyleSheet(f"background:{c.ink}; color:{c.card}; border-radius:9px; padding:9px 16px;")
        self.setText(text)
        self.setMinimumWidth(0)
        self.setMaximumWidth(max(200, room.width() - 60))
        self.setWordWrap(False)
        self.setWordWrap(self.sizeHint().width() > self.maximumWidth())
        self.resize(self.maximumWidth() if self.wordWrap() else self.sizeHint().width(), 10)
        self.resize(self.width(), self.heightForWidth(self.width()) if self.wordWrap() else self.sizeHint().height())
        self.move(room.center().x() - self.width() // 2, room.bottom() - self.height() - 24)
        self.show()
        self.raise_()
        self._timer.start(msec)


def say(widget: QWidget, text: str, msec: int = 4000) -> None:
    """Say what was done, or why it was not, over the lower edge of `widget`."""
    window = widget.window()
    page = window.centralWidget() if isinstance(window, QMainWindow) else window
    room = page.rect() if widget is window else QRect(widget.mapTo(page, QPoint(0, 0)), widget.size())
    (page.findChild(Toast, options=Qt.FindDirectChildrenOnly) or Toast(page)).say(text, msec, room)


def tint_title_bar(window: QWidget) -> None:
    """Windows 11 draws the title bar in the page's colour; older ones leave it as it is."""
    if sys.platform != "win32":
        return
    c = themes.now()
    top = QColor(c.rail[0] if c.glow else c.page)
    for attribute, value in ((20, int(c.dark)), (35, top.red() | top.green() << 8 | top.blue() << 16)):
        setting = ctypes.c_int(value)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(ctypes.c_void_p(int(window.winId())), attribute,
                                                   ctypes.byref(setting), ctypes.sizeof(setting))
