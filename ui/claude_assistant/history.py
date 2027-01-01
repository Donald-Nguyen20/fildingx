"""ui/claude_assistant/history.py -- every Data Brain question and its answer, kept.

An answer that queried the document DB took one to three minutes and a share of
the Claude plan to produce, and until this existed it lived only in the chat
pane: the 🗑 button or closing the app threw it away, and the same question
cost the same again. Each finished turn is now one row here, in every mode, and
opening it again costs nothing.

The turns asked one after the other, from one *New question* to the next, are a
conversation: that is what the list at the left shows, what is opened from it,
and what a later question goes on with. A turn carries the id of its
conversation, which is the id of the turn that began it.

Kept with the answer is what it rested on, so that a saved answer can be
checked rather than trusted:

* the tool calls -- the SQL the agent ran, the pages it fetched;
* the documents it cited, with the revision each one was at when it answered.
  Reopening an answer compares those against the DB as it is now, because a
  document that has moved on to a newer revision since is the commonest way an
  old answer goes wrong without anything looking different.

Nothing in here is fed back to the model by itself. A saved answer may be wrong,
and quietly reusing it as a premise would carry the error into every answer after
it. A conversation the user opens is on the screen and is what the next question
carries on from (conversation.py): that is asked for, and seen. The diagnosis precedents in
copilot.py remain the only other reuse.

Qt-free on purpose, like web_research.py: rows in, rows out, so it can be
exercised from a plain script. The file is paths.DATABRAIN_HISTORY, in the
app_data folder beside the program, so an update keeps it -- and .gitignore
keeps that whole folder out of the public repo. Functions raise on a storage
error; the caller decides how to say so.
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
    talk        INTEGER,                      -- the conversation: the id of the turn that began it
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
PRAGMA user_version = 1;
"""

# A turn that ran away with its tools is still worth keeping, but not a
# megabyte of arguments: the calls are there to show what was asked of the DB.
_TOOLS_MAX = 300
_TOOL_ARG_MAX = 4000

# The conversations kept: the ones asked in last. When one more is begun, the one asked in longest
# ago goes, with all its answers (the user's choice of 2027-01-01). The .docx files made are not
# touched.
KEEP = 20

# Search matches against search_text, the question and answer casefolded by
# Python when the turn is saved: that is what makes "Bơm" find "BƠM", which
# SQLite's own LIKE and lower() cannot (they fold ASCII only), and a substring
# test rather than words is what lets "PAC01" find 10PAC01AP001.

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
        if "talk" not in {column[1] for column in conn.execute("PRAGMA table_info(turns)")}:
            conn.execute("ALTER TABLE turns ADD COLUMN talk INTEGER")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_turns_talk ON turns(talk, asked_at)")
        _ready.add(path)
    _sort_into_talks(conn)
    return conn


def _session(extra: str) -> str:
    try:
        data = json.loads(extra or "{}")
    except ValueError:
        return ""
    return str(data.get("session") or "") if isinstance(data, dict) else ""


def _sort_into_talks(conn: sqlite3.Connection) -> None:
    """Give a conversation to the turns that have none: those saved before there were
    conversations, or since by an older version of the app, which may be running beside this
    one. A turn goes to the conversation its Claude Code session is in -- what was asked in one
    session was asked one after the other -- and without a session it stands alone."""
    if conn.execute("SELECT 1 FROM turns WHERE talk IS NULL LIMIT 1").fetchone() is None:
        return
    rows = [(turn, talk, _session(extra)) for turn, talk, extra in
            conn.execute("SELECT id, talk, extra FROM turns ORDER BY id")]
    first: dict[str, int] = {}
    for turn, talk, session in rows:
        if session:
            first[session] = min(first.get(session, turn), talk or turn)
    with conn:
        conn.executemany("UPDATE turns SET talk = ? WHERE id = ?",
                         [(first.get(session) or turn, turn) for turn, talk, session in rows if talk is None])


class Talk(NamedTuple):
    """One row of the history list: a conversation, by the question that began it.

    A search sets ``turn``, the first turn that holds the words. ``snippet`` is a line of it,
    set only when the first question does not show the words itself, so the list can show why
    the row is there."""

    id: int
    asked_at: float             # its last question
    questions: int
    mode: str                   # the first question's
    question: str
    status: str                 # how the last one ended
    turn: int = 0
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
    """Store one finished turn and return the id of its conversation: ``rec["talk"]``,
    or without one, a new conversation that this turn begins. The conversations past KEEP go.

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
        turn = conn.execute(
            "INSERT INTO turns (asked_at, mode, question, answer, status, error,"
            " seconds, db_path, db_mtime, dcs_folder, cited, tools, output_path,"
            " extra, search_text) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", row).lastrowid
        talk = rec.get("talk") or turn
        conn.execute("UPDATE turns SET talk = ? WHERE id = ?", (talk, turn))
        conn.execute("DELETE FROM turns WHERE talk NOT IN (SELECT talk FROM turns GROUP BY talk"
                     " ORDER BY MAX(asked_at) DESC LIMIT ?)", (KEEP,))
        return talk


def count() -> int:
    """How many conversations there are."""
    if not os.path.exists(_path()):
        return 0
    with closing(_connect()) as conn:
        return conn.execute("SELECT COUNT(DISTINCT talk) FROM turns").fetchone()[0]


def list_talks(query: str = "") -> list[Talk]:
    """The conversations, the one asked in last first. With a query, those with a turn that
    holds every one of its words, in the question or anywhere in the answer, case and accents
    as typed."""
    if not os.path.exists(_path()):
        return []
    terms = _fold(query).split()
    out = []
    with closing(_connect()) as conn:
        held = " AND ".join(["instr(search_text, ?) > 0"] * len(terms))
        found = dict(conn.execute(f"SELECT talk, MIN(id) FROM turns WHERE {held} GROUP BY talk", terms)) if terms else {}
        for talk, asked, questions, first, last in conn.execute(
                "SELECT talk, MAX(asked_at), COUNT(*), MIN(id), MAX(id) FROM turns GROUP BY talk ORDER BY 2 DESC"):
            if terms and talk not in found:
                continue
            mode, question = conn.execute("SELECT mode, question FROM turns WHERE id = ?", (first,)).fetchone()
            status = conn.execute("SELECT status FROM turns WHERE id = ?", (last,)).fetchone()[0]
            turn = found.get(talk, 0)
            out.append(Talk(talk, asked, questions, mode, question, status, turn,
                            _why_found(conn, turn, turn == first, terms) if turn else ""))
    return out


def _why_found(conn: sqlite3.Connection, turn: int, is_first: bool, terms: list[str]) -> str:
    """A line of the turn a search found; none when it is the first and its question, which the
    list shows, holds the words."""
    question, answer = conn.execute("SELECT question, answer FROM turns WHERE id = ?", (turn,)).fetchone()
    missing = [t for t in terms if t not in _fold(question)]
    if missing:
        return snippet_for(answer, missing[0])
    return "" if is_first else snippet_for(question, terms[0])


def _decoded(row: sqlite3.Row) -> dict:
    """A whole turn, with its JSON columns decoded."""
    rec = dict(row)
    for key, empty in (("cited", []), ("tools", []), ("extra", {})):
        try:
            rec[key] = json.loads(rec[key] or "null") or empty
        except ValueError:
            rec[key] = empty
    return rec


def _load(where: str, value: int) -> list[dict]:
    if not os.path.exists(_path()):
        return []
    with closing(_connect()) as conn:
        conn.row_factory = sqlite3.Row
        return [_decoded(row) for row in conn.execute(f"SELECT * FROM turns WHERE {where} = ? ORDER BY id", (value,))]


def load(turn: int) -> dict | None:
    """One turn, None when it is no longer there."""
    return next(iter(_load("id", turn)), None)


def load_talk(talk: int) -> list[dict]:
    """The turns of a conversation, in the order they were asked."""
    return _load("talk", talk)


def last_of_session(session: str) -> int:
    """The newest turn saved from a Claude Code session, 0 for none."""
    if not session or not os.path.exists(_path()):
        return 0
    with closing(_connect()) as conn:
        row = conn.execute(
            "SELECT id FROM turns WHERE json_extract(extra, '$.session') = ?"
            " ORDER BY asked_at DESC, id DESC LIMIT 1", (session,)).fetchone()
    return row[0] if row else 0


def delete_talk(talk: int) -> None:
    with closing(_connect()) as conn, conn:
        conn.execute("DELETE FROM turns WHERE talk = ?", (talk,))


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
