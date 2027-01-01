"""
ui/themes.py — the colours of the app, and the one stylesheet made from them.

A Palette names each colour by the job it does: what a card is filled with, what a
link is written in, what a selected row lies on. Widgets that paint themselves read
it from now(); all the others get it through qss(), which is set on the whole
application, so a dialog looks like the window it came from. A colour is written
anywhere else only where the colour itself is the message.

The palette in use is kept in ui_state.json. It is changed with the button at the top
of the bar at the left (ui/main_window.py), or with @colour0 … @colour16 typed as a
keyword in File Search.
"""
from __future__ import annotations

import os
import random
import re
from dataclasses import dataclass

from PySide6.QtCore import QPointF, QRect, QRectF
from PySide6.QtGui import QColor, QFont, QPainter, QPalette, QRadialGradient

import paths
from ui import ui_state

_KEY = "colours"                     # in ui_state.json: the palette's key
FONT = "Segoe UI Variable Text", "Segoe UI"
FONT_BIG = "Segoe UI Variable Display", "Segoe UI"


@dataclass(frozen=True)
class Palette:
    key: str
    name: str
    accent: str                      # buttons, links, what is chosen
    soft: str                        # the accent, thinned: a chosen row, a page's chip
    page: str                        # behind the cards
    rail: tuple                      # the bar at the left, top to bottom
    line: str                        # round a card or a field
    line2: str                       # between two rows
    ink: str
    ink2: str                        # the second thing read
    ink3: str                        # notes, dates, what is off
    rail_ink: str = "#c9dcf2"
    rail_on: str = "#ffffff"         # the tab in front: what its tile is filled with
    rail_on_ink: str = ""            # and its picture and name; the accent
    card: str = "#ffffff"
    glass: int = 255                 # how much of the page a card hides
    field: str = "#ffffff"
    on_accent: str = "#ffffff"
    amber: str = "#8a5200"           # an alarm, a limit
    amber_bg: str = "#fdf0d8"
    red: str = "#c0281b"             # a trip, a fault
    red_bg: str = "#fde8e5"
    green: str = "#1a7a43"           # done, running, in use
    green_bg: str = "#e0f3e6"
    shadow: str = "#12304f"
    bubble: tuple = ()               # behind a question, from one side to the other; the accent
    glow: tuple = ()                 # lights on the page: (x, y, radius, colour, strength), of 1600 x 1000
    dark: bool = False


# The stars of "Moon & Star": small lights, most of them in the gaps between the cards.
_STARS = tuple((x, y, radius, "#ffffff", strength) for x, y, radius, strength in (
    (118, 300, 3, 210), (60, 420, 2.5, 170), (30, 560, 3, 190), (84, 610, 2.5, 150), (230, 7, 3, 200), (395, 9, 2.5, 160),
    (560, 180, 3, 190), (640, 420, 2.5, 150), (700, 90, 3.5, 210), (760, 620, 2.5, 150), (860, 200, 3, 190),
    (905, 760, 3, 170), (980, 110, 2.5, 170), (1040, 480, 2.5, 140), (1120, 240, 3.5, 210), (1190, 690, 3, 170),
    (1260, 90, 3, 200), (1330, 560, 3.5, 190), (1400, 330, 2.5, 170), (1470, 780, 3, 180), (1520, 440, 3, 200),
    (1585, 260, 3, 210), (1590, 640, 2.5, 180)))


def _milky_way() -> tuple:
    """The stars of "Galaxy", the same at every start: thick along the band of light that rises
    from the bottom left to the top right, thin beside it."""
    sky, out = random.Random(11), []
    for n in range(150):
        x = sky.uniform(0, 1600)
        y = 950 - .6 * x + sky.gauss(0, 90 if n < 110 else 420)
        if 0 < y < 1000:
            out.append((x, y, sky.choice((1.6, 1.8, 2.2, 3)), sky.choice(("#ffffff", "#ffe3c4", "#cfd8ff")),
                        sky.randint(90, 200)))
    return tuple(out)


def _rising(seed: int, colours: tuple) -> tuple:
    """Small lights that rise from the bottom of the page, fewer the higher: the sparks of "Ember",
    the bubbles of "Deep Sea". The same at every start."""
    draw = random.Random(seed)
    return tuple((draw.uniform(0, 1600), 1000 - 1000 * draw.random() ** 1.6, draw.choice((2, 2.5, 3, 4)),
                  draw.choice(colours), draw.randint(90, 210)) for _ in range(90))


PALETTES = (
    Palette("dawn", "Dawn", "#2f58c6", "#e3eafc", "#eef2fd", ("#dfeafd", "#e9e6fb"), "#dbe0f0", "#e8ebf6",
            "#17203a", "#50597a", "#666f8f", rail_ink="#50597a", glass=218, bubble=("#7a64d3", "#2f58c6"),
            glow=((180, 60, 900, "#bcd9ff", 235), (1010, -120, 820, "#d9cdfb", 215),
                  (1560, 900, 900, "#ffd3bd", 235), (420, 1060, 760, "#c6efe6", 215))),
    Palette("dusk", "Dusk", "#94356f", "#f8e3ee", "#fbf0f2", ("#dccdf6", "#fbcfc0"), "#ecd9e1", "#f4e7ec",
            "#2a1a30", "#64506a", "#7b667d", rail_ink="#5a4661", glass=218, shadow="#3a1838",
            bubble=("#5b3f9e", "#b0466c"),
            glow=((160, 40, 900, "#cdbdf6", 225), (1040, -120, 820, "#f6bfd6", 215),
                  (1560, 920, 950, "#ffc79c", 225), (420, 1080, 760, "#f9cfc4", 215))),
    Palette("ocean", "Ocean", "#0b67c2", "#e2eefa", "#edf3fa", ("#0a2440", "#10497f"), "#d8e3ee", "#e8eff6",
            "#0f1b29", "#4b5b6e", "#667585"),
    Palette("jade", "Jade", "#0a7770", "#dcf0ec", "#edf5f3", ("#04312f", "#0c5f59"), "#d4e4e0", "#e5efec",
            "#0c2321", "#465d5a", "#5f7471", rail_ink="#c5e3de"),
    Palette("pine", "Pine", "#23753f", "#e1f1e3", "#f1f6ee", ("#14301d", "#27603a"), "#dae6d6", "#e8f0e5",
            "#14231a", "#4c5e51", "#627466", rail_ink="#cbe3cf"),
    Palette("indigo", "Indigo", "#4a45bd", "#e8e7fb", "#f1f1fa", ("#1c1a47", "#3a3591"), "#dddcf0", "#eae9f6",
            "#191833", "#525172", "#6a6987", rail_ink="#d5d3f3"),
    Palette("sakura", "Sakura", "#b02a63", "#fde3ec", "#fff3f6", ("#fbd3e0", "#fce6e4"), "#f2d9e1", "#f8e8ed",
            "#2e1520", "#6b4a57", "#7d5f6b", rail_ink="#654552", glass=218, shadow="#4a1a2e",
            bubble=("#c04a78", "#98306e"),
            glow=((160, 20, 900, "#ffc9da", 225), (1080, -100, 800, "#ffe3ea", 220),
                  (1560, 900, 900, "#fbc0d3", 205), (420, 1060, 760, "#ffe6d9", 220))),
    Palette("sand", "Sand", "#6f4a2c", "#f0e3d0", "#f8f2e7", ("#ecdfc9", "#e2cfb3"), "#e6dac6", "#f0e7d8",
            "#2b2118", "#5f5142", "#6f6150", rail_ink="#57493a", card="#fffdf8", field="#fffefb",
            amber="#a04400", amber_bg="#ffe6c7", shadow="#3d2c18", bubble=("#8a6240", "#6f4a2c")),
    Palette("lavender", "Lavender", "#6a4bb0", "#ebe5f8", "#f5f3fa", ("#ddd3f2", "#e6e4ee"), "#e0dbec", "#ece9f4",
            "#211a33", "#575069", "#6b647d", rail_ink="#544c69", glass=218, shadow="#2a2048",
            bubble=("#7f61c2", "#6a4bb0"),
            glow=((160, 20, 900, "#d9ccf7", 225), (1100, -120, 800, "#e6e4f0", 220),
                  (1560, 920, 900, "#d3c8f0", 210), (420, 1080, 760, "#e3e8f4", 220))),
    Palette("silver", "Silver", "#0a60c4", "#e3ecf8", "#f4f5f7", ("#e6e8ec", "#d9dce1"), "#dcdfe4", "#eaecef",
            "#1b1d21", "#54585f", "#666a72", rail_ink="#4d5158", shadow="#202328"),
    Palette("night", "Night", "#62b4ff", "#1c3750", "#111920", ("#0b1118", "#0f1a26"), "#293744", "#22303b",
            "#e9f0f6", "#a5b4c2", "#8799a5", rail_ink="#a5b4c2", rail_on="#1c3750",
            card="#1a242e", field="#141d26", on_accent="#0b1118", amber="#f5bd66", amber_bg="#3b2d14",
            red="#ff9384", red_bg="#43211d", green="#6fd39a", green_bg="#173526", shadow="#000000",
            bubble=("#1d4a70", "#205b8c"), dark=True),
    Palette("moon", "Moon & Star", "#b4c2ff", "#2d3566", "#0e1230", ("#141a44", "#2a2258"), "#343c6c", "#282f59",
            "#eef0fc", "#b3bada", "#969ec4", rail_ink="#b3bada", rail_on="#2d3566",
            card="#1a2047", field="#151a3c", glass=226, on_accent="#10143a", amber="#f5bd66", amber_bg="#3d2f1c",
            red="#ff9384", red_bg="#46222c", green="#6fd39a", green_bg="#17392f", shadow="#000000",
            bubble=("#3a3f8f", "#5a4a9c"), dark=True,
            glow=((1500, 150, 620, "#e9dfc0", 42), (1500, 150, 130, "#fff3cf", 34), (160, 980, 900, "#4a3a9a", 170),
                  (760, -100, 800, "#2b4a9c", 150), *_STARS)),
    Palette("galaxy", "Galaxy", "#f0a8e4", "#4a2552", "#0c0a1c", ("#1a1136", "#3a1842"), "#43305a", "#33254a",
            "#f5eefa", "#c3b3d2", "#a596b8", rail_ink="#c3b3d2", rail_on="#4a2552",
            card="#1f1633", field="#18112a", glass=226, on_accent="#2a0f2c", amber="#f5bd66", amber_bg="#3f2d1d",
            red="#ff9384", red_bg="#4a1f2a", green="#6fd39a", green_bg="#1b382d", shadow="#000000",
            bubble=("#5a2f8c", "#96397c"), dark=True,
            glow=((220, 820, 420, "#7a3fc0", 110), (560, 620, 400, "#b0459c", 80), (820, 450, 330, "#e0a080", 62),
                  (1100, 290, 400, "#8a4cc8", 90), (1460, 80, 420, "#3f62c8", 110), *_milky_way())),
    Palette("aurora", "Aurora", "#74e3d8", "#17464f", "#07161f", ("#0a2530", "#123b3c"), "#22454f", "#1a3742",
            "#e8f6f5", "#a3c0c3", "#86a5a9", rail_ink="#a3c0c3", rail_on="#17464f",
            card="#10252f", field="#0c1d26", glass=226, on_accent="#06242a", amber="#f5bd66", amber_bg="#3a2e18",
            red="#ff9384", red_bg="#42212a", green="#8be08f", green_bg="#1b3d28", shadow="#000000",
            bubble=("#12655f", "#5a4a9c"), dark=True,
            glow=((120, 300, 420, "#23b98a", 90), (480, 130, 420, "#2fd08f", 95), (800, 250, 330, "#2bc4a4", 70),
                  (1080, 90, 400, "#35c8b0", 85), (1420, 240, 440, "#7a5ad0", 110), (900, -120, 600, "#8a4cc0", 90),
                  *_STARS)),
    Palette("ember", "Ember", "#ff9f5e", "#542c1b", "#170f0d", ("#261411", "#46200f"), "#4a332b", "#392823",
            "#faf0ea", "#cfb5a9", "#b39a8e", rail_ink="#cfb5a9", rail_on="#542c1b",
            card="#281b18", field="#1f1512", glass=226, on_accent="#2b1206", amber="#f3d36b", amber_bg="#413417",
            red="#ff8c9c", red_bg="#4d1f2a", green="#7ed596", green_bg="#21392a", shadow="#000000",
            bubble=("#8a3420", "#a04a17"), dark=True,
            glow=((300, 1080, 620, "#d9481c", 120), (900, 1120, 640, "#f07a24", 105), (1450, 1060, 560, "#c23a20", 120),
                  (1300, -120, 700, "#5a2418", 130), *_rising(5, ("#ffb35c", "#ff8a3c", "#ffd59a")))),
    Palette("deepsea", "Deep Sea", "#5cd6f0", "#12425e", "#04121f", ("#06203a", "#083a4c"), "#1c4159", "#153349",
            "#e6f4fa", "#9dbccc", "#90aebf", rail_ink="#9dbccc", rail_on="#12425e",
            card="#0b2133", field="#081a29", glass=226, on_accent="#04202b", amber="#f5bd66", amber_bg="#392e1a",
            red="#ff9384", red_bg="#41212a", green="#7fdca0", green_bg="#153a2e", shadow="#000000",
            bubble=("#0f5a80", "#1b5f6e"), dark=True,
            glow=((700, -160, 900, "#1a78a8", 130), (240, 760, 300, "#1fb8c8", 75), (1420, 560, 340, "#2f8fe0", 85),
                  (980, 940, 300, "#5a6ae0", 75), *_rising(7, ("#7ff0e6", "#8fd0ff", "#c8fff6")))),
    Palette("blackgold", "Black Gold", "#e6c263", "#423719", "#0d0c0a", ("#15130f", "#2a2312"), "#3d382b", "#2e2a21",
            "#f6f2e8", "#bfb8a6", "#aaa391", rail_ink="#bfb8a6", rail_on="#423719",
            card="#1b1916", field="#141210", glass=232, on_accent="#1d1704", amber="#ffad66", amber_bg="#452b14",
            red="#ff8c9c", red_bg="#482029", green="#7fd39a", green_bg="#1b3626", shadow="#000000",
            bubble=("#5c4716", "#7a5c1a"), dark=True,
            glow=((1500, -40, 700, "#c79a35", 75), (100, 1040, 700, "#8a6a24", 75))),
)

# What answers and cards are written in, as HTML.
_WRITTEN = ("ink", "ink2", "ink3", "accent", "soft", "line", "line2", "card", "amber", "amber_bg", "red", "red_bg",
            "green", "green_bg")

_now = next((p for p in PALETTES if p.key == ui_state.get(_KEY)), PALETTES[0])


def now() -> Palette:
    return _now


def choose(palette: Palette) -> None:
    """Take this palette from now on; use() puts it on the screen."""
    global _now
    _now = palette
    ui_state.put(_KEY, palette.key)


def colour(name: str) -> str:
    """The colour of that name in the palette ("amber"), or one picked for a light card
    ("#c58208") as it has to be on this palette's."""
    return getattr(_now, name, None) or (QColor(name).lighter(150).name() if _now.dark else name)


def turns(old: Palette) -> dict:
    """{a colour of `old`: the one that does its job now}, each as six hex digits."""
    return {getattr(old, name)[1:]: getattr(_now, name)[1:] for name in reversed(_WRITTEN)}


def turned(text: str, key: str) -> str:
    """HTML written in the palette `key`, in the colours in use now."""
    old = next((p for p in PALETTES if p.key == key), _now)
    pairs = turns(old)
    return re.sub("|".join(pairs), lambda m: pairs[m[0]], text) if old is not _now else text


def rgba(colour: str, alpha: int) -> str:
    """The colour as a stylesheet writes it, letting through what is behind it."""
    c = QColor(colour)
    return f"rgba({c.red()},{c.green()},{c.blue()},{alpha})"


def paint_page(p: QPainter, rect: QRect) -> None:
    """The page behind the cards: its colour, and the lights that lie on it."""
    p.fillRect(rect, QColor(_now.page))
    p.save()
    p.scale(rect.width() / 1600, rect.height() / 1000)
    for x, y, radius, colour, strength in _now.glow:
        light = QRadialGradient(QPointF(x, y), radius)
        inner, outer = QColor(colour), QColor(colour)
        inner.setAlpha(strength)
        outer.setAlpha(0)
        light.setColorAt(0, inner)
        light.setColorAt(1, outer)
        p.fillRect(QRectF(x - radius, y - radius, 2 * radius, 2 * radius), light)
    p.restore()


# ── The stylesheet ───────────────────────────────────────────────────────────

def _drawn() -> dict:
    """The few pictures a stylesheet can only take from files, drawn anew for this
    palette: {name: path}. Without them (no folder to write to) a box has no tick."""
    from ui import icons
    folder = os.path.join(paths.CACHE_DIR, "look")
    out = {}
    try:
        os.makedirs(folder, exist_ok=True)
        for name, picture, ink, size in (
                ("down", "chevron-down", _now.ink3, 14), ("up", "chevron-up", _now.ink3, 14),
                ("right", "chevron-right", _now.ink3, 14), ("tick", "check", _now.on_accent, 14),
                ("half", "minus", _now.on_accent, 14)):
            path = os.path.join(folder, f"{_now.key}-{name}.png")
            for times, file in ((1, path), (2, path[:-4] + "@2x.png")):
                image = icons.pixmap(picture, ink, size, ratio=times).toImage()
                image.setDevicePixelRatio(1)
                if not os.path.exists(file):
                    image.save(file)
            out[name] = path.replace("\\", "/")
    except OSError:
        pass
    return out


def qss() -> str:
    c, drawn = _now, _drawn()
    shown = {name: f"image: url({path});" for name, path in drawn.items()}
    glass = rgba(c.card, c.glass)
    hover, pressed = rgba(c.accent, 22), rgba(c.accent, 44)
    return f"""
QWidget {{ color: {c.ink}; }}
QDialog, QMessageBox, QFrame#page {{ background: {c.page}; }}
QLabel {{ background: transparent; }}
QLabel[ink="2"], QCheckBox[ink="2"] {{ color: {c.ink2}; }}
QLabel[ink="3"] {{ color: {c.ink3}; }}
QLabel[ink="green"] {{ color: {c.green}; }}
QLabel[ink="amber"] {{ color: {c.amber}; }}
QLabel[ink="red"] {{ color: {c.red}; }}
QLabel[ink="title"] {{ font-size: 15px; font-weight: 600; }}
QLabel[ink="large"] {{ font-family: "Segoe UI Variable Display", "Segoe UI"; font-size: 24px; font-weight: 600; }}
QLabel#shown {{ background: {c.line2}; border: 1px solid {c.line2}; border-radius: 8px; padding: 5px 9px; min-height: 20px; }}
QToolTip {{ background: {c.card}; color: {c.ink}; border: 1px solid {c.line}; padding: 6px 8px; font-size: 12px; }}

QFrame#rule {{ background: {c.line2}; border: none; max-height: 1px; min-height: 1px; }}

QLineEdit, QTextEdit, QPlainTextEdit, QTextBrowser, QAbstractSpinBox, QComboBox, QKeySequenceEdit {{
    background: {c.field}; color: {c.ink}; border: 1px solid {c.line}; border-radius: 8px;
    selection-background-color: {c.accent}; selection-color: {c.on_accent}; }}
QLineEdit, QAbstractSpinBox, QComboBox {{ padding: 5px 9px; min-height: 20px; }}
QTextEdit, QPlainTextEdit, QTextBrowser {{ padding: 6px; }}
QLineEdit:focus, QTextEdit:focus, QPlainTextEdit:focus, QAbstractSpinBox:focus, QComboBox:focus {{ border-color: {c.accent}; }}
QTextBrowser:focus {{ border-color: {c.line}; }}
QLineEdit:disabled, QTextEdit:disabled, QAbstractSpinBox:disabled, QComboBox:disabled {{ background: {c.line2}; color: {c.ink3}; }}
QLineEdit[bare="true"], QTextEdit[bare="true"], QPlainTextEdit[bare="true"], QTextBrowser[bare="true"],
QComboBox[bare="true"] {{ background: transparent; border: none; }}
QTextBrowser[bare="true"] {{ padding: 0; }}
QComboBox::drop-down {{ border: none; width: 24px; }}
QComboBox::down-arrow {{ {shown.get("down", "")} width: 14px; height: 14px; }}
QComboBox QAbstractItemView {{ background: {c.card}; border: 1px solid {c.line}; padding: 4px; }}
QAbstractSpinBox::up-button, QAbstractSpinBox::down-button {{ border: none; background: transparent; width: 18px; }}
QAbstractSpinBox::up-arrow {{ {shown.get("up", "")} width: 10px; height: 10px; }}
QAbstractSpinBox::down-arrow {{ {shown.get("down", "")} width: 10px; height: 10px; }}

QPushButton, QToolButton {{ background: {c.field}; color: {c.ink}; border: 1px solid {c.line}; border-radius: 8px;
    padding: 6px 14px; }}
QPushButton[bare="true"] {{ padding: 6px; }}
QToolButton {{ padding: 5px 8px; }}
QPushButton:hover, QToolButton:hover {{ background: {c.soft}; border-color: {rgba(c.accent, 90)}; }}
QPushButton:pressed, QToolButton:pressed {{ background: {pressed}; }}
QPushButton:checked, QToolButton:checked {{ background: {c.accent}; border-color: {c.accent}; color: {c.on_accent}; }}
QPushButton:disabled, QToolButton:disabled {{ color: {rgba(c.ink3, 150)}; background: transparent; border-color: {c.line2}; }}
QPushButton::menu-indicator, QToolButton::menu-indicator {{ image: none; width: 0; }}
QPushButton[kind="primary"], QMessageBox QPushButton:default, QDialogButtonBox QPushButton:default {{
    background: {c.accent}; color: {c.on_accent}; border: 1px solid {c.accent}; font-weight: 600; }}
QPushButton[kind="primary"]:hover, QMessageBox QPushButton:default:hover, QDialogButtonBox QPushButton:default:hover {{
    background: {QColor(c.accent).lighter(114).name()}; }}
QPushButton[kind="primary"]:pressed {{ background: {QColor(c.accent).darker(114).name()}; }}
QPushButton[kind="primary"]:disabled {{ background: {rgba(c.accent, 110)}; border-color: transparent; color: {c.on_accent}; }}
QPushButton[kind="folder"] {{ background: {c.amber_bg}; color: {c.amber}; border-color: {rgba(c.amber, 110)}; font-weight: 600; }}
QPushButton[kind="folder"]:hover {{ background: {c.amber_bg}; border-color: {c.amber}; }}
QPushButton[kind="folder"]:checked {{ background: {c.amber}; color: {c.on_accent}; border-color: {c.amber}; }}
QPushButton[kind="danger"] {{ color: {c.red}; }}
QPushButton[kind="danger"]:hover {{ background: {c.red_bg}; border-color: {rgba(c.red, 110)}; }}
QPushButton[kind="quiet"], QToolButton[kind="quiet"] {{ background: transparent; border: 1px solid transparent; color: {c.ink2}; }}
QPushButton[kind="quiet"]:hover, QToolButton[kind="quiet"]:hover {{ background: {hover}; color: {c.ink}; }}
QPushButton[kind="quiet"]:checked, QToolButton[kind="quiet"]:checked {{ background: {c.soft}; color: {c.accent}; }}
QPushButton[kind="link"] {{ background: transparent; border: none; color: {c.accent}; padding: 2px 0; }}
QPushButton[kind="link"]:hover {{ text-decoration: underline; }}
QPushButton[kind="chip"] {{ border-radius: 13px; padding: 3px 9px; min-height: 18px; }}
QPushButton[kind="mode"] {{ background: transparent; border: 1px solid transparent; border-radius: 9px; padding: 7px 10px; color: {c.ink2}; }}
QPushButton[kind="mode"]:hover {{ background: {hover}; color: {c.ink}; }}
QPushButton[kind="mode"]:checked {{ background: {c.accent}; color: {c.on_accent}; }}
QPushButton[kind="mode"]:disabled {{ border-color: transparent; }}
QPushButton[kind="mode"]:checked:disabled {{ background: {c.line2}; color: {c.ink3}; }}
QPushButton[kind="part"] {{ background: transparent; border: 1px solid transparent; border-radius: 6px; padding: 4px 13px;
    color: {c.ink2}; }}
QPushButton[kind="part"]:checked {{ background: {c.field}; color: {c.accent}; border-color: {c.line}; }}
QFrame#segments {{ background: {c.soft}; border: none; border-radius: 9px; }}

QCheckBox, QRadioButton {{ background: transparent; spacing: 8px; }}
QCheckBox::indicator, QTreeView::indicator, QListView::indicator, QTableView::indicator {{ width: 16px; height: 16px;
    border: 1px solid {rgba(c.ink3, 150)}; border-radius: 4px; background: {c.field}; }}
QCheckBox::indicator:hover, QTreeView::indicator:hover, QListView::indicator:hover {{ border-color: {c.accent}; }}
QCheckBox::indicator:checked, QTreeView::indicator:checked, QListView::indicator:checked, QTableView::indicator:checked {{
    background: {c.accent}; border-color: {c.accent}; {shown.get("tick", "")} }}
QCheckBox::indicator:indeterminate, QTreeView::indicator:indeterminate {{ background: {c.accent}; border-color: {c.accent}; {shown.get("half", "")} }}
QCheckBox::indicator:disabled {{ background: {c.line2}; border-color: {c.line}; }}
QCheckBox::indicator:checked:disabled {{ background: {rgba(c.accent, 110)}; border-color: transparent; }}
QCheckBox:disabled, QRadioButton:disabled {{ color: {c.ink3}; }}
QRadioButton::indicator {{ width: 15px; height: 15px; border: 1px solid {rgba(c.ink3, 150)}; border-radius: 8px; background: {c.field}; }}
QRadioButton::indicator:checked {{ border: 5px solid {c.accent}; width: 7px; height: 7px; background: {c.on_accent}; }}

QAbstractItemView {{ background: {c.field}; color: {c.ink}; border: 1px solid {c.line}; border-radius: 8px; outline: 0;
    alternate-background-color: {rgba(c.soft, 90)}; selection-background-color: {c.soft}; selection-color: {c.ink}; }}
QTreeView::item, QListView::item {{ padding: 3px 4px; border: none; }}
QTreeView::item:hover, QListView::item:hover, QTableView::item:hover {{ background: {rgba(c.accent, 14)}; }}
QTreeView::item:selected, QListView::item:selected, QTableView::item:selected {{ background: {c.soft}; color: {c.ink}; }}
QTableView::item {{ padding: 0 5px; }}
QTreeView::branch {{ background: transparent; }}
QTreeView::branch:has-children:closed {{ {shown.get("right", "")} }}
QTreeView::branch:has-children:open {{ {shown.get("down", "")} }}
QTableView {{ gridline-color: {c.line2}; }}
QTableView[bare="true"] {{ background: transparent; border: none; border-radius: 0; }}
QHeaderView {{ background: transparent; border: none; }}
QHeaderView::section {{ background: {c.page}; color: {c.ink2}; border: none; border-bottom: 1px solid {c.line};
    padding: 6px 8px; font-weight: 600; }}
QTableCornerButton::section {{ background: {c.page}; border: none; }}
QAbstractItemView#rows {{ background: transparent; border: none; border-radius: 0; }}
QAbstractItemView#rows::item, QAbstractItemView#rows::item:hover, QAbstractItemView#rows::item:selected {{ background: transparent; }}

QScrollArea, QStackedWidget, QSplitter {{ background: transparent; border: none; }}
QGraphicsView {{ background: {c.line}; border: none; border-radius: 8px; }}
QGraphicsView#chart {{ background: {c.page}; }}
QScrollArea > QWidget > QWidget#inner {{ background: transparent; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; border: none; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; border: none; }}
QScrollBar::handle {{ background: {rgba(c.ink3, 90)}; border-radius: 3px; min-height: 32px; min-width: 32px; }}
QScrollBar::handle:hover {{ background: {rgba(c.ink3, 160)}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
QAbstractScrollArea::corner {{ background: transparent; border: none; }}
QSplitter::handle {{ background: transparent; }}

QMenu {{ background: {c.card}; border: 1px solid {c.line}; padding: 5px; }}
QMenu::item {{ padding: 6px 26px 6px 8px; border-radius: 6px; }}
QMenu::item:selected {{ background: {c.soft}; color: {c.ink}; }}
QMenu::item:disabled {{ color: {c.ink3}; }}
QMenu::separator {{ height: 1px; background: {c.line2}; margin: 5px 6px; }}
QMenu::icon {{ padding-left: 8px; }}
QMenu::indicator {{ width: 14px; height: 14px; padding-left: 8px; }}
QMenu::indicator:checked {{ background: {c.accent}; border-radius: 4px; {shown.get("tick", "")} }}

QGroupBox {{ border: 1px solid {c.line}; border-radius: 10px; margin-top: 20px; padding: 10px; background: {glass}; }}
QGroupBox::title {{ subcontrol-origin: margin; subcontrol-position: top left; padding: 0 4px; color: {c.ink2}; font-weight: 600; }}
QProgressBar {{ background: {c.line2}; border: none; border-radius: 6px; min-height: 12px; text-align: center; color: {c.ink}; }}
QProgressBar::chunk {{ background: {rgba(c.accent, 130)}; border-radius: 6px; }}
QStatusBar {{ background: transparent; color: {c.ink2}; }}
QStatusBar::item {{ border: none; }}
"""


def use(app) -> None:
    """Dress the whole application in the palette in use."""
    c = _now
    app.setStyle("Fusion")                  # the same boxes and lists on every Windows
    p = QPalette()
    for role, colour in ((QPalette.Window, c.page), (QPalette.WindowText, c.ink), (QPalette.Base, c.field),
                         (QPalette.AlternateBase, c.line2), (QPalette.Text, c.ink), (QPalette.Button, c.card),
                         (QPalette.ButtonText, c.ink), (QPalette.Highlight, c.accent),
                         (QPalette.HighlightedText, c.on_accent), (QPalette.Link, c.accent),
                         (QPalette.PlaceholderText, c.ink3), (QPalette.ToolTipBase, c.card),
                         (QPalette.ToolTipText, c.ink)):
        p.setColor(role, QColor(colour))
    for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText):
        p.setColor(QPalette.Disabled, role, QColor(c.ink3))
    app.setPalette(p)
    app.setStyleSheet(qss())
    font = QFont()
    font.setFamilies(FONT)
    font.setPixelSize(13)
    app.setFont(font)                       # after the stylesheet, which gives lists and menus Windows' own font again
