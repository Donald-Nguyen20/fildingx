"""
core/tag_dcs.py — a tag in the DCS: its name, controller and logic sheet from
the IO and OPC lists, and, in the logic itself, what stops, inhibits or starts
a motor, opens or closes a valve, or what a measurement's alarms are set at.

DB Search shows this in the Properties panel. Qt-free; the library's database,
its PDFs and the DCS databases are only read.

- The lists: the Unit DCS IO list gives each signal of a tag its controller,
  logic sheet, P&ID and DCS description ("CEP A RUN"); the OPC item lists the
  same description and the item's own name ("CEP A"). The Unit DCS IO list is
  written for both units, in Unit 1's numbers: a Unit 2 tag with no row of its
  own takes the row of its Unit 1 twin, and says so.
- The logic: in the DCS databases a motor or a valve is one control block
  (SWGR, MOV, SOV) and a measurement one alarm block (ALM), and each of them
  carries the KKS tag as its first parameter and its DCS name as its second
  -- 1,125 blocks in Unit 1's 21 databases, all with a tag. So the tag finds
  its block, not a name. A control block's inputs are named by the vendor's
  macro catalogue: "F-SP" forced stop, "ST INH" start inhibit, "F-CL" forced
  close... The signal on each of those pins, and the logic behind it
  (followed to the sheet that makes it), is what the panel shows; a pin left
  open shows nothing. An alarm block with fixed alarms holds their settings:
  ALM2F 2H, 1H, 1L, 2L in parameters 3, 5, 7, 9 and the unit in 11 (ALM1F
  1H, 1L, unit in 3, 5, 7; ALM3F six levels from 3, unit in 15), and
  +-999999 marks a level not used. Read against the set point lists, 14 of
  14 tags with both gave the same figures. An alarm set by a wire (ALMnV)
  has nothing to read there.
- A tag of the other unit is not in the DCS folder's databases (one unit's,
  "VanPhong#1"), so it shows no logic: that unit's is a copy nobody has
  compared with it.
"""
import os
import re
import sqlite3
from typing import NamedTuple

from core import kks
from core.doc_category import title_of
from core.hit_preview import FITZ_LOCK

_IO_LIST = re.compile(r"\bI\s*/?\s*O\s+LIST", re.I)
_OPC = re.compile(r"OPC\s+ITEM", re.I)
_TWIN_LIST = "%Unit DCS IO list%"   # the one list written for both units
EXTRA_PAGES = 6                     # IO and OPC pages read beyond what the card read

_H_TAG = re.compile(r"TAG\s*N|^ITEM\s+ID$", re.I)
_H_CONTROLLER = re.compile(r"^(CONTROLLER|CATEGORY)$", re.I)
_H_SHEET = re.compile(r"LOGIC\s+SHEET", re.I)
_H_PID = re.compile(r"^P\s*&\s*ID$", re.I)
_H_DCS = re.compile(r"DCS\s+DESCRIPTION|DESCRIPTION\s+OF\s+DCS", re.I)
_H_ITEM = re.compile(r"DESCRIPTION\s+OF\s+ITEM", re.I)

# What a control block's input pins are called in the macro catalogue, and
# what the panel calls them. In the order they are shown.
PINS = {
    "motor": (("F-SP", "Forced stop"), ("ST INH", "Start inhibited"),
              ("Auto ST", "Auto start"), ("Auto SP", "Auto stop")),
    "valve": (("F-CL", "Forced close"), ("F-OP", "Forced open"),
              ("CL INH", "Close inhibited"), ("OP INH", "Open inhibited"),
              ("Auto CL", "Auto close"), ("Auto OP", "Auto open")),
}
_LEAVES_MAX = 6                     # signals named in one condition; the drawing has all


class Condition(NamedTuple):
    label: str          # "Forced stop", "DCS alarms"
    text: str           # the logic on one line, or the alarm settings
    ref: str            # "<db file>|<sheet>|<net>" for logic_query; "" for an alarm
    name: str           # the signal on the pin, or the alarm block's DCS name
    cpu: str
    sheet: str          # as the drawings number it: "155-19"


class Alarm(NamedTuple):
    tag: str            # the measurement's KKS tag
    name: str           # the block's DCS name: "CEP A BRG TEMP"
    levels: tuple       # (("HH", "95"), ("H", "85")), the levels it uses
    unit: str
    cpu: str
    sheet: str


# ── the lists ────────────────────────────────────────────────────────────────

def _cell(cells, rx) -> str:
    return next((v.strip() for h, v in cells if h and rx.search(h.strip()) and v.strip()), "")


def _own(cells, tag: str) -> bool:
    """Whether a row is of tag or one of its signals (10LCB10AP010XB01,
    =10QCD01AP001-XB01, 10LCB10AP010.sts)."""
    value = _cell(cells, _H_TAG)
    return kks.norm(value.lstrip("=").split(".")[0]).startswith(tag) if value else False


def io_rows(conn, base: str, tag: str, rows, latest: str, make_row) -> tuple:
    """(rows of the IO and OPC lists for tag, the tag they are of): those the
    card read, and up to EXTRA_PAGES more pages of those lists. A Unit 2 tag
    with none falls back on its Unit 1 twin in the list written for both."""
    import fitz
    from core import tag_data
    found = [r for r in rows if (_IO_LIST.search(title_of(r.doc) or r.doc)
                                 or _OPC.search(title_of(r.doc) or r.doc)) and _own(r.cells, tag)]
    read = {(r.path, r.page) for r in rows}

    def more(of: str, like: str):
        out = []
        pages = conn.execute(
            f"""SELECT DISTINCT f.name, f.path, k.page FROM kks_tags k JOIN files f ON f.id = k.file_id
                WHERE k.tag_norm GLOB ? AND k.page IS NOT NULL AND f.name LIKE ?
                  AND lower(f.path) LIKE '%.pdf' {latest} ORDER BY f.name, k.page""",
            (of + "*", like)).fetchall()
        pages = [p for p in pages if (_IO_LIST.search(title_of(p[0]) or p[0])
                                      or _OPC.search(title_of(p[0]) or p[0]))
                 and (p[1], p[2]) not in read][:EXTRA_PAGES]
        for name, path, page in pages:
            with FITZ_LOCK:
                try:
                    with fitz.open(os.path.join(base, path)) as doc:
                        got = tag_data.read_rows(doc[page - 1], of)
                except Exception:
                    continue
            out += [make_row(name, path, page, norm, cells) for norm, cells in got
                    if _own(cells, of)]
        return out

    found += more(tag, "%")
    if found or not tag.startswith("20"):
        return found, tag
    twin = "10" + tag[2:]
    return more(twin, _TWIN_LIST), twin


def _item_name(names) -> str:
    """What the names have in common, word by word: "CEP A" of "CEP A RUN"
    and "CEP A STPD"."""
    words = [n.split() for n in names]
    common = []
    for group in zip(*words):
        if len(set(group)) > 1:
            break
        common.append(group[0])
    return " ".join(common)


def keys(rows, tag: str, of: str) -> list:
    """[Key] of what the DCS calls tag and where its logic is, from its IO
    and OPC rows (io_rows), read as of tag `of` (its Unit 1 twin, or itself)."""
    from core import tag_data
    Key = tag_data.Key
    names, controllers, sheets, items = [], [], [], []
    for r in rows:
        name = _cell(r.cells, _H_DCS)
        if name and name not in names:
            names.append(name)
        for value, into in ((_cell(r.cells, _H_CONTROLLER), controllers),
                            (_cell(r.cells, _H_SHEET), sheets), (_cell(r.cells, _H_ITEM), items)):
            if value and value.upper() not in ("NA", "N/A", "-") and value not in into:
                into.append(value)
    if not names:
        return []
    controller = controllers[0].replace("_", " ") if controllers else ""
    item = items[0] if items else (_item_name(names) or names[0])
    note = [controller, ("logic sheet " if len(sheets) == 1 else "logic sheets ")
            + ", ".join(sheets[:3]) if sheets else ""]
    if of != tag:
        note.append(f"the row of {of}: the list serves both units")
    first = next((r for r in rows if _H_SHEET.search(" ".join(h for h, _v in r.cells))), rows[0])
    return [Key("DCS", item, " · ".join(n for n in note if n), first)]


def pid_number(rows) -> str:
    """The P&ID the IO list puts the tag on."""
    return next((v for v in (_cell(r.cells, _H_PID) for r in rows) if v), "")


# ── the logic ────────────────────────────────────────────────────────────────

def _plain(text: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", (text or "").upper())


# Fixed alarm blocks: the parameter of each level, and of the unit.
_ALARM_LEVELS = {
    "ALM1F_TG": ((("H", 3), ("L", 5)), 7),
    "ALM2F_TG": ((("HH", 3), ("H", 5), ("L", 7), ("LL", 9)), 11),
    "ALM3F_TG": ((("HHH", 3), ("HH", 5), ("H", 7), ("L", 9), ("LL", 11), ("LLL", 13)), 15),
}
_UNUSED = 99999                     # at or beyond it, a level the block does not use
_TAG_PARAM = re.compile(r"=?((?:00|10|20)[A-Z]{3}\d\d[A-Z]{2}\d{3})(.*)$")

_FOLDERS: dict = {}


def _folder(folder: str) -> dict:
    """What one DCS folder holds, read once: {"blocks": {tag: [(db, sheet,
    block id, symbol, {parameter: value}, what follows the tag)]}, "cpus":
    {db: cpu name}, "project": its name, "paths": logic_query's cpu paths}.
    0.3 s for Unit 1's 21 databases."""
    if folder not in _FOLDERS:
        import glob
        import logic_query
        from ui.dcs_logic import dbreader
        devices = _device_macros()
        blocks, cpus, project = {}, {}, ""
        for db in sorted(glob.glob(os.path.join(folder, "*.db"))):
            try:
                meta = dbreader.db_meta(db)
                cpus[db] = meta.get("cpuname") or ""
                project = project or meta.get("projname") or ""
                cur = dbreader.connect(db).cursor()
                params = {}
                for bid, sheet, symbol, no, value in cur.execute(
                        "SELECT b.BLOCK_ID, b.ID, b.SYMBOL, p.PARAMNO, p.PARAMVALUE FROM CAD_BLOCK b "
                        "JOIN CAD_BLOCK_PARAM p ON p.BLOCK_ID = b.BLOCK_ID "
                        "WHERE b.SYMBOL LIKE 'ALM%' OR b.SYMBOL IN ("
                        + ",".join("?" * len(devices)) + ")", tuple(devices)):
                    params.setdefault((bid, sheet, dbreader._clean(symbol)), {})[int(no)] = \
                        dbreader._clean(value)
            except Exception:
                continue
            for (bid, sheet, symbol), values in params.items():
                m = _TAG_PARAM.match(values.get(1, "").replace(" ", ""))
                if m:
                    blocks.setdefault(m.group(1), []).append(
                        (db, sheet, bid, symbol, values, m.group(2).strip("-_ ")))
        try:
            paths = logic_query._cpu_paths(sorted(cpus))
        except Exception:
            paths = {}
        _FOLDERS[folder] = {"blocks": blocks, "cpus": cpus, "project": project, "paths": paths}
    return _FOLDERS[folder]


_DEVICES = None


def _device_macros() -> dict:
    """{macro symbol: {pin number: pin name}} of the control blocks with a
    pin PINS names: switchgear, motor operated and solenoid valves."""
    global _DEVICES
    if _DEVICES is None:
        from ui.dcs_logic import sheet_render
        wanted = {pin for pins in PINS.values() for pin, _label in pins}
        _DEVICES = {}
        for symbol, spec in (sheet_render._macro_pins() or {}).items():
            if not isinstance(spec, dict) or str(spec.get("name", "")).startswith("SEQ"):
                continue                # a sequence master has a "ST INH" too
            pins = {str(no): p.get("name", "") for no, p in (spec.get("pins") or {}).items()
                    if p.get("side") == "in"}
            if wanted & set(pins.values()):
                _DEVICES[symbol] = pins
    return _DEVICES


def _pins(db: str, bid) -> dict:
    """{pin name: (net, negated)} of one control block's inputs."""
    from ui.dcs_logic import dbreader
    out = {}
    cur = dbreader.connect(db).cursor()
    names = None
    for symbol, pin, net, neg in cur.execute(
            "SELECT b.SYMBOL, p.PINNO, p.SIGNALID, p.NOT_SIGN FROM CAD_BLOCK b "
            "JOIN CAD_BLOCK_PIN p ON p.BLOCK_ID = b.BLOCK_ID WHERE b.BLOCK_ID = ?", (bid,)):
        names = names or _device_macros().get(dbreader._clean(symbol), {})
        name = names.get(str(pin))
        if name:
            out[name] = (dbreader._clean(net), dbreader._clean(neg) == "1")
    return out


def _named(node) -> str:
    """A node's signal name, or "" for a net the drawing leaves unnamed."""
    label = node.get("label") or ""
    return label if label and label != node.get("net") else ""


def _fold(node):
    """The tree with its constants worked out: an input left at 0 in an OR,
    or at 1 in an AND, drops out; an AND with a 0 is itself 0 (a branch the
    designer switched off); a NOT of one input turns into that input negated."""
    kind = node.get("type")
    if kind == "const":
        return dict(node, val=int(bool(node.get("val")) != bool(node.get("neg"))), neg=False)
    if kind != "gate":
        return node
    children = [_fold(c) for c in node.get("children") or []]
    if node.get("op") not in ("AND", "OR", "NOT"):
        return dict(node, children=children)
    if node.get("op") == "NOT":
        if len(children) != 1 or _named(node) or node.get("_delays"):
            return dict(node, children=children)
        child, flip = dict(children[0]), not node.get("neg")
        if child.get("type") == "const":
            return {"type": "const", "val": int(bool(child.get("val")) != flip), "neg": False}
        child["neg"] = bool(child.get("neg")) != flip
        return child
    absorbing = 1 if node["op"] == "OR" else 0
    if any(c.get("type") == "const" and c.get("val") == absorbing for c in children):
        return {"type": "const", "val": int(absorbing != bool(node.get("neg"))), "neg": False}
    kept = [c for c in children if c.get("type") != "const"]
    if not kept:
        return {"type": "const", "val": int((1 - absorbing) != bool(node.get("neg"))), "neg": False}
    if len(kept) == 1 and not _named(node) and not node.get("_delays"):
        child = dict(kept[0])
        child["neg"] = bool(child.get("neg")) != bool(node.get("neg"))
        return child
    return dict(node, children=kept)


def _block_title(node) -> str:
    """What an unnamed block does, as the macro catalogue calls it:
    "[Sequence Master (Step)]" for SEQS_TG."""
    from ui.dcs_logic import sheet_render
    block = node.get("block") or ""
    spec = (sheet_render._macro_pins() or {}).get(block) or {}
    name = str(spec.get("name") or "")
    return f"[{name.split(' - ', 1)[-1]}]" if name else block or "…"


def _timed(node) -> str:
    """What the timers folded away above a node do to it. A DI or a DIL waits
    before it lets the condition through, a DT keeps it after it has gone, a
    PO or a TDWO passes a pulse of it."""
    said = ""
    for name, time in zip(node.get("via") or [], node.get("_delays") or []):
        if time:
            said += (f" (kept {time} after)" if name.startswith("DT") else
                     f" ({time} pulse)" if name.startswith(("PO", "TDWO")) else
                     f" for {time}")
    return said


def _text(node, top=True, depth=4, leaves=None) -> str:
    """A condition tree on one line: OR(CEP A TEMP HI HI, CONDR HTWL LVL LO LO).
    Below the top, a named signal stands for the logic behind it; the
    drawing is a click away."""
    leaves = [0] if leaves is None else leaves
    neg = "NOT " if node.get("neg") else ""
    kind = node.get("type")
    name = _named(node)
    after = _timed(node)
    if kind == "const":
        return f"{neg}{node.get('val', 0)}"
    if kind == "cmp":
        setting = node.get("_setpoint")
        leaves[0] += 1
        if name:
            return f"{neg}{name}" + (f" [{setting}]" if setting else "") + after
        rel = {">=": "≥", "<=": "≤"}.get(node.get("rel", ""), node.get("rel", ""))
        what = node.get("_input") or "value"
        return f"{neg}{what} {rel} {setting or 'setting'}{after}"
    if kind != "gate" or (name and not top) or depth <= 0:
        leaves[0] += 1
        if name:
            return f"{neg}{name}{after}"
        return f"{neg}{'(…)' if kind == 'gate' else _block_title(node)}{after}"
    op = node.get("op")
    children = []
    for child in node.get("children") or []:
        # An unnamed gate of the same kind inside another is one list: OR(a, OR(b, c)).
        if (child.get("type") == "gate" and child.get("op") == op and op in ("AND", "OR")
                and not child.get("neg") and not _named(child) and not child.get("_delays")):
            children += child.get("children") or []
        else:
            children.append(child)
    parts = []
    for i, child in enumerate(children):
        if leaves[0] >= _LEAVES_MAX:
            parts.append(f"+{len(children) - i} more")
            break
        part = _text(child, False, depth - 1, leaves)
        if part not in parts:           # one signal wired twice
            parts.append(part)
    if op == "NOT" and len(parts) == 1:
        return f"{'' if neg else 'NOT '}{parts[0]}{after}"
    if len(parts) == 1:
        return f"{neg}{parts[0]}{after}"
    return f"{neg}{op}({', '.join(parts)}){after}"


def _tree(db: str, sheet: int, net: str, paths: dict):
    """The logic behind a net, followed to the sheet (or controller) that
    makes it when it only arrives on this one."""
    import logic_query
    from ui.dcs_logic import cond_tree
    from ui.dcs_logic import signal_graph
    tree = cond_tree.build(db, sheet, net, depth=8, cpu_paths=paths)
    if tree.get("kind") == "cross":
        try:
            made = cond_tree.expand(tree, paths, depth=8)
        except Exception:
            made = None
        if made is not None:
            tree = made
    logic_query._annotate(tree, tree.get("net"))

    def tidy(node, budget=[40]):
        """An unnamed alarm block on a digital input stands for that input;
        a comparator says what it compares."""
        for i, child in enumerate(node.get("children") or []):
            if (child.get("type") == "opaque" and not _named(child) and budget[0] > 0
                    and str(child.get("block", "")).startswith(("DALM", "ALM"))
                    and child.get("in_nets")):
                budget[0] -= 1
                try:
                    sub = cond_tree.build(child["db"], child["sheet"], child["in_nets"][0],
                                          depth=4, cpu_paths=paths)
                except Exception:
                    continue
                logic_query._annotate(sub, child["in_nets"][0])
                sub["neg"] = bool(sub.get("neg")) != bool(child.get("neg"))
                node["children"][i] = child = sub
            if child.get("type") == "cmp" and child.get("in_nets"):
                first = next((n for n in child["in_nets"] if n), "")
                child["_input"] = signal_graph._name_of(child["db"], child["sheet"], first) or ""
            tidy(child, budget)
    tidy(tree)
    return _fold(tree)


def outline(folder: str, signal: str) -> str:
    """The logic of one signal as `logic_query tree` prints it, with its constants
    worked out: what a drawing for people needs, not the designer's spare inputs."""
    import logic_query
    from ui.dcs_logic import cond_tree
    at = logic_query._resolve(folder, signal)
    tree = cond_tree.build(at["_db"], at["_sheet"], at["_net"], depth=6)
    logic_query._annotate(tree, at["_net"])
    folded, lines = _fold(tree), []
    logic_query._render(folded if folded.get("type") == "gate" else tree, lines)
    return "\n".join(lines)


def _ref(db: str, sheet, net: str) -> str:
    return f"{os.path.basename(db)}|{sheet}|{net}"


def _sheet_label(db: str, sheet) -> str:
    from ui.dcs_logic import signal_graph
    try:
        return signal_graph._dbc(db)["num"].get(sheet) or str(sheet)
    except Exception:
        return str(sheet)


def _number(value: str) -> str:
    try:
        number = float(value)
    except ValueError:
        return ""
    return "" if abs(number) >= _UNUSED else f"{number:g}"


def _alarm_levels(symbol: str, params: dict) -> tuple:
    """(((level, value), ...), unit) a fixed alarm block is set to."""
    levels, unit_no = _ALARM_LEVELS[symbol]
    found = ((level, _number(params.get(no, ""))) for level, no in levels)
    return tuple((level, value) for level, value in found if value), params.get(unit_no, "")


def alarms(folder: str, section: str, but: str = "") -> list:
    """[Alarm] of the fixed alarm blocks of the tags in a system section
    ("10LCB10"), but one: the measurements on a machine, and what the DCS
    alarms them at. Read from the folder's index, so it costs nothing."""
    info, out = _folder(folder), []
    for tag in sorted(t for t in info["blocks"] if t.startswith(section) and t != but):
        for db, sheet, _bid, symbol, params, _rest in info["blocks"][tag]:
            if symbol in _ALARM_LEVELS:
                levels, unit = _alarm_levels(symbol, params)
                if levels:
                    out.append(Alarm(tag, params.get(2, ""), levels, unit,
                                     info["cpus"].get(db, ""), _sheet_label(db, sheet)))
    return out


def logic(folder: str, tag: str) -> tuple:
    """([Condition], why there are none) for tag in the DCS logic of folder."""
    info = _folder(folder)
    blocks = info["blocks"].get(tag) or []
    if not blocks:
        unit = re.search(r"#\s*([12])\b", info["project"])
        if unit and tag[:2] in ("10", "20") and tag[:2] != unit.group(1) + "0":
            return [], f"the DCS databases set in Data Brain are Unit {unit.group(1)}'s " \
                       f"({info['project']})"
        return [], "no control or alarm block of it in the DCS logic: its signals are only " \
                   "read there, by a package's own controller or a monitor"
    devices = _device_macros()
    several = len({b[5] for b in blocks if b[3] in devices}) > 1
    out = []
    for db, sheet, bid, symbol, params, rest in blocks:
        cpu, label = info["cpus"].get(db, ""), _sheet_label(db, sheet)
        if symbol in devices:
            pins = _pins(db, bid)
            kind = "valve" if "F-CL" in pins else "motor"
            for pin, title in PINS[kind]:
                net, neg = pins.get(pin, ("", False))
                if not net:
                    continue
                tree = _tree(db, sheet, net, info["paths"])
                if neg:
                    tree = _fold(dict(tree, neg=not tree.get("neg")))
                if tree.get("type") == "const" and not tree.get("val") \
                        or tree.get("kind") == "const-empty":
                    continue            # tied off, or switched off: never acts
                where = (tree.get("db") or db, tree.get("sheet") or sheet, tree.get("net") or net)
                out.append(Condition(title + (f" ({rest})" if several and rest else ""),
                                     _text(tree), _ref(*where), _named(tree) or title,
                                     info["cpus"].get(where[0], cpu), _sheet_label(where[0], where[1])))
        elif symbol in _ALARM_LEVELS:
            levels, unit = _alarm_levels(symbol, params)
            set_ = [f"{level} {value}" for level, value in levels]
            if set_:
                out.append(Condition(f"DCS alarm{'s' if len(set_) > 1 else ''}"
                                     + (f" ({rest})" if rest else ""),
                                     " · ".join(set_) + (f" {unit}" if unit else ""), "",
                                     params.get(2, ""), cpu, label))
    why = "" if out else "its blocks in the DCS logic have none of these wired or set"
    return out, why
