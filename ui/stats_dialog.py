"""
ui/stats_dialog.py — which files were opened how often ("$stats" as a keyword in File Search).
"""
from collections import Counter
from datetime import datetime, timedelta

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QComboBox, QScrollArea, QVBoxLayout, QWidget

from core.file_stats import query_stats
from ui import kit, themes

CELL, GAP, WEEKS = 9, 2, 16             # the squares of the weeks: 16 of them are about four months
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


class _Weeks(QWidget):
    """A square for each day of the last weeks, Monday at the top, the darker the more often
    the file was opened that day."""

    def __init__(self, history: list):
        super().__init__()
        self._opened = Counter(history)         # "2026-12-31": how often
        today = datetime.now().date()
        self._first = today - timedelta(days=today.weekday(), weeks=WEEKS - 1)
        self.setFixedSize(WEEKS * (CELL + GAP) - GAP, 7 * (CELL + GAP) - GAP)
        self.setToolTip(f"Last {WEEKS} weeks")

    def paintEvent(self, _event):
        c, p = themes.now(), QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        for day in range(WEEKS * 7):
            count = self._opened[(self._first + timedelta(days=day)).isoformat()]
            colour = QColor(c.accent if count else c.line2)
            if count:
                colour.setAlpha(min(255, 60 + 50 * count))
            p.setBrush(colour)
            p.drawRoundedRect(day // 7 * (CELL + GAP), day % 7 * (CELL + GAP), CELL, CELL, 2, 2)
        p.end()


class StatsDialog(kit.Window):
    def __init__(self, stats_path: str, parent=None):
        super().__init__("File Open Statistics", parent)
        self.stats_path = stats_path
        self.resize(880, 560)

        year = datetime.now().year
        self.cbo_year, self.cbo_month = QComboBox(), QComboBox()
        self.cbo_year.addItem("All years", 0)
        for y in range(year, year - 6, -1):
            self.cbo_year.addItem(str(y), y)
        self.cbo_year.setCurrentIndex(1 if query_stats(self.stats_path, year=year) else 0)      # in January there is none yet
        self.cbo_month.addItem("All months", 0)
        for i, month in enumerate(MONTHS, 1):
            self.cbo_month.addItem(month, i)
        self.lbl_summary = kit.label("", "2")
        self._list = QScrollArea(widgetResizable=True)
        card = kit.Card(margins=(6, 6, 6, 6))
        card.col.addWidget(self._list)
        self.col.addLayout(kit.line(self.cbo_year, self.cbo_month, None, self.lbl_summary))
        self.col.addWidget(card, 1)
        for box in (self.cbo_year, self.cbo_month):
            box.currentIndexChanged.connect(lambda _index: self.refresh())
        self.refresh()

    def refresh(self):
        found = query_stats(self.stats_path, year=self.cbo_year.currentData() or None,
                            month=self.cbo_month.currentData() or None)
        page = QWidget(objectName="inner")
        col = QVBoxLayout(page)
        col.setContentsMargins(10, 4, 10, 4)
        col.setSpacing(8)
        for rank, row in enumerate(found, 1):
            name = kit.label(row["name"], wrap=True)
            name.setToolTip(row["file"])
            words = QVBoxLayout()
            words.setSpacing(2)
            words.addStretch()
            words.addWidget(name)
            words.addWidget(kit.label(f"Last opened {row['last_open']}", "3"))
            words.addStretch()
            count = kit.label(f"{row['count']}×", "title")
            count.setFixedWidth(56)
            count.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            place = kit.label(str(rank), "3")
            place.setFixedWidth(24)
            col.addLayout(kit.line(place, (words, 1), _Weeks(row.get("history", [])), count, gap=12))
            col.addWidget(kit.rule())
        if not found:
            nothing = kit.label("No file was opened in this time.", "3")
            nothing.setAlignment(Qt.AlignCenter)
            col.addWidget(nothing)
        col.addStretch()
        self._list.setWidget(page)
        self.lbl_summary.setText(f"{len(found)} file{'' if len(found) == 1 else 's'}  ·  opened {sum(r['count'] for r in found)} times")
