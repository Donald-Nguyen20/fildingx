"""
ui/equipment_panel.py — beside DB Search's list, what is known about the equipment searched.

Of a KKS tag: its ratings and set points, what feeds it, its DCS logic, the limits on it, its
spare parts and its data sheets. Of a switchboard: what feeds it and what it feeds. Of a DCS signal: what
makes it, and what it makes. Of other words: the equipment called that. Each lies on a card of its own that comes when it has been read
(core/tag_data.py, tag_measures.py, tag_spares.py, tag_sheets.py, tag_dcs.py, board_loads.py,
tag_register.py and ui/logic_panel.py), and each value has the page it was read from.

A click goes from a name to its equipment, from a board to one of its loads, from a machine to a signal of its logic and
on to the next, and the arrow at the top goes back. The panel opens no window itself: page_asked and
sheet_asked say which page or logic sheet is wanted.
"""
from __future__ import annotations

import os
import re

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QImage, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QApplication, QHBoxLayout, QLineEdit, QPushButton, QScrollArea, QSizePolicy, QVBoxLayout, QWidget

from core import board_loads, doc_naming, tag_data, tag_dcs, tag_measures, tag_register, tag_sheets, tag_spares
from core.workers import Job
from ui import icons, kit, logic_panel, themes
from ui.paper import Paper, chip, esc, muted, rows
from ui.register_job import RegisterJob

_MEASURES_SHOWN = 8                 # measurements on a machine before "All 14"
_SPARES_SHOWN, _SPARES_MOST = 8, 100        # its spare parts before "All 129", and of those a word finds
_FIRST_NAMES = 12                   # equipment of a name before "Show 40"
_TWO, _THREE = 860, 1500            # how wide the panel is for two and for three columns
_READING = {"cards": "the lists", "logic": "the DCS logic", "measures": "the measurements on it",
            "sheets": "the data sheets"}
# The values shown large over the rest: a number with its unit, "DN 950", or a few letters.
_LARGE = ("Capacity", "Power", "Voltage", "Full load current", "Speed", "Size", "Rating")
_FIGURE = re.compile(r"(\d[\d.,]*)\s*([^\s,\d][^\s,]{0,7})?(?:[\s,]+(.+))?")
_AMOUNT = re.compile(r"([<>≤≥=\-+]?\s*\d[\d.,]*)\s*(.*)")     # "95", "-480 mm"


# ── Reading, off the UI thread ───────────────────────────────────────────────

def _each(dbs: list, read) -> tuple:
    """([(database, what `read` finds in it)], what went wrong)."""
    found, errors = [], []
    for db in dbs:
        try:
            found.append((db, read(db)))
        except Exception as e:                  # noqa: BLE001 -- another database may still tell
            errors.append(f"{os.path.basename(db)}: {type(e).__name__}: {e}")
    return found, "; ".join(errors)


def _read_sheets(cards: list, tag: str, latest: bool) -> list:
    """[(database, tag_sheets.Sheet, its first page)], each sheet once."""
    out, seen, cited = [], set(), {db: card.cited for db, card in cards}
    for db, found in _each(list(cited), lambda db: tag_sheets.find(db, tag, cited[db], latest))[0]:
        for sheet in found:
            if (sheet.tag, sheet.doc) not in seen:          # two databases of one library
                seen.add((sheet.tag, sheet.doc))
                data, w, h = sheet.image
                out.append((db, sheet, QImage(data, w, h, 3 * w, QImage.Format_RGB888).copy()))
    return out


def _read_logic(folder: str, tag: str) -> tuple:
    """(the logic table's View of a tag, or None; what its blocks say; why they say nothing).
    The blocks are read for a tag with no control block, whose alarm settings they hold, and
    while the folder has no table."""
    try:
        view = logic_panel.tag_view(folder, tag)
    except Exception:                           # noqa: BLE001 -- the drawings still say it
        view = None
    if view is not None and view.devices:
        return view, [], ""
    return view, *tag_dcs.logic(folder, tag)


def _read_spares(dbs: list, tag: str) -> tuple:
    """(the database whose register has spare parts for the tag, they, the databases whose
    register has not read them yet)."""
    found = dict(_each(dbs, lambda db: tag_spares.find(tag_register.path_of(db), tag))[0])
    db = next((db for db in dbs if found.get(db)), None)
    return db, found.get(db, []), [db for db in dbs if found.get(db) is None]


def _read_names(dbs: list, keyword: str) -> tuple:
    """(how many pieces of equipment are called that, [tag_register.Found], the databases
    whose register is not there yet), and what went wrong."""
    have = [db for db in dbs if os.path.isfile(tag_register.path_of(db))]
    found, error = _each(have, lambda db: tag_register.find(tag_register.path_of(db), keyword))
    equipment = {}
    for _db, (_count, listed) in found:
        for item in listed:
            equipment.setdefault(item.tag, item)            # two databases of one library
    count = max([len(equipment), *(count for _db, (count, _listed) in found)])
    return (count, list(equipment.values()), [db for db in dbs if db not in have]), error


def _read_boards(dbs: list, keyword: str, latest: bool) -> tuple:
    found, error = _each(dbs, lambda db: board_loads.find(db, keyword, latest))
    return [(db, board) for db, boards in found for board in boards], error


# ── What is known ────────────────────────────────────────────────────────────

class _Tag:
    """What has been read of a tag: `known` holds the parts that are there."""

    def __init__(self, tag: str):
        self.tag = tag
        self.asked, self.known, self.error = set(), {}, {}
        self.every = set()                      # the cards that show all they have, not the first few
        self.sought = ""                        # the words its spare parts are looked through for

    def reading(self) -> list:
        return [part for part in _READING if part in self.asked and part not in self.known]


class _Board:
    """What a keyword that may be a switchboard's name or code stands for."""

    def __init__(self, keyword: str):
        self.keyword = keyword
        self.boards = None                      # [(database, board_loads.Board)]; None while read
        self.error = ""
        self.on = board_loads.looks_like(keyword)       # shaped as a board's code: said to be read


class _Names:
    """The equipment a keyword may be the name of."""

    def __init__(self, keyword: str):
        self.keyword = keyword
        self.count, self.found, self.missing = 0, [], []       # missing: databases with no register
        self.error = ""
        self.every = False                      # all of them shown, not the first few


# ── The pieces of a card ─────────────────────────────────────────────────────

class _Part(kit.Card):
    """A card with a title and a text whose links do what they were made with."""

    def __init__(self, title: str = "", two: int = 1, three: int = 1):
        super().__init__(margins=(18, 13, 18, 16), gap=6)
        self.at = {1: 0, 2: two, 3: three}      # the column it stands in, where there is room for so many
        self.full = False
        self.title = kit.label(title, "title")
        self.side = kit.button(kind="link", slot=lambda: self._side())
        self.side.hide()
        self.col.addLayout(kit.line(self.title, None, self.side))
        self.paper = Paper()
        self.paper.anchorClicked.connect(self._clicked)
        self.col.addWidget(self.paper)
        self._calls, self._side = [], None
        self.other = None                       # what a link of another kind goes to: a function of it

    def link(self, text: str, call, tip: str = "", look: str = "") -> str:
        self._calls.append(call)
        return (f"<a href='do:{len(self._calls) - 1}' title='{esc(tip)}'" + (f" style='{look}'" if look else "")
                + f">{esc(text)}</a>")

    def fill(self, body: str, title: str = "", side: str = "", call=None) -> None:
        """Show this text; with none the card has nothing to tell, and goes."""
        self.full = bool(body)
        if title:
            self.title.setText(title)
        self.side.setText(side)
        self.side.setVisible(bool(side))
        self._side = call
        self.paper.show_html(body)

    def begin(self) -> None:
        """The links made from now on are those of a new text."""
        self._calls = []

    def _clicked(self, url) -> None:
        kind, _, rest = url.toString().partition(":")
        if kind == "do":
            self._calls[int(rest)]()
        elif self.other is not None:
            self.other(rest)


class _Spares(_Part):
    """The spare parts of a machine, with a line to look through them where they are many."""

    def __init__(self, sought):
        super().__init__("Spare parts", two=0, three=2)
        self.find = QLineEdit()
        self.find.setPlaceholderText("Find a part, a maker, a drawing")
        self.find.addAction(icons.icon("search", "ink3"), QLineEdit.LeadingPosition)
        self.find.setClearButtonEnabled(True)
        self.find.textChanged.connect(sought)
        self.col.insertWidget(1, self.find)


class _Painted(QPushButton):
    """A button that draws itself; what a click does is left out where there is no page to open."""

    def __init__(self, tip: str, call):
        super().__init__(toolTip=tip)
        if call is not None:
            self.setCursor(Qt.PointingHandCursor)
            self.clicked.connect(lambda _checked=False: call())
        else:
            self.setFocusPolicy(Qt.NoFocus)

    def _font(self, size: int, weight=QFont.Normal, families=themes.FONT) -> QFont:
        font = QFont(self.font())
        font.setFamilies(families)
        font.setPixelSize(size)
        font.setWeight(weight)
        return font


class _Figure(_Painted):
    """A value in large letters, its unit, and what it is."""

    def __init__(self, number: str, unit: str, name: str, tip: str, call):
        super().__init__(tip, call)
        self._said = number, unit, name
        self._big, self._small = self._font(23, QFont.DemiBold, themes.FONT_BIG), self._font(14)
        self._tiny = self._font(12)
        self._wide = QFontMetrics(self._big).horizontalAdvance(number)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)

    def sizeHint(self):
        _number, unit, name = self._said
        beside = QFontMetrics(self._small).horizontalAdvance(unit) + 5 if unit else 0
        return QSize(max(self._wide + beside, min(170, QFontMetrics(self._tiny).horizontalAdvance(name))) + 2, 52)

    def paintEvent(self, event):
        (number, unit, name), c, p = self._said, themes.now(), QPainter(self)
        p.setPen(QColor(c.accent if self.underMouse() else c.ink))
        p.setFont(self._big)
        p.drawText(0, 25, number)
        p.setPen(QColor(c.ink2))
        p.setFont(self._small)
        p.drawText(self._wide + 5, 25, unit)
        p.setPen(QColor(c.ink3))
        p.setFont(self._tiny)
        p.drawText(0, 46, QFontMetrics(self._tiny).elidedText(name, Qt.ElideRight, self.width()))
        p.end()


class _Step(_Painted):
    """One box of what feeds a machine; the machine itself is the filled one, at the end."""

    def __init__(self, title: str, under: str, tip: str, call, last: bool):
        super().__init__(tip or "\n".join(filter(None, (title, under))), call)
        self._said, self._last = (title, under), last
        self.setFixedHeight(52)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def minimumSizeHint(self):
        return QSize(90, 52)

    def paintEvent(self, event):
        c, p = themes.now(), QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        edge = c.accent if self._last or self.underMouse() else c.line
        p.setPen(QPen(QColor(edge), 1))
        p.setBrush(QColor(c.accent if self._last else c.field))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 9, 9)
        for text, top, size, weight, ink in ((self._said[0], 7, 13, QFont.DemiBold, c.on_accent if self._last else c.ink),
                                             (self._said[1], 27, 12, QFont.Normal, c.on_accent if self._last else c.ink3)):
            p.setFont(self._font(size, weight))
            p.setPen(QColor(ink))
            room = self.rect().adjusted(13, top, -10, 0)
            p.drawText(room, Qt.AlignLeft | Qt.AlignTop, p.fontMetrics().elidedText(text, Qt.ElideRight, room.width()))
        p.end()


class _Head(kit.Card):
    """What is shown, by its name, with the few figures that are asked for first."""

    def __init__(self, go_back, open_sheet):
        super().__init__(margins=(20, 13, 14, 15), gap=8)
        self._back = kit.button("", "chevron-left", go_back, kind="link")
        self._name, self._under, self._note = kit.label("", "large"), kit.label("", "2", wrap=True), kit.label("", "3", wrap=True)
        for text in (self._name, self._under):
            text.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self._sheet = kit.button("Open logic sheet", "gate", open_sheet)
        self._copy = kit.button("", "copy", self._copy_name, "Copy the name", "quiet")
        words = QVBoxLayout()
        words.setSpacing(2)
        words.addWidget(self._back, 0, Qt.AlignLeft)
        words.addWidget(self._name)
        words.addWidget(self._under)
        self._figures, self._chain = QWidget(), QWidget()
        self._figures.setLayout(kit.Flow(26))
        policy = QSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)
        policy.setHeightForWidth(True)
        self._figures.setSizePolicy(policy)
        self._chain.setLayout(kit.line(gap=6))
        self.col.addLayout(kit.line((words, 2), (self._figures, 3), self._sheet, self._copy, gap=18))
        self.col.addWidget(self._chain)
        self.col.addWidget(self._note)
        self._filled = None

    def fill(self, name: str, under: str = "", back: str = "", note: str = "", figures=(), steps=(), sheet: bool = False) -> None:
        """`figures` is [(number, unit, what it is, tooltip, what a click does)] and `steps`
        [(title, under it, tooltip, what a click does)], the last of them the machine itself."""
        self._name.setText(name)
        for text, shown in ((self._under, under), (self._note, note), (self._back, back)):
            text.setText(shown)
            text.setVisible(bool(shown))
        self._sheet.setVisible(sheet)
        said = [f[:4] for f in figures], [s[:3] for s in steps]
        if said == self._filled:
            return
        self._filled = said
        _empty(self._figures.layout())
        for figure in figures:
            self._figures.layout().addWidget(_Figure(*figure))
        self._figures.setVisible(bool(figures))
        _empty(self._chain.layout())
        for i, (title, below, tip, call) in enumerate(steps):
            if i:
                self._chain.layout().addWidget(_Arrow())
            self._chain.layout().addWidget(_Step(title, below, tip, call, i == len(steps) - 1), 1)
        self._chain.setVisible(bool(steps))

    def _copy_name(self) -> None:
        QApplication.clipboard().setText(self._name.text())
        kit.say(self, f"{self._name.text()} copied")


class _Arrow(QWidget):
    """From one box of the supply to the next."""

    def __init__(self):
        super().__init__()
        self.setFixedSize(18, 52)

    def paintEvent(self, event):
        QPainter(self).drawPixmap(0, 17, icons.pixmap("arrow-right", themes.now().ink3, 18))


class _Picture(_Painted):
    """A page in small, as wide as its card allows; a click opens it."""
    MOST = 620

    def __init__(self, image: QImage, tip: str, call):
        super().__init__(tip, call)
        self._image, self._drawn = image, QPixmap()
        self.setMaximumWidth(self.MOST)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.setFixedHeight(max(1, round(self.width() * self._image.height() / self._image.width())))

    def paintEvent(self, event):
        ratio, c = self.devicePixelRatioF(), themes.now()
        wide = round(self.width() * ratio)
        if self._drawn.width() != wide:
            self._drawn = QPixmap.fromImage(self._image.scaledToWidth(wide, Qt.SmoothTransformation))
            self._drawn.setDevicePixelRatio(ratio)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        edge = QPainterPath()
        edge.addRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 8, 8)
        p.setClipPath(edge)
        p.drawPixmap(0, 0, self._drawn)
        p.setClipping(False)
        p.setPen(QPen(QColor(c.accent if self.underMouse() else c.line), 1))
        p.drawPath(edge)
        p.end()


class _Pictures(_Part):
    """The first page of each data sheet."""

    def __init__(self):
        super().__init__("Data sheets", two=0, three=2)
        self.paper.hide()
        self._shown = []

    def show_pictures(self, pictures: list) -> None:
        """`pictures` is [(caption, tooltip, QImage, what a click does)]."""
        self.full = bool(pictures)
        said = [(p[0], p[2].cacheKey()) for p in pictures]
        if said == self._shown:
            return
        self._shown = said
        while self.col.count() > 2:             # after the title and the empty text
            widget = self.col.takeAt(2).widget()
            widget.hide()
            widget.deleteLater()
        for caption, tip, image, call in pictures:
            self.col.addWidget(kit.label(caption, "2", wrap=True))
            self.col.addWidget(_Picture(image, tip, call))


def _empty(layout) -> None:
    while (item := layout.takeAt(0)) is not None:
        if item.widget() is not None:
            item.widget().hide()
            item.widget().deleteLater()


# ── How a value is told ──────────────────────────────────────────────────────

def _list_title(name: str) -> str:
    return doc_naming.shown(name)[1]


def _inks(label: str) -> tuple:
    """The colours of a set point: a trip and a second level red, an alarm amber."""
    c = themes.now()
    if label.startswith("Trip") or label.endswith(("HH", "LL", "HI HI", "LO LO")):
        return c.red, c.red_bg
    return (c.accent, c.soft) if label.startswith("Interlock") else (c.amber, c.amber_bg)


def _points(keys) -> str:
    """The points of a measurement as chips, the unit they share after them."""
    told = []
    for _kind, label, value in tag_measures.points_text(keys):
        found = _AMOUNT.fullmatch(value)
        told.append((label, *(found.groups() if found else (value, ""))))
    units = {unit for _label, _value, unit in told if unit}
    out = [chip(" ".join(filter(None, (label.removeprefix("Alarm "), value, _unit(unit) if len(units) > 1 else ""))), *_inks(label))
           for label, value, unit in told]
    return " ".join(out) + (f" {muted(_unit(units.pop()))}" if len(units) == 1 else "")


def _unit(text: str) -> str:
    return re.sub(r"\bdeg\s?C\b", "°C", text)


def _large(keys) -> tuple:
    """([(Key, number, unit, the rest)] of the values shown large, the other keys). A value two
    lists give differently, and one with a note, are told among the others, where each says
    what it is."""
    plain = {}
    for key in keys:
        if not key.note:
            plain.setdefault(key.label, []).append(key)
    large, rest = [], []
    for key in keys:
        found = _FIGURE.fullmatch(key.value) if key.label in _LARGE and plain.get(key.label) == [key] else None
        if found:
            large.append((key, found[1], found[2] or "", found[3] or ""))
        elif key.label in _LARGE and plain.get(key.label) == [key] and len(key.value) < 12:
            large.append((key, key.value, "", ""))
        else:
            rest.append(key)
    return large, rest


# ── The panel ────────────────────────────────────────────────────────────────

class EquipmentPanel(QScrollArea):
    # A page: its database, the list's row or the data sheet, and what to frame on it. A logic
    # sheet: {"name", "ref", "cpu", "sheet"} of a DCS signal. False at the end: only in a window
    # that is open already.
    page_asked = Signal(str, object, str, bool)
    sheet_asked = Signal(object, bool)
    changed = Signal()                          # it shows something, or nothing any more

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._dbs, self._latest, self._folder = [], True, ""
        self._home, self._board = "", None      # the tag searched, or the board
        self._names = None                      # the equipment the words searched may name
        self._register = RegisterJob(self)
        self._register.made.connect(self._on_register)
        self._tags, self._tag = {}, None        # what this search has read, and the one shown
        self._shown, self._places = "", {}      # what is shown, and where each was scrolled to
        self._logic = logic_panel.LogicPanel(self)
        self._logic.changed.connect(self._show)
        self._logic.draw.connect(self._draw)

        self._head = _Head(self._go_back, self._open_sheet)
        self._details, self._whys = _Part("Details"), _Part("DCS logic", 0, 0)
        self._what_if, self._limits = _Part("What if…", 0, 0), _Part()
        self._loads, self._others, self._pictures = _Part("", 0, 0), _Part(), _Pictures()
        self._spares = _Spares(self._seek_spare)
        self._called = _Part("Equipment", 0, 0)
        self._parts = [self._called, self._details, self._whys, self._what_if, self._loads, self._limits, self._others,
                       self._spares, self._pictures]
        for part in (self._whys, self._what_if):
            part.other = self._follow
            part.paper.choices = lambda link: self._logic.choices(self._view(), link)
        inner = QWidget(objectName="inner")
        col = QVBoxLayout(inner)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(kit.GAP - 4)
        col.addWidget(self._head)
        side_by_side = QHBoxLayout()
        side_by_side.setSpacing(kit.GAP - 4)
        self._columns = [QVBoxLayout() for _ in range(3)]
        for column in self._columns:
            column.setSpacing(kit.GAP - 4)
            side_by_side.addLayout(column)
        self._row = side_by_side
        col.addLayout(side_by_side)
        col.addStretch(1)
        self._dealt = None
        for part in self._parts:
            part.setParent(inner)
            part.hide()
        self.setWidget(inner)
        self.viewport().setAutoFillBackground(False)

    # ── what is asked of it ──────────────────────────────────────────────
    def prepare(self, dbs: list) -> None:
        """Make what finding equipment by name needs, before it is asked for."""
        for db in dbs:
            self._register.want(db)

    def search(self, keyword: str, dbs: list, latest: bool, folder: str) -> None:
        """Show what was searched, if it is a tag or a switchboard. Any other word is looked up
        among the boards and the names of equipment; "" shows nothing."""
        self._dbs, self._latest, self._folder = dbs, latest, folder
        self._tags, self._places = {}, {}
        self._home = tag_data.tag_of(keyword)
        self._board = _Board(keyword) if keyword and dbs and not self._home else None
        if self._board:
            Job.begin(self._board, lambda: _read_boards(dbs, keyword, latest), self._on_boards)
        self._names = _Names(keyword) if self._board else None
        if self._names:
            self.prepare(dbs)
            self._ask_names()
        self.show_tag("")

    def show_tag(self, tag: str) -> None:
        """The cards of a tag; "" for what was searched."""
        tag = tag or self._home
        self._logic.clear()
        self._tag = self._tags.setdefault(tag, _Tag(tag)) if tag else None
        self._read_on()
        self._show()

    def show_signal(self, folder: str, ref: str) -> None:
        """The cards of a DCS signal, by its address."""
        self._logic.show_found(folder, ref)

    def shows(self) -> bool:
        return bool(self._shown)

    def make_room(self, left: int, right: int) -> None:
        """Keep this much of the panel free of cards: a window stands over it there."""
        self.setViewportMargins(left, 0, right, 0)

    def restyle(self) -> None:
        self._show()

    # ── reading ──────────────────────────────────────────────────────────
    def _read_on(self) -> None:
        """Ask for what is not known yet of the tag shown: its values and its logic, then what
        needs the values first or takes long."""
        it, dbs, latest, folder = self._tag, self._dbs, self._latest, self._folder
        if it is None:
            return

        def ask(part, work):
            if part not in it.asked:
                it.asked.add(part)
                Job.begin((it, part), work, self._on_read)

        ask("cards", lambda: _each(dbs, lambda db: tag_data.gather(db, it.tag, latest)))
        ask("spares", lambda: _read_spares(dbs, it.tag))
        if folder:
            ask("logic", lambda: _read_logic(folder, it.tag))
        if "cards" in it.known:
            cards = it.known["cards"][0]
            ask("sheets", lambda: _read_sheets(cards, it.tag, latest))
            if tag_measures.wanted(it.tag):
                ask("measures", lambda: _each(dbs, lambda db: tag_measures.find(db, it.tag, latest, folder))[0])

    def _on_read(self, about: tuple, answer, error: str) -> None:
        it, part = about
        it.known[part] = answer if answer is not None else {
            "cards": ([], error), "logic": (None, [], error), "spares": (None, [], [])}.get(part, [])
        if it is self._tag:
            self._read_on()
            self._show()

    def _on_boards(self, board: _Board, answer, error: str) -> None:
        board.boards, board.error = answer or ([], error)
        board.on = bool(board.boards) or board.on and bool(board.error)
        if board is self._board:
            self._show()

    def _ask_names(self) -> None:
        names, dbs = self._names, self._dbs
        Job.begin(names, lambda: _read_names(dbs, names.keyword), self._on_names)

    def _on_names(self, names: _Names, answer, error: str) -> None:
        if answer:
            (names.count, names.found, names.missing), names.error = answer
        else:
            names.error = error
        if names is self._names:
            self._show()

    def _on_register(self, db: str) -> None:
        if db not in self._dbs:
            return
        if self._names:
            self._ask_names()
        for it in self._tags.values():          # shown meanwhile from the old one, or without
            it.asked.discard("spares")
        self._read_on()

    # ── showing ──────────────────────────────────────────────────────────
    def _view(self):
        """The logic that is shown: a signal's, else the tag's; None when there is neither."""
        trail = self._logic.trail
        return trail[-1] if trail else self._tag.known.get("logic", (None,))[0] if self._tag else None

    def _show(self) -> None:
        """Fill the cards again with what is known by now."""
        bar, trail = self.verticalScrollBar(), self._logic.trail
        for part in self._parts:
            part.full = False
        if trail:
            shown = f"signal {trail[-1].signal}"
            self._show_logic_of(trail[-1])
            self._head.fill(trail[-1].title, trail[-1].cards[0].sheet, self._back(), sheet=True)
        elif self._tag:
            shown = self._tag.tag
            self._show_card(self._tag)
        elif self._board and self._board.on:
            shown = "board"
            self._show_board(self._board)
        elif self._names and (self._names.found or self._names.missing):
            shown = "names"
            self._show_names(self._names)
        else:
            shown = ""
        before, self._shown = self._shown, shown
        if before != shown:
            self._places[before] = bar.value()
        self._deal()
        if bool(before) != bool(shown):
            self.changed.emit()
        if before != shown:
            self.widget().layout().activate()       # or the bar does not reach the place yet
            bar.setValue(self._places.get(shown, 0))

    def _deal(self) -> None:
        """Put the cards that have something to tell into as many columns as there is room for."""
        room = self.viewport().width()
        many = 1 if room < _TWO else 2 if room < _THREE else 3
        columns = [[p for p in self._parts if p.full and p.at[many] == i] for i in range(many)]
        columns = [column for column in columns if column]
        if len(columns) == 1 < many and len(columns[0]) > 1:
            columns = [columns[0][:1], columns[0][1:]]
        if columns == self._dealt:
            return
        self._dealt = columns
        for i, column in enumerate(self._columns):
            while column.count():
                column.takeAt(0)
            for part in columns[i] if i < len(columns) else ():
                column.addWidget(part)
            column.addStretch(1)
            self._row.setStretch(i, (5 if i == 0 else 4) if i < len(columns) else 0)
        for part in self._parts:
            part.setVisible(any(part in column for column in columns))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._deal()

    def _page(self, part: _Part, db: str, row, box: str, text: str = "") -> str:
        """A link that opens a list's page with `box` framed on it."""
        return part.link(text or f"p.{row.page}", lambda: self.page_asked.emit(db, row, box, True),
                         f"{_list_title(row.doc)}, p.{row.page}")

    # ── a tag ────────────────────────────────────────────────────────────
    def _show_card(self, it: _Tag) -> None:
        cards, error = it.known.get("cards", ([], ""))
        view, conditions, why = it.known.get("logic", (None, [], ""))
        told = [(db, card) for db, card in cards if card.keys]
        kind, group = tag_data.describe(it.tag)
        about = next((card.description for _db, card in told or cards if card.description), "")
        notes = [f"Reading {', '.join(_READING[part] for part in it.reading())}…"] if it.reading() else []
        if "cards" in it.known and not told:
            scans = sum(card.scans for _db, card in cards)
            notes.insert(0, "No set point or rating for it in the lists of this database." + (
                f" {scans} list page{'s' if scans > 1 else ''} naming it could not be read: scanned." if scans else ""))
        if not conditions and view is None and why and any(k.label == "DCS" for _db, card in told for k in card.keys):
            notes.append(f"DCS logic: {why}")   # of a tag the IO list does not put in the DCS it goes without saying
        if any(db in self._register.making for db in it.known.get("spares", (None, [], []))[2]):
            notes.append("Its spare parts come when their lists have been read, a few minutes and only once.")
        if error:
            notes.append(error)
        figures, steps = [], []
        if told:
            figures, steps = self._show_details(it, told, group)
        self._head.fill(it.tag, " · ".join(filter(None, (kind, about))), self._back(), "  ".join(notes), figures, steps)
        self._show_logic_of(view, conditions)
        self._show_limits(it)
        self._show_spares(it)
        self._pictures.show_pictures([
            (f"{sheet.tag} {tag_data.describe(sheet.tag)[0]}  ·  {_list_title(sheet.doc)}, p.{sheet.spots[0].page}"
             if sheet.tag != it.tag else f"{_list_title(sheet.doc)}, p.{sheet.spots[0].page}",
             sheet.doc, image, lambda db=db, sheet=sheet: self.page_asked.emit(db, sheet, it.tag, True))
            for db, sheet, image in it.known.get("sheets", [])])

    def _show_details(self, it: _Tag, told: list, group: str) -> tuple:
        """The values of a tag, each with the page it was read from; (those for the head card
        in large letters, what feeds it), which stand there and not here."""
        part, out, sources = self._details, [], []
        part.begin()
        figures, steps = [], []
        for i, (db, card) in enumerate(told):
            keys = list(card.keys)
            if i == 0:
                large, keys = _large(keys)
                figures = [(number, unit, " · ".join(filter(None, (key.label, rest))), f"{key.value}\n{_list_title(key.row.doc)}, p.{key.row.page}",
                            lambda db=db, key=key: self.page_asked.emit(db, key.row, it.tag, True)) for key, number, unit, rest in large]
                steps, keys = self._supply(it, db, card, keys)
            if len(told) > 1:
                out.append(f"<tr><td colspan='3'>{muted(os.path.basename(db))}</td></tr>")
            for key in keys:
                point = key.label.startswith(("Trip", "Interlock", "Alarm"))
                name = chip(key.label, *_inks(key.label)) if point else muted(key.label)
                out.append(f"<tr><td width='118' valign='top'>{name}</td>"
                           f"<td><span style='font-weight:600'>{esc(_unit(key.value))}</span>"
                           f"{'<br>' + muted(key.note) if key.note else ''}</td>"
                           f"<td align='right' valign='top' style='white-space:nowrap'>{self._page(part, db, key.row, getattr(key.row, "seek", it.tag))}</td></tr>")
            sources += [_list_title(key.row.doc) for key in card.keys]
        body = f"<table width='100%' cellspacing='0' cellpadding='4'>{''.join(out)}</table>" if out else ""
        if body:
            body += f"<p style='margin:8px 0 0 4px; font-size:12px'>{muted('From ' + '; '.join(dict.fromkeys(sources)))}</p>"
        part.fill(body, "Set points and range" if group == "measurement" else "Details")
        return figures, steps

    def _supply(self, it: _Tag, db: str, card, keys: list) -> tuple:
        """(what feeds the machine as boxes: the board, the breaker, itself; the other keys).
        No boxes where lists name two boards: each is then told with its list, since someone
        may isolate by it."""
        fed = [k for k in keys if k.label == "Fed from"]
        breakers = [k for k in keys if k.label in ("Breaker", "Feeder")]
        places = [k for k in keys if k.label == "Location"]
        if len(fed) != 1 or len(breakers) > 1:
            return [], keys

        def box(key, title, under):
            return (title, under, f"{key.value}\n{_list_title(key.row.doc)}, p.{key.row.page}",
                    lambda: self.page_asked.emit(db, key.row, it.tag, True))

        name, _, code = fed[0].value.removesuffix(")").rpartition(" (")
        steps = [box(fed[0], name or code, " · ".join(filter(None, (code if name else "", fed[0].note))))]
        steps += [box(k, k.value, " · ".join(filter(None, ("Breaker" if k.label == "Breaker" else "Drawer", k.note)))) for k in breakers]
        own = next((k.value for k in keys if k.label == "DCS" and len(k.value) < 24), it.tag)
        steps.append((own, places[0].value if len(places) == 1 else tag_data.describe(it.tag)[0], "", None))
        used = fed + breakers + (places if len(places) == 1 else [])
        return steps, [k for k in keys if k not in used]

    def _show_logic_of(self, view, conditions=()) -> None:
        """The DCS logic of a tag or a signal, and what may be supposed of it."""
        c, part, out = themes.now(), self._whys, []
        part.begin()
        for told in conditions:
            ink = c.red if told.label.startswith("Forced") else \
                c.amber if "inhibited" in told.label or told.label.startswith("DCS alarm") else c.ink
            signal = {"name": told.name, "ref": told.ref, "cpu": told.cpu, "sheet": told.sheet}
            where = f"{told.cpu}, sheet {told.sheet}"
            link = part.link(where, lambda signal=signal: self.sheet_asked.emit(signal, True), "Open the logic sheet") \
                if told.ref else muted(where)
            out.append(f"<tr><td width='118' valign='top'><span style='color:{ink}; font-weight:600'>{esc(told.label)}</span></td>"
                       f"<td>{esc(told.text)}<br>{link}</td></tr>")
        body = f"<table width='100%' cellspacing='0' cellpadding='4'>{''.join(out)}</table>" if out else ""
        part.fill(body + (view.groups_html() if view else ""))
        self._what_if.fill(view.what_if_html() if view else "")

    def _show_limits(self, it: _Tag) -> None:
        """The measurements on a machine, those that trip it first, each with its points."""
        part = self._limits
        part.begin()
        db, found = next(((db, m) for db, m in it.known.get("measures", []) if m.items), (None, None))
        if found is None:
            part.fill("")
            return
        lines = []
        for m in found.items if "limits" in it.every else found.items[:_MEASURES_SHOWN]:
            points, notes = [], [tag_measures.acts_on(m.keys)]
            for signal, keys in m.signals:
                if keys:
                    points.append((muted(signal + " ") if signal else "") + _points(keys))
            if m.dcs and m.keys:
                notes.append(f"DCS: {m.dcs} ({m.dcs_where})")
            elif m.dcs:
                points.append(chip("DCS alarm", themes.now().amber, themes.now().amber_bg) + " " + esc(m.dcs))
                notes.append(m.dcs_where)
            tag = self._page(part, db, m.keys[0].row, m.tag, m.tag) if m.keys else muted(m.tag)
            name = f"{esc(m.description)}<br>" if m.description else ""
            note = "".join(f"<br>{muted(n)}" for n in notes if n)
            lines.append(f"<tr><td width='62%' valign='top'>{name}<span style='font-size:12px'>{tag}{note}</span></td>"
                         f"<td align='right' valign='top'>{'<br>'.join(points)}</td></tr>")
        about = (f"Unit 1's, of section {found.section}: the set point lists give Unit 1's tags only" if found.twin else
                 f"System section {found.section}, from the set point lists"
                 + (" and the DCS alarm blocks" if any(m.dcs for m in found.items) else ""))
        more = len(found.items) > _MEASURES_SHOWN
        part.fill(f"<table width='100%' cellspacing='0' cellpadding='4'>{''.join(lines)}</table>"
                  f"<p style='margin:8px 0 0 4px; font-size:12px'>{muted(about)}</p>", "Limits on it",
                  ("Fewer" if "limits" in it.every else f"All {len(found.items)}") if more else "",
                  lambda: self._show_every(it, "limits"))

    def _show_every(self, it: _Tag, card: str) -> None:
        it.every ^= {card}
        self._show()

    def _show_spares(self, it: _Tag) -> None:
        """The spare parts of a machine: what each is, its maker, and the pages that draw it."""
        part = self._spares
        part.begin()
        db, every, _missing = it.known.get("spares", (None, [], []))
        if not every:
            part.fill("")
            return
        if part.find.text() != it.sought:       # another machine's
            part.find.setText(it.sought)
        part.find.setVisible(len(every) > _SPARES_SHOWN)
        words = it.sought.lower().split()
        found = [s for s in every if all(w in s.words() for w in words)]
        shown = found if "spares" in it.every and not words else found[:_SPARES_MOST if words else _SPARES_SHOWN]
        several = len({s.purpose for s in every}) > 1       # one for all goes without saying
        lines = []
        for s in shown:
            under = [muted(t) for t in (s.spec, s.size, s.purpose if several else "", f"for all of {s.system}" if s.system else "") if t]
            links = [esc(s.maker)] if s.maker else []
            for number, drawing in s.drawings[:3]:
                links.append(self._page(part, db, drawing, drawing.seek or number,
                                        f"{number} p.{drawing.page}" if drawing.seek else number) if drawing else
                             f"<span title='The library has no such document'>{muted(number)}</span>")
            if s.outline:
                links.append(self._page(part, db, s.outline, s.outline.seek, "Picture"))
            lines.append(f"<tr><td valign='top'><span style='font-weight:600'>{esc(s.part)}</span><span style='font-size:12px'>"
                         + "".join(f"<br>{muted(' · ').join(line)}" for line in (under, links) if line)
                         + f"</span></td><td align='right' valign='top' style='white-space:nowrap'>{esc(s.quantity)}"
                         f"<br><span style='font-size:12px'>{self._page(part, db, s.row, s.row.seek)}</span></td></tr>")
        sources = dict.fromkeys(_list_title(s.row.doc) for s in every)
        about = [f"The first {len(shown)} of {len(found)}." if len(shown) < len(found) and words else "",
                 "" if found else "No part of it says so.",
                 f"From {'; '.join(sources)}. The quantity is the list's, for both units; it is not what the store has."]
        part.fill(f"<table width='100%' cellspacing='0' cellpadding='4'>{''.join(lines)}</table>"
                  f"<p style='margin:8px 0 0 4px; font-size:12px'>{muted(' '.join(filter(None, about)))}</p>", "",
                  "" if words or len(every) <= _SPARES_SHOWN else "Fewer" if "spares" in it.every else f"All {len(every)}",
                  lambda: self._show_every(it, "spares"))

    def _seek_spare(self, text: str) -> None:
        if self._tag and text != self._tag.sought:
            self._tag.sought = text
            self._show_spares(self._tag)

    # ── a switchboard ────────────────────────────────────────────────────
    def _show_board(self, board: _Board) -> None:
        """What a switchboard feeds, breaker by breaker, and what feeds it. A load's tag opens
        its own card, where every list that names its supply speaks."""
        if not board.boards:
            self._head.fill(board.keyword.upper(), note=board.error if board.boards is not None else
                            "Reading its load list, single line diagrams and cable lists…")
            return
        many = len(board.boards) > 1
        feeds, loads, others = [], [], []
        for part in (self._details, self._loads, self._others):
            part.begin()
        for db, b in board.boards:
            name = f"<p style='margin:10px 0 2px 4px; font-weight:600'>{esc(b.name or b.code)}</p>" if many else ""
            feeds.append(name + self._fed_from(db, b))
            own, elsewhere = [x for x in b.loads if not x.listed], [x for x in b.loads if x.listed]
            loads.append(name + self._load_table(self._loads, db, b, own))
            if elsewhere:
                others.append(name + self._load_table(self._others, db, b, elsewhere) + "<p style='margin:8px 0 0 4px'>"
                              + muted("Another list puts these on this board; the load list does not.") + "</p>")
            if b.spares:
                links = ", ".join(self._page(self._others, db, r, code, code) for code, r in b.spares)
                others.append("<p style='margin:10px 0 0 4px'>" + muted(
                    f"{len(b.spares)} breaker{'s' if len(b.spares) > 1 else ''} of the board with no load read above: "
                    "spares, the incomer, or under a tag OCR did not read.") + f"<br>{links}</p>")
        db, b = board.boards[0]
        listed = sum(not load.listed for _db, each in board.boards for load in each.loads)
        notes = [f"{b.typed} is a section of this board: its loads are marked ▸."] if b.typed else []
        notes += [board.error] if board.error else []
        self._head.fill(board.keyword.upper() if many else b.name or b.code,
                        f"{len(board.boards)} boards" if many else " · ".join(filter(None, (b.code, "Switchboard", b.where))),
                        note="  ".join(notes), figures=[(str(listed), "", "Loads", "", None)])
        self._details.fill("".join(feeds), "Fed from")
        self._loads.fill("".join(loads) + "<p style='margin:8px 0 0 4px; font-size:12px'>" + muted(
            "From the board's pages of the load list; each breaker from the single line diagrams, each drawer from a "
            "cable list. A load’s tag shows what every list says about its supply.") + "</p>", "Loads")
        self._others.fill("".join(others), "Not in the load list" if any(x.listed for _db, b in board.boards for x in b.loads)
                          else "Breakers without a load")

    def _fed_from(self, db: str, board) -> str:
        part, lines = self._details, []
        for f in board.fed_from:
            notes = [muted(t) for t in (f"via {f.via}" if f.via else "", f.rating,
                                        "in a cable list" if f.source == "cable list" else "") if t]
            if f.breaker:
                notes.append(self._breaker(part, db, *f.breaker, dict(board.written)))
            lines.append(f"<tr><td><span style='font-weight:600'>{esc(f.board)}</span>"
                         f"{'<br>' + muted(' · ').join(notes) if notes else ''}</td>"
                         f"<td align='right' valign='top'>{self._page(part, db, f.row, f.row.tag)}</td></tr>")
        if board.pages:
            pages = ", ".join(self._page(part, db, r, board.code) for r in board.pages)
            lines.append(f"<tr><td colspan='2'>{muted('Its loads are in ' + _list_title(board.pages[0].doc))} {pages}</td></tr>")
        return f"<table width='100%' cellspacing='0' cellpadding='4'>{''.join(lines)}</table>" if lines else ""

    def _breaker(self, part: _Part, db: str, code: str, row, written: dict) -> str:
        """A breaker's link, saying so when its diagram writes it with another board's code:
        someone may look for it on that board."""
        link = self._page(part, db, row, code, f"CB\u00a0{code}")
        if code in written:
            link += f" <span style='color:{themes.now().amber}'>(the diagram gives it {esc(written[code])}'s code)</span>"
        return link

    def _load_table(self, part: _Part, db: str, board, loads: list) -> str:
        """Loads of a board: the tag of each, what it is, its rating, breaker and drawer, and
        the page that lists it."""
        written, lines = dict(board.written), []
        for load in loads:
            marked = board.typed and any(code.startswith(board.typed) for code, _r in load.breakers + load.feeder)
            name = f"{load.tag}-{load.motor}" if load.motor else load.tag
            told = [muted(t) for t in (load.rating, load.duty) if t]
            told += [self._breaker(part, db, code, row, written) for code, row in load.breakers]
            told += [self._page(part, db, row, load.tag, f"drawer\u00a0{drawer}") for drawer, row in load.feeder]
            if not load.breakers and not load.feeder:
                told.append(muted("no breaker read"))
            if load.listed:
                told.append(muted(f"in the {load.listed}"))
            if load.elsewhere:
                text, row = load.elsewhere
                told.append(muted("load list: ") + self._page(part, db, row, load.tag, text))
            tag = part.link(name, lambda load=load: self._open_load(db, load), "What the lists say about it", "font-weight:600")
            lines.append(("▸" if marked else "", f"<td>{tag} &nbsp;{esc(load.description)}<br><span style='font-size:12px'>"
                          f"{muted(' · ').join(told)}</span></td><td align='right' valign='top'>"
                          f"{self._page(part, db, load.rows[0], load.tag)}</td>"))
        return rows(lines, 14 if board.typed else 0)

    def _open_load(self, db: str, load) -> None:
        """The card of a load; a page window that is open turns to it."""
        self.page_asked.emit(db, load.rows[0], load.tag, False)
        self.show_tag(load.tag)

    # ── equipment by its name ────────────────────────────────────────────
    def _show_names(self, names: _Names) -> None:
        """The equipment a name of which says every word searched; a tag opens its cards."""
        notes = [names.error] if names.error else []
        if any(db in self._register.making for db in names.missing):
            notes.append("Reading the equipment lists of the database, a few minutes and only once: "
                         "equipment is then found by its name.")
        notes += [f"No equipment names: {self._register.failed[db]}" for db in names.missing if db in self._register.failed]
        part = self._called
        part.begin()
        if not names.found:
            self._head.fill(names.keyword, note="  ".join(notes))
            return
        count = f"{names.count:,} piece{'s' if names.count != 1 else ''} of equipment"
        self._head.fill(names.keyword, count, note="  ".join(notes))
        shown = names.found if names.every else names.found[:_FIRST_NAMES]
        lines = []
        for found in shown:
            kind = tag_data.describe(found.tag)[0]
            told = [muted("" if kind.startswith("Equipment code") else kind)]
            if found.unit2:
                told.append(part.link("Unit 2", lambda tag=found.unit2: self.show_tag(tag), found.unit2))
            link = part.link(found.tag, lambda tag=found.tag: self.show_tag(tag), f"Named in {found.source}",
                             "font-weight:600")
            lines.append(("", f"<td>{link} &nbsp;{esc(found.name)}<br><span style='font-size:12px'>"
                          f"{muted(' · ').join(t for t in told if t)}</span></td>"))
        body = rows(lines, 0)
        if names.every and names.count > len(shown):
            body += "<p style='margin:8px 0 0 4px'>" + muted(
                f"The first {len(shown)}. Add a word to narrow it.") + "</p>"

        def show_all():
            names.every = True
            self._show()
        part.fill(body, side="" if len(shown) == len(names.found) else f"Show {len(names.found)}", call=show_all)

    # ── going on, and back ───────────────────────────────────────────────
    def _back(self) -> str:
        """What the arrow goes back to; "" where there is nothing to go back to."""
        trail = self._logic.trail
        if len(trail) > 1:
            return trail[-2].title
        if trail and self._tag:
            return self._tag.tag
        if self._home:
            return "" if self._tag and self._tag.tag == self._home else self._home
        if self._board and self._board.boards:
            return " / ".join(b.name or b.code for _db, b in self._board.boards)
        if self._names and self._names.found:
            return self._names.keyword
        return "Close"

    def _go_back(self) -> None:
        if not self._logic.back():
            self.show_tag("")

    def _follow(self, link: str) -> None:
        view = self._view()
        if view is not None:
            self._logic.follow(view, link)

    def _open_sheet(self) -> None:
        view = self._view()
        if view is not None:
            self._draw(view.words.table.signal(view.signal), view.title, True)

    def _draw(self, signal, name: str, opening: bool) -> None:
        cpu, _, sheet = signal.sheet.partition(" ")
        self.sheet_asked.emit({"name": name, "ref": signal.ref, "cpu": cpu, "sheet": sheet}, opening)
