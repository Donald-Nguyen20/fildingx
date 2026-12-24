"""
core/page_tags.py — the KKS tags on one page of a document, by what they are.

DB Search lists them under the preview, whatever page it shows: a P&ID page
carries 60 to 100 (the condensate extraction pump's P&ID: 63, 100, 75 and 82
on its four pages). A click on one marks it on the page and shows what the
lists say about it in the Properties panel.

The tags are those Create DB indexed for the page: kks_tags, from its text or
its OCR, and tag_boxes, the places OCR or the text layer's labels gave. Each
is listed once, a signal ("...CT001XQ01") under its equipment's tag, and the
list is grouped by the equipment code in the tag (tag_data.describe): pumps,
valves, temperatures and the rest. A system code alone ("10LCB10") names no
one thing and is left out. Qt-free; the database is only read.
"""
import sqlite3
from typing import NamedTuple

from core import tag_data

# The groups, in the order shown: the machines, what holds or treats the
# medium, the valves, then the measurements; piping, orifices and the rest
# last. Each is an equipment code tag_data knows the name of.
ORDER = ("AP", "AN", "AE", "AF", "AJ", "AM", "BB", "AC", "AT", "AA", "AB",
         "CT", "CP", "CL", "CF", "CY", "CG", "CS", "CQ", "CE", "BR", "BP")
OTHER = "Other"


class PageTags(NamedTuple):
    page: int
    groups: tuple       # ((label, (tag, ...)), ...) in ORDER, OTHER last
    total: int          # tags in all


def group(tags) -> tuple:
    """((label, (tag, ...)), ...) of normalised 12-character tags."""
    by_code = {}
    for tag in sorted(set(tags)):
        code = tag[7:9]
        by_code.setdefault(code if code in ORDER else OTHER, []).append(tag)
    out = []
    for code in ORDER + (OTHER,):
        if code in by_code:
            label = OTHER if code == OTHER else tag_data.describe(by_code[code][0])[0]
            out.append((label, tuple(by_code[code])))
    return tuple(out)


def find(db_path: str, rel_path: str, page: int) -> PageTags:
    """The tags indexed for one page of the file at rel_path (as files.path
    holds it), grouped. No tags for a file the database does not hold."""
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        row = conn.execute("SELECT id FROM files WHERE path = ?", (rel_path,)).fetchone()
        if row is None:
            return PageTags(page, (), 0)
        tags = {t[:12] for t, in conn.execute(
            "SELECT DISTINCT tag_norm FROM kks_tags WHERE file_id = ? AND page = ? "
            "AND length(tag_norm) >= 12", (row[0], page))}
        try:
            tags |= {t[:12] for t, in conn.execute(
                "SELECT DISTINCT tag_norm FROM tag_boxes WHERE file_id = ? AND page = ? "
                "AND length(tag_norm) >= 12", (row[0], page))}
        except sqlite3.OperationalError:
            pass                        # a database from before tag_boxes
    finally:
        conn.close()
    tags = {t for t in tags if tag_data.tag_of(t)}
    return PageTags(page, group(tags), len(tags))
