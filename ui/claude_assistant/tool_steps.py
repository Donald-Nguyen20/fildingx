"""ui/claude_assistant/tool_steps.py -- what a tool call is doing, in a few words.

While an answer is worked on, the chat used to show one "Bash" per lookup. The
command itself says what is being looked up; this reads it back as "Reading
GEN-30055, page 21" or "Searching the documents for “lube oil”". It reads only
what the app's own commands look like and says something general about the rest:
a wrong guess would be worse than "Querying the database".

What the agent says between two lookups ("Let me read the page itself") is part
of the same progress, and answer() leaves it out once the answer is there.

Qt-free: a tool's name and arguments in, a line of text out.
"""
from __future__ import annotations

import os
import re

from ui.claude_assistant import citations

_MAX = 110
_MATCH = re.compile(r"\bMATCH\s+'((?:[^']|'')*)'", re.I)
_TAG = re.compile(r"\btag_norm\s*(?:=|GLOB|LIKE)\s*'([^']+)'", re.I)
_TAGS_IN = re.compile(r"\btag_norm\s+IN\s*\(\s*'([^']+)'", re.I)
_NAME = re.compile(r"\b(?:name|path)\s+LIKE\s+'%?([^'%]+)%?'", re.I)
_SYSTEM = re.compile(r"\bsystem_code\s*=\s*'([^']+)'", re.I)
_FILE_ID = re.compile(r"\b(?:f\.id|file_id|(?<![\w.])id)\s*=\s*(\d+)", re.I)
_FROM = re.compile(r"\bpage_end\s*>=\s*(\d+)", re.I)
_TO = re.compile(r"\bpage_start\s*<=\s*(\d+)", re.I)
_ON = re.compile(r"\bpage(?:_start)?\s*=\s*(\d+)", re.I)
_BETWEEN = re.compile(r"\bpage(?:_start)?\s+BETWEEN\s+(\d+)\s+AND\s+(\d+)", re.I)
_PICTURE = re.compile(r"f(\d+)_p(\d+)(?:_.*)?\.png$", re.I)     # as page_image names it
_QUOTED = re.compile(r'"([^"]*)"|\'([^\']*)\'|(\S+)')


def _short(text: str, limit: int = _MAX) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _words(fts: str) -> str:
    """An FTS query as the words it looks for."""
    text = re.sub(r"\b(?:AND|OR|NOT|NEAR(?:/\d+)?)\b", " ", fts.replace("''", "'"))
    words = re.sub(r'[*"()^:{}+\\-]+', " ", text).split()
    return _short(" ".join(dict.fromkeys(words)), 60)


def _pages(sql: str) -> str:
    m = _BETWEEN.search(sql)
    first, last = (m.group(1), m.group(2)) if m else ("", "")
    if not first:
        a, b, on = _FROM.search(sql), _TO.search(sql), _ON.search(sql)
        first = a.group(1) if a else on.group(1) if on else ""
        last = b.group(1) if b and a else first
    if not first:
        return ""
    return f", page {first}" if first == last else f", pages {first}–{last}"


def _document(text: str, index: citations.DocIndex | None) -> str:
    """The document a command names, by its number or its file's id."""
    found = citations.codes(text)
    if found:
        return citations.short_name(found[0])
    m = _FILE_ID.search(text)
    f = index.by_id(int(m.group(1))) if index and m else None
    if f is None:
        return ""
    named = citations.codes(f.name.upper())
    return citations.short_name(named[0]) if named else _short(os.path.splitext(f.name)[0], 50)


def _query(sql: str, index) -> str:
    doc, match = _document(sql, index), _MATCH.search(sql)
    words = _words(match.group(1)) if match else ""
    if doc:
        return (f"Searching {doc} for “{words}”" if words
                else f"Checking the revisions of {doc}" if "doc_revisions dr" in sql
                else f"Reading {doc}{_pages(sql)}")
    if words:
        return f"Searching the documents for “{words}”"
    tag = _TAG.search(sql) or _TAGS_IN.search(sql)
    if tag:
        return f"Looking up {tag.group(1).rstrip('*%')}"
    name, system = _NAME.search(sql), _SYSTEM.search(sql)
    if name:
        return f"Finding documents named “{_short(name.group(1), 50)}”"
    if system:
        return f"Finding documents of system {system.group(1)}"
    return "Querying the database"


def _args(command: str) -> list[str]:
    return [next(g for g in m.groups() if g is not None) for m in _QUOTED.finditer(command)]


def _after(args: list[str], *names: str) -> list[str]:
    """The arguments behind the first one that names one of the app's helpers."""
    for i, a in enumerate(args):
        if any(a.endswith(n) for n in names):
            return args[i + 1:]
    return []


def _bash(command: str, index, said: str = "") -> str:
    if "db_query" in command or "--db-query" in command:
        return _query(command, index)
    if "logic_query" in command or "--logic-query" in command:
        rest = _after(_args(command), "logic_query.py", "--logic-query")
        if len(rest) >= 3:
            if os.path.isdir(rest[2]):          # the folder last: logic_query takes it both ways
                rest = [rest[0], rest[2], rest[1], *rest[3:]]
            signal = rest[2].split("|")
            if rest[0] == "find":
                return f"Finding the DCS signal “{_short(rest[2], 60)}”"
            if rest[0] == "whatif":
                return f"Working out what follows from “{_short(rest[2], 80)}”"
            if rest[0] == "compare" and len(rest) > 3:
                return f"Comparing the logic of “{_short(rest[2], 50)}” and “{_short(rest[3], 50)}”"
            if rest[0] == "uses":
                return ("Reading what “%s” does in the DCS" % _short(rest[2], 60)
                        if len(signal) < 2
                        else f"Reading what a signal of sheet {signal[1]} does in the DCS")
            return ("Reading the DCS logic of “%s”" % _short(rest[2], 60) if len(signal) < 2
                    else f"Reading the DCS logic, sheet {signal[1]}")
        return "Reading the DCS logic"
    if "logic_image" in command or "--logic-image" in command:
        rest = _after(_args(command), "logic_image.py", "--logic-image")
        return ("Drawing the DCS logic of “%s”" % _short(rest[1], 60)
                if len(rest) >= 2 and rest[0] != "--outline" and "|" not in rest[1]
                else "Drawing the logic")
    if "logic_run" in command or "--logic-run" in command:
        rest = _after(_args(command), "logic_run.py", "--logic-run")
        return (f"Reading the settings of {_short(rest[2], 60)}" if len(rest) > 2 and rest[1] == "--block"
                else "Running the case on the DCS logic")
    if "page_image" in command or "--page-image" in command:
        rest = _after(_args(command), "page_image.py", "--page-image")
        if len(rest) >= 3:
            page = f", page {rest[2]}" if rest[2].isdigit() else ""
            doc = (os.path.basename(rest[1]) if rest[0] == "--file"
                   else _document(f"id={rest[1]}" if rest[1].isdigit() else rest[1], index))
            return f"Looking at {_short(doc, 60) or 'a page'}{page}"
        return "Looking at a page"
    if "tag_card" in command or "--tag-card" in command:
        rest = _after(_args(command), "tag_card.py", "--tag-card")
        return (f"Reading the settings and supply of {rest[1]}" if len(rest) >= 2
                else "Reading an equipment card")
    if "work_script" in command or "--work-script" in command:
        return "Making the file"
    if "file_pages" in command or "--file-pages" in command:
        return "Looking at how the file came out"
    return said or "Running " + _short(command, 80)


_REMARK_MAX = 500
_STRUCTURE = re.compile(r"^\s*(?:\||#|```|>|[-*+] |\d+[.)] )", re.M)


def answer(blocks: list[str], finished: bool) -> str:
    """The answer from the pieces written between the lookups: the last one, and
    the earlier ones that are more than a remark -- a table, a list, a quote, a
    long paragraph, or no shorter than the last. finished is False when a lookup
    came after the last piece: then there is no answer yet and all of it stays."""
    if finished and blocks:
        limit = min(len(blocks[-1]), _REMARK_MAX)
        blocks = [b for b in blocks[:-1] if len(b) >= limit or _STRUCTURE.search(b)] + blocks[-1:]
    return "\n\n".join(b.strip("\n") for b in blocks)


def describe(name: str, args: dict, index: citations.DocIndex | None = None) -> str:
    """One line for one tool call."""
    args = args if isinstance(args, dict) else {}
    if name == "Bash":
        # For a command that is none of the app's, the agent's own few words.
        return _bash(str(args.get("command") or ""), index,
                     _short(str(args.get("description") or ""), 80))
    if name == "Read":
        path = str(args.get("file_path") or "")
        # The pictures page_image makes and results parked by Claude Code have
        # names of their own that say nothing to a reader.
        if "tool-results" in path:
            return "Reading a long result"
        m = _PICTURE.match(os.path.basename(path))
        if m:
            doc = _document("id=" + m.group(1), index)
            return f"Looking at {doc or 'the document'}, page {m.group(2)}"
        if os.path.basename(path).startswith("made_"):      # file_pages.py's
            return "Looking at the pages of the file"
        if os.path.basename(path).startswith("logic_"):     # logic_image.py's
            return "Looking at the logic drawing"
        return "Reading " + _short(os.path.basename(path), 60)
    if name in ("Write", "Edit"):
        return "Preparing the file"
    if name == "WebSearch":
        return f"Searching the web for “{_short(str(args.get('query') or ''), 80)}”"
    if name == "WebFetch":
        url = re.sub(r"^https?://(?:www\.)?", "", str(args.get("url") or ""))
        return "Opening " + _short(url, 80)
    return name
