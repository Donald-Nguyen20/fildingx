"""
ui/side_bar.py — the bar at the left of the main window: the colours, the four tabs, the panels.

The tabs are one group, one of them always lit. The panels (Containers, Tools, Add-ons) open
beside whatever tab is in front, so their buttons light up on their own, and a second click
closes the panel again. Config LLM opens a dialog: its button never stays lit.
"""
from __future__ import annotations

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QIcon, QLinearGradient, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QButtonGroup, QFrame, QMenu, QPushButton, QVBoxLayout

from ui import icons, themes

TABS = (("search", "File Search"), ("database", "DB Search"), ("notebook-pen", "NotebookLM"), ("brain", "Data Brain"))
PANELS = (("folders", "Containers"), ("wrench", "Tools"), ("puzzle", "Add-ons"))


class BarButton(QPushButton):
    """A picture over a small caption."""

    def __init__(self, picture: str, caption: str, tip: str = "", checkable: bool = True):
        super().__init__(checkable=checkable, toolTip=tip or caption, accessibleName=caption)
        self._picture, self._caption = picture, caption
        self.setFixedSize(84, 62)
        self.setCursor(Qt.PointingHandCursor)

    def paintEvent(self, event):
        c, p = themes.now(), QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        tile, on = QRectF(self.rect()).adjusted(3, 2, -3, -2), self.isChecked()
        if on:
            p.setBrush(QColor(c.rail_on))
            p.drawRoundedRect(tile, 10, 10)
            p.setBrush(QColor(c.accent))
            p.drawRoundedRect(QRectF(tile.left(), tile.center().y() - 10, 3, 20), 1.5, 1.5)
        elif self.underMouse():
            p.setBrush(QColor(255, 255, 255, 130 if c.glow else 26))
            p.drawRoundedRect(tile, 10, 10)
        ink = (c.rail_on_ink or c.accent) if on else c.rail_ink
        p.drawPixmap(int(tile.center().x()) - 11, int(tile.top()) + 9, icons.pixmap(self._picture, ink, 23))
        font = QFont(self.font())
        font.setPixelSize(11)
        font.setWeight(QFont.DemiBold if on else QFont.Normal)
        p.setFont(font)
        p.setPen(QColor(ink))
        p.drawText(tile.adjusted(0, 34, 0, -5), Qt.AlignCenter, self._caption)
        p.end()


class SideBar(QFrame):
    tab_picked = Signal(int)
    panel_picked = Signal(int)
    settings_asked = Signal()
    colours_picked = Signal(object)             # a themes.Palette

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedWidth(92)
        col = QVBoxLayout(self)
        col.setContentsMargins(4, 14, 4, 10)
        col.setSpacing(4)
        self._colours = QPushButton(toolTip="Colours")
        self._colours.setFixedSize(40, 40)
        self._colours.setCursor(Qt.PointingHandCursor)
        self._colours.setIcon(icons.icon("palette", "on_accent"))
        self._colours.setProperty("kind", "primary")
        self._colours.setStyleSheet("border-radius:12px; padding:0;")
        self._colours.clicked.connect(self._show_colours)
        col.addWidget(self._colours, 0, Qt.AlignHCenter)
        col.addSpacing(10)

        self._tabs = QButtonGroup(self)
        for i, (picture, name) in enumerate(TABS):
            button = BarButton(picture, name)
            self._tabs.addButton(button, i)
            col.addWidget(button)
        self._tabs.idClicked.connect(self.tab_picked)
        col.addStretch(1)

        self._panels = []
        for i, (picture, name) in enumerate(PANELS):
            button = BarButton(picture, name)
            button.clicked.connect(lambda _checked=False, i=i: self.panel_picked.emit(i))
            self._panels.append(button)
            col.addWidget(button)
        config = BarButton("settings", "Config LLM", "The language models the app uses, and their keys", checkable=False)
        config.clicked.connect(lambda _checked=False: self.settings_asked.emit())
        col.addWidget(config)
        self.show_tab(0)

    def show_tab(self, index: int) -> None:
        self._tabs.button(index).setChecked(True)

    def show_panel(self, index: int) -> None:
        """Light the button of the panel that is open; -1 for none."""
        for i, button in enumerate(self._panels):
            button.setChecked(i == index)

    def _show_colours(self) -> None:
        menu = QMenu(self)
        light = True
        for palette in themes.PALETTES:             # the light ones first
            if light and palette.dark:
                menu.addSeparator()
                light = False
            action = menu.addAction(_swatch(palette), palette.name)
            action.triggered.connect(lambda _checked=False, p=palette: self.colours_picked.emit(p))
        menu.exec(self._colours.mapToGlobal(self._colours.rect().bottomLeft()))

    def paintEvent(self, event):
        c, p = themes.now(), QPainter(self)
        fall = QLinearGradient(0, 0, 0, self.height())
        for at, colour in enumerate(c.rail):
            shade = QColor(colour)
            shade.setAlpha(150 if c.glow else 255)      # over the lights of the page
            fall.setColorAt(at, shade)
        p.fillRect(self.rect(), fall)
        p.end()


def _swatch(palette: themes.Palette) -> QIcon:
    """The colours of a palette in small, ringed where it is the one in use."""
    drawn = QPixmap(44, 44)
    drawn.setDevicePixelRatio(2)
    drawn.fill(Qt.transparent)
    p = QPainter(drawn)
    p.setRenderHint(QPainter.Antialiasing)
    used = palette.key == themes.now().key
    p.setPen(QPen(QColor(palette.accent if used else palette.line), 2 if used else 1))
    p.setBrush(QColor(palette.page))
    p.drawEllipse(QRectF(1.5, 1.5, 19, 19))
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(palette.accent))
    p.drawEllipse(QRectF(6, 6, 10, 10))
    p.end()
    return QIcon(drawn)
