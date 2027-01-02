"""ui/block_card.py -- one block of a logic sheet: what it does, what it is set to, its pins.

A click on a block in the sheet window (ui/logic_sheet.py) opens it here, beside the sheet.
Its description and settings are core/block_info.py's. With "Simulate" on, its pins show
their values, a setting can be given another value for the bench, and a station's output
can be started at a figure (core/sheet_sim.py); the design databases are never written.
"""
from __future__ import annotations

from typing import NamedTuple

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QAbstractItemView, QHeaderView, QLineEdit, QScrollArea, QTableWidget,
                               QTableWidgetItem, QVBoxLayout, QWidget)

from core import block_info, control_blocks, logic_blocks as lb
from ui import kit, themes
from ui.logic_sim_bar import shown

_HOW = {
    block_info.WORKED: "The simulation works this block out.",
    block_info.CONTROL: "The simulation works this block out in time: {rule}.",
    block_info.STATION: "Operator station. The simulation runs the vendor's own instruction body for it, "
                        "once something you do reaches it; it starts in automatic.",
    block_info.CONVERT: "The simulation turns the number into signals, or back.",
    block_info.OPENED: "A device block: the simulation replaces it by the logic inside it "
                       "(from the vendor's diagram).",
    block_info.UNKNOWN: "Not simulated: nobody has written down what is inside, so its outputs stay unknown.",
}
_GRAPH = 190                # px, the height of a curve or a wave


class Shows(NamedTuple):
    """The block the card is about."""
    db: str
    sheet: int
    number: int             # of the block in the design database
    code: str
    symbol: str
    par: dict               # {parameter number as text: value}
    title: str              # the sheet it is on
    tag: str                # KKS tag and description, where the block has them
    names: dict             # {net: name} the sheet itself knows


class _Graph(QWidget):
    """A function generator's curve, or a timer's input and output."""

    def __init__(self):
        super().__init__()
        self.setFixedHeight(_GRAPH)
        self._about = None
        self._x = None

    def say(self, about: block_info.About, x) -> None:
        self._about, self._x = about, x
        self.setVisible(bool(about.curve) or bool(about.wave))
        self.update()

    def paintEvent(self, _event):
        if self._about is None:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        c = themes.now()
        font = QFont(self.font())
        font.setPixelSize(11)
        p.setFont(font)
        if len(self._about.curve) > 1:
            self._curve(p, c)
        elif self._about.wave:
            self._wave(p, c)

    def _curve(self, p: QPainter, c) -> None:
        spots = self._about.curve
        xs, ys = [x for x, _y in spots], [y for _x, y in spots]
        reach = (max(xs) - min(xs) or 1.0) * 0.06           # the flat ends beyond the points
        left, right = min(xs) - reach, max(xs) + reach
        low, high = min(ys), max(ys)
        high = high if high > low else low + 1.0
        box = QRectF(56, 10, self.width() - 68, self.height() - 34)

        def at(x, y):
            return QPointF(box.left() + (x - left) / (right - left) * box.width(),
                           box.bottom() - (y - low) / (high - low) * box.height())

        p.setPen(QPen(QColor(c.line), 1))
        p.drawRect(box)
        p.setPen(QColor(c.ink3))
        for value, y in ((high, box.top() + 9), (low, box.bottom())):
            p.drawText(QRectF(0, y - 10, box.left() - 5, 14), Qt.AlignRight | Qt.AlignVCenter, f"{value:g}")
        for value in (min(xs), max(xs)):
            spot = at(value, low)
            p.drawText(QRectF(spot.x() - 40, box.bottom() + 3, 80, 14), Qt.AlignCenter, f"{value:g}")
        path = QPainterPath(at(left, ys[0]))
        for x, y in spots:
            path.lineTo(at(x, y))
        path.lineTo(at(right, ys[-1]))
        p.setPen(QPen(QColor(c.accent), 2))
        p.drawPath(path)
        p.setBrush(QColor(c.accent))
        for x, y in spots:
            p.drawEllipse(at(x, y), 2.8, 2.8)
        if self._x is not None and left <= self._x <= right:        # where the input stands now
            i = next((i for i, x in enumerate(xs) if x >= self._x), len(xs))
            if i == 0 or i == len(xs):
                value = ys[0] if i == 0 else ys[-1]
            else:
                x0, y0, x1, y1 = *spots[i - 1], *spots[i]
                value = y1 if x1 == x0 else y0 + (y1 - y0) * (self._x - x0) / (x1 - x0)
            spot = at(self._x, value)
            p.setPen(QPen(QColor(c.red), 1, Qt.PenStyle.DashLine))
            p.drawLine(QPointF(spot.x(), box.bottom()), spot)
            p.drawLine(QPointF(box.left(), spot.y()), spot)
            p.setBrush(QColor(c.red))
            p.drawEllipse(spot, 4, 4)
            p.setPen(QColor(c.red))
            p.drawText(QRectF(box.left() + 6, box.top() + 4, box.width() - 12, 14), Qt.AlignRight,
                       f"X = {shown(self._x)} → Y = {shown(value)}")

    def _wave(self, p: QPainter, c) -> None:
        delay = self._about.delay
        left, width, span = 56, self.width() - 68, 6.0
        high = (self.height() - 34) / 2
        for row, (label, points) in enumerate(self._about.wave):
            base = 10 + row * (high + 8) + high - 8
            p.setPen(QColor(c.ink2))
            p.drawText(QRectF(0, base - 14, left - 6, 14), Qt.AlignRight | Qt.AlignVCenter, label)
            path = QPainterPath(QPointF(left, base - points[0][1] * (high - 18)))
            was = points[0][1]
            for t, value in points[1:]:
                x = left + t / span * width
                path.lineTo(x, base - was * (high - 18))
                path.lineTo(x, base - value * (high - 18))
                was = value
            p.setPen(QPen(QColor(c.accent if row else c.ink3), 2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)
        # the set time T, measured off the first pulse of the input
        x0, x1, y = left + 0.5 / span * width, left + 1.5 / span * width, self.height() - 14
        p.setPen(QPen(QColor(c.red), 1))
        p.drawLine(QPointF(x0, y), QPointF(x1, y))
        for x in (x0, x1):
            p.drawLine(QPointF(x, y - 4), QPointF(x, y + 4))
        said = "T = not set" if delay is None else f"T = {delay:g} s" if delay < 120 else \
            f"T = {delay / 60:g} min"
        p.drawText(QRectF(x1 + 8, y - 8, 200, 16), Qt.AlignLeft | Qt.AlignVCenter, said)


def _table(*heads: str) -> QTableWidget:
    table = QTableWidget(0, len(heads))
    table.setHorizontalHeaderLabels(heads)
    table.verticalHeader().hide()
    table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
    table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    table.setWordWrap(False)
    table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
    table.horizontalHeader().setSectionResizeMode(1 if heads[0] == "No." else len(heads) - 2,
                                                  QHeaderView.ResizeMode.Stretch)
    return table


def _fit(table: QTableWidget) -> None:
    """As high as its rows, so that the card scrolls and not the table."""
    high = table.horizontalHeader().sizeHint().height() + 4
    table.resizeRowsToContents()
    high += sum(table.rowHeight(row) for row in range(table.rowCount()))
    table.setFixedHeight(high + table.horizontalScrollBar().sizeHint().height())


def _cell(text: str, edit: bool = False, tip: str = "") -> QTableWidgetItem:
    item = QTableWidgetItem(text)
    item.setFlags(Qt.ItemFlag.ItemIsEnabled | (Qt.ItemFlag.ItemIsEditable if edit else Qt.ItemFlag.NoItemFlags))
    if tip:
        item.setToolTip(tip)
    return item


class BlockCard(kit.Window):
    """The card. `sim` is the sheet window's SimBar; `simulating` tells whether it is on."""

    def __init__(self, sim, simulating, parent=None):
        super().__init__("DCS block", parent, large=False)
        self._sim, self._simulating = sim, simulating
        self._shows: Shows | None = None
        self._about: block_info.About | None = None
        self._pins: tuple = ()
        self._filling = False

        inner = QWidget(objectName="inner")
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(0, 0, 8, 0)
        lay.setSpacing(8)
        self._name = kit.label("", "large", wrap=True)
        self._where = kit.label("", "3", wrap=True)
        self._said = kit.label("", wrap=True)
        self._said.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._how = kit.label("", "2", wrap=True)
        self._graph = _Graph()
        self._settings_head = kit.label("Settings", "title")
        self._settings = _table("No.", "Setting", "DCS value", "Vendor default", "Vendor range")
        self._settings.itemChanged.connect(self._edited)
        self._note = kit.label("", "3", wrap=True)
        self._restore = kit.button("As designed", "refresh-cw", self._as_designed,
                                   "Give this block back the settings of the design")
        self._start = QLineEdit()
        self._start.setPlaceholderText("Start the output at…")
        self._start.setFixedWidth(170)
        self._start.returnPressed.connect(self._started)
        self._start_row = QWidget()
        self._taken = kit.label("", "3", wrap=True)
        self._start_row.setLayout(kit.line(self._start, (self._taken, 1)))
        self._pins_head = kit.label("Pins", "title")
        self._table = _table("Pin", "Name", "In / out", "Signal", "Value")
        self._table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self._table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        for part in (self._name, self._where, self._said, self._how, self._graph, self._settings_head,
                     self._settings, self._note):
            lay.addWidget(part)
        lay.addWidget(self._restore, 0, Qt.AlignmentFlag.AlignLeft)
        for part in (self._start_row, self._pins_head, self._table):
            lay.addWidget(part)
        lay.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(inner)
        self.col.addWidget(scroll)
        self.resize(640, 720)

    # ── what is shown ─────────────────────────────────────────────────────
    def show_block(self, shows: Shows) -> None:
        self._shows = shows
        self._pins = block_info.pins(shows.db, shows.number, shows.code, shows.symbol)
        self._start.clear()
        self.refresh()
        self.show()
        self.raise_()

    def _bench(self):
        return self._sim.bench if self._simulating() else None

    def _signal(self, pin):
        bench = self._sim.bench
        if bench is None or not pin.net:
            return None
        return bench.signal(self._shows.db, self._shows.sheet, pin.net)

    def _outs(self) -> tuple:
        return tuple(s for s in (self._signal(pin) for pin in self._pins if pin.out) if s is not None)

    def refresh(self) -> None:
        """Fill the card again: a value, a setting or Simulate has changed."""
        shows = self._shows
        if shows is None:
            return
        bench, outs = self._bench(), self._outs()
        changed = bench.settings_of(outs, shows.code) if bench else {}
        about = block_info.about(shows.code, {**shows.par, **changed}, shows.symbol)
        self._about = about
        self.setWindowTitle(f"DCS block — {about.name}")
        self._name.setText(about.name)
        self._where.setText("  ·  ".join(filter(None, (
            shows.tag, f"code {shows.code}", shows.symbol, shows.title))))
        self._said.setText(about.said or "The manuals have no description of this block.")
        self._said.setVisible(bool(about.said) or about.how != block_info.CONTROL)
        self._how.setText(_HOW[about.how].format(
            rule=control_blocks.rule(shows.code) if about.how == block_info.CONTROL else ""))
        x = next((bench.value(s) for s in (self._signal(p) for p in self._pins if not p.out)
                  if s is not None and not bench.is_on_off(s)), None) if bench and about.curve else None
        self._graph.say(about, x)
        self._fill_settings(bench, outs, changed)
        self._fill_pins(bench)
        self._say_state(bench, outs, about.how)

    def _say_state(self, bench, outs: tuple, how: str) -> None:
        """What a station or a control function lacks, and where its output may be started."""
        code = self._shows.code
        station, control = how == block_info.STATION, how == block_info.CONTROL
        self._start_row.setVisible(bench is not None and (station or control))
        if self._start_row.isHidden():
            return
        self._start.setVisible(station or control_blocks.can_start(code))
        missing = bench.missing(outs, code)
        if missing is None:
            said = "Not worked out yet: nothing you did has reached it."
        elif missing:
            said = (f"Nothing states these inputs, so they count as 0 or as no limit: {', '.join(missing)}." if station
                    else f"Not known until these are: {', '.join(missing)}.")
        elif bench.from_nought(outs, code):
            said = "Nothing states where its output stood, so it set out from 0."
        else:
            said = "All its inputs are known."
        self._taken.setText(said)

    def _fill_settings(self, bench, outs: tuple, changed: dict) -> None:
        about = self._about
        can = bench is not None and bench.can_set(outs, self._shows.code)
        self._filling = True
        table = self._settings
        table.setRowCount(len(about.settings))
        bold = QFont(table.font())
        bold.setBold(True)
        for row, s in enumerate(about.settings):
            span = f"{s.low} … {s.high}" if s.low or s.high else ""
            text, tip = self._valued(bench, s)
            value = _cell(text, can and s.figure,
                          "\n".join(filter(None, (tip, "Double-click to try another value" if can and s.figure else ""))))
            if s.number in changed:
                value.setFont(bold)
                value.setForeground(QColor(themes.now().accent))
                value.setToolTip(f"The design has {self._shows.par.get(s.number, '') or 'nothing'}")
            for column, item in enumerate((_cell(s.number), _cell(s.name or "—"), value,
                                           _cell(s.default), _cell(span))):
                table.setItem(row, column, item)
        _fit(table)
        self._filling = False
        table.setVisible(bool(about.settings))
        self._settings_head.setVisible(bool(about.settings))
        self._restore.setVisible(bool(changed))
        editable = any(s.figure for s in about.settings)
        self._note.setVisible(editable)
        if editable:
            self._note.setText(
                "Turn Simulate on to try other values." if bench is None else
                "Double-click a value to try another in the simulation; the design is not changed. A timer "
                "already counting keeps the time it started with." if can else
                "The settings of this block cannot be changed in the simulation.")

    def _valued(self, bench, setting) -> tuple:
        """(what the table shows, its tooltip) of a setting: of one taken from a signal, that
        signal's figure as well."""
        if not setting.register:
            return setting.value, ""
        if bench is None:
            return setting.value, "Taken from this signal. Turn Simulate on to see its figure."
        name, figure = bench.register(self._shows.db, setting.value)
        return f"{setting.value} = {shown(figure)}", f"Taken from the signal {name or setting.value}"

    def _fill_pins(self, bench) -> None:
        table = self._table
        table.setRowCount(len(self._pins))
        for row, pin in enumerate(self._pins):
            signal = self._signal(pin)
            name = self._shows.names.get(pin.net, "")
            if bench is not None and signal is not None:
                name = bench.plant.net.name(signal) or name
            value = "" if bench is None or signal is None else shown(bench.value(signal))
            signal_text = " ".join(filter(None, (name, f"[{pin.net}]" if pin.net else "not connected")))
            for column, text in enumerate((str(pin.number), pin.name, ("Out" if pin.out else "In")
                                           + (", NOT" if pin.inverted else ""), signal_text, value)):
                table.setItem(row, column, _cell(text, tip=signal_text if column == 3 else ""))
        table.setColumnHidden(4, bench is None)
        _fit(table)

    # ── what the user does ────────────────────────────────────────────────
    def _edited(self, item: QTableWidgetItem) -> None:
        if self._filling or item.column() != 2:
            return
        row, text = item.row(), item.text().rpartition("=")[2].strip().replace(",", ".")
        QTimer.singleShot(0, lambda: self._set(row, text))      # the table is not to be filled under its editor

    def _set(self, row: int, text: str) -> None:
        bench = self._bench()
        if bench is None or row >= len(self._about.settings):
            self.refresh()
            return
        setting = self._about.settings[row]
        if lb.number(text) is None:
            kit.say(self, f"“{text}” is not a number.")
            self.refresh()
            return
        if bench.set_setting(self._outs(), self._shows.code, setting.number, text):
            low, high = lb.number(setting.low), lb.number(setting.high)
            if low is not None and lb.number(text) < low or high is not None and lb.number(text) > high:
                kit.say(self, f"{text} is outside the vendor's range {setting.low} … {setting.high}.")
            self._sim.after()
        self.refresh()

    def _as_designed(self) -> None:
        bench = self._bench()
        if bench is not None:
            bench.restore(self._outs(), self._shows.code)
            self._sim.after()
            self.refresh()

    def _started(self) -> None:
        bench, value = self._bench(), lb.number(self._start.text().strip().replace(",", "."))
        if bench is None or value is None:
            kit.say(self, "Type a number.")
            return
        bench.start_at(self._outs(), self._shows.code, value)
        self._sim.after()
        self.refresh()
        figures = [bench.value(s) for s in self._outs() if not bench.is_on_off(s)]
        if figures and all(figure is None or abs(figure - value) > 1e-6 for figure in figures):
            kit.say(self, "It did not take that figure: its logic holds the output. Look at its "
                          "inputs (an override such as OR-R-MV, or a limit).", 7000)
