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

LOTS = {
    "L1": "Boiler & Fuel",
    "L2": "Turbine & Generator",
    "L3": "Balance of Plant",
    "L4": "Civil / Common",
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

    @property
    def discipline_label(self) -> str:
        return DISCIPLINES.get(self.discipline.upper(), "")

    @property
    def lot_label(self) -> str:
        return LOTS.get(self.scope.upper(), "")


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
