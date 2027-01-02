"""ui/claude_assistant/trend_chart.py -- a trend export drawn with its alarm and
trip levels.

One lane a signal over one time axis: signals here have as many units as there
are signals, and a second scale on one plot is read against the wrong curve.
Every sample of the files is drawn -- a pixel column that holds many is drawn
from its lowest to its highest, so a spike of one sample still shows. The
levels come from core/trend_levels.py, looked up off the UI thread; the numbers
on the lanes are the rows of the table below, what happened first being 1.

A lane's scale is made for the part of the data in view, and takes in the levels
the data comes near. One far off is named at the lane's edge ("▲ Trip HH 110")
rather than let it flatten the curve, and a signal that barely moves beside the
distance to its nearest level is drawn as barely moving, not as noise blown up
to the height of the lane.

It is drawn in the colours in use, and copied as a picture in those of a light page: that
goes into a document.

`Canvas`, `Axis` and `Pane` also draw a case run on the DCS logic (run_chart.py): `elapsed`,
the time is counted from its start and a lane links to the sheet of its signal. Of two cases
compared a lane holds the signal as it went in both (`Lane.other`), the second a broken line.
"""
from __future__ import annotations

import math
from typing import NamedTuple

import numpy as np
from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, Qt, QThread, QTimer, Signal
from PySide6.QtGui import (QColor, QFont, QFontMetricsF, QGuiApplication, QIcon, QImage,
                           QPainter, QPen, QPixmap, QPolygonF, QRegion)
from PySide6.QtWidgets import (QAbstractItemView, QHeaderView, QInputDialog, QMenu, QMessageBox,
                               QScrollArea, QSplitter, QTableWidget, QTableWidgetItem, QToolTip,
                               QVBoxLayout, QWidget)

from core import trend_levels
from ui import kit, themes
from ui.claude_assistant import trend_signals

LINK_SCHEME = "trend:"


class _Look(NamedTuple):
    """The colours it is drawn in."""
    page: QColor
    ink: QColor
    dim: QColor
    grid: QColor
    edge: QColor
    curve: QColor


def _look(c: themes.Palette) -> _Look:
    return _Look(*map(QColor, (c.card, c.ink, c.ink3, c.line2, c.line, c.accent)))


# What a level is, in the same colours on every page, and the ink on each.
_COLOUR = {"Trip": QColor("#dc3c3d"), "Alarm": QColor("#fbb315"), "Interlock": QColor("#8a8a8a")}
_ON_COLOUR = {"Trip": QColor("#ffffff"), "Alarm": QColor("#191919"), "Interlock": QColor("#ffffff")}

_LEFT, _TICKS, _RIGHT = 208, 50, 158        # the name, the scale and the levels beside the plot
_BARE = 20                                  # beside the plot where there are no levels
_LANE, _ONOFF, _FLAGS = 88, 34, 17          # heights: a lane, an on/off lane, its row of numbers
_AXIS = 28
_TABLE_HEAD, _TABLE_ROW = 32, 28
_SHARE = .25                                # of a lane, the least the data keeps beside its levels
_CALM = .15                                 # of the way to the nearest level, the least it spans
_MIN_SPAN = 10.0                            # seconds: the furthest zoom
BROKEN = (4.0, 2.6)                         # the line of the second of two cases, in its own widths


def num(v: float, span: float = 0.0) -> str:
    """A value as a reader wants it: 5 figures, no exponent, no -2.4e-07; with
    the span of its signal, no finer than a thousandth of that."""
    if math.isnan(v):
        return "–"
    if span > 0:
        v = round(v, 3 - math.floor(math.log10(span)))
    if not v or abs(v) < 1e-5 and not 0 < span < 1e-4:
        return "0"
    if 1e5 <= abs(v) < 1e7:
        return f"{v:.0f}"
    return f"{v:.3g}" if abs(v) >= 1e7 else f"{v:.5g}"


def _nice(raw: float) -> float:
    """1, 2 or 5 of a power of ten, at least raw."""
    p = 10.0 ** math.floor(math.log10(raw))
    return next(m * p for m in (1, 2, 5, 10) if m * p >= raw * .999)


def _ticks(low: float, high: float) -> list:
    """Two to four round values between them."""
    for parts in (3, 5, 8):
        step = _nice((high - low) / parts)
        first = math.ceil(low / step)
        out = [k * step for k in range(first, math.floor(high / step) + 1)]
        if len(out) > 1:
            break
    return out


_STEPS = (1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 10800, 21600, 43200, 86400)


def _time_ticks(a: float, b: float, room: int) -> list:
    """Round times from a to b, no more than room of them."""
    least = (b - a) / max(1, room)
    step = next((s for s in _STEPS if s >= least), 86400 * math.ceil(least / 86400))
    first = math.ceil(a / step) * step
    return [first + i * step for i in range(int((b - first) // step) + 1)] if first <= b else []


def since(seconds: float) -> str:
    """A time counted from a start: "7.5 s", "12:30" from ten minutes on."""
    return f"{round(seconds, 1):g} s" if seconds < 600 else f"{int(seconds) // 60}:{int(seconds) % 60:02d}"


# ── the levels, off the UI thread ────────────────────────────────────────────

_RUNNING: set = set()       # held here so that closing a window ends no running thread


def start(job: QThread) -> QThread:
    """Run job, kept alive until it ends whatever becomes of its window."""
    _RUNNING.add(job)
    job.finished.connect(lambda: _RUNNING.discard(job))
    job.start()
    return job


class _LevelsJob(QThread):
    done = Signal(int, list, list, str)     # sequence number, [Levels], events, what failed

    def __init__(self, seq: int, db_path: str, folder: str, found: list):
        super().__init__()
        self._args = seq, db_path, folder, found

    def run(self):
        seq, db_path, folder, found = self._args
        failed = ""
        try:
            levels = trend_levels.find(db_path, folder, found)
        except Exception as exc:                        # noqa: BLE001 -- a DB in use, a bad PDF
            levels, failed = [trend_levels.NONE] * len(found), str(exc) or type(exc).__name__
        self.done.emit(seq, levels, trend_signals.events(found, levels, True), failed)


# ── the lanes ────────────────────────────────────────────────────────────────

class Lane:
    """One signal: its samples as arrays, its levels, where it stands."""

    def __init__(self, s: trend_signals.Signal, note: str = "", other: Lane | None = None):
        self.signal, self.note, self.other = s, note, other     # other: the same signal in another case
        self.t = np.asarray(s.times, dtype=float)
        self.v = np.asarray(s.values, dtype=float)
        seen = self.v[~np.isnan(self.v)]
        self.whole = (float(seen.min()), float(seen.max()))
        if other:
            self.whole = min(self.whole[0], other.whole[0]), max(self.whole[1], other.whole[1])
        self.levels = trend_levels.NONE
        self.flags: list = []           # [(time, number, kind)]
        self.top = 0
        self.runs: dict = {}            # {level: [(from, to)] it was past it}

    @property
    def height(self) -> int:
        return (_ONOFF if self.signal.digital else _LANE) + (_FLAGS if self.flags else 0)

    def window(self, a: float, b: float) -> tuple:
        """The samples from a to b with one more on each side."""
        i = max(0, int(np.searchsorted(self.t, a, "left")) - 1)
        j = min(len(self.t), int(np.searchsorted(self.t, b, "right")) + 1)
        return self.t[i:j], self.v[i:j]

    def at(self, t: float) -> float:
        """The value at a time: the last one written, nan outside the data."""
        if not self.t[0] <= t <= self.t[-1]:
            return float("nan")
        return float(self.v[int(np.searchsorted(self.t, t, "right")) - 1])

    def now(self, t: float | None) -> float:
        """The value at a time, or the last one there is."""
        return float(self.v[~np.isnan(self.v)][-1]) if t is None else self.at(t)

    def past(self, level) -> list:
        """[(from, to)] the signal was past a level."""
        if level not in self.runs:
            with np.errstate(invalid="ignore"):
                on = self.v >= level.value if level.side == "H" else self.v <= level.value
            edge = np.flatnonzero(np.diff(np.concatenate(([False], on, [False])).astype(np.int8)))
            last = len(self.t) - 1
            self.runs[level] = [(float(self.t[i]), float(self.t[min(j, last)]))
                                for i, j in zip(edge[::2], edge[1::2])]
        return self.runs[level]

    def scale(self, a: float, b: float, shown: list) -> tuple:
        """(lowest, highest, levels inside, levels above, levels below) of the
        lane for the data from a to b."""
        v = np.concatenate([lane.window(a, b)[1] for lane in (self, self.other) if lane])
        v = v[~np.isnan(v)]
        lo, hi = (float(v.min()), float(v.max())) if len(v) else self.whole
        away = lambda x: max(lo - x.value, x.value - hi, 0.0)       # noqa: E731
        shown = sorted(shown, key=away)
        least = max((self.whole[1] - self.whole[0]) * .02, max(abs(lo), abs(hi)) * .001,
                    _CALM * away(shown[0]) if shown else 0.0) or 1.0
        if hi - lo < least:
            mid = (lo + hi) / 2
            lo, hi = mid - least / 2, mid + least / 2
        span, bottom, top = hi - lo, lo, hi
        inside, above, below = [], [], []
        for x in shown:
            new = min(bottom, x.value), max(top, x.value)
            if span / (new[1] - new[0]) >= _SHARE:
                bottom, top = new
                inside.append(x)
            else:
                (above if x.value > hi else below).append(x)
        pad = (top - bottom) * .06
        return bottom - pad, top + pad, inside, above, below


def _columns(x, v) -> list:
    """A stretch of samples with no gap as [QPolygonF]; where a pixel column
    holds several, its first, lowest, highest and last. In short pieces: a noisy
    signal in one piece takes 43 ms to draw, in pieces of 32 points 3."""
    if len(x) > 4 * (x[-1] - x[0] + 1):
        at = np.flatnonzero(np.diff(np.floor(x), prepend=-1e9))
        ends = np.append(at[1:], len(x)) - 1
        y = np.stack([v[at], np.minimum.reduceat(v, at), np.maximum.reduceat(v, at), v[ends]], 1)
        x, v = np.repeat(np.floor(x[at]) + .5, 4), y.ravel()
    points = [QPointF(a, b) for a, b in zip(x.tolist(), v.tolist())]
    return [QPolygonF(points[i:i + 33]) for i in range(0, max(1, len(points) - 1), 32)]


def _broken(colour: QColor) -> QPen:
    """What the second of two cases is drawn with."""
    pen = QPen(colour, 1.6)
    pen.setDashPattern(BROKEN)
    pen.setCapStyle(Qt.PenCapStyle.FlatCap)
    return pen


class Canvas(QWidget):
    """The lanes. It is as high as they are; the scroll area around it moves."""
    viewChanged = Signal()
    linkAsked = Signal(int)                 # the lane whose link was clicked

    def __init__(self, parent=None, elapsed: bool = False):
        super().__init__(parent)
        self.elapsed = elapsed              # the time counts from a start, and has no clock
        self._right = _BARE if elapsed else _RIGHT
        self.setMouseTracking(True)
        self.lanes: list[Lane] = []
        self.span = self.view = (0.0, 1.0)
        self.interlocks = False
        self.pinned = self.hover = None     # times: the row clicked, the pointer
        self._drag = None                   # (x, view) a drag started at
        self._lines: dict = {}              # {lane number: what was worked out for this view}
        self._pictures: dict = {}           # {lane number: it drawn, but for the cursor and name}
        self._links: dict = {}              # {lane number: where its link stands}
        self.direct = False                 # draw the lanes anew: a picture at another scale
        self.look = _look(themes.now())

    # what is shown -----------------------------------------------------------

    def set_lanes(self, lanes: list) -> None:
        self.lanes = lanes
        if lanes:
            a, b = min(x.t[0] for x in lanes), max(x.t[-1] for x in lanes)
            span = (float(a), float(max(b, a + _MIN_SPAN)))
            if span != self.span:           # the same time with another signal in it: what is in view stays
                self.span = self.view = span
        self.pinned = self.hover = None
        self.arrange()

    def arrange(self) -> None:
        """Stack the lanes again: their levels or their numbers changed."""
        y = 0
        for lane in self.lanes:
            lane.top = y
            y += lane.height
        self.setFixedHeight(max(1, y))
        self._forget()
        self._links.clear()
        self.update()

    def _forget(self) -> None:
        self._lines.clear()
        self._pictures.clear()

    def set_view(self, a: float, b: float) -> None:
        width = min(max(b - a, _MIN_SPAN), self.span[1] - self.span[0])
        a = min(max((a + b - width) / 2, self.span[0]), self.span[1] - width)
        self.view = (a, a + width)
        self._forget()
        self.viewChanged.emit()
        self.update()

    def zoom(self, by: float, about: float | None = None) -> None:
        a, b = self.view
        about = (a + b) / 2 if about is None else about
        width = min(max((b - a) * by, _MIN_SPAN), self.span[1] - self.span[0])
        share = (about - a) / (b - a)
        a = about - share * width
        self.set_view(a, a + width)

    def show_at(self, t: float) -> None:
        """Bring a time into view and leave the cursor on it."""
        a, b = self.view
        if not a <= t <= b:
            self.set_view(t - (b - a) / 2, t + (b - a) / 2)
        self.pinned = t
        self.viewChanged.emit()
        self.update()

    @property
    def cursor_time(self):
        return self.pinned if self.hover is None else self.hover

    # places ------------------------------------------------------------------

    def plot(self) -> tuple:
        return _LEFT + _TICKS, max(_LEFT + _TICKS + 40, self.width() - self._right)

    def x_of(self, t: float) -> float:
        (x0, x1), (a, b) = self.plot(), self.view
        return x0 + (t - a) / (b - a) * (x1 - x0)

    def t_of(self, x: float) -> float:
        (x0, x1), (a, b) = self.plot(), self.view
        return a + (x - x0) / (x1 - x0) * (b - a)

    def _lane_at(self, y: float) -> int:
        return next((i for i, z in enumerate(self.lanes) if z.top <= y < z.top + z.height), -1)

    def shown_levels(self, lane: Lane) -> list:
        return [x for x in lane.levels.drawn if self.interlocks or x.kind != "Interlock"]

    # painting ----------------------------------------------------------------

    def _font(self, px: int, bold: bool = False) -> QFont:
        f = QFont(self.font())
        f.setPixelSize(px)
        f.setWeight(QFont.Weight.DemiBold if bold else QFont.Weight.Normal)
        return f

    def resizeEvent(self, event):
        self._forget()
        super().resizeEvent(event)

    def changeEvent(self, event):
        if event.type() == QEvent.Type.StyleChange:         # other colours are in use
            self.look = _look(themes.now())
            self._forget()
            self.update()
        super().changeEvent(event)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        area = event.rect()
        for i, lane in enumerate(self.lanes):
            if lane.top + lane.height >= area.top() and lane.top <= area.bottom():
                if self.direct:
                    self._paint_lane(p, i, lane)
                else:
                    p.drawPixmap(_LEFT, lane.top, self._picture(i, lane))
                self._paint_name(p, i, lane)
        t = self.cursor_time
        if t is not None and self.view[0] <= t <= self.view[1]:
            x = round(self.x_of(t)) + .5
            for lane in self.lanes:
                if lane.top + lane.height >= area.top() and lane.top <= area.bottom():
                    p.setPen(QPen(self.look.dim, 1))     # under the numbers, not through them
                    p.drawLine(QPointF(x, lane.top + (_FLAGS if lane.flags else 0)),
                               QPointF(x, lane.top + lane.height))
                    for one, colour in ((lane.other, self.look.ink), (lane, self.look.curve)):
                        if one:
                            self._paint_dot(p, lane, x, one.at(t), colour)
        p.end()

    def _picture(self, i: int, lane: Lane) -> QPixmap:
        """A lane drawn once: the cursor moves over it at every mouse move."""
        pm = self._pictures.get(i)
        if pm is None:
            if len(self._pictures) > 40:    # a few MB each on a wide screen
                self._pictures.clear()
            ratio = self.devicePixelRatioF()
            pm = QPixmap(math.ceil((self.width() - _LEFT) * ratio), math.ceil(lane.height * ratio))
            pm.setDevicePixelRatio(ratio)
            pm.fill(Qt.GlobalColor.transparent)
            p = QPainter(pm)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.translate(-_LEFT, -lane.top)
            self._paint_lane(p, i, lane)
            p.end()
            self._pictures[i] = pm
        return pm

    def _measure(self, i: int, lane: Lane) -> dict:
        """What a lane needs drawn for the time in view, kept until that changes."""
        got = self._lines.get(i)
        if got is not None:
            return got
        x0, x1 = self.plot()
        a, b = self.view
        top = lane.top + (_FLAGS if lane.flags else 0) + 8
        bottom = lane.top + lane.height - 8
        got = {"top": top, "bottom": bottom, "inside": [], "above": [], "below": []}
        if lane.signal.digital:
            got["low"], got["high"] = 0.0, 1.0
            on = lane.past(trend_levels.Level("", "H", "", 1.0, "", "", ""))
            got["on"] = self._bands(on)
        else:
            got["low"], got["high"], got["inside"], got["above"], got["below"] = lane.scale(
                a, b, self.shown_levels(lane))
            got["past"] = [(kind, self._bands([r for lv in self.shown_levels(lane)
                                               if lv.kind == kind and lv.side for r in lane.past(lv)]))
                           for kind in ("Alarm", "Trip")]
        got["lines"] = self._curve(lane, got)
        got["others"] = self._curve(lane.other, got, whole=True) if lane.other else []
        self._lines[i] = got
        return got

    def _curve(self, lane: Lane, m: dict, whole: bool = False) -> list:
        """The samples in view as lines on the scale `m`, with a gap where there is no value;
        `whole`: each in one piece, along which the dashes of a broken line run on."""
        x0, x1 = self.plot()
        a, b = self.view
        t, v = lane.window(a, b)
        x = x0 + (t - a) / (b - a) * (x1 - x0)
        y = m["bottom"] - (v - m["low"]) / (m["high"] - m["low"]) * (m["bottom"] - m["top"])
        if lane.signal.digital:             # it changes at a sample, not on the way to it
            x, y = np.repeat(x, 2)[1:], np.repeat(y, 2)[:-1]
        lines, start_at = [], 0
        for end in [*np.flatnonzero(np.isnan(y)).tolist(), len(y)]:
            if end > start_at:
                points = x[start_at:end], y[start_at:end]
                lines += [QPolygonF([*map(QPointF, *points)])] if whole else _columns(*points)
            start_at = end + 1
        return lines

    def _bands(self, runs: list) -> list:
        """Stretches of time as [(left, right)] in pixels, at least 2 wide so
        that a short one shows, those that touch joined."""
        x0, x1 = self.plot()
        out = []
        for a, b in sorted(runs):
            if b < self.view[0] or a > self.view[1]:
                continue
            left, right = max(self.x_of(a), x0), min(self.x_of(b), x1)
            right = max(right, left + 2)
            if out and left <= out[-1][1]:
                out[-1] = (out[-1][0], max(right, out[-1][1]))
            else:
                out.append((left, right))
        return out

    def _paint_lane(self, p: QPainter, i: int, lane: Lane) -> None:
        m = self._measure(i, lane)
        x0, x1 = self.plot()
        top, bottom = m["top"], m["bottom"]
        y_of = lambda v: bottom - (v - m["low"]) / (m["high"] - m["low"]) * (bottom - top)  # noqa: E731
        end = lane.top + lane.height

        def wash(colour, bands):
            c = QColor(colour)
            c.setAlphaF(.14)
            for left, right in bands:
                p.fillRect(QRectF(left, lane.top + 1, right - left, lane.height - 2), c)

        # the scale
        p.setPen(QPen(self.look.grid, 1))
        for t in _time_ticks(*self.view, int((x1 - x0) // 90)):
            x = round(self.x_of(t)) + .5
            p.drawLine(QPointF(x, lane.top), QPointF(x, end))
        p.setFont(self._font(10))
        if lane.signal.digital:
            if not lane.other:
                wash(self.look.curve, m["on"])
        else:
            for v in _ticks(m["low"], m["high"]):
                y = round(y_of(v)) + .5
                p.setPen(QPen(self.look.grid, 1))
                p.drawLine(QPointF(x0, y), QPointF(x1, y))
                p.setPen(self.look.dim)
                p.drawText(QRectF(_LEFT, y - 8, _TICKS - 6, 16),
                           Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                           num(v, m["high"] - m["low"]))
            for kind, bands in m["past"]:
                wash(_COLOUR[kind], bands)
        p.setPen(QPen(self.look.edge, 1))
        p.drawLine(QPointF(_LEFT, end - .5), QPointF(self.width(), end - .5))
        p.drawLine(QPointF(x0 + .5, lane.top), QPointF(x0 + .5, end))

        # the levels under the curve
        for lv in reversed(m["inside"]):
            pen = QPen(_COLOUR[lv.kind], 1.5)
            pen.setDashPattern([4, 2.7])
            pen.setCapStyle(Qt.PenCapStyle.FlatCap)
            p.setPen(pen)
            p.drawLine(QPointF(x0, y_of(lv.value)), QPointF(x1, y_of(lv.value)))

        p.save()
        p.setClipRect(QRectF(x0, lane.top, x1 - x0, lane.height))
        pen = QPen(self.look.curve, 1.6)
        pen.setJoinStyle(Qt.PenJoinStyle.BevelJoin)
        p.setPen(pen)
        for line in m["lines"]:
            if line.size() == 1:            # a lone sample between two gaps
                p.setBrush(self.look.curve)
                p.drawEllipse(line.first(), 1.5, 1.5)
                p.setBrush(Qt.BrushStyle.NoBrush)
            else:
                p.drawPolyline(line)
        p.setPen(_broken(self.look.ink))
        for line in m["others"]:
            p.drawPolyline(line)
        p.restore()
        self._paint_flags(p, lane, x0, x1)
        self._paint_level_names(p, m, x1, y_of)

    def _paint_flags(self, p: QPainter, lane: Lane, x0: int, x1: int) -> None:
        """The numbers of the table's rows, each where it happened."""
        p.setFont(self._font(10, True))
        free = -1e9                         # right edge of the last one drawn
        for t, number, kind in lane.flags:
            x = self.x_of(t)
            if not x0 - 1 <= x <= x1 + 1:
                continue
            colour = _COLOUR.get(kind, self.look.dim)
            p.setPen(QPen(colour, 1))
            p.drawLine(QPointF(round(x) + .5, lane.top + _FLAGS), QPointF(round(x) + .5, lane.top + lane.height - 2))
            width = 15 if number < 10 else 21
            left = min(max(x - width / 2, free + 2), self.width() - width)
            free = left + width
            box = QRectF(left, lane.top + 3, width, 14)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(colour)
            p.drawRoundedRect(box, 7, 7)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(_ON_COLOUR.get(kind, self.look.page))
            p.drawText(box, Qt.AlignmentFlag.AlignCenter, str(number))

    def _paint_level_names(self, p: QPainter, m: dict, x1: int, y_of) -> None:
        """Each level by name and figure at the end of its line, apart from one
        another; the ones off the lane at its edge."""
        top, bottom = m["top"], m["bottom"]
        # The same name from a list and from the DCS says which is which.
        said = {(x.name, x.source.startswith("DCS")) for x in m["inside"] + m["above"] + m["below"]}

        def text(lv) -> str:
            dcs = lv.source.startswith("DCS")
            which = (" · DCS" if dcs else " · list") if (lv.name, not dcs) in said else ""
            return f"{lv.name} {num(lv.value)}{which}"
        down = lambda found: sorted(found, key=lambda x: -x.value)      # noqa: E731
        rows = ([(top, lv.kind, f"▲ {text(lv)}", False) for lv in down(m["above"])]
                + [(y_of(lv.value), lv.kind, text(lv), True) for lv in down(m["inside"])]
                + [(bottom, lv.kind, f"▼ {text(lv)}", False) for lv in down(m["below"])])
        if not rows:
            return
        gap = 13.0
        room = int((bottom - top) // gap) + 1
        if len(rows) > room:                # the furthest from the data go
            keep = {id(lv) for lv in (m["inside"] + sorted(
                m["above"] + m["below"], key=lambda x: abs(x.value - (m["low"] + m["high"]) / 2)))[:room - 1]}
            order = down(m["above"]) + down(m["inside"]) + down(m["below"])
            rows = [r for r, lv in zip(rows, order) if id(lv) in keep]
            rows.append((bottom, "", f"+{len(order) - len(rows)} more", False))
        ys = [r[0] for r in rows]
        for k in range(1, len(ys)):
            ys[k] = max(ys[k], ys[k - 1] + gap)
        ys[-1] = min(ys[-1], bottom)
        for k in range(len(ys) - 2, -1, -1):
            ys[k] = min(ys[k], ys[k + 1] - gap)
        font = self._font(11)
        p.setFont(font)
        fm = QFontMetricsF(font)
        for (y, kind, words, line), at in zip(rows, ys):
            if line:
                p.setPen(QPen(_COLOUR[kind], 1))
                p.drawLine(QPointF(x1, y), QPointF(x1 + 10, at))
            if kind:
                p.fillRect(QRectF(x1 + 11, at - 4.5, 3, 9), _COLOUR[kind])
            p.setPen(self.look.ink)
            words = fm.elidedText(words, Qt.TextElideMode.ElideRight, _RIGHT - 22)
            p.drawText(QRectF(x1 + 18, at - 8, _RIGHT - 18, 16),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, words)

    def _paint_name(self, p: QPainter, i: int, lane: Lane) -> None:
        s = lane.signal
        t = self.cursor_time
        left, width = 10, _LEFT - 14
        bold, small = self._font(12, True), self._font(11)
        elide = lambda f, text, w: QFontMetricsF(f).elidedText(         # noqa: E731
            text, Qt.TextElideMode.ElideRight, w)
        flat = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        far = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        p.setPen(QPen(self.look.edge, 1))
        p.drawLine(QPointF(0, lane.top + lane.height - .5), QPointF(_LEFT, lane.top + lane.height - .5))
        y = lane.top + 4
        if s.digital:
            p.setFont(self._font(12, True))
            p.setPen(self.look.ink)
            shown = " | ".join(num(one.now(t)) for one in (lane, lane.other) if one)
            room = width - 20 - 20 * bool(lane.other)
            p.drawText(QRectF(left, y, width, 14), far, shown)
            p.drawText(QRectF(left, y, room, 14), flat, elide(bold, s.title, room))
            self._paint_second(p, i, lane, QRectF(left, y + 13, width, 14), small)
            return
        p.setFont(bold)
        p.setPen(self.look.ink)
        p.drawText(QRectF(left, y + 2, width, 16), flat, elide(bold, s.title, width))
        y += 18
        if s.label:
            self._paint_second(p, i, lane, QRectF(left, y, width, 15), small)
            y += 15
        if lane.other:
            for one, pen in ((lane, QPen(self.look.curve, 2)), (lane.other, _broken(self.look.ink))):
                p.setPen(pen)
                p.drawLine(QPointF(left, y + 9), QPointF(left + 18, y + 9))
                p.setFont(self._font(12, True))
                p.setPen(self.look.ink)
                p.drawText(QRectF(left + 25, y + 1, width - 25, 16), flat, self._from_to(one, t, lane.whole))
                y += 17
            return
        p.setFont(self._font(15, True))
        p.setPen(self.look.ink)
        shown = self._from_to(lane, t, lane.whole)
        box = p.boundingRect(QRectF(left, y + 2, width, 20), flat, shown)
        p.drawText(box, flat, shown)
        p.setFont(small)
        if t is None and not self.elapsed:
            p.setPen(self.look.dim)
            p.drawText(QRectF(box.right() + 6, y + 3, 40, 20), flat, "last")
        if not s.tag and not self.elapsed:
            link = QRectF(left, y + 22, 90, 16)
            p.setPen(self.look.curve)
            p.drawText(link, flat, "Set KKS tag…")
            self._links[i] = link

    def _from_to(self, lane: Lane, t: float | None, whole: tuple) -> str:
        """The value at the cursor; without one where a run took it from and to."""
        span, value = whole[1] - whole[0], lane.now(t)
        shown, began = f"{num(value, span)} {lane.signal.unit}".strip(), num(float(lane.v[0]), span)
        return f"{began} → {shown}" if self.elapsed and t is None and began != num(value, span) else shown

    def _paint_second(self, p: QPainter, i: int, lane: Lane, box: QRectF, font: QFont) -> None:
        """Under the name what else it is called; of a run the sheet that makes it, a link."""
        if not lane.signal.label:
            return
        text = QFontMetricsF(font).elidedText(lane.signal.name, Qt.TextElideMode.ElideRight, box.width())
        p.setFont(font)
        p.setPen(self.look.curve if self.elapsed else self.look.dim)
        p.drawText(box, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text)
        if self.elapsed:
            self._links[i] = QRectF(box.left(), box.top(), QFontMetricsF(font).horizontalAdvance(text), box.height())

    def _paint_dot(self, p: QPainter, lane: Lane, x: float, value: float, colour: QColor) -> None:
        if lane.signal.digital or math.isnan(value):
            return
        m = self._measure(self.lanes.index(lane), lane)
        y = m["bottom"] - (value - m["low"]) / (m["high"] - m["low"]) * (m["bottom"] - m["top"])
        p.setPen(QPen(self.look.page, 2))
        p.setBrush(colour)
        p.drawEllipse(QPointF(x, y), 4.5, 4.5)
        p.setBrush(Qt.BrushStyle.NoBrush)

    # the mouse ---------------------------------------------------------------

    def wheelEvent(self, event):
        if not event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            event.ignore()                  # the scroll area moves the lanes
            return
        x0, x1 = self.plot()
        x = min(max(event.position().x(), x0), x1)
        self.zoom(.8 if event.angleDelta().y() > 0 else 1.25, self.t_of(x))
        event.accept()

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        i = self._lane_at(event.position().y())
        if i in self._links and self._links[i].contains(event.position()):
            self.linkAsked.emit(i)
        elif self.plot()[0] <= event.position().x() <= self.plot()[1]:
            self._drag = event.position().x(), self.view
            self.pinned = self.t_of(event.position().x())

    def mouseMoveEvent(self, event):
        x, y = event.position().x(), event.position().y()
        x0, x1 = self.plot()
        if self._drag and event.buttons() & Qt.MouseButton.LeftButton:
            (from_x, (a, b)) = self._drag
            if self.view != self.span and abs(x - from_x) > 3:
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
                by = (from_x - x) / (x1 - x0) * (b - a)
                self.set_view(a + by, b + by)
        inside = x0 <= x <= x1
        hover = self.t_of(x) if inside else None
        if hover != self.hover:
            self.hover = hover
            self.viewChanged.emit()
            self.update()
        i = self._lane_at(y)
        if not (self._drag and event.buttons()):
            over = i in self._links and self._links[i].contains(event.position())
            self.setCursor(Qt.CursorShape.PointingHandCursor if over else Qt.CursorShape.ArrowCursor)
        if inside or i < 0:
            QToolTip.hideText()
        else:
            QToolTip.showText(event.globalPosition().toPoint(), self._about(self.lanes[i]), self)

    def mouseReleaseEvent(self, event):
        self._drag = None
        self.unsetCursor()

    def mouseDoubleClickEvent(self, event):
        self.set_view(*self.span)

    def leaveEvent(self, event):
        self.hover = None
        self.viewChanged.emit()
        self.update()

    def contextMenuEvent(self, event):
        i = self._lane_at(event.pos().y())
        if i < 0 or self.elapsed or self.lanes[i].signal.digital:
            return
        menu = QMenu(self)
        tag = self.lanes[i].signal.tag
        menu.addAction(f"Change KKS tag ({tag})…" if tag else "Set KKS tag…",
                       lambda: self.linkAsked.emit(i))
        menu.exec(event.globalPos())

    def _about(self, lane: Lane) -> str:
        """The tooltip of a lane: whose levels these are and where from."""
        s = lane.signal
        lines = [s.title] + ([s.name] if s.label else [])
        if self.elapsed:
            return "\n".join([*lines, *([lane.note] if lane.note else []), "Click the sheet to open it as the run has it there"])
        if not s.digital:
            lines.append(f"KKS tag: {s.tag}" if s.tag else "No KKS tag in its name")
        for x in self.shown_levels(lane):
            side = {"H": "at or above ", "L": "at or below "}.get(x.side, "")
            lines.append(f"\n{x.name}: {side}{num(x.value)} {s.unit}\n   {x.source}"
                         + (f"\n   {x.note}" if x.note else ""))
        if lane.levels.left_out:
            lines.append("\nGiven, not drawn:")
            lines += [f"   {text}" for text in lane.levels.left_out[:8]]
        elif not lane.levels.drawn and s.tag and not s.digital:
            lines.append("No alarm or trip level found for it")
        return "\n".join(lines)


class Axis(QWidget):
    """The time over the lanes, standing still while they scroll."""

    def __init__(self, canvas: Canvas):
        super().__init__()
        self._canvas = canvas
        self.setFixedHeight(_AXIS)
        canvas.viewChanged.connect(self.update)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.draw(p)
        p.end()

    def draw(self, p: QPainter) -> None:
        c, look = self._canvas, self._canvas.look
        p.setPen(QPen(look.edge, 1))
        p.drawLine(QPointF(0, _AXIS - .5), QPointF(self.width(), _AXIS - .5))
        if not c.lanes:
            return
        x0, x1 = c.plot()
        a, b = c.view
        ticks = _time_ticks(a, b, int((x1 - x0) // 90))
        fine = len(ticks) > 1 and ticks[1] - ticks[0] < 60
        p.setFont(c._font(11))
        day = None
        for t in ticks:
            text = since(t) if c.elapsed else trend_signals.clock(t, "%H:%M:%S" if fine else "%H:%M")
            if t // 86400 != day:
                if trend_signals.dated(t):
                    text = trend_signals.clock(t, "%d %b ").lstrip("0") + text
                day = t // 86400
            x = c.x_of(t)
            p.setPen(QPen(look.edge, 1))
            p.drawLine(QPointF(round(x) + .5, _AXIS - 5), QPointF(round(x) + .5, _AXIS))
            p.setPen(look.dim)
            p.drawText(QRectF(x - 50, 4, 100, 16), Qt.AlignmentFlag.AlignCenter, text)
        at = c.cursor_time
        if at is not None and a <= at <= b:
            p.setFont(c._font(11, True))
            text = since(at) if c.elapsed else trend_signals.clock(
                at, "%d %b  %H:%M:%S" if trend_signals.dated(at) else "%H:%M:%S")
            width = QFontMetricsF(p.font()).horizontalAdvance(text) + 14
            left = min(max(c.x_of(at) - width / 2, 0), self.width() - width)
            box = QRectF(left, 3, width, 19)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(look.ink)
            p.drawRoundedRect(box, 4, 4)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(look.page)
            p.drawText(box, Qt.AlignmentFlag.AlignCenter, text)


def picture(canvas: Canvas, axis: Axis, ratio: float, palette: themes.Palette) -> QImage:
    """The chart as it is zoomed, in the colours of a palette: every lane of it (those in view
    when they are too many for one picture)."""
    part = canvas.rect() if canvas.height() <= 9000 else canvas.visibleRegion().boundingRect()
    img = QImage(int(canvas.width() * ratio), int((_AXIS + part.height()) * ratio), QImage.Format.Format_RGB32)
    img.setDevicePixelRatio(ratio)
    look, canvas.look = canvas.look, _look(palette)
    img.fill(canvas.look.page)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    axis.draw(p)
    p.end()
    canvas.direct = True
    canvas._forget()
    canvas.render(img, QPoint(0, _AXIS), QRegion(part), QWidget.RenderFlag.DrawChildren)
    canvas.direct, canvas.look = False, look
    canvas._forget()
    return img


class Pane(QWidget):
    """The lanes under their time, to be scrolled, and the buttons that go with them."""

    def __init__(self, elapsed: bool = False):
        super().__init__()
        self.canvas = Canvas(elapsed=elapsed)
        self._scroll = QScrollArea(widgetResizable=True)
        self._scroll.setWidget(self.canvas)
        self.canvas.setAutoFillBackground(False)        # as the scroll area has just said: the card shows through
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self._scroll.verticalScrollBar().setSingleStep(24)
        self.axis = Axis(self.canvas)
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)
        col.addWidget(self.axis)
        col.addWidget(self._scroll, 1)

    def tools(self) -> list:
        """The buttons of the chart, for the line over it."""
        canvas = self.canvas
        return [kit.button("", sign, slot, tip, "quiet") for sign, slot, tip in (
            ("minus", lambda: canvas.zoom(1.6), "Zoom out"),
            ("plus", lambda: canvas.zoom(1 / 1.6), "Zoom in (Ctrl + wheel zooms at the pointer, a drag moves)"),
            ("expand", lambda: canvas.set_view(*canvas.span), "Show all of the data (double-click)"),
            ("copy", self._copy, "Copy the chart as a picture"))]

    def set_lanes(self, lanes: list) -> None:
        self.canvas.set_lanes(lanes)
        self._scroll.verticalScrollBar().setValue(0)

    def show_lane(self, i: int) -> None:
        """Have a lane in view."""
        lane, bar, room = self.canvas.lanes[i], self._scroll.verticalScrollBar(), self._scroll.viewport().height()
        if not bar.value() <= lane.top <= bar.value() + room - lane.height:
            bar.setValue(int(lane.top + lane.height / 2 - room / 2))

    def _copy(self) -> None:
        if self.canvas.lanes:               # as it goes into a document: on a light page
            QGuiApplication.clipboard().setImage(
                picture(self.canvas, self.axis, max(1.5, self.devicePixelRatioF()), themes.PALETTES[0]))
            kit.say(self, "The chart is copied as a picture")


# ── the view ─────────────────────────────────────────────────────────────────

_CHOSEN: dict = {}          # {column name: tag the user gave it}, for the next file with it


class TrendView(QWidget):
    """The chart with its few buttons, and the table of what happened."""
    ready = Signal()        # the levels are in

    def __init__(self, db_path: str = "", dcs_folder: str = "", parent=None):
        super().__init__(parent)
        self._db_path, self._dcs_folder = db_path, dcs_folder
        self.found: list = []
        self.levels: list = []
        self.events: list = []
        self.busy = False
        self._failed = ""
        self._seq = 0
        self._rows: list = []               # the events the table shows

        self._info = kit.label("", "2")
        self._interlocks = kit.button("Interlock points", tip="Also draw the points that start or stop something",
                                      kind="quiet", checkable=True)
        self._interlocks.toggled.connect(self._on_interlocks)
        self._interlocks.hide()
        self._pane = Pane()
        self._canvas = self._pane.canvas
        self._canvas.linkAsked.connect(self._ask_tag)

        self._table = QTableWidget(0, 7)
        self._table.setProperty("bare", "true")
        self._table.setHorizontalHeaderLabels(
            ["#", "First passed", "Signal", "What", "Furthest", "Past it for", "Times"])
        self._table.verticalHeader().hide()
        self._table.verticalHeader().setDefaultSectionSize(_TABLE_ROW)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._table.setShowGrid(False)
        head = self._table.horizontalHeader()
        head.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        head.setHighlightSections(False)
        head.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        head.setStretchLastSection(True)
        self._table.itemSelectionChanged.connect(self._on_row)
        self._note = kit.label("", "3", wrap=True)
        self._note.setContentsMargins(10, 6, 10, 2)
        lower = QWidget()
        low = QVBoxLayout(lower)
        low.setContentsMargins(0, 0, 0, 0)
        low.setSpacing(0)
        low.addWidget(self._table, 1)
        low.addWidget(self._note)
        self._split = QSplitter(Qt.Orientation.Vertical)
        self._split.addWidget(self._pane)
        self._split.addWidget(lower)
        self._split.setStretchFactor(0, 1)
        self._split.setCollapsible(0, False)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        lay.addLayout(kit.line((self._info, 1), self._interlocks, *self._pane.tools(), gap=4, margins=(10, 4, 4, 0)))
        lay.addWidget(self._split, 1)

    # what it shows -----------------------------------------------------------

    def look_in(self, db_path: str, dcs_folder: str) -> None:
        """Where the levels are found from now on."""
        self._db_path, self._dcs_folder = db_path, dcs_folder

    def set_signals(self, found: list) -> None:
        """Draw the signals at once, and look their levels up."""
        for s in found:
            if not s.digital:
                s.tag = _CHOSEN.get(s.name, s.tag)
        self.found = found
        self.levels, self.events = [trend_levels.NONE] * len(found), []
        self._pane.set_lanes([Lane(s) for s in found])
        if found:
            self._look_up()
        else:
            self._seq += 1                  # an answer still on its way is for none
            self.busy = False
            self._refresh()

    def restore(self, found: list, levels: list, events: list) -> None:
        """Show what another view worked out."""
        self.found = found
        self._canvas.set_lanes([Lane(s) for s in found])
        self._take(levels, events, "")

    def summary(self, budget: int) -> str:
        return trend_signals.summary(self.found, self.levels, budget)

    def _look_up(self) -> None:
        self._seq += 1
        self.busy = True
        self._refresh()
        job = _LevelsJob(self._seq, self._db_path, self._dcs_folder, list(self.found))
        job.done.connect(self._on_levels)
        start(job)

    def _on_levels(self, seq: int, levels: list, events: list, failed: str) -> None:
        if seq == self._seq:                # not the answer for signals since replaced
            self.busy = False
            self._take(levels, events, failed)
            self.ready.emit()

    def _take(self, levels: list, events: list, failed: str) -> None:
        self.levels, self.events, self._failed = levels, events, failed
        for lane, lv in zip(self._canvas.lanes, levels):
            lane.levels = lv
        self._interlocks.setVisible(any(x.kind == "Interlock" for lv in levels for x in lv.drawn))
        self._refresh()

    def _on_interlocks(self, on: bool) -> None:
        self._canvas.interlocks = on
        self._refresh()

    def _refresh(self) -> None:
        """The heading, the table and the numbers on the lanes."""
        interlocks = self._interlocks.isChecked() and not self._interlocks.isHidden()
        self._rows = [e for e in self.events
                      if interlocks or e[1] is None or e[1].kind != "Interlock"]
        for lane in self._canvas.lanes:
            lane.flags = []
        number = 0
        self._table.setRowCount(0)
        self._table.setRowCount(len(self._rows))
        for r, (i, level, what) in enumerate(self._rows):
            s = self.found[i]
            if level is None:
                state, when, times = what
                known = True
                cells = [s.title, f"Went to {state}", "", "", str(times)]
            else:
                when, known = what.first, not what.at_start
                sign = "≥" if level.side == "H" else "≤"
                cells = [s.title, f"{level.name}  {sign} {num(level.value)} {s.unit}",
                         f"{num(what.peak)}  at {self._time(what.peak_at)}",
                         trend_signals.how_long(what.total), str(what.times)]
            if known:
                number += 1
                self._canvas.lanes[i].flags.append((when, number, level.kind if level else ""))
            cells = [str(number) if known else "", self._time(when) if known else "Before the data"] + cells
            for c, text in enumerate(cells):
                item = QTableWidgetItem(text)
                if not known:
                    item.setForeground(QColor(themes.now().ink3))
                if c == 3 and level is not None:
                    item.setToolTip(level.source + (f"\n{level.note}" if level.note else ""))
                    item.setIcon(_swatch(level.kind))
                elif c == 2:
                    item.setToolTip(s.name)
                self._table.setItem(r, c, item)
        self._table.setVisible(bool(self._rows))
        self._canvas.arrange()
        self._pane.axis.update()
        self._info.setText(self._heading())
        self._note.setText(self._footnote())
        QTimer.singleShot(0, self._share)       # once the window has its size: it grows for its first chart

    def _share(self) -> None:
        """Five rows of the table and what is said under them; the rest is the chart's."""
        rows = min(len(self._rows), 5)
        low = (_TABLE_HEAD + _TABLE_ROW * rows if rows else 0) + self._note.heightForWidth(self._split.width())
        self._split.setSizes([max(200, self._split.height() - self._split.handleWidth() - low), low])

    def _time(self, t: float) -> str:
        days = self._canvas.span[0] // 86400 != self._canvas.span[1] // 86400
        return trend_signals.clock(t, "%d %b %H:%M:%S" if days and trend_signals.dated(t)
                                   else "" if days else "%H:%M:%S")

    def _heading(self) -> str:
        if not self.found:
            return ""
        a, b = self._canvas.span
        n = len(self.found)
        parts = [f"<b style='color:{themes.now().ink}'>{n} signal{'s' if n > 1 else ''}</b>"]
        if self.busy:
            parts.append("looking up their alarm and trip levels…")
        else:
            k = sum(any(x.kind != "Interlock" for x in lv.drawn) for lv in self.levels)
            parts.append(f"{k or 'none'} with alarm or trip levels")
        same = a // 86400 == b // 86400
        day = "%d %b %Y %H:%M" if trend_signals.dated(a) else "%H:%M" if same else ""
        parts.append(f"{trend_signals.clock(a, day)} – "
                     f"{trend_signals.clock(b, '%H:%M' if same else day)} ({trend_signals.how_long(b - a)})")
        return "  ·  ".join(parts)

    def _footnote(self) -> str:
        if not self.found or self.busy:
            return ""
        if self._failed:
            return f"The levels could not be looked up: {self._failed}"
        if any(e[1] is not None for e in self._rows):
            times = [what[1] if level is None else what.first for _i, level, what in self._rows
                     if level is None or not what.at_start]
            return ("Passing a level is not proof that the alarm or trip acted: delays and "
                    "permissives are not in this data. "
                    + ("Rows with the same time fell in one sample: which came first is not "
                       "known. " if len(set(times)) < len(times) else "")
                    + "Point at a signal's name for its sources.")
        if any(lv.drawn for lv in self.levels):
            return "No signal passed an alarm or trip level in this data."
        bare = sum(not s.tag and not s.digital for s in self.found)
        return ("No alarm or trip level was found for these signals."
                + (f" {bare} of them {'has' if bare == 1 else 'have'} no KKS tag in the name: "
                   "“Set KKS tag…” gives one." if bare else ""))

    # what is clicked ---------------------------------------------------------

    def _on_row(self) -> None:
        r = self._table.currentRow()
        if not self._table.selectedItems() or not 0 <= r < len(self._rows):
            return
        i, level, what = self._rows[r]
        self._pane.show_lane(i)
        self._canvas.show_at(what[1] if level is None else what.first)

    def _ask_tag(self, i: int) -> None:
        s = self.found[i]
        text, ok = QInputDialog.getText(
            self, "KKS tag", f"KKS tag of “{s.title}”, whose alarm and trip\n"
                             "levels are to be drawn (10LAC10CT062):", text=s.tag)
        if not ok:
            return
        tag = trend_signals.tag_in(text)
        if text.strip() and not tag:
            QMessageBox.information(self, "KKS tag", f"“{text.strip()}” is not a whole KKS tag, "
                                                     "such as 10LAC10CT062.")
            return
        s.tag = _CHOSEN[s.name] = tag
        self._look_up()


def _swatch(kind: str) -> QIcon:
    """A small square in the colour of a level, for the table."""
    pm = QPixmap(10, 10)
    pm.fill(_COLOUR[kind])
    icon = QIcon(pm)
    icon.addPixmap(pm, QIcon.Mode.Selected)     # or a selected row tints it
    return icon


# ── the window an answer's link opens ────────────────────────────────────────

_KEPT: list = []            # [(number, title, view arguments)], the latest last
_KEEP = 10


def remember(title: str, view: TrendView) -> str:
    """Keep a view's chart for later; the link that opens it."""
    number = _KEPT[-1][0] + 1 if _KEPT else 1
    _KEPT.append((number, title, (view._db_path, view._dcs_folder), (view.found, view.levels, view.events)))
    del _KEPT[:-_KEEP]
    return f"{LINK_SCHEME}{number}"


def open_window(parent, link: str) -> bool:
    """Open the chart a link names. False when it is no longer kept."""
    for number, title, where, shown in _KEPT:
        if link == f"{LINK_SCHEME}{number}":
            win, sheet, view = kit.Window(f"Trend: {title}", parent.window()), kit.Card(margins=(6, 6, 6, 8)), TrendView(*where)
            win.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            sheet.col.addWidget(view)
            win.col.addWidget(sheet)
            fit(win)
            win.show()
            view.restore(*shown)
            win.raise_()
            return True
    return False


def fit(window) -> None:
    """A size for a window with a chart in it: roomy, and inside the screen."""
    screen = (window.screen() or QGuiApplication.primaryScreen()).availableGeometry()
    window.resize(min(1180, int(screen.width() * .92)), min(800, int(screen.height() * .88)))
