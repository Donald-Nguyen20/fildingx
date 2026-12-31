"""core/logic_lookup.py — asks the logic table (core/logic_table.py) what makes a signal, what
it brings about, and what a device does.

`Table` opens the file and answers with signals by number; core/logic_words.py puts the
answers in words. A signal is always the one its copies copy: `find` and `at` take any of
them and give that one. What is stored is looked up, a question nobody stored ("these two
at once") is worked out on the spot by core/logic_gates.py, in thousandths of a second.

One table may be asked from several threads, one question at a time. Qt-free.
"""
from __future__ import annotations

import contextlib
import json
import re
import threading
from typing import NamedTuple

from core import logic_blocks, logic_gates, logic_table
from core.logic_conditions import Conditions, opposite
from core.logic_gates import Effect
from core.logic_limits import Limit, limits
from core.logic_net import _GLOBAL


class Signal(NamedTuple):
    id: int
    name: str                        # "" when neither it nor a copy has one
    sheet: str                       # "TSQ_A 155-17", where it is made
    file: str                        # its address, as logic_query.py takes it
    sheet_id: int
    net: str
    logic: bool                      # on or off, not a figure
    shown: bool = False              # the operator's screen has it and nothing in the logic goes by it

    @property
    def ref(self) -> str:
        return "%s|%s|%s" % (self.file, self.sheet_id, self.net)


class Device(NamedTuple):
    id: int
    kks: str
    name: str
    kind: str                        # "motor", "valve" or "breaker"
    symbol: str
    sheet: str
    pins: dict                       # {pin name: (signal, inverted)}
    outputs: dict                    # {output name: signal}


class Stage(NamedTuple):
    devices: tuple                   # (("CEP A", "stopped"), …): what has happened by now; () at first
    effects: list                    # [Effect] from then on
    still: frozenset = frozenset()   # the numbers of the devices that have stopped by now


_FAMILY = re.compile(r"(?<![A-Za-z0-9])(?:[A-Z]|\d)(?![A-Za-z0-9])")    # the letter or figure that tells twins apart
_ONE_OF = re.compile(r"[A-Z]?(?: (?:[A-D]|[RL]|(?:[RL] ?)?\d))?")    # what a transmitter's name adds: " A", " 2", " L 1"; "E A" to "G-SID"
_PUT_OUT = re.compile(                                              # what a machine puts out is low: "CBP OTL WTR PRESS LO LO"
    r"(.+?) (?:OL|OTL|OUTLET|DSCH|DISCH) (?:.* )?(?:PRESS|PRS|FLW|FLOW) (?:LO|LOW)\b(?!.*SIM).*")
_ASIDE = re.compile(                                                # what a name adds of how the figure is come by
    r" ?\((?:MC-[ABC]|BALANCING|MVG|(?:AFR|BFR) (?:LAG|RATE LM)|FOR DCS|TSQ-[AB]|MPag|kPaa|%)\)$")
# What a device does for certain: by a pin that forces it, or by the command it is given.
_FORCED = {"forced_stop": "stopped", "outside_stop": "stopped", "forced_close": "closed", "forced_open": "opened"}
_COMMANDS = {"start_cmd": "running", "stop_cmd": "stopped", "open_cmd": "opened", "close_cmd": "closed"}
_EVENT = 200                         # moving so many signals is an event of the unit: MFT 3,233, a turbine trip 473
_AT_ONCE = 500                       # signals read by one query


def _same_measurement(name: str, other: str) -> bool:
    """Whether a figure is called as one transmitter of a measurement is: "DFWT LVL A" of
    "DFWT LVL", or the same in one of the turbine controller's three CPUs. What is made up
    for a test, "(SIM)", is not."""
    if "SIM" in other:
        return False
    name, other = _ASIDE.sub("", name), _ASIDE.sub("", other)
    return bool(_ONE_OF.fullmatch(other[len(name):])) if other.startswith(name) else \
        name.startswith(other) and len(name) - len(other) <= 1       # "G-SIDE", "G-SID"


class Table:
    def __init__(self, path: str):
        self.path = path
        self._con = logic_table._connect(path)
        self._lock = threading.RLock()
        self._seen: dict = {}                # the signals told so far
        self._events: dict = {}

    def close(self) -> None:
        with self._lock, contextlib.suppress(Exception):
            self._con.close()

    def _rows(self, sql: str, args=()) -> list:
        with self._lock:
            return self._con.execute(sql, args).fetchall()

    @property
    def facts(self) -> dict:
        return dict(self._rows("SELECT name, value FROM meta"))

    # ── the network, read when a question needs it ──
    @property
    def gates(self) -> logic_gates.Gates:
        with self._lock:
            if not hasattr(self, "_gates"):
                body = dict(self._rows("SELECT name, body FROM part"))
                base = [None] * (len(body["maker"]) // 4)
                for signal, value in _unpacked(body["base"]).items():
                    base[signal] = value
                self._fixed = _unpacked(body["fixed"])
                self._gates = logic_gates.Gates.unpack(body, json.loads(body["codes"]), base, self._settings)
                self._conditions = Conditions(self._gates, self._fixed, lambda s: bool(self.signal(s).name))
            return self._gates

    @property
    def fixed(self) -> dict:
        """{signal: value} the constants and switches of the design settle."""
        self.gates
        return self._fixed

    def is_switch(self, signal: int) -> bool:
        """Whether a signal is a digital switch of the design, for the engineers to turn."""
        self.gates
        return self._conditions.is_switch(signal)

    def never_moves(self, signal: int) -> bool:
        """Whether the design holds a signal at one value for good."""
        return signal in self.fixed and not self.is_switch(signal)

    def _settings(self, block: int) -> dict:
        found = self._rows("SELECT par FROM setting WHERE block = ?", (block,))
        return json.loads(found[0][0]) if found else {}

    # ── which signal ──
    def signal(self, signal: int) -> Signal:
        if signal not in self._seen:
            self._read([signal])
        return self._seen[signal]

    def _read(self, signals: list) -> None:
        """Take in what some signals are, many at a time: an MFT moves thousands."""
        wanted = [signal for signal in dict.fromkeys(signals) if signal not in self._seen]
        for at in range(0, len(wanted), _AT_ONCE):
            some = wanted[at:at + _AT_ONCE]
            for signal in some:
                self._seen[signal] = Signal(signal, "", "", "", 0, "", True)
            for *found, logic in self._rows(
                    "SELECT s.id, COALESCE(s.called, s.name, ''), COALESCE(t.label, c.name), c.file, s.sheet, s.net, "
                    "s.logic FROM signal s JOIN controller c ON c.id = s.controller "
                    "LEFT JOIN sheet t ON t.controller = s.controller AND t.sheet = s.sheet "
                    "WHERE s.id IN (%s)" % ",".join("?" * len(some)), some):
                self._seen[found[0]] = Signal(*found, bool(logic), logic == logic_table._SHOWN)

    def at(self, file: str, sheet: int, net: str):
        """The signal at an address, None when there is none."""
        where = "" if _GLOBAL.match(net) else " AND s.sheet = %d" % int(sheet)
        rows = self._rows("SELECT s.same FROM signal s JOIN controller c ON c.id = s.controller "
                          "WHERE c.file = ? COLLATE NOCASE AND s.net = ?" + where + " ORDER BY s.id LIMIT 1", (file, net))
        return rows[0][0] if rows else None

    def called(self, file: str, sheet: int, net: str) -> str:
        """What the signal at an address is called there; "" for one without a name."""
        where = "" if _GLOBAL.match(net) else " AND s.sheet = %d" % int(sheet)
        rows = self._rows("SELECT COALESCE(s.called, s.name, '') FROM signal s JOIN controller c ON c.id = s.controller "
                          "WHERE c.file = ? COLLATE NOCASE AND s.net = ?" + where + " ORDER BY s.id LIMIT 1", (file, net))
        return rows[0][0] if rows else ""

    def file(self, word: str) -> str:
        """A design database by its name or the first word of it: "01" is "01 UCS.db"."""
        files = [row[0] for row in self._rows("SELECT file FROM controller")]
        word = word.strip().lower()
        return next((f for f in files if f.lower() == word), "") or \
            next((f for f in files if f.lower().split()[0] == word), "")

    def named(self, name: str, held: int | None = None) -> list:
        """The signals of exactly this name. A measurement with limits comes first, before the raw
        count it is worked out from; then what brings about most, `held` at 1 or 0 or either way:
        a vote on three transmitters and what hands it on may all be "FURN PRS LO LO LO". Behind
        them the signals whose own name does not say it: a register sent on as "TURBINE RESET"
        is "TURBINE TRIPPED" where it is made, and "CONDR VAC LO LO A" may stand on a copy of
        the vote on A, B and C. Last what never moves, an alarm level without a limit or a
        place nobody uses."""
        name = " ".join(name.split())
        rows = self._rows(
            "SELECT s.same, (SELECT min(through) FROM bound WHERE source = s.same), "
            "(SELECT count(*) FROM effect WHERE cause = s.same AND held = coalesce(?2, held)), "
            "(SELECT count(*) FROM pin WHERE signal = s.same) + count(*) "
            "FROM signal s WHERE s.name = ?1 OR s.called = ?1 GROUP BY s.same", (name, held))
        own = {row[0]: self.signal(row[0]).name for row in rows}
        return [signal for signal, *_weighs in sorted(rows, key=lambda r: (
            len(rows) > 1 and self.never_moves(r[0]),
            own[r[0]] != name and not logic_table._says(own[r[0]], name),
            2 if r[1] is None or own[r[0]] != name else r[1], -r[2], -r[3], r[0]))]

    def search(self, text: str, most: int = 40) -> list:
        """[(name, its own number, the signal)] of the signals with a name that holds every
        word typed, in any order; the name nearest to the text first. The number is where
        that name stands, which may be on a copy of the signal."""
        words = text.upper().split()
        if not words:
            return []
        like = ["%" + re.sub(r"([%_!])", r"!\1", word) + "%" for word in words]
        rows = self._rows("SELECT id, same, name, called FROM signal WHERE " + " AND ".join(
            ["(name LIKE ? ESCAPE '!' OR called LIKE ? ESCAPE '!')"] * len(words)),
            [word for word in like for _name_or_called in (1, 2)])
        typed, best = " ".join(words), {}
        for number, signal, *names in rows:
            for name in filter(None, names):
                if all(word in name.upper() for word in words):
                    rank = name.upper() != typed, not name.upper().startswith(typed), len(name), name, \
                        number != signal, number
                    best[signal] = min(rank, best.get(signal, rank))
        near = sorted((rank, signal) for signal, rank in best.items())[:most]
        weighs = dict(self._rows("SELECT cause, count(*) FROM effect WHERE cause IN (%s) GROUP BY cause" % ",".join(
            "?" * len(near)), [signal for _rank, signal in near]))        # of one name, what brings about most first
        near.sort(key=lambda one: (one[0][:4], -weighs.get(one[1], 0), one[0][4:]))
        return [(name, number, signal) for (*_near, name, _copy, number), signal in near]

    # ── what makes it, and what it makes ──
    def when(self, signal: int, value: int = 1, most: int = 60):
        """The expression under which a signal is 1, or 0 (core/logic_conditions.py)."""
        self.gates
        item = self._conditions.when(signal, most)
        return item if value else opposite(item)

    def switched_off(self, signal: int) -> list:
        """[(expression, "DSW-2", its side)] of what a digital switch of the design leaves
        without a say in a signal."""
        g, out = self.gates, []
        for item, switch in self._conditions.switched_off(signal):
            out.append((item, g.block(g.maker[switch]).par.get("1") or "a switch", int(self._fixed[switch])))
        return out

    def brings(self, signal: int, held: int) -> list:
        """[Effect] of one named signal, as stored."""
        return [Effect(*row) for row in self._rows(
            "SELECT signal, value, after, lasts, at_least FROM effect WHERE cause = ? AND held = ? ORDER BY turn",
            (signal, held))]

    def events(self) -> dict:
        """{signal: how many it moves} of those that move the whole unit when they come."""
        if not self._events:
            self._events = dict(self._rows("SELECT cause, count(*) FROM effect WHERE held = 1 "
                                           "GROUP BY cause HAVING count(*) >= ?", (_EVENT,)))
        return self._events

    def brought_by(self, signal: int, value: int) -> list:
        """[(cause, held)] that bring a signal to a value for certain, each alone."""
        return self._rows("SELECT DISTINCT cause, held FROM effect WHERE signal = ? AND value = ?", (signal, value))

    def what_if(self, facts: dict, given: dict = None, before: dict = None) -> list:
        """[Effect] on named signals when all of `facts` come at once."""
        return self._named(self.gates.what_if(facts, given, before))

    def levels(self, figures: dict, before: dict = None) -> tuple:
        """({level: 1 or 0}, [(measurement, Limit, [the named signals that wait for it])]): what
        measurements at these figures settle, and the limits they leave open. Such a one moves
        with another signal, may be cut out, or the figure lies between it and where it goes
        off again."""
        if not figures:
            return {}, []
        run = logic_gates.Run(self.gates)
        effects = run.come(figures, before).effects
        known = {**figures, **{e.signal: e.value for e in effects if isinstance(e.value, float)}}
        left = {limit.signal: (source, limit) for source in known for limit in self.bounds(source)
                if run.stands(limit.signal) is None}
        return {e.signal: e.value for e in effects if e.value in (0, 1) and self.limit(e.signal)}, [
            (source, limit, [level] if self.signal(level).name else
             [s for s in self.readers(level) if run.stands(s) is None]) for level, (source, limit) in left.items()]

    def _named(self, answer) -> list:
        self._read([effect.signal for effect in answer.effects])
        return [effect for effect in answer.effects if self.signal(effect.signal).name]

    def course(self, facts: dict, given: dict = None, before: dict = None, most: int = 4) -> list:
        """[Stage]: what follows from `facts`, then what follows once the devices this tells to
        stop, start, open or close have done so, and so on."""
        run = logic_gates.Run(self.gates, given)
        out, came, coming, stands, told = [], (), facts, {}, set()
        still = {device for fact in facts.items() for device, in self._rows(
            "SELECT device FROM contact WHERE signal = ? AND value = ? AND state = 'stopped'", fact)}
        while True:
            effects = self._named(run.come(coming, before if not out else None))
            fresh = [e for e in effects if (e.signal, e.value) not in told]
            told.difference_update((e.signal, 1 - e.value) for e in fresh if e.value in (0, 1))
            told.update((e.signal, e.value) for e in fresh)
            if fresh or not out:
                out.append(Stage(came, fresh, frozenset(still)))
            obeyed = {number: way for number, way in self._told_to(
                fresh if came else [*(Effect(s, v, 0.0, 0.0) for s, v in facts.items()), *fresh]).items()
                if stands.get(number) != way}
            stands.update(obeyed)
            still = {number for number in {*still, *stands} if stands.get(number, "stopped") == "stopped"}
            devices, coming = sorted(((self.device(number), way) for number, way in obeyed.items()),
                                     key=lambda one: (one[0].name, one[0].kks)), {}
            for device, way in devices:
                coming.update(self.contacts(device, way))
                told.update((device.outputs[pin], 0) for pin in _COMMANDS if pin in device.outputs)
            coming = {s: v for s, v in coming.items() if s not in self._fixed and run.stands(s) != v}
            if not coming or len(out) >= most:
                return out
            came = tuple((self.known_by(device), way) for device, way in devices)

    def runs_dry(self, still) -> list:
        """[(signal, [the machines])] of the signals that say that the pressure or the flow
        behind some machines is low, once all of these are among those that stand `still`: CBP
        OTL WTR PRESS LO LO behind CBP A and CBP B. No wire leads there, the plant does it, so
        it goes by the names alone, and tells those that bring something about."""
        if not hasattr(self, "_put_out"):
            machines, self._put_out = {}, []
            for number, name in self._rows("SELECT id, name FROM device WHERE kind = 'motor' AND name <> '' ORDER BY name"):
                machines.setdefault(re.sub(r"[ \d][A-Z\d]$", "", _plain(name)), {})[number] = name
            low = [signal for signal, in self._rows("SELECT DISTINCT same FROM signal WHERE logic = 1 AND name LIKE '% LO%'")]
            self._read(low)
            for signal in low:
                named = _PUT_OUT.fullmatch(_plain(self.signal(signal).name))
                if named and named[1] in machines and self.brings(signal, 1) and not self.never_moves(signal):
                    self._put_out.append((signal, machines[named[1]]))
        return [(signal, [*machines.values()]) for signal, machines in self._put_out if machines.keys() <= set(still)]

    def _told_to(self, effects: list) -> dict:
        """{device number: "stopped", …} of the devices some effects command for certain."""
        found, both = {}, set()
        for effect in effects:
            if effect.value not in (0, 1):
                continue
            for number, pin, is_out, inverted in self._rows(
                    "SELECT device, name, output, inverted FROM pin WHERE signal = ?", (effect.signal,)):
                way = (_COMMANDS if is_out else _FORCED).get(pin)
                if way and effect.value == 1 - inverted:
                    if found.setdefault(number, way) != way:
                        both.add(number)
        return {number: way for number, way in found.items() if number not in both}

    def contacts(self, device: Device, state: str) -> dict:
        """{signal: value} of all the contacts that tell of a device, to whichever controller,
        once it is "stopped", "running", "opened" or "closed"."""
        return dict(self._rows("SELECT signal, value FROM contact WHERE device = ? AND state = ?", (device.id, state)))

    def says(self, signal: int, value: int) -> tuple:
        """("IDF-1A MOTOR stopped", {signal: value}): what a contact at a value says of its device,
        and all that the contacts of the device read then, since IDF A RUN goes to BSQ-A by one
        and to BPS_A by another. A valve that is not open need not be closed yet: nothing is
        said of it then, and only what tells the same goes along. ("", {}) for any other signal."""
        rows = self._rows("SELECT c.device, c.state, c.tells, d.kind FROM contact c JOIN device d ON d.id = c.device "
                          "WHERE c.signal = ? AND c.value = ?", (signal, value))
        if not rows:
            return "", {}
        (number, state, tells, kind), = rows
        device = self.device(number)
        if tells == state or kind != "valve":
            return "%s %s" % (self.known_by(device), state), self.contacts(device, state)
        return "", dict(self._rows("SELECT signal, value FROM contact WHERE device = ? AND state = ? AND tells = ?",
                                   (number, state, tells)))

    def readers(self, signal: int, logic: bool = True) -> list:
        """The named on-off signals whose condition speaks of this one; the named figures
        worked out from it with `logic` False."""
        g, found, seen, edge = self.gates, {}, {signal}, [signal]
        while edge and len(seen) < 4000:
            at = edge.pop(0)
            for block in g.read_by(at):
                for _pin, out in g.outputs(block)[:1] if g.kind[block] != logic_gates.OTHER else g.outputs(block):
                    if out in seen or out in self._fixed:
                        continue
                    seen.add(out)
                    if not self.signal(out).name:
                        edge.append(out)
                    elif self.signal(out).logic == logic:
                        found[out] = None
        return list(found)

    # ── one measurement at several places ──
    def stages(self, signal: int) -> list:
        """A figure and those of its name worked out from it: the measurement as it comes in,
        then as it is behind a check of its quality, or a compensation."""
        found = [signal]
        for one in found:                    # it grows by the way
            found += self._of_its_name(signal, self.readers(one, logic=False), found)
        return found

    def alike(self, signal: int) -> list:
        """Everywhere the figure of a measurement stands under its name: its `stages`, then what
        hands it on as it is, through a switch, a filter or a limiter, and the same place in the
        twin controller."""
        found = self.stages(signal)
        for one in found:
            found += self._of_its_name(signal, [
                *self._handed_from(one), *self.at_twin(one), *self.readers(one, logic=False)], found)
        return found

    def _of_its_name(self, signal: int, near: list, but: list) -> list:
        name = self.signal(signal).name
        return [s for s in dict.fromkeys(near) if s not in but and name and self.signal(s).name == name]

    def _handed_from(self, signal: int) -> list:
        """The named figures that come out as this one unchanged, sooner or later."""
        g, found, seen = self.gates, [], [signal]
        for one in seen:
            block = g.maker[one]
            pins = logic_blocks.handed_on(g.block(block)) if block >= 0 else ()
            for pin, source, _turned in g.inputs(block) if pins else ():
                if pin in pins and source not in seen and source not in self._fixed:
                    (found if self.signal(source).name else seen).append(source)
        return found

    def transmitters(self, signal: int) -> list:
        """The figures one measurement comes in as, each from a transmitter of its own: the A,
        B and C that CONDR HTWL LVL is chosen from. The trips go by two of these three, never
        by the one that is chosen."""
        g, mine, found, seen = self.gates, self.signal(signal).name, [], self.alike(signal)
        for one in seen:                     # it grows by the way
            whole = g.block(g.maker[one]) if g.maker[one] >= 0 else None
            if whole is None:
                continue
            pins, one_thing = logic_blocks.chosen_among(whole), logic_blocks.of_one_measurement(whole)
            for pin, source, _turned in g.inputs(g.maker[one]):
                if pin not in (pins or logic_blocks.handed_on(whole)) or source in seen or source in self._fixed:
                    continue
                name = self.signal(source).name
                if not name or one_thing or _same_measurement(mine, name):
                    seen.append(source)
                    first = self.named(name)[0] if name else source      # where the figure is typed that is called so
                    found += [first] * (source in self.alike(first)) + [source] if name else []
        return [source for source in dict.fromkeys(found) if source != signal]

    def numbered(self, name: str) -> list:
        """The transmitters that are called by the name of a measurement and a letter or a
        number: PULV A O/L TEMP is one thermocouple on UCS, and BMS_A trips the mill by a second
        one, PULV A O/L TEMP 2. A name of one word, "MV", is not a measurement's own."""
        names = [other for column in ("name", "called") for (other,) in self._rows(
            "SELECT DISTINCT %s FROM signal WHERE logic = 0 AND %s > ? AND %s < ?" % ((column,) * 3), (name + " ", name + "!"))]
        return list(dict.fromkeys(self.named(other)[0] for other in names if _ONE_OF.fullmatch(other[len(name):]))) \
            if " " in name else []

    def at_twin(self, signal: int) -> list:
        """The same place in the controller that does the same beside this one, BPS_B's of
        BPS_A's, where a signal of the same name stands."""
        return [other for (other,) in self._rows(
            "SELECT DISTINCT o.same FROM signal s JOIN controller c ON c.id = s.controller "
            "JOIN signal o ON o.controller = c.twin AND o.net = s.net AND o.sheet = s.sheet WHERE s.id = ?", (signal,))
            if other != signal and self.signal(other).name == self.signal(signal).name != ""]

    # ── limits ──
    def limit(self, signal: int):
        """The Limit a signal is the level of, and the signal it stands on; None for any other."""
        g = self.gates
        block = g.maker[signal]
        if block < 0 or g.kind[block] != logic_gates.OTHER:
            return None
        found = next((limit for limit in self._limits(block) if limit.signal == signal), None)
        source = next((s for pin, s, _inverted in g.inputs(block) if pin == 1), None)
        return None if found is None or source is None else (found, source)

    def _limits(self, block: int) -> list:
        """The limits of a block; one that only a fault or a button cuts out is told without."""
        base = self.gates.base
        return [limit._replace(cut=()) if limit.cut and base[limit.cut[0]] == 1 - limit.cut[1] else limit
                for limit in limits(self.gates.block(block), self.fixed)]

    def bounds(self, signal: int) -> list:
        """[Limit] on a measurement, from the lowest figure up; those that move with another
        signal last."""
        g, found = self.gates, []
        for side, at, back, unit, made in self._rows(
                "SELECT side, at, back, unit, signal FROM bound WHERE source = ? ORDER BY at, side", (signal,)):
            own = self.limit(made)
            found.append((own[0] if own else Limit(made, side, at, back, unit, 0.0))._replace(
                side=side, at=at, back=back, unit=unit))
        for block in g.read_by(signal):
            if g.kind[block] == logic_gates.OTHER and any(pin == 1 and s == signal for pin, s, _turned in g.inputs(block)):
                found += [limit for limit in self._limits(block)
                          if not isinstance(limit.at, float) and limit.signal not in self.fixed]
        return found

    # ── devices ──
    def known_by(self, device: Device) -> str:
        """A device's name, with its tag where that alone would not tell which one it is."""
        return device.name if len(self.device_named(device.name)) == 1 else ("%s %s" % (device.name, device.kks)).strip()

    def device_named(self, name: str) -> list:
        """The devices of exactly this name."""
        return self._devices("d.name = ? COLLATE NOCASE", (" ".join(name.split()),))

    def device_names(self) -> dict:
        """{number: name} of every device that has one."""
        return dict(self._rows("SELECT id, name FROM device WHERE name <> ''"))

    def devices_like(self, text: str, most: int = 6) -> list:
        """The devices whose name holds every word typed, the shortest name first."""
        words = text.split()
        return self._devices(" AND ".join(["d.name LIKE ? ESCAPE '!'"] * len(words)) + " AND d.name <> ''", tuple(
            "%" + re.sub(r"([%_!])", r"!\1", word) + "%" for word in words),
            "LENGTH(d.name), d.name LIMIT %d" % most) if words else []

    def devices(self, kks: str) -> list:
        """The motors, valves and breakers whose tag starts so."""
        return self._devices("d.kks >= ? AND d.kks < ?", (kks, kks + "\x7f"))

    def device(self, number: int) -> Device:
        return self._devices("d.id = ?", (number,))[0]

    def _devices(self, where: str, args: tuple, order: str = "d.kks, d.id") -> list:
        rows = self._rows("SELECT d.id, d.kks, d.name, d.kind, d.symbol, COALESCE(t.label, '') FROM device d "
                          "LEFT JOIN sheet t ON t.controller = d.controller AND t.sheet = d.sheet "
                          "WHERE " + where + " ORDER BY " + order, args)
        out = []
        for row in rows:
            pins, outputs = {}, {}
            for name, signal, inverted, is_out in self._rows(
                    "SELECT name, signal, inverted, output FROM pin WHERE device = ?", (row[0],)):
                if is_out:
                    outputs[name] = signal
                else:
                    pins[name] = (signal, bool(inverted))
            out.append(Device(*row, pins, outputs))
        return out

    def twins(self, device: Device) -> tuple:
        """(names of the devices like it by name whose commands are the same logic, those whose
        commands are not), by the codes stored: "CEP B" for "CEP A", "PULV B" to "PULV E"."""
        family = _FAMILY.sub("?", device.name)
        if not device.name or family == device.name:
            return [], []
        codes: dict = {}
        for number, name, pin, bits in self._rows(
                "SELECT d.id, d.name, c.pin, c.bits FROM device d JOIN code c ON c.device = d.id "
                "WHERE d.kind = ? AND d.name GLOB ?", (device.kind, family.replace("[", "[[]"))):
            if _FAMILY.sub("?", name) == family:
                codes.setdefault((number, name), {})[pin] = bits
        mine = codes.pop((device.id, device.name), None)
        same = [name for (_id, name), bits in codes.items() if bits == mine]
        return same, [name for (_id, name), bits in codes.items() if bits != mine]

    def tagged(self, kks: str) -> list:
        """[(tag, name, signal)] of the measurements, alarms and buttons whose tag starts so."""
        return self._rows("SELECT kks, name, signal FROM tag WHERE kks >= ? AND kks < ? ORDER BY kks, turn",
                          (kks, kks + "\x7f"))

    def titled(self, title: str) -> list:
        """The signals of the alarm, the button or the station of this title, as the operator's
        screen has it: the measurement first."""
        return list(dict.fromkeys(row[0] for row in self._rows(
            "SELECT signal FROM tag WHERE name = ? ORDER BY turn, kks", (" ".join(title.split()),))))

    def acts_on(self, signal: int, value: int) -> list:
        """[(device number, device name, pin name)] a signal acts on when it is at a value."""
        return self._rows("SELECT d.id, d.name, p.name FROM pin p JOIN device d ON d.id = p.device "
                          "WHERE p.signal = ? AND p.output = 0 AND p.inverted = ? ORDER BY d.id",
                          (signal, 1 - value)) if value in (0, 1) else []


def _plain(name: str) -> str:
    """A name in letters, figures and single spaces: "M-BFP O/L" is "MBFP OL"."""
    return " ".join(re.sub(r"[^A-Z0-9 ]", "", name.upper()).split())


def _unpacked(body: bytes) -> dict:
    return dict(zip(*json.loads(body)))
