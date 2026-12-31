"""core/logic_question.py — what a question names in the DCS logic: devices, signals, a measurement at a figure.

Data Brain looks these up by itself before its agent has read the question
(ui/claude_assistant/own_lookup.py). So it is read strictly: "CEP A dừng khi nào, hotwell
thấp-thấp kéo theo gì" names CEP A and CONDR HTWL LVL LO LO, "công suất CEP A bao nhiêu"
nothing, since no logic says that. What is only near is left for the agent to find
(near_signals.py).

A question is cut where one thing ends and the next begins, and each clause is read in the
one spelling of core/signal_names.py. There
- a device is named by the words of its name in any order ("van đầu ra CEP A" is CEP A OTL
  VLV), or by all of them but its letter, which names the family ("quạt IDF"). It counts
  when what is asked of it is the logic's to say: why it stops, that it cannot start;
- a signal is named by a name that holds every word of the clause that says something, and
  of several by the one with the fewest words besides. Two that are equally near name none;
- a measurement is named in the same way, at a figure in the unit its limits are in.
Qt-free.
"""
from __future__ import annotations

import re
from collections import Counter
from typing import NamedTuple

from core import kks, signal_names
from core.logic_devices import STATES
from core.logic_lookup import Table
from core.signal_map import SignalMap

_READ, _CLAUSES = 400, 8             # letters and clauses read: a log pasted under a question is none
_THINGS = 3                          # told of at most, and as many things supposed
_BESIDES = 2                         # words of a signal's name that the question may leave out
_NEAR = 12                           # names of the map looked at for one clause
_LETTER = "[A-F1-9]"

# A question's parts, and in each its clauses. "A và B" is one, and so is "5.000 rpm"; "khi" is
# "khí" as well, and "do" "độ", in a question typed without accents.
_PARTS = re.compile(r"((?<!\d),(?!\s*%s\b)|(?<=\d),(?=\s)|[;:?!\n]|\.(?:\s|$)|\b(?:và|va|and)\b(?!\s+%s\b))"
                    % (_LETTER, _LETTER), re.IGNORECASE)
_ENDS = (r"\b(thì|thi|nhưng|nhung|rồi|roi|nếu|neu|gây ra|gay ra|gây|gay|dẫn đến|dan den|dẫn tới|dan toi|kéo theo|"
         r"keo theo|khiến|khien|làm cho|lam cho|bởi|then|but|if|because|causes?|leads? to|when(?! (?:does|do|will|is))%s)\b")
_ENDS_PLAIN = re.compile(_ENDS % "", re.IGNORECASE)
_ENDS_ACCENTED = re.compile(_ENDS % "|khi(?! n[àa]o)|do(?! đâu)|vì(?! sao)|mà", re.IGNORECASE)

_FIGURE = re.compile(
    r"(?<![\w.,])([-−–]?)\s?(\d+(?:[.,]\d+)*)\s*(mm/s|mm|[µμu]m|mpa|kpa|mbar|bar|rpm|v/ph|vòng/phút|t/h|tph|"
    r"°\s?c|độ c|deg ?c)(?![\w/])", re.IGNORECASE)
_THOUSANDS = re.compile(r"[1-9]\d{0,2}(?:[.,]\d{3})+")
# A unit as typed, its spaces out: the design's word for it, and for what it measures.
_UNITS = {**dict.fromkeys(("rpm", "v/ph", "vòng/phút"), ("rpm", "SPEED")), **dict.fromkeys(("t/h", "tph"), ("t/h", "FLW")),
          **dict.fromkeys(("°c", "độc", "degc"), ("degc", "TEMP")), **dict.fromkeys(("µm", "μm", "um"), ("um", "VIB")),
          "mm/s": ("mm/s", "VIB"), "mm": ("mm", "LVL"),
          **{unit: (unit, "PRESS") for unit in ("mpa", "kpa", "bar", "mbar")}}
_IN_KPA = {"kpa": 1.0, "mpa": 1000.0, "bar": 100.0, "mbar": 0.1}
_MEASURED = {what for _unit, what in _UNITS.values()}
_LEVELS = {"HIGH", "LOW", "HIHI", "LOLO"}
_UNITLESS = ("", "-", "count", "cnt")

# What a device does, in the one spelling, and what else asks for its logic.
_DONE = {**dict.fromkeys(("STP", "STPD", "SHUTDOWN"), "stopped"), **dict.fromkeys(("TRIP", "LOSS"), "tripped"),
         **dict.fromkeys(("STRT", "RUN"), "running"), **dict.fromkeys(("OPN", "OPND"), "opened"),
         **dict.fromkeys(("CLS", "CLSD"), "closed")}
_OF_LOGIC = re.compile(r"\b(?:FORBID|PRMT|PROT|LOGIC|INTERLOCKS?|INTLK|KHOA|LIEN DONG|AUTO|TU (?:STRT|RUN))\b")
# Kinds of things, which a name may leave out: "quạt IDF" is IDF.
_KINDS = {"PP", "FAN", "VLV", "MOT"}
# Other words for one thing, tried when the first name nothing: a T-BFP trips with its turbine.
_ALSO = {"DSCH": "O/L", "TBFP": "BFPT"}
# Words of a question that name nothing, without their accents.
_IDLE = frozenset("""
thi la co gi nao bao nhieu khi neu sao vi tai cua cho va hay hoac duoc dc bi se do voi trong ve nhu the con mot hai ba
cac nhung nay kia toi ban muon can phai lam xay ra dieu kien di roi luc gay bang dang ma ko vay cung o keo theo dan den
anh huong hau qua chuyen xuong len giup xem tra kiem giai thich biet lien dong thoi ca deu liet ke nguyen nhan ly lai
ngay nhe nha nho hon lon tinh trang hien tuong bao ve khoa tu chua van bat tat moi ai cai dung vua sau truoc nguong
khac nhau giong so sanh compare same differ differs different difference between
check chk what when if is of to how why does do happens happen in on and the an which will would can could cause causes
caused after then it be are was has have goes gets reaches by from for with both all every any or list show tell me please
about there at its this that these those condition conditions reason during while still also only so than comes come occur
occurs oprd logic forbid prmt prot interlock interlocks intlk auto""".upper().split())
_CURRENT = signal_names.marked("dòng")           # the current of a motor; "động" and "đồng" are idle
# Idle where a figure or a level is said to come, "giảm còn 300 t/h"; "giảm tải" says something.
_CHANGES = frozenset("GIAM TANG TUT VOT VUOT DAT".split())

# Read without accents. What a part asks: how a thing comes about, or what comes of it.
_ASKS_WHY = re.compile(r"khi nao|dieu kien|nguyen nhan|vi sao|tai sao|boi dau|\b(?:gi|nao) (?:lam|gay|khien|dan (?:den|toi))\b|"
                       r"\bwhy\b|\bwhen (?:does|do|will|is)\b|\bconditions?\b|\bcauses? of\b|"
                       r"what (?:trips|stops|starts|opens|closes|causes|makes)\b(?! (?:when|if|after|on|with)\b)")
_ASKS_ON = re.compile(r"\bco\b.*\b(?:khong|ko)\b|\bneu\b|\bthi\b|keo theo|anh huong|hau qua|xay ra|dan (?:den|toi)|\bgay\b|\bkhien\b|"
                      r"\b(?:gi|nao)\b.*\b(?:khi|luc)\b(?! nao)|what (?:happens|if|follows|else)|\bif\b|\beffects?\b|\bimpacts?\b|"
                      r"what (?:trips|stops|starts|opens|closes) (?:when|after|on|with)\b")
# What stands behind one of these, or before one of those, is asked about and not supposed.
_FOLLOWS = re.compile(r"thì|thi|gây|gay|dẫn|dan|kéo|keo|khiến|khien|làm|lam|then|causes?\b|lead", re.IGNORECASE)
_GIVEN = re.compile(r"khi|nếu|neu|do|vì|bởi|when|if|because", re.IGNORECASE)
_AND_TOO = re.compile(r"mà|nhưng|nhung|rồi|roi|but", re.IGNORECASE)
_WHETHER = re.compile(r"(.*?)\b(?:có|co)\b(.*\b(?:không|khong|ko)\b.*)", re.IGNORECASE | re.DOTALL)
# "Máy nghiền nào", "máy nghiền thứ 4": which one is not said. "Khi nào", "mức nào" ask something else.
_WHICH = re.compile(r"\b(?!(?:khi|luc|hop|kien|the|hieu|nhan|cach|do|muc|tri|nguong|suat|luong|tai)\b)\w+ nao\b|\b(?:which|any)\b|"
                    r"\bthu (?:\d|nhat|hai|ba|tu|nam)\b|\b(?:dau tien|cuoi cung|con lai|first|second|third|fourth|fifth|last|remaining)\b")
_STANDS = re.compile(r"\b(?:đang|dang|ở|tại|while|at)\b", re.IGNORECASE)
_TOGETHER = re.compile(r"\b(?:ca|hai|2|ba|3|both|all|two|cung|dong thoi|deu|tat ca)\b")
_COMPARES = re.compile(r"khac (?:nhau|gi|biet|voi)|\bgiong\b|so sanh|\bcompare\b|\bdiffer|\bsame\b")


class Named(NamedTuple):
    """What a question names, each written as core/logic_ask.py takes it."""
    things: tuple = ()               # devices and signals to be told of
    supposed: tuple = ()             # [(what comes, what was so before)]: "MBFP INL WTR FLW=300", "MBFP SPD=5000"
    pair: tuple = ()                 # two things to be compared
    does: frozenset = frozenset()    # asked of the devices: "stopped", "tripped", "running", "opened", "closed"


class _Clause(NamedTuple):
    typed: str
    words: list                      # those that say something, in the one spelling
    devices: list                    # [(first word, the one behind the last, [Device], whether the whole family)]
    why: bool = False                # its part asks how it comes about
    joined: bool = False             # an "and" or a "but" joins it to the clause before
    follows: bool = False            # it is what is asked to come of another, or whether it comes at all
    state: str | None = None         # what its devices do; "" when their logic is asked for altogether


def _plain(text: str) -> str:
    return signal_names.bare(signal_names.marked(text)).lower()


def read(table: Table, names: SignalMap, question: str) -> Named:
    return _Reader(table, names).read(question)


class _Reader:
    def __init__(self, table: Table, names: SignalMap):
        self.table, self.names = table, names
        self._ones: dict = {}                    # {words of a device's name, sorted: [number]}
        self._families: dict = {}                # {those without the letter at its end: {letter: number}}
        for number, name in table.device_names().items():
            words = names.spelled(name).split()
            words = words[:-1] if words[-1:] == ["MOT"] and len(words) > 1 else words
            self._ones.setdefault(tuple(sorted(words)), []).append(number)
            if len(words) > 1 and re.fullmatch(_LETTER, words[-1]):
                self._families.setdefault(tuple(sorted(words[:-1])), {})[words[-1]] = number

    def read(self, question: str) -> Named:
        asked = _plain(question[:_READ])
        compares = bool(_COMPARES.search(asked))
        on = bool(_ASKS_ON.search(asked)) and not compares
        things, supposed, so_already, does, before, measured, unread = [], [], [], set(), [], "", False
        for clause in self._stated(self._clauses(question[:_READ]), on):
            figure = _FIGURE.search(clause.typed)
            signal = "" if figure else self._signal(clause)
            named, facts = [], []
            if figure:                   # "24 mm" alone is of what was measured before it
                facts = self._at_figure(clause, figure, before, measured)
                measured, unread = facts[0].rpartition("=")[0] if facts else "", unread or not facts
            elif signal:
                named = self._each(signal, clause)
                facts = [name + "=1" for name in named if self._comes(name)]
            elif clause.state is not None:
                named, facts = self._devices_of(clause, clause.why or on)
            things += named
            if not (facts and (figure or on and not clause.follows) and not clause.why):
                does.update({clause.state} if named and clause.state else ())
            else:
                if supposed and clause.joined and not so_already:
                    supposed[-1][0].extend(facts)
                else:                    # "M-BFP chạy 5.000 rpm, lưu lượng hút còn 300 t/h"
                    supposed.append((facts, so_already))
                so_already = supposed.pop()[0] if self._stands(clause) else []
            if clause.devices:
                first, behind = clause.devices[0][:2]
                before = clause.words[first:behind]
        if so_already:                   # and nothing came upon it
            supposed.append((so_already, []))
        things = tuple(dict.fromkeys(things))[:_THINGS]
        supposed = [] if unread else supposed[:_THINGS]          # half of what was given is another case
        return Named(things, tuple(tuple("; ".join(dict.fromkeys(facts)) for facts in one) for one in supposed),
                     things if len(things) == 2 and compares else (), frozenset(does))

    @staticmethod
    def _stands(clause: _Clause) -> bool:
        """Whether a clause says how things stand while something else comes."""
        return "RUN" in clause.words or bool(_STANDS.search(clause.typed))

    # ── clauses ──
    def _clauses(self, question: str) -> list:
        ends = _ENDS_ACCENTED if any(ord(c) > 127 for c in question) else _ENDS_PLAIN
        parts, found, follows = _PARTS.split(kks.KKS_RE.sub(self._of_tag, question)), [], False
        for part, before in zip(parts[::2], ["", *parts[1::2]]):
            why, joined = bool(_ASKS_WHY.search(_plain(part))), before.isalpha()
            said = ends.split(part)
            goes_on = follows and (joined or before == ",") and len(said) == 1   # "thì máy nghiền, quạt PAF và ..."
            for typed, link, behind in zip(said[::2], ["", *said[1::2]], [*said[1::2], ""]):
                follows = bool(goes_on or _FOLLOWS.match(link) or _GIVEN.match(behind))
                joined = joined or bool(_AND_TOO.match(link))
                for typed, asked in self._whether(typed):
                    if typed.strip():
                        clause = self._clause(typed)._replace(why=why, joined=joined, follows=follows or asked)
                        found.append(clause)
                        joined = False
        return found[:_CLAUSES]

    def _whether(self, typed: str) -> list:
        """[(text, whether it is what is asked)]: "CEP A dừng có gây MFT không" is cut before the
        "có", since something has happened by then; "CEP A có dừng không" is asked as a whole."""
        found = _WHETHER.match(typed)
        if not found:
            return [(typed, False)]
        given = self._clause(found.group(1))
        if _FIGURE.search(given.typed) or not _DONE.keys().isdisjoint(given.words) or self._signal(given):
            return [(given.typed, False), (found.group(2), True)]
        return [(typed, True)]

    def _clause(self, typed: str) -> _Clause:
        words = self._words(_FIGURE.sub(" ", typed))
        if _FIGURE.search(typed) or not _LEVELS.isdisjoint(words):
            words = [word for word in words if signal_names.bare(word) not in _CHANGES]
        clause = _Clause(typed, words, self._devices(words))
        if not clause.devices and not _ALSO.keys().isdisjoint(words) and not self._signal(clause):
            words = [_ALSO.get(word, word) for word in words]
            clause = _Clause(typed, words, self._devices(words))
        return clause

    def _stated(self, clauses: list, on: bool) -> list:
        """The clauses, each with what it says its devices do. One that names some and says no
        more goes with the one before it, "logic dừng của PAF A và PAF B", or else the one behind,
        "CEP A, CEP B và CBP A dừng"; not across a "thì". "CEP A trip, CEP B thì sao" asks for all
        there is on CEP B."""
        clauses = [clause._replace(state=self._state(clause)) for clause in clauses]
        bare = [bool(clause.devices) and clause.state is None and not self._telling(clause) for clause in clauses]
        for step in (1, -1):
            for at in range(len(clauses))[::step]:
                clause, near = clauses[at], at - step
                beside = clauses[near] if bare[at] and clause.state is None and 0 <= near < len(clauses) else None
                if beside and beside.devices and beside.state is not None and (not on or (
                        beside.follows == clause.follows and (step == -1 or clause.joined or beside.why))):
                    clauses[at] = clause._replace(state=beside.state, why=clause.why or beside.why)
                    clauses[max(at, near)] = clauses[max(at, near)]._replace(joined=step == -1 or clause.joined)
        return [clause._replace(state="", follows=True) if on and alone and clause.state is None
                and not any(family for *_named, family in clause.devices) else clause
                for clause, alone in zip(clauses, bare)]

    def _state(self, clause: _Clause):
        said = self._done(clause) if clause.devices else None
        if said is not None:
            return _DONE[clause.words[said]]
        return "" if clause.devices and self._of_logic(clause) else None

    def _of_logic(self, clause: _Clause) -> bool:
        return bool(_OF_LOGIC.search(signal_names.bare(self.names.spelled(clause.typed))))

    def _done(self, clause: _Clause):
        """Where in a clause stands what its devices do, the word nearest to one of them."""
        said = [(min(abs(at - first), abs(at - behind + 1)), at) for first, behind, *_named in clause.devices
                for at, word in enumerate(clause.words) if word in _DONE and not first <= at < behind]
        return min(said)[1] if said else None

    def _words(self, text: str) -> list:
        """The words that say something. One the word lists do not know keeps its accents, so
        "một" is not MOT, the motor."""
        return [word for word in self.names.spelled(text).split()
                if signal_names.bare(word) not in _IDLE or word == _CURRENT]

    def _of_tag(self, tag) -> str:
        """The name in the logic of a KKS tag, or the tag as it stands."""
        found = kks.norm(tag.group())
        devices = self.table.devices(found) if len(found) > 7 else []       # the system alone names no thing
        signals = self.table.tagged(found) if len(found) > 7 and not devices else []
        return devices[0].name or tag.group() if len(devices) == 1 else signals[0][1] if signals else tag.group()

    # ── devices ──
    def _devices(self, words: list) -> list:
        """The devices some words name, the longest name first: [(first word, the one behind the
        last, [Device], whether by the name of the family)]."""
        found, at, longest = [], 0, max(map(len, self._ones), default=0)
        while at < len(words):
            for behind in range(min(len(words), at + longest), at, -1):
                key, after = tuple(sorted(words[at:behind])), words[behind:behind + 1]
                numbers, family = self._ones.get(key), False
                if not numbers and key in self._families and not re.fullmatch(_LETTER, "".join(after)):
                    numbers, family = [number for _letter, number in sorted(self._families[key].items())], True
                if numbers:
                    letters = self._families.get(tuple(sorted(words[at:behind - 1])), {}) if not family else {}
                    while words[behind:behind + 1] and words[behind] in letters:        # "FDF A và B"
                        numbers = [*numbers, letters[words[behind]]]
                        behind += 1
                    found.append((at, behind, [self.table.device(number) for number in numbers], family))
                    at = behind
                    break
            else:
                at += 1
        return found

    def _devices_of(self, clause: _Clause, asks: bool) -> tuple:
        """([the devices a clause asks the logic of], what they do as facts). Nothing when it
        says of them what no logic decides, "dòng khởi động của CEP A", or how to start them."""
        said, plain, state = self._done(clause), _plain(clause.typed), clause.state
        turned = bool(said) and clause.words[said - 1] == "NOT"
        if not asks and (self._telling(clause) or state == "running" and not (turned or self._of_logic(clause))):
            return [], []
        devices = [device for *_place, some, family in clause.devices if not (family and _WHICH.search(plain))
                   for device in (some[:1] if family and not _TOGETHER.search(plain) else some)
                   if not state or (device.kind != "valve" if state == "tripped" else state in STATES[device.kind])]
        names = [device.name if len(self.table.device_named(device.name)) == 1 else device.kks for device in devices]
        if turned and devices:
            ways = STATES[devices[0].kind]
            state = ways[state in (ways[0], "tripped")]
        return names, ["%s=%s" % (name, state) for name in names if state]

    def _telling(self, clause: _Clause) -> list:
        """The words of a clause beside its devices and what they do."""
        inside = {at for first, behind, *_named in clause.devices for at in range(first, behind)}
        return [word for at, word in enumerate(clause.words)
                if at not in inside and word not in _DONE and word not in _KINDS and word != "NOT"]

    # ── signals and measurements ──
    def _signal(self, clause: _Clause) -> str:
        """The signal a clause names, "" for none, or for a clause that is about a device alone."""
        if not self._telling(clause) or _WHICH.search(_plain(clause.typed)):
            return ""
        return self._nearest([word for word in clause.words if word != "NOT"], self._weight)

    def _nearest(self, words: list, weigh) -> str:
        """The name that holds all of some words and the fewest besides; "" where there is none,
        or two. Of names that read the same, "TURB TRIP" and "TURBINE TRIP", the one that
        weighs most; one that weighs nothing is no name for this."""
        needed = Counter({word: words.count(word) if word in _LEVELS else 1 for word in words if word not in _KINDS})
        found: dict = {}
        for name, _score in self.names.find(" ".join(words), _NEAR):
            spelling = self.names.spelling_of(name)
            own = Counter(spelling.split())
            besides = sum((own - needed).values())
            if not needed - own and besides <= (_BESIDES if sum(needed.values()) > 1 else 0):
                found.setdefault(besides, {})[spelling] = None
        for _besides, spellings in sorted(found.items()):
            best = [max((weigh(name), name) for name in self.names.names_spelled(spelling)) for spelling in spellings]
            best = [name for weight, name in best if weight]
            if best:
                return best[0] if len(best) == 1 else ""
        return ""

    def _weight(self, name: str) -> int:
        """How much there is to tell of the signal of this name."""
        signal = self.table.named(name)[0]
        if self.table.never_moves(signal):
            return 0
        return 1 + len(self.table.brings(signal, 1)) if self.table.signal(signal).logic else len(self._limits(name))

    def _each(self, name: str, clause: _Clause) -> list:
        """The names of all the machines meant by one that names none: "cả hai T-BFP cùng trip"
        is BFPT TRIP, so BFPT A TRIP and BFPT B TRIP."""
        words = self.names.spelling_of(name).split()
        for at in range(1, len(words)) if _TOGETHER.search(_plain(clause.typed)) else ():
            each = [self._best(" ".join([*words[:at], letter, *words[at:]])) for letter in "ABCDEF"]
            if each[0] and each[1]:
                return list(filter(None, each))
        return [name]

    def _best(self, spelling: str) -> str:
        """Of the names that read the same the one with the most to tell; "" for none."""
        weight, name = max(((self._weight(name), name) for name in self.names.names_spelled(spelling)), default=(0, ""))
        return name if weight else ""

    def _comes(self, name: str) -> bool:
        """Whether it is an on-off signal that brings something about when it comes."""
        return self._weight(name) > 1 and bool(self.table.signal(self.table.named(name)[0]).logic)

    def _limits(self, name: str) -> list:
        """The limits on a measurement, those of its transmitters with them."""
        signal = self.table.named(name)[0]
        return [] if self.table.signal(signal).logic else [limit for source in dict.fromkeys(
            [*self.table.alike(signal), *self.table.transmitters(signal)]) for limit in self.table.bounds(source)]

    def _at_figure(self, clause: _Clause, figure, before: list, measured: str) -> list:
        """["CONDR HTWL LVL=-490"] of the measurement a clause names at a figure, or []. One that
        names no machine is of the machine named `before`: "M-BFP chạy 5.000 rpm, lưu lượng hút
        còn 300 t/h". One that names nothing at all is of what was `measured` last."""
        unit, what = _UNITS[re.sub(r"\s", "", figure.group(3).lower())]
        words = [word for word in clause.words if word not in _LEVELS and word not in _DONE and word != "NOT"]
        whole = words + ([] if _MEASURED.intersection(words) else [what])
        ways = [[*before, *whole]] * bool(before and not clause.devices) + [whole]
        ways += [words] * (unit == "mm" and len(words) > 1)       # not only a level: an expansion, a travel
        for said in ways:
            name = self._nearest(said, lambda name: len(self._limits(name))) if words else measured
            if name:
                value = _number(*figure.groups()[:2])
                value = self._in_its_unit(value, unit, name) if value is not None else None
                return [] if value is None else ["%s=%.10g" % (name, value)]
        return []

    def _in_its_unit(self, value: float, unit: str, name: str):
        """A figure in the unit of the limits it is held against; None when that is another one."""
        units = {limit.unit.lower() for limit in self._limits(name)}.difference(_UNITLESS)
        if not units or any(one.startswith(unit) for one in units):
            return None if value < 0 and "kpaa" in units else value          # an absolute pressure is never below 0
        its = next((one[:3] for one in units if one[:3] in _IN_KPA), "")
        return value * _IN_KPA[unit] / _IN_KPA[its] if its and unit in _IN_KPA else None


def _number(sign: str, digits: str):
    """5.000 is five thousand, as it is written here, and 5,000 too; 0,5 a half. None for "1.2.3"."""
    whole = re.sub("[.,]", "", digits) if _THOUSANDS.fullmatch(digits) else digits.replace(",", ".")
    try:
        return -float(whole) if sign else float(whole)
    except ValueError:
        return None
