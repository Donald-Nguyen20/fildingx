"""ui/claude_assistant/form_fill.py -- 📄 Create File: the user's own form, filled in.

The user keeps their forms (Word, Excel, PDF) in a template library. Create File
suggests one from what they typed, sends the agent a description of the form
with an address for every field, lets it research the content in the document
DB, and takes back a JSON list of what goes where. The app writes the file;
the agent never does, because a packaged build has no Python for it to run a
script with, and a file it wrote itself is one nobody would see.

Three kinds of template, two ways of filling them:
  - Word and Excel: a copy of the template is filled in place, so everything
    the agent does not touch -- logos, fonts, fixed text, page setup -- is the
    template's own. The template file itself is never written.
  - PDF: a PDF cannot be filled. The agent reads it and rebuilds its layout as
    a Word file (title bars, tables, fixed text, signature boxes) from a small
    set of blocks, filled as it goes. Word's own PDF conversion was tried and
    rejected: driven over COM it stops on a dialog nobody can see and hangs.

Qt-free, like copilot.py and web_research.py.
"""
from __future__ import annotations

import copy
import datetime
import json
import os
import re
import shutil
import time
import unicodedata
from dataclasses import dataclass
from typing import Any, Callable, Optional

import paths
from ui.claude_assistant import citations

KINDS = {".docx": "docx", ".xlsx": "xlsx", ".xlsm": "xlsx", ".pdf": "pdf"}
FILE_FILTER = "Forms (*.docx *.xlsx *.xlsm *.pdf)"
_INDEX = "templates.json"

# A form takes far more lookups than a question: every row of an isolation list
# is a tag found, checked on its drawing and described. The ICC this was built
# from took about forty calls by hand, past the 30 every other mode gets.
MAX_TURNS = 60

# How much of a template's outline goes into the prompt. A long form is mostly
# rows of the same shape, and those are shortened before this is reached.
OUTLINE_MAX = 60_000
_TABLE_ROWS_SHOWN = 40       # a longer table shows its head and its tail
_CELL_CHARS = 70
_PDF_TEXT_MAX = 20_000

_SPEC_KEYS = ("cells", "rows", "paragraphs", "replace", "blocks")


def kind_of(path: str) -> str:
    """'docx', 'xlsx' or 'pdf' -- or '' for a file Create File cannot use."""
    return KINDS.get(os.path.splitext(path)[1].lower(), "")


# ── The template library ─────────────────────────────────────────────────────

@dataclass
class Template:
    path: str
    name: str        # the file name, which is also its key in templates.json
    kind: str
    desc: str        # the user's words for it, what the suggestion matches
    used: float      # when it was last used, 0 for never
    head: str        # the start of its text, matched as well


def templates_dir() -> str:
    os.makedirs(paths.FORM_TEMPLATES_DIR, exist_ok=True)
    return paths.FORM_TEMPLATES_DIR


def _index_path() -> str:
    return os.path.join(templates_dir(), _INDEX)


def _load_index() -> dict:
    try:
        with open(_index_path(), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_index(index: dict) -> None:
    path = _index_path()
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(index, f, ensure_ascii=False, indent=1)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _entry(index: dict, name: str) -> dict:
    entry = index.get(name)
    return entry if isinstance(entry, dict) else {}


def list_templates() -> list[Template]:
    """Every usable form in the library, its head text read once and cached."""
    folder = templates_dir()
    index = _load_index()
    changed = False
    out: list[Template] = []
    for name in sorted(os.listdir(folder), key=str.lower):
        path = os.path.join(folder, name)
        kind = kind_of(name)
        # ~$ files are the locks Office leaves beside a document it has open.
        if not kind or name.startswith("~$") or not os.path.isfile(path):
            continue
        entry = _entry(index, name)
        st = os.stat(path)
        sig = f"{st.st_size}:{int(st.st_mtime)}"
        if entry.get("sig") != sig:
            entry = {**entry, "sig": sig, "head": head_text(path)}
            index[name] = entry
            changed = True
        out.append(Template(path, name, kind, str(entry.get("desc") or ""),
                            float(entry.get("used") or 0), str(entry.get("head") or "")))
    if changed:
        try:
            _save_index(index)
        except OSError:
            pass            # a cache; the next opening reads the text again
    return out


def add_template(src: str, desc: str) -> str:
    """Copy a form into the library and describe it. Returns the copy's path.

    Copied rather than linked, so a form on a network drive or in Downloads is
    still there next month. A form already in the library is only described.
    """
    folder = templates_dir()
    src = os.path.abspath(src)
    if os.path.normcase(os.path.dirname(src)) == os.path.normcase(os.path.abspath(folder)):
        dest = src
    else:
        stem, ext = os.path.splitext(os.path.basename(src))
        dest = os.path.join(folder, stem + ext)
        n = 2
        while os.path.exists(dest):
            dest = os.path.join(folder, f"{stem} ({n}){ext}")
            n += 1
        shutil.copy2(src, dest)
    set_description(os.path.basename(dest), desc)
    return dest


def set_description(name: str, desc: str) -> None:
    index = _load_index()
    entry = _entry(index, name)
    index[name] = {**entry, "desc": desc.strip()}
    _save_index(index)


def forget(name: str) -> None:
    """Drop a removed form's words and last use, so that a form added later
    under the same name does not inherit them."""
    index = _load_index()
    if index.pop(name, None) is None:
        return
    try:
        _save_index(index)
    except OSError:
        pass            # the entry only matters if a form of that name comes back


def mark_used(path: str) -> None:
    name = os.path.basename(path)
    index = _load_index()
    entry = _entry(index, name)
    index[name] = {**entry, "used": time.time()}
    try:
        _save_index(index)
    except OSError:
        pass


def head_text(path: str, limit: int = 600) -> str:
    """The first words of a form, for matching it to a request."""
    kind = kind_of(path)
    parts: list[str] = []
    try:
        if kind == "docx":
            from docx import Document
            doc = Document(path)
            # In the order the page shows it: a form's title is usually in a
            # table, ahead of any paragraph worth reading.
            paragraphs, tables = iter(doc.paragraphs), iter(doc.tables)
            for child in doc.element.body.iterchildren():
                tag = child.tag.rsplit("}", 1)[-1]
                if tag == "p":
                    parts.append(next(paragraphs).text)
                elif tag == "tbl":
                    for row in next(tables).rows:
                        seen = set()
                        for c in row.cells:
                            if c is not None and c._tc not in seen:
                                seen.add(c._tc)
                                parts.append(c.text)
                        if sum(map(len, parts)) > limit:
                            break
                if sum(map(len, parts)) > limit:
                    break
        elif kind == "xlsx":
            from openpyxl import load_workbook
            wb = load_workbook(path, read_only=True, data_only=True)
            try:
                for ws in wb.worksheets:
                    parts.append(ws.title)
                    for row in ws.iter_rows(max_row=40, values_only=True):
                        parts.extend(str(v) for v in row if v is not None)
                        if sum(map(len, parts)) > limit:
                            break
            finally:
                wb.close()
        elif kind == "pdf":
            import fitz
            with fitz.open(path) as doc:
                if doc.page_count:
                    parts.append(str(doc[0].get_text()))
    except Exception:
        return ""
    return " ".join(" ".join(parts).split())[:limit]


# ── Suggesting a template ────────────────────────────────────────────────────

_WORD_RE = re.compile(r"[a-z0-9]+")
_STOP = frozenset("""
    a an and the of to for in on with by at from or is are be this that
    cho cua va de la cac mot nhung cai voi tai tu ve thi bi da se
""".split())


def _fold(text: str) -> str:
    """Lower case without accents, so 'cô lập' matches 'co lap'."""
    text = text.replace("đ", "d").replace("Đ", "D")
    text = unicodedata.normalize("NFD", text)
    return "".join(ch for ch in text if unicodedata.category(ch) != "Mn").lower()


def _words(text: str) -> set[str]:
    return {w for w in _WORD_RE.findall(_fold(text)) if len(w) >= 2 and w not in _STOP}


def _hit(word: str, words: set[str]) -> bool:
    if word in words:
        return True
    if len(word) < 4:
        return False
    return any(w.startswith(word) or (len(w) >= 4 and word.startswith(w)) for w in words)


def rank(templates: list[Template], request: str) -> list[tuple[float, Template]]:
    """Templates best first for this request: score, then most recently used.

    The name and the user's description weigh three times the form's own text.
    The description is what bridges a Vietnamese request to an English form --
    'cô lập' finds the Isolation Conformance Certificate only through it.
    """
    query = _words(request)
    scored = []
    for t in templates:
        named = _words(os.path.splitext(t.name)[0] + " " + t.desc)
        body = _words(t.head)
        score = sum(3.0 if _hit(w, named) else 1.0 if _hit(w, body) else 0.0
                    for w in query)
        scored.append((score, t))
    scored.sort(key=lambda st: (-st[0], -st[1].used, st[1].name.lower()))
    return scored


# ── Describing a template to the agent ───────────────────────────────────────

def _short(text: object, n: int = _CELL_CHARS) -> str:
    text = " / ".join(s for s in (" ".join(ln.split()) for ln in str(text).splitlines()) if s)
    return text if len(text) <= n else text[: n - 1] + "…"


def outline(path: str) -> str:
    """The form as the agent sees it: every field with the address to fill it at."""
    kind = kind_of(path)
    if kind == "docx":
        text = _outline_docx(path)
    elif kind == "xlsx":
        text = _outline_xlsx(path)
    elif kind == "pdf":
        text = _outline_pdf(path)
    else:
        raise ValueError(f"Not a form Create File can use: {os.path.basename(path)}")
    if len(text) > OUTLINE_MAX:
        text = text[:OUTLINE_MAX] + "\n… (outline cut here: the form is longer)"
    return text


def _row_cells(row) -> list:
    """(cell, first grid col, last grid col) for each cell of a Word table row."""
    groups: list[list] = []
    for ci, cell in enumerate(row.cells):
        if cell is None:
            continue
        if groups and groups[-1][0]._tc is cell._tc:
            groups[-1][2] = ci
        else:
            groups.append([cell, ci, ci])
    return groups


def _cell_text(cell) -> str:
    return "\n".join(p.text for p in cell.paragraphs).strip()


def _outline_docx(path: str) -> str:
    from docx import Document
    doc = Document(path)
    lines = ["Addresses: P<n> = body paragraph n; T<t> = table t, R<r> = its row r, "
             "C<c> = its column c (C2-4 is one cell merged across columns 2 to 4; "
             "'↑' is a cell merged down from the row above). ∅ = empty.", ""]
    if doc.sections:
        head = " ".join(p.text for p in doc.sections[0].header.paragraphs if p.text.strip())
        if head:
            lines.append(f"(page header, not fillable: {_short(head, 200)})")
    paragraphs = doc.paragraphs
    tables = doc.tables
    p_i = t_i = 0
    empties: list[int] = []

    def flush_empties():
        if empties:
            lines.append(f"P{empties[0]}: ∅" if len(empties) == 1
                         else f"P{empties[0]}–P{empties[-1]}: ∅")
            empties.clear()

    for child in doc.element.body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p" and p_i < len(paragraphs):
            text = paragraphs[p_i].text
            if text.strip():
                flush_empties()
                lines.append(f'P{p_i}: "{_short(text, 240)}"')
            else:
                empties.append(p_i)
            p_i += 1
        elif tag == "tbl" and t_i < len(tables):
            flush_empties()
            lines.extend(_outline_table(tables[t_i], t_i))
            t_i += 1
    flush_empties()
    return "\n".join(lines)


def _outline_table(table, ti: int) -> list[str]:
    rows = table.rows
    ncols = len(table.columns)
    out = [f"T{ti}: table of {len(rows)} rows x {ncols} columns"]
    seen: dict = {}
    show = range(len(rows))
    if len(rows) > _TABLE_ROWS_SHOWN:
        head = list(range(_TABLE_ROWS_SHOWN - 5))
        tail = list(range(len(rows) - 5, len(rows)))
        show = head + tail
    shown = set(show)
    for ri, row in enumerate(rows):
        try:
            groups = _row_cells(row)
        except Exception:
            out.append(f"  R{ri}: (unreadable row)")
            continue
        parts = []
        for cell, a, b in groups:
            addr = f"C{a}" if a == b else f"C{a}-{b}"
            if cell._tc in seen and seen[cell._tc] != ri:
                parts.append(f"{addr} ↑")
                continue
            seen[cell._tc] = ri
            text = _cell_text(cell)
            parts.append(f'{addr} "{_short(text)}"' if text else f"{addr} ∅")
        if ri in shown:
            out.append(f"  R{ri}: " + " | ".join(parts))
        elif ri == _TABLE_ROWS_SHOWN - 5:
            out.append(f"  R{ri}–R{len(rows) - 6}: … {len(rows) - _TABLE_ROWS_SHOWN} more rows")
    return out


def _outline_xlsx(path: str) -> str:
    from openpyxl import load_workbook
    from openpyxl.utils import get_column_letter
    wb = load_workbook(path)
    lines = ["Addresses: Excel cells, e.g. C5; a merged range is written C5:F5 and is "
             "filled at its first cell. Only cells with a value, a merged range or a "
             "border (a drawn box) are listed; ∅ = empty.", ""]
    for ws in wb.worksheets:
        merged = {}
        covered = set()
        for mr in ws.merged_cells.ranges:
            first = f"{get_column_letter(mr.min_col)}{mr.min_row}"
            merged[first] = mr.coord
            for r in range(mr.min_row, mr.max_row + 1):
                for c in range(mr.min_col, mr.max_col + 1):
                    if (r, c) != (mr.min_row, mr.min_col):
                        covered.add((r, c))
        lines.append(f'SHEET "{ws.title}" (used range {ws.dimensions})')
        run_start = run_sig = None
        run_end = 0

        def flush():
            if run_start is not None and run_end > run_start:
                lines.append(f"  R{run_start + 1}–R{run_end}: the same empty fields, "
                             "one row lower each time")

        for r in range(ws.min_row, min(ws.max_row, 400) + 1):
            parts, sig, all_empty = [], [], True
            for c in range(ws.min_column, min(ws.max_column, 60) + 1):
                if (r, c) in covered:
                    continue
                coord = f"{get_column_letter(c)}{r}"
                cell = ws.cell(r, c)
                label = merged.get(coord, coord)
                value = cell.value
                if value is None or str(value).strip() == "":
                    b = cell.border
                    boxed = any(getattr(b, s).style for s in ("left", "right", "top", "bottom"))
                    if coord in merged or boxed:
                        parts.append(f"{label} ∅")
                        sig.append(re.sub(r"\d+", "", label))
                    continue
                all_empty = False
                parts.append(f'{label} "{_short(value)}"')
            if not parts:
                continue
            if all_empty and run_sig == tuple(sig) and r == run_end + 1:
                run_end = r                      # one more row of the same blanks
                continue
            flush()
            lines.append(f"  R{r}: " + " | ".join(parts))
            run_start, run_end, run_sig = (r, r, tuple(sig)) if all_empty else (None, 0, None)
        flush()
        lines.append("")
    wb.close()
    return "\n".join(lines)


def _outline_pdf(path: str) -> str:
    import fitz
    out = [f"This is a PDF. Read it to see its layout: {path}",
           "Its text layer, page by page (a scanned page has none):", ""]
    total = 0
    with fitz.open(path) as doc:
        for i in range(1, doc.page_count + 1):
            text = str(doc[i - 1].get_text()).strip()
            piece = f"--- page {i} ---\n{text or '(no text layer)'}"
            if total + len(piece) > _PDF_TEXT_MAX:
                out.append(f"--- page {i} onwards: cut; read the PDF itself ---")
                break
            out.append(piece)
            total += len(piece)
    return "\n".join(out)


# ── What the agent is asked ──────────────────────────────────────────────────

_SCHEMA_DOCX = """\
Return the content as ONE ```json block:
{
  "filename": "<short file name, no extension>",
  "cells": [{"table": 0, "row": 1, "col": 3, "text": "...", "append": false}],
  "paragraphs": [{"index": 12, "text": "...", "append": false}],
  "rows": [{"table": 2, "from_row": 2, "to_row": 13,
            "values": [["1", "10LBQ30AA201", "..."], ["2", "...", "..."]]}],
  "replace": [{"find": "{{DATE}}", "text": "..."}],
  "notes": ["what the reviewer must check", "..."]
}
- table / row / col / index are the numbers of the outline: T2 is table 2, R5 row 5,
  C3 column 3; a cell merged across C3-5 is col 3.
- "rows" REPLACES rows from_row..to_row of a table -- its data rows, sample rows
  included -- with one row per entry of values, formatted like the data rows of
  that range. An entry's values fill the row's cells left to right as the
  outline lists them (a merged cell counts once). An entry that is a plain
  string instead of a list is a heading row across the table, formatted like a
  single-cell row of the range if it has one. Rows after to_row (totals,
  signatures) stay. To empty a table's sample rows, give "values": [].
- "text" may hold \\n for separate lines. "append": true writes after what the cell
  or paragraph already says (a value after "Name:") instead of replacing it.
- Leave out every key you have nothing for."""

_SCHEMA_XLSX = """\
Return the content as ONE ```json block:
{
  "filename": "<short file name, no extension>",
  "cells": [{"sheet": "Sheet1", "cell": "C5", "text": "..."}],
  "rows": [{"sheet": "Sheet1", "from_row": 12, "to_row": 30,
            "columns": ["A", "B", "D", "G"],
            "values": [["1", "10LBQ30AA201", "...", "..."], ["2", "...", "...", "..."]]}],
  "notes": ["what the reviewer must check", "..."]
}
- A merged range is filled at its first cell: C5 for C5:F5.
- "rows" writes one sheet row per entry of values, from from_row down, into the
  listed columns. Rows of from_row..to_row left over are cleared -- sample rows
  included -- and more entries than rows insert new rows formatted like to_row.
- Leave out every key you have nothing for."""

_SCHEMA_PDF = """\
A PDF cannot be filled, so REBUILD its layout as a Word document and fill it in.
Read the PDF to see it. Reproduce its structure -- title bars, header fields,
tables with their columns, fixed text, signature boxes -- with these blocks.
Copy fixed text WORD FOR WORD: it is a controlled form. Content from an earlier
job in the PDF is sample data: replace it.

Return ONE ```json block:
{
  "filename": "<short file name, no extension>",
  "page": {"size": "A4", "orientation": "portrait", "margin_cm": 1.2},
  "font": "Times New Roman", "font_size": 9,
  "blocks": [
    {"type": "bar", "text": "TITLE\\nSecond line", "fill": "F4B183", "size": 16,
     "align": "center", "bold": true},
    {"type": "table", "widths": [0.8, 2.3, 3.7, 1.6], "header_rows": 2, "font_size": 7,
     "header_fill": "FBE4D5",
     "rows": [[{"text": "No\\nSố", "rowspan": 2, "align": "center"},
               {"text": "ISOLATION DEVICE", "colspan": 2}, "..."],
              ["1", "10LBQ30AA201", "...", "..."]]},
    {"type": "text", "text": "...", "bold": false, "italic": false, "size": 9,
     "align": "left"},
    {"type": "spacer", "pt": 6},
    {"type": "page_break"}
  ],
  "notes": ["what the reviewer must check", "..."]
}
- widths are in cm, scaled to the page; a row lists its cells left to right and
  skips the columns a rowspan from above already covers.
- A cell is a string, or an object with text and any of colspan, rowspan, bold,
  italic, size, align (left/center/right), valign (top/center/bottom), fill (hex).
- header_rows are bold and repeat on every page."""

_SCHEMAS = {"docx": _SCHEMA_DOCX, "xlsx": _SCHEMA_XLSX, "pdf": _SCHEMA_PDF}


def build_system_prompt(db_path: str, domain_md: str = "") -> str:
    from paths import db_query_cmd
    instr = f"""You fill in a FORM for Van Phong 1 power plant: a copy of the user's own
template, with content you research in the plant's document DB.

Document DB: "{db_path}"
Query it ONLY with this command (read-only, SELECT only):
  {db_query_cmd()} "{db_path}" "SQL"

HOW TO WORK
1. Read the template outline in the request: what each field and each table
   column asks for, and which content is sample data left from an earlier job.
2. Research every value in the DB the way the notes above describe (latest
   revision, identical copies once). Where a document's text is not enough --
   a drawing's connections, a valve's normal position, a table OCR read badly --
   look at the page itself.
3. Fill what the documents support and leave blank what they do not. Never
   invent a permit, work order, LOTO or lock number, a person's name, a
   signature or a date: those belong to the people who sign the form.
4. Replace or clear ALL sample data: nothing from the earlier job may remain in
   the file -- not a tag, not a name, not a number.
5. Keep the template's language and style: if its sample rows write
   descriptions in English capitals, so do yours.
6. Do not write scripts and do not create files. The app writes the file from
   your JSON; a file you write yourself is never seen.

ANSWER
First a short summary in the language of the request: what you filled, the
documents it came from (doc numbers), and what must be checked before use. Then
exactly ONE ```json block in the schema the request gives. Put every assumption
and every value you could not confirm in "notes": they are shown to the user
beside the file. A form about safety -- isolation, permit to work, LOTO -- is a
draft for an authorised person to review; say so in notes."""
    return (domain_md.strip() + "\n\n" + instr) if domain_md else instr


def build_prompt(request: str, template: str, template_outline: str) -> str:
    return (f'Fill in this template for: "{request.strip()}"\n\n'
            f"TEMPLATE: {os.path.basename(template)}\n"
            f"{template_outline}\n\n"
            f"{_SCHEMAS[kind_of(template)]}")


def build_retry_prompt(previous: str, template: str, template_outline: str) -> str:
    """Ask, once, for the JSON an answer left out -- from that answer alone."""
    return ("The answer below did not end with a JSON block the app could read. "
            "Return ONLY that block now, built from what the answer found. Do no "
            "new research.\n\n"
            f"TEMPLATE: {os.path.basename(template)}\n{template_outline}\n\n"
            f"{_SCHEMAS[kind_of(template)]}\n\nTHE ANSWER:\n{previous[-60_000:]}")


def extract_spec(text: str, keys: tuple = _SPEC_KEYS) -> Optional[dict]:
    """The last ```json block of an answer that says what goes where -- one with
    any of `keys` in it.

    Found by its fences rather than by one regex over the braces: the block is
    nested JSON, often thousands of lines, and a summary above it may quote
    another block. A citation link in it, which the prompt forbids, would break
    it with its quotes: those are taken out first.
    """
    text = citations.plain(text)
    starts = [m.end() for m in re.finditer(r"```json[ \t]*\r?\n?", text)]
    for start in reversed(starts):
        for end in re.finditer(r"\s*```", text[start:]):
            try:
                data = json.loads(text[start:start + end.start()])
            except ValueError:
                continue
            if isinstance(data, dict) and any(k in data for k in keys):
                return data
            break
    return None


# ── Writing the file ─────────────────────────────────────────────────────────

def output_path(spec: dict, template: str) -> str:
    from report_helper import REPORTS_DIR
    base = str(spec.get("filename") or os.path.splitext(os.path.basename(template))[0])
    base = re.sub(r"[^0-9A-Za-z_\-.]+", "_", base).strip("._")[:80] or "Form"
    ext = os.path.splitext(template)[1].lower() if kind_of(template) == "xlsx" else ".docx"
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M")
    path = os.path.join(str(REPORTS_DIR), f"{base}_{stamp}{ext}")
    n = 2
    while os.path.exists(path):
        path = os.path.join(str(REPORTS_DIR), f"{base}_{stamp}-{n}{ext}")
        n += 1
    return path


def fill(template: str, spec: dict) -> tuple[str, list[str]]:
    """Write the filled file. Returns its path and what could not be placed."""
    out = output_path(spec, template)
    if os.path.normcase(os.path.abspath(out)) == os.path.normcase(os.path.abspath(template)):
        raise RuntimeError("refusing to write over the template")
    warnings: list[str] = []
    kind = kind_of(template)
    if kind == "docx":
        _fill_docx(template, spec, out, warnings.append)
    elif kind == "xlsx":
        _fill_xlsx(template, spec, out, warnings.append)
    elif kind == "pdf":
        _render_blocks(spec, out, warnings.append)
    else:
        raise ValueError(f"Not a form Create File can use: {os.path.basename(template)}")
    return out, warnings


def _int(v, default=None):
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _text(v) -> str:
    return "" if v is None else str(v)


# ── Word ──

def _qn(tag: str) -> str:
    from docx.oxml.ns import qn
    return qn(tag)


_REVISION_TAGS = ("w:ins", "w:del", "w:moveFrom", "w:moveTo", "w:rPrChange")


def _run_format(p, last: bool = False):
    """The character format to write with: a run's, else the paragraph mark's."""
    runs = p._p.findall(_qn("w:r"))
    src = None
    if runs:
        src = (runs[-1] if last else runs[0]).find(_qn("w:rPr"))
    if src is None and p._p.pPr is not None:
        src = p._p.pPr.find(_qn("w:rPr"))
    if src is None:
        return None
    rpr = copy.deepcopy(src)
    for tag in _REVISION_TAGS:
        for el in rpr.findall(_qn(tag)):
            rpr.remove(el)
    return rpr


def _add_run(p, text: str, rpr) -> None:
    run = p.add_run(text)
    if rpr is not None:
        old = run._r.find(_qn("w:rPr"))
        if old is not None:
            run._r.remove(old)
        run._r.insert(0, copy.deepcopy(rpr))


def _set_paragraph(p, text: str, append: bool = False) -> None:
    """Write text into a paragraph in its own format; \\n starts new paragraphs."""
    from docx.text.paragraph import Paragraph
    lines = _text(text).split("\n")
    if append and p.text.strip():
        rpr = _run_format(p, last=True)
        if rpr is not None:                  # a value, not a second label
            for tag in ("w:b", "w:bCs"):
                for el in rpr.findall(_qn(tag)):
                    rpr.remove(el)
        _add_run(p, " " + lines[0], rpr)
    else:
        rpr = _run_format(p)
        for child in list(p._p):
            if child.tag != _qn("w:pPr"):
                p._p.remove(child)
        _add_run(p, lines[0], rpr)
    prev = p._p
    for line in lines[1:]:
        new = copy.deepcopy(p._p)
        for child in list(new):
            if child.tag != _qn("w:pPr"):
                new.remove(child)
        prev.addnext(new)
        _add_run(Paragraph(new, p._parent), line, rpr)
        prev = new


def _set_cell(cell, text: str, append: bool = False) -> None:
    paras = cell.paragraphs
    if append:
        _set_paragraph(paras[-1], text, append=True)
        return
    for extra in paras[1:]:
        extra._p.getparent().remove(extra._p)
    _set_paragraph(paras[0], text)


def _replace_rows(table, op: dict, warn: Callable[[str], None], ti: int) -> None:
    from docx.table import _Row
    trs = [r._tr for r in table.rows]
    a, b = _int(op.get("from_row")), _int(op.get("to_row"))
    if a is None or b is None or not (0 <= a <= b < len(trs)):
        warn(f"T{ti}: rows {op.get('from_row')}..{op.get('to_row')} are not in a "
             f"table of {len(trs)} rows -- left as they were")
        return
    values = op.get("values") or []
    if not isinstance(values, list):
        warn(f"T{ti}: 'values' is not a list -- rows left as they were")
        return
    # The new rows copy the range's own: a data row from the one with the most
    # cells -- the first row of a range is as often a group heading merged
    # across the table -- and a heading from one with a single cell, if any.
    widths = [(len(_row_cells(table.rows[i])), i) for i in range(a, b + 1)]
    data_proto = _bare_row(trs[max(widths, key=lambda wi: (wi[0], -wi[1]))[1]])
    single = [i for n, i in widths if n == 1]
    head_proto = _bare_row(trs[single[0]]) if single and len(widths) > 1 else None
    parent = trs[a].getparent()
    pos = parent.index(trs[a])
    for tr in trs[a:b + 1]:
        parent.remove(tr)
    for k, vals in enumerate(values):
        heading = not isinstance(vals, list)
        tr = copy.deepcopy(head_proto if heading and head_proto is not None else data_proto)
        parent.insert(pos + k, tr)
        cells = [g[0] for g in _row_cells(_Row(tr, table))]
        vals = [vals] if heading else vals
        if len(vals) > len(cells):
            warn(f"T{ti}: a row was given {len(vals)} values for {len(cells)} cells; "
                 "the extra ones were dropped")
        for j, cell in enumerate(cells):
            _set_cell(cell, _text(vals[j]) if j < len(vals) else "")


def _bare_row(tr):
    """A copy of a table row that stands on its own: no merge into the row below."""
    tr = copy.deepcopy(tr)
    for tc in tr.iter(_qn("w:tc")):
        tc_pr = tc.find(_qn("w:tcPr"))
        if tc_pr is not None:
            for vm in tc_pr.findall(_qn("w:vMerge")):
                tc_pr.remove(vm)
    return tr


def _all_paragraphs(doc):
    def walk(container):
        for p in container.paragraphs:
            yield p
        for t in container.tables:
            for row in t.rows:
                seen = set()
                for c in row.cells:
                    if c is None or c._tc in seen:
                        continue
                    seen.add(c._tc)
                    yield from walk(c)
    yield from walk(doc)
    for sec in doc.sections:
        for part in (sec.header, sec.footer):
            yield from walk(part)


def _fill_docx(template: str, spec: dict, out: str, warn: Callable[[str], None]) -> None:
    from docx import Document
    doc = Document(template)
    tables = doc.tables
    paragraphs = doc.paragraphs

    # Addresses are the template's: cells and paragraphs go first, while every
    # row is where the outline said; rows, which move the ones below, go last.
    for op in spec.get("cells") or []:
        if not isinstance(op, dict):
            continue
        t, r, c = _int(op.get("table")), _int(op.get("row")), _int(op.get("col"))
        try:
            if t is None or r is None or c is None or min(t, r, c) < 0:
                raise IndexError
            cell = tables[t].rows[r].cells[c]
            if cell is None:
                raise IndexError
        except IndexError:
            warn(f"T{op.get('table')}.R{op.get('row')}.C{op.get('col')} does not exist: "
                 f"\"{_short(op.get('text'), 60)}\" was not placed")
            continue
        _set_cell(cell, _text(op.get("text")), bool(op.get("append")))

    for op in spec.get("paragraphs") or []:
        if not isinstance(op, dict):
            continue
        i = _int(op.get("index"))
        if i is None or not 0 <= i < len(paragraphs):
            warn(f"P{op.get('index')} does not exist: "
                 f"\"{_short(op.get('text'), 60)}\" was not placed")
            continue
        _set_paragraph(paragraphs[i], _text(op.get("text")), bool(op.get("append")))

    for op in spec.get("replace") or []:
        if not isinstance(op, dict) or not op.get("find"):
            continue
        find, new = str(op["find"]), _text(op.get("text"))
        hits = 0
        for p in _all_paragraphs(doc):
            if find in p.text:
                _set_paragraph(p, p.text.replace(find, new))
                hits += 1
        if not hits:
            warn(f"\"{_short(find, 40)}\" was not found in the template")

    row_ops = [op for op in spec.get("rows") or [] if isinstance(op, dict)]
    row_ops.sort(key=lambda op: (_int(op.get("table"), -1), _int(op.get("from_row"), -1)),
                 reverse=True)
    for op in row_ops:
        t = _int(op.get("table"))
        if t is None or not 0 <= t < len(tables):
            warn(f"T{op.get('table')} does not exist: its rows were not placed")
            continue
        _replace_rows(tables[t], op, warn, t)

    doc.save(out)


# ── Excel ──

def _xl_value(v):
    if isinstance(v, (int, float)) or v is None:
        return v
    s = str(v)
    if re.fullmatch(r"-?(0|[1-9]\d{0,14})", s):
        return int(s)
    if re.fullmatch(r"-?(0|[1-9]\d*)\.\d+", s):
        return float(s)
    return s


def _first_cell(ws, coord: str) -> str:
    """The cell a value written at coord lands in: a merged range's first cell."""
    from openpyxl.utils import get_column_letter
    for mr in ws.merged_cells.ranges:
        if coord in mr:
            return f"{get_column_letter(mr.min_col)}{mr.min_row}"
    return coord


def _insert_rows(ws, at: int, count: int, proto: int) -> None:
    """Insert rows formatted like `proto`, carrying the merges below them down.

    openpyxl moves cells on insert_rows but not merged ranges, row heights or
    formulas: the merges and heights are moved here, the formulas are reported.
    """
    from copy import copy as clone
    below = [mr for mr in ws.merged_cells.ranges if mr.min_row >= at]
    spans = [(mr.min_col, mr.max_col) for mr in ws.merged_cells.ranges
             if mr.min_row == mr.max_row == proto]
    heights = {r: ws.row_dimensions[r].height for r in range(at, ws.max_row + 1)}
    for mr in below:
        ws.unmerge_cells(mr.coord)
    ws.insert_rows(at, count)
    for mr in below:
        ws.merge_cells(start_row=mr.min_row + count, start_column=mr.min_col,
                       end_row=mr.max_row + count, end_column=mr.max_col)
    for r, h in sorted(heights.items(), reverse=True):
        ws.row_dimensions[r + count].height = h
    height = ws.row_dimensions[proto].height
    for r in range(at, at + count):
        for c in range(1, ws.max_column + 1):
            src = ws.cell(proto, c)
            if src.has_style:
                ws.cell(r, c)._style = clone(src._style)
        ws.row_dimensions[r].height = height
        for c0, c1 in spans:
            ws.merge_cells(start_row=r, start_column=c0, end_row=r, end_column=c1)


def _fill_xlsx(template: str, spec: dict, out: str, warn: Callable[[str], None]) -> None:
    from openpyxl import load_workbook
    from openpyxl.utils import column_index_from_string
    wb = load_workbook(template, keep_vba=template.lower().endswith(".xlsm"))

    def sheet(name):
        if not name:
            return wb.worksheets[0]
        if name in wb.sheetnames:
            return wb[name]
        warn(f'sheet "{name}" does not exist')
        return None

    for op in spec.get("cells") or []:
        if not isinstance(op, dict):
            continue
        ws = sheet(op.get("sheet"))
        coord = str(op.get("cell") or "").upper().split(":")[0]
        if ws is None or not re.fullmatch(r"[A-Z]{1,3}[1-9]\d*", coord):
            if ws is not None:
                warn(f'"{op.get("cell")}" is not a cell: "{_short(op.get("text"), 60)}" '
                     "was not placed")
            continue
        ws[_first_cell(ws, coord)].value = _xl_value(op.get("text"))

    row_ops = [op for op in spec.get("rows") or [] if isinstance(op, dict)]
    row_ops.sort(key=lambda op: (str(op.get("sheet") or ""), _int(op.get("from_row"), 0)),
                 reverse=True)
    for op in row_ops:
        ws = sheet(op.get("sheet"))
        a, b = _int(op.get("from_row")), _int(op.get("to_row"))
        cols = [str(c).upper() for c in (op.get("columns") or [])]
        values = op.get("values") or []
        if ws is None:
            continue
        if a is None or b is None or a < 1 or b < a or not cols or not isinstance(values, list):
            warn(f'"{ws.title}": a row block needs from_row <= to_row, columns and values '
                 "-- left as it was")
            continue
        try:
            col_idx = [column_index_from_string(c) for c in cols]
        except ValueError:
            warn(f'"{ws.title}": columns {cols} are not all column letters -- left as it was')
            continue
        area = b - a + 1
        if len(values) > area:
            extra = len(values) - area
            if any(isinstance(c.value, str) and c.value.startswith("=")
                   for row in ws.iter_rows(min_row=b + 1) for c in row):
                warn(f'"{ws.title}": {extra} rows were inserted after row {b}; formulas '
                     "below them were not adjusted -- check them")
            _insert_rows(ws, b + 1, extra, b)
            area = len(values)
        for i in range(area):
            r = a + i
            vals = values[i] if i < len(values) else []
            vals = vals if isinstance(vals, list) else [vals]
            for j in range(len(col_idx)):
                coord = _first_cell(ws, f"{cols[j]}{r}")
                if coord != f"{cols[j]}{r}":
                    continue                 # inside a merge that starts elsewhere
                ws[coord].value = _xl_value(vals[j]) if j < len(vals) else None
    wb.save(out)


# ── A PDF rebuilt as Word ──

_PAGES = {"A4": (21.0, 29.7), "A3": (29.7, 42.0), "LETTER": (21.59, 27.94)}


def _hex(v, default: str = "") -> str:
    s = str(v or "").lstrip("#").upper()
    return s if re.fullmatch(r"[0-9A-F]{6}", s) else default


def _float(v, default: float) -> float:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return default
    return f if f > 0 else default


def _render_blocks(spec: dict, out: str, warn: Callable[[str], None]) -> None:
    from docx import Document
    from docx.enum.section import WD_ORIENT
    from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT as VA, WD_TABLE_ALIGNMENT
    from docx.enum.text import WD_ALIGN_PARAGRAPH as PA, WD_BREAK
    from docx.oxml import OxmlElement
    from docx.shared import Cm, Pt, RGBColor

    aligns = {"left": PA.LEFT, "center": PA.CENTER, "centre": PA.CENTER,
              "right": PA.RIGHT, "justify": PA.JUSTIFY}
    valigns = {"top": VA.TOP, "center": VA.CENTER, "centre": VA.CENTER,
               "middle": VA.CENTER, "bottom": VA.BOTTOM}

    page = _entry(spec, "page")
    w, h = _PAGES.get(str(page.get("size") or "A4").upper(), _PAGES["A4"])
    landscape = str(page.get("orientation") or "").lower().startswith("land")
    if landscape:
        w, h = h, w
    margin = min(max(_float(page.get("margin_cm"), 1.2), 0.5), 3.0)
    usable = w - 2 * margin
    font = str(spec.get("font") or "Times New Roman")
    base = _float(spec.get("font_size"), 9)

    doc = Document()
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Cm(w), Cm(h)
    sec.orientation = WD_ORIENT.LANDSCAPE if landscape else WD_ORIENT.PORTRAIT
    sec.left_margin = sec.right_margin = sec.top_margin = sec.bottom_margin = Cm(margin)
    normal: Any = doc.styles["Normal"]
    normal.font.name = font
    normal.font.size = Pt(base)
    normal.element.rPr.rFonts.set(_qn("w:eastAsia"), font)
    normal.paragraph_format.space_after = Pt(0)

    def style_run(run, size, bold, italic, colour=""):
        run.font.name = font
        run.font.size = Pt(size)
        run.bold = bold
        run.italic = italic
        rpr = run._element.get_or_add_rPr()
        rfonts = rpr.find(_qn("w:rFonts"))
        if rfonts is None:
            rfonts = OxmlElement("w:rFonts")
            rpr.insert(0, rfonts)
        for a in ("w:ascii", "w:hAnsi", "w:eastAsia", "w:cs"):
            rfonts.set(_qn(a), font)
        if colour:
            run.font.color.rgb = RGBColor.from_string(colour)

    def write_lines(paragraphs_owner, first_par, text, size, bold, italic, align, colour=""):
        lines = _text(text).split("\n")
        p = first_par
        for i, line in enumerate(lines):
            if i:
                p = paragraphs_owner.add_paragraph()
            pf = p.paragraph_format
            pf.space_before = pf.space_after = Pt(0)
            pf.line_spacing = 1.0
            p.alignment = aligns.get(str(align).lower(), PA.LEFT)
            style_run(p.add_run(line), size, bold, italic, colour)

    def shade(cell, fill):
        tc_pr = cell._tc.get_or_add_tcPr()
        shd = OxmlElement("w:shd")
        shd.set(_qn("w:val"), "clear")
        shd.set(_qn("w:color"), "auto")
        shd.set(_qn("w:fill"), fill)
        tc_pr.append(shd)

    def fixed(table, widths_cm):
        tbl_pr = table._tbl.tblPr
        lay = OxmlElement("w:tblLayout")
        lay.set(_qn("w:type"), "fixed")
        tbl_pr.append(lay)
        for gc, wd in zip(table._tbl.tblGrid.findall(_qn("w:gridCol")), widths_cm):
            gc.set(_qn("w:w"), str(int(Cm(wd).twips)))
        for row in table.rows:
            for i, cell in enumerate(row.cells):
                if cell is not None and i < len(widths_cm):
                    cell.width = Cm(widths_cm[i])

    def row_flag(row, tag):
        tr_pr = row._tr.get_or_add_trPr()
        el = OxmlElement(tag)
        el.set(_qn("w:val"), "true")
        tr_pr.append(el)

    def cell_spec(raw) -> dict:
        if isinstance(raw, dict):
            return raw
        return {"text": _text(raw)}

    for n, block in enumerate(spec.get("blocks") or []):
        if not isinstance(block, dict):
            continue
        kind = str(block.get("type") or "").lower()
        if kind in ("bar", "title"):
            t = doc.add_table(rows=1, cols=1)
            t.style = "Table Grid"
            t.alignment = WD_TABLE_ALIGNMENT.CENTER
            fixed(t, [usable])
            cell = t.cell(0, 0)
            fill = _hex(block.get("fill"))
            if fill:
                shade(cell, fill)
            write_lines(cell, cell.paragraphs[0], block.get("text"),
                        _float(block.get("size"), base + 2),
                        bool(block.get("bold", True)), bool(block.get("italic", False)),
                        block.get("align") or "left")
        elif kind == "text":
            write_lines(doc, doc.add_paragraph(), block.get("text"),
                        _float(block.get("size"), base), bool(block.get("bold", False)),
                        bool(block.get("italic", False)), block.get("align") or "left",
                        _hex(block.get("color")))
        elif kind == "spacer":
            p = doc.add_paragraph()
            p.paragraph_format.space_after = Pt(0)
            style_run(p.add_run(""), _float(block.get("pt"), 6), False, False)
        elif kind == "page_break":
            doc.add_paragraph().add_run().add_break(WD_BREAK.PAGE)
        elif kind == "table":
            rows = [r if isinstance(r, list) else [r] for r in (block.get("rows") or [])]
            widths = [_float(x, 0) for x in (block.get("widths") or [])]
            widths = [x for x in widths if x > 0]
            if not rows:
                continue
            if not widths:
                widths = [1.0] * max(len(r) for r in rows)
            scale = usable / sum(widths)
            widths = [x * scale for x in widths]
            ncols = len(widths)
            size = _float(block.get("font_size"), base)
            hdr = max(0, _int(block.get("header_rows"), 0) or 0)
            hdr_fill = _hex(block.get("header_fill"))

            taken: set = set()
            placed = []
            for r, row in enumerate(rows):
                c = 0
                for raw in row:
                    cell = cell_spec(raw)
                    while (r, c) in taken:
                        c += 1
                    if c >= ncols:
                        warn(f"block {n}: row {r} has more cells than its {ncols} columns")
                        break
                    cs = min(max(1, _int(cell.get("colspan"), 1) or 1), ncols - c)
                    rs = min(max(1, _int(cell.get("rowspan"), 1) or 1), len(rows) - r)
                    for rr in range(r, r + rs):
                        for cc in range(c, c + cs):
                            taken.add((rr, cc))
                    placed.append((r, c, rs, cs, cell))
                    c += cs

            t = doc.add_table(rows=len(rows), cols=ncols)
            t.style = "Table Grid"
            t.alignment = WD_TABLE_ALIGNMENT.CENTER
            fixed(t, widths)
            for i, row in enumerate(t.rows):
                row_flag(row, "w:cantSplit")
                if i < hdr:
                    row_flag(row, "w:tblHeader")
            for r, c, rs, cs, cell in placed:
                target = t.cell(r, c)
                if rs > 1 or cs > 1:
                    try:
                        target = target.merge(t.cell(r + rs - 1, c + cs - 1))
                    except Exception:
                        warn(f"block {n}: a merged cell at row {r}, column {c} overlaps "
                             "another; written unmerged")
                fill = _hex(cell.get("fill")) or (hdr_fill if r < hdr else "")
                if fill:
                    shade(target, fill)
                target.vertical_alignment = valigns.get(
                    str(cell.get("valign") or ("center" if r < hdr else "top")).lower(), VA.TOP)
                write_lines(target, target.paragraphs[0], cell.get("text"),
                            _float(cell.get("size"), size),
                            bool(cell.get("bold", r < hdr)), bool(cell.get("italic", False)),
                            cell.get("align") or ("center" if r < hdr else "left"))
        else:
            warn(f"block {n}: unknown type \"{kind}\" was skipped")
    doc.save(out)
