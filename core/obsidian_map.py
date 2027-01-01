"""
core/obsidian_map.py -- the NotebookLM library as a map of Obsidian notes.

    python -m core.obsidian_map <export folder> <vault> [--folder 40-Sources/VP1] [--pdf-root <dir>]

The library is exported to Markdown one folder per notebook: a guide,
NN_<Slug>_00_Guide.md, and the parts NN_<Slug>_KK.md. Inside a part every
document opens with a header:

    # VP1-C-L3-R-GA-24011 Rev AB0 — Process System Description for Service Water System

    - System: GA · Discipline: R · Lot: L3 · Pages: 13
    - Folder: Lot 3 AB DWG\\A3-12_R_Process\\A3-12-4_GA
    - Original file: VP1-C-L3-R-GA-24011-AB0 Process System Description for ....pdf

Only those headers and the guides are read, never the page text: the text stays
in NotebookLM and DB Search, and the vault, which Google Drive copies to every
machine, gets a few MB of map instead of the export's 800. Under <vault>/<folder>:

    00 Thư viện NotebookLM.md   the notebooks, and the latest questions asked
    Notebooks/<title>.md        per notebook: what it holds, its systems, and its
                                documents that carry no system code
    Systems/<code>.md           per system code: its documents by discipline, the
                                notebooks holding each, a link to the PDF

Every document line of a system note ends in a block id, block_id(<number>), so
an answer saved by the NotebookLM tab that names VP1-C-L3-R-GA-24011 links to
that line: [[GA#^vp1-c-l3-r-ga-24011|VP1-C-L3-R-GA-24011]] (core/obsidian_note.py).
The backlinks of a system or a notebook note are then the questions asked about it.

Drive uploads every write to the other machines, so a note is written only when
its text changed, and it is dated by the export, not by the run. Whatever a user
writes below the KEEP line survives the next run. A note of the same name that
this module did not write is never touched, and the notes of systems gone from
the export are reported, not deleted.
"""
import argparse
import collections
import io
import json
import os
import re
import sqlite3
import sys
from urllib.parse import quote

from core import doc_naming

MAP_FOLDER = "40-Sources/VP1"
SYSTEMS = "Systems"
NOTEBOOKS = "Notebooks"
INDEX = "00 Thư viện NotebookLM"
MARK = "notebooklm-map"                      # the `source:` of every note written here
KEEP = "%% ✎ Ghi chú riêng: viết dưới dòng này, cập nhật bản đồ không ghi đè phần dưới %%"
GUIDE_SUFFIX = "_00_Guide.md"


# ── Shared with core/obsidian_note.py ───────────────────────────────

def block_id(doc_number: str) -> str:
    """Obsidian block id of a document's line: lower-case letters, digits and dashes."""
    return re.sub(r"[^a-z0-9]+", "-", doc_number.lower()).strip("-")


def map_names(vault: str, folder: str = MAP_FOLDER) -> dict:
    """{"systems": {...}, "notebooks": {...}}: the map notes the vault has; empty sets without a map."""
    base = os.path.normpath(os.path.join(vault, folder))
    out = {}
    for key, sub in (("systems", SYSTEMS), ("notebooks", NOTEBOOKS)):
        try:
            out[key] = {n[:-3] for n in os.listdir(os.path.join(base, sub)) if n.endswith(".md")}
        except OSError:
            out[key] = set()
    return out


# ── Reading the export ──────────────────────────────────────────────

def read_guide(path: str) -> dict:
    g = dict(title="", scope="", total=0, own=0, copies=0, codes="", keywords="")
    with io.open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.rstrip("\n")
            if line.startswith("# ") and not g["title"]:
                g["title"] = line[2:].split(" — guide", 1)[0].strip()
            elif line.startswith("This notebook holds ") and not g["scope"]:
                g["scope"] = line[len("This notebook holds "):].rstrip(".")
            elif line.startswith("- Documents: "):
                m = re.match(r"- Documents: (\d+) \((\d+) belong here, (\d+) are copies", line)
                if m:
                    g["total"], g["own"], g["copies"] = map(int, m.groups())
            elif line.startswith("- KKS system codes covered: "):
                g["codes"] = line.split(": ", 1)[1]
            elif line.startswith("- Words people use"):
                g["keywords"] = line.split(": ", 1)[1]
            elif line.startswith("## "):
                break
    return g


def _new_doc(heading: str) -> dict:
    label, _, title = heading.partition(" — ")
    number, _, rev = label.partition(" Rev ")
    return dict(label=label.strip(), number=number.strip(), rev=rev.strip(), title=title.strip(),
                system="", tagged=False, disc="", lot="", pages=0, folder="", file="", tags=0)


def _read_fact(doc: dict, line: str) -> None:
    if line.startswith("- Folder: "):
        doc["folder"] = line[len("- Folder: "):].strip()
    elif line.startswith("- Original file: "):
        doc["file"] = line[len("- Original file: "):].strip()
    elif line.startswith("- KKS tags in this document ("):
        m = re.match(r"- KKS tags in this document \((\d+)\)", line)
        doc["tags"] = int(m.group(1)) if m else 0
    elif "Pages: " in line and not doc["pages"]:
        for part in line[2:].split(" · "):
            key, _, value = part.partition(": ")
            if key == "System":
                doc["system"] = value.split(" (", 1)[0].strip().upper()
                doc["tagged"] = "(from the KKS" in value
            elif key == "Discipline":
                doc["disc"] = value.strip().upper()
            elif key == "Lot":
                doc["lot"] = value.strip()
            elif key == "Pages":
                doc["pages"] = int(value) if value.strip().isdigit() else 0


def read_part(path: str, notebook: str):
    """The document headers of one part, in order. A heading counts only when the
    facts line that every header carries (… · Pages: N) follows it."""
    part_head = f"# {notebook} — part "
    pending, doc = None, None
    with io.open(path, encoding="utf-8") as fh:
        for raw in fh:
            line = raw.rstrip("\n")
            if doc is not None:
                if line.startswith("- "):
                    _read_fact(doc, line)
                    continue
                yield doc
                doc = None
            if pending is not None:
                if not line.strip():
                    continue
                if line.startswith("- ") and "Pages: " in line:
                    doc = _new_doc(pending)
                    _read_fact(doc, line)
                    pending = None
                    continue
                pending = None
            if (line.startswith("# ") and not line.startswith(part_head)
                    and not line.endswith("(continued)")):
                pending = line[2:]
    if doc is not None:
        yield doc


def read_export(folder: str):
    """(notebooks: [guide dict + "docs": [doc keys]], docs: {key: doc}) in notebook order."""
    notebooks, docs = [], {}
    for sub in sorted(os.listdir(folder)):
        path = os.path.join(folder, sub)
        if not os.path.isdir(path):
            continue
        names = sorted(os.listdir(path))
        guides = [n for n in names if n.endswith(GUIDE_SUFFIX)]
        if not guides:
            continue
        g = read_guide(os.path.join(path, guides[0]))
        g["title"] = g["title"] or sub
        g["docs"] = []
        for name in names:
            if not name.endswith(".md") or name.endswith(GUIDE_SUFFIX):
                continue
            for d in read_part(os.path.join(path, name), g["title"]):
                key = (d["folder"], d["file"]) if d["file"] else (d["label"], "")
                if key not in docs:
                    d["notebooks"] = []
                    parsed = doc_naming.parse(d["file"] or d["number"])
                    d["doc_id"] = parsed.doc_id if parsed else d["number"]
                    d["parsed_system"] = parsed.system if parsed else ""
                    docs[key] = d
                d = docs[key]
                if g["title"] not in d["notebooks"]:
                    d["notebooks"].append(g["title"])
                if key not in g["docs"]:
                    g["docs"].append(key)
        notebooks.append(g)
    return notebooks, docs


# ── Writing the notes ───────────────────────────────────────────────

_MD_SPECIAL = re.compile(r"([\\`*_\[\]#|<>^%$=~])")


def _md(text: str) -> str:
    """Plain text that Obsidian shows as written: no link, tag, comment or formula."""
    return _MD_SPECIAL.sub(r"\\\1", text)


def _yaml_list(items) -> str:
    return "[" + ", ".join(json.dumps(i, ensure_ascii=False) for i in items) + "]"


def _natural(text: str):
    return [int(p) if p.isdigit() else p.lower() for p in re.split(r"(\d+)", text)]


def _short(notebook: str) -> str:
    """"07 Water & Wastewater Treatment" -> "07", the label of a link to it."""
    return notebook.split(" ", 1)[0]


def _file_url(path: str) -> str:
    return "file:///" + quote(path.replace("\\", "/"), safe="/:")


_NAMED = (
    re.compile(r"system description (?:for|of)\s+(?:the\s+)?(.+)", re.IGNORECASE),
    re.compile(r"philosophy (?:for|of)\s+(?:the\s+)?(.+)", re.IGNORECASE),
    re.compile(r"\bP\s*&\s*ID\s+(?:for\s+|of\s+)?(?:the\s+)?(.+)", re.IGNORECASE),
)


# GEN is the code of documents covering several systems, whose titles name any of them.
FIXED_NAMES = {"GEN": "General: documents of several systems"}
_GENERIC = {"whole", "system", "systems", "general", "overall", "the", "for", "of", "and", "&"}


def _tidy_name(text: str) -> str:
    """"Bottom Ash Handling System (IHI Portion)" -> "Bottom Ash Handling System"."""
    text = re.sub(r"\s+\d+\s+of\s+\d+\s*$", "", text, flags=re.IGNORECASE)
    while True:
        cut = re.sub(r"\s*\([^()]*\)\s*$", "", text)
        if cut == text:
            break
        text = cut
    return text.strip(" .,-–")


def _shared_tail(names: list) -> str:
    """The words every name ends with, if two or more: "Ash Pond Wastewater
    Treatment System" and "Power Block Wastewater Treatment System" share three."""
    split = [n.split() for n in names]
    k = 0
    while all(len(w) > k for w in split) and len({w[-1 - k].lower() for w in split}) == 1:
        k += 1
    return " ".join(split[0][-k:]) if k >= 2 else ""


def system_name(code: str, docs) -> str:
    """A system's name as its own documents give it: the subject of its system
    description, else of its philosophy, else of its P&ID. Several documents that
    disagree give only the words they share; none at all, no name. Written as the
    title writes it."""
    if code in FIXED_NAMES:
        return FIXED_NAMES[code]
    ordered = sorted(docs, key=lambda d: _natural(d["number"]))
    for rx in _NAMED:
        found = []
        for d in ordered:
            m = rx.search(d["title"])
            name = _tidy_name(m.group(1)) if m else ""
            if not set(name.lower().split()) - _GENERIC:
                continue
            if name.lower() not in (f.lower() for f in found):
                found.append(name)
        if len(found) == 1:
            return found[0][:80]
        if found and _shared_tail(found):
            return _shared_tail(found)[:80]
    return ""


def _doc_line(d: dict, block: str = "", others_only_of: str = "") -> str:
    head = f"**{_md(d['label'])}**" + (f" — {_md(d['title'])}" if d["title"] else "")
    meta = [f"{d['pages']} tr."] if d["pages"] else []
    meta += [f"[[{n}|{_short(n)}]]" for n in d["notebooks"] if n != others_only_of]
    if d.get("pdf"):
        meta.append(f"[PDF]({d['pdf']})")
    line = "- " + head + (" · " + " · ".join(meta) if meta else "")
    return line + (f" ^{block}" if block else "")


def _asked() -> list:
    return ["## Câu hỏi đã hỏi", "",
            "```dataview",
            'LIST FROM [[]] WHERE type = "hoi-dap" SORT created DESC',
            "```"]


def system_note(code: str, docs: list, name: str, date: str) -> str:
    notebooks = sorted({n for d in docs for n in d["notebooks"]}, key=_natural)
    out = ["---", "type: he-thong", "tags: [notebooklm]", f"system: {json.dumps(code)}"]
    if name:
        out.append(f"aliases: {_yaml_list([name])}")
    out += [f"documents: {len(docs)}", f"notebooks: {_yaml_list(notebooks)}",
            f"updated: {date}", f"source: {MARK}", "---",
            f"# {code}" + (f" — {_md(name)}" if name else ""), "",
            f"{len(docs)} tài liệu, trong " + " · ".join(f"[[{n}]]" for n in notebooks), ""]
    by_disc = collections.defaultdict(list)
    for d in docs:
        by_disc[d["disc"]].append(d)
    used = set()
    for disc in sorted(by_disc, key=lambda k: (k == "", k)):
        group = sorted(by_disc[disc], key=lambda d: _natural(d["number"]))
        label = doc_naming.DISCIPLINES.get(disc, "")
        title = f"{disc} — {label}" if disc and label else (disc or "Không rõ bộ môn")
        out += [f"## {title} ({len(group)})", ""]
        for d in group:
            block, n = block_id(d["doc_id"]), 2
            while block in used:
                block, n = f"{block_id(d['doc_id'])}-{n}", n + 1
            used.add(block)
            out.append(_doc_line(d, block))
        out.append("")
    return "\n".join(out + _asked()) + "\n"


def notebook_note(g: dict, docs: list, names: dict, date: str) -> str:
    systems = collections.Counter(code for d in docs for code in d["systems"])
    loose = sorted((d for d in docs if not d["systems"]), key=lambda d: _natural(d["label"]))
    out = ["---", "type: notebook", "tags: [notebooklm]", f"notebook: {json.dumps(g['title'], ensure_ascii=False)}",
           f"documents: {len(docs)}", f"systems: {len(systems)}", f"updated: {date}", f"source: {MARK}", "---",
           f"# {g['title']}", ""]
    if g["scope"]:
        out += [f"Phạm vi: {_md(g['scope'])}.", ""]
    if g["total"]:
        out.append(f"- Tài liệu: {g['total']} ({g['own']} của notebook này, "
                   f"{g['copies']} bản sao của tài liệu thuộc notebook khác)")
    if g["codes"]:
        out.append(f"- Mã KKS: {_md(g['codes'])}")
    if g["keywords"]:
        out.append(f"- Từ khoá khi hỏi: {_md(g['keywords'])}")
    out += ["", f"## Hệ thống ({len(systems)})", ""]
    for code, n in sorted(systems.items(), key=lambda kv: (-kv[1], kv[0])):
        name = names.get(code, "")
        out.append(f"- [[{code}]]" + (f" — {_md(name)}" if name else "") + f" · {n} tài liệu")
    if loose:
        out += ["", f"## Tài liệu không có mã hệ thống ({len(loose)})", ""]
        out += [_doc_line(d, others_only_of=g["title"]) for d in loose]
    out.append("")
    return "\n".join(out + _asked()) + "\n"


def index_note(notebooks: list, docs: dict, n_systems: int, date: str, folder: str) -> str:
    out = ["---", "type: ban-do", "tags: [notebooklm]", f"updated: {date}", f"source: {MARK}", "---",
           "# Thư viện NotebookLM", "",
           f"Bản đồ {len(notebooks)} notebook, theo bản xuất ngày {date}: {len(docs):,} tài liệu, "
           f"{n_systems} hệ thống. Mỗi notebook là một ghi chú trong `{folder}/{NOTEBOOKS}`, mỗi hệ thống "
           f"một ghi chú trong `{folder}/{SYSTEMS}` liệt kê tài liệu của nó kèm liên kết mở PDF.", "",
           "Câu trả lời lưu bằng “Save to Obsidian” của tab NotebookLM liên kết tới notebook, hệ thống "
           "và tài liệu nó nhắc tới, nên Backlinks và mục \"Câu hỏi đã hỏi\" của mỗi ghi chú là mọi câu "
           "đã hỏi về nó.", "",
           "| Notebook | Tài liệu | Hệ thống |", "|---|---:|---:|"]
    for g in notebooks:
        n_sys = len({code for k in g["docs"] for code in docs[k]["systems"]})
        out.append(f"| [[{g['title']}]] | {len(g['docs'])} | {n_sys} |")
    out += ["", "## Câu hỏi gần đây", "",
            "```dataview",
            'TABLE WITHOUT ID file.link AS "Câu hỏi", notebooks AS "Notebook", created AS "Ngày"',
            'WHERE type = "hoi-dap"',
            "SORT created DESC",
            "LIMIT 30",
            "```"]
    return "\n".join(out) + "\n"


def _is_ours(text: str) -> bool:
    return text.startswith("---") and f"\nsource: {MARK}\n" in text.split("\n---", 1)[0] + "\n"


def write_note(path: str, text: str, report: dict) -> None:
    """Write the note if its text changed, keeping what the user wrote below KEEP."""
    try:
        with io.open(path, encoding="utf-8", newline="") as fh:
            old = fh.read()
    except FileNotFoundError:
        old = None
    if old is not None and not _is_ours(old):
        report["foreign"].append(path)
        return
    tail = old.split(KEEP, 1)[1] if old and KEEP in old else ""
    new = text.rstrip("\n") + "\n\n" + KEEP + (tail if tail.strip() else "\n")
    if new == old:
        report["unchanged"] += 1
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    # Straight into place, no temp file: Drive would upload the temp file too.
    with io.open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(new)
    report["written"] += 1


def _pdf_root(export: str) -> str:
    """The folder Create DB read the PDFs from: BASE_PATH of the exported database."""
    try:
        with io.open(os.path.join(export, "export_report.json"), encoding="utf-8") as fh:
            db = json.load(fh)["database"]
        conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        try:
            row = conn.execute("SELECT path FROM files WHERE name='BASE_PATH'").fetchone()
        finally:
            conn.close()
        return row[0] if row and row[0] else ""
    except (OSError, ValueError, KeyError, sqlite3.Error):
        return ""


def _export_date(export: str) -> str:
    try:
        with io.open(os.path.join(export, "export_report.json"), encoding="utf-8") as fh:
            return json.load(fh)["exported"]
    except (OSError, ValueError, KeyError):
        import datetime
        return datetime.date.today().isoformat()


def build(export: str, vault: str, folder: str = MAP_FOLDER, pdf_root: str | None = None) -> dict:
    notebooks, docs = read_export(export)
    date = _export_date(export)
    pdf_root = _pdf_root(export) if pdf_root is None else pdf_root
    report = dict(notebooks=len(notebooks), documents=len(docs), written=0, unchanged=0, foreign=[],
                  stale=[], pdf_found=0, pdf_missing=0, in_two_systems=0, named=0)
    for d in docs.values():
        d["pdf"] = ""
        if pdf_root and d["file"]:
            path = os.path.normpath(os.path.join(pdf_root, d["folder"], d["file"]))
            if os.path.isfile(path):
                d["pdf"] = _file_url(path)
                report["pdf_found"] += 1
            else:
                report["pdf_missing"] += 1
        # The system the export filed it under, and the one its number states:
        # an answer's link is built from the number, so the line must be there
        # too, while the export's (often from the KKS tags) is the finer one.
        d["systems"] = list(dict.fromkeys(c for c in (d["system"], d["parsed_system"]) if c))
        report["in_two_systems"] += len(d["systems"]) > 1

    by_system = collections.defaultdict(list)
    for d in docs.values():
        for code in d["systems"]:
            by_system[code].append(d)
    names = {code: system_name(code, ds) for code, ds in by_system.items()}
    report["systems"] = len(by_system)
    report["named"] = sum(1 for n in names.values() if n)

    base = os.path.normpath(os.path.join(vault, folder))
    for code, ds in by_system.items():
        write_note(os.path.join(base, SYSTEMS, f"{code}.md"), system_note(code, ds, names[code], date), report)
    for g in notebooks:
        write_note(os.path.join(base, NOTEBOOKS, f"{g['title']}.md"),
                   notebook_note(g, [docs[k] for k in g["docs"]], names, date), report)
    write_note(os.path.join(base, f"{INDEX}.md"),
               index_note(notebooks, docs, len(by_system), date, folder), report)

    sys_dir = os.path.join(base, SYSTEMS)
    for name in sorted(os.listdir(sys_dir)) if os.path.isdir(sys_dir) else []:
        if name.endswith(".md") and name[:-3] not in by_system:
            with io.open(os.path.join(sys_dir, name), encoding="utf-8") as fh:
                if _is_ours(fh.read()):
                    report["stale"].append(name)
    report["folder"] = base
    return report


def main(argv=None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Write the NotebookLM library map into an Obsidian vault.")
    ap.add_argument("export", help="the export folder: one sub-folder per notebook")
    ap.add_argument("vault", help="the vault folder (or any folder, for a preview)")
    ap.add_argument("--folder", default=MAP_FOLDER, help=f"folder inside the vault (default {MAP_FOLDER})")
    ap.add_argument("--pdf-root", default=None,
                    help="folder the PDFs are under (default: BASE_PATH of the exported database)")
    args = ap.parse_args(argv)
    report = build(args.export, args.vault, args.folder, args.pdf_root)
    print(json.dumps(report, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
