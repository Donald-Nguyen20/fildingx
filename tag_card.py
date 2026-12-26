"""tag_card.py -- what the app's Properties panel knows about one KKS tag, as JSON.

Companion to db_query.py. That one searches the documents' text; this one hands
over what the app itself reads out of the plant's lists and control logic for a
tag: its rated values and what feeds it (core/tag_data.py), the trip, interlock
and alarm points of the instruments on it (core/tag_measures.py), what stops it
or keeps it from starting in the DCS (core/tag_dcs.py), its data sheets
(core/tag_sheets.py) and the like machines beside it (core/tag_twin.py). An agent left to search for these with SQL took the limits
from a commissioning procedure's acceptance table and missed one of a pump's
three trips; read here they take a few seconds and are the lists' own.

Usage:
    python tag_card.py "<db path>" <tag> [dcs folder]

    tag  one whole KKS tag with its equipment part, "10LCB10AP010".

Prints one JSON object; failures are {"error": ...} with a non-zero exit, as
db_query and logic_query do. Read-only.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def _files(db: str) -> dict:
    """{path relative to BASE_PATH: files.id}."""
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        return {p: i for i, p in conn.execute(
            "SELECT id, path FROM files WHERE name != 'BASE_PATH'")}
    finally:
        conn.close()


def _name(doc: str) -> str:
    """A document as an answer cites it: its number and revision, or the name of a
    file that has none."""
    from core import doc_naming
    found = doc_naming.parse(doc)
    if not found:
        return os.path.splitext(doc)[0]
    return f"{found.doc_id} Rev {found.revision}" if found.revision else found.doc_id


def _places(pages) -> list:
    """List pages as an answer cites them, those of one list together."""
    by_doc = {}
    for doc, _path, page in pages:
        by_doc.setdefault(_name(doc), []).append(str(page))
    return [f"{doc} p. {', '.join(nos)}" for doc, nos in by_doc.items()]


def _unit(text: str) -> str:
    return re.sub(r"\bdeg\.?\s?C\b", "\u00b0C", text)


def _point(key) -> str:
    text = f"{key.label} {key.value}"
    return _unit(f"{text} ({key.note})" if key.note else text)


def _names(conn, tag: str, ids: dict) -> list:
    """What the documents' text calls a tag that no list names."""
    from core import tag_twin
    return [{"text": line.text, "source": f"{_name(line.doc)} p. {line.page}",
             "file_id": ids.get(line.path)} for line in tag_twin.lines(conn, tag)]


def _twins(db: str, tag: str, named: bool, ids: dict) -> dict:
    """The card's "named_in_text" and "twins": the like machines of the plant,
    with what the documents call the twin's when nothing names the tag itself."""
    from core import tag_twin
    out = {}
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        own = [] if named else _names(conn, tag, ids)
        if own:
            out["named_in_text"] = own
        rows = []
        for twin in tag_twin.twins(conn, tag):
            row = {"tag": twin.tag, "alike": f"{twin.alike:.0%}"}
            if not named and not own:
                words = _names(conn, twin.tag, ids)
                if words:
                    row["named_in_text"] = words
            rows.append(row)
        if rows:
            out["twins"] = {
                "note": "The same equipment of a like machine. What only its documents give "
                        "is the twin's: say so when you use it.", "items": rows}
    finally:
        conn.close()
    return out


def tag_card(db: str, typed: str, folder: str = "") -> dict:
    from core import tag_data, tag_dcs, tag_measures, tag_sheets
    if not os.path.isfile(db):
        return {"error": f"No database at {db}"}
    tag = tag_data.tag_of(typed)
    if not tag:
        return {"error": f"{typed!r} is not one whole KKS tag with its unit and equipment "
                         "part, such as 10LCB10AP010. Find the tag in kks_tags first."}
    ids = _files(db)

    def at(row) -> dict:
        return {"source": f"{_name(row.doc)} p. {row.page}", "file_id": ids.get(row.path)}

    card = tag_data.gather(db, tag)
    out = {"tag": tag, "kind": card.kind, "description": card.description,
           "values": [{"what": k.label, "value": _unit(k.value),
                       **({"note": _unit(k.note)} if k.note else {}), **at(k.row)}
                      for k in card.keys]}

    # An instrument or a valve has no instruments of its own: as in the panel.
    if tag_data.describe(tag)[1] not in ("measurement", "valve"):
        found = tag_measures.find(db, tag, True, folder)
        rows = []
        for m in found.items:
            row = {"tag": m.tag}
            if m.description:
                row["name"] = m.description
            row["points"] = [f"{signal}: {_point(k)}" if signal else _point(k)
                             for signal, keys in m.signals for k in keys]
            if m.keys:
                row.update(at(m.keys[0].row))
            if m.also:
                row["also_in"] = _places(m.also)
            if m.dcs:
                row["dcs_alarm"] = f"{_unit(m.dcs)} ({m.dcs_where})"
            rows.append(row)
        out["measurements"] = {
            "section": found.section,
            "note": "The instruments of the system section, which may hold a second machine."
                    + (" The lists give Unit 1's tags only: these are its twin's."
                       if found.twin else ""),
            "items": rows}

    if folder:
        try:
            conditions, why = tag_dcs.logic(folder, tag)
        except Exception as exc:                    # noqa: BLE001 -- the lists still count
            conditions, why = [], f"{type(exc).__name__}: {exc}"
        out["dcs_logic"] = [
            {"what": c.label, "logic": _unit(c.text), "signal": c.name, "ref": c.ref,
             "where": ", ".join(v for v in (c.cpu.replace("_", " "),
                                            f"sheet {c.sheet}" if c.sheet else "") if v)}
            for c in conditions]
        if why:
            out["dcs_logic_note"] = why

    out["data_sheets"] = [
        {"tag": s.tag, "document": _name(s.doc), "file_id": ids.get(s.path),
         "pages": [p.page for p in s.spots][:12]}
        for s in tag_sheets.find(db, tag, card.cited)]
    out.update(_twins(db, tag, bool(card.description), ids))
    return out


def main() -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    args = sys.argv[1:]
    if not 2 <= len(args) <= 3:
        out = {"error": 'Usage: tag_card.py "<db path>" <tag> ["<dcs folder>"]'}
    else:
        try:
            out = tag_card(*args)
        except Exception as exc:                    # noqa: BLE001 -- report, don't crash
            out = {"error": f"{type(exc).__name__}: {exc}"}
    print(json.dumps(out, ensure_ascii=False, indent=1))
    sys.exit(1 if "error" in out else 0)


if __name__ == "__main__":
    main()
