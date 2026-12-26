"""ui/claude_assistant/file_edit.py -- changes to an attached Word or Excel file.

Asked to change an attached file, the agent answers with a list of the changes,
each with its address. The app works them into a copy, compares the copy with
the original and shows the user every difference, old beside new
(edit_dialog.py); the copy is kept only when they agree. The file itself is
never written, and nothing the agent runs can write to it (shell_gate.py).

What the user agrees to is the difference between the two files, not the list
the agent gave: a change that landed elsewhere shows up as what it did.

A file somebody works with holds more than its text, and a change of a word must
leave all of it alone:

* Word: only the characters that differ are touched, in the run they stand in,
  so the bold word beside them stays bold and a picture in the paragraph stays.
* Excel: only the cells named are rewritten, in the sheet's own XML. openpyxl,
  which could save the whole workbook again, drops its shapes, its charts'
  formatting and more on the way; every other part here is copied as it is.

Qt-free: paths and text in, a file and a list of differences out.
"""
from __future__ import annotations

import datetime
import os
import re
import zipfile
from difflib import SequenceMatcher
from typing import Any, Callable, Iterator, NamedTuple

from ui.claude_assistant import attachments, form_fill

KINDS = {".docx": "docx", ".xlsx": "xlsx", ".xlsm": "xlsx"}
_KEY = "edit_file"


class Change(NamedTuple):
    where: str
    before: str
    after: str


def kind_of(path: str) -> str:
    return KINDS.get(os.path.splitext(path)[1].lower(), "")


# ── What the agent is told ───────────────────────────────────────────────────

_INTRO = """

CHANGING AN ATTACHED FILE
Only when the user asks for a change in one of these files. Never propose one
otherwise, and change nothing they did not ask for: a mistake you notice is said
in words, for them to decide.
%s
You do not write the file. Say in a few words what you change, then end the
answer with ONE ```json block. The app shows the user each change, old beside
new, and saves a copy only if they agree -- so say the changes are ready for them
to review, never that they are made. The original stays as it is."""

_WORD = """
For Word:
{"edit_file": "<file name>",
 "replace": [{"find": "...", "text": "..."}],
 "paragraphs": [{"index": 12, "text": "..."}],
 "cells": [{"table": 0, "row": 1, "col": 3, "text": "..."}],
 "insert_paragraphs": [{"after": 12, "text": "..."}, {"after_table": 0, "text": "..."}],
 "delete_paragraphs": [15],
 "insert_rows": [{"table": 0, "after_row": 4, "values": [["5", "...", "..."]]}],
 "delete_rows": [{"table": 0, "from_row": 6, "to_row": 7}],
 "notes": ["what the user must check"]}
- "replace" changes every place in the file, headers and footers too, where "find"
  stands inside one paragraph: give enough of the text around it when only one
  place is meant. "paragraphs" and "cells" give the whole new text of one.
- The numbers are those of the addresses: P12 is paragraph 12, T0 R1 C3 a cell.
  They are the file's as it is now, whatever else the list inserts or deletes."""

_EXCEL = """
For Excel:
{"edit_file": "<file name>",
 "cells": [{"sheet": "Sheet1", "cell": "C5", "text": "..."}],
 "replace": [{"sheet": "Sheet1", "find": "...", "text": "..."}],
 "notes": ["what the user must check"]}
- "text" beginning with = is a formula, a number is written as a number, a date
  as 2026-12-31, and "" empties the cell. A row is added by writing the cells of
  the first free one. "replace" changes text cells, not formulas; leave out its
  "sheet" for all of them.
- Rows and columns cannot be inserted or removed, only their cells changed: say so
  if that is what is needed."""


def prompt_block(items: list) -> str:
    """How to change the attached files that can be, "" when none can.

    items are attachments.Attachment. The addresses are written beside the
    file's text copy, for the agent to read when it needs them."""
    lines, kinds = [], set()
    for a in items:
        kind = kind_of(a.source)
        if not kind:
            continue
        try:
            lines.append(f'- {a.name}: its text with the address of each piece is in\n'
                         f'  "{address_file(a.source)}" -- read it before you give a change.')
            kinds.add(kind)
        except Exception as exc:                # noqa: BLE001 -- a damaged file
            lines.append(f"- {a.name}: cannot be changed here ({exc}).")
    if not kinds:
        return ""
    return (_INTRO % "\n".join(lines) + (_WORD if "docx" in kinds else "")
            + (_EXCEL if "xlsx" in kinds else ""))


RETRY = ("The answer below was to end with a ```json block listing changes to a file, and "
         "the app could not read it as JSON. Return ONLY that block, corrected: the same "
         "changes, nothing added.\n\nTHE ANSWER:\n")


def extract(text: str) -> dict | None:
    """The changes an answer ends with, None when it proposes none."""
    return form_fill.extract_spec(text, (_KEY,))


def tried(text: str) -> bool:
    """The answer proposes changes, whether or not the block can be read."""
    return f'"{_KEY}"' in text


def target(spec: dict, sources: list[str]) -> str:
    """Which of the attached files the changes are for, "" for none of them."""
    files = [s for s in sources if kind_of(s)]
    name = os.path.basename(str(spec.get(_KEY) or "").strip()).lower()
    return next((s for s in files if name in (os.path.basename(s).lower(),
                                              os.path.splitext(os.path.basename(s))[0].lower())), "")


def copy_name(source: str) -> str:
    """What a changed copy is called, before its time is added. A copy changed
    again, or a file made here, is named without the time it already carries."""
    stem, ext = os.path.splitext(os.path.basename(source))
    return re.sub(r"(_changed)?_\d{8}-\d{4}(-\d+)?$", "", stem) + "_changed" + ext


def address_file(source: str) -> str:
    """A text file with everything the source says, each piece with its address."""
    path = os.path.join(attachments.folder_for(source),
                        os.path.basename(source) + ".addresses.txt")
    if not os.path.isfile(path):
        text = (_docx_addresses if kind_of(source) == "docx" else _xlsx_addresses)(source)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text[:attachments.MAX_TEXT_CHARS])
    return path


def apply(source: str, spec: dict, out: str) -> list[str]:
    """Write the source with the changes made to out. Returns what could not be."""
    if os.path.normcase(os.path.realpath(out)) == os.path.normcase(os.path.realpath(source)):
        raise RuntimeError("refusing to write over the original")
    warnings: list[str] = []
    (_apply_docx if kind_of(source) == "docx" else _apply_xlsx)(
        source, spec, out, warnings.append)
    return list(dict.fromkeys(warnings))


def changes(source: str, edited: str) -> list[Change]:
    """Every difference in what the two files say, in the order of the file."""
    if kind_of(source) == "docx":
        return _docx_changes(source, edited)
    return _xlsx_changes(source, edited)


def _ops(spec: dict, key: str) -> list[dict]:
    ops = spec.get(key)
    return [op for op in ops if isinstance(op, dict)] if isinstance(ops, list) else []


# ── Word ─────────────────────────────────────────────────────────────────────

def _pieces(p) -> list:
    """(text, its element) for what a paragraph shows, links and accepted
    insertions included; not a text box in it, which has paragraphs of its own."""
    qn = form_fill._qn
    plain = {qn("w:tab"): "\t", qn("w:br"): "\n", qn("w:cr"): "\n", qn("w:noBreakHyphen"): "-"}
    skip = {qn("w:pPr"), qn("w:rPr"), qn("w:del"), qn("w:moveFrom"), qn("w:drawing"),
            qn("w:pict"), qn("w:object")}
    out: list = []

    def walk(el):
        for child in el:
            if child.tag == qn("w:t"):
                out.append((child.text or "", child))
            elif child.tag in plain:
                out.append((plain[child.tag], child))
            elif child.tag not in skip and isinstance(child.tag, str) \
                    and not child.tag.endswith("}AlternateContent"):
                walk(child)
    walk(p._p)
    return out


def _says(p) -> str:
    return "".join(text for text, _el in _pieces(p))


_PICTURE = " [picture]"


def _shows(p) -> str:
    """_says, and whether there is a picture with it: one may not go unnoticed."""
    qn = form_fill._qn
    return _says(p) + (_PICTURE if next(p._p.iter(qn("w:drawing"), qn("w:pict")), None)
                       is not None else "")


def _splice(p, start: int, end: int, new: str) -> None:
    """Put new in place of the characters start..end of a paragraph, in the run
    that holds the first of them (what is only added goes on with the run before
    it). Everything else in it is left as it is."""
    text_tag, at, spans, others = form_fill._qn("w:t"), 0, [], []
    for text, el in _pieces(p):
        a, at = at, at + len(text)
        (spans if el.tag == text_tag else others).append((a, at, el))
    host = next((el for a, b, el in spans if a <= start < b), None) if end > start else None
    if host is None:
        host = next((el for a, b, el in spans if a <= start <= b), None)
    if host is None and new and others:         # beside a tab or a line break
        host = others[0][2].makeelement(text_tag, {})
        after = next((el for a, _b, el in others if a >= start), None)
        if after is not None:
            after.addprevious(host)
        else:
            others[-1][2].addnext(host)
        spans.append((start, start, host))
    for a, _b, el in others:
        if start <= a < end:
            el.getparent().remove(el)
    for a, b, el in spans:
        put = new if el is host else ""
        if put or (a < end and b > start):
            cut, rest = min(max(start - a, 0), b - a), min(max(end - a, 0), b - a)
            text = el.text or ""
            _set_run_text(el, text[:cut] + put + text[rest:])
    if host is None and new:
        form_fill._add_run(p, new, form_fill._run_format(p, last=True))


def _set_run_text(el, text: str) -> None:
    """Fill a w:t. A tab and a line break are elements of their own beside it."""
    qn = form_fill._qn
    first, *more = re.split(r"([\t\n])", text)
    el.text = first
    el.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    for piece in more:
        if piece:
            new = el.makeelement(qn({"\t": "w:tab", "\n": "w:br"}.get(piece, "w:t")), {})
            el.addnext(new)
            el = new
            if piece not in "\t\n":
                el.text = piece
                el.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")


def _reword(p, start: int, old: str, new: str) -> None:
    """Turn old, which stands at start in a paragraph, into new, word by word: a
    bold number between two words that stay is changed and stays bold."""
    a, b = (re.findall(r"\w+|\W", text) for text in (old, new))
    at = [start]
    for word in a:
        at.append(at[-1] + len(word))
    for tag, a0, a1, b0, b1 in reversed(
            SequenceMatcher(None, a, b, autojunk=False).get_opcodes()):
        if tag != "equal":
            _splice(p, at[a0], at[a1], "".join(b[b0:b1]))


def _rewrite(p, new: str) -> None:
    """Give a paragraph a new text, touching only what differs."""
    old, new = _says(p), new.replace(_PICTURE, "")
    if old == new:
        return
    if "\n" in new and "\n" not in old:
        form_fill._set_paragraph(p, new)
        return
    _reword(p, 0, old, new)


def _rewrite_cell(cell, new: str) -> None:
    paras, lines = cell.paragraphs, new.split("\n")
    if len(paras) == len(lines):
        for p, line in zip(paras, lines):
            _rewrite(p, line)
    else:
        form_fill._set_cell(cell, new)


def _margins(doc) -> Iterator[tuple[str, Any]]:
    """The headers and footers a document has. Asking python-docx for one it
    has not makes an empty one, so those are passed over."""
    for sec in doc.sections:
        for name in ("header", "footer", "first_page_header", "first_page_footer",
                     "even_page_header", "even_page_footer"):
            part = getattr(sec, name)
            if not part.is_linked_to_previous:
                yield ("Header" if name.endswith("header") else "Footer"), part


def _paragraphs(container) -> Iterator[Any]:
    """Every paragraph in it, those of its tables too, each once: a cell merged
    across rows or columns comes up in each of them."""
    seen: set = set()

    def walk(box):
        for p in box.paragraphs:
            if p._p not in seen:
                seen.add(p._p)
                yield p
        for table in box.tables:
            for row in table.rows:
                for cell in row.cells:
                    if cell is not None and cell._tc not in seen:
                        seen.add(cell._tc)
                        yield from walk(cell)
    yield from walk(container)


def _blocks(doc) -> Iterator[tuple[str, int, Any]]:
    """("p", n, paragraph) and ("t", n, table) in the order they stand in."""
    paragraphs, tables = iter(enumerate(doc.paragraphs)), iter(enumerate(doc.tables))
    for child in doc.element.body.iterchildren():
        tag = str(child.tag).rsplit("}", 1)[-1]
        found = next(paragraphs if tag == "p" else tables, None) if tag in ("p", "tbl") else None
        if found:
            yield ("p" if tag == "p" else "t"), found[0], found[1]


def _cell_says(cell) -> str:
    return "\n".join(_shows(p) for p in cell.paragraphs)


def _rows(table) -> list[list[tuple[int, str]]]:
    """(column, text) of each cell of each row, a merged one at its first place."""
    out, seen = [], set()
    for row in table.rows:
        cells = []
        for cell, first, _last in form_fill._row_cells(row):
            if cell._tc not in seen:
                seen.add(cell._tc)
                cells.append((first, _cell_says(cell)))
        out.append(cells)
    return out


def _docx_addresses(path: str) -> str:
    from docx import Document
    doc = Document(path)
    lines = ["P<n> is body paragraph n; T<t> R<r> C<c> is table t, row r, column c (a merged "
             "cell at its first place). ∅ is an empty paragraph.", ""]
    for kind, n, block in _blocks(doc):
        if kind == "p":
            lines.append(f"P{n}: {_shows(block) or '∅'}")
            continue
        lines.append(f"T{n}:")
        for r, cells in enumerate(_rows(block)):
            lines.append(f"  R{r}: " + " | ".join(
                f"C{c}: {text}".replace("\n", " ⏎ ") for c, text in cells))
    for name, part in _margins(doc):
        text = " / ".join(filter(None, (_says(p) for p in _paragraphs(part))))
        if text:
            lines.append(f"{name} (changed by \"replace\" only): {text}")
    return "\n".join(lines)


def _apply_docx(source: str, spec: dict, out: str, warn: Callable[[str], None]) -> None:
    from docx import Document
    from docx.table import _Row
    from docx.text.paragraph import Paragraph
    number = form_fill._int
    doc = Document(source)
    paragraphs, tables = list(doc.paragraphs), list(doc.tables)
    rows = [[r._tr for r in t.rows] for t in tables]        # as addressed, whatever moves

    def paragraph(n):
        i = number(n)
        if i is not None and 0 <= i < len(paragraphs):
            return paragraphs[i]
        warn(f"There is no paragraph P{n}: that change was left out.")
        return None

    def row(op, key):
        t, r = number(op.get("table")), number(op.get(key))
        if t is not None and r is not None and 0 <= t < len(tables) and 0 <= r < len(rows[t]):
            return t, r
        warn(f"There is no row R{op.get(key)} in table T{op.get('table')}: "
             "that change was left out.")
        return None

    for op in _ops(spec, "paragraphs"):
        p = paragraph(op.get("index"))
        if p is not None:
            _rewrite(p, form_fill._text(op.get("text")))
    for op in _ops(spec, "cells"):
        place = row(op, "row")
        if place is None:
            continue
        cells, c = tables[place[0]].rows[place[1]].cells, number(op.get("col"), -1)
        if not 0 <= c < len(cells) or cells[c] is None:
            warn(f"There is no column C{op.get('col')} in T{place[0]} R{place[1]}: "
                 "that change was left out.")
            continue
        _rewrite_cell(cells[c], form_fill._text(op.get("text")))

    everywhere = [doc, *(part for _name, part in _margins(doc))]
    for op in _ops(spec, "replace"):
        find, new, hits = str(op.get("find") or ""), form_fill._text(op.get("text")), 0
        for p in (p for box in everywhere for p in _paragraphs(box)) if find else ():
            text = _says(p)
            for m in reversed(list(re.finditer(re.escape(find), text))):
                _reword(p, m.start(), find, new)
                hits += 1
        if find and not hits:
            warn(f"“{form_fill._short(find, 80)}” was not found in one paragraph of the "
                 "file: that change was left out.")

    for op in reversed(_ops(spec, "insert_paragraphs")):    # two after one keep their order
        t = number(op.get("after_table"))
        if t is not None:
            if not 0 <= t < len(tables):
                warn(f"There is no table T{t}: that change was left out.")
                continue
            for line in reversed(form_fill._text(op.get("text")).split("\n")):
                el = tables[t]._tbl.makeelement(form_fill._qn("w:p"), {})
                tables[t]._tbl.addnext(el)
                Paragraph(el, tables[t]._parent).add_run(line)
            continue
        after = paragraph(op.get("after"))
        if after is None:
            continue
        for line in reversed(form_fill._text(op.get("text")).split("\n")):
            el = form_fill.copy.deepcopy(after._p)
            for child in list(el):
                if child.tag != form_fill._qn("w:pPr"):
                    el.remove(child)
            _drop_section(el)
            after._p.addnext(el)
            form_fill._add_run(Paragraph(el, after._parent), line, form_fill._run_format(after))
    for op in reversed(_ops(spec, "insert_rows")):
        place = row(op, "after_row")
        if place is None:
            continue
        t, r = place
        proto = form_fill._bare_row(rows[t][r])
        for values in reversed(op.get("values") or []):
            tr = form_fill.copy.deepcopy(proto)
            rows[t][r].addnext(tr)
            values = values if isinstance(values, list) else [values]
            for i, group in enumerate(form_fill._row_cells(_Row(tr, tables[t]))):
                form_fill._set_cell(group[0], form_fill._text(values[i])
                                    if i < len(values) else "")
    for n in spec.get("delete_paragraphs") or []:
        p = paragraph(n)
        if p is None or p._p.getparent() is None:
            continue
        if next(p._p.iter(form_fill._qn("w:sectPr")), None) is not None:
            _rewrite(p, "")                 # it ends a section: its page setup stays
        else:
            p._p.getparent().remove(p._p)
    for op in _ops(spec, "delete_rows"):
        first, last = row(op, "from_row"), row({**op, "to_row": op.get("to_row", op.get("from_row"))},
                                               "to_row")
        if first is None or last is None:
            continue
        t = first[0]
        if sum(tr.getparent() is not None for tr in rows[t]) <= last[1] - first[1] + 1:
            warn(f"Table T{t} would be left without a row: that change was left out.")
            continue
        for tr in rows[t][first[1]:last[1] + 1]:
            if tr.getparent() is not None:
                tr.getparent().remove(tr)
    doc.save(out)


def _drop_section(p) -> None:
    for sect in list(p.iter(form_fill._qn("w:sectPr"))):
        sect.getparent().remove(sect)


class _Unit(NamedTuple):
    box: str                # "Paragraph", "Table 2", "Header": what it is compared within
    where: str
    cells: tuple            # ((column, text), ...), one without a column for a paragraph

    @property
    def text(self) -> str:
        return " | ".join(text for _col, text in self.cells)


def _docx_units(path: str) -> list[_Unit]:
    """Each paragraph and each table row of a file, counted from 1 as a reader does."""
    from docx import Document
    doc = Document(path)
    out: list[_Unit] = []
    for kind, n, block in _blocks(doc):
        if kind == "p":
            out.append(_Unit("Paragraph", f"Paragraph {n + 1}", ((0, _shows(block)),)))
        else:
            out += [_Unit(f"Table {n + 1}", f"Table {n + 1}, row {r + 1}", tuple(cells))
                    for r, cells in enumerate(_rows(block))]
    for name, part in _margins(doc):
        out += [_Unit(name, name, ((0, _shows(p)),)) for p in _paragraphs(part)]
    return out


def _pairs(old: list[_Unit], new: list[_Unit]) -> Iterator[tuple[_Unit | None, _Unit | None]]:
    """Which piece became which, in order: the most alike of those still to come.
    One with no counterpart was removed or is new."""
    if len(old) == len(new):
        yield from zip(old, new)
        return
    at = 0
    for a in old:
        best, share = -1, 0.4
        for i in range(at, len(new)):
            like = SequenceMatcher(None, a.text, new[i].text, autojunk=False).ratio()
            if like > share:
                best, share = i, like
        if best < 0:
            yield a, None
            continue
        for b in new[at:best]:
            yield None, b
        yield a, new[best]
        at = best + 1
    for b in new[at:]:
        yield None, b


def _docx_changes(source: str, edited: str) -> list[Change]:
    old, new = _docx_units(source), _docx_units(edited)
    out: list[Change] = []
    matcher = SequenceMatcher(None, [(u.box, u.cells) for u in old],
                              [(u.box, u.cells) for u in new], autojunk=False)
    for tag, a0, a1, b0, b1 in matcher.get_opcodes():
        if tag == "equal":
            continue
        for box in dict.fromkeys(u.box for u in old[a0:a1] + new[b0:b1]):
            for a, b in _pairs([u for u in old[a0:a1] if u.box == box],
                               [u for u in new[b0:b1] if u.box == box]):
                if a is None or b is None:
                    u = a or b
                    out.append(Change(f"{u.where} ({'removed' if b is None else 'new'})",
                                      a.text if a else "", b.text if b else ""))
                elif box.startswith("Table") and len(a.cells) == len(b.cells):
                    out += [Change(f"{a.where}, column {col + 1}", before, after)
                            for (col, before), (_c, after) in zip(a.cells, b.cells)
                            if before != after]
                elif a.text != b.text:
                    out.append(Change(a.where, a.text, b.text))
    return out


# ── Excel ────────────────────────────────────────────────────────────────────

_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PKG = "http://schemas.openxmlformats.org/package/2006/"
_COORD = re.compile(r"([A-Z]{1,3})([1-9]\d*)")


def _show(value) -> str:
    """A cell's value as the user knows it, dates without a time of midnight."""
    if value is None:
        return ""
    if isinstance(value, datetime.datetime):
        return value.strftime("%Y-%m-%d" if value.time() == datetime.time() else "%Y-%m-%d %H:%M")
    for name in ("text", "ref"):                    # an array formula, a data table
        if not isinstance(value, str) and isinstance(getattr(value, name, None), str):
            return str(getattr(value, name))
    return str(value)


def _load(path: str, **kw):
    from openpyxl import load_workbook
    return load_workbook(path, **kw)


def _xlsx_addresses(path: str) -> str:
    formulas, values = _load(path, read_only=True), _load(path, read_only=True, data_only=True)
    lines = ["Each cell with its address; a formula is followed by its last value in ⟨⟩.", ""]
    try:
        for ws, shown in zip(formulas.worksheets, values.worksheets):
            lines.append(f'SHEET "{ws.title}"')
            for row, vals in zip(ws.iter_rows(), shown.iter_rows(values_only=True)):
                cells = []
                for cell, value in zip(row, vals):
                    if cell.value is None:
                        continue
                    text = _show(cell.value).replace("\n", " ⏎ ")
                    if text.startswith("="):
                        text += f" ⟨{_show(value)}⟩"
                    cells.append(f"{cell.coordinate}: {text}")
                if cells:
                    lines.append("  " + " | ".join(cells))
            lines.append("")
    finally:
        formulas.close()
        values.close()
    return "\n".join(lines)


def _written(text, cell) -> Any:
    """What to put in a cell for the text given: a number, a date where the cell
    shows dates, a formula as "=...", None to empty it."""
    from openpyxl.utils.datetime import to_excel
    if text is None or isinstance(text, bool):
        return None if text is None else str(text).upper()
    if isinstance(text, (int, float)):
        return text
    s = str(text)
    if not s.strip():
        return None
    if s.startswith("="):
        return s if len(s) > 1 else None
    if cell.is_date:
        try:
            return to_excel(datetime.datetime.fromisoformat(s.strip()))
        except ValueError:
            pass
    if re.fullmatch(r"-?\d+(\.\d+)?\s*%", s) and "%" in (cell.number_format or ""):
        return round(float(s.rstrip(" %")) / 100, 12)
    if isinstance(cell.value, str) and not isinstance(form_fill._xl_value(cell.value), str):
        return s                                # a number kept as text stays text
    return form_fill._xl_value(s)


def _wanted(wb, spec: dict, warn: Callable[[str], None]) -> dict[str, dict[str, Any]]:
    """{sheet: {cell: its new value}} for the changes asked."""
    out: dict[str, dict[str, Any]] = {}
    titles = {ws.title.lower(): ws for ws in wb.worksheets}

    def sheet(op):
        name = str(op.get("sheet") or "")
        ws = titles.get(name.lower()) if name else wb.worksheets[0]
        if ws is None:
            warn(f"There is no sheet “{name}”: its changes were left out.")
        return ws

    for op in _ops(spec, "replace"):
        find, new, hits = str(op.get("find") or ""), form_fill._text(op.get("text")), 0
        chosen = [sheet(op)] if op.get("sheet") else wb.worksheets
        for ws in (w for w in chosen if w is not None and find):
            for row in ws.iter_rows():
                for cell in row:
                    if (isinstance(cell.value, str) and find in cell.value
                            and not cell.value.startswith("=")):
                        out.setdefault(ws.title, {})[cell.coordinate] = _written(
                            cell.value.replace(find, new), cell)
                        hits += 1
        if find and not hits:
            warn(f"“{form_fill._short(find, 80)}” is in no text cell: that change was left out.")
    held: dict[str, list] = {}
    for op in _ops(spec, "cells"):
        ws, coord = sheet(op), str(op.get("cell") or "").upper().replace("$", "").split(":")[0]
        if ws is None:
            continue
        if not _COORD.fullmatch(coord):
            warn(f"“{op.get('cell')}” is not a cell: that change was left out.")
            continue
        coord = form_fill._first_cell(ws, coord)
        if ws.title not in held:
            held[ws.title] = _held(ws)
        cell = ws[coord]
        why = next((why for (c0, r0, c1, r1), why in held[ws.title]
                    if c0 <= cell.column <= c1 and r0 <= cell.row <= r1), "")
        if why:
            warn(f"{ws.title} {coord} {why}: change it in Excel. That change was left out.")
            continue
        out.setdefault(ws.title, {})[coord] = _written(op.get("text"), cell)
    return out


def _held(ws) -> list[tuple[tuple, str]]:
    """The ranges of a sheet whose cells cannot be changed one by one, and why."""
    from openpyxl.utils import range_boundaries
    out = []
    for table in ws.tables.values():
        if table.headerRowCount:
            c0, r0, c1, _r1 = range_boundaries(table.ref)
            out.append(((c0, r0, c1, r0), "is a column heading of an Excel table"))
    for cell in ws._cells.values():
        ref = None if isinstance(cell.value, str) else getattr(cell.value, "ref", None)
        if ref and ":" in str(ref):
            out.append((range_boundaries(ref), "is part of an array formula"))
    return out


def _set_xml_cell(sheet, coord: str, value) -> str:
    """Write one cell in a sheet's XML. Returns why it could not be, or ""."""
    from lxml import etree
    from openpyxl.utils import column_index_from_string
    tag = lambda name: f"{{{_MAIN}}}{name}"                      # noqa: E731
    letters, number = _COORD.fullmatch(coord).groups()
    data, r, col = sheet.find(tag("sheetData")), int(number), column_index_from_string(letters)

    def column(c) -> int:
        return column_index_from_string(_COORD.fullmatch(c.get("r")).group(1))

    row = next((x for x in data if x.get("r") == number), None)
    if row is None:
        if value is None:
            return ""
        row = etree.Element(tag("row"), r=number)
        data.insert(sum(int(x.get("r")) < r for x in data), row)
    cell = next((c for c in row if c.get("r") == coord), None)
    if cell is None:
        if value is None:
            return ""
        cell = etree.Element(tag("c"), r=coord)
        row.insert(sum(column(c) < col for c in row), cell)
        row.attrib.pop("spans", None)
        used = sheet.find(tag("dimension"))
        if used is not None:                    # it may reach further now; Excel works it out
            sheet.remove(used)
    formula = cell.find(tag("f"))
    if formula is not None and formula.get("t") == "shared" and formula.get("ref"):
        shared = [f for f in data.iter(tag("f")) if f.get("si") == formula.get("si")]
        if len(shared) > 1:
            return "holds the formula the cells filled down from it are read from"
    if cell.get("s") is None and value is not None:
        above = next((c for x in data if x.get("r") == str(r - 1) for c in x
                      if c.get("r") == f"{letters}{r - 1}"), None)
        if above is not None and above.get("s"):
            cell.set("s", above.get("s"))       # a row added under a table looks like it
    for child in list(cell):
        cell.remove(child)
    for name in ("t", "cm", "vm"):
        cell.attrib.pop(name, None)
    if isinstance(value, str) and value.startswith("="):
        etree.SubElement(cell, tag("f")).text = value[1:]
    elif isinstance(value, str):
        cell.set("t", "inlineStr")
        text = etree.SubElement(etree.SubElement(cell, tag("is")), tag("t"))
        text.text = value
        text.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    elif value is not None:
        etree.SubElement(cell, tag("v")).text = repr(value)
    return ""


def _apply_xlsx(source: str, spec: dict, out: str, warn: Callable[[str], None]) -> None:
    from lxml import etree
    wb = _load(source)
    try:
        wanted = _wanted(wb, spec, warn)
    finally:
        wb.close()
    with zipfile.ZipFile(source) as src:
        parts: dict[str, bytes] = {}
        book = etree.fromstring(src.read("xl/workbook.xml"))
        rels = etree.fromstring(src.read("xl/_rels/workbook.xml.rels"))
        targets = {r.get("Id"): r.get("Target") for r in rels}
        for s in book.iter(f"{{{_MAIN}}}sheet"):
            cells = wanted.get(s.get("name"))
            if not cells:
                continue
            name = targets[s.get(f"{{{_REL}}}id")]
            name = name.lstrip("/") if name.startswith("/") else "xl/" + name
            sheet = etree.fromstring(src.read(name))
            _number_cells(sheet)
            for coord, value in cells.items():
                why = _set_xml_cell(sheet, coord, value)
                if why:
                    warn(f"{s.get('name')} {coord} {why}: change it in Excel. "
                         "That change was left out.")
            parts[name] = _xml(sheet)
        # What Excel worked out from the cells may no longer be so. It does it
        # again when it opens the copy; until then a formula shows nothing rather
        # than the value from before the change. Its list of the order to do that
        # in may no longer fit either.
        for name in (n for n in src.namelist() if n.startswith("xl/worksheets/sheet")):
            data = parts.get(name) or src.read(name)
            if parts and re.search(rb"<(?:\w+:)?f[ >]", data):
                sheet = etree.fromstring(data)
                for f in sheet.iter(f"{{{_MAIN}}}f"):
                    cell = f.getparent()
                    for v in cell.findall(f"{{{_MAIN}}}v"):
                        cell.remove(v)
                    if cell.get("t") in ("str", "e", "b"):
                        del cell.attrib["t"]
                parts[name] = _xml(sheet)
        calc = book.find(f"{{{_MAIN}}}calcPr")
        if calc is None:
            calc = etree.Element(f"{{{_MAIN}}}calcPr")
            before = [f"{{{_MAIN}}}{n}" for n in (
                "fileVersion", "fileSharing", "workbookPr", "workbookProtection", "bookViews",
                "sheets", "functionGroups", "externalReferences", "definedNames")]
            book.insert(1 + max(i for i, el in enumerate(book) if el.tag in before), calc)
        calc.set("fullCalcOnLoad", "1")
        parts["xl/workbook.xml"] = _xml(book)
        drop = "xl/calcChain.xml" if "xl/calcChain.xml" in src.namelist() else ""
        if drop:
            for r in list(rels):
                if str(r.get("Type")).endswith("/calcChain"):
                    rels.remove(r)
            types = etree.fromstring(src.read("[Content_Types].xml"))
            for t in types.findall(f"{{{_PKG}content-types}}Override"):
                if t.get("PartName") == "/" + drop:
                    types.remove(t)
            parts["xl/_rels/workbook.xml.rels"] = _xml(rels)
            parts["[Content_Types].xml"] = _xml(types)
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
            for item in src.infolist():
                if item.filename != drop:
                    dst.writestr(item, parts.get(item.filename) or src.read(item.filename))


def _number_cells(sheet) -> None:
    """Give every row and cell its address: a writer may leave it out when it is
    simply the next one."""
    from openpyxl.utils import column_index_from_string, get_column_letter
    r = 0
    for row in sheet.find(f"{{{_MAIN}}}sheetData"):
        r = int(row.get("r") or r + 1)
        row.set("r", str(r))
        c = 0
        for cell in row:
            c = (column_index_from_string(_COORD.fullmatch(cell.get("r")).group(1))
                 if cell.get("r") else c + 1)
            cell.set("r", f"{get_column_letter(c)}{r}")


def _xml(root) -> bytes:
    from lxml import etree
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def _xlsx_changes(source: str, edited: str) -> list[Change]:
    old, new = _load(source), _load(edited)
    out: list[Change] = []
    try:
        for a, b in zip(old.worksheets, new.worksheets):
            for key in sorted(a._cells.keys() | b._cells.keys()):
                x, y = a._cells.get(key), b._cells.get(key)
                before = _show(x.value) if x is not None else ""
                after = _show(y.value) if y is not None else ""
                if before != after:
                    out.append(Change(f"{a.title}, {(x or y).coordinate}", before, after))
    finally:
        old.close()
        new.close()
    return out
