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

Qt's rich text is a subset of HTML 4: no flexbox, no border-radius, no
box-shadow. Anything that looks like a padded, tinted block here is a one-row
table with a coloured cell for the left rule -- that is the only way Qt draws it.
"""
from __future__ import annotations

import html
import re
from dataclasses import dataclass

from ui.claude_assistant import answer_check, citations

# Body text and the greys around it. Kept next to the palette the chat pane is
# styled with (#f8fafc ground, #1e293b text) so the two cannot drift apart.
_TEXT = "#1e293b"
_STRONG = "#0f172a"
_QUOTE_BG = "#eef4fb"
_QUOTE_RULE = "#7c9fc4"
_QUOTE_TEXT = "#334155"
_TABLE_BORDER = "#dbe4ee"
_TABLE_HEAD_BG = "#eef4fb"
_TABLE_ROW_BG = "#ffffff"
_TABLE_ALT_BG = "#f8fafc"
_CODE_BG = "#eef2f7"
_CODE_TEXT = "#9d174d"
_USER_BG = "#eef2ff"
_USER_RULE = "#6366f1"
_USER_TEXT = "#3730a3"
_TOOL_BG = "#f4f1ea"
_TOOL_TEXT = "#8a6d3b"
# The orange of a cited document, deep enough to clear 4.5:1 on this white page.
_DOC_LINK = "#c2410c"
# A link out to the web is a different kind of thing from a document in this
# plant's database, so it does not borrow the orange: blue and underlined, the
# way a browser draws one.
_WEB_LINK = "#2563eb"

# Heading level → (size, colour). Levels past 4 fall back to the smallest.
_HEADINGS = {
    1: ("18px", _STRONG),
    2: ("16px", _STRONG),
    3: ("14px", "#1e3a5f"),
    4: ("13px", "#334155"),
}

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
# A figure not found on the page it cites, and one only to compare by eye: this is
# the text's own colour with a line under it, for it is most often right.
_DOUBT = "#b45309"
_DOUBT_BG = "#fef3c7"
_FAINT = "#475569"
_QUIET = "#64748b"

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
    text = _esc(label.strip() or _shorten_url(url))
    return (f'<a href="{html.escape(url, quote=True)}" '
            f'style="color:{_WEB_LINK};text-decoration:underline">{text}</a>')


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
    out = re.sub(r"\*\*(.+?)\*\*", rf'<b style="color:{_STRONG}">\1</b>', out)
    out = re.sub(r"__(.+?)__", rf'<b style="color:{_STRONG}">\1</b>', out)
    # Single ``*`` only when it is not part of a ``**`` pair and not mid-word,
    # so ``a*b`` and a stray asterisk are left alone.
    out = re.sub(r"(?<![\*\w])\*([^*\n]+?)\*(?!\*)", r"<i>\1</i>", out)

    for i, code in enumerate(spans):
        out = out.replace(
            f"\x00{i}\x00",
            f'<span style="background:{_CODE_BG};color:{_CODE_TEXT}">'
            f"&nbsp;{_esc(code)}&nbsp;</span>",
        )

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
            f'style="color:{_DOC_LINK};text-decoration:none">{_esc(shown)}</a>')


def _check_link(mark: dict, shown: str) -> str:
    """A figure or a tag the check marked, as a link to the page it was sought on.
    shown is HTML already."""
    look = (f"color:{_FAINT}" if answer_check.faint(mark)
            else f"color:{_DOUBT};background:{_DOUBT_BG};font-weight:600")
    return (f'<a href="{html.escape(mark["href"], quote=True)}" '
            f'title="{html.escape(answer_check.why(mark), quote=True)}" '
            f'style="{look};text-decoration:underline">{shown}</a>')


def check_html(checked: dict | None) -> str:
    """The line under an answer that says what of it was found on the pages it
    cites. It never says "correct": a figure on the page may still be misread."""
    if not checked:
        return ""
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
        parts.append(f'<span style="color:{_DOUBT}">not found on the page cited: </span>'
                     + listed(lost))
    if tags:
        parts.append(f'<span style="color:{_DOUBT}">tag not in the index: </span>' + listed(tags))
    if ok:
        parts.append(f"{ok} figure{'s' if ok > 1 else ''} found on the pages cited")
    if faint:
        parts.append(f"{faint} underlined to compare by eye")
    if nopage:
        parts.append(f"{nopage} with no page to check")
    sign = "⚠" if lost or tags else "✓" if ok else "·"
    return (f'<p style="color:{_QUIET};font-size:11px;margin:8px 0 0 0">{sign} '
            + " · ".join(parts) + "</p>")


def _link_doc_codes(text: str, index: citations.DocIndex) -> str:
    """The document codes in a code block as links -- the ones this DB holds."""
    return citations.CODE_RE.sub(
        lambda m: _doc_link_html(m.group(1), citations.Cite(m.group(1)))
        if index.find(m.group(1)) else m.group(0), text)


def _split_row(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def _is_separator(cells: list[str]) -> bool:
    return bool(cells) and all(_SEP_CELL_RE.match(c) for c in cells)


def _render_table(rows: list[str], reader: citations.Reader) -> str:
    """A pipe table as a real bordered table.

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

    # Not 100%: Qt rounds the columns up, and the one pixel too many puts a
    # scroll bar under the whole chat.
    out = [
        f'<table width="99.8%" cellspacing="0" cellpadding="7" '
        f'style="border:1px solid {_TABLE_BORDER}">'
    ]
    # Every cell states its colour. Qt inherits the character format from
    # whatever precedes the insertion point, so a cell that leaves colour unset
    # comes out tinted by the block above it.
    if head:
        out.append(f'<tr bgcolor="{_TABLE_HEAD_BG}">')
        out += [
            f'<td style="border-bottom:1px solid {_TABLE_BORDER};color:{_STRONG}">'
            f"<b>{_marks(c, head_cites)}</b></td>"
            for c in head
        ]
        out.append("</tr>")
    for i, row in enumerate(body):
        out.append(f'<tr bgcolor="{_TABLE_ALT_BG if i % 2 else _TABLE_ROW_BG}">')
        out += [
            f'<td style="border-bottom:1px solid {_TABLE_BORDER};color:{_TEXT}">'
            f"{_marks(c, cites[i])}</td>"
            for c in row
        ]
        out.append("</tr>")
    out.append("</table>")
    return "".join(out)


def _on_page(cites: list, cell: str) -> list:
    """A row's citations, those with no page of their own on the one its Page
    column names."""
    m = re.search(r"\d{1,5}", cell)
    if not m:
        return cites
    return [(shown, c._replace(page=int(m.group(0))) if c and not c.page else c)
            for shown, c in cites]


def _render_quote(lines: list[str], cites: citations.Reader) -> str:
    """A block quote as a tinted panel with a coloured left rule.

    Answers use quotes to name the document they rest on, so this is the most
    load-bearing block on the page after the tables.
    """
    whole = "\n".join(lines)
    body = "<br>".join(_inline(ln, cites, whole) for ln in lines)
    return (
        f'<table width="100%" cellspacing="0" cellpadding="8" '
        f'bgcolor="{_QUOTE_BG}"><tr>'
        f'<td width="3" bgcolor="{_QUOTE_RULE}"></td>'
        f'<td style="color:{_QUOTE_TEXT};font-size:12px">{body}</td>'
        f"</tr></table>"
    )


def _rule_html() -> str:
    """A thematic break, drawn as an actual hairline.

    Qt gives a table row at least one line of text height, so ``height="1"`` on
    the cell paints a 16px band, and ``<hr>`` reserves 28px. A one-pixel font
    inside the cell is what collapses the row to the rule itself.
    """
    return (
        f'<table width="100%" cellspacing="0" cellpadding="0">'
        f'<tr><td bgcolor="{_TABLE_BORDER}">'
        f'<span style="font-size:1px">&nbsp;</span></td></tr></table>'
    )


def _render_code_block(lines: list[str],
                       index: citations.DocIndex = _NO_DB) -> str:
    """A fenced block, with its document codes still clickable.

    The fenced blocks in these answers are the SQL that produced them, and the
    code in a ``WHERE doc_number = ...`` names a file like any other citation
    does. Linking runs after the spaces become ``&nbsp;`` -- the other way round
    would substitute inside the anchor's own attributes and break the tag.
    """
    body = "<br>".join(_esc(ln).replace(" ", "&nbsp;") for ln in lines)
    body = _link_doc_codes(body, index)
    return (
        f'<table width="100%" cellspacing="0" cellpadding="8" '
        f'bgcolor="{_CODE_BG}"><tr><td>'
        f'<span style="font-family:Consolas,monospace;font-size:11px;'
        f'color:{_CODE_TEXT}">{body}</span></td></tr></table>'
    )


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
        gap = 6 if i < len(lines) and not lines[i].strip() else 3

        if not item:                # one more paragraph of the item it is indented under
            while len(levels) > 1 and indent < levels[-1].indent + 2:
                close()
            out.append(f'<p style="color:{_TEXT};margin:0 0 {gap}px 0">{body}</p>')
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
        out.append(f'<li style="margin-bottom:{gap}px;color:{_TEXT}">{body}</li>')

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
    return HTML to show instead -- how a logic tree becomes a drawn circuit
    without this module having to know about Qt. Returning None keeps the
    block as text.

    ``checked`` is what answer_check.check() found of this answer: its marks are
    drawn where they stand and the line that sums it up comes last.
    """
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
            size, color = _HEADINGS.get(len(heading.group(1)), _HEADINGS[4])
            parts.append(
                f'<p style="font-size:{size};color:{color};font-weight:700;'
                f'margin:15px 0 5px 0">{_inline(heading.group(2), cites)}</p>'
            )
            i += 1
            continue

        if _ITEM_RE.match(line):
            end = _list_end(lines, i)
            parts.append(_render_list(lines[i:end], cites))
            i = end
            continue

        if line.strip():
            parts.append(
                f'<p style="color:{_TEXT};margin:6px 0;line-height:145%">'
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


def user_turn_html(message: str, attached=()) -> str:
    """The question, as a tinted block that reads as the start of a turn.

    A question and its answer used to run together in one column of text; giving
    the question a block of its own is what makes a scrolled-back conversation
    separable into turns. Files attached to it are named on a line beneath.
    """
    files = ""
    if attached:
        files = (f'<br><span style="color:{_USER_RULE};font-size:11px">'
                 f'📎 {_esc(" · ".join(attached))}</span>')
    return (
        f'<table width="100%" cellspacing="0" cellpadding="9" '
        f'bgcolor="{_USER_BG}"><tr>'
        f'<td width="3" bgcolor="{_USER_RULE}"></td>'
        f'<td style="color:{_USER_TEXT};font-size:13px">{_esc(message)}{files}</td>'
        f"</tr></table>"
    )


def tool_chip_html(counts: dict[str, int], seconds: float = 0) -> str:
    """One chip for the whole answer's tool use, e.g. ``⚙ 8 lookups · 1:23``.

    Tool events used to be appended into the answer's own paragraph as they
    arrived, which put ``⚙ Bash`` eight times in front of the first word. The
    work is worth reporting; interleaving it with the prose is not.
    """
    if not counts:
        return ""
    total = sum(counts.values())
    if set(counts) <= {"Bash", "Read", "Write", "Edit"}:
        label = f"{total} lookup{'' if total == 1 else 's'}"
    else:
        label = " · ".join(
            f"{name} ×{n}" if n > 1 else name for name, n in counts.items()
        )
    if seconds:
        label += f" · {clock(seconds)}"
    return (
        f'<table cellspacing="0" cellpadding="4" bgcolor="{_TOOL_BG}"><tr><td>'
        f'<span style="color:{_TOOL_TEXT};font-size:11px">'
        f"&nbsp;⚙ {_esc(label)}&nbsp;</span></td></tr></table>"
    )


def clock(seconds: float) -> str:
    return f"{int(seconds) // 60}:{int(seconds) % 60:02d}"


def step_html(text: str) -> str:
    """One thing being looked up, shown while the answer is made."""
    return f'<span style="color:{_TOOL_TEXT};font-size:11px">⚙ {_esc(text)}</span>'


def spacer_html(px: int = 12) -> str:
    """Vertical gap between turns.

    Qt ignores a margin on an empty paragraph, and gives a table row a full line
    of text height whatever ``height`` says, so the gap is set by the font size
    of the single space inside it.
    """
    return (
        f'<table width="100%" cellspacing="0" cellpadding="0">'
        f'<tr><td><span style="font-size:{max(1, px)}px">&nbsp;</span>'
        f"</td></tr></table>"
    )
