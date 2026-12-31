"""ui/claude_assistant/own_lookup.py -- what the app looks up in the DCS logic for a question by itself.

"CEP A dừng khi nào, hotwell thấp-thấp kéo theo gì" says plainly what has to be looked up. The
agent needed a step for it, five to ten seconds, and the user saw nothing until the answer was
written. So the app reads the question (core/logic_question.py) and asks the logic table
(core/logic_ask.py) while Claude is being handed it: in less than a second the user has the
result on a card under the question, and the agent has it as the commands would have printed it.

A question that names nothing plainly gets the names nearest to it and no more
(near_signals.py), and so does one while the folder has no table yet: looking it up is the
agent's then. So is a name that two signals bear which do different things. The card is kept
with the answer; its links hold addresses, since the table's numbers change with the logic.
"""
from __future__ import annotations

import logging
import re
from contextlib import closing
from typing import NamedTuple
from urllib.parse import quote, unquote

from core import logic_ask, logic_conditions as lc, logic_question, logic_table, logic_words
from core.logic_compare import BEHIND, COMPARED, SAME, TAKEN
from core.logic_lookup import Device
from core.logic_words import ALL_TOGETHER, ANY_ONE, CURVES, DOES, EXPECTED, LIMIT, ON_SCREEN, PARTLY, SWITCHED_OFF, Card
from core.signal_map import SignalMap
from ui.claude_assistant import near_signals
from ui.logic_panel import badge, esc, muted, row_html

LINK_SCHEME = "signal:"
_ROWS, _FEW = 9, 4                   # lines of a list on the card before "12 more"; of one beside the point
_CONDITIONS = 24                     # of what a thing waits for, when that is what is asked
_LETTERS = 16_000                    # of the lookups the agent is given at most
_LOG = logging.getLogger(__name__)
# What the titles hold of a device's lists that say how it comes to do what is asked of it.
_LISTS = {"stopped": ("stops when",), "tripped": ("stops when", "open"), "running": ("start",), "opened": ("open",),
          "closed": ("close",)}
_BROUGHT = "When it is "             # begins the titles of what a signal brings about
# What a name has besides where it is that of the conditions: MFT CONDT, TURBINE TRIP BUS.
_BEGINS = {"CONDT", "COND", "CONDITION", "BUS", "INITIATED", "CMD", "COMMAND", "SIG", "SIGNAL", "REQ"}
_STEPS_BACK = 3
_CAPTION = "DCS logic, looked up by the app · click a name to open the sheet that makes it"
_RULE, _GROUND, _NAME = "#5EADA5", "#FFFFFF", "color:#1D4ED8"
_BLOCK = """

[Added by the app, not written by the user]
Looked up in the DCS logic for what the question names:

%s

This is all that `about`, `whatif` and `compare` print for these, so do not ask them for the
same again. What is not here is what the plant itself does next, a pressure that falls or a
level that runs out, and the trips on those: look them up where the question is what comes of
it. The app read the question by its words: where the user means something else, go by the
user. They see it on a card above your answer, in the drawings' words, and still need the
whole answer from you."""


class Found(NamedTuple):
    block: str = ""                  # goes under the question in the prompt
    card: str = ""                   # the same for the user, as HTML


def look_up(folder: str, map_path: str, question: str, plainly: bool = True) -> Found:
    """What goes along with a question. plainly=False: the nearest names alone."""
    worked_out = bool(folder and logic_table.ready(folder))
    near = near_signals.block(map_path, question, worked_out)
    if not (plainly and worked_out and near):           # near no name, it names none
        return Found(near)
    try:
        told, card = _told(folder, map_path, question)
    except Exception:                                   # noqa: BLE001 -- the agent can still ask
        _LOG.exception("What the question names was not looked up in the logic table")
        return Found(near)
    return Found((_BLOCK % "\n\n".join(told) if told else "") + near, card)


def ref_of(link: str) -> str:
    """The address a link of the card stands for."""
    return unquote(link.removeprefix(LINK_SCHEME))


def _told(folder: str, map_path: str, question: str) -> tuple:
    """([what the commands print], the card) for what a question names; ([], "") for nothing."""
    with logic_words.asking, closing(SignalMap(map_path)) as names:
        words = logic_words.opened(folder)
        named = logic_question.read(words.table, names, question)
        lookup = _Lookup(words, named)
        for facts, given in named.supposed:
            lookup.suppose(facts, given)
        if named.pair:
            lookup.compare(*named.pair)
        else:
            for name in named.things:
                lookup.tell(name)
    return lookup.printed(), lookup.card()


class _Lookup:
    """The lookups of one question, each as text for the agent and as a part of the card."""

    def __init__(self, words: logic_words.Words, named: logic_question.Named):
        self._words, self._does, self._things = words, named.does, named.things
        self._ask = logic_ask.Ask(words.table, words=words)
        self._supposed: set = set()              # the names it was worked out for what they bring about
        self._open: set = set()                  # those it was not, since two signals bear them
        self._texts, self._parts = [], []
        self._told_first = 0                     # parts about a thing itself, ahead of what follows

    def printed(self) -> list:
        out, left = [], _LETTERS
        for text in self._texts:
            if len(text) <= left:
                out.append(text)
                left -= len(text)
        return out

    def card(self) -> str:
        if not self._parts:
            return ""
        return (f'<table width="100%" cellspacing="0" cellpadding="0" bgcolor="{_GROUND}"><tr>'
                f'<td width="4" bgcolor="{_RULE}"></td><td style="font-size:12px;padding:8px 12px 10px 12px">'
                f'<p style="margin:0;font-size:11px">{muted(_CAPTION)}</p>{"".join(self._parts)}</td></tr></table>')

    # ── the lookups ──
    def tell(self, name: str) -> None:
        """What makes a device or a signal do what is asked of it."""
        if name in self._supposed:
            return
        thing = self._ask.things(name)[0]
        if isinstance(thing, Device):
            card, text = self._words.device_card(thing), self._ask.about(name)
            head = self._head(card.title, thing.kks, card.sheet)
            groups = self._asked([group for group in card.groups if group.title not in (CURVES, SWITCHED_OFF)])
        else:
            thing = self._maker(name, thing)
            card, text = self._words.card(thing), self._about(thing)
            head, groups = self._head(card.title, card.sheet), list(card.groups)
            brought = [group for group in groups if group.title.startswith(_BROUGHT)]
            groups = [group for group in groups if group not in brought[1:]]
            begins = self._begins(thing)
            if begins != thing:
                called = self._words.name(begins)
                groups[:0] = self._words.groups(called + " is 1 when", self._words.table.when(begins), begins)[:1]
                if "\n- %s @" % called not in text:
                    text += "\n\n" + self._about(begins)
        self._add(self._told_first, 'about "%s"\n%s' % (name, text), head + "".join(
            self._list(self._title(group), group.rows, card.sheet, group.more, _CONDITIONS if not group.title.startswith(
                _BROUGHT) else _ROWS if name in self._open else _FEW) for group in groups))
        self._told_first += 1

    def _about(self, signal: int) -> str:
        return self._ask.about("#" + self._words.table.signal(signal).ref)

    def _comes_when(self, signal: int) -> str:
        """The part of `about` that says how a signal comes."""
        card = self._words.card(signal)
        return self._ask.text(card._replace(title=card.title + "  @" + card.sheet, groups=tuple(
            group for group in card.groups if not group.title.startswith(_BROUGHT))))

    def _begins(self, signal: int) -> int:
        """The signal that holds the conditions of one that is made of little: the turbine is
        tripped by TURBINE TRIP COMMAND, and that by the eighteen trips on TURBINE TRIP BUS."""
        table, name, best = self._words.table, self._words.name(signal), signal
        if not table.signal(signal).logic or (most := self._ways(signal)) > _FEW:
            return signal
        edge, seen = [signal], {signal}
        for _step in range(_STEPS_BACK):
            edge = [s for one in edge for s in lc.signals(table.when(one))
                    if table.signal(s).logic and s not in seen and not seen.add(s)]
            for behind in edge:
                called = self._words.name(behind)
                more = logic_table.besides(called, name)
                if more and _BEGINS.issuperset(more) and logic_table._says(called, name) and self._ways(behind) > most:
                    best, most = behind, self._ways(behind)
        return best

    def _ways(self, signal: int) -> int:
        """How many lines say when a signal comes."""
        return sum(len(group.rows) for group in self._words.groups("", self._words.table.when(signal), signal)[:1])

    def _asked(self, groups) -> list:
        """Of a device's lists those about what is asked of it; all where none is."""
        titles = [title for state in self._does for title in _LISTS[state]]
        return [group for group in groups if any(title in group.title.lower() for title in titles)] or list(groups)

    def _maker(self, name: str, signal: int) -> int:
        """Of the signals of a name the one that says how it comes about: "BFPT A TRIP" is the
        contact of an oil pressure, and where the ten trips of the turbine meet. A copy for a
        lamp, which brings next to nothing about, is not it."""
        table = self._words.table
        if not table.signal(signal).logic:
            return signal
        brings = {s: len(table.brings(s, 1)) for s in table.named(name)}
        same = [s for s, much in brings.items() if much and much * 10 >= max(brings.values())] or [signal]
        return max(same, key=lambda s: len(lc.signals(table.when(s))))

    def suppose(self, facts: str, before: str = "") -> None:
        """What follows when some things come together, others being so before."""
        found = self._ask.supposed(facts, before)
        come = [fact.rpartition("=")[::2] for fact in facts.split("; ")]
        if found.left_out and all(value == "1" for _name, value in come):
            self._open.update(name for name, _value in come)
            return                               # which of them is meant is not for the app to say
        names = {name for name, _value in come}
        asked = self._asked_too(names)                  # told first, to the agent as well
        found = found._replace(partly=sorted(found.partly, key=asked, reverse=True), stages=[
            (sorted(devices, key=lambda one: one[0] in self._things, reverse=True), sorted(rows, key=asked, reverse=True))
            for devices, rows in found.stages])
        text = ['whatif "%s"%s\n%s' % (facts, ' "%s"' % before if before else "", self._ask.follows(found))]
        parts = []
        for name, value in come:
            if value == "1":
                signal = self._maker(name, self._ask.things(name)[0])
                title = "Is 1 when" if len(come) == 1 else name + " is 1 when"
                groups = self._words.groups(title, self._words.table.when(signal), signal)
                sheet = self._words.table.signal(signal).sheet
                text.append(self._ask.text(Card(name + "  @" + sheet, sheet, signal, tuple(groups))))
                parts += [self._list(self._title(group), group.rows, sheet, group.more, _FEW)     # the figure it comes at
                          for group in groups[:1] if all(map(_is_a_level, group.rows))]
        home = next((sheet for _devices, rows in found.stages for row in rows for sheet in row.sheets), "")
        events = self._words.table.events()
        for devices, rows in found.stages:       # what acts on a device, trips the unit, or was asked about
            others = [row for row in rows if row.bits[0].text not in names]
            told = [row for row in others if any(bit.note == DOES and ON_SCREEN not in bit.text for bit in row.bits)
                    or row.value == 1 and row.bits[0].signal in events or asked(row)]
            if not devices:                      # with the levels a figure has passed
                told += [row for row in others if row.value == 1 and row not in told][:max(0, _FEW + 2 - len(told))]
            if told or not devices:
                parts.append(self._list(esc(logic_words.once(devices)) if devices else "Then", told, home,
                                        len(rows) - len(told)))
        for row in found.expected:               # the figure it comes at would be the agent's next question
            text.append("about it: " + self._comes_when(row.bits[0].signal))
        parts += [self._list(title, rows, home, most=_FEW) for title, rows in (
            (EXPECTED, found.expected), (PARTLY, found.partly)) if rows]
        self._supposed |= names | {fact.partition("=")[0] for fact in before.split("; ")}
        self._add(len(self._parts), "\n".join(text), self._head(_if(come, found.taken)) + "".join(parts))

    def _asked_too(self, supposed: set):
        """Whether a row tells what comes of the rest the question names: "CEP B BKUP STRT" and
        "stops CEP B" do of CEP B, of a signal only its own row."""
        things = [self._ask.things(name)[0] for name in self._things if name not in supposed]
        devices = [_letters(thing.name) for thing in things if isinstance(thing, Device)]

        def asked(row) -> bool:
            said = [row.bits[0].text] * (row.value == 1) + [bit.text for bit in row.bits if bit.note == DOES]
            return bool(said) and row.bits[0].signal in things or any(
                name in _letters(text) for text in said for name in devices)
        return asked

    def compare(self, one: str, two: str) -> None:
        """Where the logic of two things differs: what is asked of them first."""
        card = self._ask.compared(one, two)
        behind = [group for group in card.groups if group.title.startswith(BEHIND)]
        same = [group for group in card.groups if group.title == SAME]
        differ = [group for group in card.groups if group.title not in (SAME, COMPARED, TAKEN) and group not in behind]
        part = self._head(card.title) + "".join(self._list(self._title(group), group.rows, card.sheet, group.more)
                                                for group in same + self._asked(differ))
        if behind:
            part += f'<p style="margin:5px 0 0 0">{muted(f"What stands behind them differs in {len(behind)} places.")}</p>'
        self._add(len(self._parts), 'compare "%s" "%s"\n%s' % (one, two, self._ask.text(card)), part)

    def _add(self, at: int, text: str, part: str) -> None:
        self._texts.insert(at, text)
        self._parts.insert(at, part)

    # ── as HTML ──
    @staticmethod
    def _head(title: str, *where) -> str:
        return (f'<p style="margin:8px 0 0 0"><b style="font-size:13px">{esc(title)}</b> &nbsp;'
                f'{muted(" · ".join(filter(None, where)))}</p>')

    @staticmethod
    def _title(group) -> str:
        how = group.how.replace(ANY_ONE, "any one line").replace(ALL_TOGETHER, "all lines together")
        return esc(group.title) + (" " + muted(how) if len(group.rows) > 1 else "")

    def _list(self, title: str, rows, home: str, more: int = 0, most: int = _ROWS) -> str:
        shown = rows if len(rows) <= most + 1 else rows[:most]
        lines = [f'<tr><td width="18" valign="top">{badge(row.value)}</td><td>'
                 f'{row_html(self._words.table, row, home, self._link, self._link, _NAME)}</td></tr>' for row in shown]
        more += len(rows) - len(shown)
        if more or not rows:
            left = f"{'and ' * bool(rows)}{more} more" if more else "nothing for certain that has a name"
            lines.append(f"<tr><td></td><td>{muted(left)}</td></tr>")
        return (f'<p style="margin:5px 0 0 0">{title}</p>'
                f'<table width="100%" cellspacing="0" cellpadding="1">{"".join(lines)}</table>')

    def _link(self, signal: int) -> str:
        return LINK_SCHEME + quote(self._words.table.signal(signal).ref, safe="")


def _letters(text: str) -> str:
    """Text to look for a device's name in, whole words: "M-BFP F-STP" holds "MBFP"."""
    return " %s " % re.sub(r"[^A-Z0-9 ]", "", text.upper())


def _is_a_level(row) -> bool:
    """Whether a row is one measurement and its limit."""
    return sum(bit.signal >= 0 for bit in row.bits) == 1 and any(bit.note == LIMIT for bit in row.bits)


def _if(given: list, taken: str) -> str:
    """"If CEP A, CEP B have stopped", "If CONDR HTWL LVL LO LO comes", "If CONDR HTWL LVL = -490 mm,
    read so by CONDR HTWL LVL A, B and C"."""
    if any(value not in ("1", *_LISTS) for _name, value in given):
        return "If " + taken.partition(": ")[2]
    said = [name for name, value in given if value == "1"]
    said = [", ".join(said) + (" come" if len(said) > 1 else " comes")] if said else []
    devices = [(name, value) for name, value in given if value in _LISTS]
    return "If " + " and ".join(said + ([logic_words.once(devices).removeprefix("Once ")] if devices else []))
