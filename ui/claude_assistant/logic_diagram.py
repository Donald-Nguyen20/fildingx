"""ui/claude_assistant/logic_diagram.py — a condition tree, drawn as a circuit.

`logic_query.py tree` prints the logic behind a signal as an indented outline,
and an answer holds that outline inside a ``` fence, where logic_fence.py put it
or the agent pasted it. As text it is a nest of AND / OR / NOT lines up to a
dozen levels deep, and the reader has to count indentation to see which input
feeds which gate. This module reads the outline back and draws it the way the
plant's own logic sheets are drawn: inputs down the left, gates in columns, the
signal on the right.

The outline is the only input: an answer, its history and its exports keep the
text `logic_query._render` printed, so that text is the contract. Anything
that does not parse line for line -- an outline the agent tidied, a fence that
holds SQL -- returns None, and chat_render draws the plain code block it always
drew.

The drawing shows everything the outline says, with three liberties, all
lossless:
- an anonymous NOT gate (a net name like ``a7``) with no timer on it becomes an
  inversion bubble on the pin it feeds, which is how a drawing shows it. A NOT
  with a timer stays a gate: inverting before or after a delay is not the same;
- a gate subtree printed a second time is drawn once; later copies are a
  numbered reference to the first;
- auto-generated net names are not printed on gates -- they name a wire, not a
  signal anyone on the plant would recognise.

A signal that comes straight out of a DCS block (a sequence step, an alarm) is
drawn as that block: a box with its name, and the pin each input goes to. The
outline does not say what the block does with them, and the drawing's legend
says so.

The same drawing goes into the files Data Brain makes (logic_image.py), laid out for a
page instead of a window (`Page`): captions wrap, a pass-through block that does nothing
is left out, there is no legend -- the file says it in its own language -- and a tree too
big for the page is cut at a named gate and drawn in parts (`for_page`). Until 2026-12-26
a report held the outline itself, in a grey box nobody could read.

Parsing is Qt-free. Layout and painting need a QGuiApplication for the fonts.
"""
from __future__ import annotations

import base64
import re
from collections import OrderedDict
from dataclasses import dataclass, field

LINK_SCHEME = "logic:"

# ── reading the outline ─────────────────────────────────────────────────────
#
# One line per node, two spaces of indent per level, as logic_query._render
# writes it:   [NOT ]HEAD  label[  @sheet][  [setting]][  [note]][  (through a, b 3s)]
# and, in what the agent is given, the input's address after that ("  #01|1127|09"),
# which is for its next command and is taken off before the lines are read (`plain`).
# HEAD never contains two spaces in a row; a label may ("C-NET       FAILURE"),
# so the head is split off at the first double space and the annotations are
# taken off the end. A line right under a "via BLOCK" line is one of that
# block's inputs and starts with its pin: "Start: cross-reference  SEQ STRT".

_GATE_HEADS = {"AND", "OR", "XOR", "NOT", "2OF3"}
_LEAF_HEADS = {"cross-reference": "cross", "source": "source", "operator button": "button",
               "unresolved": "unresolved", "unconnected": "unconnected"}
_NOTES = {"depth limit reached": "depth limit", "loop": "loop"}
_VIA_RE = re.compile(r"  \(through (.+)\)$")
_BRACKET_RE = re.compile(r"  \[([^\[\]]*)\]$")
_SHEET_RE = re.compile(r"  @(\S.*)$")
_ADDRESS_RE = re.compile(r"  #[^|#\n]+\|\d+\|\S+[ \t]*$", re.M)
_SR_RE = re.compile(r"^SR \(priority=(\w+)\)$")
_CONST_RE = re.compile(r"^CONST=(-?\d+)$")
_COMPARE_RE = re.compile(r"^COMPARE (\S+)$")
_BLOCK_RE = re.compile(r"^via (.+)$")
_PIN_RE = re.compile(r"^([^:]+): (\S.*)$")
# A net the CAD named by itself: a8, b0, d3. Such a name identifies a wire on
# one sheet and nothing else.
_AUTO_NET_RE = re.compile(r"^[a-z]{1,2}\d{1,4}$")
# One entry of "(through DI_I (timer/pulse) 60s, DIL_I (timer/pulse) 30min, BUF (buffer))".
_VIA_ITEM_RE = re.compile(
    r"^(?P<name>.+?)(?: \((?P<note>[^()]*)\))?(?: (?P<time>[^\s()]+(?:s|min)))?$")


@dataclass(eq=False)
class Node:
    kind: str                       # "gate" | "input"
    op: str                         # gate: AND OR XOR NOT 2OF3 SR BLOCK
                                    # input: cross source button unresolved unconnected
                                    #        const compare block repeat part
    label: str = ""
    neg: bool = False               # inverted on the way to its parent
    detail: str = ""                # SR priority, COMPARE relation, CONST value,
                                    # the block name of a `via` line
    pin: str = ""                   # the pin of a BLOCK it goes to
    sheet: str = ""                 # the sheet that makes it, where that is another one
    setting: str = ""
    note: str = ""
    hot: bool = False               # drawn in red: what a request touches
    via: list = field(default_factory=list)
    children: list = field(default_factory=list)
    ref: "Node | None" = None       # a repeat: the first copy it stands for
    repeated: bool = False          # a first copy that is referenced later
    marker: "int | str" = 0
    sig: tuple = ()
    # filled in by the layout
    y: float = 0.0
    depth: int = 0
    pins: list = field(default_factory=list)


@dataclass(eq=False)
class Diagram:
    root: Node
    title: str                      # the signal the tree explains
    letter: str = ""                # a part of a drawing cut to fit a page

    def caption(self) -> str:
        """What the output flag says."""
        return "  ".join(t for t in (self.letter, self.title) if t) or "output"


def named(label: str) -> bool:
    """True for a signal name, False for a CAD wire id or nothing."""
    return bool(label) and not _AUTO_NET_RE.match(label)


def _parse_line(rest: str) -> Node | None:
    via: list = []
    m = _VIA_RE.search(rest)
    if m:
        via = [v.strip() for v in m.group(1).split(", ") if v.strip()]
        rest = rest[:m.start()]
    note = setting = ""
    for _ in range(2):
        m = _BRACKET_RE.search(rest)
        if not m:
            break
        text = m.group(1)
        if text in _NOTES and not note:
            note = _NOTES[text]
        elif not setting:
            setting = text
        else:
            return None
        rest = rest[:m.start()]
    sheet = ""
    m = _SHEET_RE.search(rest)
    if m:
        sheet, rest = m.group(1).strip(), rest[:m.start()]
    node = _parse_head(rest, setting, note, via)
    if node is not None:
        node.sheet = sheet
    return node


def _parse_head(rest: str, setting: str, note: str, via: list) -> Node | None:
    head, _, label = rest.partition("  ")
    label = label.strip()
    neg = False
    if head.startswith("NOT ") and head != "NOT":
        neg, head = True, head[4:]

    if head in _GATE_HEADS:
        return Node("gate", head, label, neg, setting=setting, note=note, via=via)
    m = _SR_RE.match(head)
    if m:
        return Node("gate", "SR", label, neg, detail=m.group(1),
                    setting=setting, note=note, via=via)
    m = _CONST_RE.match(head)
    if m:
        return Node("input", "const", label, neg, detail=m.group(1), note=note, via=via)
    m = _COMPARE_RE.match(head)
    if m:
        return Node("input", "compare", label, neg, detail=m.group(1),
                    setting=setting, note=note, via=via)
    m = _BLOCK_RE.match(head)
    if m:
        return Node("input", "block", label, neg, detail=m.group(1),
                    setting=setting, note=note, via=via)
    if head in _LEAF_HEADS:
        return Node("input", _LEAF_HEADS[head], label, neg,
                    setting=setting, note=note, via=via)
    return None


def _parse_group(lines: list[str]) -> Node | None:
    if any("\t" in ln for ln in lines):
        return None
    indents = [len(ln) - len(ln.lstrip(" ")) for ln in lines]
    base = min(indents)
    stack: list[Node] = []
    root = None
    for ln, ind in zip(lines, indents):
        rel = ind - base
        if rel % 2:
            return None
        level = rel // 2
        line, pin = ln.strip(), ""
        if 0 < level <= len(stack) and stack[level - 1].op in ("block", "BLOCK"):
            m = _PIN_RE.match(line)
            if not m:
                return None
            pin, line = m.groups()
        node = _parse_line(line)
        if node is None:
            return None
        node.pin = pin
        if level == 0:
            if root is not None:
                return None             # two roots without a blank line between
            root = node
        else:
            if level > len(stack):
                return None             # skipped a level
            parent = stack[level - 1]
            if parent.op == "block":    # its inputs follow: a box, not a leaf
                parent.kind, parent.op = "gate", "BLOCK"
            if parent.kind != "gate":
                return None
            parent.children.append(node)
        del stack[level:]
        stack.append(node)
    if root is None or root.kind != "gate" or not root.children:
        return None
    return root


def plain(text: str) -> str:
    """An outline without the addresses that end its inputs' lines."""
    return _ADDRESS_RE.sub("", (text or "").replace("\r", ""))


def parse(text: str) -> list[Diagram] | None:
    """The diagrams in one fenced block, or None if it is not a logic tree.

    Several trees may share a fence when separated by a blank line. One line
    that does not read as a tree node rejects the whole block: half a diagram
    beside the text it replaced would show less than the text did.
    """
    groups: list[list[str]] = [[]]
    for ln in plain(text).split("\n"):
        if ln.strip():
            groups[-1].append(ln.rstrip())
        elif groups[-1]:
            groups.append([])
    groups = [g for g in groups if g]
    if not groups:
        return None
    out = []
    for g in groups:
        root = _parse_group(g)
        if root is None:
            return None
        out.append(_prepare(root))
    return out


def _prepare(root: Node) -> Diagram:
    title = root.label
    root.children = [_fold(c) for c in root.children]
    _sign(root)
    _collapse(root)
    number = 0
    for n in _walk(root):
        if n.repeated:
            number += 1
            n.marker = number
    return Diagram(root, title)


def _fold(n: Node) -> Node:
    """An anonymous, untimed NOT gate becomes a bubble on the pin it feeds.

    The root is never folded: it carries the name of the signal asked about.
    """
    n.children = [_fold(c) for c in n.children]
    if (n.kind == "gate" and n.op == "NOT" and len(n.children) == 1
            and not n.via and not named(n.label)):
        child = n.children[0]
        # The NOT inverts; a NOT that is itself printed negated cancels it.
        if not n.neg:
            child.neg = not child.neg
        child.pin = n.pin
        return child
    return n


def _sign(n: Node) -> tuple:
    """What a subtree computes, without the connection to its parent."""
    n.sig = (n.kind, n.op, n.label, n.sheet, n.detail, n.setting, n.note,
             tuple((c.neg, c.pin, tuple(c.via), _sign(c)) for c in n.children))
    return n.sig


def _size(n: Node) -> int:
    return 1 + sum(_size(c) for c in n.children)


def _collapse(root: Node) -> None:
    """Draw a repeated gate subtree once; later copies point back to it.

    Only subtrees of three nodes or more: a reference to a NOT-of-one-input
    costs as much space as the copy it replaces, and reads worse.
    """
    seen: dict = {}

    def visit(n: Node) -> None:
        for i, c in enumerate(n.children):
            if c.kind == "gate" and _size(c) >= 3:
                first = seen.get(c.sig)
                if first is not None:
                    first.repeated = True
                    n.children[i] = Node("input", "repeat", c.label, c.neg, sheet=c.sheet,
                                         pin=c.pin, via=c.via, ref=first)
                    continue
                seen[c.sig] = c
            visit(c)

    visit(root)


def _walk(n: Node):
    yield n
    for c in n.children:
        yield from _walk(c)


def _via_parts(item: str) -> tuple[str, bool]:
    """('DI 60 s', True) for 'DI_I (timer/pulse) 60s'."""
    m = _VIA_ITEM_RE.match(item)
    if not m:
        return item, False
    name, note, time = m.group("name"), m.group("note") or "", m.group("time") or ""
    name = re.sub(r"_I$", "", name)
    timer = bool(time) or "timer" in note or "delay" in note or "pulse" in note
    if time:
        return "%s %s" % (name, re.sub(r"(s|min)$", r" \1", time)), timer
    return (name if timer or not note else "%s (%s)" % (name, note)), timer


# ── geometry ────────────────────────────────────────────────────────────────

PITCH = 26          # one input per row
GATE_W = 44
IN_H = 20
MARGIN = 14
MIN_GAP = 12
JOG_STEP = 6
BUB_R = 3.5
BACK = 7            # depth of an OR gate's concave back

_C = {
    "card": "#ffffff", "card_border": "#e2e8f0",
    "wire": "#475569",
    "AND": ("#dbeafe", "#1d4ed8", "#1e3a8a"),
    "OR": ("#dcfce7", "#15803d", "#14532d"),
    "XOR": ("#fef9c3", "#a16207", "#713f12"),
    "SR": ("#ede9fe", "#6d28d9", "#4c1d95"),
    "NOT": ("#f1f5f9", "#334155", "#1e293b"),
    "2OF3": ("#e0f2fe", "#0369a1", "#0c4a6e"),
    "BLOCK": ("#f0f9ff", "#0369a1", "#0c4a6e"),
    # input kind -> fill, border, text, dashed
    "cross": ("#ffffff", "#94a3b8", "#1e293b", False),
    "source": ("#ecfdf5", "#059669", "#065f46", False),
    "button": ("#fef9c3", "#ca8a04", "#713f12", False),
    "unresolved": ("#f8fafc", "#94a3b8", "#64748b", True),
    "unconnected": ("#f8fafc", "#cbd5e1", "#94a3b8", True),
    "compare": ("#fff7ed", "#ea580c", "#9a3412", False),
    "const": ("#f1f5f9", "#64748b", "#334155", False),
    "block": ("#f1f5f9", "#64748b", "#334155", True),
    "repeat": ("#eef2ff", "#6366f1", "#4338ca", True),
    "part": ("#eef2ff", "#6366f1", "#4338ca", True),
    "hot": "#dc2626",
    "sheet": "#64748b",
    "note": "#b45309",
    "timer": ("#fef3c7", "#d97706", "#92400e"),
    "pass": ("#f1f5f9", "#94a3b8", "#475569"),
    "label": "#0f4c81",
    "marker": ("#ffffff", "#6366f1", "#4338ca"),
    "out": ("#1e3a8a", "#1e3a8a", "#ffffff"),
    "legend": "#64748b",
}

_REL = {">=": "≥", "<=": "≤", ">": ">", "<": "<"}


@dataclass(frozen=True)
class Page:
    """The room a drawing has in a file, in logical pixels. 720 across 17 cm of A4
    prints an input's caption at 8 pt."""
    width: float = 720
    height: float = 930
    cm: float = 17.0

    @classmethod
    def landscape(cls) -> "Page":
        return cls(1050, 620, 24.7)


CAPTION_WIDTHS = (320, 280, 245, 215, 190, 165)     # tried in turn, on a page
GATE_LABEL_W = 96                                   # a gate's name, wrapped, on a page
OUT_LABEL_W = 122
LINE_H = 13


class _Fonts:
    def __init__(self):
        from PySide6.QtGui import QFont, QFontMetricsF

        def font(px, bold=False, italic=False):
            f = QFont("Segoe UI")
            f.setPixelSize(px)
            if bold:
                f.setWeight(QFont.Weight.DemiBold)
            f.setItalic(italic)
            return f

        self.inp = font(12)
        self.inp_i = font(12, italic=True)
        self.bold = font(12, bold=True)
        self.gate = font(10, bold=True)
        self.small = font(9)
        self.via = font(10)
        self.label = font(10, bold=True)
        self.marker = font(9, bold=True)
        self.out = font(12, bold=True)
        self.legend = font(10)
        self._fm = {}
        self._metrics = QFontMetricsF

    def w(self, font, text: str) -> float:
        key = id(font)
        if key not in self._fm:
            self._fm[key] = self._metrics(font)
        return self._fm[key].horizontalAdvance(text)


def _input_parts(n: Node, F: _Fonts) -> list:
    """(text, font, colour) runs that make up an input's caption."""
    text_col = _C[n.op][2]
    runs = _caption(n, F, text_col)
    if n.sheet:
        runs.append(("  " + n.sheet, F.small, _C["sheet"]))
    return runs


def _caption(n: Node, F: _Fonts, text_col: str) -> list:
    if n.op in ("cross", "source"):
        return [(n.label or "(unnamed)", F.inp, text_col)]
    if n.op == "button":
        runs = [(n.label, F.inp, text_col)]
        if n.setting:
            runs.append(("  " + n.setting, F.bold, text_col))
        return runs
    if n.op == "part":                  # its letter says the rest, in any language
        return [(n.label if named(n.label) else "…", F.inp, text_col)]
    if n.op == "unresolved":
        runs = [(n.label or "?", F.inp_i, text_col)]
        if n.note:
            runs.append(("  · " + n.note, F.inp, _C["note"]))
        return runs
    if n.op == "unconnected":
        return [("unconnected", F.inp_i, text_col)]
    if n.op == "const":
        name = re.sub(r"\s*\(=-?\d+\)$", "", n.label)
        runs = [("CONST %s" % n.detail, F.inp, text_col)]
        if name:
            runs.append(("  " + name, F.inp_i, _C["legend"]))
        return runs
    if n.op == "compare":
        rel = _REL.get(n.detail, n.detail)
        head = n.label if named(n.label) else "COMPARE"
        value = n.setting or "setpoint set by a wire"
        runs = [("%s %s %s" % (head, rel, value), F.inp, text_col)]
        if n.note:
            runs.append(("  · " + n.note, F.inp, _C["note"]))
        return runs
    if n.op == "block":
        runs = [("via %s" % n.detail, F.inp, text_col)]
        if named(n.label):
            runs.append(("  " + n.label, F.inp_i, _C["legend"]))
        if n.setting:
            runs.append(("  [%s]" % n.setting, F.inp, text_col))
        if n.note:
            runs.append(("  · " + n.note, F.inp, _C["note"]))
        return runs
    if n.op == "repeat":                # its number says which block it is
        return ([(n.label, F.inp, text_col)] if named(n.label)
                else [("same block", F.inp_i, text_col)])
    return [(n.label, F.inp, text_col)]


def _wrapped(runs: list, width: float, F: _Fonts) -> list:
    """The runs of a caption broken into lines at most `width` wide, at spaces."""
    lines: list = [[]]
    used = 0.0
    for text, font, colour in runs:
        for word in re.findall(r"\s*\S+", text):
            w = F.w(font, word)
            if lines[-1] and used + w > width:
                lines.append([])
                used, word = 0.0, word.lstrip()
                w = F.w(font, word)
            last = lines[-1]
            if last and last[-1][1] is font and last[-1][2] == colour:
                last[-1] = (last[-1][0] + word, font, colour)
            else:
                last.append((word, font, colour))
            used += w
    return [line for line in lines if line] or [[]]


def _line_width(line: list, F: _Fonts) -> float:
    return sum(F.w(font, text) for text, font, _c in line)


def _input_width(n: Node, lines: list, F: _Fonts) -> float:
    w = 8 + max(_line_width(line, F) for line in lines) + 8
    if n.op in ("repeat", "part"):
        w += 18
    if n.op == "cross":
        w += 8                      # the connector's point
    return w


def _via_width(items: list, F: _Fonts) -> float:
    """The room of [(text, is a timer)] boxes."""
    return sum(6 + (12 if timer else 0) + F.w(F.via, text) + 6 + 6 for text, timer in items)


def _pin_room(n: Node, F: _Fonts) -> float:
    """The width of a block's pin names, down its left side."""
    return 6 + max([F.w(F.via, c.pin) for c in n.children] + [0]) + 8


def _gate_width(n: Node, F: _Fonts) -> float:
    if n.op != "BLOCK":
        return GATE_W
    return _pin_room(n, F) + F.w(F.out, n.detail) + 10


def _gate_note(n: Node) -> str:
    parts = []
    if n.setting:
        parts.append("[%s]" % n.setting)
    if n.note:
        parts.append(n.note)
    return " ".join(parts)


class _Layout:
    """Where everything goes, in logical pixels at scale 1. On a `page`, captions wrap
    at `caption` pixels."""

    def __init__(self, d: Diagram, F: _Fonts, page: "Page | None" = None,
                 caption: float = 0.0):
        self.d, self.F, self.page = d, F, page
        root = d.root
        self.inputs = [n for n in _walk(root) if n.kind == "input"]
        self.gates = [n for n in _walk(root) if n.kind == "gate"]
        endless = 1e9
        self.lines = {n: _wrapped(_input_parts(n, F), caption if page else endless, F)
                      for n in self.inputs}
        self.names = {g: _wrapped([(g.label, F.label, _C["label"])],
                                  GATE_LABEL_W if page else endless, F)
                      if named(g.label) else [] for g in self.gates}
        self.vias = {n: [v for v in map(_via_parts, n.via) if v[1] or not page]
                     for n in self.inputs + self.gates}
        self.flag = _wrapped([(d.caption(), F.out, _C["out"][2])],
                             OUT_LABEL_W if page else endless, F)
        self.flag_h = LINE_H * len(self.flag) + 11
        self.top = MARGIN + 4
        self._place(root)
        # A tall flag on a small tree, or a gate's name of three lines on the first row.
        above = max([MARGIN + self.flag_h / 2 - root.y]
                    + [MARGIN + 8 + 11 * len(self.names[g]) - g.y
                       for g in self.gates if self.names[g] and g is not root])
        if above > 0:
            self.top += above
            self._place(root)
        self.D = max(g.depth for g in self.gates)

        self.in_w = max([_input_width(n, self.lines[n], F) for n in self.inputs] + [80])
        self.x_in = MARGIN + self.in_w                 # inputs' right edge
        leaf_via = max([_via_width(self.vias[n], F) for n in self.inputs] + [0])

        cols: dict = {}
        for g in self.gates:
            cols.setdefault(self.D - g.depth, []).append(g)
        self.col_x: dict = {}
        self.gate_w = {g: _gate_width(g, F) for g in self.gates}
        x = self.x_in
        for k in range(self.D + 1):
            here = cols.get(k, [])
            if k == 0:
                left = leaf_via + 6
            else:
                left = max([self._out_extra(g) for g in cols.get(k - 1, [])] + [0])
            jogs = max([self._jog_count(g) for g in here] + [0])
            bub = any(c.neg for g in here for c in g.children)
            gap = (MIN_GAP + left + (6 + (jogs - 1) * JOG_STEP if jogs else 0)
                   + (2 * BUB_R + 3 if bub else 0))
            x += gap
            self.col_x[k] = x
            x += max([self.gate_w[g] for g in here] + [GATE_W])
        self.root_out = x
        x += 2 * BUB_R + 2 if root.neg else 0
        x += _via_width(self.vias[root], F)
        if root.setting or root.note:
            x += F.w(F.small, _gate_note(root)) + 8
        self.flag_x = x + 10
        self.flag_w = max(_line_width(line, F) for line in self.flag) + 26
        self.width = self.flag_x + MARGIN + max(
            self.flag_w, F.w(F.small, root.sheet) if root.sheet else 0)
        self.body_bottom = max(self.body_bottom, root.y + self.flag_h / 2
                               + (12 if root.sheet else 0))

        self.legend = [] if page else self._legend_items()
        if any(key == "BLOCK" for key, _caption in self.legend):
            # The one caption that can be wider than a small drawing.
            self.width = max(self.width, 2 * MARGIN + 22 + max(
                F.w(F.legend, caption) for _key, caption in self.legend) + 4)
        self.legend_rows = self._legend_rows(self.width - 2 * MARGIN) if self.legend else []
        self.height = self.body_bottom + 10 + 18 * len(self.legend_rows) + (
            4 if page else MARGIN)

    def _place(self, root: Node) -> None:
        """A row for each input, from the top, and each gate level with the middle of
        what feeds it."""
        at = [self.top]

        def row(height: float) -> float:
            at[0] += height
            return at[0] - height / 2

        def place(n: Node, depth: int) -> None:
            n.depth = depth
            if n.kind == "input":
                n.y = row(max(PITCH, self.box_h(n) + 6))
                return
            for c in n.children:
                place(c, depth + 1)
            if len(n.children) == 1 and n.sheet and self.names[n]:
                at[0] += 11             # a name over its wire and a sheet under it
            n.y = ((n.children[0].y + n.children[-1].y) / 2 if n.children
                   else row(PITCH))
            k = max(1, len(n.children))
            n.pins = [n.y + (i - (k - 1) / 2) * PITCH for i in range(k)]

        place(root, 0)
        self.body_bottom = at[0]

    def box_h(self, n: Node) -> float:
        return IN_H + LINE_H * (len(self.lines[n]) - 1)

    def _out_extra(self, n: Node) -> float:
        """Room a gate needs on its output wire before the next gate's pins."""
        F, w = self.F, 4.0
        if n.marker:
            w += 18
        name = max([_line_width(line, F) for line in self.names[n]] + [0])
        name = max(name, F.w(F.small, n.sheet) if n.sheet else 0)
        if name:
            w += name + 8
        if n.setting or n.note:
            w += F.w(F.small, _gate_note(n)) + 8
        return w + _via_width(self.vias[n], F)

    # ── gate geometry ──
    def x(self, g: Node) -> float:
        return self.col_x[self.D - g.depth]

    def body(self, g: Node) -> tuple[float, float]:
        top = g.pins[0] - PITCH / 2 + 3
        bottom = g.pins[-1] + PITCH / 2 - 3
        if bottom - top < 30:
            mid = (top + bottom) / 2
            top, bottom = mid - 15, mid + 15
        return top, bottom

    def pin_x(self, g: Node, y: float) -> float:
        x0 = self.x(g)
        if g.op in ("OR", "XOR"):
            # On the concave back -- XOR's extra arc has the same shape at x0.
            top, bottom = self.body(g)
            t = min(1.0, max(0.0, (y - top) / (bottom - top)))
            return x0 + 4 * BACK * t * (1 - t)
        if g.op == "NOT":
            return x0 + 6
        return x0

    def out_x(self, n: Node) -> float:
        if n.kind == "input":
            return self.x_in
        return self.x(n) + self.gate_w[n]

    def _jog_count(self, g: Node) -> int:
        return sum(1 for c, p in zip(g.children, g.pins) if abs(c.y - p) > 0.5)

    def jog_xs(self, g: Node) -> list:
        """The x at which each input's wire turns toward its pin.

        Wires coming down turn nearest the gate from the top one outward, wires
        coming up from the bottom one outward, in lanes further out. That order
        is what keeps a wire's vertical run from crossing a sibling's horizontal
        one; the separate lanes keep a falling and a rising wire from lining up
        into what reads as one long line.
        """
        bub = 2 * BUB_R + 3 if any(c.neg for c in g.children) else 0
        edge = self.x(g) - bub - 6
        xs: list = [None] * len(g.children)
        downs = [i for i, (c, p) in enumerate(zip(g.children, g.pins)) if c.y < p - 0.5]
        ups = [i for i, (c, p) in enumerate(zip(g.children, g.pins)) if c.y > p + 0.5]
        for j, i in enumerate(downs):
            xs[i] = edge - j * JOG_STEP
        for j, i in enumerate(reversed(ups)):
            xs[i] = edge - (len(downs) + j) * JOG_STEP
        return xs

    # ── legend ──
    def _legend_items(self) -> list:
        kinds = {n.op for n in self.inputs}
        nodes = list(self.inputs) + list(self.gates)
        items = []
        if any(g.op == "BLOCK" for g in self.gates):
            items.append(("BLOCK", "DCS block: its own logic decides, not an AND or OR "
                                   "of its inputs"))
        if "cross" in kinds:
            items.append(("cross", "signal from another sheet"
                          + (", numbered" if any(n.sheet for n in self.inputs) else "")))
        if "source" in kinds:
            items.append(("source", "plant input (I/O)"))
        if "unresolved" in kinds:
            items.append(("unresolved", "not followed: depth limit or loop"))
        if "button" in kinds:
            items.append(("button", "operator button on the DCS screen"))
        if any(timer for n in nodes for _text, timer in self.vias[n]):
            items.append(("timer", "timer / pulse on the wire"))
        if any(n.neg for n in nodes):
            items.append(("neg", "inverted (NOT)"))
        if "repeat" in kinds:
            items.append(("repeat", "repeat of a numbered block"))
        return items

    def _legend_rows(self, avail: float) -> list:
        rows: list = [[]]
        used = 0.0
        for item in self.legend:
            w = 22 + self.F.w(self.F.legend, item[1]) + 18
            if rows[-1] and used + w > avail:
                rows.append([])
                used = 0.0
            rows[-1].append(item)
            used += w
        return [r for r in rows if r]


# ── painting ────────────────────────────────────────────────────────────────

def fit(d: Diagram, page: Page, F: "_Fonts | None" = None) -> _Layout:
    """The layout with the widest captions that fits a page's width, or the narrowest."""
    F = F or _Fonts()
    for caption in CAPTION_WIDTHS:
        L = _Layout(d, F, page, caption)
        if L.width <= page.width:
            break
    return L


def _flat(n: Node) -> Node:
    """The gate with its unnamed gates of the same kind taken into it: OR(a, OR(b, c)) is
    OR(a, b, c). The designer nested them because a block has eight pins. A gate left
    with one input, its others being constants, is that input."""
    children = []
    for c in n.children:
        if c.kind == "gate":
            _flat(c)
            if (c.op in ("AND", "OR") and len(c.children) == 1 and not c.via
                    and not c.repeated and not c.children[0].via):
                only = c.children[0]
                only.neg, only.pin = only.neg != c.neg, c.pin
                c = only
        if (n.op in ("AND", "OR") and c.op == n.op and not c.neg and not c.via
                and not named(c.label) and not c.repeated):
            children += c.children
        else:
            children.append(c)
    n.children = children
    return n


def _tidy(root: Node) -> None:
    """What a page does without: the blocks a wire passes unchanged, and a second box for
    a signal whose own gate is in the same drawing."""
    for n in _walk(root):
        n.via = [v for v in n.via if _via_parts(v)[1]]
    gates = {(n.label, n.sheet): n for n in _walk(root)
             if n.kind == "gate" and n.sheet and named(n.label) and n is not root}

    def visit(n: Node, above: tuple) -> None:
        for i, c in enumerate(n.children):
            gate = gates.get((c.label, c.sheet)) if c.op == "cross" else None
            if gate is not None and gate not in above:      # a latch reads itself back
                gate.repeated = True
                gate.marker = gate.marker or 1              # numbered with the rest later
                n.children[i] = Node("input", "repeat", c.label, c.neg, sheet=c.sheet,
                                     pin=c.pin, via=c.via, ref=gate)
            else:
                visit(c, above + (c,))

    visit(root, (root,))


def for_page(d: Diagram, page: Page) -> list[Diagram]:
    """The drawings a tree takes on a page: itself, or, when it is wider or taller, cut
    at gates that stand for a signal, each drawn on its own as part A, B... Every cut is
    the one after which the most fits, so a tree comes in as few pieces as it can."""
    F = _Fonts()
    _tidy(d.root)
    out: list[Diagram] = []
    queue, count = [Diagram(_flat(d.root), d.title)], [0]
    d.root.label = d.root.label or d.title

    def fits(root: Node) -> bool:
        L = fit(Diagram(root, root.label if named(root.label) else "", "A"), page, F)
        return L.width <= page.width and L.height <= page.height

    def stand_in(c: Node, gate: Node, key) -> Node:
        return Node("input", "part", gate.label, c.neg, sheet=gate.sheet, hot=c.hot,
                    pin=c.pin, via=c.via, marker=key)

    def own(gate: Node) -> Node:
        return Node("gate", gate.op, gate.label, sheet=gate.sheet, detail=gate.detail,
                    setting=gate.setting, note=gate.note, hot=gate.hot, children=gate.children)

    def without(n: Node, gate: Node) -> Node:
        """A copy of a tree with a gate cut out of it, to measure."""
        copy = Node(n.kind, n.op, n.label, n.neg, sheet=n.sheet, detail=n.detail, pin=n.pin,
                    setting=n.setting, note=n.note, via=n.via, ref=n.ref, marker=n.marker)
        copy.children = [stand_in(c, gate, "A") if c is gate or c.ref is gate
                         else without(c, gate) for c in n.children]
        return copy

    def cut(gate: Node, key) -> None:
        for part in [host, *queue, *out]:       # it can be referred to from any of them
            for g in _walk(part.root):
                for i, c in enumerate(g.children if g.kind == "gate" else ()):
                    if c is gate or c.ref is gate:
                        g.children[i] = stand_in(c, gate, key)

    while queue:
        host = queue.pop(0)
        while count[0] < 26:
            # A repeat whose block went into another part becomes a part itself.
            here = set(map(id, _walk(host.root)))
            lost = next((n.ref for n in _walk(host.root) if n.op == "repeat"
                         and n.ref is not None and id(n.ref) not in here), None)
            if lost is not None:
                home = next((q for q in queue + out
                             if any(n is lost for n in _walk(q.root))), None)
                if home is None:
                    break
                count[0] += 1
                cut(lost, count[0])
                queue.append(Diagram(own(lost), lost.label if named(lost.label) else "",
                                     str(count[0])))
                continue
            if fits(host.root):
                break
            total = _size(host.root)
            gates = [g for g in _walk(host.root) if g.kind == "gate" and g is not host.root
                     and _size(g) >= 4]
            if not gates:
                break
            choice = min(gates, key=lambda g: (
                (not fits(without(host.root, g))) + (not fits(own(g))),
                not named(g.label), abs(_size(g) - total / 2)))
            count[0] += 1
            cut(choice, count[0])
            queue.append(Diagram(own(choice), choice.label if named(choice.label) else "",
                                 str(count[0])))
        out.append(host)
    return _lettered(out)


def _lettered(parts: list[Diagram]) -> list[Diagram]:
    """The parts in the order the drawings refer to them, lettered so, and the repeated
    blocks numbered from 1 in each."""
    by_key = {p.letter: p for p in parts[1:]}
    ordered, letters = [parts[0]], {}
    for part in ordered:                        # grows as it is read
        for n in _walk(part.root):
            key = str(n.marker)
            if n.op == "part" and key in by_key and key not in letters:
                letters[key] = chr(ord("A") + len(letters))
                ordered.append(by_key[key])
    for part in ordered:
        part.letter = letters.get(part.letter, "")
        number, nodes = 0, list(_walk(part.root))
        for n in nodes:
            if n.op == "part":
                n.marker = letters.get(str(n.marker), "")
            elif n.repeated:
                still = any(m.ref is n for m in nodes)
                number += still
                n.marker = number if still else 0
    return ordered


def touch(d: Diagram, words: list[str]) -> int:
    """Mark in red the inputs whose caption holds one of `words`, and the way from them
    to the output. Returns how many inputs were marked."""
    wanted = [w.strip().lower() for w in words if w.strip()]
    count = [0]

    def visit(n: Node) -> bool:
        if n.kind == "input" and n.op != "repeat":
            n.hot = any(w in f"{n.label} {n.setting}".lower() for w in wanted)
            count[0] += n.hot
        for c in n.children:
            n.hot = visit(c) or n.hot
        return n.hot

    visit(d.root)
    for n in _walk(d.root):
        if n.op == "repeat" and n.ref is not None:
            n.hot = n.ref.hot
    visit(d.root)
    return sum(1 for n in _walk(d.root) if n.kind == "input" and n.op != "repeat" and n.hot)


def render(d: Diagram, scale: float = 1.0, dpr: float = 1.0, page: "Page | None" = None):
    """The diagram as a QImage, plus its logical (width, height) at `scale`."""
    from PySide6.QtCore import QPointF, QRectF, Qt
    from PySide6.QtGui import (QColor, QImage, QPainter, QPainterPath,
                               QPen, QPolygonF)

    F = _Fonts()
    L = fit(d, page, F) if page else _Layout(d, F)
    # A tree at the depth cap can be thousands of pixels tall; past ~40 MP the
    # image costs more memory than it is worth at the screen's full density.
    density = scale * dpr
    if L.width * L.height * density * density > 40e6:
        density = max(0.5, (40e6 / (L.width * L.height)) ** 0.5)
    img = QImage(max(1, int(L.width * density)), max(1, int(L.height * density)),
                 QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(QColor(0, 0, 0, 0))
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
    p.scale(density, density)

    def pen(colour, width=1.3, dashed=False):
        pn = QPen(QColor(colour), width)
        if dashed:
            pn.setStyle(Qt.PenStyle.DashLine)
        pn.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        pn.setCapStyle(Qt.PenCapStyle.RoundCap)
        return pn

    def text(x, y, s, font, colour, align=Qt.AlignmentFlag.AlignLeft):
        p.setFont(font)
        p.setPen(QColor(colour))
        w = F.w(font, s) + 2
        if align == Qt.AlignmentFlag.AlignHCenter:
            x -= w / 2
        elif align == Qt.AlignmentFlag.AlignRight:
            x -= w
        p.drawText(QRectF(x, y - 9, w, 18), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, s)
        return F.w(font, s)

    def line_of(runs, x, y):
        for s, font, colour in runs:
            x += text(x, y, s, font, colour)

    # card
    if page:
        img.fill(QColor(_C["card"]))
    else:
        p.setPen(pen(_C["card_border"], 1))
        p.setBrush(QColor(_C["card"]))
        p.drawRoundedRect(QRectF(0.5, 0.5, L.width - 1, L.height - 1), 8, 8)

    def bubble(cx, cy):
        p.setPen(pen(_C["wire"], 1.3))
        p.setBrush(QColor("#ffffff"))
        p.drawEllipse(QPointF(cx, cy), BUB_R, BUB_R)

    def marker(cx, cy, number):
        fill, border, ink = _C["marker"]
        p.setPen(pen(border, 1.3))
        p.setBrush(QColor(fill))
        p.drawEllipse(QPointF(cx, cy), 7, 7)
        text(cx, cy, str(number), F.marker, ink, Qt.AlignmentFlag.AlignHCenter)

    def clock(cx, cy, colour):
        p.setPen(pen(colour, 1.1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QPointF(cx, cy), 4, 4)
        p.drawLine(QPointF(cx, cy), QPointF(cx, cy - 2.6))
        p.drawLine(QPointF(cx, cy), QPointF(cx + 2, cy))

    def via_boxes(x, y, items) -> float:
        for s, timer in items:
            fill, border, ink = _C["timer"] if timer else _C["pass"]
            w = 6 + (12 if timer else 0) + F.w(F.via, s) + 6
            p.setPen(pen(border, 1.1))
            p.setBrush(QColor(fill))
            p.drawRoundedRect(QRectF(x, y - 8, w, 16), 3, 3)
            tx = x + 6
            if timer:
                clock(tx + 4, y, ink)
                tx += 12
            text(tx, y, s, F.via, ink)
            x += w + 6
        return x

    # wires
    p.setBrush(Qt.BrushStyle.NoBrush)

    def wire(hot):
        return pen(_C["hot"], 2.2) if hot else pen(_C["wire"])

    for g in L.gates:
        jogs = L.jog_xs(g)
        for i, c in sorted(enumerate(g.children), key=lambda ic: ic[1].hot):
            py = g.pins[i]
            end = L.pin_x(g, py) - (2 * BUB_R if c.neg else 0)
            sx, sy = L.out_x(c), c.y
            path = QPainterPath(QPointF(sx, sy))
            if jogs[i] is not None:
                path.lineTo(QPointF(jogs[i], sy))
                path.lineTo(QPointF(jogs[i], py))
            path.lineTo(QPointF(end, py))
            p.setPen(wire(c.hot))
            p.drawPath(path)
    root = L.d.root
    p.setPen(wire(root.hot))
    p.drawLine(QPointF(L.root_out, root.y), QPointF(L.flag_x, root.y))

    # gates
    for g in L.gates:
        x0 = L.x(g)
        top, bottom = L.body(g)
        mid = (top + bottom) / 2
        fill, border, ink = _C.get(g.op, _C["NOT"])
        p.setPen(pen(border, 1.5))
        p.setBrush(QColor(fill))
        path = QPainterPath()
        if g.op == "AND":
            rx = min(GATE_W / 2, (bottom - top) / 2)
            path.moveTo(x0, top)
            path.lineTo(x0 + GATE_W - rx, top)
            path.arcTo(QRectF(x0 + GATE_W - 2 * rx, top, 2 * rx, bottom - top), 90, -180)
            path.lineTo(x0, bottom)
            path.closeSubpath()
            p.drawPath(path)
            text(x0 + (GATE_W - rx) / 2 + 4, mid, "AND", F.gate, ink, Qt.AlignmentFlag.AlignHCenter)
        elif g.op in ("OR", "XOR"):
            bx = x0 + (5 if g.op == "XOR" else 0)
            w = GATE_W - (bx - x0)
            path.moveTo(bx, top)
            path.quadTo(QPointF(bx + w * 0.55, top), QPointF(x0 + GATE_W, mid))
            path.quadTo(QPointF(bx + w * 0.55, bottom), QPointF(bx, bottom))
            path.quadTo(QPointF(bx + 2 * BACK, mid), QPointF(bx, top))
            p.drawPath(path)
            if g.op == "XOR":
                extra = QPainterPath(QPointF(x0, bottom))
                extra.quadTo(QPointF(x0 + 2 * BACK, mid), QPointF(x0, top))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawPath(extra)
            text(bx + w * 0.45, mid, g.op, F.gate, ink, Qt.AlignmentFlag.AlignHCenter)
        elif g.op == "SR":
            p.drawRoundedRect(QRectF(x0, top, GATE_W, bottom - top), 3, 3)
            text(x0 + GATE_W / 2 + 3, mid - 7, "SR", F.gate, ink, Qt.AlignmentFlag.AlignHCenter)
            wins = "R wins" if g.detail != "set" else "S wins"
            text(x0 + GATE_W / 2 + 3, mid + 7, wins, F.small, ink, Qt.AlignmentFlag.AlignHCenter)
            for i, letter in enumerate(("S", "R")):
                if i < len(g.pins):
                    text(x0 + 3, g.pins[i], letter, F.small, ink)
        elif g.op == "2OF3":
            p.drawRoundedRect(QRectF(x0, top, GATE_W, bottom - top), 3, 3)
            text(x0 + GATE_W / 2, mid, "2/3", F.bold, ink, Qt.AlignmentFlag.AlignHCenter)
        elif g.op == "BLOCK":
            width, room = L.gate_w[g], _pin_room(g, F)
            p.drawRoundedRect(QRectF(x0, top, width, bottom - top), 3, 3)
            for c, y in zip(g.children, g.pins):
                text(x0 + 6, y, c.pin, F.via, ink)
            text(x0 + room + (width - room - 4) / 2, mid, g.detail, F.out, ink,
                 Qt.AlignmentFlag.AlignHCenter)
        else:                                            # an explicit NOT
            tip = x0 + GATE_W - 9
            poly = QPolygonF([QPointF(x0 + 6, mid - 12), QPointF(tip, mid),
                              QPointF(x0 + 6, mid + 12)])
            p.drawPolygon(poly)
            p.setPen(pen(border, 1.3))
            p.setBrush(QColor("#ffffff"))
            p.drawEllipse(QPointF(tip + BUB_R, mid), BUB_R, BUB_R)
        for i, c in enumerate(g.children):
            if c.neg:
                bubble(L.pin_x(g, g.pins[i]) - BUB_R, g.pins[i])

    # what rides on each gate's output wire: marker, name, note, timers
    for g in L.gates:
        if g is root:
            continue
        x = L.out_x(g) + 4
        if g.marker:
            marker(x + 8, g.y, g.marker)
            x += 18
        for i, line in enumerate(reversed(L.names[g])):
            line_of(line, x, g.y - 8 - 11 * i)
        if g.sheet:
            text(x, g.y + 8, g.sheet, F.small, _C["sheet"])
        name = max([_line_width(line, F) for line in L.names[g]] + [0])
        name = max(name, F.w(F.small, g.sheet) if g.sheet else 0)
        x += name + 8 if name else 0
        if g.setting or g.note:
            text(x, g.y - 8, _gate_note(g), F.small, _C["note"])
            x += F.w(F.small, _gate_note(g)) + 8
        via_boxes(x, g.y, L.vias[g])

    # inputs
    for n in L.inputs:
        fill, border, ink, dashed = _C[n.op]
        high = L.box_h(n)
        x0, y0 = MARGIN, n.y - high / 2
        p.setPen(pen(_C["hot"], 2.0, dashed) if n.hot else pen(border, 1.2, dashed))
        p.setBrush(QColor(fill))
        if n.op == "cross":
            poly = QPolygonF([QPointF(x0, y0), QPointF(L.x_in - 8, y0),
                              QPointF(L.x_in, n.y), QPointF(L.x_in - 8, y0 + high),
                              QPointF(x0, y0 + high)])
            p.drawPolygon(poly)
        else:
            p.drawRoundedRect(QRectF(x0, y0, L.in_w, high), 4, 4)
        x = x0 + 8
        if n.op == "part" or (n.op == "repeat" and n.ref is not None):
            marker(x + 7, n.y, n.marker if n.op == "part" else n.ref.marker)
            x += 18
        for i, line in enumerate(L.lines[n]):
            line_of(line, x, y0 + IN_H / 2 + LINE_H * i)
        via_boxes(L.x_in + 6, n.y, L.vias[n])

    # the signal itself
    x = L.root_out
    if root.neg:
        bubble(x + BUB_R, root.y)
        x += 2 * BUB_R + 2
    x = via_boxes(x + 4, root.y, L.vias[root])
    if root.setting or root.note:
        text(x, root.y - 8, _gate_note(root), F.small, _C["note"])
    fill, border, ink = _C["out"]
    fx, fy, half = L.flag_x, root.y, L.flag_h / 2
    poly = QPolygonF([QPointF(fx, fy - half), QPointF(fx + L.flag_w - 10, fy - half),
                      QPointF(fx + L.flag_w, fy), QPointF(fx + L.flag_w - 10, fy + half),
                      QPointF(fx, fy + half)])
    p.setPen(pen(border, 1.2))
    p.setBrush(QColor(fill))
    p.drawPolygon(poly)
    for i, line in enumerate(L.flag):
        line_of(line, fx + 8, fy + (i - (len(L.flag) - 1) / 2) * LINE_H)
    if root.sheet:
        text(fx, fy + half + 8, root.sheet, F.small, _C["sheet"])

    # legend
    y = L.body_bottom + 10 + 9
    for row in L.legend_rows:
        x = MARGIN
        for key, caption in row:
            if key == "cross":
                fill, border, _ink, _dashed = _C[key]
                p.setPen(pen(border, 1.1))
                p.setBrush(QColor(fill))
                p.drawPolygon(QPolygonF([
                    QPointF(x, y - 5), QPointF(x + 12, y - 5), QPointF(x + 16, y),
                    QPointF(x + 12, y + 5), QPointF(x, y + 5)]))
            elif key in ("source", "button", "unresolved", "repeat", "BLOCK"):
                fill, border, _ink, dashed = (_C[key] + (False,))[:4]
                p.setPen(pen(border, 1.1, dashed))
                p.setBrush(QColor(fill))
                p.drawRoundedRect(QRectF(x, y - 5, 16, 10), 2, 2)
            elif key == "timer":
                fill, border, ink = _C["timer"]
                p.setPen(pen(border, 1.1))
                p.setBrush(QColor(fill))
                p.drawRoundedRect(QRectF(x, y - 6, 16, 12), 2, 2)
                clock(x + 8, y, ink)
            elif key == "neg":
                p.setPen(pen(_C["wire"]))
                p.drawLine(QPointF(x, y), QPointF(x + 9, y))
                bubble(x + 9 + BUB_R, y)
            x += 22
            x += text(x, y, caption, F.legend, _C["legend"]) + 18
        y += 18

    p.end()
    if density != scale * dpr:
        img.setDevicePixelRatio(density / scale)
    else:
        img.setDevicePixelRatio(dpr)
    return img, L.width * scale, L.height * scale


def png_bytes(img) -> bytes:
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice
    data = QByteArray()
    buf = QBuffer(data)
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG")
    buf.close()
    return data.data()


# ── in the chat ─────────────────────────────────────────────────────────────

# Diagrams already shown, so a click can open one large. Bounded: a long session
# should not keep every tree it ever drew.
_SHOWN: "OrderedDict[int, tuple[Diagram, str]]" = OrderedDict()
_SHOWN_MAX = 200
_next_id = [0]

# Below this the labels stop being readable; a wider diagram then overflows
# the pane and is still one click away from full size.
MIN_SCALE = 0.6


def _remember(d: Diagram, source: str) -> int:
    _next_id[0] += 1
    _SHOWN[_next_id[0]] = (d, source)
    while len(_SHOWN) > _SHOWN_MAX:
        _SHOWN.popitem(last=False)
    return _next_id[0]


def lookup(href: str):
    """(Diagram, outline text) behind a ``logic:`` link, or None."""
    try:
        return _SHOWN.get(int(href[len(LINK_SCHEME):]))
    except ValueError:
        return None


def chat_html(lines: list[str], max_width: float, dpr: float) -> str | None:
    """HTML for a fenced block, if it is a logic tree; None leaves it as text."""
    source = plain("\n".join(lines))
    diagrams = parse(source)
    if not diagrams:
        return None
    parts = []
    for d in diagrams:
        F = _Fonts()
        width = _Layout(d, F).width
        scale = max(MIN_SCALE, min(1.0, max_width / width)) if max_width > 0 else 1.0
        img, w, h = render(d, scale, dpr)
        data = base64.b64encode(png_bytes(img)).decode("ascii")
        parts.append(
            f'<p style="margin:6px 0 2px 0"><a href="{LINK_SCHEME}{_remember(d, source)}">'
            f'<img src="data:image/png;base64,{data}" width="{int(w)}" height="{int(h)}">'
            f'</a></p>')
    parts.append(
        '<p style="color:#94a3b8;font-size:11px;margin:0 0 6px 0">'
        'Drawn from the DCS logic. Click the diagram to enlarge it, or to '
        'copy it as text.</p>')
    return "".join(parts)


# ── the large view ──────────────────────────────────────────────────────────

def open_viewer(parent, href: str) -> bool:
    """Open the diagram behind a ``logic:`` link in its own window."""
    found = lookup(href)
    if found is None:
        return False
    show_viewer(parent, *found)
    return True


def show_viewer(parent, diagram: Diagram, source: str) -> None:
    """Open diagram in its own window; source is the outline it was read
    from, for "Copy tree as text". DB Search calls this for a DCS signal."""
    viewer = _Viewer(parent, diagram, source)
    viewer.show()
    viewer.raise_()


def _viewer_class():
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QGuiApplication, QPixmap
    from PySide6.QtWidgets import (QDialog, QHBoxLayout, QLabel, QPushButton,
                                   QScrollArea, QVBoxLayout)

    class Viewer(QDialog):
        ZOOMS = (0.5, 0.67, 0.8, 1.0, 1.25, 1.5, 2.0, 2.5)

        def __init__(self, parent, diagram: Diagram, source: str):
            super().__init__(parent)
            self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            self.setWindowTitle("Logic — %s" % (diagram.title or "signal"))
            self._d, self._source = diagram, source
            self._zoom = 1.0
            self._img = None

            lay = QVBoxLayout(self)
            bar = QHBoxLayout()
            for caption, slot in (("−", lambda: self._step(-1)),
                                  ("+", lambda: self._step(1)),
                                  ("Actual size", lambda: self._set_zoom(1.0)),
                                  ("Copy image", self._copy_image),
                                  ("Copy tree as text", self._copy_text)):
                b = QPushButton(caption)
                b.clicked.connect(slot)
                if caption in ("−", "+"):
                    b.setFixedWidth(34)
                bar.addWidget(b)
            self._zoom_lbl = QLabel()
            bar.addWidget(self._zoom_lbl)
            bar.addStretch(1)
            hint = QLabel("Ctrl + wheel to zoom")
            hint.setStyleSheet("color:#64748b")
            bar.addWidget(hint)
            lay.addLayout(bar)

            self._pic = QLabel()
            self._pic.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
            self._scroll = QScrollArea()
            self._scroll.setWidget(self._pic)
            self._scroll.setWidgetResizable(False)
            self._scroll.setStyleSheet("QScrollArea { background:#f8fafc; }")
            self._scroll.viewport().installEventFilter(self)
            lay.addWidget(self._scroll, 1)

            self._set_zoom(1.0)
            screen = QGuiApplication.primaryScreen().availableGeometry()
            size = self._pic.size()
            self.resize(min(size.width() + 60, int(screen.width() * 0.9)),
                        min(size.height() + 110, int(screen.height() * 0.85)))

        def _set_zoom(self, z: float) -> None:
            self._zoom = z
            dpr = self.devicePixelRatioF()
            self._img, w, h = render(self._d, z, dpr)
            pix = QPixmap.fromImage(self._img)
            self._pic.setPixmap(pix)
            self._pic.resize(int(w), int(h))
            self._zoom_lbl.setText("%d%%" % round(z * 100))

        def _step(self, direction: int) -> None:
            zs = self.ZOOMS
            i = min(range(len(zs)), key=lambda k: abs(zs[k] - self._zoom))
            i = max(0, min(len(zs) - 1, i + direction))
            self._set_zoom(zs[i])

        def _copy_image(self) -> None:
            if self._img is not None:
                QGuiApplication.clipboard().setImage(self._img)

        def _copy_text(self) -> None:
            QGuiApplication.clipboard().setText(self._source)

        def eventFilter(self, obj, event):
            if (event.type() == QEvent.Type.Wheel
                    and event.modifiers() & Qt.KeyboardModifier.ControlModifier):
                self._step(1 if event.angleDelta().y() > 0 else -1)
                return True
            return super().eventFilter(obj, event)

    return Viewer


class _ViewerFactory:
    _cls = None

    def __call__(self, *args):
        if self._cls is None:
            self._cls = _viewer_class()
        return self._cls(*args)


_Viewer = _ViewerFactory()
