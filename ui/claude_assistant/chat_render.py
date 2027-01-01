"""ui/claude_assistant/chat_render.py — the answer's markdown, as Qt rich text.

Claude replies in markdown: headings, GitHub tables, bullet lists, bold, block
quotes. The chat pane used to print that source verbatim, so a table arrived as
a wall of pipes and every ``##`` was read as two hash characters. This module is
what turns it back into a document.

Written by hand rather than handed to ``QTextDocument.setMarkdown``. Two reasons:
Qt's reader drops block quotes entirely -- and citing the source document is the
one thing this app's answers must never lose -- and its output carries Qt's own
margins and sizes, which cannot be restyled without walking the document
afterwards. A small converter over the subset Claude actually emits costs less
than fighting that, and it lets document codes become clickable in the same pass.

What Qt's rich text cannot draw, round corners first of all, is painted under it by the
chat (ui/chat.py, ui/paper.py): chip() and grid() mark where. The colours are those of
the palette in use when an answer is written; the chat turns them when it changes.
"""
from __future__ import annotations

import html
import re
from dataclasses import dataclass

from ui import themes
from ui.claude_assistant import answer_check, citations
from ui.paper import chip, grid, muted, picture

# How large a heading is, by its level; those past the fourth are as the fourth.
_HEADINGS = {1: 20, 2: 18, 3: 16, 4: 15}

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
# An item of a list: its number, none for a bullet, and its text.
_ITEM_RE = re.compile(r"^\s*(?:[-*+]|(\d{1,9})[.)])\s+(.*)$")
_RULE_RE = re.compile(r"^\s*([-*_])(\s*\1){2,}\s*$")
_FENCE_RE = re.compile(r"^\s*```")
# A separator row under a table header: only dashes, colons and spaces.
_SEP_CELL_RE = re.compile(r"^:?-{2,}:?$")
# <br>, as it stands once the text is escaped.
_BR_RE = re.compile(r"\s*&lt;br\s*/?&gt;\s*", re.IGNORECASE)

# Link target of a citation (citations.href). Read back by the widget, which
# shows the page it names.
DOC_LINK_SCHEME = citations.SCHEME
# With no DB, and in a web answer, a document code is only text.
_NO_DB = citations.DocIndex()
# Web research answers carry their sources as markdown links or as bare URLs.
# Both become real anchors; the widget hands an http(s) target to the browser.
_MD_LINK_RE = re.compile(r"\[([^\]\n]{1,300})\]\((https?://[^)\s]+)\)")
_BARE_URL_RE = re.compile(r"(?<![\"'=(])\bhttps?://[^\s<>\"'`)\]]+")
# Punctuation that ends the sentence rather than the address.
_URL_TRAIL = ".,;:!?”’"


def is_web_link(href: str) -> bool:
    """True for a target that belongs in the system browser, not in this app."""
    return href.lower().startswith(("http://", "https://"))


def _esc(text: str) -> str:
    return html.escape(text, quote=False)


def _shorten_url(url: str, limit: int = 64) -> str:
    """A full URL is unreadable in running text; keep the ends, drop the middle."""
    if len(url) <= limit:
        return url
    head = limit - 26
    return url[:head] + "…" + url[-22:]


def _web_link_html(label: str, url: str) -> str:
    """A link out of the app, underlined as a browser does; a document's is not."""
    text = _esc(label.strip() or _shorten_url(url))
    return (f'<a href="{html.escape(url, quote=True)}" '
            f'style="color:{themes.now().accent};text-decoration:underline">{text}</a>')


def _inline(text: str, cites: citations.Reader, context: str = "") -> str:
    """One line with its citations as links. ``context`` is the whole of what the
    line belongs to, when the words a citation rests on may stand on another."""
    return _marks(*cites.read(text, context))


def _marks(text: str, cites: list) -> str:
    """Escape one line, then apply the inline marks.

    Order matters: escaping first means a ``<`` in the answer can never open a
    tag, and every mark added after it is ours. Only ``<br>`` is given its meaning
    back: a table cell has no other way to end a line. Code spans are pulled out
    before the emphasis passes so that ``**`` inside backticks stays literal, and
    web links before everything, so the emphasis passes cannot rewrite anything
    inside an ``href``. The citations were taken out before all of it
    (citations.read) and go back in last: an answer writes a document code in
    backticks far more often than bare, and it has to be a link there too.
    """
    spans: list[str] = []
    links: list[tuple[str, str]] = []

    def _stash(match: re.Match) -> str:
        spans.append(match.group(1))
        return f"\x00{len(spans) - 1}\x00"

    def _stash_md_link(match: re.Match) -> str:
        links.append((match.group(1), match.group(2).rstrip(_URL_TRAIL)))
        return f"\x01{len(links) - 1}\x01"

    def _stash_bare_url(match: re.Match) -> str:
        url = match.group(0).rstrip(_URL_TRAIL)
        tail = match.group(0)[len(url):]
        links.append(("", url))
        return f"\x01{len(links) - 1}\x01{tail}"

    out = re.sub(r"`([^`]+)`", _stash, text)
    out = _MD_LINK_RE.sub(_stash_md_link, out)
    out = _BARE_URL_RE.sub(_stash_bare_url, out)
    out = _BR_RE.sub("<br>", _esc(out))
    out = re.sub(r"\*\*(.+?)\*\*|__(.+?)__", lambda m: f"<b>{m[1] or m[2]}</b>", out)
    # Single ``*`` only when it is not part of a ``**`` pair and not mid-word,
    # so ``a*b`` and a stray asterisk are left alone.
    out = re.sub(r"(?<![\*\w])\*([^*\n]+?)\*(?!\*)", r"<i>\1</i>", out)

    for i, code in enumerate(spans):
        out = out.replace(f"\x00{i}\x00", chip(code, themes.now().ink2, themes.now().line2))
    for i, (label, url) in enumerate(links):
        out = out.replace(f"\x01{i}\x01", _web_link_html(label, url))
    for i, (shown, cite) in enumerate(cites):
        out = out.replace(f"\x02{i}\x02", _doc_link_html(shown, cite))
    return out


def _doc_link_html(shown: str, cite: citations.Cite | None) -> str:
    """A citation as a link to its page; one to no document of this DB as text."""
    if cite is None:
        return _esc(shown)
    return (f'<a href="{html.escape(citations.href(cite), quote=True)}" '
            f'style="color:{themes.now().accent};text-decoration:none">{_esc(shown)}</a>')


def _check_link(mark: dict, shown: str) -> str:
    """A figure or a tag the check marked, as a link to the page it was sought on: one not
    found there in amber, one only to compare by eye in the text's own colour, for it is
    most often right. shown is HTML already."""
    c = themes.now()
    look = (f"color:{c.ink2}" if answer_check.faint(mark)
            else f"color:{c.amber};background:{c.amber_bg};font-weight:600")
    return (f'<a href="{html.escape(mark["href"], quote=True)}" '
            f'title="{html.escape(answer_check.why(mark), quote=True)}" '
            f'style="{look};text-decoration:underline">{shown}</a>')


def check_html(checked: dict | None) -> str:
    """The line under an answer that says what of it was found on the pages it
    cites. It never says "correct": a figure on the page may still be misread."""
    if not checked:
        return ""
    c = themes.now()
    ok, nopage, marks = checked["ok"], checked["nopage"], checked["marks"]
    lost = [m for m in marks if m["why"] == "missing"]
    tags = [m for m in marks if m["why"] == "tag"]
    faint = sum(answer_check.faint(m) for m in marks)

    def listed(found: list) -> str:
        first = list({m["text"]: m for m in found}.values())
        return ", ".join(_check_link(m, _esc(m["text"])) for m in first[:6]) + (
            f" and {len(first) - 6} more" if len(first) > 6 else "")

    parts = []
    if lost:
        parts.append(f'<span style="color:{c.amber}">not found on the page cited: </span>' + listed(lost))
    if tags:
        parts.append(f'<span style="color:{c.amber}">tag not in the index: </span>' + listed(tags))
    if ok:
        parts.append(f"{ok} figure{'s' if ok > 1 else ''} found on the pages cited")
    if faint:
        parts.append(f"{faint} underlined to compare by eye")
    if nopage:
        parts.append(f"{nopage} with no page to check")
    sign = ("warning", "amber") if lost or tags else ("check", "green") if ok else ("search", "3")
    return note_html(" · ".join(parts), "3", *sign)


def _link_doc_codes(text: str, index: citations.DocIndex) -> str:
    """The document codes in a code block as links -- the ones this DB holds."""
    return citations.CODE_RE.sub(
        lambda m: _doc_link_html(m.group(1), citations.Cite(m.group(1)))
        if index.find(m.group(1)) else m.group(0), text)


def _split_row(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def _is_separator(cells: list[str]) -> bool:
    return bool(cells) and all(_SEP_CELL_RE.match(c) for c in cells)


def tables(md: str) -> list[list[list[str]]]:
    """The pipe tables of an answer, each as its rows of cells, the head first."""
    found, block = [], []
    for line in [*md.splitlines(), ""]:
        if line.lstrip().startswith("|"):
            block.append(_split_row(line))
        elif block:
            found.append([cells for cells in block if not _is_separator(cells)])
            block = []
    return [rows for rows in found if len(rows) > 1]


def _render_table(rows: list[str], reader: citations.Reader) -> str:
    """A pipe table as a table.

    The header row is whatever precedes the ``|---|`` separator; a table without
    one is rendered as all body, which is what a reader would take it for.
    """
    # A row's citations are read before it is split: the page and the revision of
    # a document often stand in cells of their own, and so do the words that say
    # what to look for there.
    read = [reader.read(r) for r in rows]
    parsed = [_split_row(text) for text, _cites in read]
    cites = [c for _text, c in read]
    head: list[str] = []
    if len(parsed) >= 2 and _is_separator(parsed[1]):
        head, body, head_cites, cites = parsed[0], parsed[2:], cites[0], cites[2:]
    else:
        kept = [i for i, r in enumerate(parsed) if not _is_separator(r)]
        body, cites, head_cites = [parsed[i] for i in kept], [cites[i] for i in kept], []
    if not head and not body:
        return ""
    page_col = citations.page_column(head)
    if page_col >= 0:
        cites = [_on_page(c, row[page_col]) if page_col < len(row) else c
                 for c, row in zip(cites, body)]

    # Every cell states its colour. Qt inherits the character format from
    # whatever precedes the insertion point, so a cell that leaves colour unset
    # comes out tinted by the block above it.
    c = themes.now()
    lines = []
    if head:
        lines.append("".join(f'<td style="color:{c.ink2};font-weight:600">{_marks(cell, head_cites)}</td>' for cell in head))
    for i, row in enumerate(body):
        under = f";border-bottom:1px solid {c.line2}" if i < len(body) - 1 else ""
        lines.append("".join(f'<td style="color:{c.ink}{under}">{_marks(cell, cites[i])}</td>' for cell in row))
    return grid("".join(f"<tr>{line}</tr>" for line in lines), c.soft if head else "")


def _on_page(cites: list, cell: str) -> list:
    """A row's citations, those with no page of their own on the one its Page
    column names."""
    m = re.search(r"\d{1,5}", cell)
    if not m:
        return cites
    return [(shown, c._replace(page=int(m.group(0))) if c and not c.page else c)
            for shown, c in cites]


def _render_quote(lines: list[str], cites: citations.Reader) -> str:
    """A block quote, a coloured rule at its left.

    Answers use quotes to name the document they rest on, so this is the most
    load-bearing block on the page after the tables.
    """
    c, whole = themes.now(), "\n".join(lines)
    body = "<br>".join(_inline(ln, cites, whole) for ln in lines)
    return (f'<table width="100%" cellspacing="0" cellpadding="0"><tr><td width="3" bgcolor="{c.accent}"></td>'
            f'<td style="color:{c.ink2};padding:4px 12px">{body}</td></tr></table>')


def _rule_html() -> str:
    """A thematic break, drawn as an actual hairline.

    Qt gives a table row at least one line of text height, so ``height="1"`` on
    the cell paints a 16px band, and ``<hr>`` reserves 28px. A one-pixel font
    inside the cell is what collapses the row to the rule itself.
    """
    return (f'<table width="100%" cellspacing="0" cellpadding="0"><tr><td bgcolor="{themes.now().line}">'
            '<span style="font-size:1px">&nbsp;</span></td></tr></table>')


def _render_code_block(lines: list[str],
                       index: citations.DocIndex = _NO_DB) -> str:
    """A fenced block, with its document codes still clickable.

    The fenced blocks in these answers are the SQL that produced them, and the
    code in a ``WHERE doc_number = ...`` names a file like any other citation
    does. Linking runs after the spaces become ``&nbsp;`` -- the other way round
    would substitute inside the anchor's own attributes and break the tag.
    """
    c = themes.now()
    body = "<br>".join(_esc(ln).replace(" ", "&nbsp;") for ln in lines)
    body = _link_doc_codes(body, index)
    return grid('<tr><td><span style="font-family:Consolas,monospace;font-size:14px;'
                f'color:{c.ink2}">{body}</span></td></tr>', c.line2)


def _indent(line: str) -> int:
    line = line.expandtabs(4)
    return len(line) - len(line.lstrip())


def _list_end(lines: list[str], i: int) -> int:
    """The line after the list that begins at line ``i``. A blank line ends a list
    only when neither an item nor text indented under one comes after it."""
    end = i
    while i < len(lines):
        line = lines[i]
        if _FENCE_RE.match(line) or _RULE_RE.match(line) or line.lstrip().startswith("|"):
            break
        i += 1
        if not line.strip():
            continue
        if not _ITEM_RE.match(line) and _indent(line) < 2:
            break
        end = i
    return end


@dataclass
class _Level:
    """A list that is open in the HTML being written."""
    indent: int
    tag: str
    alike: int | None   # the number written at every item so far, while it is the same
    shown: int          # the number its last item shows


def _render_list(lines: list[str], cites: citations.Reader) -> str:
    """A list with its sub-lists and the text under its items.

    Qt renders ``<ul>``/``<ol>`` but ignores CSS list nesting, so a sub-list is a
    list opened within the list, where an item is indented two spaces or more past
    the one above it.

    An item shows the number it was written with, for the steps of a procedure are
    spoken of by number. Qt counts an ``<ol>`` by itself, so where the written
    number is not the next one the list is closed and opened anew at it. So is a
    list that a table or a paragraph cuts in two, which comes here in parts. Only
    one written ``1. 1. 1.`` is counted, as every reader of markdown counts it.
    """
    ink = themes.now().ink
    out: list[str] = []
    levels: list[_Level] = []

    def begin(indent: int, tag: str, number: int) -> None:
        start = f' start="{number}"' if number != 1 else ""
        out.append(f'<{tag}{start} style="margin:4px 0 6px 0">')
        levels.append(_Level(indent, tag, number, number - 1))

    def close() -> None:
        out.append(f"</{levels.pop().tag}>")

    i = 0
    while i < len(lines):
        line = lines[i]
        i += 1
        if not line.strip():
            continue
        item, indent = _ITEM_RE.match(line), _indent(line)
        text = [item.group(2) if item else line.strip()]
        while i < len(lines) and lines[i].strip() and not _ITEM_RE.match(lines[i]):
            text.append(lines[i].strip())
            i += 1
        # Qt leaves an item with nothing in it out, and out of the count.
        body = "<br>".join(_inline(t, cites) for t in text if t) or "&nbsp;"
        gap = 7 if i >= len(lines) or not lines[i].strip() else 2

        if not item:                # one more paragraph of the item it is indented under
            while len(levels) > 1 and indent < levels[-1].indent + 2:
                close()
            out.append(f'<p style="color:{ink};margin:0 0 {gap}px 0;line-height:130%">{body}</p>')
            continue

        # A bullet goes as a list written 1. 1. 1.: always the next one.
        tag, number = ("ol", int(item.group(1))) if item.group(1) else ("ul", 1)
        while len(levels) > 1 and indent < levels[-2].indent + 2:
            close()
        if not levels and indent >= 2:
            begin(0, tag, 1)        # what it stands under came before this list
        level = levels[-1] if levels else None
        if level is None or (indent >= level.indent + 2 and len(levels) < 4):
            begin(indent, tag, number)
        else:
            if tag == level.tag and number == level.alike:
                number = level.shown + 1
            else:
                level.alike = None
            if tag != level.tag or number != level.shown + 1:
                close()
                begin(level.indent, tag, number)
        levels[-1].shown = number
        out.append(f'<li style="margin-bottom:{gap}px;color:{ink};line-height:130%">{body}</li>')

    while levels:
        close()
    return "".join(out)


def markdown_to_html(md: str, index: citations.DocIndex = _NO_DB,
                     code_block=None, checked: dict | None = None) -> str:
    """Markdown as Claude writes it → HTML as Qt renders it.

    Block-level, one pass, no lookahead beyond the block being read. Anything the
    converter does not recognise falls through to a paragraph, so an unsupported
    construct degrades to readable text instead of disappearing.

    ``code_block``, if given, is offered each fenced block's lines first and may
    return HTML to show instead -- how a logic tree becomes a drawn sheet
    without this module having to know about Qt. Returning None keeps the
    block as text.

    ``checked`` is what answer_check.check() found of this answer: its marks are
    drawn where they stand and the line that sums it up comes last.
    """
    ink = themes.now().ink
    lines = answer_check.mark(md or "", checked).replace("\r\n", "\n").split("\n")
    cites = citations.Reader(index)
    parts: list[str] = []
    i = 0

    while i < len(lines):
        line = lines[i]

        if _FENCE_RE.match(line):
            i += 1
            block: list[str] = []
            while i < len(lines) and not _FENCE_RE.match(lines[i]):
                block.append(lines[i])
                i += 1
            i += 1  # closing fence, or the end of the text
            drawn = code_block(block) if code_block is not None else None
            parts.append(drawn or _render_code_block(block, index))
            continue

        if line.lstrip().startswith("|"):
            block = []
            while i < len(lines) and lines[i].lstrip().startswith("|"):
                block.append(lines[i])
                i += 1
            parts.append(_render_table(block, cites))
            continue

        if line.startswith(">"):
            block = []
            while i < len(lines) and lines[i].startswith(">"):
                block.append(lines[i].lstrip(">").strip())
                i += 1
            parts.append(_render_quote(block, cites))
            continue

        if _RULE_RE.match(line):
            parts.append(_rule_html())
            i += 1
            continue

        heading = _HEADING_RE.match(line)
        if heading:
            size = _HEADINGS.get(len(heading.group(1)), _HEADINGS[4])
            parts.append(f'<p style="font-size:{size}px;color:{ink};font-weight:600;margin:16px 0 6px 0">'
                         f"{_inline(heading.group(2), cites)}</p>")
            i += 1
            continue

        if _ITEM_RE.match(line):
            end = _list_end(lines, i)
            parts.append(_render_list(lines[i:end], cites))
            i = end
            continue

        if line.strip():
            parts.append(
                f'<p style="color:{ink};margin:6px 0;line-height:130%">'
                f"{_inline(line, cites)}</p>"
            )
        i += 1

    body = "".join(parts)
    if checked:
        marks = checked["marks"]
        body = citations.MARK_RE.sub(
            lambda m: _check_link(marks[int(m.group(1))], m.group(2)), body)
    return body + check_html(checked)


# A link whose target is still being written: "](", then anything but the closing
# bracket, which may stand inside the quoted words of a citation.
_HALF_LINK_RE = re.compile(r'\]\((?:[^()"\n]|"[^"\n]*"?)*$')


def half_written(md: str) -> str:
    """Markdown that ends wherever the writing has got to, made fit to show: a link
    by its label until its target is whole, bold and code closed, a table row once
    it is complete and a table from its second line."""
    lines = md.split("\n")
    if sum(1 for ln in lines if _FENCE_RE.match(ln)) % 2:
        return md                                   # inside a code block: as it is
    last = lines.pop()
    if last.lstrip().startswith("|"):
        if lines and lines[-1].lstrip().startswith("|") and not (
                len(lines) > 1 and lines[-2].lstrip().startswith("|")):
            lines.pop()                             # the head alone is no table yet
        return "\n".join(lines)
    link = _HALF_LINK_RE.search(last)
    if link:
        at = last.rfind("[", 0, link.start())
        last = last[:max(at, 0)] + last[at + 1:link.start()]
    for mark in ("`", "**"):
        if last.count(mark) % 2:
            last = last[:-len(mark)] if last.endswith(mark) else last.rstrip("*") + mark
    return "\n".join([*lines, last])


def note_html(text: str, ink: str = "3", sign: str = "", sign_ink: str = "") -> str:
    """A line of the app's own in small letters: about an answer, or between two. text is HTML;
    ink is 2 or 3, or green, amber, red, and sign a picture before it, in an ink of its own."""
    def colour(name: str) -> str:
        return getattr(themes.now(), {"2": "ink2", "3": "ink3"}.get(name, name))

    drawn = picture(sign, colour(sign_ink or ink), 15) + "&nbsp; " if sign else ""
    return f'<p style="color:{colour(ink)};font-size:13px;margin:6px 0 2px 0">{drawn}{text}</p>'


def worked_html(counts: dict[str, int], seconds: float = 0, copy: str = "") -> str:
    """At the top right of an answer, what it took: "✓ 33 lookups in 1:12", and a picture that
    copies it, a link to `copy`."""
    c, total = themes.now(), sum(counts.values())
    if set(counts) <= {"Bash", "Read", "Write", "Edit"}:
        label = f"{total} lookup{'' if total == 1 else 's'}"
    else:
        label = " · ".join(f"{name} ×{n}" if n > 1 else name for name, n in counts.items())
    label = " in ".join([*([label] if counts else []), *([clock(seconds)] if seconds else [])])
    link = f'&nbsp;&nbsp;&nbsp;<a href="{copy}" title="Copy this answer">{picture("copy", c.ink3, 17)}</a>' if copy else ""
    return (f'<table style="float:right" cellspacing="0" cellpadding="0"><tr><td style="font-size:13px;padding-left:16px">'
            f'{picture("check", c.accent, 15)}&nbsp; {muted(label)}{link}</td></tr></table>')


def clock(seconds: float) -> str:
    return f"{int(seconds) // 60}:{int(seconds) % 60:02d}"


def step_html(text: str) -> str:
    """One thing being looked up, shown while the answer is made."""
    c = themes.now()
    return f'<p style="color:{c.ink3};font-size:13px;margin:3px 0 0 0">{picture("search", c.ink3, 14)}&nbsp; {_esc(text)}</p>'
