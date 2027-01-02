"""ui/logic_sheet.py -- a DCS logic sheet as the design draws it, in a window of its own.

A click on a signal's logic on the cards beside DB Search's list, or on a signal of its "Logic
in the DCS" results, opens the sheet that makes the signal, marked in orange: its wires,
its pins, the block that makes it and its row in the columns at the edges. So does a click
on a sheet in a Data Brain answer, which shows the same drawing as a picture (`picture`,
ui/claude_assistant/sheet_pictures.py). The sheet is drawn from the design database the
way T_Designer_Lite draws it (ui/sheetview.py there, which this follows): each block by
its symbol (ui/dcs_logic/symbol_shapes.json, copied from there; boxes with their names
without it), the wires where the design puts them, a NOT as a ring on its pin, and the
frame of seven columns, Line Name | From | LID | Logic Chart | LID | To | Line Name.

A row of either edge column is a link, as on the printed sheet: an input goes to the sheet
that makes it, an output to the sheets that read it, and the signal is marked there.
Where a row leads is the engine's answer (core/dcs_follow.py, makers and readers), the
joins the logic table and those cards stand on, so a signal another controller
sends is followed by its address or its wire, never by its name alone. The sheet's own
cross references stand in while that answer is on its way. The arrows go back and forth.

"Simulate" shows a value on every wire and lets the user set any of them, across the sheets
of all the controllers (ui/logic_sim_bar.py, core/sheet_sim.py). A click on a block opens
what it does, its settings and its pins (ui/block_card.py).

A sheet is read off the UI thread (ui/dcs_logic/sheet_render.py keeps one database's maps
at a time, so one sheet at a time), then drawn here. Where its rows lead is found after it
shows; the first time that takes some seconds, while the engine reads what the controllers
hand each other. The databases are opened read-only.
"""
from __future__ import annotations

import contextlib
import json
import os
import threading
import time
from collections import OrderedDict
from typing import NamedTuple

from PySide6.QtCore import QPointF, QRectF, Qt, QThread, QTimer, Signal
from PySide6.QtGui import (QBrush, QColor, QCursor, QFont, QFontMetrics, QGuiApplication, QImage,
                           QKeySequence, QPainter, QPainterPath, QPainterPathStroker, QPen, QShortcut)
from PySide6.QtWidgets import QApplication, QGraphicsScene, QGraphicsView, QMenu, QToolTip

import paths
from ui import kit
from ui.block_card import BlockCard, Shows
from ui.dcs_logic import dbreader, sheet_render
from ui.logic_sim_bar import SimBar, shown

# The layout of T_Designer_Lite's sheets, so that a sheet looks the same in both.
SC = 8.0                    # pixels to a unit of the design database
MARGIN_L = 440              # the Line Name, From and LID columns on the left
MARGIN_R = 440              # and LID, To and Line Name on the right
MARGIN_T = 60
_BLOCK = QColor("#2C3E5C")
_BODY = QColor("#F4F7FC")
_WIRE = QColor("#5C6B84")
_GRID = QColor("#D2DAE6")
_RED = QColor("#D64545")    # a block's KKS tag, and its place in the order of execution
_LINK = QColor("#1E66C7")   # a row that leads to another sheet; the name of a net of the sheet's own
_TEXT = QColor("#223047")
_SYMBOL = QColor("#3B6FE0")
_MARK = QColor("#EA580C")   # the signal looked at
_MARK_FILL = QColor("#FFEDD5")
_ON = QColor("#16A34A")     # simulated: a wire at 1
_OFF = QColor("#94A3B8")    # at 0
_UNKNOWN = QColor("#D97706")
_FIGURE = QColor("#4F46E5") # one that carries a figure
# A value's tag on the sheet: (text, fill), by what it says.
_TAGS = {1: (QColor("#FFFFFF"), _ON), 0: (QColor("#475569"), QColor("#E2E8F0")),
         None: (QColor("#92400E"), QColor("#FEF3C7")), "figure": (QColor("#3730A3"), QColor("#E0E7FF"))}
_WHITE = QColor("#FFFFFF")
_FONT = "Segoe UI"
_NOT_TIP = "NOT: the value is inverted at this pin, so 1 AND 1 can give 0"

_ZOOM = 1.2
_LEAST, _MOST = 0.08, 6.0
_READABLE = 0.5             # the least scale a sheet opens at: its names are some 7 px high then
_KEPT = 24                  # sheets kept read, for going back and forth
_MENU = 40                  # sheets offered for one row; a register can be read on a hundred
_SLOW_MS = 300              # a sheet that takes longer is said to be on its way
_LEADS_SLOW_MS = 1500       # and where its rows lead



# ── what is read ─────────────────────────────────────────────────────────────

class Place(NamedTuple):
    """A sheet of a design database, and the signal to mark on it: the first of `nets` the
    sheet has; `name` is what the signal is called, for the logic across sheets."""
    db: str
    sheet: int
    nets: tuple = ()
    name: str = ""


class Target(NamedTuple):
    """A sheet a row leads to, and how that sheet may write its net (the first it has)."""
    db: str
    sheet: int
    nets: tuple
    label: str              # "155-15  CEP A INTERLOCK", the controller first when it is another


class Read(NamedTuple):
    """A sheet as read off the UI thread."""
    sheet: sheet_render.Sheet
    inverted: dict          # {block id: [(pin number, net)]} of the pins with a NOT
    own: dict               # {row: [Target]} from the sheet's own cross references
    label: str              # "TSQ_A 155-17"


_SHAPES = None
_READING = threading.Lock()     # sheet_render keeps the maps of one database at a time
_FOLLOWING = threading.Lock()   # the engine's first answers read every controller: once


def _shapes() -> dict:
    """{symbol: its drawing}, T_Designer_Lite's; {} without the file, and blocks are boxes."""
    global _SHAPES
    if _SHAPES is None:
        try:
            with open(paths.dcs_symbols() or "", encoding="utf-8") as f:
                _SHAPES = json.load(f)
        except (OSError, ValueError):
            _SHAPES = {}
    return _SHAPES


def _ref(db: str, sheet: int, net: str) -> str:
    """A signal's address as logic_query.py and the logic table write it."""
    return "%s|%s|%s" % (os.path.basename(db), sheet, net)


def _label(db: str, sheet: int, home: str) -> str:
    from core import dcs_follow
    return f"{dcs_follow.sheet_label(db, sheet, home)}  {dcs_follow.sheet_title(db, sheet)}".strip()


def _arriving(sheet, term) -> tuple:
    """How the sheet a row's own cross reference names may write its net: an output as
    this sheet's code and the net ("TF509-04"), an input as the net alone; an address of
    the whole controller (DZ0005) is the same everywhere."""
    if term.side == "R":
        return f"{sheet.pa}{sheet.sheetno}-{term.lid}", term.lid
    return term.lid.rpartition("-")[2], term.lid


def _nets(sheet) -> set:
    """Every net the sheet draws."""
    found = {t.lid for t in sheet.terms} | {w.signalid for w in sheet.wires}
    found.update(p[5] for b in sheet.blocks for p in b.pins if len(p) > 5)
    return found - {""}


def _resolve(folder: str, ref: str, name: str, known) -> tuple:
    """(folder, its databases, {cpu: database}, Place) of an address "<file>|<sheet>|<net>"."""
    import logic_query
    at = logic_query._resolve(folder, ref)
    cpu_paths = known if known is not None else logic_query._cpu_paths(at["_dbs"])
    return folder, at["_dbs"], cpu_paths, Place(at["_db"], int(at["_sheet"]), (at["_net"],),
                                                name or at.get("name") or "")


def read_signal(folder: str, ref: str) -> tuple:
    """(Place, Read) of the sheet that makes the signal at `ref`, for a picture of it; raises
    where there is none. Reads the databases: off the UI thread where it can be."""
    import logic_query
    at = logic_query._resolve(folder, ref)
    place = Place(at["_db"], int(at["_sheet"]), (at["_net"],), at.get("name") or "")
    return place, _read(place)


def mark_of(place: Place, read: Read) -> str:
    """The net of the place marked on its sheet: the first of its nets the sheet draws."""
    nets = _nets(read.sheet)
    return next((n for n in place.nets if n and n in nets), "")


def _read(place: Place) -> Read:
    """The sheet, and what drawing it needs besides; raises LookupError where there is none."""
    if place.sheet <= 0:
        raise LookupError("no sheet of its controller draws it")
    with _READING:
        try:
            sheet = sheet_render.build_sheet(place.db, place.sheet)
        except ValueError:
            raise LookupError(f"sheet {place.sheet} of {os.path.basename(place.db)} has no blocks") from None
    inverted: dict = {}
    with contextlib.closing(dbreader.connect(place.db)) as con:
        for bid, pin, net, sign in con.execute(
                "SELECT p.BLOCK_ID, p.PINNO, p.SIGNALID, p.NOT_SIGN FROM CAD_BLOCK_PIN p "
                "JOIN CAD_BLOCK b ON b.BLOCK_ID = p.BLOCK_ID WHERE b.ID = ?", (place.sheet,)):
            if dbreader._clean(sign) == "1":
                inverted.setdefault(bid, []).append((pin, dbreader._clean(net)))
    from core import dcs_follow
    own = {}
    for row, term in enumerate(sheet.terms):
        if term.lid and term.targets:
            own[row] = [Target(place.db, int(on), _arriving(sheet, term), _label(place.db, int(on), place.db))
                        for on, _title in term.targets]
    return Read(sheet, inverted, own, dcs_follow.sheet_label(place.db, place.sheet, ""))


def _leads(place: Place, read: Read, cpu_paths: dict, still) -> tuple | None:
    """({row: [Target]}, {row: name}): an input to the logic that makes it, an output to
    the sheets that read it, other controllers' among them, the sheet's own references
    where the engine finds nothing; and the names of the rows the sheet leaves unnamed,
    which another controller gives. None when no longer wanted."""
    from core import dcs_follow
    with _FOLLOWING:
        if not still():
            return None
        out, names = {}, {}
        for row, term in enumerate(read.sheet.terms):
            if not term.lid:
                continue
            if not term.linename:
                with contextlib.suppress(Exception):
                    names[row] = dcs_follow._name(place.db, place.sheet, term.lid, cpu_paths)
            try:
                if term.side == "L":
                    found = dcs_follow.makers(place.db, place.sheet, term.lid, cpu_paths)
                else:
                    found = dcs_follow.readers(place.db, place.sheet, term.lid, cpu_paths)
            except Exception:                   # noqa: BLE001 -- a register or a wire it cannot place
                found = []
            targets, seen = [], {(place.db, place.sheet)}
            for db, on, net in found:
                if (db, int(on)) not in seen:
                    seen.add((db, int(on)))
                    targets.append(Target(db, int(on), (net,), _label(db, int(on), place.db)))
            targets = targets or read.own.get(row, [])
            if targets:
                out[row] = targets
    return out, {row: name for row, name in names.items() if name}


class _Job(QThread):
    """Reading off the UI thread; left undone when something else was asked for first."""
    done = Signal(int, object, str, object)     # seq, what it gave, what failed, what it was about

    def __init__(self, seq: int, wanted, work, about=None):
        super().__init__()
        self._seq, self._wanted, self._work, self._about = seq, wanted, work, about

    def run(self):
        if not self._wanted(self._seq):
            return
        try:
            answer = self._work()
        except Exception as exc:                # noqa: BLE001 -- a damaged database, a signal no sheet draws
            self.done.emit(self._seq, None, str(exc) or type(exc).__name__, self._about)
        else:
            self.done.emit(self._seq, answer, "", self._about)


_RUNNING: set = set()       # held here, so that closing the window ends no running thread


# ── the sheet drawn ──────────────────────────────────────────────────────────

class _Scene(QGraphicsScene):
    """A sheet drawn as the design database holds it, the signal looked at marked."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.rows: list = []                    # [(QRectF, row)] of the edge columns
        self.focus = QRectF()                   # where the mark is to be seen
        self.maker = QRectF()                   # the block that makes the marked signal
        self.side = ""                          # the edge column it is marked in, "L" or "R"
        self.blocks: list = []                  # [(QRectF, block)]
        self.taps: list = []                    # [(QRectF, net)] of the simulated values
        self._paths: list = []                  # [(QPainterPath, net)] of the simulated wires
        self._states: dict = {}                 # {net: State} while simulating
        self._ymax, self._right = 0.0, 0.0
        self._row, self._marked = QRectF(), QRectF()

    def sx(self, x: float) -> float:
        return MARGIN_L + x * SC

    def sy(self, y: float) -> float:
        return (self._ymax - y) * SC + MARGIN_T

    def row_at(self, at: QPointF):
        return next((row for rect, row in self.rows if rect.contains(at)), None)

    def block_at(self, at: QPointF):
        return next((block for rect, block in self.blocks if rect.contains(at)), None)

    def value_at(self, at: QPointF):
        """The net whose simulated value is at that point, else None."""
        return next((net for rect, net in self.taps if rect.contains(at)), None)

    def wire_at(self, at: QPointF):
        return next((net for path, net in self._paths if path.contains(at)), None)

    def draw(self, read: Read, mark: str, leads: dict, names: dict, states: dict = None) -> None:
        """Draw the sheet, `mark` marked; the rows in `leads` ({row: [Target]}) are links,
        and `names` ({row: name}) names the rows the sheet leaves unnamed. With `states`
        ({net: State}, a simulation) the wires show their values."""
        self.clear()
        self.rows, self.side = [], ""
        self.blocks, self.taps, self._paths, self._states = [], [], [], states or {}
        self.maker, self._row, self._marked = QRectF(), QRectF(), QRectF()
        sh = read.sheet
        self._ymax, self._right = sh.ymax, MARGIN_L + sh.xmax * SC + 30
        self._wires(sh, mark)
        self._blocks(sh, read.inverted, mark)
        self._terminals(sh, names, mark, leads)
        self._texts(sh)
        self._frame(sh)
        if states:
            self._values(sh)
        page = self.itemsBoundingRect().adjusted(-30, -30, 30, 30)
        paper = self.addRect(page, QPen(_GRID, 1), QBrush(_WHITE))
        paper.setZValue(-10)
        self.setSceneRect(page.adjusted(-20, -20, 20, 20))
        # The block that makes it, else its row, else wherever its wires run.
        self.focus = next((r for r in (self.maker, self._row, self._marked) if not r.isNull()), QRectF())

    def region(self, sh, mark: str) -> QRectF:
        """The part of the drawn sheet that makes `mark`: the blocks it is made by, back to
        the rows it starts from, with their wires and its own row; null when it is not drawn."""
        if not mark:
            return QRectF()
        makers: dict = {}                       # {net: [block that puts it out]}
        for b in sh.blocks:
            for pin in b.pins:
                if len(pin) > 5 and pin[2] and pin[5]:
                    makers.setdefault(pin[5], []).append(b)
        nets, todo, blocks, seen = {mark}, [mark], [], set()
        while todo:
            for b in makers.get(todo.pop(), ()):
                if b.bid in seen:
                    continue
                seen.add(b.bid)
                blocks.append(b)
                for pin in b.pins:
                    if len(pin) > 5 and not pin[2] and pin[5] and pin[5] not in nets:
                        nets.add(pin[5])
                        todo.append(pin[5])
        ys: list = []
        for b in blocks:
            ys += [self.sy(b.box[1]), self.sy(b.box[3])] if b.box else [self.sy(b.y) - 20, self.sy(b.y) + 20]
        ys += [self.sy(y) for w in sh.wires if w.signalid in nets for line in w.polylines for _x, y in line]
        for t in sh.terms:
            if t.lid in nets:
                ys += [self.sy(t.y) - 12, self.sy(t.y) + 24]
        if not ys:
            return QRectF()
        page = self.sceneRect()
        return QRectF(page.left(), min(ys), page.width(), max(ys) - min(ys))

    # wires, where the design puts them
    def _wires(self, sh, mark: str) -> None:
        for wire in sh.wires:
            here = bool(mark) and wire.signalid == mark
            state = self._states.get(wire.signalid)
            pen = QPen(_MARK, 3.4) if here else QPen(_WIRE, 1.1)
            if state is not None:
                if not state.on_off:
                    pen = QPen(_FIGURE, 1.6)
                elif state.value is None:
                    pen = QPen(_UNKNOWN, 1.4, Qt.PenStyle.DashLine)
                else:
                    pen = QPen(_ON, 2.8) if state.value == 1 else QPen(_OFF, 1.4)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            for line in wire.polylines:
                if len(line) < 2:
                    continue
                path = QPainterPath(QPointF(self.sx(line[0][0]), self.sy(line[0][1])))
                for x, y in line[1:]:
                    path.lineTo(self.sx(x), self.sy(y))
                if here and state is not None:          # the mark shows round its value
                    glow = QColor(_MARK)
                    glow.setAlpha(90)
                    self.addPath(path, QPen(glow, 8)).setZValue(-2.5)
                item = self.addPath(path, pen)
                item.setZValue(-1.5 if here else -2)
                if state is not None:
                    stroke = QPainterPathStroker()
                    stroke.setWidth(9)
                    self._paths.append((stroke.createStroke(path), wire.signalid))
                if here:
                    self._marked = self._marked.united(item.sceneBoundingRect())
            if wire.signalid[:1] == "a" and wire.polylines:     # a net of the sheet's own: its name on it
                line = max(wire.polylines, key=len)
                x, y = line[len(line) // 2]
                label = self.addText(wire.signalid, QFont(_FONT, 10))
                label.setDefaultTextColor(_MARK if here else _LINK)
                label.setPos(self.sx(x) - 6, self.sy(y) - 16)

    # the simulated values: where a block puts a signal out, and where a row hands one over
    def _values(self, sh) -> None:
        for block in sh.blocks:
            for pin in block.pins:
                if len(pin) > 5 and pin[2] and pin[5] in self._states:
                    self._value(pin[5], self.sx(pin[0]) + 2, self.sy(pin[1]) - 8)
        for term in sh.terms:
            if term.lid in self._states:
                x = MARGIN_L + 3 if term.side == "L" else self._right - 3
                self._value(term.lid, x, self.sy(term.y) - 8, leftwards=term.side != "L")

    def _value(self, net: str, x: float, y: float, leftwards: bool = False) -> None:
        state = self._states[net]
        ink, fill = _TAGS["figure" if not state.on_off and state.value is not None else
                          None if state.value is None else int(state.value == 1)]
        font = QFont(_FONT)
        font.setPixelSize(11)
        font.setBold(True)
        words = shown(state.value)
        width = max(15, QFontMetrics(font).horizontalAdvance(words) + 8)
        rect = QRectF(x - width if leftwards else x, y, width, 16)
        box = self.addRect(rect, QPen(_MARK, 2.4) if state.held else QPen(fill.darker(115), 1), QBrush(fill))
        box.setZValue(9)
        box.setToolTip(state.tip)
        text = self.addText(words, font)
        text.setDefaultTextColor(ink)
        text.setPos(rect.center().x() - text.boundingRect().width() / 2,
                    rect.center().y() - text.boundingRect().height() / 2)
        text.setZValue(10)
        text.setToolTip(state.tip)
        self.taps.append((rect, net))

    # blocks: by their symbol, else as a box with their name
    def _blocks(self, sh, inverted: dict, mark: str) -> None:
        shapes, specs = _shapes(), sheet_render._macro_pins() or {}
        for block in sh.blocks:
            drawn = self._symbol(block, shapes.get(block.sym or ""))
            if not drawn:
                (self._box if block.box else self._fallback)(block)
            spec = specs.get(block.sym) or specs.get((block.sym or "").strip()) or {}
            self._inverted(block, inverted.get(block.bid, ()), spec, ring=drawn)
            if mark:
                self._mark_block(block, mark)
            if block.box:
                xl, yb, xr, yt = block.box
                rect = QRectF(self.sx(xl), self.sy(yt), (xr - xl) * SC, (yt - yb) * SC)
            else:
                rect = QRectF(self.sx(block.x), self.sy(block.y), 9 * SC, 6 * SC)
            self.blocks.append((rect, block))

    def _symbol(self, b, shape) -> bool:
        """Draw a block by its symbol; False when there is none, or no box to put it in."""
        if not shape or not b.box:
            return False
        xl, yb, xr, yt = b.box
        left, top, w, h = self.sx(xl), self.sy(yt), (xr - xl) * SC, (yt - yb) * SC
        if w <= 1 or h <= 1:
            return False
        try:
            def at_x(v):
                return left + v * SC

            def at_y(v):
                return top + v * SC

            self.addRect(left, top, w, h, QPen(Qt.PenStyle.NoPen), QBrush(_WHITE))     # over the wires
            pen, filled, hollow = QPen(_SYMBOL, 1.4), QBrush(_SYMBOL), QBrush(Qt.BrushStyle.NoBrush)
            for x1, y1, x2, y2 in shape.get("lines", []):
                self.addLine(at_x(x1), at_y(y1), at_x(x2), at_y(y2), pen)
            for x, y, rw, rh, fill in shape.get("rects", []):
                self.addRect(at_x(x), at_y(y), rw * SC, rh * SC, pen, filled if fill else hollow)
            for cx, cy, r, fill in shape.get("circles", []):
                self.addEllipse(at_x(cx - r), at_y(cy - r), 2 * r * SC, 2 * r * SC, pen, filled if fill else hollow)
            for text in shape.get("texts", []):
                x, y, size, words = text[0], text[1], text[2], text[3]
                colour = text[4] if len(text) > 4 else ""
                px = max(5, int(size * SC))
                font = QFont(_FONT)
                font.setPixelSize(px)
                item = self.addText(str(words), font)
                black = not colour or colour.lower() in ("#000000", "#000", "black")
                item.setDefaultTextColor(_SYMBOL if black else QColor(colour))
                item.setPos(at_x(x) - 2, at_y(y) - px)
            self._tag(b, left, top)
            places = shape.get("params")
            if places:                          # the block's values in the places its symbol keeps for them
                for x, y, size, number in places:
                    value = (b.parammap or {}).get(int(number))
                    if not value or b.tag and str(value).strip() in (b.tag.strip(), b.tdes.strip()):
                        continue
                    px = max(7, int(size * SC))
                    font = QFont(_FONT)
                    font.setPixelSize(px)
                    item = self.addText(str(value)[:12], font)
                    item.setDefaultTextColor(_SYMBOL)
                    item.setPos(at_x(x) - 2, at_y(y) - px)
            else:
                self._label_and_values(b, left, top, top + h + 2)
            self._order(b, left + w - 18, top + h - 1)
            self._tip(b, QRectF(left, top, w, h))
            return True
        except (TypeError, ValueError, IndexError):     # a symbol drawn otherwise than expected
            return False

    def _box(self, b) -> None:
        xl, yb, xr, yt = b.box
        left, top, right, bottom = self.sx(xl), self.sy(yt), self.sx(xr), self.sy(yb)
        w, h = right - left, bottom - top
        self.addRect(left, top, w, h, QPen(_BLOCK, 1.1), QBrush(_BODY))
        self.addRect(left, top, w, 18, QPen(Qt.PenStyle.NoPen), QBrush(_BLOCK))
        name = self.addText(str(b.name)[:16], QFont(_FONT, 11, QFont.Weight.Bold))
        name.setDefaultTextColor(_WHITE)
        name.setPos(left + 2, top - 1)
        self._tag(b, left, top)
        self._label_and_values(b, left, top, bottom + 2)
        self._order(b, right - 18, bottom - 1)
        for pin in b.pins:
            x, y, out, label = self.sx(pin[0]), self.sy(pin[1]), pin[2], pin[3]
            joined = pin[4] if len(pin) > 4 else True
            self.addEllipse(x - 2.6, y - 2.6, 5.2, 5.2, QPen(_BLOCK, 0.7),
                            QBrush(_BLOCK if joined else QColor("#c8ccd4")))
            if label:
                text = self.addText(str(label)[:10 if out else 12], QFont(_FONT, 10))
                text.setDefaultTextColor(_TEXT if joined else QColor("#9098a6"))
                text.setPos(x - 6 - 7.2 * len(str(label)[:10]) * 0.62 if out else x + 5, y - 8)
        self._tip(b, QRectF(left, top, w, h))

    def _fallback(self, b) -> None:
        """A block the macro table does not know, where the design puts it."""
        x, y, w, h = self.sx(b.x), self.sy(b.y), 9 * SC, 6 * SC
        self.addRect(x, y, w, h, QPen(_BLOCK, 1.1), QBrush(_BODY))
        self.addRect(x, y, w, 18, QPen(Qt.PenStyle.NoPen), QBrush(_BLOCK))
        name = self.addText(str(b.name)[:12], QFont(_FONT, 11, QFont.Weight.Bold))
        name.setDefaultTextColor(_WHITE)
        name.setPos(x + 2, y - 1)
        self._order(b, x + w - 18, y + h - 1)
        self._tip(b, QRectF(x, y, w, h))

    def _tag(self, b, left: float, top: float) -> None:
        if b.tag:
            tag = self.addText(str(b.tag), QFont(_FONT, 11, QFont.Weight.Bold))
            tag.setDefaultTextColor(_RED)
            tag.setPos(left, top - 60)
            if b.tdes:
                said = self.addText(str(b.tdes)[:26], QFont(_FONT, 10))
                said.setDefaultTextColor(QColor("#444444"))
                said.setPos(left, top - 39)

    def _label_and_values(self, b, left: float, top: float, below: float) -> None:
        if b.label:
            label = self.addText(str(b.label), QFont(_FONT, 10))
            label.setDefaultTextColor(_TEXT)
            label.setPos(left, top - 18)
        for value in b.params[:4]:
            item = self.addText(str(value)[:14], QFont(_FONT, 10))
            item.setDefaultTextColor(QColor("#333333"))
            item.setPos(left, below)
            below += 13

    def _order(self, b, x: float, y: float) -> None:
        if b.exorder >= 0:
            order = self.addText("%02d" % b.exorder, QFont(_FONT, 11, QFont.Weight.Bold))
            order.setDefaultTextColor(_RED)
            order.setPos(x, y)

    def _tip(self, b, rect: QRectF) -> None:
        """What a block is, on hovering over it."""
        cover = self.addRect(rect, QPen(Qt.PenStyle.NoPen), QBrush(Qt.BrushStyle.NoBrush))
        cover.setZValue(7)
        said = f"{b.name} ({b.code})" if b.name and b.name != b.code else (b.code or b.sym)
        cover.setToolTip("\n".join(filter(None, (said, "  ".join(filter(None, (b.tag, b.tdes))),
                                                 "Click for what it does and its settings"))))

    def _inverted(self, b, pins, spec: dict, ring: bool) -> None:
        """A NOT on a pin: a ring just outside a block drawn by its symbol, a hollow dot on
        the pin of one drawn as a box."""
        for number, net in pins:
            info = (spec.get("pins") or {}).get(str(number))
            if info:
                x, y, out = b.x + float(info["dx"]), b.y + float(info["dy"]), info.get("side") == "out"
            else:                               # pins placed from the wires' ends: by the net
                pin = next((p for p in b.pins if len(p) > 5 and net and p[5] == net), None)
                if pin is None:
                    continue
                x, y, out = pin[0], pin[1], pin[2]
            x, y = self.sx(x), self.sy(y)
            if ring:
                x += 6.0 if out else -6.0
            item = self.addEllipse(x - 4.2, y - 4.2, 8.4, 8.4, QPen(_SYMBOL if ring else _BLOCK, 1.3), QBrush(_WHITE))
            item.setZValue(4)
            item.setToolTip(_NOT_TIP)

    def _mark_block(self, b, mark: str) -> None:
        """The pins the signal is on; the block that makes it framed."""
        for pin in b.pins:
            if len(pin) > 5 and pin[5] == mark:
                x, y = self.sx(pin[0]), self.sy(pin[1])
                dot = self.addEllipse(x - 3.6, y - 3.6, 7.2, 7.2, QPen(_MARK, 1), QBrush(_MARK))
                dot.setZValue(5)
                if pin[2] and b.box:
                    xl, yb, xr, yt = b.box
                    rect = QRectF(self.sx(xl), self.sy(yt), (xr - xl) * SC, (yt - yb) * SC).adjusted(-5, -5, 5, 5)
                    frame = self.addRect(rect, QPen(_MARK, 2.4), QBrush(Qt.BrushStyle.NoBrush))
                    frame.setZValue(6)
                    if self.maker.isNull():
                        self.maker = rect
                    self._marked = self._marked.united(rect)

    # the columns at the edges
    def _terminals(self, sh, names: dict, mark: str, leads: dict) -> None:
        for row, t in enumerate(sh.terms):
            y = self.sy(t.y)
            here = bool(mark) and t.lid == mark
            fill = _MARK_FILL if here else None
            link = row in leads
            name = t.linename or names.get(row, "")
            refs = t.refs or [target.label.split("  ")[0] for target in leads.get(row, [])][:3]
            if t.side == "L":
                high = max(self._refs(250, 80, y, refs, link, fill),
                           self._cell(0, 250, y, name, wrap=True, fill=fill),
                           self._cell(330, 110, y, t.lid, link=link, fill=fill), 20)
                rect = QRectF(0, y - 10, MARGIN_L, high)
            else:
                x0 = self._right
                high = max(self._cell(x0, 90, y, t.lid, link=link, fill=fill),
                           self._refs(x0 + 90, 80, y, refs, link, fill),
                           self._cell(x0 + 180, 260, y, name, wrap=True, fill=fill), 20)
                rect = QRectF(x0, y - 10, MARGIN_R, high)
            if here:
                ring = self.addRect(rect, QPen(_MARK, 2.4), QBrush(Qt.BrushStyle.NoBrush))
                ring.setZValue(3)
                if self._row.isNull():
                    self._row, self.side = rect, t.side
                self._marked = self._marked.united(rect)
            if t.lid:
                self.rows.append((rect, row))
                cover = self.addRect(rect, QPen(Qt.PenStyle.NoPen), QBrush(Qt.BrushStyle.NoBrush))
                cover.setZValue(8)
                cover.setToolTip(_row_tip(t, leads.get(row)))

    def _cell(self, x0, w, y, text, wrap=False, link=False, fill=None) -> float:
        font = QFont(_FONT, 11, QFont.Weight.Bold if link else QFont.Weight.Normal)
        item = self.addText("", font)
        item.setDefaultTextColor(_LINK if link else _TEXT)
        if wrap:                                # a long name goes on to another line
            item.setTextWidth(w - 8)
            item.setPlainText(str(text))
        else:
            item.setPlainText(QFontMetrics(font).elidedText(str(text), Qt.TextElideMode.ElideRight, int(w - 8)))
        high = max(20, item.boundingRect().height() + 2)
        box = self.addRect(x0, y - 10, w, high, QPen(_GRID, 1), QBrush(fill or _WHITE))
        box.setZValue(-1)
        item.setPos(x0 + 3, y - 11)
        return high

    def _refs(self, x0, w, y, refs, link, fill) -> float:
        lines = list(refs) or [""]
        high = max(20, 14 * len(lines) + 6)
        box = self.addRect(x0, y - 10, w, high, QPen(_GRID, 1), QBrush(fill or _WHITE))
        box.setZValue(-1)
        font = QFont(_FONT, 11, QFont.Weight.Bold if link else QFont.Weight.Normal)
        metrics, top = QFontMetrics(font), y - 11
        for line in lines:
            item = self.addText(metrics.elidedText(str(line), Qt.TextElideMode.ElideRight, int(w - 8)), font)
            item.setDefaultTextColor(_LINK if link else _TEXT)
            item.setPos(x0 + 3, top)
            top += 14
        return high

    def _texts(self, sh) -> None:
        for text in sh.texts:
            item = self.addText(text.s, QFont(_FONT, 10))
            item.setDefaultTextColor(QColor("#555555"))
            item.setPos(self.sx(text.x), self.sy(text.y))

    def _frame(self, sh) -> None:
        top, right, bottom = MARGIN_T - 38, self._right, self.sy(sh.ymin) + 30
        heads = [(0, "Line Name"), (255, "From"), (335, "LID"), (MARGIN_L + 20, "Logic Chart"),
                 (right, "LID"), (right + 95, "To"), (right + 185, "Line Name")]
        for x, words in heads:
            head = self.addText(words, QFont(_FONT, 13, QFont.Weight.Bold))
            head.setDefaultTextColor(_TEXT)
            head.setPos(x + 2, top)
        for x in (0, MARGIN_L, right, right + MARGIN_R):
            self.addLine(x, top + 22, x, bottom, QPen(_GRID, 1))
        self.addLine(0, top + 20, right + MARGIN_R, top + 20, QPen(_GRID, 1))
        # As T_Designer_Lite names a sheet: its controller, comment, loop, sheet and title.
        parts = ["CPU%s  %s" % (sh.cpuno, sh.cpuname) if sh.cpuno is not None else "", sh.comment1,
                 "Loop %s" % sh.loopno_raw if sh.loopno_raw else "",
                 "Sheet %s" % sh.loopsheetno if sh.loopsheetno else "", sh.title]
        title = self.addText("  ".join(p for p in parts if p) or "Sheet %s" % sh.id,
                             QFont(_FONT, 13, QFont.Weight.Bold))
        title.setDefaultTextColor(QColor("#0B3D91"))
        title.setPos(0, top - 30)


def _row_tip(term, leads) -> str:
    made = term.side == "L"
    if not leads:
        return ("No sheet is known to make it: it comes from the plant or an operator, or over a "
                "register the design gives no sender for" if made else "No other sheet reads it")
    head = "Made on" if made else "Read on"
    shown = [f"  {t.label}" for t in leads[:8]]
    more = [f"  and {len(leads) - 8} more"] if len(leads) > 8 else []
    return "\n".join([f"{head}:", *shown, *more, "", "Click to go there"])


def picture(read: Read, mark: str, width: float, dpr: float = 1.0, most: float = 0.8) -> tuple:
    """(QImage, width, height, cut) of the sheet drawn as the window draws it, `mark` marked, at
    most `width` px across, for the chat (ui/claude_assistant/sheet_pictures.py). Where what
    makes the mark takes much less than the sheet's height, only that band of the sheet is
    drawn, the whole width with it, since a block is read by the rows at the edges: `cut`
    says so. The image has dpr pixels a point. On the UI thread: the sheet is drawn by Qt."""
    scene = _Scene()
    scene.draw(read, mark, read.own, {})
    whole, shown, cut = scene.sceneRect(), scene.sceneRect(), False
    part = scene.region(read.sheet, mark)
    if not part.isNull():
        top, bottom = max(whole.top(), part.top() - 70), min(whole.bottom(), part.bottom() + 70)
        if bottom - top < whole.height() * 0.75:
            shown, cut = QRectF(whole.left(), top, whole.width(), bottom - top), True
    scale = min(most, width / max(shown.width(), 1.0))
    w, h = shown.width() * scale, shown.height() * scale
    image = QImage(max(1, round(w * dpr)), max(1, round(h * dpr)), QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(_WHITE)
    painter = QPainter(image)
    painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing
                           | QPainter.RenderHint.SmoothPixmapTransform)
    scene.render(painter, QRectF(0, 0, image.width(), image.height()), shown)
    painter.end()
    return image, w, h, cut


class _View(QGraphicsView):
    """The sheet: dragged by the hand, zoomed with Ctrl + wheel, clicked."""
    zoomed = Signal(float)
    clicked = Signal(QPointF, bool)             # where on the sheet, and whether with the right button
    pointed = Signal(QPointF)                   # the mouse is over that point, no button down

    def __init__(self):
        super().__init__()
        self.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self.setMouseTracking(True)
        self._pressed = self._last = None
        self._dragged = False

    def wheelEvent(self, event):
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.zoomed.emit(_ZOOM ** (event.angleDelta().y() / 120))
            event.accept()
        else:
            super().wheelEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._pressed = self._last = event.position().toPoint()
            self._dragged = False
            event.accept()
        elif event.button() == Qt.MouseButton.RightButton:
            self.clicked.emit(self.mapToScene(event.position().toPoint()), True)
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        at = event.position().toPoint()
        if self._pressed is None:
            self.pointed.emit(self.mapToScene(at))
            super().mouseMoveEvent(event)
            return
        if not self._dragged and (at - self._pressed).manhattanLength() > QApplication.startDragDistance():
            self._dragged = True
            self.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)
        if self._dragged:
            step = at - self._last
            self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - step.x())
            self.verticalScrollBar().setValue(self.verticalScrollBar().value() - step.y())
        self._last = at
        event.accept()

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton or self._pressed is None:
            super().mouseReleaseEvent(event)
            return
        if not self._dragged:
            self.clicked.emit(self.mapToScene(event.position().toPoint()), False)
        self._pressed, self._dragged = None, False
        self.viewport().unsetCursor()
        event.accept()


# ── the window ───────────────────────────────────────────────────────────────

class LogicSheetWindow(kit.Window):
    """The window: a sheet, the signal marked on it, and where its rows lead. With `cards`
    a right-click offers a row's signal to the cards beside DB Search's list (`card`)."""
    card = Signal(str)          # a signal's cards are asked for, by its address
    settled = Signal()          # what was asked for is shown, or could not be

    def __init__(self, parent=None, cards: bool = True):
        super().__init__("DCS logic sheet", parent)
        self._cards = cards
        self._folder, self._cpu_paths = "", {}
        self._place: Place | None = None
        self._read: Read | None = None
        self._mark = ""                         # the net marked on the sheet shown
        self._leads: dict = {}                  # {row: [Target]} of the sheet shown
        self._names: dict = {}                  # {row: name} found for its unnamed rows
        self._found = False                     # those are the engine's, not the sheet's own
        self._back: list = []                   # [Place] gone through, and gone back from
        self._ahead: list = []
        self._seq = self._lead_seq = 0
        self._want = (True, False)              # of the sheet asked for: kept in history, window brought up
        self._sheets: OrderedDict = OrderedDict()   # (db, sheet) -> Read, the last few
        self._lead_cache: dict = {}                 # (db, sheet) -> ({row: [Target]}, {row: name})
        self._shown_at = 0.0
        self._laid_out = True
        self._note_for = ""                     # what the note line says: "", "wait", "mark", "failed"

        self._block: BlockCard | None = None    # the card of a block, once one was asked for
        self._scene = _Scene(self)
        self._view = _View()
        self._view.setScene(self._scene)
        self._view.zoomed.connect(self._zoom)
        self._view.clicked.connect(self._on_click)
        self._view.pointed.connect(self._point)

        self._btn_back = kit.button("", "chevron-left", self._go_back, "Back (Alt+Left)", "quiet")
        self._btn_ahead = kit.button("", "chevron-right", self._go_ahead, "Forward (Alt+Right)", "quiet")
        self._title = kit.label("", "title")
        self._note = kit.label(wrap=True)
        self._note.hide()
        self._btn_sim = kit.button("Simulate", "zap", self._simulate,
                                   "Show a value on every wire, and set any of them", checkable=True)
        self._sim = SimBar()
        self._sim.hide()
        self._sim.redraw.connect(self._redraw)
        self._sim.go.connect(lambda db, sheet, net, name: self._go(Place(db, sheet, (net,), name)))

        lay = self.col
        lay.setContentsMargins(12, 10, 12, 12)
        lay.setSpacing(8)
        lay.addLayout(kit.line(
            self._btn_back, self._btn_ahead, (self._title, 1),
            kit.label("Click a block for what it does, a row at an edge for its sheet  ·  Ctrl + wheel "
                      "to zoom", "3"),
            self._btn_sim,
            kit.button("Fit", "expand", self._fit, "The whole sheet in the window (Ctrl+0)")))
        lay.addWidget(self._sim)
        lay.addWidget(self._note)
        lay.addWidget(self._view, 1)

        self._slow = QTimer(self)
        self._slow.setSingleShot(True)
        self._slow.setInterval(_SLOW_MS)
        self._slow.timeout.connect(lambda: self._tell("Reading the sheet…", for_="wait"))
        self._leads_slow = QTimer(self)
        self._leads_slow.setSingleShot(True)
        self._leads_slow.setInterval(_LEADS_SLOW_MS)
        self._leads_slow.timeout.connect(self._leads_waited)
        for keys, slot in (("Alt+Left", self._go_back), ("Backspace", self._go_back),
                           ("Alt+Right", self._go_ahead), ("Ctrl+0", self._fit)):
            QShortcut(QKeySequence(keys), self, slot)

        area = (parent.screen() if parent else QGuiApplication.primaryScreen()).availableGeometry()
        self.resize(min(1400, int(area.width() * 0.9)), int(area.height() * 0.85))
        self._name_sheet()

    # ── what is shown ─────────────────────────────────────────────────────
    def bring_up(self) -> None:
        if not self.isVisible():
            self._shown_at = time.monotonic()
        self.show()
        self.raise_()
        self.activateWindow()
        self._view.setFocus()

    def show_signal(self, folder: str, ref: str, name: str = "", bring_up: bool = False) -> None:
        """Turn to the sheet that makes the signal at `ref` ("<file>|<sheet>|<net>"), marked;
        `bring_up` shows the window once it is drawn."""
        self._seq += 1
        self._want = (True, bring_up)
        self._slow.start()
        known = dict(self._cpu_paths) if folder == self._folder and self._cpu_paths else None
        self._run(self._seq, lambda: _resolve(folder, ref, name, known), self._on_resolved)

    def show_case(self, folder: str, ref: str, name: str, line: str, until: float) -> None:
        """Turn to a signal's sheet with Simulate on, as a case leaves the plant at that time."""
        self._btn_sim.setChecked(True)
        self._sim.show()
        self._sim.play(folder, line, until)
        self.show_signal(folder, ref, name, bring_up=True)

    def _on_resolved(self, seq: int, answer, failed: str, _about) -> None:
        if seq != self._seq:
            return                              # another signal was asked for since
        if failed:
            self._failed(failed)
            return
        folder, _dbs, self._cpu_paths, place = answer
        if self._btn_sim.isChecked() and folder != self._folder:
            self._sim.open(folder)
        self._folder = folder
        self._go(place, *self._want)

    def _go(self, place: Place, record: bool = True, bring_up: bool = False) -> None:
        self._seq += 1
        read = self._sheets.get((place.db, place.sheet))
        if read is not None:                    # read before: at once
            self._slow.stop()
            self._show(place, read, record)
            self.settled.emit()
            if bring_up:
                self.bring_up()
            return
        self._want = (record, bring_up)
        self._slow.start()
        self._run(self._seq, lambda: (place, _read(place)), self._on_read)

    def _run(self, seq: int, work, slot, about=None, leads: bool = False) -> None:
        def wanted(s):
            return s == (self._lead_seq if leads else self._seq)
        job = _Job(seq, wanted, work, about)
        job.done.connect(slot)
        _RUNNING.add(job)
        job.finished.connect(lambda: _RUNNING.discard(job))
        job.start()

    def _on_read(self, seq: int, answer, failed: str, _about) -> None:
        if seq != self._seq:
            return                              # another sheet was asked for since
        if failed:
            self._failed(failed)
            return
        self._slow.stop()
        place, read = answer
        self._show(place, read, self._want[0])
        self.settled.emit()
        if self._want[1]:
            self.bring_up()

    def _failed(self, why: str) -> None:
        self._slow.stop()
        self._tell(f"This sheet could not be shown: {why}", "red", "failed")
        self.settled.emit()
        if self._want[1]:
            self.bring_up()

    def _show(self, place: Place, read: Read, record: bool) -> None:
        if record and self._place is not None:
            here = self._here()
            if here[:3] != place[:3]:
                self._back.append(here)
                self._ahead.clear()
        key = (place.db, place.sheet)
        self._sheets[key] = read
        self._sheets.move_to_end(key)
        while len(self._sheets) > _KEPT:
            self._sheets.popitem(last=False)
        nets = _nets(read.sheet)
        self._place, self._read = place, read
        self._mark = next((n for n in place.nets if n and n in nets), "")
        cached = self._lead_cache.get(key)
        self._found = cached is not None
        self._leads, self._names = cached if cached is not None else (read.own, {})
        self._draw()
        self._lay_out()
        self._name_sheet()
        if self._mark or not place.nets:
            self._tell("")
        else:
            self._tell(f"{place.name or place.nets[0]} is not among this sheet's wires and rows, "
                       "so nothing is marked.", for_="mark")
        self._leads_slow.stop()
        if cached is None:
            self._lead_seq += 1
            seq, cpu_paths = self._lead_seq, self._cpu_paths
            self._leads_slow.start()
            self._run(seq, lambda: _leads(place, read, cpu_paths, lambda: self._lead_seq == seq),
                      self._on_leads, key, leads=True)

    def _leads_waited(self) -> None:
        if not self._note_for:
            self._tell("Finding where its rows lead, across the controllers: the first time takes some "
                       "seconds. The rows in blue can be followed already.", for_="wait")

    def _on_leads(self, _seq: int, answer, failed: str, key) -> None:
        if failed or answer is None:
            return                              # the sheet's own references stay
        self._lead_cache[key] = answer
        if self._place is None or self._read is None or (self._place.db, self._place.sheet) != key:
            return
        self._leads_slow.stop()
        if self._note_for == "wait":
            self._tell("")
        self._leads, self._names = answer
        self._found = True
        self._redraw()

    def _draw(self) -> None:
        states = None
        if self._btn_sim.isChecked():
            place = self._place
            states = self._sim.states(self._folder, place.db, place.sheet, _nets(self._read.sheet))
        self._scene.draw(self._read, self._mark, self._leads, self._names, states)

    def _redraw(self) -> None:
        """Draw the sheet shown again, where it is in view."""
        if self._read is None:
            return
        centre = self._view.mapToScene(self._view.viewport().rect().center())
        self._draw()
        self._view.centerOn(centre)
        self._refresh_block()

    def _simulate(self) -> None:
        on = self._btn_sim.isChecked()
        self._sim.setVisible(on)
        if not on:
            self._sim.stop()
            self._redraw()
        elif self._folder:
            self._sim.open(self._folder)

    def _refresh_block(self) -> None:
        if self._block is not None and self._block.isVisible():
            self._block.refresh()

    def _open_block(self, block) -> None:
        place, read = self._place, self._read
        if self._block is None:
            self._block = BlockCard(self._sim, self._btn_sim.isChecked, self)
        names = {term.lid: term.linename or self._names.get(row, "")
                 for row, term in enumerate(read.sheet.terms) if term.lid}
        self._block.show_block(Shows(
            place.db, place.sheet, block.bid, block.code, block.sym,
            {str(number): value for number, value in block.parammap.items()},
            f"{read.label}  {read.sheet.title}".strip(), "  ".join(filter(None, (block.tag, block.tdes))), names))

    def _here(self) -> Place:
        """Where the window is, with what is marked there."""
        place = self._place or Place("", 0)
        return place._replace(nets=(self._mark,) if self._mark else ())

    def _go_back(self) -> None:
        if self._back and self._place is not None:
            self._ahead.append(self._here())
            self._go(self._back.pop(), record=False)

    def _go_ahead(self) -> None:
        if self._ahead and self._place is not None:
            self._back.append(self._here())
            self._go(self._ahead.pop(), record=False)

    def _name_sheet(self) -> None:
        read = self._read
        text = f"{read.label}  ·  {read.sheet.title}" if read else ""
        self._title.setText(text)
        self.setWindowTitle(f"DCS logic sheet — {text}" if text else "DCS logic sheet")
        self._btn_back.setEnabled(bool(self._back))
        self._btn_ahead.setEnabled(bool(self._ahead))

    def _tell(self, text: str, ink: str = "2", for_: str = "") -> None:
        self._note.setText(text)
        self._note.setVisible(bool(text))
        kit.set_ink(self._note, ink)
        self._note_for = for_ if text else ""

    # ── a click ───────────────────────────────────────────────────────────
    def _point(self, at: QPointF) -> None:
        row = self._scene.row_at(at)
        live = self._scene.value_at(at) is not None or row is None and (
            self._scene.block_at(at) is not None or self._scene.wire_at(at) is not None)
        self._view.viewport().setCursor(Qt.CursorShape.PointingHandCursor if row in self._leads or live
                                        else Qt.CursorShape.ArrowCursor)

    def _on_click(self, at: QPointF, right: bool) -> None:
        if self._read is None or self._place is None:
            return
        if not right and time.monotonic() - self._shown_at < QApplication.doubleClickInterval() / 1000:
            return                              # the second press of the double-click that opened it
        row = self._scene.row_at(at)
        net = self._scene.value_at(at)
        if net is None and row is None:
            block = self._scene.block_at(at)
            if block is not None:
                self._open_block(block)
                return
            net = self._scene.wire_at(at)
        if net is not None:                     # simulating: a wire or its value
            self._sim.act(self._place.db, self._place.sheet, net, right)
            return
        if row is None:
            return
        term = self._read.sheet.terms[row]
        name = term.linename or self._names.get(row, "") or term.lid
        leads = self._leads.get(row, [])
        if right and not self._cards and not leads:
            return
        if right or len(leads) > 1:
            menu = QMenu(self)
            if right and self._cards:
                ref = self._card_ref(row)
                menu.addAction(f"Show {name} on the cards", lambda: self.card.emit(ref))
                if leads:
                    menu.addSeparator()
            for target in leads[:_MENU]:
                menu.addAction(target.label, lambda t=target: self._follow(t, name))
            if len(leads) > _MENU:
                more = menu.addAction(f"and {len(leads) - _MENU} more")
                more.setEnabled(False)
            menu.exec(QCursor.pos())
        elif leads:
            self._follow(leads[0], name)
        else:
            QToolTip.showText(QCursor.pos(), _row_tip(term, []) if self._found else "Finding where it leads…",
                              self._view)

    def _card_ref(self, row: int) -> str:
        """The address of a row's signal where it is made, which is where the cards know it:
        an input's maker, as the engine or else the sheet's own reference gives it, and this
        sheet for an output or an input nothing is known to make."""
        place = self._place or Place("", 0)
        term = self._read.sheet.terms[row] if self._read else None
        if term is None:
            return ""
        if term.side == "L" and self._leads.get(row):
            first = self._leads[row][0]
            return _ref(first.db, first.sheet, first.nets[0])
        return _ref(place.db, place.sheet, term.lid)

    def _follow(self, target: Target, name: str) -> None:
        self._go(Place(target.db, target.sheet, target.nets, name))

    # ── how large it is shown ─────────────────────────────────────────────
    def _lay_out(self) -> None:
        """The sheet's whole width when it can be read so. Else at reading size, from the
        left edge where a block is marked or an input, since a block is read by the names of
        its inputs there; from the right where only an output is marked."""
        if not self.isVisible():
            self._laid_out = False              # the view has its size once shown
        rect, focus = self._scene.sceneRect(), self._scene.focus
        room = (self._view.viewport().width() if self.isVisible() else self.width() - 30) - 4
        scale = min(max(room / max(rect.width(), 1.0), _READABLE), 1.0)
        self._view.resetTransform()
        self._view.scale(scale, scale)
        seen = room / scale                     # how much of the sheet's width is in view
        if seen >= rect.width() or focus.isNull():
            x = rect.center().x()
        elif self._scene.maker.isNull() and self._scene.side == "R":
            x = rect.right() - seen / 2
        else:
            x = rect.left() + seen / 2
            if focus.right() > rect.left() + seen:      # out of reach from there: on the mark itself
                x = focus.center().x()
        self._view.centerOn(x, focus.center().y() if not focus.isNull() else rect.top())

    def showEvent(self, event):
        super().showEvent(event)
        if not self._laid_out and self._read is not None and not event.spontaneous():
            self._laid_out = True
            self._lay_out()

    def hideEvent(self, event):
        super().hideEvent(event)
        self._sim.stop()                        # time does not run unseen
        if self._block is not None:
            self._block.close()
        # Qt puts a dialog back in the middle each time it is shown, unless the program
        # moved it: one the user has moved aside is to come back there.
        self.setAttribute(Qt.WidgetAttribute.WA_Moved)

    def _fit(self) -> None:
        if self._read is not None:
            self._view.fitInView(self._scene.sceneRect(), Qt.AspectRatioMode.KeepAspectRatio)

    def _zoom(self, factor: float) -> None:
        now = self._view.transform().m11()
        factor = min(max(now * factor, _LEAST), _MOST) / now
        self._view.scale(factor, factor)
