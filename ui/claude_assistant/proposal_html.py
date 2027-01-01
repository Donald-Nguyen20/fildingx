"""ui/claude_assistant/proposal_html.py -- the result of core/proposal.check as a page.

Verdict, findings, what follows when a pump or a mill more is lost, what happens
second by second (with the load, where it is followed), then what was taken for
granted and what the check does not look at. The page is written for ui/paper.py and
reads whole when copied into a document. A row that stands on a signal links to its
logic as "logic:<number>".
"""
from __future__ import annotations

from core import proposal as pr
from ui import themes
from ui.paper import chip, esc, grid, muted

SCHEME = "logic:"

# what came out -> (its word, its colour in the palette, the ground under it)
_KIND = {pr.EFFECT: ("Acts", "red", "red_bg"), pr.BLOCKED: ("Refused", "amber", "amber_bg"),
         pr.DIFFERS: ("Differs", "amber", "amber_bg"), pr.UNKNOWN: ("Unknown", "ink2", "line2"),
         pr.AUTO: ("By itself", "green", "green_bg"), pr.NOTE: ("Note", "accent", "soft"),
         pr.CLEAR: ("", "accent", "soft")}
_CLEAR_MORE = ("No trip, no runback and no refusal came out of the logic. That does not say the proposal "
               "is safe: see what is assumed and not looked at below.")
_TIMED = (pr.EFFECT, pr.BLOCKED, pr.AUTO)       # findings that happen at a time of their own
_LINE = {pr.STEP: ("accent", True), pr.BLOCKED: ("amber", True), pr.TRIP: ("red", True),
         pr.RUNBACK: ("red", True), pr.CAUSE: ("red", False), pr.AUTO: ("green", True),
         pr.STATE: ("ink", False), pr.COMMAND: ("ink3", False), pr.ALARM: ("ink3", False)}


def _seconds(at: float) -> str:
    return f"{round(at, 1):g} s"


def _link(signal: int, where: dict) -> str:
    """The sheet that makes the signal, linked to its logic."""
    if signal not in where:
        return ""
    return f'<a href="{SCHEME}{signal}" style="color:{themes.now().accent}; text-decoration:none">{esc(where[signal])}</a>'


def _small(text: str) -> str:
    return f'<br><span style="font-size:12px">{muted(text)}</span>'


def _list(items) -> str:
    return "".join(_small(f"• {item}") for item in items)


def _because(way) -> str:
    return _small("because " + " ← ".join(way)) if way else ""


def _said(text: str, colour: str, bold: bool) -> str:
    return f'<span style="color:{getattr(themes.now(), colour)}; font-weight:{600 if bold else 400}">{esc(text)}</span>'


def _head(result, start: str) -> str:
    _word, colour, ground = _KIND[result.verdict]
    more = f"<br>{_CLEAR_MORE}" if result.verdict == pr.CLEAR else ""
    return grid(f'<tr><td><span style="font-size:17px">{_said(pr.HEADLINE[result.verdict], colour, True)}</span>{more}'
                f"{_small(start)}</td></tr>", getattr(themes.now(), ground), 12)


def _section(title: str) -> str:
    return f'<p style="margin:18px 0 4px 0; font-size:15px; font-weight:600">{title}</p>'


def _table(rows: list) -> str:
    """[(first, text, last)], a thin line between two of them."""
    out = []
    for i, cells in enumerate(rows, 1):
        edge = f"border-bottom:1px solid {themes.now().line2}" if i < len(rows) else ""
        out.append("<tr>" + "".join(f'<td{wide} style="{edge}">{cell}</td>' for wide, cell in zip(
            (' width="84"', "", ' width="130"'), cells)) + "</tr>")
    return f'<table width="99.8%" cellpadding="6" cellspacing="0">{"".join(out)}</table>'


def _finding(item, where: dict) -> tuple:
    word, colour, ground = _KIND[item.kind]
    text = esc(item.text) + (f" (at {_seconds(item.at)})" if item.kind in _TIMED else "")
    text += _because(item.detail) if item.kind in (pr.EFFECT, pr.AUTO) else _list(item.detail)
    c = themes.now()
    return chip(word, getattr(c, colour), getattr(c, ground)), text, _link(item.signal, where)


def _line(line, where: dict) -> tuple:
    text = _said(line.text, *_LINE[line.kind]) + (_said(" (assumed)", "amber", False) if line.assumed else "")
    text += _list(line.detail) if line.listed else _because(line.detail)
    return muted(_seconds(line.at)) + (_small(line.reads) if line.reads else ""), text, _link(line.signal, where)


def _loss(loss) -> tuple:
    return muted("Lost"), f"<b>{esc(loss.lost[:1].upper() + loss.lost[1:])}</b>{_list(loss.said())}", ""


def _bullets(items) -> str:
    return "".join(f'<p style="margin:2px 0 2px 8px">{muted("•  " + item)}</p>' for item in items)


def page(result, losses: list, where: dict, start: str) -> str:
    """`losses` as proposal_case.Checker gives them; `where` names the sheet of each
    signal, `start` the plant before the first step."""
    findings = [_finding(f, where) for f in result.findings]
    return "".join((
        _head(result, start),
        _section("Findings") + _table(findings) if findings else "",
        _section("If one still running is lost after it") + _table([_loss(x) for x in losses]) if losses else "",
        _section("What happens"), _table([_line(line, where) for line in result.lines]),
        _section("Assumed"), _bullets(result.model.assumed),
        _section("Not looked at"), _bullets(result.model.limits)))
