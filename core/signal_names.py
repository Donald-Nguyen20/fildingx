"""One spelling for the signal names of the DCS and for a question in Vietnamese or English.

A signal's name is the designers' English, shortened: "CL FDR D NO CL ON BELT". The question is
"không có than trên băng máy cấp than D". Two lists of `paths.DCS_WORDS` bring the two together,
and either may be missing:

spellings            written by hand, open to additions: DCS spellings | English | Vietnamese,
                     the first DCS spelling being the one all the others are read as
plant_abbreviations  the plant's own list, ABBREVIATION | MEANING; MEANING

Where the lists disagree the first wins. Names are compared without accents, but half of
Vietnamese is the same without them: "tải" is the load, "tại sao" why; "hơi" steam, "hỏi" to ask. So
a question keeps its accents behind its words (`marked`), and an accented word is read as a spelling
with the same ones only. One typed without any is read as whatever it may be.

Qt-free, standard library only: logic_query.py runs on whatever `python` the agent's shell finds."""
from __future__ import annotations

import hashlib
import re
import unicodedata

from paths import DCS_WORDS, dcs_words

LONGEST = 7                                  # words in the longest spelling kept
_UNIT_LETTER = re.compile(r"\b1([A-F])\b")   # 1A in Unit 1 is what a question calls A
# "A TRIP" of the plant's list would take the A of "PULV A TRIP".
_LETTER_FIRST = re.compile(r"[A-Z] ")
_WHEN = re.compile(r"\bkhi\b", re.I)
_WHEN_ASKED = re.compile(r"\bkhi nao\b", re.I)
_SLASH = re.compile(r"(?<=[^\W\d_]{3})/(?=[^\W\d_]{3})")
_STROKE = "\u0335"                           # stands for the bar of Đ, which is no accent in Unicode
_MARKS = re.compile("[\u0300-\u036f]+")


def norm(text: str) -> str:
    """Upper case, no accents, single spaces: how every text is compared."""
    text = unicodedata.normalize("NFD", text.upper().replace("Đ", "D"))
    text = "".join(c for c in text if not "\u0300" <= c <= "\u036f")
    return " ".join(re.sub(r"[^A-Z0-9/]+", " ", text).split())


def marked(text: str) -> str:
    """norm(text), but each word with its accents behind it. Which letter had them is left out:
    "hoà" and "hòa" are one word."""
    text = unicodedata.normalize("NFD", text.upper().replace("Đ", "D" + _STROKE))
    words = re.sub("[^A-Z0-9/\u0300-\u036f]+", " ", text).split()
    return " ".join(bare(w) + "".join(sorted("".join(_MARKS.findall(w)))) for w in words if bare(w))


def bare(text: str) -> str:
    """A marked text without its marks."""
    return _MARKS.sub("", text)


def norm_question(text: str) -> str:
    """A question marked: "chạy/dừng" is two words there, where I/L stays one; and in one written
    with its accents "khi" is when, not "khí", the air; without them "khi nao" is."""
    text = unicodedata.normalize("NFC", text)
    text = (_WHEN if any(ord(c) > 127 for c in text) else _WHEN_ASKED).sub(" ", text)
    return marked(_SLASH.sub(" ", text))


def _lines(which: str) -> list:
    path = dcs_words(which)
    if not path:
        return []
    with open(path, encoding="utf-8") as f:
        return [line.strip() for line in f if line.strip() and not line.startswith("#")]


def fingerprint() -> str:
    """Changes when either list does, so a map made with the old ones is made again."""
    out = hashlib.sha1()
    for which in DCS_WORDS:
        out.update("\n".join([which] + _lines(which)).encode("utf-8"))
    return out.hexdigest()


def accents() -> dict:
    """{Vietnamese spelling: [it as written, marked]}, for the ones that have accents."""
    out = {}
    for line in _lines("spellings"):
        for written in map(marked, ",".join(line.split("|")[2:3]).split(",")):
            out.setdefault(bare(written), []).append(written)
    return {spelling: forms for spelling, forms in out.items() if forms != [spelling]}


def _by_hand(vietnamese: bool) -> dict:
    """{spelling: the one used} of the hand-written list. A name is read without the Vietnamese
    column: RA in a name is not "ra"."""
    out = {}
    for line in _lines("spellings"):
        cells = [[norm(p) for p in cell.split(",")] for cell in line.split("|")[:3 if vietnamese else 2]]
        used = cells[0][0]
        for spelling in (p for cell in cells for p in cell if p and used):
            out.setdefault(spelling, used)
    return out


def _of_plant() -> list:
    """[([abbreviations], [meanings], one meaning only?)] of the plant's list."""
    rows = {}
    for line in _lines("plant_abbreviations"):
        short, _bar, meanings = line.partition(" | ")
        shorts = tuple(norm(s) for s in short.split(",") if norm(s))
        if shorts and meanings and not _LETTER_FIRST.match(" ".join(shorts)):
            rows.setdefault(shorts, []).extend(meanings.split("; "))
    return [(shorts, [norm(m) for part in parts for m in part.split(",") if norm(m)], len(set(parts)) == 1)
            for shorts, parts in rows.items()]


def _meanings(count) -> dict:
    """{English meaning: [(abbreviation the names use, has it that meaning only?)]}."""
    out = {}
    for shorts, meanings, single in _of_plant():
        for meaning in meanings:
            if len(meaning.split()) > 1 or single and len(meaning) > 2:
                out.setdefault(meaning, []).extend((s, single) for s in shorts if count(s))
    return {meaning: shorts for meaning, shorts in out.items() if shorts}


def spellings(count, vietnamese: bool = True) -> dict:
    """{spelling: the one used} of both lists. `count` tells how many DCS names hold a phrase."""
    used = _by_hand(vietnamese)
    kept = {word for to in used.values() for word in to.split()}   # the plant's list never respells these
    for meaning, shorts in _meanings(count).items():
        best = used.get(meaning) or max((used.get(s, s) for s, _ in shorts), key=lambda s: (count(s), s))
        if meaning not in kept:
            used.setdefault(meaning, best)
        for short, single in shorts:
            if single and short not in kept:
                used.setdefault(short, best)
    for spelling in list(used):              # THRUST BRG, as well as THRUST BEARING
        words = spelling.split()
        if len(words) > 1:
            used.setdefault(" ".join(used.get(w, w) for w in words), used[spelling])
    # A form of several words is kept even where nothing changes, so its words are not respelt alone.
    return {s: u for s, u in used.items() if len(s.split()) <= LONGEST and (s != u or " " in s)}


def vocabulary(used: dict) -> frozenset:
    """Every word the spellings know, on either side."""
    return frozenset(w for pair in used.items() for spelling in pair for w in spelling.split())


def _fits(words: list, forms: list) -> bool:
    """Whether marked words are one of the forms a spelling is written in; a word without accents
    fits any."""
    return any(all(w in (f, bare(f)) for w, f in zip(words, form.split())) for form in forms)


def respell(text: str, used: dict, known: frozenset, written: dict | None = None) -> str:
    """A normed or marked text with every other spelling turned into the one used; `written` is
    what accents() gives, for a marked one.

    It is cut so that the fewest words are left unknown, then into the fewest pieces: "trip máy
    nghiền" is TRIP + PULV, though "trip máy" is a spelling too and comes first."""
    words = [w[:-1] if len(w) > 3 and w[-1] == "S" and w not in known and w[:-1] in known else w
             for w in text.split()]
    plain = [bare(w) for w in words]

    def read(start, end):                    # the spelling used for a piece, None when it is none
        piece = " ".join(plain[start:end])
        return used.get(piece) if _fits(words[start:end], (written or {}).get(piece, [piece])) else None

    best = [(0, 0, 0)]                       # (words left unknown, pieces, where the last one begins)
    for end in range(1, len(words) + 1):
        ways = [(best[end - 1][0] + (words[end - 1] not in known), best[end - 1][1] + 1, end - 1)]
        ways += [(best[start][0], best[start][1] + 1, start)
                 for start in range(max(0, end - LONGEST), end) if read(start, end)]
        best.append(min(ways))
    out, end = [], len(words)
    while end:
        start = best[end][2]
        out.append(read(start, end) or " ".join(words[start:end]))
        end = start
    return " ".join(_UNIT_LETTER.sub(r"\1", " ".join(reversed(out))).split())


def clusters(text: str) -> dict:
    """{three characters in a row: how often}, the ends of the text counted as spaces."""
    text, out = f"  {text}  ", {}
    for i in range(len(text) - 2):
        out[text[i:i + 3]] = out.get(text[i:i + 3], 0) + 1
    return out
