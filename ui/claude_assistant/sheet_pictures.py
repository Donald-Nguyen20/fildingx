"""ui/claude_assistant/sheet_pictures.py -- the logic in an answer, shown as the sheet that makes it.

An answer holds the logic behind a signal as the outline logic_query prints, in a ``` fence:
logic_fence.py put it there, or the agent pasted it. The chat shows, in its place, the sheet of
the DCS design that makes the signal, drawn as the logic sheet window draws it (ui/logic_sheet.py,
after T_Designer_Lite), the signal marked in orange: only the band of the sheet that makes it,
where that is much less than the whole. A click opens the sheet in that window, where a row at
an edge goes on to the sheet it comes from or goes to. Until 2026-12-31 the chat drew the outline
as a gate diagram of its own (logic_diagram.py, which now draws for files only).

The outline stays the text of the answer: the history, the exports and the next question hold
it, and the chat shows it as text where no sheet can be drawn -- no logic folder chosen, a signal
not found. Its first line ends with the signal's address where logic_fence.py wrote it
("  #11 TSQ A.db|738|04"); an outline without one, pasted by the agent or kept from before, is
placed by the name and the sheet of its first line.

A sheet is read from the databases once and kept (`filled` reads it on the agent's thread, as
the answer is written); the picture is drawn by Qt, on the UI thread.
"""
from __future__ import annotations

import base64
import logging
import re
import threading
from collections import OrderedDict
from urllib.parse import quote, unquote

from ui import logic_sheet, themes
from ui.claude_assistant import logic_diagram, logic_fence
from ui.paper import esc, grid, muted, picture

LINK_SCHEME = "sheet:"
_ADDRESS = re.compile(r"  #([^|#\n]+\|\d+\|\S+)[ \t]*$")
_FENCE = re.compile(r"^[ \t]*```[^\n]*\n(.*?)\n[ \t]*```[ \t]*$", re.M | re.S)
_KEPT, _DRAWN = 48, 16              # sheets kept read; pictures kept drawn
_READS: OrderedDict = OrderedDict()     # (folder, address or name@sheet) -> (Place, Read)
_PICTURES: OrderedDict = OrderedDict()  # (folder, db, sheet, nets, width, dpr, palette) -> html
_PADDING = 9                        # between the frame and the picture
_LOCK = threading.Lock()
_LOG = logging.getLogger(__name__)


def filled(text: str, folder: str) -> str:
    """logic_fence.filled, and the sheets of the drawings it put in read while the answer is
    written, so that the chat has them at once when it is done."""
    text = logic_fence.filled(text, folder)
    if folder and "```" in text:
        try:
            for body in _FENCE.findall(text):
                for address, name, sheet in roots(body) or ():
                    _reading(folder, address, name, sheet)
        except Exception as e:                  # noqa: BLE001 -- never the answer's end: the chat reads them then
            _LOG.info("sheets not read ahead: %s", e)
    return text


def roots(text: str) -> list | None:
    """[(address or "", name, sheet)] of the trees in a fence's text, from their first lines;
    None when it is not an outline."""
    groups: list = [[]]
    for line in text.replace("\r", "").split("\n"):
        if line.strip():
            groups[-1].append(line.rstrip())
        elif groups[-1]:
            groups.append([])
    groups = [g for g in groups if g]
    diagrams = logic_diagram.parse(text)
    if not diagrams or len(diagrams) != len(groups):
        return None
    out = []
    for lines, diagram in zip(groups, diagrams):
        address = _ADDRESS.search(lines[0])
        out.append((address.group(1) if address else "", diagram.root.label or diagram.title, diagram.root.sheet))
    return out


def chat_html(lines: list, folder: str, max_width: float, dpr: float) -> str | None:
    """HTML for a fenced block that holds an outline: the sheet of each of its signals, as wide
    as max_width at most. None leaves the block as text, as it does where one of its signals
    cannot be drawn."""
    found = roots("\n".join(lines))
    if not found or not folder:
        return None
    parts = []
    for address, name, sheet in found:
        got = _reading(folder, address, name, sheet)
        if got is None:
            return None
        place, read = got
        parts.append(_html(folder, place, read, max_width, dpr))
    return "".join(parts)


def link_of(written: str) -> tuple:
    """(address, name) behind a link of a picture, as written in the answer."""
    ref, _sep, name = unquote(written.removeprefix(LINK_SCHEME)).partition("\n")
    return ref, name


def _reading(folder: str, address: str, name: str, sheet: str):
    """(Place, Read) of a tree's signal, read once and kept; None where there is none to draw."""
    key = (folder, address or f"{name}@{sheet}")
    with _LOCK:
        if key in _READS:
            _READS.move_to_end(key)
            return _READS[key]
    try:
        ref = address or _found(folder, name, sheet)
        got = logic_sheet.read_signal(folder, ref) if ref else None
    except Exception as e:                      # noqa: BLE001 -- the outline stays, as text
        _LOG.info("no sheet for %s: %s", address or name, e)
        return None
    if got is not None:
        with _LOCK:
            _READS[key] = got
            while len(_READS) > _KEPT:
                _READS.popitem(last=False)
    return got


def _found(folder: str, name: str, sheet: str) -> str:
    """The address of a signal by its name: the place that makes it, or of the places called
    so the one on the sheet the outline names; "" when none is."""
    import logic_query
    from core import dcs_follow
    at = logic_query._resolve(folder, name)
    refs = [at["ref"], *(other["ref"] for other in at.get("also_at") or () if other.get("ref"))]
    if not sheet:
        return refs[0]
    want = sheet.replace(" ", "")
    for ref in refs:
        place = logic_query._resolve(folder, ref)
        if dcs_follow.sheet_label(place["_db"], int(place["_sheet"])).replace(" ", "") == want:
            return ref
    return ""


def _html(folder: str, place, read, max_width: float, dpr: float) -> str:
    key = (folder, place.db, place.sheet, place.nets, int(max_width), round(dpr, 2), themes.now().key)
    with _LOCK:
        if key in _PICTURES:
            _PICTURES.move_to_end(key)
            return _PICTURES[key]
    mark = logic_sheet.mark_of(place, read)
    image, width, height, cut = logic_sheet.picture(read, mark, max_width - 2 * _PADDING - 4, dpr)
    data = base64.b64encode(logic_diagram.png_bytes(image)).decode("ascii")
    name = place.name or mark
    href = LINK_SCHEME + quote(f"{logic_sheet._ref(place.db, place.sheet, mark or place.nets[0])}\n{name}", safe="")
    c, what = themes.now(), f"The part of it that makes {name}." if cut else f"The sheet that makes {name}."
    out = grid(
        f'<tr><td style="font-size:13px">{picture("gate", c.accent, 16)}&nbsp; <b>{esc(read.label)}</b>&nbsp; '
        f'{esc(read.sheet.title or "")}&nbsp; {muted(what)}</td>'
        f'<td align="right" style="font-size:13px"><a href="{href}" title="Zoom in, and follow a row at its edge to the next sheet">'
        f'{picture("network", c.accent, 15)}&nbsp;Open&nbsp;sheet</a></td></tr>'
        f'<tr><td colspan="2"><a href="{href}">'
        f'<img src="data:image/png;base64,{data}" width="{int(width)}" height="{int(height)}"></a></td></tr>', padding=_PADDING)
    with _LOCK:
        _PICTURES[key] = out
        while len(_PICTURES) > _DRAWN:
            _PICTURES.popitem(last=False)
    return out
