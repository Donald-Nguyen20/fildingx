"""
core/tag_twin.py — the like machine beside a tag's own, and what the documents
call a tag no list names.

The plant is built in trains: the oil conditioner of BFP turbine B (10XAV81) is
that of turbine A (10XAV71) over again, and a system description often writes out
the valves of the first only: "10XAV71AA009: BFPT A OIL CONDITIONER FILTER PUMP
INLET VALVE". Asked about 10XAV81AA009, Data Brain searched for that tag alone
and answered that no document names the valve.

A twin is told by what stands in the system, not by its number: the two systems
have the same letters, both have the equipment part asked about, and of all the
equipment parts either of them has, at least ALIKE stand in both. Measured on
the library (2026-12-26): 10XAV81 and 10XAV71 share 88 %, the condensate pumps
10LCB10 and 10LCB20 83 %, the forced draft fans 93 %, the five mills 99-100 %,
the circulating water pumps 82 %, the turbine-driven feed pumps 66 %; the
motor-driven one shares 43 % with them, the booster pumps 25 % with the
condensate pumps, and other systems that only have a tag in common 0-15 %.

Qt-free; the database is only read.
"""
import re
from typing import NamedTuple

from core import kks, picture_pages, tag_data

ALIKE = 0.6             # of the parts of either system, how many stand in both
FEWEST = 12             # parts in common: two short pipes with three valves are no twins
TWINS_MAX = 4           # a mill has four
LINES_MAX = 2
LINE_CHARS = 140
SAME_WORDS = 4          # two lines that begin with the same four words name it alike
_WORD = re.compile(r"[A-Za-z]{3,}")
# A cable list goes on with the drawings' numbers, not with a name:
# "10LAC60AA201 VP1-C-L2- I-GEN- 00034 (7K6S0748)". An OPC item list goes on with a
# signal's suffix, "10XAV12AP001.sts": the card gives the DCS name by itself.
_NO_NAME = re.compile(r"\W*VP1\s*-|\.[a-z]")


class Twin(NamedTuple):
    tag: str            # normalised
    alike: float        # 0.88


class Line(NamedTuple):
    text: str           # "10XAV71AA009: BFPT A OIL CONDITIONER FILTER PUMP INLET VALVE"
    doc: str
    path: str
    page: int


def _parts(conn, section: str) -> set:
    """The equipment parts ("AA009") that stand in a system."""
    return {p for p, in conn.execute(
        "SELECT DISTINCT substr(tag_norm, 8, 5) FROM kks_tags "
        "WHERE tag_norm GLOB ? AND length(tag_norm) >= 12", (section + "*",))}


def twins(conn, tag: str) -> list:
    """[Twin] of a whole tag, the most alike first."""
    tag = tag[:12]
    section, part = tag[:7], tag[7:]
    others = {t[:7] for t, in conn.execute(
        "SELECT DISTINCT substr(tag_norm, 1, 12) FROM kks_tags WHERE tag_norm GLOB ?",
        (f"{section[:5]}[0-9][0-9]{part}*",))} - {section}
    if not others:
        return []
    mine, out = _parts(conn, section), []
    for other in others:
        theirs = _parts(conn, other)
        shared = len(mine & theirs)
        if shared >= FEWEST and shared / len(mine | theirs) >= ALIKE:
            out.append(Twin(other + part, shared / len(mine | theirs)))
    return sorted(out, key=lambda t: (-t.alike, t.tag))[:TWINS_MAX]


def _named(body: str, tag: str) -> str:
    """The words that follow tag on its line, tag first; "" when another tag
    follows at once, as in a list of tags or a drawing's text, or no words do."""
    for m in kks.KKS_RE.finditer(body):
        if kks.norm(m.group(0)) != tag:
            continue
        rest = body[m.end():m.end() + LINE_CHARS].split("\n")[0]
        rest = rest[:next((n.start() for n in kks.KKS_RE.finditer(rest)), len(rest))]
        if _NO_NAME.match(rest):
            continue
        # Two words, and no garble: a scanned report's own text layer had
        # "10LCB10AP010 EXTRACT10N ch\u53e3cn\u3045ng dOI".
        if len(_WORD.findall(rest)) >= 2 and sum(c.isascii() for c in rest) >= 0.9 * len(rest):
            return f"{m.group(0)}{rest}".strip()
    return ""


def lines(conn, tag: str, latest_only: bool = True) -> list:
    """[Line] in which a document's text says what a tag is, each wording once.
    Pages read by OCR are left out: the words beside a tag on a drawing are
    another label's as often as its own. Of one with only a picture read, its own
    text stands."""
    out, seen, mark = [], set(), picture_pages.MARK
    for body, doc, path, page in conn.execute(
            f"""SELECT c.content, f.name, f.path, k.page
                FROM kks_tags k JOIN chunks c ON c.id = k.chunk_id JOIN files f ON f.id = k.file_id
                WHERE k.tag_norm = ? AND k.page IS NOT NULL AND f.name != 'BASE_PATH'
                  AND (NOT EXISTS (SELECT 1 FROM tag_boxes b
                                   WHERE b.file_id = k.file_id AND b.page = k.page)
                       OR EXISTS (SELECT 1 FROM chunks i WHERE i.file_id = k.file_id
                                  AND i.page_start = k.page AND i.id >= c.id
                                  AND instr(i.content, ?) > 0))
                  {tag_data.latest_sql(latest_only)}
                ORDER BY f.name, k.page LIMIT 200""", (tag[:12], mark)):
        text = _named(body.partition(mark)[0], tag[:12])
        wording = " ".join(_WORD.findall(text)[:SAME_WORDS]).upper()
        if text and wording not in seen:
            seen.add(wording)
            out.append(Line(text, doc, path, page))
            if len(out) == LINES_MAX:
                break
    return out
