"""logic_image.py — the logic behind a DCS signal as a picture for a file.

Companion to logic_query.py. That one prints the logic as an outline, which the chat
draws by itself; a Word file cannot, and a report that pasted the outline in showed a
grey box of nested AND / OR lines. This one draws the same tree, read by the same code,
as a circuit sized for a page of A4, so nothing in it is the agent's own drawing.

Usage:
    python logic_image.py "<dcs_folder>" "<signal|ref>" [inputs] [options]
    python logic_image.py --outline "<text file>" [options]

    inputs            how far to read on across sheets (24; 0 = the signal's own sheet)
    --mark "a; b"     draw in red the inputs whose name holds one of these words, and
                      their way to the output: what a request touches
    --landscape       for a page on its side (24.7 cm wide instead of 17)

The --outline form draws an outline written in logic_query's own format: the logic a
request asks for, to stand beside the one the plant has. A tree too big for one page
comes as several pictures, the parts lettered A, B... where the first refers to them.

Prints one JSON object: {"pictures": [{"image", "title", "width_cm", ...}], ...}.
Failures are {"error": ...} with a non-zero exit, as logic_query's are.

Read-only: the DCS databases open with mode=ro. The pictures go to
paths.DATABRAIN_SCRATCH, the folder the agent's Read gate opens to it.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from paths import DATABRAIN_SCRATCH                          # noqa: E402

DPI = 300

# What the marks of a drawing mean. The file says it once, in its own language.
MARKS = {
    "white box with a point": "a signal made on another sheet; the small number is that sheet",
    "green box": "a point read from the plant",
    "yellow box": "an operator button on the DCS screen, with the side pressed",
    "orange box": "a comparison with its setting",
    "amber box on a line": "a timer: DI must last this long, DT keeps the signal this long "
                           "after, PO and TDWO are pulses, DIL is a DI in minutes",
    "small circle": "inverted (NOT)",
    "SR": "a latch: S sets it, R resets it, and it says which wins",
    "2/3": "two out of three",
    "numbered or lettered circle": "the same block or part, drawn once",
    "red": "what the request touches",
}


def _app():
    from PySide6.QtGui import QGuiApplication
    return QGuiApplication.instance() or QGuiApplication([])


def signal_outline(folder: str, signal: str, inputs=None) -> tuple:
    """(outline with its constants worked out, what the drawing leaves out, facts)."""
    import logic_query as lq
    from core import dcs_follow, tag_dcs
    at = lq._resolve(folder, signal)
    rows = dcs_follow.ROWS if inputs is None else max(0, int(inputs))
    tree = dcs_follow.read(at["_db"], at["_sheet"], at["_net"], lq._cpu_paths(at["_dbs"]),
                           rows=rows)
    tree = lq._open_block(tree, 12)
    lq.name_inputs(tree, folder)
    off = _switched_off(tree)
    folded = tag_dcs._fold(tree)
    if not folded.get("children"):
        folded = tree
    if not folded.get("children"):
        raise ValueError("Nothing to draw: %s is %s, with no logic behind it here."
                         % (at["name"], lq._LEAF_KINDS.get(tree.get("kind", ""), "a value")))
    folded.setdefault("_at", tree.get("_at"))
    lines: list = []
    lq._render(folded, lines)
    return "\n".join(lines), off, dict(lq._where(at), **lq._made_on(tree))


def _switched_off(node: dict) -> list:
    """The branches the designer switched off by an AND with a 0, by the switch's name:
    they are not drawn, and the text should say so."""
    out = []
    children = node.get("children") or []
    if node.get("op") == "AND":
        for c in children:
            if c.get("type") == "const" and int(bool(c.get("val")) != bool(c.get("neg"))) == 0:
                rest = [str(o.get("label") or o.get("net")) for o in children if o is not c]
                out.append(f"{', '.join(rest)} -- off by {c.get('label') or 'a constant 0'}")
    for c in children:
        out += _switched_off(c)
    return list(dict.fromkeys(out))


def draw(text: str, words: list, landscape: bool, name: str) -> dict:
    from ui.claude_assistant import logic_diagram as ld
    _app()
    diagrams = ld.parse(text)
    if not diagrams:
        raise ValueError(
            "This is not an outline in logic_query's format: one node a line, two spaces of "
            "indent a level, 'AND  NAME', 'OR  NAME', 'NOT  a1', 'SR (priority=reset)  NAME', "
            "'cross-reference  NAME', 'source  NAME', 'operator button  NAME  [ON]', "
            "'COMPARE >=  NAME  [90 degC]', a timer at the end as '  (through DI (timer) 3s)'.")
    page = ld.Page.landscape() if landscape else ld.Page()
    folder = os.path.join(DATABRAIN_SCRATCH, "pages")
    os.makedirs(folder, exist_ok=True)
    stem = re.sub(r"[^A-Za-z0-9]+", "_", name).strip("_")[:40] or "logic"
    pictures, marked, wide = [], 0, False
    for diagram in diagrams:
        if words:
            marked += ld.touch(diagram, words)
        for part in ld.for_page(diagram, page):
            layout = ld.fit(part, page)
            cm = min(page.cm, layout.width / page.width * page.cm)
            wide = wide or layout.width > page.width * 1.12
            density = cm / 2.54 * DPI / layout.width
            image, w, h = ld.render(part, 1.0, density, page)
            per_metre = round(DPI / 0.0254)
            image.setDevicePixelRatio(1.0)
            image.setDotsPerMeterX(per_metre)
            image.setDotsPerMeterY(per_metre)
            data = ld.png_bytes(image)
            path = os.path.join(folder, "logic_%s_%s.png" % (
                stem, hashlib.sha1(data).hexdigest()[:8]))
            with open(path, "wb") as f:
                f.write(data)
            pictures.append({"image": path, "title": part.caption(),
                             "width_cm": round(cm, 1), "height_cm": round(cm * h / w, 1)})
    out = {"pictures": pictures}
    if words:
        out["inputs_in_red"] = marked
        if not marked:
            out["warning"] = "No input holds any of the words to mark."
    if wide:
        out["small_print"] = "Wider than the page, so its print is small: " + (
            "ask for fewer inputs." if landscape else "use --landscape or fewer inputs.")
    return out


def main() -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    args = sys.argv[1:]
    try:
        landscape = "--landscape" in args
        args = [a for a in args if a != "--landscape"]
        words: list = []
        if "--mark" in args:
            i = args.index("--mark")
            words = re.split(r"\s*;\s*", args[i + 1]) if i + 1 < len(args) else []
            del args[i:i + 2]
        if len(args) >= 2 and args[0] == "--outline":
            with open(args[1], encoding="utf-8-sig") as f:
                text = f.read()
            out = draw(text, words, landscape, os.path.splitext(os.path.basename(args[1]))[0])
        elif len(args) >= 2 and not args[0].startswith("--"):
            text, off, facts = signal_outline(args[0], args[1], args[2] if len(args) > 2 else None)
            out = dict(facts, **draw(text, words, landscape, facts["signal"]), outline=text)
            if off:
                out["not_drawn"] = off
        else:
            raise ValueError('Usage: logic_image.py "<dcs_folder>" "<signal|ref>" [inputs] '
                             '[--mark "a; b"] [--landscape]  |  --outline "<text file>"')
        out["marks"] = MARKS
        print(json.dumps(out, ensure_ascii=False, indent=2))
    except LookupError as e:                    # _resolve's own message, suggestions and all
        msg = str(e)
        print(msg if msg.startswith("{") else json.dumps({"error": msg}, ensure_ascii=False))
        sys.exit(1)
    except Exception as e:
        print(json.dumps({"error": "%s: %s" % (type(e).__name__, e)}, ensure_ascii=False))
        sys.exit(1)


if __name__ == "__main__":
    main()
