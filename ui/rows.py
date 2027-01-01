"""
ui/rows.py — one look for the app's lists: a file, a document, a notebook, an old question.

A row says on two lines what it is, with a picture of its kind at the left and what is
short at the right (pages, a date); with less room it says the same on one. A view keeps its
items, their roles and its signals: only the drawing is here, from what `describe` says of
an index.

    self._rows = rows.dress(self.tree, self._describe)        # _describe(index) -> Row or None
    self._rows.set_one_line(True)

A tree whose items carry their Row, as `row`, needs nothing to describe them.

In a view whose items can be ticked the picture turns into a box under the mouse, as in
Outlook; a click on it ticks the row, and so does the space bar. TickAll, over the list,
ticks them all.
"""
from __future__ import annotations

import os
import re
from datetime import date
from typing import Callable, NamedTuple

from PySide6.QtCore import QEvent, QModelIndex, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import QAbstractItemView, QCheckBox, QStyle, QStyledItemDelegate, QTreeView, QTreeWidget

from core import doc_category, doc_naming
from ui import icons, themes

MONTHS = ("January", "February", "March", "April", "May", "June", "July",
          "August", "September", "October", "November", "December")


def natural(text: str) -> list:
    """Sort key that reads numbers as numbers: "VP1-…-9" before "VP1-…-10"."""
    return [(0, int(p), "") if p.isdigit() else (1, 0, p.casefold()) for p in re.split(r"(\d+)", text) if p]


def day(when: date, today: date) -> str:
    """A day as a row says it: "31 Dec", with its year when that is another one."""
    shown = f"{when.day} {MONTHS[when.month - 1][:3]}"
    return shown if when.year == today.year else f"{shown} {when.year}"


class Row(NamedTuple):
    title: str
    under: str = ""                 # read second
    picture: str = "file-text"
    tint: str = "ink3"              # the picture's colour (themes.colour), and thinned its tile's
    chips: tuple = ()               # short things at the right: page numbers
    side: str = ""                  # at the right in small letters, "one\nthe other" at the end of each line
    badge: str = ""                 # beside the title, in amber
    faint: bool = False             # found, but not quite what was asked for
    heading: bool = False           # a name over the rows after it


def document(name: str, path: str, category: str, revision: str = "", **more) -> Row:
    """A document of the library: its title, and under it its number, or its folder where that
    is all its name says. `category` is a key of core/doc_category.py."""
    kind, number, title = doc_category.BY_KEY[category], doc_naming.shown(name)[0], doc_naming.title(name)
    if not number or number in title:
        number = os.path.basename(os.path.dirname(path))
    return Row(title, "   ".join(filter(None, (number, f"Rev {revision}" if revision else ""))), kind.picture, kind.tint, **more)


class Rows(QStyledItemDelegate):
    TWO, ONE, HEAD = 54, 30, 32     # how high a row is

    def __init__(self, view: QAbstractItemView, describe: Callable[[QModelIndex], Row | None], one_line: bool):
        super().__init__(view)
        self._describe, self._one = describe, one_line

    def set_one_line(self, on: bool) -> None:
        self._one = on
        view = self.parent()
        view.verticalScrollBar().setSingleStep(self.ONE if on else self.TWO // 2)
        view.scheduleDelayedItemsLayout()

    def sizeHint(self, option, index):
        row = self._describe(index)
        return QSize(120, self.HEAD if row is not None and row.heading else self.ONE if self._one else self.TWO)

    # ── drawing ──────────────────────────────────────────────────────────
    def paint(self, p: QPainter, option, index):
        row = self._describe(index) if index.column() == 0 else None
        if row is None:
            return
        c, room = themes.now(), QRectF(option.rect).adjusted(6, 1, -6, -1)
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        if row.heading:
            p.setFont(self._font(option, 12, bold=True))
            p.setPen(QColor(c.ink3))
            p.drawText(room.adjusted(8, 6, -8, 0), Qt.AlignVCenter | Qt.AlignLeft, row.title)
            p.restore()
            return
        on, over = bool(option.state & QStyle.State_Selected), bool(option.state & QStyle.State_MouseOver)
        if on or over:
            p.setPen(Qt.NoPen)
            fill = QColor(c.soft if on else c.accent)
            if not on:
                fill.setAlpha(13)
            p.setBrush(fill)
            p.drawRoundedRect(room, 8, 8)
        if on:
            p.setBrush(QColor(c.accent))
            p.drawRoundedRect(QRectF(room.left() + 1, room.center().y() - 9, 3, 18), 1.5, 1.5)
        tile = self._tile(option.rect)
        ticked = index.data(Qt.CheckStateRole)
        ticked = None if ticked is None else Qt.CheckState(ticked)
        if ticked is not None and (over or ticked != Qt.Unchecked):
            self._paint_tick(p, tile, ticked)
        else:
            self._paint_picture(p, tile, row)
        left = tile.right() + 11
        self._paint_words(p, option, row, QRectF(left, room.top(), 0, room.height()),
                          *(edge - left - 8 for edge in self._paint_right(p, option, row, room, on)))
        p.restore()

    @staticmethod
    def _font(option, size: int, bold: bool = False, italic: bool = False) -> QFont:
        font = QFont(option.font)
        font.setPixelSize(size)
        font.setItalic(italic)
        if bold:
            font.setWeight(QFont.DemiBold)
        return font

    def _tile(self, rect: QRect) -> QRectF:
        side = 20 if self._one else 34
        return QRectF(rect.left() + 17, rect.center().y() - side / 2 + 0.5, side, side)

    def _paint_picture(self, p, tile: QRectF, row: Row) -> None:
        tint, side = QColor(themes.colour(row.tint)), 16 if self._one else 19
        if not self._one:
            thin = QColor(tint)
            thin.setAlpha(60 if themes.now().dark else 30)
            p.setPen(Qt.NoPen)
            p.setBrush(thin)
            p.drawRoundedRect(tile, 9, 9)
        at = QRect(0, 0, side, side)
        at.moveCenter(tile.center().toPoint())
        p.drawPixmap(at, icons.pixmap(row.picture, tint.name(), side))

    def _paint_tick(self, p, tile: QRectF, ticked) -> None:
        c, box = themes.now(), QRectF(0, 0, 18, 18)
        box.moveCenter(tile.center())
        on = ticked != Qt.Unchecked
        p.setPen(QPen(QColor(c.accent if on else c.ink3), 1.2))
        p.setBrush(QColor(c.accent if on else c.field))
        p.drawRoundedRect(box, 5, 5)
        if on:
            p.drawPixmap(box.toRect().adjusted(2, 2, -2, -2),
                         icons.pixmap("check" if ticked == Qt.Checked else "minus", c.on_accent, 14))

    def _paint_right(self, p, option, row: Row, room: QRectF, on: bool) -> tuple:
        """The chips and the small letters, from the right; where the title and the line under
        it have to end."""
        c, right = themes.now(), room.right() - 10
        p.setFont(self._font(option, 12))
        metrics, spare = p.fontMetrics(), 0
        if row.side:
            parts = row.side.split("\n")
            if self._one:
                parts = ["   ".join(t for t in parts if t)]
            wide = max(metrics.horizontalAdvance(t) for t in parts)
            p.setPen(QColor(c.ink3))
            for i, text in enumerate(parts):
                step = 0 if len(parts) == 1 else (i * 2 - 1) * 10
                p.drawText(QRectF(right - wide, room.top() + step, wide, room.height()), Qt.AlignVCenter | Qt.AlignRight, text)
            right -= wide + 12
            spare = 0 if parts[0] or row.chips else wide + 12       # nothing at the end of the first line
        shown = list(row.chips[:4]) + (["…"] if len(row.chips) > 4 else [])
        for text in reversed(shown):
            wide = metrics.horizontalAdvance(text) + 14
            box = QRectF(right - wide, room.center().y() - 10.5, wide, 21)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(c.card if on else c.soft))
            p.drawRoundedRect(box, 6, 6)
            p.setPen(QColor(c.accent))
            p.drawText(box, Qt.AlignCenter, text)
            right -= wide + 5
        return right + spare, right

    def _paint_words(self, p, option, row: Row, room: QRectF, wide: float, wide_under: float) -> None:
        c = themes.now()
        room.setWidth(wide)
        font = self._font(option, 13 if self._one else 14, italic=row.faint)
        metrics, small = QFontMetrics(font), self._font(option, 12)
        beside = QFontMetrics(small)
        badge = beside.horizontalAdvance(row.badge) + 12 if row.badge else 0
        under = 0
        if self._one and row.under:         # at the right of the title, which takes the room first
            left = room.width() - metrics.horizontalAdvance(row.title) - badge - 22
            under = int(min(beside.horizontalAdvance(row.under), max(left, room.width() * 0.25)))
        first = QRectF(room) if self._one or not row.under else QRectF(room.left(), room.top() + 6, room.width(), 21)
        title = metrics.elidedText(row.title, Qt.ElideRight, max(20, int(first.width()) - badge - (under + 14 if under else 0) - (8 if badge else 0)))
        p.setFont(font)
        p.setPen(QColor(c.ink3 if row.faint else c.ink))
        p.drawText(first, Qt.AlignVCenter | Qt.AlignLeft, title)
        p.setFont(small)
        if badge:
            box = QRectF(first.left() + metrics.horizontalAdvance(title) + 8, first.center().y() - 9, badge, 18)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(c.amber_bg))
            p.drawRoundedRect(box, 5, 5)
            p.setPen(QColor(c.amber))
            p.drawText(box, Qt.AlignCenter, row.badge)
        p.setPen(QColor(c.ink3))
        if self._one:
            p.drawText(first, Qt.AlignVCenter | Qt.AlignRight, beside.elidedText(row.under, Qt.ElideLeft, under))
        elif row.under:
            p.drawText(first.translated(0, 21), Qt.AlignVCenter | Qt.AlignLeft,
                       beside.elidedText(row.under, Qt.ElideMiddle, int(wide_under)))

    # ── ticking ──────────────────────────────────────────────────────────
    def editorEvent(self, event, model, option, index):
        if index.data(Qt.CheckStateRole) is None or not index.flags() & Qt.ItemIsUserCheckable:
            return False
        if event.type() == QEvent.KeyPress:
            hit = event.key() in (Qt.Key_Space, Qt.Key_Select)
        else:
            hit = event.type() == QEvent.MouseButtonRelease and event.button() == Qt.LeftButton \
                and self._tile(option.rect).adjusted(-10, -8, 6, 8).contains(event.position())
        if not hit:
            return False
        ticked = Qt.CheckState(index.data(Qt.CheckStateRole)) != Qt.Unchecked
        return model.setData(index, Qt.Unchecked if ticked else Qt.Checked, Qt.CheckStateRole)


def dress(view: QAbstractItemView, describe: Callable[[QModelIndex], Row | None] | None = None, one_line: bool = False) -> Rows:
    """Let `view` show its items as rows. A tree loses its headings and its other columns:
    what they hold is still there for the code that reads it."""
    view.setObjectName("rows")
    view.setMouseTracking(True)
    view.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
    view.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    view.setEditTriggers(QAbstractItemView.NoEditTriggers)
    if isinstance(view, QTreeView):
        view.setHeaderHidden(True)
        view.setRootIsDecorated(False)
        view.setIndentation(0)
        view.setAllColumnsShowFocus(True)
        for column in range(1, view.model().columnCount()):
            view.setColumnHidden(column, True)
        view.header().setStretchLastSection(False)
        view.header().setSectionResizeMode(0, view.header().ResizeMode.Stretch)
    # While a tree is being cleared its items are there still, without what Python put on them.
    drawn = Rows(view, describe or (lambda index: getattr(view.itemFromIndex(index), "row", None)), one_line)
    view.setItemDelegate(drawn)
    drawn.set_one_line(one_line)
    return drawn


class TickAll(QCheckBox):
    """Over a tree whose rows can be ticked: how many they are and how many of them are ticked. A
    click ticks those in sight, or takes every tick off."""
    changed = Signal()                          # by a click here; a tick on a row the tree tells itself

    def __init__(self, tree: QTreeWidget, one: str):
        super().__init__()
        self._tree, self._one = tree, one       # what a row is: "notebook"
        self.setProperty("ink", "2")
        self.setTristate(True)
        self.clicked.connect(lambda _checked: self._tick())
        tree.itemChanged.connect(lambda _item, _column: self.count())
        self.count()

    def nextCheckState(self):
        self.setCheckState(Qt.Unchecked if self.checkState() == Qt.Checked else Qt.Checked)

    def _items(self) -> list:
        items = (self._tree.topLevelItem(i) for i in range(self._tree.topLevelItemCount()))
        return [item for item in items if item.flags() & Qt.ItemIsUserCheckable]

    def ticked(self) -> list:
        return [item for item in self._items() if item.checkState(0) == Qt.Checked]

    def _tick(self) -> None:
        on = self.checkState()
        self._tree.blockSignals(True)
        for item in self._items():
            if on == Qt.Unchecked or not item.isHidden():
                item.setCheckState(0, on)
        self._tree.blockSignals(False)
        self.count()
        self.changed.emit()

    def count(self) -> None:
        """Say it anew: rows were added, taken away, hidden or ticked."""
        items, ticked = self._items(), len(self.ticked())
        seen = [item for item in items if not item.isHidden()]
        some = f"{len(seen)} of " if len(seen) < len(items) else ""
        self.setText(f"{ticked} of {len(items)} ticked" if 0 < ticked < len(items) else
                     f"{some}{len(items)} {self._one}{'' if len(items) == 1 else 's'}")
        self.setCheckState(Qt.Unchecked if not ticked else
                           Qt.Checked if all(item.checkState(0) == Qt.Checked for item in seen) else Qt.PartiallyChecked)
        self.setEnabled(bool(seen))
