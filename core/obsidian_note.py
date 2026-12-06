"""
core/obsidian_note.py -- save a NotebookLM answer as a note in an Obsidian vault.

Qt-free: the NotebookLM tab calls it, and it can be exercised from a plain script.

The vault lives on Google Drive for desktop, whose drive letter is chosen per
machine (E: on one, G: by default, anything on the next). So the config keeps
the vault's path *without* its drive letter -- "My Drive\\Second brain\\Vault" --
and every save looks for the letter that holds it, trying the one found last
time first. A folder counts as the vault only if it holds `.obsidian`, which
keeps a same-named folder on another drive from being taken for it.

Notes follow the convention of the notes already in the vault's inbox:
`YYYYMMDD-HHMMSS-<ascii slug, at most 50 chars>.md`, frontmatter `id`, `type`,
`tags`, `created` (local time with its offset) and `source`, then a `# title`
of at most 80 characters. Headings are in Vietnamese because the vault's own
templates are. The file name carries the second it was saved, so two machines
saving at once on the same Drive never write the same file.

When the vault holds the library map (core/obsidian_map.py), a note also links
to the map notes of the notebooks that answered, the systems its KKS tags and
cited documents belong to, and the very line of each cited document, so the
backlinks of a map note are the questions asked about it. Only notes the map
has are linked; without a map the note is as before.
"""
import datetime
import json
import os
import re
import string
import sys
import unicodedata

from core import doc_naming, kks
from core.obsidian_map import MAP_FOLDER, block_id, map_names

DEFAULT_FOLDER = "00-Inbox"
NOTE_TYPE = "hoi-dap"
SOURCE = "notebooklm"
SLUG_LIMIT = 50
TITLE_LIMIT = 80
DOC_LINKS = 20          # a passage quoting a part's table of contents names dozens


# ── Config ──────────────────────────────────────────────────────────

def _config_path() -> str:
    from paths import OBSIDIAN_CONFIG
    return OBSIDIAN_CONFIG


def load_config() -> dict:
    """{"vault": <path without its drive letter>, "folder": ..., "drive": "E:"}; {} if unset."""
    try:
        with open(_config_path(), encoding="utf-8") as fh:
            cfg = json.load(fh)
        return cfg if isinstance(cfg, dict) else {}
    except (OSError, ValueError):
        return {}


def save_config(cfg: dict) -> None:
    """Atomic write: a crash mid-save leaves the old file, never half of one."""
    path = _config_path()
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, ensure_ascii=False, indent=2)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


# ── Finding the vault on this machine ───────────────────────────────

def is_vault(folder: str) -> bool:
    return os.path.isdir(os.path.join(folder, ".obsidian"))


def without_drive(folder: str) -> str:
    """`E:\\My Drive\\X` -> `My Drive\\X`. A UNC path has no letter to drop and stays whole."""
    drive, rest = os.path.splitdrive(os.path.abspath(folder))
    if re.fullmatch(r"[A-Za-z]:", drive):
        return rest.lstrip("\\/")
    return os.path.abspath(folder)


def _drive_letters() -> list:
    """Mounted letters, local ones first: a disconnected network drive can stall
    a lookup for seconds, so those are tried only after the rest."""
    if sys.platform != "win32":
        return []
    import ctypes
    k32 = ctypes.windll.kernel32
    mask = k32.GetLogicalDrives()
    letters = [f"{c}:" for i, c in enumerate(string.ascii_uppercase) if mask >> i & 1]
    DRIVE_NO_ROOT, DRIVE_REMOTE = 1, 4
    kinds = {d: k32.GetDriveTypeW(d + "\\") for d in letters}
    local = [d for d in letters if kinds[d] not in (DRIVE_NO_ROOT, DRIVE_REMOTE)]
    remote = [d for d in letters if kinds[d] == DRIVE_REMOTE]
    return local + remote


def find_vault(cfg: dict):
    """(vault folder on this machine, drive letter) or (None, "") when no drive holds it."""
    rel = (cfg or {}).get("vault", "")
    if not rel:
        return None, ""
    drive, _ = os.path.splitdrive(rel)
    if drive:                                  # a UNC path, kept whole
        return (rel, "") if is_vault(rel) else (None, "")
    hint = (cfg.get("drive") or "").upper()
    order = _drive_letters()
    if hint in order:
        order.remove(hint)
        order.insert(0, hint)
    for d in order:
        folder = os.path.join(d + "\\", rel)
        if is_vault(folder):
            return folder, d
    return None, ""


# ── The note ────────────────────────────────────────────────────────

def slugify(text: str, limit: int = SLUG_LIMIT) -> str:
    """ASCII, lower case, dash-separated: "Bơm cấp đóng van" -> "bom-cap-dong-van"."""
    text = text.replace("đ", "d").replace("Đ", "D")
    text = unicodedata.normalize("NFD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return text[:limit].strip("-") or "notebooklm"


def _title(text: str) -> str:
    line = " ".join(text.split())
    return line if len(line) <= TITLE_LIMIT else line[:TITLE_LIMIT].rstrip() + "…"


def _yaml_list(items) -> str:
    return "[" + ", ".join(json.dumps(i, ensure_ascii=False) for i in items) + "]"


def tags_in(*texts) -> list:
    """Every KKS tag in the texts, in the form DB Search stores, first seen first."""
    seen = []
    for t in texts:
        for m in kks.KKS_RE.finditer(t or ""):
            tag = kks.norm(m.group(0))
            if tag not in seen:
                seen.append(tag)
    return seen


def _quote(text: str) -> str:
    return "\n".join("> " + line if line.strip() else ">" for line in text.strip().splitlines())


def _tag_system(tag: str, systems: set) -> str:
    """The most specific map system a KKS tag falls under: 00GNA10AP001 -> GNA, else GN, else G."""
    m = re.match(r"\d{2}([A-Z]{1,3})", tag)
    letters = m.group(1) if m else ""
    for k in range(len(letters), 0, -1):
        if letters[:k] in systems:
            return letters[:k]
    return ""


def map_links(notebooks, texts, tags, known) -> list:
    """The Notebook / Hệ thống / Tài liệu lines: links to the map notes the vault has."""
    systems = (known or {}).get("systems") or set()
    books = [n for n in notebooks if n in ((known or {}).get("notebooks") or set())]
    docs, linked = [], []
    for text in texts:
        for doc in doc_naming.find_all(text):
            if len(docs) >= DOC_LINKS:
                break
            link = f"[[{doc.system}#^{block_id(doc.doc_id)}|{doc.doc_id}]]"
            if doc.system in systems and link not in docs:
                docs.append(link)
                if doc.system not in linked:
                    linked.append(doc.system)
    for tag in tags:
        code = _tag_system(tag, systems)
        if code and code not in linked:
            linked.append(code)
    out = []
    if books:
        out.append("Notebook: " + " · ".join(f"[[{n}]]" for n in books))
    if linked:
        out.append("Hệ thống: " + " · ".join(f"[[{c}]]" for c in linked))
    if docs:
        out.append("Tài liệu: " + " · ".join(docs))
    return out


def note_text(turn: dict, now: datetime.datetime, known: dict | None = None) -> str:
    """turn = {"question", "answer", "notebooks": [title], "citations": [{"text", "source", "notebook"?}]};
    known = map_names() of the vault, to link into its library map."""
    question = (turn.get("question") or "").strip()
    answer = (turn.get("answer") or "").strip()
    cites = turn.get("citations") or []
    notebooks = [n for n in (turn.get("notebooks") or []) if n]
    tags = tags_in(question, answer, *(c.get("text", "") for c in cites))
    links = map_links(notebooks, [answer] + [c.get("text", "") for c in cites], tags, known)

    out = [
        "---",
        f"id: {now:%Y%m%d-%H%M%S}",
        f"type: {NOTE_TYPE}",
        "tags: [notebooklm]",
        f"created: {now.isoformat(timespec='seconds')}",
        f"source: {SOURCE}",
        f"notebooks: {_yaml_list(notebooks)}",
        f"kks: {_yaml_list(tags)}",
        "---",
        f"# {_title(question)}",
        "",
    ]
    if _title(question) != " ".join(question.split()):     # the title cut it short
        out += ["## Câu hỏi", "", question, ""]
    out += [
        "## Trả lời",
        "",
        answer,
        "",
    ]
    if links:
        out += links
    if tags:
        out.append("KKS: " + " · ".join(f"[[{t}]]" for t in tags))
    if links or tags:
        out.append("")
    if cites:
        out += ["## Nguồn", ""]
        for i, c in enumerate(cites, 1):
            where = " · ".join(x for x in (c.get("notebook", ""), c.get("source", "")) if x)
            out += [f"**[{i}]** {where}".rstrip(), _quote(c.get("text", "")), ""]
    elif notebooks:
        out += ["## Nguồn", "", "NotebookLM: " + ", ".join(notebooks), ""]
    return "\n".join(out).rstrip() + "\n"


def save_note(turn: dict, vault: str, folder: str = DEFAULT_FOLDER, now=None,
              map_folder: str = MAP_FOLDER) -> str:
    """Write the note into <vault>/<folder>/ and return its path."""
    now = now or datetime.datetime.now().astimezone()
    target = os.path.join(vault, folder) if folder else vault
    os.makedirs(target, exist_ok=True)
    stem = f"{now:%Y%m%d-%H%M%S}-{slugify(turn.get('question', ''))}"
    text = note_text(turn, now, map_names(vault, map_folder))
    # "x" creates the file or fails, so a note never lands on top of another.
    # No temp-and-rename: Drive would upload the temp file to the other machines.
    for n in range(1, 100):
        path = os.path.join(target, f"{stem}.md" if n == 1 else f"{stem}-{n}.md")
        try:
            with open(path, "x", encoding="utf-8", newline="\n") as fh:
                fh.write(text)
            return path
        except FileExistsError:
            continue
    raise OSError(f"no free note name for {stem} in {target}")


def obsidian_installed() -> bool:
    """Whether this machine opens obsidian:// links (the installer registers it)."""
    if sys.platform != "win32":
        return False
    import winreg
    try:
        winreg.CloseKey(winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, "obsidian"))
        return True
    except OSError:
        return False


def obsidian_uri(vault: str, note_path: str) -> str:
    """obsidian://open for the note, by vault name, so it needs no drive letter either."""
    from urllib.parse import quote
    rel = os.path.relpath(note_path, vault).replace("\\", "/")
    return f"obsidian://open?vault={quote(os.path.basename(vault))}&file={quote(rel)}"
