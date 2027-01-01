"""core/doc_naming.py — read a VP1 document name without asking a model.

Plant filenames follow a published convention:

    VP1-<Unit>-<Scope>-<Discipline>-<System>-<Number>[-<Rev>] <Title>.<ext>
    e.g. VP1-C-L3-G-HNC-50056-Rev.D Operation Manual for IDF.pdf

Everything before the title is recorded fact, not inference: the discipline
letter states which trade the document belongs to, and the number states which
document it *is*. Asking a language model to guess that back out of the text is
slower, costs money, needs a network, and -- measured over 40 real files --
answers differently on each run. Parsing it is exact, instant and repeatable.

What the name does not carry is what the document is *about*: "Electrical" is
in the name, "Cable Schedule" is not. core/doc_category.py tells that, from the
title, the folder and the first page.
"""
from __future__ import annotations

import functools
import re
from dataclasses import dataclass

# The scope field is usually a lot (L1..L4) but the EPC contractor's own
# documents put a word there instead, so it cannot be pinned to "L" + digit.
# Discipline is normally one letter; a handful of names use two (PM). System
# codes run from one character (H) to six. All three widths come from measuring
# the real library rather than from the naming standard, which documents only
# the common case.
_DOC_ID = re.compile(
    r"VP1[-_ ]([A-Z0-9]{1,4})"      # unit
    r"[-_ ]((?:L\d)|[A-Z]{2,4})"    # scope: lot, or a contractor word
    r"[-_ ]([A-Z]{1,2})"            # discipline
    r"[-_ ]([A-Z0-9]{1,6})"         # system code
    r"[-_ ](\d{3,6})",              # document number
    re.IGNORECASE,
)

# Two revision spellings live side by side in the library: an explicit
# "Rev.D" / "_Rev B" / "REV 0", and a bare letter hung straight off the
# document number ("...-GCB-20001-D Operation and Maintenance..."). The bare
# form is why a Rev-only pattern reported "no revision" for whole document sets.
#
# The guard in front of REV is a lookbehind rather than \b because underscore
# counts as a word character: against "..._Rev.B.pdf" there is no word boundary
# at all, so \bREV never matched the underscore-separated spelling.
_REV_EXPLICIT = re.compile(r"(?<![A-Z])REV\.?\s*([A-Z]{1,2}\d{0,2}|\d{1,2})\b", re.IGNORECASE)
_REV_BARE = re.compile(r"^[-_ ]([A-Z]{1,2}\d{0,2}|\d{1,2})(?=[\s_.]|$)", re.IGNORECASE)

# For a list that shows a file: a vendor's own number, which the name begins with
# ("EKC003351E_Regular Inspection of ..."), the revision after a number however it is hung on,
# and the marks between the two and the title.
_VENDOR_ID = re.compile(r"^(?=[^\s_]*\d)[A-Z0-9][A-Z0-9.\-]{4,}[a-z]?(?=[\s_]|$)")
_REV_THERE = re.compile(r"^(?:[-_\s.]+(?:(?:REV[\s._]*)?AB\d(?!\d)|(?:REV[\s._]*(?:[A-Z]{1,2}\d{0,2}|\d{1,2})"
                        r"|R[A-F]|R?\d{1,2}|[A-L](?![ _]O\b))(?=[-_\s.(]|$)))+", re.IGNORECASE)
_WORD = re.compile(r"[^\W\d_]{3}")
_MARKS = " \u00a0-_.,"

DISCIPLINES = {
    "A":  "Architectural",
    "C":  "Civil / Structural",
    "E":  "Electrical",
    "F":  "Commissioning / Testing",
    "G":  "General (O&M, Manual)",
    "I":  "Instrumentation & Control",
    "M":  "Mechanical",
    "P":  "Piping",
    "Q":  "Quality",
    "R":  "Process / PFD",
    "PM": "Project Management",
}

@dataclass(frozen=True)
class DocName:
    """The convention fields of one filename. Absent fields are empty strings."""
    unit:       str
    scope:      str
    discipline: str
    system:     str
    number:     str
    revision:   str

    @property
    def doc_id(self) -> str:
        """The document's identity, revision excluded -- what makes two files
        two copies of one document rather than two documents."""
        return "-".join((f"VP1-{self.unit}", self.scope, self.discipline,
                         self.system, self.number)).upper()


def parse(filename: str) -> DocName | None:
    """Pull the convention fields out of a filename, or None if it has none."""
    match = _DOC_ID.search(filename)
    if not match:
        return None
    unit, scope, discipline, system, number = match.groups()
    return DocName(
        unit=unit.upper(), scope=scope.upper(), discipline=discipline.upper(),
        system=system.upper(), number=number,
        revision=_find_revision(filename, match.end()),
    )


def shown(filename: str) -> tuple[str, str]:
    """(number, title) of a file for a list to show, as its name writes them: the VP1 number,
    else the vendor's, else ""; and what follows it and the revision, or stands before it.
    A name that says nothing else is its own title."""
    stem = filename[:-len(ending[0])] if (ending := re.search(r"\.\w{2,4}$", filename)) else filename
    found = _DOC_ID.search(stem) or _VENDOR_ID.search(stem)
    if not found:
        return "", " ".join(stem.replace("_", " ").split())
    doc = parse(filename)
    rest = stem[found.end():]
    rest = rest[there.end():] if (there := _REV_THERE.search(rest)) else rest
    titles = [" ".join(part.replace("_", " ").split()).strip(_MARKS) for part in (rest, stem[:found.start()].rstrip("( "))]
    return doc.doc_id if doc else found[0], next((t for t in titles if _WORD.search(t)), stem)


@functools.lru_cache(maxsize=4096)
def title(filename: str) -> str:
    """What a row calls a document: its title without its number, beginning with a capital."""
    said = shown(filename)[1]
    return said[:1].upper() + said[1:]


def find_all(text: str) -> list[DocName]:
    """Every document number written in a running text, once each, first seen first.

    The revision is left empty: in prose the next "Rev" may belong to the next
    document, so only parse(), on a file name, reads one."""
    seen, out = set(), []
    for match in _DOC_ID.finditer(text or ""):
        unit, scope, discipline, system, number = (g.upper() for g in match.groups())
        doc = DocName(unit=unit, scope=scope, discipline=discipline,
                      system=system, number=number, revision="")
        if doc.doc_id not in seen:
            seen.add(doc.doc_id)
            out.append(doc)
    return out


def _find_revision(filename: str, after: int) -> str:
    """Read the revision code, whichever of the two spellings was used."""
    tail = filename[after:]
    bare = _REV_BARE.match(tail)
    if bare:
        return bare.group(1).upper()
    explicit = _REV_EXPLICIT.search(tail)
    if explicit:
        return explicit.group(1).upper()
    return ""
