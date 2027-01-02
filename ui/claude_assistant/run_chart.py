"""ui/claude_assistant/run_chart.py -- a case run on the DCS logic, drawn: under the answer and in a window.

What was run and how it went comes from run_ask.py. Under the answer stands a picture of the
signals the question is about, two ways compared laid over each other; a click opens the window, with
a cursor to read them by, the other figures that moved, and what went on and off second by
second. From there, and from a lane, the
sheet that makes a signal opens with Simulate on, run to the moment the cursor stands at: the
window asks for it (`sheet`), the tab opens it.

The lanes are those of a trend (trend_chart.py), their time counted from the start of the run.
"""
from __future__ import annotations

import base64
import math

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QAbstractItemView, QHeaderView, QSplitter, QTableWidget, QTableWidgetItem

from ui import kit, themes
from ui.claude_assistant import chat_render, logic_diagram, run_ask, trend_chart
from ui.claude_assistant.trend_signals import Signal as Curve
from ui.paper import esc, grid, muted, picture

_DRAWN = 2                      # charts under one answer, the first: runs after them try what came up, a line each
_KEY = "━━", "╍╍"               # the line of a run, and of the one it is compared with
_LANES = 8                      # of one picture in the chat
_PADDING = 9
_ROW = 28
_ABOUT = ("Run on the DCS logic: no level, flow or pressure answers to what the valves and the pumps do. "
          "Open a run for its events and its sheets.")


def _lane(track: dict | None, other: dict | None = None) -> trend_chart.Lane | None:
    """The lane of a signal, as it went in the other run too; None when it was never known."""
    if track is None or not _known(track):
        return None
    times, values = zip(*track["points"])
    return trend_chart.Lane(Curve(
        track["sheet"], track["name"], track["unit"], digital=track["on_off"], times=list(times),
        values=[math.nan if value is None else value for value in values]), track["note"], _lane(other))


def _known(track: dict) -> bool:
    return any(value is not None for _at, value in track["points"])


def _pairs(run: dict, other: dict | None, kinds: tuple = ("tracks",)) -> list:
    """[(a signal as it went in a run, and in the other or None)], those of the other alone last."""
    if other is None:
        return [(track, None) for kind in kinds for track in run[kind]]
    mine, others = ({t["ref"]: t for kind in kinds for t in one[kind]} for one in (run, other))

    def stood(one: dict, track: dict) -> dict | None:
        """It in a run that has no curve of it, since it did not move there."""
        value = one.get("still", {}).get(track["ref"])
        return None if value is None else {**track, "points": [[0.0, value], [one["until"], value]]}

    return ([(track, others.get(ref) or stood(other, track)) for ref, track in mine.items()]
            + [(there, track) for ref, track in others.items() if ref not in mine and (there := stood(run, track))])


def html(runs: list, width: float, dpr: float) -> str:
    """What stands under an answer for the cases it ran; "" when it ran none."""
    if not runs:
        return ""
    charts, left = [], list(runs)
    while left and len(charts) < _DRAWN:
        run = left.pop(0)
        charts.append((run, left.pop(0) if left and run_ask.compared(run, left[0]) else None))
    more = "".join(f'<br><a href="{run_ask.LINK_SCHEME}{run["id"]}">{esc(run_ask.said(run))}</a>' for run in left)
    return (chat_render.note_html(_ABOUT, "2", "trending-up", "accent")
            + "".join(_framed(run, other, width - 2 * _PADDING - 4, dpr) for run, other in charts)
            + (chat_render.note_html("Also run:" + more, "2") if more else ""))


def _moves(track: dict | None) -> bool:
    return track is not None and len({value for _at, value in track["points"]}) > 1


def _key(run: dict, other: dict) -> str:
    """Which line is which of two runs."""
    c = themes.now()
    return " &nbsp;&nbsp; ".join(
        f'<span style="color:{colour}"><b>{line}</b></span>&nbsp;<b>{esc(text)}</b>'
        for line, colour, text in zip(_KEY, (c.accent, c.ink), run_ask.compared(run, other)))


def _said(run: dict, other: dict | None) -> tuple:
    """(what was done, how the plant stood before it) in words; of two runs what both have."""
    done, before = (sign.join(part for part in run[key].split(sign) if not other or part in other[key].split(sign))
                    for key, sign in (("steps", "; "), ("before", ", ")))
    return done or "Two cases compared", "Before: " + before if before else ""


def _in_view(lanes: list) -> tuple:
    """The time drawn at first: to a little after the last thing moved, half the run at least."""
    until = max(float(lane.t[-1]) for lane in lanes)
    moved = [float(at) for lane in lanes for one in (lane, lane.other) if one
             for at, old, new in zip(one.t[1:], one.v, one.v[1:]) if new != old]
    return 0.0, min(until, max([until / 2, *(1.15 * at for at in moved)]))


def _framed(run: dict, other: dict | None, width: float, dpr: float) -> str:
    c, href = themes.now(), run_ask.LINK_SCHEME + "+".join(one["id"] for one in (run, other) if one)
    pairs, image, (done, before) = _pairs(run, other), "", _said(run, other)
    words = [before] if before else []
    still = [track for track, there in pairs if not _moves(track) and not _moves(there)]
    lanes = [lane for pair in pairs if pair[0] not in still and (lane := _lane(*pair))][:_LANES]
    if still:
        words.append("Did not move: " + ", ".join("%s (%s)" % (
            track["name"], "not known" if track["points"][0][1] is None else trend_chart.num(track["points"][0][1]))
            for track in still))
    if lanes:
        canvas = trend_chart.Canvas(elapsed=True)
        canvas.set_lanes(lanes)
        canvas.resize(int(width), canvas.height())
        canvas.set_view(*_in_view(lanes))
        axis = trend_chart.Axis(canvas)
        axis.resize(int(width), axis.height())
        drawn = trend_chart.picture(canvas, axis, dpr, c)
        size = drawn.deviceIndependentSize()
        data = base64.b64encode(logic_diagram.png_bytes(drawn)).decode("ascii")
        image = (f'<tr><td><a href="{href}"><img src="data:image/png;base64,{data}" '
                 f'width="{int(size.width())}" height="{int(size.height())}"></a></td></tr>')
    head = (f'<b>{esc(done)}</b>{"<br>" + _key(run, other) if other else ""}{"".join("<br>" + muted(text) for text in words)}')
    return grid(                        # a table of its own over the picture, or Qt gives its two cells half the width each
        f'<tr><td><table width="100%" cellspacing="0" cellpadding="0"><tr><td style="font-size:13px">{head}</td>'
        f'<td width="110" align="right" style="font-size:13px">'
        f'<a href="{href}" title="Read its values, its events, and open its sheets">'
        f'{picture("expand", c.accent, 15)}&nbsp;Open&nbsp;run</a></td></tr></table></td></tr>{image}', padding=_PADDING)


class RunWindow(kit.Window):
    """One run: its signals, what happened in it, and the way to the sheets."""
    sheet = Signal(str, str, str, float)    # asked for: address, name, the case, the time it is run to

    def __init__(self, parent=None):
        super().__init__("Run on the DCS logic", parent)
        self._run: dict = {}
        self._other: dict | None = None     # the one it is compared with
        self._shown: list = []              # the track of each lane
        self._said = kit.label("", wrap=True)
        self._pane = trend_chart.Pane(elapsed=True)
        self._pane.canvas.linkAsked.connect(lambda i: self._open(self._shown[i]))
        self._table = QTableWidget(0, 3)
        self._table.setProperty("bare", "true")
        self._table.setHorizontalHeaderLabels(["Time", "What happened", "Sheet"])
        self._table.verticalHeader().hide()
        self._table.verticalHeader().setDefaultSectionSize(_ROW)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._table.setShowGrid(False)
        head = self._table.horizontalHeader()
        head.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        head.setHighlightSections(False)
        head.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        head.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self._table.itemSelectionChanged.connect(self._on_row)
        self._table.itemDoubleClicked.connect(lambda _item: self._open_picked())
        self._note = kit.label("", "3", wrap=True)
        self._split = QSplitter(Qt.Orientation.Vertical)
        self._split.addWidget(self._pane)
        self._split.addWidget(self._table)
        self._split.setChildrenCollapsible(False)
        self._swap = kit.button("Other case", "refresh-cw", lambda: self.show_run(self._other, self._run),
                                "The events of the case drawn as a broken line, and its sheets")
        card = kit.Card(margins=(6, 6, 6, 8))
        card.col.addLayout(kit.line(
            (kit.label("Click the chart to set the time; the sheets open as the run has them then", "3"), 1),
            *self._pane.tools(), self._swap,
            kit.button("Open sheet", "network", self._open_picked,
                       "The sheet of the event picked below, or of the first signal, with Simulate on"),
            gap=4, margins=(10, 4, 4, 0)))
        card.col.addWidget(self._split, 1)
        self.col.addWidget(self._said)
        self.col.addWidget(card, 1)
        self.col.addWidget(self._note)
        trend_chart.fit(self)

    def show_run(self, run: dict, other: dict | None = None) -> None:
        self._run, self._other = run, other
        done, before = _said(run, other)
        self._said.setText("<br>".join(filter(None, (
            f"<b>{esc(done)}</b>", _key(run, other) if other else "", before and muted(before)))))
        self._swap.setVisible(other is not None)
        pairs = _pairs(run, other, ("tracks", "moved"))
        self._shown = [track for track, _there in pairs if _known(track)]
        lanes = [lane for pair in pairs if (lane := _lane(*pair))]
        self._pane.set_lanes(lanes)
        if lanes:
            self._pane.canvas.set_view(*_in_view(lanes))
        events = run["events"]
        self._table.clearSelection()
        self._table.setRowCount(len(events))
        for row, event in enumerate(events):
            for column, text in enumerate((trend_chart.since(event["at"]), event["text"], event["sheet"])):
                self._table.setItem(row, column, QTableWidgetItem(text))
        self._table.setVisible(bool(events))
        unknown = [track["name"] for track, _there in pairs if not _known(track)]
        self._note.setText("  ".join(filter(None, (
            f"Not known in this run: {', '.join(unknown)}." if unknown else "",
            f"{run['events_left']} more signals went on or off." if run["events_left"] else "",
            "" if events else "No other signal with a name went on or off.",
            "An input nothing states is taken as 0" + (
                "; the mills and the feed pumps take their time, partly assumed, and other motors, valves and dampers "
                "do at once what they are told." if run["case"].startswith("load") else
                "." if "devices stay" in run["case"] else
                "; motors, valves and dampers do at once what they are told.")))))
        self.show()
        self.raise_()
        self.activateWindow()
        chart = self._pane.axis.height() + self._pane.canvas.height() + 8
        self._split.setSizes([chart, max(self._split.height() - chart, _ROW * (min(len(events), 7) + 1) + 6)])

    def _on_row(self) -> None:
        row = self._table.currentRow()
        if self._table.selectedItems() and 0 <= row < len(self._run["events"]):
            self._pane.canvas.show_at(self._run["events"][row]["at"])

    def _open_picked(self) -> None:
        row = self._table.currentRow()
        picked = self._run["events"][row] if self._table.selectedItems() and row >= 0 else None
        if picked is not None:
            self._open({**picked, "name": picked["text"].split(" = ")[0]})
        elif self._run["tracks"]:
            self._open(self._run["tracks"][0])

    def _open(self, place: dict) -> None:
        """Ask for the sheet that makes a signal, at the time the cursor was left."""
        at = self._pane.canvas.pinned
        self.sheet.emit(place["ref"], place["name"], self._run["case"], self._run["until"] if at is None else at)
