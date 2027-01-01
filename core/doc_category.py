"""
core/doc_category.py — what a document is for: a P&ID, piping, logic, a manual...

DB Search lists its results by these, in the order of CATEGORIES, so a search
for a piece of plant reads as its P&IDs, then its piping, its logic, its
instruments, its manuals. File Search lists its own by the same rules, from
the name and folder alone (classify_name). Qt-free; the database is only read.

Where the answer comes from, in this order:

1. A folder that holds one kind of document whatever the titles say:
   training material ("Training" in the folder or the name) is training
   whatever it teaches, and the Commissioning folder's "IO Signal Check for
   DCS" is a commissioning record, not an I&C document.
2. The title in the file name. The plant's drawings carry it after the
   document number ("VP1-C-L3-R-HT-00104-Rev.AB0 P&ID FLUE GAS SYSTEM.pdf"),
   and it is the most reliable signal there is: a title says what the
   document is, where its text only says what it mentions.
3. The 12_O&M folder, when the name has no title or the title matched no
   rule. Only then: that folder also holds vendor drawings and lists.
4. The first page's text, for a file whose name has no title and whose folder
   says nothing.
5. The discipline letter of the document number (I, P, E...).

Measured on the plant library (7,883 files, 2026-12-21): training 542, the
title about 6,100, the folder 470, the discipline and the first page the
rest; 47 were left in Other, most of them material catalogues. A random
sample of each group read right for P&ID, Piping and Logic; the weak spots
are vendor files in 12_O&M (a spare parts list is a Manual by folder unless
its title says otherwise) and drawings whose title names only the equipment.

The rules are tried in order and the first match wins, so the order is part
of the rule: a title that says commissioning comes before Logic
("Commissioning Procedure - Sequence Master" is a procedure); Logic before Manual ("Control Operation & Sequence
Description" is logic); Manual before the rest ("O&M Manual for Control Valve"
is a manual); Commissioning before the disciplines (a test report for an MCC
is a test); Piping before Instruments ("Instrument Air Piping Layout" is
piping); Instruments before Electrical (a loop wiring diagram is I&C); and the
civil words before Equipment, so a foundation calculation is structure while
a strength calculation is equipment.
"""
import re
from typing import NamedTuple


class Category(NamedTuple):
    key: str
    label: str
    picture: str                    # its name in ui/icons.py
    tint: str
    tip: str


# The display order. DCS is not a document category: it is the place DB
# Search shows the signals of the DCS logic itself, right after the drawings.
CATEGORIES = (
    Category("pid", "P&ID", "ruler", "#1e6fd0",
             "Piping and instrument diagrams, process flow diagrams"),
    Category("piping", "Piping", "pipe", "#0d8a86",
             "Isometrics, spools, piping arrangements, line and valve lists, supports"),
    Category("logic", "Logic", "gate", "#6d52cf",
             "Logic diagrams, interlocks, sequences, control descriptions"),
    Category("dcs", "Logic in the DCS", "gate", "#6d52cf",
             "Signals in the DCS logic itself whose name holds the keyword.\n"
             "Click one to open the logic sheet that makes it."),
    Category("instrument", "Instruments", "gauge", "#2d8c47",
             "Instrument lists and data, control valves, hook-ups, loop diagrams,\n"
             "DCS / PLC cabinets, I/O and set point lists"),
    Category("manual", "Manuals", "book", "#a05a1d",
             "O&M and instruction manuals, system descriptions, handbooks"),
    Category("equipment", "Equipment", "cog", "#566a80",
             "Vendor drawings of equipment: outlines, sections, assemblies,\n"
             "data sheets, calculations, spare parts"),
    Category("electrical", "Electrical", "zap", "#c58208",
             "Single line diagrams, schematics, wiring, cables, switchgear, lighting"),
    Category("commissioning", "Commissioning", "flask", "#bb3f7c",
             "Procedures, tests and records, check lists, inspections"),
    Category("layout", "Layout", "building", "#8b5f8f",
             "Layouts, general arrangements, plans, sections, foundations, buildings"),
    Category("training", "Training", "school", "#2f86a8", "Training material"),
    Category("other", "Other", "file-text", "#7c8798", "Documents no rule recognised"),
)
BY_KEY = {c.key: c for c in CATEGORIES}
RANK = {c.key: i for i, c in enumerate(CATEGORIES)}

# First match wins; see the module docstring for why the order matters.
_RULES = tuple((key, re.compile(rx)) for key, rx in (
    ("pid", r"\bP\s*(&|AND)\s*I\s*D\b|\bP\s*(&|AND)\s*I\s+DIAGRAM|\bPID\s+(OF|FOR)\b"
            r"|PIPING\s+(AND|&)\s+INSTRUMENT\w*\s+DIAGRAM|\bPFD\b|PROCESS\s+FLOW|FLOW\s+DIAGRAM"),
    ("commissioning", r"COMMISSIONING|START\s+MASTER|STOP\s+MASTER|SEQUENCE\s+MASTER"),
    ("logic", r"LOGIC|INTERLOCK|\bSAMA\b|SEQUENCE|CAUSE\s*(AND|&)\s*EFFECT"
              r"|CONTROL\s+(PHILOSOPHY|DESCRIPTION|NARRATIVE)"),
    ("manual", r"MANUAL|OPERATION\s+(AND|&)\s+MAINTENANCE|\bO\s*&\s*M\b|\bIOM\b"
               r"|INSTRUCTION|HANDBOOK|DESCRIPTION|PHILOSOPHY|CONCEPT|\bSD\s+FOR\b"),
    ("commissioning", r"PROCEDURE|\bTEST|CHECK\s*LIST|INSPECTION|PUNCH"),
    ("piping", r"ISOMETRIC|SPOOL|PIPING|PIPE\s*(LINE|RACK|SUPPORT|ROUTING|LIST)"
               r"|LINE\s+LIST|HANGER|VALVE\s+LIST"),
    ("instrument", r"INSTRUMENT|CONTROL\s+VALVE|HOOK[\s-]*UP|LOOP\s+DIAGRAM|TRANSMITTER"
                   r"|ACTUATOR|POSITIONER|\bDCS\b|\bPLC\b|\bACS\b|CABINET|\bI\s*/?\s*O\s+LIST"
                   r"|\bOPC\b|ANALY[SZ]ER|FLOW\s*METER|GAUGE|SET\s*POINT"),
    ("electrical", r"SINGLE\s+LINE|ONE\s+LINE|\bSLD\b|SCHEMATIC|WIRING|CABLE|\bMCC\b"
                   r"|SWITCHGEAR|\bSWGR\b|TRANSFORMER|EARTHING|GROUNDING|LIGHTING|LIGHTNING"
                   r"|ILLUMINATION|CIRCUIT\s+BREAKER|\bUPS\b|BATTERY|FIRE\s+(DETECTION|ALARM)"),
    # Civil words before Equipment, so a foundation calculation is structure.
    ("layout", r"FOUNDATION|\bPILES?\b|STRUCTURE|STRUCTURAL|BUILDING|STEEL|CONCRETE"
               r"|\bROOF|\bSECTOR\b"),
    ("equipment", r"OUTLINE|ASSEMBLY|SECTIONAL|SECTION\s+DRAWING\s+(FOR|OF)\b|STRENGTH"
                  r"|CALCULATION|PERFORMANCE\s+CURVE|SPARE\s+PART|NAME\s*PLATE|DATA\s*SHEET"
                  r"|GREASE"),
    ("layout", r"LAYOUT|ARRANGEMENT|\bPLAN\b|ELEVATION|SECTION|DETAIL|\bWALL|\bFLOOR"),
))

# Folders whose every file is one kind of document, whatever its title says,
# and one that speaks only when the title does not (see the docstring).
_OWN_FOLDERS = (
    ("training", re.compile(r"TRAINING")),
    ("commissioning", re.compile(r"COM+IS+IONING")),   # the library spells it "Comissioning"
)
_FOLDERS = (
    ("manual", re.compile(r"(^|[\\/])12_O&M")),
)

# The discipline letter of a VP1 document number, when nothing else spoke.
# R (process) and Q (quality) are left out: neither says what a file is.
_BY_DISCIPLINE = {"P": "piping", "I": "instrument", "E": "electrical", "M": "equipment",
                  "G": "manual", "F": "commissioning", "A": "layout", "C": "layout"}

# The document number and the revision after it, as the library writes them:
# "VP1-C-L3-R-HT-00104-Rev.AB0", "VP1-C-L1-P-HJF-25009 Rev.AB0", "..._AB0_".
_DOC_NUMBER = re.compile(
    r"VP1[-_][\w.]+?[-_]L\d[-_]\w[-_]\w+[-_]\d{5}([-_ ]*(REV)?[._ ]*\w{1,4})?", re.I)
_PAGE_TEXT_MAX = 3000


def title_of(name: str) -> str:
    """The title in a file name: what is left once the extension, the document
    number and its revision are taken off, or "" when that leaves fewer than
    two words ("VP1-C-L3-G-HNC-50056-Rev.D.pdf" has no title)."""
    text = re.sub(r"\.\w{2,4}$", "", name or "")
    text = _DOC_NUMBER.sub(" ", text)
    text = re.sub(r"[_\-]+", " ", text).strip()
    return text if len(re.findall(r"[A-Za-z]{3,}", text)) >= 2 else ""


def _match(text: str):
    for key, rx in _RULES:
        if rx.search(text):
            return key
    return None


def _folder(path: str, folders=_FOLDERS):
    up = (path or "").upper()
    for key, rx in folders:
        if rx.search(up):
            return key
    return None


def _own_folder(name: str, path: str):
    if _OWN_FOLDERS[0][1].search((name or "").upper()):    # "Training" in the name
        return "training"
    return _folder(path, _OWN_FOLDERS)


def needs_page_text(name: str, path: str) -> bool:
    """Whether classify would look at the first page: neither the name nor
    the folder says anything."""
    return not (_own_folder(name, path) or title_of(name) or _folder(path))


def classify(name: str, path: str, discipline: str = "", page_text: str = "") -> str:
    """The key of the category a file belongs to (see the module docstring)."""
    key = _own_folder(name, path)
    if key:
        return key
    title = title_of(name)
    if title:
        key = _match(title.upper())
        if key:
            return key
    key = _folder(path)
    if key:
        return key
    if not title and page_text:
        key = _match(page_text[:_PAGE_TEXT_MAX].upper())
        if key:
            return key
    return _BY_DISCIPLINE.get((discipline or "").strip().upper(), "other")


def classify_name(name: str, path: str) -> str:
    """The key of the category of a file known only by its name and path, as
    File Search knows one: the discipline from its document number
    (core/doc_naming, which reads the EPC contractor's numbers as well), and
    no first page. On the plant library (2026-12-22) 7,853 of 7,883 files land
    where DB Search puts them, in 0.2 s for all of them. Of the 30 others, 21
    have no title in their name ("VP1-1-L2-E-BAW-00001_AB0.pdf"), so DB Search
    reads their first page where this goes by the discipline letter; 9 carry
    an EPC number ("VP1-C-EPC-M-H-00505"), whose discipline Create DB does not
    read, so DB Search leaves them in Other."""
    from core import doc_naming
    doc = doc_naming.parse(name or "")
    return classify(name, path, doc.discipline if doc else "")


def categorize(conn, files) -> dict:
    """{file id: category key} for files, a list of (id, name, path) in a
    Create DB database open on conn. Reads the discipline of each, and the
    first page's text only of those whose name and folder say nothing."""
    files = list(files)
    out = {}
    for start in range(0, len(files), 500):            # under SQLite's 999 variables
        part = files[start:start + 500]
        ids = [f[0] for f in part]
        marks = ",".join("?" * len(ids))
        discipline = dict(conn.execute(
            f"SELECT id, discipline FROM files WHERE id IN ({marks})", ids))
        want = [f[0] for f in part if needs_page_text(f[1], f[2])]
        text = {}
        if want:
            marks = ",".join("?" * len(want))
            for fid, content in conn.execute(
                    f"SELECT file_id, content FROM chunks WHERE file_id IN ({marks}) "
                    "AND page_start = 1 ORDER BY file_id, chunk_index", want):
                if len(text.get(fid, "")) < _PAGE_TEXT_MAX:
                    text[fid] = text.get(fid, "") + " " + (content or "")
        for fid, name, path in part:
            out[fid] = classify(name, path, discipline.get(fid) or "", text.get(fid, ""))
    return out
