"""The equipment register: every piece of equipment the library's lists name, with what they
call it, so that it is found by name as well as by tag.

The lists (equipment, motor, valve, instrument, line, load, set point and I/O) are read once,
a few minutes for the plant's library, into one file of the app's own (paths.CACHE_DIR). A
machine no list names is called what the documents' text calls it beside its tag. The spare
parts of the equipment (core/tag_spares.py) are read with them, into the same file. It is made
again when the database or the word lists change, and everything goes on without it.
Qt-free.
"""
import hashlib
import os
import re
import sqlite3
import time
from functools import lru_cache
from typing import NamedTuple

import paths
from core import kks, signal_names, tag_data, tag_spares, tag_twin
from core.doc_category import title_of

VERSION = 2

# The lists that give a piece of equipment a row with its name, the one that names it best first.
_LISTS = tuple(re.compile(p, re.I) for p in (
    r"EQUIPMENT\b[\w\s&()/.-]{0,40}\b(LIST|SCHEDULE)",
    r"MOTOR\b[\w\s&()/.-]{0,40}\bLIST|LIST\s+OF\s+MOTORS?",
    r"(VALVE|DAMPER)\b[\w\s&()/.-]{0,40}\bLIST|LIST\s+OF\s+VALVES?",
    r"INSTRUMENT\b[\w\s&()/.-]{0,40}\b(LIST|SCHEDULE|INDEX)|LIST\s+OF\s+INSTRUMENTS?",
    r"LINE\b[\w\s&()/.-]{0,40}\bLIST",
    r"LOAD\b[\w\s&()/.-]{0,40}\bLIST",
    r"SET\s*POINT|ALARM\s+SET",
    r"\bI\s*/?\s*O\s+LIST",
))

_EQUIPMENT_PART = re.compile(r"\d\d[A-Z]{3}\d\d[A-Z]{2}\d{3}")
_TAG_HEADING = re.compile(r"\bTAG|KKS|LINE\s*NO", re.I)
_NAME_HEADING = re.compile(r"DESCR|DISCRIPT|\bSERVICE\b|\bNAME\b", re.I)
_NOT_NAME_HEADING = re.compile(
    r"MAKER|MANUFACT|VENDOR|SUPPLIER|FILE|FACTOR|CONDITION|CLASS|TYPE|MATERIAL|DRAWING", re.I)
# What is listed first of what a word finds: the machines and other items themselves, then
# valves, then measurements and signals (an equipment part in C, D or E), then pipes.
_KIND = {"AA": 1, "AB": 1, "BP": 3, "BR": 3}
_NAMES_MAX = 40         # distinct names kept of one tag: its signals' included
# Said in a question these are the boiler's feed pumps; written in a name, a feed pump is of what
# stands before it (fuel oil) and FP may be the fire protection.
_ASKED_ONLY = {"FEED PUMP", "FEED PP", "FP"}
# A pump, fan, mill or other machine, of unit 1 or common, that this many documents carry and no
# list names: the T-BFPs stand in 38 documents and in no list's row.
_MACHINES = "[01]0[A-Z][A-Z][A-Z][0-9][0-9]A[EFJMNP][0-9][0-9][0-9]"
_SAID_IN = 8
# Where the words beside a tag stop being its name (a rating, a cable, a bracket), and words
# that are a title block's or a cable's, not a name.
_PAST_NAME = re.compile(r"\d-\d|\d\.\d|\d{3}|mm2|kV|kW|N/A|[(){}\[\]\u3010\u3011=:;|_<>]|\.{3}")
_NOT_EQUIPMENT = re.compile(r"POWER\s+PLANT|\bDWG\b|\bDRAWING\b|\bQUANTITY\b|\bPLC\d?\b|^(FROM|TO)\b", re.I)


class Found(NamedTuple):
    tag: str
    name: str           # what the best list calls it
    source: str         # that list's title
    unit2: str          # the same equipment of unit 2, where the library has it, else ""


# ── building ────────────────────────────────────────────────────────────────

@lru_cache(maxsize=1)
def _words_used():
    """(spellings a question is read with, those a written name is, vocabulary, accents): one
    spelling for each thing the plant's names and people's words say differently ("bơm ngưng",
    "condensate pump", CEP). A name is read without the Vietnamese ones, as a signal's is:
    "PP STP" there is a pump stopped, not what "bơm ngưng" comes to word for word."""
    used = signal_names.spellings(lambda spelling: 1)
    written = {spelling: to for spelling, to in
               signal_names.spellings(lambda spelling: 1, vietnamese=False).items()
               if spelling not in _ASKED_ONLY}
    return used, written, signal_names.vocabulary(used), signal_names.accents()


def _respelled(name: str) -> str:
    """A name in the one spelling, read as a whole and, where that differs, word by word too:
    "CONDENSER VACUUM PUMP" is CVP, and still says the condenser."""
    _used, written, known, _accents = _words_used()
    plain = signal_names.norm(name)
    whole = signal_names.respell(plain, written, known)
    apart = " ".join(written.get(word, word) for word in plain.split())
    return whole if apart in (whole, plain) else f"{whole}  {apart}"


def _subjects(norm: str, cells) -> list:
    """The equipment tags a row is about: those of its tag column, else of its first cell
    that has one."""
    first = []
    for heading, value in cells:
        tags = [t for t in map(kks.norm, kks.KKS_RE.findall(value.upper()))
                if _EQUIPMENT_PART.match(t)]
        if tags and _TAG_HEADING.search(heading):
            return tags[:4]
        first = first or tags
    return first[:4] or ([norm] if _EQUIPMENT_PART.match(norm) else [])


def _names(cells) -> list:
    """What a row calls its equipment: one name per description column."""
    return tag_data.whole_texts(cells, lambda heading, value: (
        _NAME_HEADING.search(heading) and not _NOT_NAME_HEADING.search(heading)
        and len(re.findall(r"[A-Za-z]", value)) >= 3 and not kks.KKS_RE.fullmatch(value.upper())))


def _documents(conn) -> list:
    """[(priority, file_id, title, path)] of the lists that name equipment: the latest
    revision, one of identical copies."""
    out, seen = [], set()
    for fid, name, path, size, count in conn.execute(
            "SELECT f.id, f.name, f.path, f.file_size_kb, f.page_count FROM files f "
            "WHERE f.name != 'BASE_PATH' AND lower(f.path) LIKE '%.pdf' "
            f"{tag_data.latest_sql(True)} ORDER BY f.name, f.path"):
        title = title_of(name) or name
        priority = next((i for i, rx in enumerate(_LISTS) if rx.search(title)), None)
        key = (name.lower(), size, count)
        if priority is not None and not tag_data._NOT_DATA.search(title) and key not in seen:
            seen.add(key)
            out.append((priority, fid, title, path))
    return sorted(out)


def _read(conn, report=None) -> dict:
    """{equipment tag: [(priority, is a signal's row, names, list title)]} out of the lists."""
    import fitz
    base = conn.execute("SELECT path FROM files WHERE name = 'BASE_PATH'").fetchone()
    found, documents = {}, _documents(conn)
    for done, (priority, fid, title, path) in enumerate(documents):
        if report:
            report(done, len(documents))
        pages = [p for (p,) in conn.execute(
            "SELECT DISTINCT page FROM kks_tags WHERE file_id = ? AND page IS NOT NULL "
            "ORDER BY page", (fid,))]
        if not pages:
            continue
        try:
            doc = fitz.open(os.path.join(base[0], path) if base else path)
        except Exception:
            continue                    # moved or damaged: the search itself says so
        try:
            for page in pages:
                if not 1 <= page <= doc.page_count:
                    continue
                try:
                    rows = tag_data.read_rows(doc[page - 1], "")
                except Exception:
                    continue            # one odd page must not lose the register
                for norm, cells in rows:
                    names = _names(cells)
                    for tag in _subjects(norm, cells) if names else ():
                        found.setdefault(tag[:12], []).append(
                            (priority, len(tag) > 12, names, title))
        finally:
            doc.close()
    return found


def _name_in_text(line: str, tag: str) -> str:
    """The name a line of text gives a tag: the words after it, up to what is no name."""
    written = re.search(tag[:7] + r"[\s\-]*" + tag[7:] + r"(-[A-Z]\d\d)?", line, re.I)
    words = []
    for word in line[written.end():].split() if written else ():
        if _PAST_NAME.search(word):
            break
        words.append(word)
    name = " ".join(words[:10]).strip(" ,-/.\u2013\u2014")
    return name if (len(name.split()) > 1 and re.search(r"[A-Za-z]{3}", name)
                    and not _NOT_EQUIPMENT.search(name)) else ""


def _from_text(conn, named) -> dict:
    """The machines no list names, as _read gives its own: by what the text calls them."""
    found = {}
    for (tag,) in conn.execute(
            "SELECT tag_norm FROM kks_tags WHERE tag_norm GLOB ? GROUP BY tag_norm "
            "HAVING COUNT(DISTINCT file_id) >= ?", (_MACHINES, _SAID_IN)).fetchall():
        if tag in named:
            continue
        for line in tag_twin.lines(conn, tag):
            name = _name_in_text(line.text, tag)
            if name:
                title = title_of(line.doc) or line.doc
                found[tag] = [(len(_LISTS), False, [name], f"the text of {title}")]
                break
    return found


def _unit2(conn, named) -> dict:
    """{unit 1 tag: the same of unit 2} where the library has the unit 2 tag and no list
    names it: the lists are written in unit 1's numbers for both."""
    return {"10" + tag[2:12]: tag[:12] for (tag,) in conn.execute(
        "SELECT DISTINCT tag_norm FROM kks_tags WHERE tag_norm GLOB '20[A-Z][A-Z][A-Z]*'")
        if _EQUIPMENT_PART.match(tag) and tag[:12] not in named and "10" + tag[2:12] in named}


def _mentioned(conn) -> dict:
    """{equipment tag: how many documents carry it}: which of the equipment a word finds is
    most likely meant."""
    return dict(conn.execute(
        "SELECT substr(tag_norm, 1, 12), COUNT(DISTINCT file_id) FROM kks_tags GROUP BY 1"))


def stamp(db_path: str) -> str:
    """Changes when the database or the word lists do."""
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        count, last = conn.execute("SELECT COUNT(*), MAX(indexed_date) FROM files").fetchone()
    finally:
        conn.close()
    return f"{VERSION}|{signal_names.fingerprint()}|{os.path.getsize(db_path)}|{count}|{last}"


def path_of(db_path: str) -> str:
    key = hashlib.sha1(os.path.normcase(os.path.abspath(db_path)).encode("utf-8")).hexdigest()
    return os.path.join(paths.CACHE_DIR, f"equipment_{key[:12]}.db")


def current(db_path: str, register: str = "") -> bool:
    """Whether the register is there and made from the database as it is now."""
    try:
        conn = sqlite3.connect(f"file:{register or path_of(db_path)}?mode=ro", uri=True)
        try:
            made = conn.execute("SELECT value FROM meta WHERE key = 'stamp'").fetchone()
        finally:
            conn.close()
        return bool(made) and made[0] == stamp(db_path)
    except (sqlite3.Error, OSError):
        return False


def make(db_path: str, out: str = "", report=None) -> dict:
    """Read the lists into a register file: {"register", "tags", "lists", "spares", "seconds"}."""
    started = time.time()
    out = out or path_of(db_path)
    made = stamp(db_path)
    temporary = f"{out}.{os.getpid()}.tmp"
    conn, register = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True), sqlite3.connect(temporary)
    try:
        found = _read(conn, report)
        found.update(_from_text(conn, found))
        unit2 = _unit2(conn, found)
        mentioned = _mentioned(conn)
        spares = tag_spares.write(conn, register, mentioned)
        register.commit()
    finally:
        conn.close()
        register.close()
    # One row for the same item of both units; unit 2's own names are still found by.
    for tag in [t for t in found if t.startswith("20") and "10" + t[2:] in found]:
        unit2["10" + tag[2:]] = tag
        found["10" + tag[2:]] += [(priority + 100, signal, names, title)
                                  for priority, signal, names, title in found.pop(tag)]

    rows = []
    for tag, entries in found.items():
        entries.sort(key=lambda e: e[:2])       # the best list first, its own row before a signal's
        _priority, _signal, names, title = entries[0]
        every = list(dict.fromkeys(n for e in entries for n in e[2]))[:_NAMES_MAX]
        rows.append((tag, names[0], title, unit2.get(tag, ""),
                     "\n".join(f" {signal_names.norm(n)} " for n in every),
                     "\n".join(f" {_respelled(n)} " for n in every), mentioned.get(tag, 0)))

    register = sqlite3.connect(temporary)
    try:
        register.execute("CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT)")
        register.execute("CREATE TABLE equipment(tag TEXT PRIMARY KEY, name TEXT, source TEXT, "
                         "unit2 TEXT, words TEXT, short TEXT, docs INTEGER)")
        register.executemany("INSERT INTO equipment VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
        register.execute("INSERT INTO meta VALUES ('stamp', ?)", (made,))
        register.commit()
    finally:
        register.close()
    for attempt in range(20):                   # a search may be reading the old one
        try:
            os.replace(temporary, out)
            break
        except PermissionError:
            if attempt == 19:
                raise
            time.sleep(0.25)
    return {"register": out, "tags": len(rows), "lists": len({e[3] for v in found.values() for e in v}),
            "spares": spares, "seconds": round(time.time() - started, 1)}


# ── finding ─────────────────────────────────────────────────────────────────

def _asked(text: str) -> list:
    """The words asked for, as written and respelled: each a list to be found in one name."""
    used, _written, known, accents = _words_used()
    respelled = signal_names.bare(signal_names.respell(
        signal_names.norm_question(text), used, known, accents))
    return [signal_names.norm(text).split(), respelled.split()]


def _patterns(words: list) -> list:
    """Each word whole in a name padded with spaces, the last one as it may still be typed."""
    return [f" {w} " for w in words[:-1]] + [f" {words[-1]}"]


def find(register: str, text: str, limit: int = 200) -> tuple:
    """(how many pieces of equipment a name of which says every word of text, the first limit
    of them). Those whose own name says it come before those where only another one does; then
    machines and other items, valves, measurements and pipes; of a kind, unit 2 last and the
    one most documents mention first."""
    forms = [_patterns(words) for words in _asked(text) if words]
    if not forms:
        return 0, []
    columns = ("words", "short")                # each way of asking against each way of writing
    where = " OR ".join("(" + " AND ".join(f"{column} LIKE ?" for _p in patterns) + ")"
                        for column in columns for patterns in forms)
    conn = sqlite3.connect(f"file:{register}?mode=ro", uri=True)
    try:
        rows = conn.execute(
            f"SELECT tag, name, source, unit2, words, short, docs FROM equipment WHERE {where}",
            [f"%{p}%" for _c in columns for patterns in forms for p in patterns]).fetchall()
    finally:
        conn.close()
    ranked = []
    for tag, name, source, unit2, words, short, docs in rows:
        every = words.split("\n")
        said = [(i > 0, len(every[i].split())) for names in (words, short)
                for i, line in enumerate(names.split("\n"))
                if any(all(p in line for p in patterns) for patterns in forms)]
        if said:                                # the words are in one name, not spread over two
            alternate, length = min(said)
            kind = 2 if tag[7] in "CDE" else _KIND.get(tag[7:9], 0)
            ranked.append(((alternate, kind, tag.startswith("20"), -docs, length, tag),
                           Found(tag, name, source, unit2)))
    ranked.sort()
    return len(ranked), [found for _key, found in ranked[:limit]]
