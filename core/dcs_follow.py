"""core/dcs_follow.py — a DCS signal's logic read on across sheets, both ways.

ui/dcs_logic/cond_tree.py builds the logic of one signal on the sheet that makes
it and stops at whatever comes from another sheet, at an operator's button, at a
point read from the plant, at a 2-out-of-3 gate. The Swing Load report of
2026-12-26 showed what that costs: a stop that hung on one more sheet was
reported as "no such logic found", and the button that switches a function off
was a line saying "via LBP2_TG". This module reads on:

- `read` is the logic behind a signal with those branches opened: an input made on
  another sheet, or by another controller, is replaced by the logic that makes it,
  nearest the signal first, for as long as the whole still fits a page (`rows`).
  One that is left carries the place it is made, so its own tree is one call away.
- `uses` is the other direction, and the one that says what a change of the signal
  does: every signal and every control block it reaches, on every sheet, and what
  holding it at 1 or at 0 does to each. That last part is worked out, not guessed:
  the logic between the two is computed with every other input unknown.
- `curves` gives the function generators behind the comparators of a tree, and the
  switch that selects each: where a threshold that moves with a button is to be found.

How a net crosses, measured over 1,800 sheets of 12 controllers: "HA104C-08" is
net 08 of the sheet whose PANO is HA and PASHEETNO 104C, and that sheet makes it
nearly always (5,874 of 5,874 sampled), on the twin controller when this one has no
such sheet; a register (DR3501) carries a signal of
another controller, found by its name; DI1511 is a point read from the plant, or a
contact wired from another controller, whose output of that name says whom it is for.

Qt-free. The databases are opened read-only by ui/dcs_logic/dbreader. That folder
is a verbatim copy of its upstream, so what it does not know is added here.
"""
from __future__ import annotations

import re
from collections import deque

import logic_query as lq
from ui.dcs_logic import cond_tree, dbreader, sheet_render, signal_graph

# Blocks that hand their first input on and give it a tag: digital input with alarm,
# digital data link, serial SOE point, analog data link. Their other output is the
# quality of the point, not its value.
POINTS = {"822E", "822F", "82FD", "82FE", "82D5", "8227"}
ALARM_POINTS = {"822E", "82FE", "82D5"}
DIGITAL_IN, DIGITAL_OUT, ANALOG_IN = "40E2", "40E3", "40E4"
CONSTANT = "4052"                   # SG, the signal generator: parameter 2, unit in 3
# The transfers, T and Tb: pin 1 is the switch, and the output is pin 2 (X1) while it
# is at 1 and pin 3 (X2) while it is at 0 (6F6S0280 p. 120; which pin is which from
# where macro_pins.json draws them, the same on all twelve).
TRANSFERS = {"4048", "4049", "404A", "404B", "404C", "404D",
             "4073", "4074", "4075", "4076", "4090", "4091"}
TWO_OF_THREE = {"400E", "102F", "513F"}
CURVE = "4035"                      # a function generator: name, points, units, title, x y x y
TERMINAL = "E0B1"                   # the frame a signal enters or leaves a sheet by

ROWS = 24                           # inputs a tree is read on to: a page of a report
MAX_CURVES = 16
MAX_USES = 60                       # lines of `uses`

_BUTTON_PIN = re.compile(r"^(\d+) PB ON$")
_LAMP_PIN = re.compile(r"\bLamp$")
_POINT_NET = re.compile(r"^[AD][IQ]\d{4}$")
_REGISTER = re.compile(r"^[A-Z]{2}\d{4}$")
_SHEET_NET = re.compile(r"^[A-Z0-9]{4,8}-\w+$")
_TAG = re.compile(r"^\d{2}[A-Z]{3}\d{2}")
_ALWAYS = re.compile(r"^ALWAYS ([01])$")
_NO_NAME = {"", "-", "SPARE"}


# ── what is on a sheet ───────────────────────────────────────────────────────

_BLOCKS: dict = {}


def _blocks(db: str, sheet) -> dict:
    """{block: (macro code, symbol, [(pin number, net, inverted)])} of one sheet."""
    key = (db, sheet)
    if key not in _BLOCKS:
        found: dict = {}
        for bid, symbol, code, pin, net, sign in dbreader.connect(db).execute(
                "SELECT b.BLOCK_ID, b.SYMBOL, b.MACROCODE, p.PINNO, p.SIGNALID, p.NOT_SIGN "
                "FROM CAD_BLOCK b JOIN CAD_BLOCK_PIN p ON p.BLOCK_ID = b.BLOCK_ID "
                "WHERE b.ID = ? ORDER BY b.BLOCK_ID, p.PINNO", (sheet,)):
            block = found.setdefault(bid, ((code or "").upper(), symbol or "", []))
            block[2].append((pin, dbreader._clean(net), dbreader._clean(sign) == "1"))
        _BLOCKS[key] = found
    return _BLOCKS[key]


def _spec(symbol: str) -> dict:
    spec = (sheet_render._macro_pins() or {}).get(symbol)
    return spec if isinstance(spec, dict) else {}


def _is_out(symbol: str, pins: list, index: int) -> bool:
    return signal_graph._pin_out(_spec(symbol), pins[index][0], index, len(pins))


def _pin_label(symbol: str, number) -> str:
    return ((_spec(symbol).get("pins") or {}).get(str(number)) or {}).get("name") or ""


def _out_pin(db: str, sheet, bid, net: str):
    """The number of the output pin of a block a net leaves by."""
    _code, symbol, pins = _blocks(db, sheet).get(bid) or ("", "", [])
    return next((p[0] for i, p in enumerate(pins)
                 if p[1] == net and _is_out(symbol, pins, i)), None)


def _faceplate(slots: dict) -> tuple:
    """(KKS tag, name) of a block the operator sees or the plant is wired to."""
    tag, name = slots.get("1", ""), slots.get("2", "")
    return (tag, " ".join(name.split())) if _TAG.match(tag) else ("", "")


_POINT_NAMES: dict = {}


def _plant_point(db: str, net: str) -> tuple:
    """(tag, name, where it is wired from) of a point read from the plant:
    10HNC01EA001XB01, IDF A FAN DE BRG X VIB HH TRIP, VMS. The input block that
    holds it is on a sheet of its own."""
    if db not in _POINT_NAMES:
        slots: dict = {}
        nets: dict = {}
        cur = dbreader.connect(db).cursor()
        for bid, signal in cur.execute(
                "SELECT b.BLOCK_ID, p.SIGNALID FROM CAD_BLOCK b JOIN CAD_BLOCK_PIN p "
                "ON p.BLOCK_ID = b.BLOCK_ID WHERE b.MACROCODE IN (?, ?) AND p.PINNO = 1",
                (DIGITAL_IN, ANALOG_IN)):
            nets[bid] = dbreader._clean(signal)
        for bid, number, value in cur.execute(
                "SELECT p.BLOCK_ID, p.PARAMNO, p.PARAMVALUE FROM CAD_BLOCK_PARAM p "
                "JOIN CAD_BLOCK b ON b.BLOCK_ID = p.BLOCK_ID WHERE b.MACROCODE IN (?, ?)",
                (DIGITAL_IN, ANALOG_IN)):
            slots.setdefault(bid, {})[str(number)] = " ".join(dbreader._clean(value).split())
        _POINT_NAMES[db] = {
            nets[bid]: (s.get("3", ""), s.get("4", ""), s.get("5", ""))
            for bid, s in slots.items() if bid in nets}
    return _POINT_NAMES[db].get(net, ("", "", ""))


_CONTACTS: dict = {}


def _contacts(paths: dict) -> dict:
    """{name: [(db, sheet, net, where it is wired to)]} of every controller's digital
    outputs."""
    key = tuple(sorted(paths.values()))
    if key not in _CONTACTS:
        found: dict = {}
        for db in key:
            cur, slots, nets = dbreader.connect(db).cursor(), {}, {}
            for bid, sheet, signal in cur.execute(
                    "SELECT b.BLOCK_ID, b.ID, p.SIGNALID FROM CAD_BLOCK b JOIN CAD_BLOCK_PIN p "
                    "ON p.BLOCK_ID = b.BLOCK_ID WHERE b.MACROCODE = ?", (DIGITAL_OUT,)):
                nets[bid] = (sheet, dbreader._clean(signal))
            for bid, number, value in cur.execute(
                    "SELECT p.BLOCK_ID, p.PARAMNO, p.PARAMVALUE FROM CAD_BLOCK_PARAM p "
                    "JOIN CAD_BLOCK b ON b.BLOCK_ID = p.BLOCK_ID WHERE b.MACROCODE = ?",
                    (DIGITAL_OUT,)):
                slots.setdefault(bid, {})[str(number)] = " ".join(dbreader._clean(value).split())
            for bid, s in slots.items():
                if bid in nets and s.get("4"):
                    found.setdefault(s["4"].upper(), []).append((db, *nets[bid], s.get("5", "")))
        _CONTACTS[key] = found
    return _CONTACTS[key]


def _letters(text: str) -> str:
    return re.sub(r"[^A-Z]", "", (text or "").upper())


def _wired_from(db: str, net: str, paths: dict) -> list:
    """[(db, sheet, net)] of the output another controller closes for a digital input:
    of the same name, on the controller the input says it comes from, for this one. By
    name, not by tag: the two sides' tags are one off for the fans (10CBF10EA011XB00 is
    FDF A STPD, 10CBF10EA011YB00 is FDF B STPD)."""
    _tag, name, origin = _plant_point(db, net)
    if not name or name.upper() in _NO_NAME or len(_letters(origin)) < 3:
        return []
    here = _letters(signal_graph._dbc(db).get("cpuname"))[:3]
    return [(path, sheet, out) for path, sheet, out, to in _contacts(paths).get(name.upper(), [])
            if path != db and here in _letters(to)
            and _letters(signal_graph._dbc(path).get("cpuname")).startswith(_letters(origin))
            and out in cond_tree._producers(path, sheet)]


def sheet_label(db: str, sheet, home: str = "") -> str:
    """The sheet as the drawings number it, "113-35"; with its controller when that
    is not the one the reader is in: "BMS_A 113-35"."""
    book = signal_graph._dbc(db)
    label = book["num"].get(sheet) or str(sheet)
    return label if db == home else f"{book.get('cpuname') or book.get('cpuno')} {label}"


def sheet_title(db: str, sheet) -> str:
    return " ".join((signal_graph._dbc(db)["sheetname"].get(sheet) or "").split())


# ── who makes a signal ───────────────────────────────────────────────────────

def _handed_on(db: str, sheet, net: str, timers: bool = True) -> str:
    """The net a chain of pass-through blocks starts from; "" when logic comes before
    that. A timer makes a signal of its own where `timers` is False."""
    producers, seen = cond_tree._producers(db, sheet), set()
    timed = () if timers else lq._code_sets()[0]
    while net in producers and producers[net]["code"] != DIGITAL_IN and net not in seen:
        seen.add(net)
        code = producers[net]["code"]
        sem = cond_tree._sem().get(code) or {}
        feeds = [n for n, _neg in producers[net]["ins"] if n]
        if (sem.get("op") != "PASS" and code not in POINTS) or not feeds or code in timed:
            return ""
        net = feeds[0]
    return net


def _received(db: str, sheet, net: str) -> bool:
    """Whether a net only hands on what a register brought from another controller."""
    return bool(_REGISTER.match(_handed_on(db, sheet, net)))


def _twin(db: str, net: str, paths: dict) -> tuple:
    """(db, sheet, net) of a net written with the code of a sheet only another controller
    has, "BNB700-03" of BMS_B read by BMS_A; () for any other. All but two of the 2,295
    such nets of Unit 1 lead to one sheet each."""
    if not _SHEET_NET.match(net):
        return ()
    for path in (db, *paths.values()):
        book = signal_graph._dbc(path)
        made_on, signal = dbreader._parse_tag(net, book["pacodes"], book["code2sheet"])
        if made_on is not None:
            return () if path == db else (path, made_on, signal)
    return ()


def _name(db: str, sheet, net: str, paths: dict) -> str:
    """The name of a signal, wherever the net that carries it is made."""
    said = _plant_point(db, net)[1] or signal_graph._name_of(db, sheet, net)
    twin = () if said else _twin(db, net, paths)
    return signal_graph._name_of(*twin) if twin else said


def hand_on(db: str, sheet, net: str) -> int:
    """How far a net is from being made on its sheet: 0 by logic there, 1 by a timer on a
    signal from elsewhere, 2 when the sheet only reads it -- a register, an input point or
    a net of another sheet. MFT stands on dozens of sheets and is made on two."""
    producer = cond_tree._producers(db, sheet).get(net)
    if not producer or producer["code"] in (DIGITAL_IN, ANALOG_IN):
        return 2
    first = _handed_on(db, sheet, net)
    if not any(kind.match(first) for kind in (_REGISTER, _POINT_NET, _SHEET_NET)):
        return 0
    return 2 if _handed_on(db, sheet, net, timers=False) else 1


def makers(db: str, sheet, net: str, paths: dict) -> list:
    """[(db, sheet, net)] of the logic that makes a net the sheet only reads. More
    than one when several controllers each make it: MFT comes from BPS_A and BPS_B."""
    if _POINT_NET.match(net):
        return _wired_from(db, net, paths)
    book = signal_graph._dbc(db)
    made_on, signal = dbreader._parse_tag(net, book["pacodes"], book["code2sheet"])
    if made_on is not None and signal in cond_tree._producers(db, made_on):
        return [(db, made_on, signal)]
    twin = _twin(db, net, paths)
    if twin:
        return [twin] if twin[2] in cond_tree._producers(*twin[:2]) else []
    name = (signal_graph._name_of(db, sheet, net) or "").upper()
    if name in _NO_NAME:
        return []
    for other, signal in book["name2"].get(name, []):
        if other != sheet and signal in cond_tree._producers(db, other):
            return [(db, other, signal)]
    found = []
    for path in paths.values():
        if path == db:
            continue
        for other, signal in signal_graph._dbc(path)["name2"].get(name, []):
            if signal in cond_tree._producers(path, other) and not _received(path, other, signal):
                found.append((path, other, signal))
                break
    return found


# ── the logic behind a signal ────────────────────────────────────────────────

def _named(node: dict) -> bool:
    return bool(node.get("label")) and node["label"] != node.get("net")


def _padded(node: dict) -> list:
    delays, count = list(node.get("_delays") or []), len(node.get("via") or [])
    return (delays + [""] * count)[:count]


def _splice(node: dict, sub: dict, name: str = "") -> dict:
    """`sub` in the place of the branch end `node`: behind the timers that stood
    between it and the gate it feeds, and inverted as it was."""
    sub = dict(sub)
    if node.get("via"):
        if sub.get("neg"):              # inverted before the timer is not inverted after it
            sub = {"type": "gate", "op": "NOT", "kind": "gate", "net": node.get("net"),
                   "label": node.get("net"), "db": sub.get("db"), "sheet": sub.get("sheet"),
                   "sheetlbl": sub.get("sheetlbl"), "cpu": sub.get("cpu"), "neg": False,
                   "via": [], "children": [dict(sub, neg=False)]}
        sub["_delays"] = _padded(node) + _padded(sub)
        sub["via"] = list(node["via"]) + list(sub.get("via") or [])
    sub["neg"] = bool(sub.get("neg")) != bool(node.get("neg"))
    if not _named(sub) and (name or _named(node)):
        sub["label"] = name or node["label"]
    return sub


def _built(db: str, sheet, net: str, paths: dict, depth: int, inside: tuple = ()) -> dict:
    """The logic of one net on its own sheet, with settings, names and the blocks
    cond_tree does not know."""
    tree = cond_tree.build(db, sheet, net, depth=depth, cpu_paths=paths)
    lq._annotate(tree, net)
    return _settle(tree, paths, depth, inside + ((db, sheet, net),))


def _settle(node: dict, paths: dict, depth: int, inside: tuple) -> dict:
    kind = node.get("type")
    if kind == "opaque" and not node.get("note"):
        node = _opened(node, paths, depth, inside)
    elif kind == "leaf" and node.get("kind") in ("cross", "source"):
        node = _named_leaf(node, paths)
    elif kind == "cmp":
        what = compared(node["db"], node["sheet"], node["net"], paths)
        if what and not _named(node):
            node["label"] = what
        elif what and " / " not in what and what.upper() not in node["label"].upper():
            node["label"] += f" ({what})"
    if kind == "gate":
        node["children"] = [_settle(c, paths, depth, inside) for c in node.get("children") or []]
    return node


def _point_leaf(node: dict, net: str, paths: dict) -> dict:
    """A branch that ends at an input of the controller: a point of the plant, or a
    contact another controller closes, which can be read on."""
    tag, name, origin = _plant_point(node["db"], net)
    if _wired_from(node["db"], net, paths):
        return dict(node, type="leaf", kind="cross", net=net, label=name)
    label = f"{tag} {name}".strip() or node.get("label") or net
    if len(_letters(origin)) >= 3 and _letters(origin) not in ("LOCAL", "FIELD"):
        label += f" (from {origin})"
    return dict(node, type="leaf", kind="source", net=net, label=label)


def _named_leaf(node: dict, paths: dict) -> dict:
    """What a branch end is: a point of the plant by its tag, a constant by its value,
    a net of another sheet as that and not as a plant input."""
    net = node.get("net") or ""
    always = _ALWAYS.match(node.get("label") or "")
    if always:
        return dict(node, type="const", kind="const", val=int(always.group(1)))
    if _POINT_NET.match(net):
        return _point_leaf(node, net, paths)
    if node.get("kind") == "source":
        book = signal_graph._dbc(node["db"])
        if dbreader._parse_tag(net, book["pacodes"], book["code2sheet"])[0] is not None:
            return dict(node, kind="cross")
        if _twin(node["db"], net, paths):
            return dict(node, kind="cross", label=node["label"] if _named(node)
                        else _name(node["db"], node["sheet"], net, paths) or net)
    return node


def _opened(node: dict, paths: dict, depth: int, inside: tuple) -> dict:
    """A branch that ends in a block cond_tree does not read, read as far as what the
    block does is known; any other block named by its tag."""
    db, sheet, net = node["db"], node["sheet"], node["net"]
    producer = cond_tree._producers(db, sheet).get(net)
    if not producer:
        return node
    code, bid, symbol = producer["code"], producer["bid"], producer["sym"]
    slots = lq._sheet_params(db, sheet).get(bid) or {}
    tag, name = _faceplate(slots)
    pin = _out_pin(db, sheet, bid, net)
    if code in (DIGITAL_IN, ANALOG_IN):
        return _point_leaf(node, net, paths)
    if code in TWO_OF_THREE:
        children = []
        for feed, inverted in producer["ins"]:
            child = _built(db, sheet, feed, paths, depth - 1, inside)
            children.append(dict(child, neg=bool(child.get("neg")) != bool(inverted)))
        return dict(node, type="gate", op="2OF3", kind="gate", children=children)
    if code in POINTS:
        pins = _blocks(db, sheet)[bid][2]
        value = next((p[0] for i, p in enumerate(pins) if _is_out(symbol, pins, i)), None)
        feed, inverted = producer["ins"][0] if producer["ins"] else ("", 0)
        if pin != value:
            return dict(node, type="leaf", kind="source", label=f"{tag} {name}: signal quality".strip())
        if feed and (db, sheet, feed) not in inside and depth > 1:
            sub = _built(db, sheet, feed, paths, depth - 1, inside)
            if inverted:
                sub["neg"] = not sub.get("neg")
            said = name if sub.get("type") == "gate" else f"{tag} {name}".strip()
            return _splice(node, sub, "" if _named(node) else said)
        return dict(node, type="leaf", kind="source", label=f"{tag} {name}".strip() or node["label"])
    button = _BUTTON_PIN.match(_pin_label(symbol, pin))
    if button and tag:
        side = slots.get(str(int(button.group(1)) + 2), "")
        if side in _NO_NAME or side.startswith("*"):        # "*1": no wording of its own
            side = f"button {button.group(1)}"
        return dict(node, type="leaf", kind="button", label=f"{tag} {name}".strip(),
                    _setpoint=side)
    if tag:
        out = _pin_label(symbol, pin)
        own = f"{tag} {name}" + (f": {out}" if out else "")
        return dict(node, label=f"{node['label']} ({own})" if _named(node) else own)
    return node


def compared(db: str, sheet, net: str, paths: dict) -> str:
    """What the comparator behind a net compares: the name of its first input, or of
    the nearest named signals the arithmetic before it is made of."""
    producer = cond_tree._producers(db, sheet).get(net)
    if not producer:
        return ""
    names: list = []
    queue, seen = deque((n, 0) for n, _neg in producer["ins"][:1] if n), set()
    while queue and len(names) < 3:
        at, far = queue.popleft()
        if at in seen:
            continue
        seen.add(at)
        name = _name(db, sheet, at, paths)
        if name:
            if name not in names:
                names.append(name)
            continue
        if far < 5:
            behind = cond_tree._producers(db, sheet).get(at)
            if behind and behind["code"] in POINTS | {ANALOG_IN}:
                tag, label = _faceplate(lq._sheet_params(db, sheet).get(behind["bid"]) or {})
                if label:
                    names.append(label)
                    continue
            queue.extend((n, far + 1) for n, _neg in (behind or {}).get("ins") or [] if n)
    return " / ".join(names)


def _points(slots: dict) -> str:
    """The points of a function generator, "250 -> 2, 251 -> 3", with its units."""
    count = int(slots.get("2") or 0) if (slots.get("2") or "").isdigit() else 0
    pairs, last = [], None
    for i in range(min(count, 15)):
        x, y = slots.get(str(6 + 2 * i), ""), slots.get(str(7 + 2 * i), "")
        try:
            if not y or last is not None and float(x) <= last:
                break                   # the points not used repeat the last one
            last = float(x)
        except ValueError:
            break
        pairs.append("%g -> %g" % (last, float(y)))
    units = " -> ".join(u for u in (slots.get("3", ""), slots.get("4", "")) if u)
    return ", ".join(pairs) + (f"  ({units})" if units and pairs else "")


def curves(tree: dict, paths: dict) -> list:
    """The function generators behind the comparators of a tree, and what switches each
    in: the setting a COMPARE prints is then only the last step of a threshold. The load
    at which the pulveriser executive stops a mill stands in no comparator; it is where
    two curves step, 465 MW with the load hold on and 537 MW with it off."""
    found, seen = [], set()

    def back(db, sheet, net, when: tuple, of: str, left: int) -> None:
        producer = cond_tree._producers(db, sheet).get(net)
        if not producer or not left:
            return
        code, feeds = producer["code"], [n for n, _neg in producer["ins"]]
        if code == CURVE and feeds:
            slots = lq._sheet_params(db, sheet).get(producer["bid"]) or {}
            points, key = _points(slots), (db, sheet, producer["bid"], when)
            if points and key not in seen:
                seen.add(key)
                found.append({"compare": of, "input": _name(db, sheet, feeds[0], paths) or feeds[0],
                              "curve": slots.get("1", ""), "points": points,
                              "sheet": sheet_label(db, sheet),
                              **({"when": " and ".join(when)} if when else {})})
        if code in TRANSFERS and len(feeds) == 3:
            switch = _name(db, sheet, feeds[0], paths) or feeds[0]
            for feed, side in ((feeds[1], 1), (feeds[2], 0)):
                if feed:
                    back(db, sheet, feed, when + (f"{switch} is {side}",), of, left - 1)
        elif code not in lq._code_sets()[1]:
            for feed in feeds:
                if feed:
                    back(db, sheet, feed, when, of, left - 1)

    def visit(node: dict) -> None:
        if node.get("type") == "cmp":
            for feed, _neg in (cond_tree._producers(node["db"], node["sheet"])
                               .get(node["net"]) or {"ins": []})["ins"]:
                if feed:
                    back(node["db"], node["sheet"], feed, (), node.get("label") or "", 9)
        for child in node.get("children") or []:
            visit(child)

    visit(tree)
    return found[:MAX_CURVES]


def _rows(node: dict) -> int:
    """How many inputs a tree is drawn with, constants aside."""
    if node.get("children"):
        return sum(_rows(c) for c in node["children"])
    return 0 if node.get("type") == "const" else 1


def read(db: str, sheet, net: str, paths: dict, depth: int = 40, rows: int = ROWS) -> dict:
    """The condition tree of a signal, read on across sheets until it holds `rows`
    inputs; `rows` 0 stays on the sheet that makes the signal.

    A node that is made on another sheet than its parent says where in `_at`, and an
    input left as it is in `_made` (label, db, sheet, net)."""
    if net not in cond_tree._producers(db, sheet):          # asked about where it is read
        made = makers(db, sheet, net, paths)
        if made:
            db, sheet, net = made[0]
    tree = _built(db, sheet, net, paths, depth)
    if not _named(tree):                    # a timer stands between the name and its gate
        tree["label"] = signal_graph._name_of(db, sheet, net) or tree.get("label")
    tree["_at"] = sheet_label(db, sheet)
    seen = {(db, sheet, net)}
    count = _rows(tree)
    queue: deque = deque()

    def ends(node: dict, inside: tuple) -> None:
        for i, child in enumerate(node.get("children") or []):
            if child.get("type") == "leaf" and child.get("kind") == "cross":
                queue.append((node, i, inside))
            else:
                ends(child, inside)

    holder = {"children": [tree]}
    ends(holder, ((db, sheet, net),))
    while queue:
        parent, i, inside = queue.popleft()
        leaf = parent["children"][i]
        made = makers(leaf["db"], leaf["sheet"], leaf["net"], paths)
        if not made:
            continue
        at = made[0]
        label = sheet_label(at[0], at[1], db)
        leaf["_made"] = (label, *at)
        if len(made) > 1:
            leaf["_also"] = [sheet_label(d, s, db) for d, s, _n in made[1:]]
        if at in inside:                    # two sheets that hand it to each other
            continue
        sub = _built(*at, paths, depth)
        grown = _rows(sub) - 1
        # One that is only handed on is followed whatever the room, so that a short tree
        # and a long one name the same sheet for it.
        if sub.get("kind") != "cross" and (not rows or grown > 0 and (
                count + grown > rows or at in seen)):           # opened once is enough
            continue
        seen.add(at)
        count += grown
        joined = _splice(leaf, sub)
        if joined.get("kind") != "cross":
            joined["_at"] = label
        if leaf.get("_also"):
            joined["_also"] = leaf["_also"]
        parent["children"][i] = joined
        if joined.get("kind") == "cross":
            queue.append((parent, i, inside + (at,)))
        else:
            ends(joined, inside + (at,))
    return holder["children"][0]


# ── what a signal does ───────────────────────────────────────────────────────

_READ_ON: dict = {}


def _read_on(db: str) -> dict:
    """{net: sheets it is read or made on} of a controller's nets that leave their
    sheet, which are written the same wherever they stand."""
    if db not in _READ_ON:
        found: dict = {}
        for sheet, net in dbreader.connect(db).execute(
                "SELECT DISTINCT b.ID, p.SIGNALID FROM CAD_BLOCK_PIN p JOIN CAD_BLOCK b "
                "ON b.BLOCK_ID = p.BLOCK_ID WHERE b.MACROCODE <> ? AND length(p.SIGNALID) > 4",
                (TERMINAL,)):
            found.setdefault(dbreader._clean(net), []).append(sheet)
        _READ_ON[db] = found
    return _READ_ON[db]


def readers(db: str, sheet, net: str, paths: dict) -> list:
    """[(db, sheet, the net as that sheet writes it)] wherever a signal is read, its
    own sheet first."""
    book = signal_graph._dbc(db)
    out = [(db, sheet, net)]

    def add(path, on, as_net):
        if (path, on, as_net) not in out and as_net not in cond_tree._producers(path, on):
            out.append((path, on, as_net))

    pano, number = book["meta"].get(sheet, ("", ""))
    full = f"{pano}{number}-{net}"
    for path in (db, *paths.values()):
        if path == db or _twin(path, full, paths):          # written the same in its twin
            for on in _read_on(path).get(full, []):
                add(path, on, full)
    name = (signal_graph._name_of(db, sheet, net) or "").upper()
    if name in _NO_NAME or _ALWAYS.match(name):
        return out
    for on, signal in book["name2"].get(name, []):
        if on != sheet:
            add(db, on, signal)
    for _cpu, path, address in signal_graph._gsig(paths).get(name, []):
        for on in _read_on(path).get(address, []):
            add(path, on, address)
    return out


def _value(db: str, sheet, net: str, held: dict, memo: dict, left: int = 60):
    """1, 0 or None (it depends) of a net while the signal is held: `held` is
    {(db, sheet, net): value}. Every other input is unknown."""
    key = (db, sheet, net)
    if key in held:
        return held[key]
    if key in memo:
        return memo[key]
    memo[key] = None                    # a latch that feeds itself is unknown
    if left <= 0 or not net:
        return None
    producer = cond_tree._producers(db, sheet).get(net)
    if not producer:
        always = _ALWAYS.match(signal_graph._name_of(db, sheet, net) or "")
        if always:
            memo[key] = int(always.group(1))
            return memo[key]
        book = signal_graph._dbc(db)
        made_on, signal = dbreader._parse_tag(net, book["pacodes"], book["code2sheet"])
        if made_on is not None and signal and not signal_graph._name_of(db, sheet, net) \
                and signal in cond_tree._producers(db, made_on):
            memo[key] = _value(db, made_on, signal, held, memo, left - 1)
        return memo[key]
    code = producer["code"]
    sem = cond_tree._sem().get(code) or {}
    op = "2OF3" if code in TWO_OF_THREE else "PASS" if code in POINTS else sem.get("op")
    if op == "CONST":
        slots = lq._sheet_params(db, sheet).get(producer["bid"]) or {}
        out = int(slots.get("2") == "1") if code == lq._SWITCH else int(sem.get("val", 0))
    elif op in ("PASS", "AND", "NAND", "OR", "NOR", "NOT", "XOR", "SR", "2OF3"):
        feeds = [(n, neg) for n, neg in producer["ins"] if n or op == "SR"]
        if op == "PASS":
            feeds = feeds[:1]
        seen = []
        for feed, inverted in feeds:
            v = _value(db, sheet, feed, held, memo, left - 1)
            seen.append(None if v is None else v ^ bool(inverted))
        out = _gate(op, seen, sem.get("priority", "reset"))
    else:
        out = None
    memo[key] = out
    return out


def _gate(op: str, values: list, priority: str):
    if not values:
        return None
    if op == "PASS":
        return values[0]
    if op == "NOT":
        return None if values[0] is None else 1 - values[0]
    if op in ("AND", "NAND", "OR", "NOR"):
        ends = 0 if op in ("AND", "NAND") else 1
        out = ends if ends in values else None if None in values else 1 - ends
        return out if out is None or op in ("AND", "OR") else 1 - out
    if op == "XOR":
        return None if None in values else sum(values) % 2
    if op == "2OF3":
        ones, zeros = values.count(1), values.count(0)
        return 1 if ones >= 2 else 0 if zeros >= 2 else None
    first, second = (values + [None, None])[:2]             # a latch: set, reset
    if priority == "set":
        return 1 if first == 1 else 0 if second == 1 and first == 0 else None
    return 0 if second == 1 else 1 if first == 1 and second == 0 else None


def _effect(at_1, at_0) -> str:
    """What holding the signal does to one it reaches, in words."""
    if at_1 is not None and at_1 == at_0:
        return ""                                           # switched off on the way
    if (at_1, at_0) == (1, 0):
        return "follows it"
    if (at_1, at_0) == (0, 1):
        return "is its opposite"
    if at_1 is not None:
        return f"at 1 it is forced to {at_1}"
    if at_0 is not None:
        return f"at 0 it is forced to {at_0}"
    return DEPENDS


DEPENDS = "depends on other conditions too"


def _reached(db: str, sheet, net: str, paths: dict) -> tuple:
    """(what a signal reaches first on every sheet that reads it, how the signal is
    written on each): named signals, and pins of control blocks."""
    own = (signal_graph._name_of(db, sheet, net) or "").upper()
    alias = readers(db, sheet, net, paths)
    queue = deque((at, ()) for at in alias)
    seen, hits = set(alias), []
    while queue:
        (path, on, at), through = queue.popleft()
        producers = cond_tree._producers(path, on)
        for bid, (code, symbol, pins) in _blocks(path, on).items():
            entered = [(p[0], p[2]) for i, p in enumerate(pins)
                       if p[1] == at and code != TERMINAL and not _is_out(symbol, pins, i)]
            if not entered:
                continue
            slots = lq._sheet_params(path, on).get(bid) or {}
            tag, name = _faceplate(slots)
            if tag and code not in POINTS:
                for number, inverted in entered:
                    pin = _pin_label(symbol, number)
                    if not _LAMP_PIN.search(pin):
                        hits.append({"kind": "block", "db": path, "sheet": on, "net": at,
                                     "inverted": inverted, "through": through,
                                     "name": f"{_title(symbol)} {tag} {name}: pin "
                                             f"{pin or number}"})
                continue
            if tag and code in ALARM_POINTS:
                hits.append({"kind": "alarm", "db": path, "sheet": on, "net": at,
                             "inverted": entered[0][1], "through": through,
                             "name": f"alarm {tag} {name}"})
            step = _step(path, on, bid, code, symbol, at, paths)
            for out, producer in producers.items():
                if producer["bid"] != bid or at not in [n for n, _neg in producer["ins"]]:
                    continue
                label = signal_graph._name_of(path, on, out)
                if label and label.upper() != own:
                    hits.append({"kind": "signal", "db": path, "sheet": on, "net": out,
                                 "inverted": False, "through": through + step, "name": label})
                    continue
                for next_at in ([(path, on, out)] if not label else
                                readers(path, on, out, paths)):
                    if next_at not in seen:
                        seen.add(next_at)
                        if label:                           # the same signal, handed on
                            alias.append(next_at)
                        queue.append((next_at, through + (step if not label else ())))
                if not label:                               # an unnamed net read elsewhere
                    for next_at in readers(path, on, out, paths)[1:]:
                        if next_at not in seen:
                            seen.add(next_at)
                            queue.append((next_at, through + step))
    return hits, alias


def _title(symbol: str) -> str:
    """"SWGR" of "SWGR - Switchgear"."""
    return (_spec(symbol).get("name") or symbol).split(" - ")[0].strip()


def _source_text(db: str, sheet, net: str, paths: dict) -> str:
    """What stands at an input of a transfer: "0 MW/min", or the signal it is made of."""
    producer = cond_tree._producers(db, sheet).get(net) or {}
    if producer.get("code") == CONSTANT:
        slots = lq._sheet_params(db, sheet).get(producer["bid"]) or {}
        return f"{slots.get('2', '?')} {slots.get('3', '')}".strip()
    name = _name(db, sheet, net, paths)
    if name:
        return name
    if producer.get("code") == CURVE and producer["ins"]:
        slots = lq._sheet_params(db, sheet).get(producer["bid"]) or {}
        feed = producer["ins"][0][0]
        return (f"{slots.get('1', 'a curve')} of {_name(db, sheet, feed, paths) or feed} "
                f"[{_points(slots)}]")
    made_of = compared(db, sheet, net, paths)
    return f"a value made of {made_of}" if made_of else "its other input"


def _step(db: str, sheet, bid, code: str, symbol: str, net: str, paths: dict) -> tuple:
    """What a signal passes on its way, where that is worth saying: a timer with its
    time, a latch, a block that computes. Gates are not named: `_effect` says what
    they come to. A transfer it switches is a tuple `_switched` puts in words."""
    pins = (_blocks(db, sheet).get(bid) or ("", "", []))[2]
    if code in TRANSFERS and len(pins) >= 3 and pins[0][1] == net:
        return (("switch", (db, sheet, net), pins[0][2],
                 _source_text(db, sheet, pins[1][1], paths),
                 _source_text(db, sheet, pins[2][1], paths)),)
    sem = cond_tree._sem().get(code) or {}
    slots = lq._sheet_params(db, sheet).get(bid) or {}
    unit = lq._code_sets()[0].get(code)
    if unit and slots.get("2"):
        return (f"{_title(symbol)} {slots['2']} {unit}",)
    if sem.get("op") == "SR":
        return ("latch",)
    if code in TWO_OF_THREE:
        return ("2 of 3",)
    title = _title(symbol)
    return () if sem or code in POINTS or title in _NO_NAME else (title,)


def _switched(through: tuple, held: tuple, memos: tuple, states: tuple) -> tuple:
    """(what the transfers on the way pass with the first signal at 1 and at 0, the
    rest of the way)."""
    said, rest = [], []
    for step in through:
        if isinstance(step, str):
            rest.append(step)
            continue
        _word, switch, inverted, on, off = step
        values = _under(switch, inverted, held, memos, states)
        parts = [f"at {signal} it passes {on if v else off}"
                 for signal, v in zip((1, 0), values) if v is not None]
        said.append(", ".join(parts) or f"it helps to choose between {on} and {off}")
    return "; ".join(dict.fromkeys(said)), tuple(dict.fromkeys(rest))


def _under(key: tuple, inverted: bool, held: tuple, memos: tuple, states: tuple) -> list:
    """What a net is with the first signal at 1 and at 0. `states` is what those make
    of the signal on the way that reaches it, and `held` that one at 1 and at 0."""
    out = []
    for state in states:
        value = None if state is None else _value(*key, held[1 - state], memos[1 - state])
        out.append(None if value is None else value ^ bool(inverted))
    return out


def uses(db: str, sheet, net: str, paths: dict, depth: int = 2, limit: int = MAX_USES) -> dict:
    """What a signal does, as an outline: the signals and control blocks it reaches
    first, under each what that one reaches, `depth` levels down. Every line says what
    the signal asked about makes of it, not what its parent does. Nothing is read on
    from one that other conditions decide."""
    if net not in cond_tree._producers(db, sheet):
        made = makers(db, sheet, net, paths)
        if made:
            db, sheet, net = made[0]
    lines: list = []
    tree: list = []
    shown, left_out, count = {(db, sheet, net)}, 0, 0
    level = [((db, sheet, net), tree, (1, 0))]
    for _depth in range(depth):
        following = []
        for (path, on, at), branch, states in level:
            hits, alias = _reached(path, on, at, paths)
            at_one = {a: 1 for a in alias} | {(path, on, at): 1}
            held, memos = (at_one, {a: 0 for a in at_one}), ({}, {})
            found = []
            for hit in hits:
                key = (hit["db"], hit["sheet"], hit["net"])
                values = _under(key, hit["inverted"], held, memos, states)
                said = _effect(*values)
                choice, way = _switched(hit["through"], held, memos, states)
                if choice and said == DEPENDS:
                    said = f"through a switch: {choice}"
                hit["through"] = way
                mark = key if hit["kind"] == "signal" else (hit["name"], hit["inverted"])
                if said and mark not in shown:
                    shown.add(mark)
                    found.append((hit["kind"] == "alarm", said == DEPENDS, hit, said, key, values))
            for _alarm, _weak, hit, said, key, values in sorted(found, key=lambda f: f[:2]):
                if count >= limit:
                    left_out += 1
                    continue
                count += 1
                entry = (hit, said, [])
                branch.append(entry)
                if hit["kind"] == "signal" and values != [None, None]:
                    following.append((key, entry[2], tuple(values)))
        level = following

    def write(branch: list, indent: int) -> None:
        for hit, said, below in branch:
            line = f"{'  ' * indent}{hit['name']}  @{sheet_label(hit['db'], hit['sheet'], db)}  -- {said}"
            if hit["through"]:
                line += "  (through %s)" % ", ".join(hit["through"])
            if hit["kind"] == "signal":
                line += f"  {lq._ref(hit['db'], hit['sheet'], hit['net'])}"
            lines.append(line)
            write(below, indent + 1)

    write(tree, 0)
    return {"db": db, "sheet": sheet, "net": net, "lines": lines, "left_out": left_out}
