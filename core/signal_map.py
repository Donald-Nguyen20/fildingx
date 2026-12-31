"""The map of a DCS folder's signal names: finds the ones a question is about, whatever words it uses.

The DCS index (ui/dcs_logic/project_index.py) finds a name by a piece of it as written, so a question
in Vietnamese, or in plain English, found none: 2 of 147 test questions had their signal in the
first ten, against 143 here. The map holds each distinct name twice, as written and in the one
spelling of core/signal_names.py, and for every word and every three characters in a row of them the
names that hold it. A question is turned the same way and compared with both; a name scores 0 to 1
for the clusters it shares with the question and 0 to 1 for the words.

It is a file beside the index, made from it in some seconds and only read after that. Its name
carries what it was made from, so a new index or a word added to the lists is a new file and one in
use is never written over. It compares names, not meanings: "NOT TRIP" comes near "TRIP", and what a
signal does is read in the logic. Qt-free, standard library only."""
from __future__ import annotations

import glob
import hashlib
import heapq
import math
import os
import sqlite3
from array import array
from collections import Counter
from contextlib import closing

from core import signal_names as names

RULES = 1                                    # raise it when what the map holds changes
_SCHEMA = """
CREATE TABLE name(id INTEGER PRIMARY KEY, text TEXT, plain TEXT, one TEXT, same TEXT);
CREATE TABLE place(name INTEGER, db TEXT, cpu TEXT, sheet INTEGER, label TEXT, net TEXT);
CREATE TABLE post(kind TEXT, key TEXT, ids BLOB, weights BLOB, PRIMARY KEY(kind, key)) WITHOUT ROWID;
CREATE TABLE spelling(other TEXT PRIMARY KEY, used TEXT) WITHOUT ROWID;
"""
# Words of a question that say nothing about what is asked.
_IDLE = frozenset("""thi la co gi nao bao nhieu khi neu sao vi tai cua cho va hay hoac duoc dc bi se do voi trong
tren duoi ve nhu the con mot cac nhung nay kia toi ban muon can phai lam xay ra dieu di roi luc gay so diem bang
dang ma ko vay the cung o check chk what when if is of to how why does do happens in on and""".upper().split())


# ── making it ─────────────────────────────────────────────────────────────

def _read_only(path: str) -> sqlite3.Connection:
    return sqlite3.connect("file:%s?mode=ro" % path.replace("\\", "/").replace("%", "%25").replace("#", "%23"),
                           uri=True)


def path_of(index: str) -> str:
    """The map file that belongs to an index as it is now, made or not."""
    with closing(_read_only(index)) as con:
        made_from = con.execute("SELECT val FROM meta WHERE key='sig'").fetchone()
    of = "|".join([str(made_from), names.fingerprint(), str(RULES)])
    return "%s_%s.db" % (_stem(index), hashlib.sha1(of.encode()).hexdigest()[:8])


def _stem(index: str) -> str:
    """dcs_index_1660daa5.db -> dcs_map_1660daa5, what its maps' names begin with."""
    folder, name = os.path.split(index)
    return os.path.join(folder, os.path.splitext(name)[0].replace("dcs_index", "dcs_map"))


def ensure(index: str) -> str:
    """The map of an index, made when there is none for it as it is now."""
    path = path_of(index)
    if os.path.isfile(path):
        return path
    new = "%s.%d.tmp" % (path, os.getpid())
    try:
        _build(index, new)
        try:
            os.replace(new, path)
        except PermissionError:              # another process made it meanwhile, and has it open
            if not os.path.isfile(path):
                raise
    finally:
        _remove(new)
    for old in glob.glob(glob.escape(_stem(index)) + "_*"):      # one the app was closed over, too
        if os.path.normcase(old) != os.path.normcase(path):
            _remove(old)
    return path


def _remove(path: str) -> None:
    try:
        os.remove(path)
    except OSError:                          # not there, or in use: the next build removes it
        pass


def _build(index: str, out: str) -> None:
    with closing(_read_only(index)) as con:
        rows = con.execute("SELECT DISTINCT name, db, cpuname, sheet, sheetlbl, signalid FROM sig").fetchall()
    texts = sorted({r[0] for r in rows})
    ids = {text: i for i, text in enumerate(texts)}
    plain = [names.norm(t) for t in texts]
    count = _counter(plain)
    of_names = names.spellings(count, vietnamese=False)
    known = names.vocabulary(of_names)
    one = [names.respell(t, of_names, known) for t in plain]
    _remove(out)
    with closing(sqlite3.connect(out)) as con:
        con.executescript(_SCHEMA)
        con.executemany("INSERT INTO name VALUES (?,?,?,?,?)", (
            (i, t, p, o, _without_quality(o)) for i, (t, p, o) in enumerate(zip(texts, plain, one))))
        con.executemany("INSERT INTO place VALUES (?,?,?,?,?,?)", ((ids[r[0]], *r[1:]) for r in rows))
        con.executemany("INSERT INTO spelling VALUES (?,?)", names.spellings(count).items())
        for kind, written in (("plain", plain), ("one", one)):
            con.executemany("INSERT INTO post VALUES (?,?,?,?)", _word_posts(kind, written))
            con.executemany("INSERT INTO post VALUES (?,?,?,?)", _cluster_posts(kind, written))
        con.execute("CREATE INDEX place_name ON place(name)")
        con.commit()


def _without_quality(name: str) -> str:
    """A name without its QB (quality bad): the signal and its quality say the same thing."""
    return " ".join(w for w in name.split() if w != "QB")


def _counter(texts: list):
    """count(phrase): how many texts hold it, whole words, three at most."""
    held = Counter()
    for text in texts:
        words = text.split()
        held.update({" ".join(words[i:i + n]) for n in (1, 2, 3) for i in range(len(words) - n + 1)})
    return lambda phrase: held.get(phrase, 0)


def _word_posts(kind: str, texts: list):
    held = {}
    for i, text in enumerate(texts):
        for word in set(text.split()):
            held.setdefault(word, array("I")).append(i)
    for word, ids in held.items():
        yield kind + " word", word, ids.tobytes(), None


def _cluster_posts(kind: str, texts: list):
    """Each cluster's names, with the share it has in each: tf-idf, the name's length taken out."""
    total, made = len(texts), [names.clusters(t) for t in texts]
    rarity = {c: math.log((total + 1) / n) for c, n in Counter(c for m in made for c in m).items()}
    ids, weights = {}, {}
    for i, found in enumerate(made):
        size = math.sqrt(sum((n * rarity[c]) ** 2 for c, n in found.items())) or 1.0
        for c, n in found.items():
            ids.setdefault(c, array("I")).append(i)
            weights.setdefault(c, array("f")).append(n * rarity[c] / size)
    for c in ids:
        yield kind + " cluster", c, ids[c].tobytes(), weights[c].tobytes()


# ── asking it ─────────────────────────────────────────────────────────────

def _unpack(kind: str, blob: bytes) -> array:
    out = array(kind)
    out.frombytes(blob)
    return out


class SignalMap:
    """An open map. Close it, or use it in a `with closing(...)`."""

    def __init__(self, path: str):
        self._con = _read_only(path)
        self._used = dict(self._con.execute("SELECT other, used FROM spelling"))
        self._known = names.vocabulary(self._used)
        self._written = names.accents()
        self._total = self._con.execute("SELECT count(*) FROM name").fetchone()[0]

    def close(self) -> None:
        self._con.close()

    def knows(self, question: str) -> int:
        """How many words of the question, of three letters or more, stand in some name. "And B
        then?" has none, and what `find` gives for it is every name with a B. NOT does not
        count: "does it run or not?"."""
        words = set(self._in_one_spelling(names.norm_question(question)).split())
        return sum(len(w) >= 3 and w.isalpha() and w not in _IDLE and w != "not"
                   and self._con.execute("SELECT 1 FROM post WHERE kind='one word' AND key=?",
                                         (w,)).fetchone() is not None
                   for w in words)

    def find(self, question: str, count: int = 10) -> list:
        """[(name, score 0..2)], the nearest first. Two names that say the same thing, one with
        its QB, are given once."""
        scores, out, seen = self._scores(question), [], set()
        for i in heapq.nlargest(12 * count, range(self._total), key=scores.__getitem__):
            text, same = self._con.execute("SELECT text, same FROM name WHERE id=?", (i,)).fetchone()
            if scores[i] <= 0 or len(out) == count:
                break
            if same not in seen:
                seen.add(same)
                out.append((text, scores[i]))
        return out

    def spelled(self, text: str) -> str:
        """A question, or a name, in the one spelling; a word no list knows keeps its accents."""
        return self._in_one_spelling(names.norm_question(text))

    def spelling_of(self, name: str) -> str:
        """The one spelling of a name as `find` gives it."""
        return self._con.execute("SELECT one FROM name WHERE text = ?", (name,)).fetchone()[0]

    def names_spelled(self, spelling: str) -> list:
        """Every name that reads so in the one spelling: TURB TRIP and TURBINE TRIP."""
        return [name for (name,) in self._con.execute("SELECT text FROM name WHERE one = ?", (spelling,))]

    def places(self, name: str) -> list:
        """[(cpu, sheet label, database, sheet, net)] of a name as `find` gives it."""
        return self._con.execute(
            "SELECT cpu, label, db, sheet, net FROM place JOIN name ON name.id = place.name "
            "WHERE text = ? ORDER BY cpu, label", (name,)).fetchall()

    def _scores(self, question: str) -> array:
        asked = names.norm_question(question)
        plain, one = (self._alike(kind, text) for kind, text in
                      (("plain", asked), ("one", self._in_one_spelling(asked))))
        return array("f", map(max, plain, one))

    def _in_one_spelling(self, asked: str) -> str:
        return names.respell(asked, self._used, self._known, self._written)

    def _alike(self, kind: str, text: str) -> array:
        out = array("f", bytes(4 * self._total))
        self._add_clusters(out, kind, text)
        self._add_words(out, kind, text)
        return out

    def _add_clusters(self, out: array, kind: str, text: str) -> None:
        """How alike the clusters of the text and of each name are, 0 to 1."""
        found, size = [], 0.0
        for cluster, n in names.clusters(text).items():
            row = self._con.execute("SELECT ids, weights FROM post WHERE kind=? AND key=?",
                                    (kind + " cluster", cluster)).fetchone()
            if row:
                ids = _unpack("I", row[0])
                weight = n * math.log((self._total + 1) / len(ids))
                size += weight * weight
                found.append((weight, ids, _unpack("f", row[1])))
        for weight, ids, weights in found:
            share = weight / math.sqrt(size)
            for i, w in zip(ids, weights):
                out[i] += share * w

    def _add_words(self, out: array, kind: str, text: str) -> None:
        """The share of the text's words each name holds, a rare word weighing more."""
        found, full = [], 0.0
        for word in dict.fromkeys(text.split()):
            if names.bare(word) not in _IDLE:
                weight, held = self._holding(kind, word)
                if word.isdigit() and not held:
                    continue                 # "at 600 MW": a value of the question's own
                full += weight
                found.append((weight, held))
        for weight, held in found:
            for i in held:
                out[i] += weight / full

    def _holding(self, kind: str, word: str) -> tuple:
        """(how rare a word is, the names that hold it). One of three letters or more is met by a
        longer one that begins with it; 600 is not met by 6000."""
        last = word + "\U0010ffff" if len(word) >= 3 and not word.isdigit() else word
        rows = [(key, _unpack("I", ids)) for key, ids in self._con.execute(
            "SELECT key, ids FROM post WHERE kind=? AND key BETWEEN ? AND ?", (kind + " word", word, last))]
        held = set().union(*(ids for _key, ids in rows))
        alone = next((len(ids) for key, ids in rows if key == word), 0)
        return math.log((self._total + 1) / max(alone or len(held), 1)), held
