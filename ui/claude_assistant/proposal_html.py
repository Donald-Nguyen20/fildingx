"""ui/claude_assistant/proposal_html.py -- the result of core/proposal.check as a page.

Verdict, findings, what follows when a pump or a mill more is lost, what happens
second by second (with the load, where it is followed), then what was taken for
granted and what the check does not look at. The page is written for QTextBrowser
(tables and inline styles only) and reads whole when copied into a document. A row
that stands on a signal links to its logic as "logic:<number>". Qt-free.
"""
from __future__ import annotations

from html import escape

from core import proposal as pr

SCHEME = "logic:"
_INK, _SOFT, _RULE = "#191919", "#666666", "#e2e2e2"

# verdict -> (text colour, ground)
_VERDICT = {pr.EFFECT: ("#a3221b", "#fdeceb"), pr.BLOCKED: ("#9a4a00", "#fff1e3"),
            pr.DIFFERS: ("#7a5a00", "#fff7dc"), pr.UNKNOWN: ("#444444", "#efefef"),
            pr.AUTO: ("#0f6b5c", "#e6f5f1"), pr.CLEAR: ("#1d5fa8", "#eaf3fd")}
_CLEAR_MORE = ("No trip, no runback and no refusal came out of the logic. That does not say the proposal "
               "is safe: see what is assumed and not looked at below.")
_FINDING = {pr.EFFECT: ("Acts", "#a3221b"), pr.BLOCKED: ("Refused", "#9a4a00"),
            pr.DIFFERS: ("Differs", "#7a5a00"), pr.UNKNOWN: ("Unknown", "#444444"),
            pr.AUTO: ("By itself", "#0f6b5c"), pr.NOTE: ("Note", "#1d5fa8")}
_TIMED = (pr.EFFECT, pr.BLOCKED, pr.AUTO)       # findings that happen at a time of their own
_LINE = {pr.STEP: ("#1d5fa8", True), pr.BLOCKED: ("#9a4a00", True), pr.TRIP: ("#a3221b", True),
         pr.RUNBACK: ("#a3221b", True), pr.CAUSE: ("#a3221b", False), pr.AUTO: ("#0f6b5c", True),
         pr.STATE: (_INK, False), pr.COMMAND: (_SOFT, False), pr.ALARM: (_SOFT, False)}


def _seconds(at: float) -> str:
    return f"{round(at, 1):g} s"


def _link(signal: int, where: dict) -> str:
    """The sheet that makes the signal, linked to its logic."""
    if signal not in where:
        return ""
    return f'<a href="{SCHEME}{signal}" style="color:#1d5fa8">{escape(where[signal])}</a>'


def _small(text: str) -> str:
    return f'<br><span style="color:{_SOFT}; font-size:11px; font-weight:400">{text}</span>'


def _list(items) -> str:
    return "".join(_small("• " + escape(item)) for item in items)


def _because(way) -> str:
    return _small("because " + " ← ".join(escape(item) for item in way)) if way else ""


def _head(result, start: str) -> str:
    colour, ground = _VERDICT[result.verdict]
    more = f'<br><span style="color:{_INK}">{_CLEAR_MORE}</span>' if result.verdict == pr.CLEAR else ""
    return (f'<table width="100%" cellpadding="9" cellspacing="0"><tr><td bgcolor="{ground}">'
            f'<span style="color:{colour}; font-size:16px; font-weight:600">{pr.HEADLINE[result.verdict]}</span>{more}'
            f'<br><span style="color:{_SOFT}; font-size:11px">{escape(start)}</span></td></tr></table>')


def _section(title: str) -> str:
    return f'<p style="margin:12px 0 3px 0; font-weight:600">{title}</p>'


def _table(rows: list) -> str:
    return (f'<table width="100%" cellpadding="4" cellspacing="0" style="border-top:1px solid {_RULE}">'
            f'{"".join(rows)}</table>')


def _row(first: str, text: str, last: str, colour: str = _INK, bold: bool = False) -> str:
    weight = "600" if bold else "400"
    edge = f"border-bottom:1px solid {_RULE}"
    return (f'<tr><td width="74" style="{edge}; color:{_SOFT}">{first}</td>'
            f'<td style="{edge}"><span style="color:{colour}; font-weight:{weight}">{text}</span></td>'
            f'<td width="120" style="{edge}">{last}</td></tr>')


def _finding(item, where: dict) -> str:
    word, colour = _FINDING[item.kind]
    text = escape(item.text) + (f" (at {_seconds(item.at)})" if item.kind in _TIMED else "")
    text += _because(item.detail) if item.kind in (pr.EFFECT, pr.AUTO) else _list(item.detail)
    return _row(f'<span style="color:{colour}; font-weight:600">{word}</span>', text,
                _link(item.signal, where))


def _line(line, where: dict) -> str:
    colour, bold = _LINE[line.kind]
    text = escape(line.text) + (' <span style="color:#7a5a00">(assumed)</span>' if line.assumed else "")
    text += _list(line.detail) if line.listed else _because(line.detail)
    first = _seconds(line.at) + (_small(escape(line.reads)) if line.reads else "")
    return _row(first, text, _link(line.signal, where), colour, bold)


def _loss(loss) -> str:
    return _row("Lost", f'<b>{escape(loss.lost[:1].upper() + loss.lost[1:])}</b>{_list(loss.said())}', "")


def _bullets(items) -> str:
    return "".join(f'<p style="margin:1px 0 1px 10px; color:{_SOFT}">• {escape(i)}</p>' for i in items)


def page(result, losses: list, where: dict, start: str) -> str:
    """`losses` as proposal_case.Checker gives them; `where` names the sheet of each
    signal, `start` the plant before the first step."""
    findings = [_finding(f, where) for f in result.findings]
    return "".join((
        f'<div style="color:{_INK}; font-size:12px">', _head(result, start),
        _section("Findings") + _table(findings) if findings else "",
        _section("If one still running is lost after it") + _table([_loss(x) for x in losses]) if losses else "",
        _section("What happens"), _table([_line(line, where) for line in result.lines]),
        _section("Assumed"), _bullets(result.model.assumed),
        _section("Not looked at"), _bullets(result.model.limits), "</div>"))
