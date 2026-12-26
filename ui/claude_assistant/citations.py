"""ui/claude_assistant/citations.py -- which document, and which page of it, an answer cites.

A citation in an answer is a link. Clicking one used to open the document's file
at its first page -- 956 documents of the library have over a hundred -- and the
file was the first the DB happened to list: of the 706 documents that keep a
superseded revision beside the current one, 692 opened the superseded one.

Two halves:

* DocIndex says which files a document code stands for, the current revision
  first and identical copies once.
* read() finds the citations in a line of an answer and what each says of its
  place: revision, page, the words to look for on it. The agent is asked
  (copilot.build_cite_block) to write one as

      [VP1-C-L1-I-GEN-30055 Rev AB0, p. 26](doc:26 "PULVERIZER A MOTOR DE BEARING")

  where the quoted words are copied from the page and are never shown: they are
  what core/cited_place.py frames in red there. One file in eleven of the library
  has no VP1 number, among them the makers' manuals a cause of trouble is read
  from; those are cited by their file's name. A citation written plainly --
  "Doc: VP1-... Rev AB0, p. 26", in an answer saved before this or by a model
  that forgot -- is read too, with the page and the revision after the code, and
  the quotes and KKS tags on its line as the words to look for.

Qt-free: text in, text out.
"""
from __future__ import annotations

import os
import re
from typing import Callable, NamedTuple, Sequence
from urllib.parse import parse_qs, quote, unquote

from core import kks

SCHEME = "doc:"

# An uppercase token of at least three hyphenated segments (VP1-C-L3-G-HNC-50056,
# ABC-M-2201-001). Kept plant-agnostic on purpose: the DB decides whether a
# candidate is a real document, so the pattern only has to be generous enough
# never to miss a citation. It may be followed by "_Rev.D" or "-Rev.D", as in a
# file's name; \b saw no end of the code there and cut it a segment short.
CODE_RE = re.compile(
    r"\b([A-Z][A-Z0-9]{1,9}(?:-[A-Z0-9][A-Z0-9.]{0,9}){2,})(?<![.])(?![A-Za-z0-9])")

# One document and its revisions -- measured across 400 real codes: median 1
# file, max 6. A code matching far more than that is too generic to be a
# citation.
MAX_FILES = 25

_QUOTED = r'\\?["\u201c](?P<words>.*?)\\?["\u201d]'
LINK_RE = re.compile(
    r"\[(?P<label>[^\[\]\n]{1,300})\]\(doc:"
    rf'(?P<at>[^"\u201c\u201d()\n\\]*)(?:{_QUOTED})?\s*\)')
# Round a figure the check of an answer did not find (answer_check.mark): its number
# among the marks, then what was written.
MARK_RE = re.compile(r"\x03(\d+)\x03([^\x04]*)\x04")

# After a code: "Rev.AB0", "Rev D", "_Rev.D", "rev. 0".
_REV_RE = re.compile(r"(?<![A-Za-z])Rev(?:ision)?\b\.?\s*[:.]?\s*([A-Z]{0,2}\d{0,2})\b", re.I)
# "p. 21", "pp. 45-46", "page 21", "trang 21", "tr. 21".
_PAGE_RE = re.compile(
    r"(?<![A-Za-z])(?:pp?\.|pp?(?=\s*\d)|pages?\b|trang\b|tr\.)\s*(\d{1,5})", re.I)
# What a label says after the document's name: ", p. 88".
_LABEL_END_RE = re.compile(r"[\s,;(]*(?:\bpp?\.|\bpages?\b|\btrang\b|\btr\.).*$|\.pdf\b.*$", re.I)
_QUOTE_RE = re.compile(r'"([^"\n]{6,200})"|\u201c([^\u201d\n]{6,200})\u201d'
                       r"|\u00ab([^\u00bb\n]{6,200})\u00bb")
_MAX_WORDS = 3
_MAX_TAGS = 8


class DocFile(NamedTuple):
    """One file of the DB, as far as a citation needs it."""
    id: int
    name: str
    path: str                 # relative to BASE_PATH
    revision: str = ""
    latest: bool | None = None    # None: the DB cannot say
    rank: int = 0


class Cite(NamedTuple):
    """A citation: the document, and what it says of the place in it."""
    code: str                 # its number, or the name of a file that has none
    rev: str = ""
    page: int = 0
    words: tuple = ()         # phrases to find on the page
    tags: tuple = ()          # KKS tags, normalised


def codes(text: str) -> list[str]:
    """Document codes named in an answer, in first-mention order."""
    return list(dict.fromkeys(CODE_RE.findall(text or "")))


# ── which file ───────────────────────────────────────────────────────────────

def _order(f: DocFile) -> tuple:
    """The current revision first, one the DB cannot rank next, superseded last."""
    state = 0 if f.latest else 1 if f.latest is None else 2
    return (state, -f.rank, not f.name.lower().endswith(".pdf"), f.name.lower(), f.path)


class DocIndex:
    """The files of a DB by document code.

    Matched on the file name rather than on files.doc_number: that keeps working
    on a DB without the column, and catches the ~3% of files whose name puts a
    sequence number or a note in front of the code.

    measure tells copies apart: given file ids it returns {id: anything equal for
    identical files}. Asked only when a document has two files of one name -- for
    the whole library those columns take 0.6 s to read, the names 0.03."""

    def __init__(self, files: Sequence[DocFile] = (),
                 measure: Callable[[list[int]], dict] | None = None):
        self.files = list(files)
        self._measure = measure
        self._upper = [(" ".join(f.name.upper().split()), f) for f in self.files]
        self._by_id = {f.id: f for f in self.files}
        self._found: dict[str, list[DocFile]] = {}

    def __len__(self) -> int:
        return len(self.files)

    def by_id(self, file_id) -> DocFile | None:
        return self._by_id.get(file_id)

    def find(self, code: str) -> list[DocFile]:
        """The files a code names, the one to open first; [] when it names none,
        or so many that it is no citation."""
        code = code.upper()
        if code not in self._found:
            ends = re.compile(re.escape(code) + r"(?![A-Z0-9])")
            hits = [f for name, f in self._upper if code in name and ends.search(name)]
            self._found[code] = ([] if len(hits) > MAX_FILES
                                 else self._fold(sorted(hits, key=_order)))
        return self._found[code]

    def _fold(self, files: list[DocFile]) -> list[DocFile]:
        """Copies of one file in several folders, once."""
        names = [f.name.lower() for f in files]
        twice = [f.id for f, name in zip(files, names) if names.count(name) > 1]
        sizes = self._measure(twice) if twice and self._measure else {}
        out, seen = [], set()
        for f, name in zip(files, names):
            same = (name, sizes.get(f.id))
            if same not in seen:
                seen.add(same)
                out.append(f)
        return out

    def named(self, text: str) -> str:
        """The document a citation names, as find() takes it: the number in it, or
        the name of a file that carries none. "" when this DB has no such one."""
        code = next((c for c in codes(text) if self.find(c)), "")
        if code:
            return code
        name = _LABEL_END_RE.sub("", " ".join(text.split())).strip(" ,;").upper()
        if len(name) < 5:
            return ""
        hits = self.find(name)
        # "Motor List" is part of several names and the name of none.
        return name if len(hits) == 1 or any(
            " ".join(os.path.splitext(f.name)[0].upper().split()) == name for f in hits) else ""

    def pick(self, code: str, rev: str = "") -> DocFile | None:
        """The file to open for a citation: of the revision it names when the DB
        has that one, for its page number is that revision's; else the current."""
        files = self.find(code)
        rev = rev.upper()
        if rev:
            for f in files:
                if f.revision.upper() == rev:
                    return f
        return files[0] if files else None


def short_name(code: str) -> str:
    """"GEN-30055" for VP1-C-L1-I-GEN-30055: what a progress line has room for."""
    parts = code.split("-")
    return "-".join(parts[-2:]) if len(parts) > 4 else code


# ── what a line says ─────────────────────────────────────────────────────────

def _rev(text: str) -> str:
    m = _REV_RE.search(text)
    return m.group(1).upper() if m else ""


def _page(text: str) -> int:
    m = _PAGE_RE.search(text)
    return int(m.group(1)) if m else 0


def _tags(text: str) -> tuple:
    found = (kks.norm(m.group(0)) for m in kks.KKS_RE.finditer(text))
    return tuple(dict.fromkeys(t for t in found if len(t) >= 12))[:_MAX_TAGS]


def _quotes(text: str) -> tuple:
    found = (next(g for g in m.groups() if g) for m in _QUOTE_RE.finditer(text))
    return tuple(q.strip() for q in found if len(q.split()) >= 2)[:_MAX_WORDS]


def read(text: str, index: DocIndex, context: str = "",
         before: Cite = Cite("")) -> tuple[str, list[tuple[str, Cite | None]]]:
    """The line with each citation taken out, and what was taken out.

    Returns (text, items): a citation is replaced in text by \\x02<n>\\x02, n
    its place in items, each (the words to show, Cite). A link the agent wrote
    round no document this DB holds comes back as (its label, None), so the
    markup never reaches the screen. A code that leads to no file -- an external
    standard, a typo, a part number that looks like one -- stays as it is, and
    nothing is said of it. A link that gives only a page ("[p. 4](doc:4)") is of
    the document linked before it on the line, or else of before, the one the lines
    above ended with (Reader). context is the whole of what the
    line belongs to, when that is more: a block quote, whose source is often on
    the line under the words."""
    items: list[tuple[str, Cite | None]] = []
    context = plain(context or text)

    def keep(shown: str, cite: Cite | None) -> str:
        items.append((shown, cite))
        return f"\x02{len(items) - 1}\x02"

    def written(m: re.Match) -> str:
        nonlocal before
        label = m.group("label").replace("`", "").replace("*", "").strip()
        code, rev = index.named(label) or index.named(m.group("at")), _rev(label)
        if not code and _PAGE_RE.match(label):
            code, rev = before.code, before.rev
        if not code:
            return keep(label, None)
        rest = CODE_RE.sub(" ", m.group("at"))
        number = re.search(r"\d{1,5}", rest)
        words = (m.group("words") or "").strip()
        tags = _tags(words) or _tags(context)
        before = Cite(code, rev, int(number.group(0)) if number else _page(label),
                      (words,) if words else _quotes(context), tags)
        return keep(label, before)

    text = LINK_RE.sub(written, text)
    found = [m for m in CODE_RE.finditer(text) if index.find(m.group(1))]
    out, end = [], 0
    for i, m in enumerate(found):
        # What follows the code, up to the next one, is about this one.
        stop = found[i + 1].start() if i + 1 < len(found) else len(text)
        after = text[m.end():min(stop, m.end() + 120)].replace("`", " ").replace("*", " ")
        after = after.split("\x02", 1)[0]
        out += [text[end:m.start()],
                keep(m.group(1), Cite(m.group(1), _rev(after[:24]), _page(after),
                                      _quotes(context), _tags(context)))]
        end = m.end()
    out.append(text[end:])
    return "".join(out), items


class Reader:
    """read() over the lines of one answer, in order. In a table of one list the
    agent names the list once and then writes "[p. 28](doc:28 ...)" row after row,
    which was dead text on every row but the first."""

    def __init__(self, index: DocIndex):
        self.index = index
        self.before = Cite("")

    def read(self, text: str, context: str = "") -> tuple[str, list[tuple[str, Cite | None]]]:
        text, items = read(text, self.index, context, self.before)
        self.before = next((c for _shown, c in reversed(items) if c), self.before)
        return text, items


# The header of a table's column of page numbers, for the codes in its rows.
_PAGE_HEAD_RE = re.compile(r"^(?:pages?|pp?\.?|trang|tr\.?)$", re.I)


def page_column(head: Sequence[str]) -> int:
    """Which column of a table gives the page of the document in its row, or -1."""
    return next((i for i, c in enumerate(head) if _PAGE_HEAD_RE.match(c.strip("*_ "))), -1)


def cited(text: str, index: DocIndex) -> list[str]:
    """The documents an answer cites, as find() takes them, each once."""
    return list(dict.fromkeys(c.code for _shown, c in read(text or "", index)[1] if c))


def plain(text: str) -> str:
    """The text with the citation links reduced to what they show: for a file the
    answer is written into, a search snippet, the text as it streams in."""
    return MARK_RE.sub(r"\2", LINK_RE.sub(lambda m: m.group("label"), text or ""))


# ── the link ─────────────────────────────────────────────────────────────────

def href(cite: Cite) -> str:
    """The link target that carries a citation. Kept whole in the link, so an
    answer reopened from the history needs nothing beside its own text."""
    parts = [f"r={quote(cite.rev, safe='')}"] if cite.rev else []
    if cite.page:
        parts.append(f"p={cite.page}")
    parts += [f"q={quote(w, safe='')}" for w in cite.words]
    parts += [f"t={quote(t, safe='')}" for t in cite.tags]
    return SCHEME + quote(cite.code, safe="") + ("?" + "&".join(parts) if parts else "")


def parse_href(link: str) -> Cite:
    code, _, query = link[len(SCHEME):].partition("?")
    got = parse_qs(query)
    page = (got.get("p") or ["0"])[0]
    return Cite(unquote(code), (got.get("r") or [""])[0], int(page) if page.isdigit() else 0,
                tuple(got.get("q") or ()), tuple(got.get("t") or ()))
