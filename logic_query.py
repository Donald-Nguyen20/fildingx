"""logic_query.py — read-only lookup over the Toshiba DCS engineering databases.

Companion to db_query.py. That one answers "which document mentions this";
this one answers "what makes this signal go true" -- the control logic itself,
read from the CAD databases the logic was designed in (one SQLite file per
controller) rather than from the text layer of a logic-diagram PDF.

Usage:
    python logic_query.py cpus   <dcs_folder>
    python logic_query.py find   <dcs_folder> <words> [how many]
    python logic_query.py why    <dcs_folder> <signal|ref>
    python logic_query.py tree   <dcs_folder> <signal|ref> [depth] [inputs]
    python logic_query.py uses   <dcs_folder> <signal|ref> [depth]
    python logic_query.py trace  <dcs_folder> <signal|ref> [depth]
    python logic_query.py table   <dcs_folder>
    python logic_query.py about   <dcs_folder> "<device, tag or signal; another>" [rows]
    python logic_query.py whatif  <dcs_folder> "<NAME=1; NAME=430; DEVICE=stopped>" ["<so already>"] [rows]
    python logic_query.py compare <dcs_folder> "<device or signal>" "<another, or a proposal>"

`find` gives the signals whose names are nearest to the words, best first, whether they
are English, Vietnamese or the drawings' own abbreviations (core/signal_map.py).

`tree` reads what makes a signal, on across sheets and controllers until it holds
`inputs` inputs (24; 0 stays on the signal's own sheet). `uses` reads the other way:
what the signal does, and what holding it at 1 or at 0 does to each thing it reaches
(both in core/dcs_follow.py).

`table` works the whole logic out once, in one file of the app's own (core/logic_table.py,
a minute; the app does it by itself). From that file, with no drawing read, `about`
says what makes a signal and what it brings about, or what stops, blocks and starts a
device; `whatif` what follows from some things together, and what follows from that once the
devices have done as told; `compare` where two logics differ, or a logic and a proposal
(core/logic_ask.py).

A signal is addressed by name, or as what it tells a device ("CEP A: stops", the titles
`about` gives its lists) once `table` is there. When one name exists in several places the
answer carries a `ref` per location -- "<db file>|<sheet>|<net>" -- which any
command accepts in place of the name to pin the lookup to one of them. In a tree
each input's address ends its line, the file by the first word of its name:
"#01|1127|09" is "01 UCS.db|1127|09", and either is taken.

Every result is a JSON object on stdout, on one line: an agent pays for each space.
Failures are {"error": ...} with a non-zero exit, so a caller never has to parse prose
to find out it got nothing.
"""
from __future__ import annotations

import glob
import hashlib
import json
import os
import re
import sqlite3
import sys
import threading
from contextlib import closing

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from paths import CACHE_DIR                                  # noqa: E402
from ui.dcs_logic import cond_tree, dbreader                 # noqa: E402
from ui.dcs_logic import project_index, sheet_render         # noqa: E402
from ui.dcs_logic import signal_graph                        # noqa: E402

# The app asks from several threads: two at once would both build a missing index.
_BUILDING = threading.RLock()

MAX_DEPTH = 40
MAX_EDGES = 150
# A plant-wide signal such as MFT is read on thirty-odd sheets. Listing them all
# buries the answer, so the caller gets a handful and a count of the rest.
MAX_ALSO_AT = 8

# cond_tree renders its formulas for a Vietnamese UI. Translated here rather
# than in the module so ui/dcs_logic stays a verbatim copy of its upstream.
# Longest first: "KHÔNG-VÀ" must not be rewritten as "KHÔNG-" + "AND".
_FORMULA_WORDS = [
    ("KHÔNG-VÀ(", "NAND("), ("KHÔNG-HOẶC(", "NOR("),
    ("HOẶC(", "OR("), ("VÀ(", "AND("), ("đảo(", "NOT("),
    ("chốt: SET=", "LATCH: SET="), ("hằng số = ", "CONST = "),
    ("≥ ngưỡng", "≥ threshold"), ("≤ ngưỡng", "≤ threshold"),
    ("so sánh", "compare"), ("(đệm)", "(buffer)"), ("(trễ)", "(delay)"),
    ("qua ", "via "),
]
# formula() also returns the operator on its own, without the bracket that the
# substitutions above key on. Anything not listed is a block name; leave it be.
_OP_WORDS = {"VÀ": "AND", "HOẶC": "OR", "KHÔNG-VÀ": "NAND", "KHÔNG-HOẶC": "NOR",
             "đảo": "NOT", "chốt SR": "SR latch", "hằng số": "constant",
             "đệm": "buffer", "trễ": "delay", "so sánh": "compare"}
_NOTE_WORDS = {"gioi han do sau": "depth limit reached", "vong lap": "loop"}
# The address of a signal two controllers make, "3.293.01+4.293.01": the first of its makers,
# as (database, sheet, net) of logic_net._any.
_BY_BOTH = re.compile(r"(\d+)\.(\d+)\.([^+]+)\+\d+\.\d+\.")
_LEAF_KINDS = {
    "cross": "cross-reference", "source": "source", "opaque": "unresolved",
    "const-empty": "unconnected", "button": "operator button",
}


def _english(text: str) -> str:
    """Formula text as the rest of this program speaks it."""
    for vi, en in _FORMULA_WORDS:
        text = text.replace(vi, en)
    return text


# ── locating things ───────────────────────────────────────────────────────

def _dcs_dbs(folder: str) -> list[str]:
    if not os.path.isdir(folder):
        raise ValueError("Not a folder: %s" % folder)
    dbs = sorted(glob.glob(os.path.join(folder, "*.db")))
    if not dbs:
        raise ValueError("No .db file in %s" % folder)
    return dbs


def signal_map(folder: str) -> str:
    """The map of this folder's signal names (core/signal_map.py), made when there is none
    for the databases as they are now. That takes some seconds, the index as many again."""
    from core import signal_map as maps
    with _BUILDING:
        return maps.ensure(_index_for(_dcs_dbs(folder), folder))


def _index_for(dbs: list[str], folder: str) -> str:
    """Signal index for this folder, kept with what the app works out by itself.

    Named after a hash of the folder so a second unit's databases get their own
    index instead of evicting this one on every switch, and kept out of the DCS
    folder itself, which holds the design masters and is not ours to write to.
    """
    tag = hashlib.sha1(os.path.abspath(folder).lower().encode()).hexdigest()[:8]
    out = os.path.join(CACHE_DIR, "dcs_index_%s.db" % tag)
    with _BUILDING:
        return project_index.ensure(dbs, out_path=out)


def _ref(db: str, sheet, net: str) -> str:
    return "%s|%s|%s" % (os.path.basename(db), sheet, net)


def _short_files(dbs: list[str]) -> dict:
    """{file: the first word of its name, "01" for "01 UCS.db"}, the whole name where two
    files share that word."""
    names = {p: os.path.basename(p) for p in dbs}
    firsts = [n.split()[0].lower() for n in names.values()]
    return {p: n.split()[0] if firsts.count(n.split()[0].lower()) == 1 else n
            for p, n in names.items()}


def file_named(dbs: list[str], name: str) -> str | None:
    """The database an address names, by its file name or as _short_files writes it."""
    name = name.strip().lower()
    return (next((p for p in dbs if os.path.basename(p).lower() == name), None)
            or next((p for p, short in _short_files(dbs).items() if short.lower() == name), None))


def _cpu_paths(dbs: list[str]) -> dict:
    """{cpu number: file} -- what signal_graph needs to cross the C-NET."""
    out = {}
    for p in dbs:
        try:
            no = dbreader.db_meta(p).get("cpuno")
        except Exception:
            continue
        if no is not None:
            out[no] = p
    return out


def _hit(row: tuple) -> dict:
    """One row of project_index.find/locate_full as a location."""
    name, cpuname, cpuno, sheetlbl, db, sheet, net = row
    return {"name": name, "cpu": cpuname, "cpu_no": cpuno, "sheet": sheetlbl,
            "ref": _ref(db, sheet, net), "_db": db, "_sheet": sheet, "_net": net}


def _resolve(folder: str, target: str) -> dict:
    """A name, a ref or a device's command ("CEP A: stops") -> the one place to read. Raises
    with suggestions."""
    dbs = _dcs_dbs(folder)
    if "|" in target:
        fname, sheet, net = (target.strip().lstrip("#").split("|", 2) + [""])[:3]
        if not net or not sheet.isdigit():
            raise LookupError("%r is not an address: give all of it, <file>|<sheet>|<net>, "
                              "as it was printed." % target)
        db = file_named(dbs, fname)
        if db is None:
            raise LookupError("No such database in this folder: %s" % fname)
        both = _BY_BOTH.match(net)
        if both and int(both[1]) < len(dbs):
            from core import dcs_links
            db, sheet, net = dbs[int(both[1])], both[2], both[3]
            sheet = str(dcs_links.written(db).get(net, sheet)) if sheet == "0" else sheet
        return {"name": signal_graph._name_of(db, int(sheet), net) or net,
                "ref": _ref(db, sheet, net), "_db": db, "_sheet": int(sheet), "_net": net,
                "_dbs": dbs, "also_at": [], "also_at_omitted": 0}

    idx = _index_for(dbs, folder)
    rows = [(target, r[0], r[1], r[2], r[3], r[4], r[5])
            for r in project_index.locate_full(target, out_path=idx)]
    if not rows:
        told = [_resolve(folder, ref) for ref in _told(folder, target)]
        if told:
            return dict(told[0], also_at=[{"name": at["name"], "ref": at["ref"]} for at in told[1:]])
        raise LookupError(json.dumps(
            {"error": "No signal is named exactly %r." % target,
             "did_you_mean": _suggest(target, idx)}, ensure_ascii=False))
    # The places that make the signal before those that only read it: MFT is named on
    # thirty sheets of nine controllers, and the first of them held one input point.
    from core import dcs_follow
    hits = sorted((_hit(r) for r in rows),
                  key=lambda h: dcs_follow.hand_on(h["_db"], h["_sheet"], h["_net"]))
    first = dict(hits[0])
    first["_dbs"] = dbs
    rest = [_public(h) for h in hits[1:]]
    first["also_at"] = rest[:MAX_ALSO_AT]
    first["also_at_omitted"] = max(0, len(rest) - MAX_ALSO_AT)
    return first


def _told(folder: str, target: str) -> list:
    """The addresses of the signals behind a device's command, the pins `about` lists under
    one title; [] where the text names no device or the logic is not worked out yet."""
    try:
        ask = _ask(folder)
    except LookupError:
        return []
    return ask.told(target)


def _public(hit: dict) -> dict:
    return {k: v for k, v in hit.items() if not k.startswith("_")}


def _where(at: dict) -> dict:
    """The location fields every command repeats back to its caller, those that say
    something."""
    more = {k: at.get(k) for k in ("cpu", "sheet", "also_at", "also_at_omitted")}
    return {"signal": at["name"], "ref": at["ref"], **{k: v for k, v in more.items() if v}}


def _nearest(text: str, idx: str, limit: int) -> list:
    """The signals nearest to some words, one row a name: the place that makes it, and how
    many more there are."""
    from core import dcs_follow, signal_map as maps
    out = []
    with closing(maps.SignalMap(maps.ensure(idx))) as names:
        for name, _score in names.find(text, limit):
            hits = sorted(((dcs_follow.hand_on(db, sheet, net), cpu, label, db, sheet, net)
                           for cpu, label, db, sheet, net in names.places(name)), key=lambda h: h[0])
            _hand, cpu, label, db, sheet, net = hits[0]
            out.append({"name": name, "cpu": cpu, "sheet": label, "ref": _ref(db, sheet, net),
                        **({"also_on": len(hits) - 1} if len(hits) > 1 else {})})
    return out


def _suggest(target: str, idx: str) -> list:
    """Nearest names to one that missed: by the map, and where that cannot be had by a piece
    of the name -- the whole phrase, failing that its longest word."""
    try:
        return _nearest(target, idx, 10)
    except (OSError, sqlite3.Error):
        pass                                 # the old way below still answers
    for query in _search_terms(target):
        rows = project_index.find(query, limit=10, out_path=idx)
        if rows:
            return [_public(_hit(r)) for r in rows]
    return []


def _search_terms(target: str) -> list:
    words = sorted((w for w in target.split() if len(w) > 2), key=len, reverse=True)
    return [target] + words[:3]


# ── the numbers the drawing sets ──────────────────────────────────────────
#
# A tree that says "COMPARE >=" and "through a timer" is structurally right and
# operationally useless: the question behind it is always "at what value" and
# "after how long". Both are in the databases, as block parameters, and the
# vendor's macro manual (6F6S0280, Control Logic Programming Manual) states what
# each parameter slot holds:
#
#   DI - Delay Initiation (T:para / R:disp)   2 = delay time T1, in seconds
#   DIL - Delay Initiation (L) (...)          2 = the same, but in minutes
#   H/ - Signal Monitor (High) (S & R:para)   2 = set S1, 3 = reset R1, 4 = unit
#
# Every one of those blocks also exists in a "T:input" / "S & R:input" variant
# where the value arrives on a wire and the parameter slots hold nothing that
# means anything. Printing those would put a confident wrong figure on a plant
# document, so the two sets below are built by reading the ":para" marker out of
# the macro catalogue -- not by listing codes by hand, which would quietly rot
# the first time a block is added.

_PARAM_CACHE: dict = {}
_CODE_SETS = None


def _code_sets() -> tuple:
    """(timers, comparators, all pass-through blocks), by macro code.

    `timers` is {code: unit}: every timer counts in seconds but the long delay,
    DIL, whose setting is in minutes (manual p.34) -- read as seconds until
    2026-12-26, so a 30-minute hold of the unit load was reported as 30 s."""
    global _CODE_SETS
    if _CODE_SETS is None:
        timers, comparators = {}, set()
        try:
            catalogue = sheet_render._macro_pins()
        except Exception:
            catalogue = {}
        for spec in catalogue.values():
            if not isinstance(spec, dict):
                continue
            code = (spec.get("macrocode") or "").upper()
            name = spec.get("name") or ""
            if not code:
                continue
            if "T:para" in name:
                timers[code] = "min" if "Initiation (L)" in name else "s"
            if "S & R:para" in name:
                comparators.add(code)
        passes = {c.upper() for c, s in cond_tree._sem().items()
                  if isinstance(s, dict) and s.get("op") == "PASS"}
        _CODE_SETS = (timers, comparators, passes)
    return _CODE_SETS


def _sheet_params(db: str, sheet) -> dict:
    """{block: {parameter number: value}} for one sheet, read once."""
    key = (db, sheet)
    if key not in _PARAM_CACHE:
        found: dict = {}
        try:
            cur = dbreader.connect(db).cursor()
            for bid, pno, val in cur.execute(
                    "SELECT p.BLOCK_ID,p.PARAMNO,p.PARAMVALUE FROM CAD_BLOCK_PARAM p "
                    "JOIN CAD_BLOCK b ON b.BLOCK_ID=p.BLOCK_ID WHERE b.ID=?", (sheet,)):
                found.setdefault(bid, {})[str(pno)] = dbreader._clean(val)
        except Exception:
            found = {}
        _PARAM_CACHE[key] = found
    return _PARAM_CACHE[key]


def _threshold(producer: dict, params: dict) -> str:
    """A comparator's setting, worded as the drawing sets it."""
    _timers, comparators, _passes = _code_sets()
    if (producer.get("code") or "").upper() not in comparators:
        return ""
    slots = params.get(producer.get("bid")) or {}
    setting, reset, unit = slots.get("2", ""), slots.get("3", ""), slots.get("4", "")
    if not setting:
        return ""
    unit = "" if unit in ("", "-") else " " + unit
    # Set and reset differing is a deadband, not a typo: between the two the
    # output holds its last state. Quoting one figure would hide that.
    if reset and reset != setting:
        return "%s%s, reset %s" % (setting, unit, reset)
    return "%s%s" % (setting, unit)


def _delays(producers: dict, params: dict, net: str, count: int) -> list:
    """The setting of each timer folded away above a node ("30 min"), in `via` order.

    cond_tree walks straight through a pass-through block and keeps only its
    name, so the block -- and its setting -- is no longer on the node. It is
    still reachable: the pin the parent read is that block's output, so
    following producers back from there re-walks exactly what was folded.
    Blocks that carry no parameter time still take their slot, so that what
    comes back stays aligned with the names already in `via`.
    """
    timers, _comparators, passes = _code_sets()
    out: list = []
    seen: set = set()
    while net and net not in seen and len(out) < count:
        seen.add(net)
        producer = producers.get(net)
        code = ((producer or {}).get("code") or "").upper()
        if not producer or code not in passes:
            break
        slots = params.get(producer.get("bid")) or {}
        setting = slots.get("2", "") if code in timers else ""
        out.append(f"{setting} {timers[code]}" if setting else "")
        feeds = [n for (n, _neg) in producer.get("ins") or [] if n]
        if not feeds:
            break
        net = feeds[0]
    return out


# The digital switch, DSW: "the output is ON or OFF which is selected by parameter"
# (Toshiba 6F6S0280, 4018H). Parameter 1 is its number, 2 the side it is set to.
_SWITCH = "4018"


def _annotate(node: dict, pin_net=None) -> None:
    """Attach settings to a built tree, in place, before it is rendered.

    A digital switch gets its value here too. logic_sem.json has one value for
    every block of a code, 0 for this one, while 221 of Unit 1's 479 switches are
    set to 1: a trip in service, ANDed with its switch, read as switched off."""
    db, sheet = node.get("db"), node.get("sheet")
    if not db or sheet is None:
        return
    try:
        producers = cond_tree._producers(db, sheet)
        params = _sheet_params(db, sheet)
    except Exception:
        return
    if node.get("via") and pin_net:
        node["_delays"] = _delays(producers, params, pin_net, len(node["via"]))
    own = producers.get(node.get("net")) or {}
    if node.get("type") == "const" and (own.get("code") or "").upper() == _SWITCH:
        slots = params.get(own.get("bid")) or {}
        node["val"] = int(slots.get("2") == "1")
        node["label"] = "switch %s, set to %d" % (slots.get("1") or "DSW", node["val"])
    if node.get("type") == "cmp":
        setting = _threshold(own, params)
        if setting:
            node["_setpoint"] = setting
    feeds = own.get("ins") or []
    for i, child in enumerate(node.get("children") or []):
        _annotate(child, feeds[i][0] if i < len(feeds) else None)


# ── a signal straight out of a block ──────────────────────────────────────
#
# cond_tree walks through gates, latches, timers and comparators, and stops at
# any other block: a sequence step, an alarm, a selector. For a branch deep in
# a tree that is where the reading ends, but a signal such as the start command
# of a sequence IS the output of such a block, and its whole tree was the one
# line "via SEQ-S <signal>". What feeds the block is on the sheet and the
# vendor's catalogue names its pins ("Start", "ST INH", "Reset"), so the block
# at the top of a tree is opened one level. What it does with those inputs is
# inside it and stays unsaid.

def _pin_name(spec: dict, number) -> str:
    """What the macro catalogue calls a pin, or "pin 3" where it leaves it
    blank. Free of ": ", which ends the name in the outline."""
    name = ((spec.get("pins") or {}).get(str(number)) or {}).get("name") or ""
    return " ".join(name.replace(":", " ").replace("=", " ").split()) or "pin %s" % number


def _block_inputs(db: str, sheet, net: str) -> list:
    """[(pin name, net, inverted)] of the wired inputs behind a block's output.

    cond_tree._producers holds these inputs without their pin numbers, so the
    pins are read again here, and picked by the same two rules: the catalogue
    says which pins are outputs, and the dependency table, where it has the
    block, which inputs this output depends on.
    """
    producer = cond_tree._producers(db, sheet).get(net)
    if not producer:
        return []
    spec = (sheet_render._macro_pins() or {}).get(producer.get("sym")) or {}
    pins = dbreader.connect(db).cursor().execute(
        "SELECT PINNO,SIGNALID,NOT_SIGN FROM CAD_BLOCK_PIN WHERE BLOCK_ID=? "
        "ORDER BY PINNO", (producer["bid"],)).fetchall()
    ins, outs = [], []
    for i, (number, signal, sign) in enumerate(pins):
        signal = dbreader._clean(signal)
        if signal_graph._pin_out(spec, number, i, len(pins)):
            outs.append(signal)
        else:
            ins.append((_pin_name(spec, number), signal, dbreader._clean(sign) == "1"))
    table = signal_graph._iodep().get(producer.get("code")) or {}
    if (table.get("dep") and net in outs
            and (table.get("nin"), table.get("nout")) == (len(ins), len(outs))):
        ins = [ins[i] for i in table["dep"].get(str(outs.index(net)), [])
               if 0 <= i < len(ins)]
    return [pin for pin in ins if pin[1]]


def _open_block(tree: dict, depth: int) -> dict:
    """The tree of a signal that comes straight out of a block, with the logic
    behind each wired input under it; any other tree as it is."""
    if tree.get("type") != "opaque":
        return tree
    children = []
    for pin, net, inverted in _block_inputs(tree["db"], tree["sheet"], tree["net"]):
        child = cond_tree.build(tree["db"], tree["sheet"], net, depth=depth - 1)
        _annotate(child, net)
        children.append(dict(child, _pin=pin,
                             neg=bool(child.get("neg")) != inverted))
    return dict(tree, children=children) if children else tree


# ── rendering ─────────────────────────────────────────────────────────────

def _render(node: dict, out: list, depth: int = 0) -> None:
    # Data Brain reads this exact format back (ui/claude_assistant/logic_diagram.parse):
    # the chat to find the signal whose sheet it shows, a file to draw the tree. Change
    # one, change the other: a line the parser does not know leaves the outline as text.
    neg = "NOT " if node.get("neg") else ""
    kind = node["type"]
    if kind == "gate":
        head = neg + node["op"]
        if node["op"] == "SR":
            head += " (priority=%s)" % node.get("priority", "reset")
    elif kind == "const":
        head = "%sCONST=%d" % (neg, node.get("val", 0))
    elif kind == "cmp":
        head = "%sCOMPARE %s" % (neg, node.get("rel", ""))
    elif kind == "opaque":
        head = "%svia %s" % (neg, node.get("block", "?"))
    else:
        head = neg + _LEAF_KINDS.get(node.get("kind", ""), node.get("kind", "leaf"))
    if node.get("_pin"):                    # an input of an opened block
        head = "%s: %s" % (node["_pin"], head)
    line = "%s%s  %s" % ("  " * depth, head, node.get("label") or node.get("net") or "")
    if node.get("_at") or node.get("_made"):    # the sheet another sheet's signal is made on
        line += "  @%s" % (node.get("_at") or node["_made"][0])
    setting = node.get("_setpoint")
    if setting:
        line += "  [%s]" % setting
    note = _NOTE_WORDS.get(node.get("note", ""))
    if note:
        line += "  [%s]" % note
    via = node.get("via")
    if via:
        delays = node.get("_delays") or []
        line += "  (through %s)" % ", ".join(
            "%s %s" % (v, delays[i].replace(" ", "")) if i < len(delays) and delays[i] else str(v)
            for i, v in enumerate(via))
    if node.get("_address"):
        line += "  #%s" % node["_address"]
    out.append(line.rstrip())
    for child in node.get("children", []):
        _render(child, out, depth + 1)


def _leaves(tree: dict) -> list:
    """cond_tree.leaves, which counts an opened block as one leaf: the inputs
    under it are what is left to read, not the block."""
    if tree.get("type") == "opaque" and tree.get("children"):
        return [leaf for child in tree["children"] for leaf in cond_tree.leaves(child)]
    return cond_tree.leaves(tree)


def _address(tree: dict, short: dict) -> dict:
    """Put on each input the address to read on from, once where it stands several times:
    where the signal is made, else where it is read. Gives {signal: the other sheets that
    make it too}.

    Until 2026-12-28 the inputs were listed again under the tree, a row of seven fields
    each: about half of what the agent read of a sheet, and kept in its context."""
    seen, also = set(), {}
    for leaf in _leaves(tree):
        if not leaf.get("db"):
            continue
        _label, db, sheet, net = leaf.get("_made") or ("", leaf["db"], leaf["sheet"], leaf["net"])
        if leaf.get("_also"):
            also[leaf.get("label") or leaf.get("net")] = leaf["_also"]
        if (db, sheet, net) not in seen:
            seen.add((db, sheet, net))
            leaf["_address"] = "%s|%s|%s" % (short.get(db) or os.path.basename(db), sheet, net)
    return also


def _place(node: dict, home: str, db: str = None, sheet=None) -> None:
    """Name the sheet of an input that was followed to another one than its gate's, and
    ends there with nothing that makes it."""
    from core import dcs_follow
    here = (node.get("db") or db, node.get("sheet") if node.get("db") else sheet)
    if db and here != (db, sheet) and not node.get("_at") and not node.get("_made"):
        node["_at"] = dcs_follow.sheet_label(*here, home)
    for child in node.get("children") or []:
        _place(child, home, *here)


_TAG = re.compile(r"\d0[A-Z]{3}\d\d[A-Z]{2}\d{3}\S*")
_NO_NAME = re.compile(r"[a-z]{1,2}\d{1,4}|MODBUS ADDRESS|SPARE|NOT USED|")    # these say nothing


def name_inputs(tree: dict, folder: str) -> None:
    """Call each input of a tree what the logic table calls it, where its own sheet says less:
    "10LCB10ED025XB00 MODBUS ADDRESS" is "CEP A WDG TEMP U (D/E) HI HI", "VLV CLS" is
    "CEP A OTL VLV CLS". A drawing, `about` and the app's panels then use one name for a signal."""
    from core import logic_lookup, logic_table
    path = logic_table.ready(folder)
    if not path:
        return
    with closing(logic_lookup.Table(path)) as table:
        for leaf in _leaves(tree):
            if leaf.get("type") not in ("leaf", "opaque") or leaf.get("kind") == "button" or not leaf.get("db"):
                continue
            label = leaf.get("label") or ""
            tag = _TAG.match(label)
            tag, said = (tag.group(0), label[tag.end():].strip()) if tag else ("", label.strip())
            name = table.called(os.path.basename(leaf["db"]), leaf["sheet"], leaf["net"])
            if not _NO_NAME.fullmatch(name) and (said == leaf["net"] or _NO_NAME.fullmatch(said)
                                                 or set(said.split()) < set(name.split())):
                leaf["label"] = f"{tag} {name}".strip()


# ── commands ──────────────────────────────────────────────────────────────

def cmd_cpus(folder: str) -> dict:
    out = []
    for p in _dcs_dbs(folder):
        try:
            meta = dbreader.db_meta(p)
        except Exception as e:
            out.append({"file": os.path.basename(p), "error": str(e)})
            continue
        out.append({"file": os.path.basename(p), "cpu_no": meta.get("cpuno"),
                    "cpu": meta.get("cpuname"), "project": meta.get("projname")})
    return {"folder": folder, "controllers": out}


def cmd_find(folder: str, text: str, limit: int = 40) -> dict:
    dbs = _dcs_dbs(folder)
    idx = _index_for(dbs, folder)
    rows = project_index.find(text, limit=limit, out_path=idx)
    hits = [{k: v for k, v in _hit(r).items() if not k.startswith("_")} for r in rows]
    return {"query": text, "count": len(hits), "matches": hits}


def cmd_nearest(folder: str, text: str, limit: int = 20) -> dict:
    """`find` as the agent has it. cmd_find, a piece of the name as written, is what the
    app's own searches use."""
    limit = max(1, min(int(limit), 100))
    idx = _index_for(_dcs_dbs(folder), folder)
    try:
        rows = _nearest(text, idx, limit)
    except (OSError, sqlite3.Error) as e:
        return dict(cmd_find(folder, text, limit),
                    note="The map of signal names could not be made (%s): these names hold "
                         "the text exactly as written, so try the drawings' own wording." % e)
    return {"query": text, "count": len(rows), "matches": rows}


def cmd_why(folder: str, target: str) -> dict:
    at = _resolve(folder, target)
    text, op = cond_tree.formula(at["_db"], at["_sheet"], at["_net"])
    return dict(_where(at), cause=_english(text) or None,
                operator=_OP_WORDS.get(op, op),
                note=None if text else
                     "This net has no resolvable producer on its sheet -- it is an "
                     "input, a cross-reference, or a block whose semantics are unknown.")


def cmd_outline(folder: str, target: str, depth: int = 12, inputs: int = None) -> dict:
    """`tree` as the agent has it, each input with its address."""
    return cmd_tree(folder, target, depth, inputs, addressed=True)


def cmd_tree(folder: str, target: str, depth: int = 12, inputs: int = None,
             addressed: bool = False) -> dict:
    """What makes a signal. The app draws the tree as it stands here, with no addresses."""
    from core import dcs_follow
    at = _resolve(folder, target)
    depth = max(1, min(int(depth), MAX_DEPTH))
    rows = dcs_follow.ROWS if inputs is None else max(0, int(inputs))
    tree = dcs_follow.read(at["_db"], at["_sheet"], at["_net"], _cpu_paths(at["_dbs"]),
                           depth=depth, rows=rows)
    tree = _open_block(tree, depth)
    name_inputs(tree, folder)
    also = {}
    if addressed:
        _place(tree, tree.get("db"))
        also = _address(tree, _short_files(at["_dbs"]))
    lines: list = []
    _render(tree, lines)
    behind = dcs_follow.curves(tree, _cpu_paths(at["_dbs"]))
    return dict(_where(at), **_made_on(tree), tree="\n".join(lines),
                **({"also_made_on": also} if also else {}),
                **({"curves": behind} if behind else {}))


def _made_on(tree: dict) -> dict:
    """The sheet that makes the signal, which is the one its tree is read from."""
    from core import dcs_follow
    if not tree.get("db"):
        return {}
    return {"made_on": dcs_follow.sheet_label(tree["db"], tree["sheet"]),
            "sheet_title": dcs_follow.sheet_title(tree["db"], tree["sheet"])}


def cmd_uses(folder: str, target: str, depth: int = 2) -> dict:
    from core import dcs_follow
    at = _resolve(folder, target)
    depth = max(1, min(int(depth), 5))
    found = dcs_follow.uses(at["_db"], at["_sheet"], at["_net"], _cpu_paths(at["_dbs"]),
                            depth=depth)
    return dict(_where(at), depth=depth, **_made_on(found),
                uses="\n".join(found["lines"]), left_out=found["left_out"])


def cmd_trace(folder: str, target: str, depth: int = 3,
              direction: str = "both") -> dict:
    at = _resolve(folder, target)
    depth = max(1, min(int(depth), 8))
    nodes, edges, start = signal_graph.trace_project(
        at["_db"], at["_sheet"], at["_net"], direction=direction, depth=depth,
        cpu_paths=_cpu_paths(at["_dbs"]))
    by_id = {n["id"]: n for n in nodes}

    def name(nid):
        n = by_id.get(nid) or {}
        return "%s [%s/%s]" % (n.get("label", "?"), n.get("cpu", "?"),
                               n.get("sheetlbl", "?"))

    lines = ["%s  ->  %s   (%s%s)" % (
        name(e["src"]), name(e["dst"]), e["kind"],
        ", " + str(e["block"]) if e.get("block") else "")
        for e in edges[:MAX_EDGES]]
    return dict(_where(at), direction=direction, depth=depth, nodes=len(nodes),
                edges=len(edges), truncated=len(edges) > MAX_EDGES,
                flow="\n".join(lines))


def cmd_table(folder: str) -> dict:
    """The logic table of this folder, made now when there is none."""
    from core import logic_table
    path = logic_table.make(folder)
    return {"table": os.path.basename(path), "controllers": len(_dcs_dbs(folder))}


def _ask(folder: str):
    """What answers the three questions below, from the table; it is never made here, or a
    question would wait a minute for it."""
    from core import logic_ask, logic_lookup, logic_table
    path = logic_table.ready(folder)
    if not path:
        raise LookupError("The logic of this folder is not worked out yet (the app does it by itself, "
                          "`table` does it now). Until then `tree`, `uses` and `why` answer.")

    def nearest(text: str) -> list:
        return _suggest(text, _index_for(_dcs_dbs(folder), folder))
    return logic_ask.Ask(logic_lookup.Table(path), nearest)


def cmd_about(folder: str, what: str, rows: int = None) -> dict:
    ask = _ask(folder)
    return {"about": ask.about(what, *([int(rows)] if rows else []))}


def cmd_whatif(folder: str, facts: str, already: str = "", rows: int = None) -> dict:
    ask = _ask(folder)
    if already.isdigit():                    # no "so already", only how many rows
        already, rows = "", already
    return {"whatif": ask.what_if(facts, already, *([int(rows)] if rows else []))}


def cmd_compare(folder: str, one: str, two: str) -> dict:
    return {"compare": _ask(folder).compare(one, two)}


_COMMANDS = {"cpus": (1, cmd_cpus), "find": (2, cmd_nearest), "why": (2, cmd_why),
             "tree": (2, cmd_outline), "uses": (2, cmd_uses), "trace": (2, cmd_trace),
             "table": (1, cmd_table), "about": (2, cmd_about), "whatif": (2, cmd_whatif),
             "compare": (3, cmd_compare)}


def _folder_first(args: list) -> list:
    """The arguments with the DCS folder in front: `find "LD DMD HOLD" "<folder>"` is a slip
    that only cost the caller another turn."""
    if len(args) > 1 and not os.path.isdir(args[0]) and os.path.isdir(args[1]):
        return [args[1], args[0], *args[2:]]
    return args


def main() -> None:
    # Signal names come out of the plant's databases, not out of this program,
    # and json.dumps is called with ensure_ascii=False. Whatever encoding the
    # calling shell would have picked, one accented character in a drawing would
    # otherwise end the command with a traceback instead of an answer.
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    args = sys.argv[1:]
    if not args or args[0] not in _COMMANDS:
        _fail("Usage: logic_query.py <%s> <dcs_folder> [args]"
              % "|".join(_COMMANDS))
    cmd, rest = args[0], _folder_first(args[1:])
    need, fn = _COMMANDS[cmd]
    if len(rest) < need:
        _fail("%s needs %d argument(s), got %d" % (cmd, need, len(rest)))
    try:
        print(json.dumps(fn(*rest), ensure_ascii=False, separators=(",", ":")))
    except LookupError as e:
        # _resolve already formatted this one, suggestions and all.
        msg = str(e)
        print(msg if msg.startswith("{") else
              json.dumps({"error": msg}, ensure_ascii=False, indent=2))
        sys.exit(1)
    except Exception as e:
        _fail("%s: %s" % (type(e).__name__, e))


def _fail(msg: str) -> None:
    print(json.dumps({"error": msg}, ensure_ascii=False, indent=2))
    sys.exit(1)


if __name__ == "__main__":
    main()
