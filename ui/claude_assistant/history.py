"""ui/claude_assistant/history.py -- every Data Brain question and its answer, kept.

An answer that queried the document DB took one to three minutes and a share of
the Claude plan to produce, and until this existed it lived only in the chat
pane: the 🗑 button or closing the app threw it away, and the same question
cost the same again. Each finished turn is now one row here, in every mode, and
opening it again costs nothing.

Kept with the answer is what it rested on, so that a saved answer can be
checked rather than trusted:

* the tool calls -- the SQL the agent ran, the pages it fetched;
* the documents it cited, with the revision each one was at when it answered.
  Reopening an answer compares those against the DB as it is now, because a
  document that has moved on to a newer revision since is the commonest way an
  old answer goes wrong without anything looking different.

Nothing in here is fed back to the model by itself. A saved answer may be wrong,
and quietly reusing it as a premise would carry the error into every answer after
it. One the user opens is on the screen and is what the next question carries on
from (conversation.py): that is asked for, and seen. The diagnosis precedents in
copilot.py remain the only other reuse.

Qt-free on purpose, like web_research.py: rows in, rows out, so it can be
exercised from a plain script. The file is paths.DATABRAIN_HISTORY, in DATA_DIR
beside the program rather than inside it, so an update keeps it -- and it is a
*.db, which .gitignore already keeps out of the public repo. Functions raise on
a storage error; the caller decides how to say so.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import time
from contextlib import closing
from typing import NamedTuple

import paths
from ui.claude_assistant import citations

_SCHEMA = """
CREATE TABLE IF NOT EXISTS turns (
    id          INTEGER PRIMARY KEY,
    asked_at    REAL    NOT NULL,             -- unix time the question was sent
    mode        TEXT    NOT NULL,             -- chat|diagnose|trend|report|quickcard|workpackage|web
    question    TEXT    NOT NULL,
    answer      TEXT    NOT NULL DEFAULT '',  -- markdown, as the agent wrote it
    status      TEXT    NOT NULL DEFAULT 'ok',-- ok | error | stopped
    error       TEXT    NOT NULL DEFAULT '',
    seconds     REAL,                         -- question to finished answer
    db_path     TEXT    NOT NULL DEFAULT '',
    db_mtime    REAL,                         -- the DB file's time when it answered
    dcs_folder  TEXT    NOT NULL DEFAULT '',
    cited       TEXT    NOT NULL DEFAULT '[]',-- [{code, path, doc_id, revision}]; revision =
                                              -- the document's latest when it answered
    tools       TEXT    NOT NULL DEFAULT '[]',-- [[name, input], ...]
    output_path TEXT    NOT NULL DEFAULT '',  -- the .docx a report/card/package made
    extra       TEXT    NOT NULL DEFAULT '{}',-- per mode: diagnosis, web audit, ...
    search_text TEXT    NOT NULL DEFAULT ''   -- question + answer, casefolded
);
CREATE INDEX IF NOT EXISTS idx_turns_asked ON turns(asked_at);
PRAGMA user_version = 1;
"""

# A turn that ran away with its tools is still worth keeping, but not a
# megabyte of arguments: the calls are there to show what was asked of the DB.
_TOOLS_MAX = 300
_TOOL_ARG_MAX = 4000

# Search matches against search_text, the question and answer casefolded by
# Python when the turn is saved: that is what makes "Bơm" find "BƠM", which
# SQLite's own LIKE and lower() cannot (they fold ASCII only), and a substring
# test rather than words is what lets "PAC01" find 10PAC01AP001. Measured on
# 5,000 synthetic turns of 8 KB: folding at search time, through a Python SQL
# function, took 0.3-0.4 s a search; the stored column takes 0.10-0.20 s (most
# of it snippets for the 500 rows a common word returns). Twice the text on
# disk is the price -- 92 MB at those 5,000 answers.
LIST_LIMIT = 500

_ready: set[str] = set()


def _path() -> str:
    return paths.DATABRAIN_HISTORY


def _fold(text) -> str:
    return (text or "").casefold()


def _connect() -> sqlite3.Connection:
    path = _path()
    conn = sqlite3.connect(path, timeout=5)
    if path not in _ready:
        conn.executescript(_SCHEMA)
        _ready.add(path)
    return conn


class Entry(NamedTuple):
    """One row of the history list: the question, never the answer itself.

    ``snippet`` is set only for a search hit found in the answer and not in the
    question, so the list can show why the row is there."""

    id: int
    asked_at: float
    mode: str
    question: str
    status: str
    snippet: str = ""


def _clip(value, limit: int):
    if isinstance(value, str):
        return value if len(value) <= limit else value[:limit] + "…"
    if isinstance(value, dict):
        return {k: _clip(v, limit) for k, v in value.items()}
    if isinstance(value, list):
        return [_clip(v, limit) for v in value]
    return value


def save(rec: dict) -> int:
    """Store one finished turn and return its id.

    ``rec`` carries the column names above; anything missing takes its
    default. ``cited``, ``tools`` and ``extra`` are given as Python values."""
    tools = [[str(name), _clip(args if isinstance(args, dict) else {}, _TOOL_ARG_MAX)]
             for name, args in (rec.get("tools") or [])[:_TOOLS_MAX]]
    question = str(rec.get("question") or "")
    answer = str(rec.get("answer") or "")
    row = (
        float(rec.get("asked_at") or time.time()),
        str(rec.get("mode") or "chat"),
        question,
        answer,
        str(rec.get("status") or "ok"),
        str(rec.get("error") or ""),
        rec.get("seconds"),
        str(rec.get("db_path") or ""),
        rec.get("db_mtime"),
        str(rec.get("dcs_folder") or ""),
        # default=str: a value the model handed back that JSON cannot hold is
        # kept as its text rather than losing the whole turn.
        json.dumps(rec.get("cited") or [], ensure_ascii=False, default=str),
        json.dumps(tools, ensure_ascii=False, default=str),
        str(rec.get("output_path") or ""),
        json.dumps(rec.get("extra") or {}, ensure_ascii=False, default=str),
        _fold(question + "\n" + citations.plain(answer)),
    )
    with closing(_connect()) as conn, conn:
        cur = conn.execute(
            "INSERT INTO turns (asked_at, mode, question, answer, status, error,"
            " seconds, db_path, db_mtime, dcs_folder, cited, tools, output_path,"
            " extra, search_text) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", row)
        return int(cur.lastrowid)


def count() -> int:
    if not os.path.exists(_path()):
        return 0
    with closing(_connect()) as conn:
        return int(conn.execute("SELECT COUNT(*) FROM turns").fetchone()[0])


def list_turns(query: str = "", limit: int = LIST_LIMIT) -> list[Entry]:
    """Newest first. With a query, the turns holding every one of its words,
    in the question or anywhere in the answer, case and accents as typed."""
    if not os.path.exists(_path()):
        return []
    terms = [t for t in _fold(query).split() if t]
    with closing(_connect()) as conn:
        if not terms:
            rows = conn.execute(
                "SELECT id, asked_at, mode, question, status FROM turns"
                " ORDER BY asked_at DESC LIMIT ?", (limit,)).fetchall()
            return [Entry(*r) for r in rows]
        cond = " AND ".join(["instr(search_text, ?) > 0"] * len(terms))
        rows = conn.execute(
            f"SELECT id, asked_at, mode, question, status, answer FROM turns"
            f" WHERE {cond} ORDER BY asked_at DESC LIMIT ?",
            (*terms, limit)).fetchall()
    out = []
    for tid, asked, mode, question, status, answer in rows:
        folded_q = _fold(question)
        missing = [t for t in terms if t not in folded_q]
        snippet = snippet_for(answer, missing[0]) if missing else ""
        out.append(Entry(tid, asked, mode, question, status, snippet))
    return out


def load(turn_id: int) -> dict | None:
    """The whole turn, with its JSON columns decoded."""
    if not os.path.exists(_path()):
        return None
    with closing(_connect()) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT * FROM turns WHERE id = ?", (turn_id,)).fetchone()
    if row is None:
        return None
    rec = dict(row)
    for key, empty in (("cited", []), ("tools", []), ("extra", {})):
        try:
            rec[key] = json.loads(rec[key] or "null") or empty
        except ValueError:
            rec[key] = empty
    return rec


def last_of_session(session: str) -> int:
    """The newest turn saved from a Claude Code session, 0 for none."""
    if not session or not os.path.exists(_path()):
        return 0
    with closing(_connect()) as conn:
        row = conn.execute(
            "SELECT id FROM turns WHERE json_extract(extra, '$.session') = ?"
            " ORDER BY asked_at DESC, id DESC LIMIT 1", (session,)).fetchone()
    return row[0] if row else 0


def delete(turn_id: int) -> None:
    with closing(_connect()) as conn, conn:
        conn.execute("DELETE FROM turns WHERE id = ?", (turn_id,))


def delete_all() -> None:
    with closing(_connect()) as conn, conn:
        conn.execute("DELETE FROM turns")
    with closing(_connect()) as conn:
        conn.execute("VACUUM")          # the answers are gone from the file too


# ── Snippets ─────────────────────────────────────────────────────────────

_JSON_BLOCK = re.compile(r"```json\s*\n.*?```", re.S | re.I)
_FENCE_LINE = re.compile(r"^\s*```.*$", re.M)
_MD_MARKS = re.compile(r"[#*|>`_]+")
_JSON_MARKS = re.compile(r'[{}\[\]"]+')
_SPACES = re.compile(r"\s+")


def _flatten(text: str, marks: re.Pattern) -> str:
    return _SPACES.sub(" ", marks.sub(" ", _FENCE_LINE.sub(" ", text))).strip()


def snippet_for(text: str, term: str, width: int = 90) -> str:
    """A line of the answer around the first place ``term`` occurs.

    The prose is tried first. A panel mode's answer ends in a JSON block the
    panel draws, and a word found only in there is quoted from it with the
    brackets and quotes taken out -- '"quote": "burner"}]}' says nothing."""
    text = citations.plain(text)
    plain = _flatten(_JSON_BLOCK.sub(" ", text), _MD_MARKS)
    at = _fold(plain).find(term) if term else -1
    if at < 0:
        blocks = " ".join(_JSON_BLOCK.findall(text))
        if blocks:
            data = _flatten(blocks.replace("```json", " "), _JSON_MARKS)
            data = re.sub(r"\s+([:,])", r"\1", data)        # "key : v ," -> "key: v,"
            data_at = _fold(data).find(term) if term else -1
            if data_at >= 0:
                plain, at = data, data_at
    if at < 0:
        return plain[:width]
    start = max(0, at - width // 3)
    if start:                       # begin on a word, not inside one
        gap = plain.find(" ", start, at)
        start = gap + 1 if gap >= 0 else start
    end = min(len(plain), start + width)
    body = plain[start:end].strip().lstrip(",;: ")
    return ("…" if start else "") + body + ("…" if end < len(plain) else "")


# ── Revisions of the documents an answer cited ───────────────────────────

def _ro(db_path: str) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)


def _latest_revision(conn: sqlite3.Connection, doc_id: str) -> str:
    row = conn.execute(
        "SELECT revision FROM doc_revisions WHERE doc_id = ? AND is_latest = 1"
        " ORDER BY rev_rank DESC LIMIT 1", (doc_id,)).fetchone()
    return (row[0] or "") if row else ""


def cited_revisions(db_path: str, rel_paths: list[str]) -> dict[str, tuple[str, str]]:
    """{files.path: (doc_id, latest revision of that document now)} for the
    cited files the DB has a revision row for.

    The document's latest revision, not the file's own: an answer that names
    a document by its number matches every revision of it on file, and the
    question a reopened answer has to settle is whether the document has been
    revised since -- not whether an older file of it was also lying about.
    Empty for a DB without doc_revisions; such an answer simply cannot be
    checked later, which is said when it is reopened."""
    if not (db_path and rel_paths and os.path.exists(db_path)):
        return {}
    out: dict[str, tuple[str, str]] = {}
    try:
        with closing(_ro(db_path)) as conn:
            found: dict[str, str] = {}
            for i in range(0, len(rel_paths), 400):
                chunk = rel_paths[i:i + 400]
                rows = conn.execute(
                    "SELECT f.path, r.doc_id FROM files f"
                    " JOIN doc_revisions r ON r.file_id = f.id"
                    f" WHERE f.path IN ({','.join('?' * len(chunk))})", chunk).fetchall()
                found.update((path, doc_id) for path, doc_id in rows if doc_id)
            latest = {d: _latest_revision(conn, d) for d in set(found.values())}
            out = {path: (doc_id, latest[doc_id]) for path, doc_id in found.items()}
    except sqlite3.Error:
        return {}
    return out


class Freshness(NamedTuple):
    """How the documents a saved answer cited stand in the DB today.

    ``newer`` holds (code, latest revision then, latest revision now) for each
    cited document revised since. ``error`` is set when no check could be made."""

    checked: int
    newer: list[tuple[str, str, str]]
    error: str = ""


def freshness(db_path: str, cited: list[dict]) -> Freshness:
    with_rev = [c for c in cited if c.get("doc_id")]
    if not with_rev:
        return Freshness(0, [])
    if not os.path.exists(db_path):
        return Freshness(0, [], "missing")
    newer: list[tuple[str, str, str]] = []
    seen: set[str] = set()
    try:
        with closing(_ro(db_path)) as conn:
            for c in with_rev:
                doc_id = c["doc_id"]
                if doc_id in seen:
                    continue
                seen.add(doc_id)
                now = _latest_revision(conn, doc_id)
                then = c.get("revision") or ""
                if now and now != then:
                    newer.append((c.get("code") or doc_id, then, now))
    except sqlite3.Error as exc:
        return Freshness(0, [], str(exc))
    return Freshness(len(seen), newer)
