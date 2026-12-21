"""ui/claude_assistant/widget.py — Chat UI dùng claude_agent_sdk (Claude Code session)."""
from __future__ import annotations

import glob
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from collections import Counter
from contextlib import closing
from datetime import date, datetime
from typing import NamedTuple

import paths

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QSplitter,
    QPushButton, QToolButton, QLabel, QLineEdit, QTextEdit, QFileDialog,
    QDialog, QMessageBox, QSizePolicy, QTextBrowser, QApplication,
)
from PySide6.QtCore import Qt, QEvent, QRectF, QSize, QTimer, QThread, QUrl, Signal
from PySide6.QtGui import (
    QDesktopServices, QFont, QFontMetrics, QIcon, QPainter, QPixmap, QTextCursor,
)

from ui.claude_assistant.agent import make_options
from ui.claude_assistant.cli_locator import INSTALL_HINT, find_claude_cli
from ui.claude_assistant.worker import AgentWorker
from ui.claude_assistant.animations import PulsingOrb
from ui.claude_assistant.diagnosis_panel import DiagnosisPanel
from ui.claude_assistant.neural_orb_widget import (
    _CANVAS_H, _CANVAS_W, NeuralOrbWidget,
)
from ui.claude_assistant.orb_controls import OrbControls
from ui.claude_assistant.sources_panel import CitedSource, CitedSourcesPanel
from ui.claude_assistant.history_popup import HistoryPopup, turn_icon_and_text
from ui.claude_assistant import (attachments, chat_render, copilot, form_fill,
                                 history, trend_import, web_research)
from ui.claude_assistant.create_file_dialog import CreateFileDialog
from ui.claude_assistant import logic_diagram

def _load_saved_paths() -> dict:
    """Đọc các đường dẫn đã lưu, bỏ đường dẫn không còn tồn tại."""
    try:
        with open(paths.CLAUDE_DB_FILE, "r", encoding="utf-8") as f:
            saved = json.load(f) or {}
    except Exception:
        return {}
    return {k: v for k, v in saved.items() if v and os.path.exists(v)}


def _save_path(key: str, path: str):
    """Lưu MỘT đường dẫn, giữ nguyên các key khác trong file.

    Ghi đè cả file sẽ làm mất đường dẫn kia: hai ô chọn dùng chung một file.
    """
    try:
        with open(paths.CLAUDE_DB_FILE, "r", encoding="utf-8") as f:
            saved = json.load(f) or {}
    except Exception:
        saved = {}
    saved[key] = path
    try:
        with open(paths.CLAUDE_DB_FILE, "w", encoding="utf-8") as f:
            json.dump(saved, f, ensure_ascii=False, indent=2)
    except Exception:
        pass

_STOPWORDS = {
    "là", "gì", "vậy", "của", "và", "với", "có", "không", "trong",
    "tên", "hãy", "cho", "từ", "về", "này", "đó", "đây", "thì",
    "được", "bị", "những", "các", "một", "hay", "hoặc", "nào",
    "tôi", "bạn", "mình", "cho", "muốn", "cần", "biết", "nói",
    "the", "and", "for", "that", "this", "with", "are", "was",
}


def _extract_keywords(msg: str) -> list[str]:
    """Lấy các từ khóa có nghĩa từ câu hỏi (bỏ stopword, từ ngắn)."""
    words = msg.replace("?", " ").replace(",", " ").split()
    return [w for w in words if len(w) >= 3 and w.lower() not in _STOPWORDS]


# A document code is an uppercase token of at least three hyphenated segments
# (VP1-C-L3-G-HNC-50056, ABC-M-2201-001). Kept plant-agnostic on purpose: the DB
# decides whether a candidate is a real document, so the pattern only has to be
# generous enough never to miss a citation, not strict enough to prove one.
_DOC_CODE_RE = re.compile(r"\b([A-Z][A-Z0-9]{1,9}(?:-[A-Z0-9][A-Z0-9.]{0,9}){2,})\b")

# A citation resolves to one document plus its revisions -- measured across 400
# real codes: median 1 file, max 6. A code matching far more than that is too
# generic to be a citation, so it is dropped instead of lighting a whole region
# as though the answer had rested on all of it.
_MAX_PATHS_PER_CITATION = 25

# Workspace splitter columns: modes | orb | chat | diagnosis.
#
# The orb column is pinned to the same width in every state, diagnosis included.
# NeuralOrbWidget draws at min(w/620, h/560), and _OrbColumn hands it a box of
# exactly that aspect, so the width term is what the orb ends up drawn at: this
# number IS the orb's size. Letting another panel take width from this column
# resizes the orb, so width is taken from the chat column instead.
#
# The mode column is the width of proposal E's left rail, which is what makes
# its two-column grid of modes fit: 236 less the 14px side padding leaves 208
# for two 100px tiles and the 7px between them. At the 168 it used to be, a
# label like "Make Report" -- 66px at 11px type -- had no room beside its
# neighbour, which is why the modes used to run one per row.
_MODES_COL_W = 236
# It can still be dragged narrower than that, but not past the point where a
# tile stops holding its label: "Make Report" is 66px at 11px type, a tile pads
# it by 3px a side, and the column adds a 7px gutter and 14px margins.
_MODES_COL_MIN_W = 2 * (66 + 6) + 7 + 28
_ORB_COL_W = 450
_CHAT_COL_W = 600
# Chat and diagnosis split what is left when the diagnosis column is open.
_CHAT_COL_W_DIAG = 340
_DIAG_COL_W = 400

# The orb's own drawing aspect, taken from its canvas so the two cannot drift.
_ORB_ASPECT = _CANVAS_H / _CANVAS_W

# Column width less its 14px side margins and the DB label's own 8px padding
# and 1px border.
_DB_NAME_W = _MODES_COL_W - 48

# (icon, label, input prefix, orb state, mode) for the mode column.
_ACTIONS = [
    ("🔍", "Find Docs",   "Find in document DB about: ",    1, "chat"),
    ("📝", "Make Report", "Create operation report about: ", 3, "chat"),
    ("🔬", "Diagnose",    "",                                2, "diagnose"),
    ("💬", "Ask",         "",                                0, "chat"),
    # 📇 rather than the 🪪 this used to carry: Segoe UI Emoji has no glyph for
    # 🪪, so it drew as an empty box. This is also the icon proposal E gives it.
    ("📇", "Quick Card",  "",                                1, "quickcard"),
    ("🔧", "Work Pack",   "",                                1, "workpackage"),
    # Beside Work Pack, the other mode that ends in a file: this one in a form
    # of the user's own (form_fill.py), picked in a dialog of its own.
    ("📄", "Create File", "",                                1, "form"),
    # State 5 rather than the 2 this used to share with Diagnose: it is the warm
    # red->yellow one, and Trend Data was the mode with no look of its own.
    ("📈", "Trend Data",  "",                                5, "trend"),
    # The one mode that does not read this plant's documents at all: it answers
    # from the live web and has to show where each sentence came from. Last in
    # the list on purpose, so it sits apart from the modes that read the DB.
    ("🌐", "Web Ask",     "",                                1, "web"),
]

# What a mode button puts in front of the question. It is an instruction to
# Claude, not something to look for in the documents, so the orb's highlight
# takes it back off: searching for "Find in document DB about: X" asks the DB
# for files containing the word "Find", which is noise at best and, when every
# word has to match, drowns out X entirely.
_MODE_PREFIXES = tuple(sorted(
    (prefix for _icon, _label, prefix, _state, _mode in _ACTIONS if prefix),
    key=len, reverse=True,
))


def _strip_mode_prefix(msg: str) -> str:
    """The question a mode button asked, without the instruction it added."""
    for prefix in _MODE_PREFIXES:
        if msg.startswith(prefix):
            return msg[len(prefix):].strip()
    return msg


# (prefix, icon) of the buttons that put an instruction in front of a question,
# so the history list can show the icon in its place.
_PREFIX_ICONS = tuple((prefix, icon) for icon, _l, prefix, _s, _m in _ACTIONS if prefix)

# A panel mode ends its answer with a ```json``` block that the panel (or the
# .docx it renders) shows in full; the chat leaves that block out once it parses.
# Trend Data is a diagnosis with data attached, and its block is a diagnosis.
_PANEL_JSON = {
    "diagnose":    copilot.extract_diagnosis_json,
    "trend":       copilot.extract_diagnosis_json,
    "report":      copilot.extract_report_json,
    "quickcard":   copilot.extract_quickcard_json,
    "workpackage": copilot.extract_workpackage_json,
    "form":        form_fill.extract_spec,
}

# Saved turns that "Ask again" can repeat from the question alone. A report is
# built from a diagnosis and Trend Data from a pasted export, neither of which
# the question carries.
_REASKABLE = {"chat", "diagnose", "quickcard", "workpackage", "web"}

# Cited documents recorded with a saved answer. An answer citing more is a list,
# not a set of sources, and the first ones are the ones it leaned on.
_CITED_KEEP = 100


def _esc_html(text: str) -> str:
    return (str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


def _tool_line(name: str, args: dict) -> str:
    """One tool call as a line of text: the command, the URL or the query."""
    if name == "Bash":
        what = args.get("command", "")
    elif name == "WebFetch":
        what = args.get("url", "")
    elif name == "WebSearch":
        what = args.get("query", "")
    else:
        what = json.dumps(args, ensure_ascii=False)
    what = " ".join(str(what).split())
    return f"{name}: {what[:700]}{'…' if len(what) > 700 else ''}"

# Given the full width of the column and its own accent colour rather than a
# slot in the grid: it is the mode the tab opens in and the one every other mode
# falls back to when it finishes or is refused.
_PRIMARY_MODE = "Ask"

# Tile geometry, from proposal E: a 44px primary over a 2-column grid of 52px
# tiles with 7px between them.
_MODE_PRIMARY_H = 44
_MODE_TILE_H = 52
_MODE_GAP = 7
_MODE_ICON_PX = 15

# Light chrome, slate on white: white tiles on the #f1f5f9 rail, labels in
# slate-600, and the accent gradient for the primary. Hover borrows the
# primary's teal, so the tile the pointer is on reads as one step towards being
# the button that is always lit. Every label clears 4.5:1 on its own fill.
_MODE_STYLE = """
    QToolButton {
        background: #ffffff; color: #475569;
        border: 1px solid #e2e8f0; border-radius: 10px;
        font-size: 11px; padding: 0 3px;
    }
    QToolButton:hover   { background: #f0fdfa; border-color: #5eead4;
                          color: #0f766e; }
    QToolButton:pressed { background: #ccfbf1; }
"""

_PRIMARY_MODE_STYLE = """
    QPushButton {
        background: qlineargradient(x1: 0, y1: 0, x2: 0, y2: 1,
                                    stop: 0 #2ad0b8, stop: 1 #17a894);
        color: #05201c; border: none; border-radius: 10px;
        font-size: 14px; font-weight: 600;
    }
    QPushButton:hover   {
        background: qlineargradient(x1: 0, y1: 0, x2: 0, y2: 1,
                                    stop: 0 #43e0c8, stop: 1 #1cbda6);
    }
    QPushButton:pressed { background: #17a894; }
"""

_DB_BTN_STYLE = """
    QPushButton {
        background: #ffffff; color: #2563eb;
        border: 1px solid #cbd5e1; border-radius: 5px; font-size: 12px;
    }
    QPushButton:hover { background: #eff6ff; color: #1d4ed8;
                        border-color: #93c5fd; }
"""

_DB_BTN_CLEAR_STYLE = """
    QPushButton {
        background: #ffffff; color: #64748b;
        border: 1px solid #e2e8f0; border-radius: 5px; font-size: 12px;
    }
    QPushButton:hover { background: #fef2f2; color: #b91c1c;
                        border-color: #fecaca; }
"""


def _extract_doc_codes(text: str) -> list[str]:
    """Document codes cited in an answer, in first-mention order, deduplicated."""
    seen: dict[str, None] = {}
    for code in _DOC_CODE_RE.findall(text or ""):
        seen.setdefault(code, None)
    return list(seen)


def _build_doc_lookup(files: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """(UPPERCASE name, path) pairs for resolving cited codes to real files.

    Built from the file list the orb already loads, so selecting a DB costs no
    extra query. Matching on the file name rather than the doc_number column is
    deliberate: it keeps working on DBs that have no such column, and it still
    catches the ~3% of files whose name puts a sequence number or a note in
    front of the code."""
    return [(name.upper(), path) for name, path in files if name and path]


def _resolve_cited_sources(
    lookup: list[tuple[str, str]], codes: list[str]
) -> list[tuple[str, str]]:
    """(code, path) for the files whose name carries one of the cited codes.

    The code travels with the path so the orb markers and the cards under it are
    built from one traversal: two passes could disagree about which citations
    landed, and the panel would then be captioning dots that are not there.
    """
    resolved: list[tuple[str, str]] = []
    seen: set[str] = set()
    for code in codes:
        hits = [path for name, path in lookup if code in name]
        if not hits or len(hits) > _MAX_PATHS_PER_CITATION:
            continue
        for path in hits:
            if path not in seen:
                seen.add(path)
                resolved.append((code, path))
    return resolved


def _diagnosis_sources(data: dict) -> list[CitedSource]:
    """Evidence from every cause in tree order, one card per distinct quote.

    The same document is often cited by more than one cause; the quote is what
    makes an entry worth its own card, so that is what deduplicates.
    """
    out: list[CitedSource] = []
    seen: set[tuple[str, str]] = set()
    for cause in (data.get("causes") or []):
        for e in (cause.get("evidence") or []):
            code = str(e.get("doc_number") or "").strip()
            quote = str(e.get("quote") or "").strip()
            if not code or (code, quote) in seen:
                continue
            seen.add((code, quote))
            out.append(CitedSource(
                code=code,
                section=str(e.get("section") or "").strip(),
                quote=quote,
                verified=e.get("verified"),
            ))
    return out


# A word carrying no search value once it is on its own: FTS5 reads ":" as a
# column filter and the rest as operators, so a term containing one is a syntax
# error that takes the whole query down with it rather than just itself.
_FTS_PUNCT = ':"()*^-,.?!;'

# Words per LIKE scan. Each one is another substring pass over an 800MB content
# column, and past a handful the scan costs more than the extra precision buys.
_MAX_LIKE_WORDS = 6


def _fts_terms(keyword: str) -> list[str]:
    """The words of a search, cleaned of characters FTS5 reads as syntax."""
    return [w for w in (t.strip(_FTS_PUNCT) for t in keyword.split()) if w]


def _like_paths(cur, words: list[str], joiner: str, limit: int) -> list[str]:
    """Files whose name or content contains the words, all of them or any."""
    cond = f" {joiner} ".join(["(f.name LIKE ? OR f.content LIKE ?)"] * len(words))
    args: list = []
    for w in words:
        args += [f"%{w}%", f"%{w}%"]
    cur.execute(
        f"SELECT f.path FROM files f WHERE ({cond}) AND f.name != 'BASE_PATH' "
        f"LIMIT ?",
        (*args, limit),
    )
    return [r[0] for r in cur.fetchall() if r[0]]


def _query_search_paths(db_path: str, keyword: str, limit: int = 8000) -> list[str]:
    """Paths of every file matching the search, for lighting up the orb.

    The cap is deliberately high: the highlight has to show truthfully where
    hits sit across the whole document set, and a small cap would silently
    under-light entire regions of the orb.

    Two routes, because the DBs this opens are not all built alike. One carries
    chunks and an FTS index; the one in daily use is a single `files` table with
    no index at all, so on that one the FTS query raises and every search comes
    down to the LIKE below. That made the fallback the main path, and it was
    matching the whole question as one literal substring -- so anything longer
    than a phrase that appears verbatim in a document found nothing at all and
    the orb went dark. Matching word by word is what makes a real question
    answerable: all of the words first, and only if nothing holds all of them,
    any of them.
    """
    terms = _fts_terms(keyword)
    fts_query = " OR ".join(f"{w}*" for w in terms)
    try:
        with closing(sqlite3.connect(db_path)) as conn:
            cur = conn.cursor()
            try:
                if fts_query:
                    cur.execute(
                        """
                        SELECT DISTINCT f.path
                        FROM files f
                        WHERE f.id IN (
                            SELECT c.file_id FROM chunks c
                            WHERE c.id IN (
                                SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH ?
                            )
                        )
                          AND f.name != 'BASE_PATH'
                        LIMIT ?
                        """,
                        (fts_query, limit),
                    )
                    rows = cur.fetchall()
                    if rows:
                        return [r[0] for r in rows if r[0]]
            except Exception:
                pass

            words = terms[:_MAX_LIKE_WORDS] or [keyword.strip()]
            # Narrow first. A file holding every word of the question is what
            # was asked for; widening to any of them is the consolation prize,
            # and offering it first would light half the orb on the strength of
            # one common word.
            return (_like_paths(cur, words, "AND", limit)
                    or _like_paths(cur, words, "OR", limit))
    except Exception:
        return []


class _HighlightWorker(QThread):
    """Runs _query_search_paths off the UI thread.

    On the real DB this query takes up to ~0.5s, which would stall the window
    at the exact moment the user hits Enter.
    """

    found = Signal(list)

    def __init__(self, db_path: str, keyword: str, parent=None):
        super().__init__(parent)
        self._db_path = db_path
        self._keyword = keyword

    def run(self) -> None:
        self.found.emit(_query_search_paths(self._db_path, self._keyword))


class _DbSnapshot(NamedTuple):
    """Everything the orb needs from a DB, read in a single pass.

    `error` is the whole point of this type: an unreadable DB and an empty one
    both yield zero documents, but they must not look alike in the UI. Without
    the distinction a wrong or corrupt file reports itself as loaded while the
    orb falls back to its full-density decorative layout -- so the app appears
    to hold more data than a real DB does, and the user has no way to tell.
    """

    total_docs: int
    files: list[tuple[str, str]]
    base_path: str
    error: str  # "" when the DB was read successfully


def _read_db_snapshot(db_path: str, safety_cap: int = 50000) -> _DbSnapshot:
    """Read document count, file list and BASE_PATH over one connection.

    Every file is fetched (not sampled) so the orb can assign all of them to
    neurons -- grouping several files per neuron when there are more files than
    neurons -- and none get dropped. safety_cap only guards against an
    unexpectedly huge DB.
    """
    try:
        with closing(sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)) as conn:
            cur = conn.cursor()

            cur.execute("SELECT COUNT(*) FROM files WHERE name != 'BASE_PATH'")
            row = cur.fetchone()
            total = (row[0] if row else 0) or 0

            cur.execute(
                "SELECT name, path FROM files WHERE name != 'BASE_PATH' LIMIT ?",
                (safety_cap,),
            )
            files = cur.fetchall()

            cur.execute("SELECT path FROM files WHERE name = 'BASE_PATH'")
            row = cur.fetchone()
            base = row[0] if row else ""

        return _DbSnapshot(total, files, base, "")
    except Exception as exc:
        return _DbSnapshot(0, [], "", str(exc) or exc.__class__.__name__)


_EMPTY_DB_SNAPSHOT = _DbSnapshot(0, [], "", "")

# (text, background, border) for each state the DB label can be in.
# The DB row sits in the left rail, beside the orb, because the orb IS this
# database drawn out -- the label naming it belongs next to it rather than at
# the top of the chat pane. Each text colour clears 4.5:1 on its own fill.
_DB_LABEL_NONE = ("#64748b", "#ffffff", "#e2e8f0")  # nothing selected
_DB_LABEL_OK = ("#1e3a8a", "#eff6ff", "#bfdbfe")    # readable, has documents
_DB_LABEL_BAD = ("#92400e", "#fffbeb", "#fcd34d")   # unreadable, or indexed nothing


def _column_header(text: str) -> QLabel:
    """Section caption in the left column ("SOURCE", "MODE")."""
    lbl = QLabel(text)
    lbl.setStyleSheet(
        # slate-600, not the slate-500 used for muted text elsewhere: on the
        # rail's #f1f5f9 that lighter grey only reaches 4.3:1.
        "color: #475569; font-size: 10px; font-weight: 600;"
        "letter-spacing: 1px; background: transparent; padding-left: 2px;"
    )
    return lbl


def _emoji_icon(ch: str, px: int) -> QIcon:
    """An emoji as an icon, so a mode tile can size its glyph apart from its label.

    A button carries one font for the whole of its text, so an "icon over
    label" string would draw both at the same size -- and proposal E draws the
    glyph at 15px over an 11px label. Handing the glyph over as an icon lets
    setIconSize decide it. Rendered at twice the size and marked as such so it
    stays sharp on a scaled display.
    """
    scale = 2
    pm = QPixmap(px * scale, px * scale)
    pm.setDevicePixelRatio(scale)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    font = QFont("Segoe UI Emoji")
    font.setPixelSize(px)
    p.setFont(font)
    p.drawText(QRectF(0, 0, px, px), Qt.AlignCenter, ch)
    p.end()
    return QIcon(pm)


def _db_label_style(fg: str, bg: str, border: str) -> str:
    return (
        f"color: {fg}; font-size: 11px;"
        f"background: {bg}; border: 1px solid {border};"
        "border-radius: 6px; padding: 2px 8px;"
    )


# Keeps a console from flashing over a --windowed build. 0 on anything but
# Windows, where subprocess rejects a non-zero value.
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

_AUTH_STYLES = {
    "in":      "color: #15803d; font-size: 11px; background: transparent;",
    "out":     "color: #b45309; font-size: 11px; background: transparent;",
    "no_cli":  "color: #dc2626; font-size: 11px; background: transparent;",
    "unknown": "color: #64748b; font-size: 11px; background: transparent;",
}


class AuthStatusWorker(QThread):
    """Reads `claude auth status --json` off the UI thread.

    The CLI is a large binary that may be cold on disk, and on a machine where
    it was never installed the call returns only after PATH has been searched --
    neither belongs on the UI thread. Emits one dict whose "state" is "in",
    "out", "no_cli" or "unknown", then ends; the instance is restartable, so the
    widget keeps one and starts it again for each check.
    """

    done = Signal(dict)

    def run(self):
        cli = find_claude_cli()
        if not cli:
            self.done.emit({"state": "no_cli"})
            return
        try:
            p = subprocess.run(
                [cli, "auth", "status", "--json"],
                capture_output=True, text=True, encoding="utf-8",
                timeout=25, creationflags=_NO_WINDOW,
            )
        except FileNotFoundError:
            self.done.emit({"state": "no_cli"})
            return
        except Exception as exc:               # timeout, OSError, ...
            self.done.emit({"state": "unknown", "detail": str(exc)})
            return

        # --json is the documented default; ask for it anyway, and still accept
        # a reply that will not parse rather than raising inside the thread. An
        # empty stdout reads as signed out, which is the right answer when the
        # CLI reports the failure on stderr instead.
        try:
            data = json.loads(p.stdout.strip() or "{}")
        except ValueError:
            self.done.emit({"state": "unknown",
                            "detail": (p.stdout or p.stderr).strip()[:200]})
            return

        if not isinstance(data, dict):
            self.done.emit({"state": "unknown"})
            return
        data["state"] = "in" if data.get("loggedIn") else "out"
        self.done.emit(data)


class _OrbColumn(QWidget):
    """Column that holds the orb to the top at exactly the size it draws.

    NeuralOrbWidget scales to min(w/620, h/560) and centres the result, so a box
    taller than that ratio pads the orb with dead space above and below. Giving
    the box the drawing's own aspect removes the padding: the orb sits at the top
    of the column and every pixel below it is free for the citation cards.
    """

    # Left below the orb on a short window, so the legend and the cited cards
    # are not squeezed to nothing before the orb gives anything up.
    _MIN_BELOW = 150

    def __init__(self, orb: QWidget, parent=None):
        super().__init__(parent)
        # Qt fills a stylesheet background for a plain QWidget but not for a
        # subclass of one, so without this the column's own colour is dropped and
        # whatever the active theme paints behind it shows through instead.
        self.setAttribute(Qt.WA_StyledBackground, True)
        self._orb = orb
        self._orb_h = 0

    def resizeEvent(self, event):  # noqa: N802 - Qt naming
        super().resizeEvent(event)
        # Exactly the height the drawing uses at this width, so there is no dead
        # padding and the orb sits flush at the top -- unless the column is too
        # short to afford that, in which case the orb shrinks before the cards do.
        # The floor stays well under _MIN_BELOW so this stays solvable: the
        # height asked for here is always less than the height it is read from,
        # which is what keeps the column able to shrink into a short window.
        h = min(round(self.width() * _ORB_ASPECT),
                max(80, self.height() - self._MIN_BELOW))
        # Guarded: setFixedHeight relayouts, and an unguarded write would keep
        # answering its own resize.
        if h != self._orb_h:
            self._orb_h = h
            self._orb.setFixedHeight(h)


class TrendDataDialog(QDialog):
    """Dialog dán dữ liệu trend/log nhiều dòng + mô tả triệu chứng để chẩn đoán."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("📈 Trend / Log Data Analysis")
        self.resize(580, 440)

        lay = QVBoxLayout(self)
        lay.setSpacing(6)

        lbl_sym = QLabel("Fault symptom (short description):")
        self.inp_symptom = QLineEdit()
        self.inp_symptom.setPlaceholderText("e.g. IDF-A bearing vibration rising")
        lay.addWidget(lbl_sym)
        lay.addWidget(self.inp_symptom)

        head = QHBoxLayout()
        head.setSpacing(6)
        head.addWidget(QLabel("Trend / log data (paste, or import CSV):"))
        head.addStretch()
        self.btn_import = QPushButton("📂 Import CSV…")
        self.btn_import.setToolTip(
            "Read one or more .csv / .tsv / .txt exports.\n"
            "A long export is thinned to fit the prompt — rows are taken across "
            "the whole time span and the highest/lowest values are always kept."
        )
        self.btn_import.clicked.connect(lambda: self._on_import())
        head.addWidget(self.btn_import)
        lay.addLayout(head)

        self.inp_data = QTextEdit()
        self.inp_data.setAcceptRichText(False)
        self.inp_data.setPlaceholderText(
            "Time\tTag\tValue\n"
            "02:00\tIDF-A brg vib\t4.2 mm/s\n"
            "02:30\tIDF-A brg vib\t6.8 mm/s\n"
            "(paste a table, keeping its columns — or use Import CSV)"
        )
        self.inp_data.setStyleSheet("font-family: Consolas, monospace; font-size: 12px;")
        lay.addWidget(self.inp_data, 1)

        self.lbl_status = QLabel("")
        self.lbl_status.setWordWrap(True)
        self.lbl_status.setStyleSheet("color:#6b7280;font-size:11px")
        self.lbl_status.hide()
        lay.addWidget(self.lbl_status)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        btn_cancel = QPushButton("Cancel")
        btn_cancel.clicked.connect(self.reject)
        btn_ok = QPushButton("🔬 Analyze")
        btn_ok.setDefault(True)
        btn_ok.clicked.connect(self._on_ok)
        btn_row.addWidget(btn_cancel)
        btn_row.addWidget(btn_ok)
        lay.addLayout(btn_row)

    def _on_import(self):
        """Append one or more trend exports, thinned to fit the prompt budget."""
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Import trend / log data", "",
            "Trend data (*.csv *.tsv *.txt *.log);;All files (*)")
        if not paths:
            return

        existing = self.inp_data.toPlainText().rstrip()
        budget = copilot.TREND_MAX_CHARS - len(existing) - 2
        if budget < 200:
            QMessageBox.warning(
                self, "Box already full",
                "The data box already fills the prompt budget (%s chars).\n"
                "Clear or shorten it before importing."
                % f"{copilot.TREND_MAX_CHARS:,}")
            return

        try:
            text, report = trend_import.read_files(paths, budget)
        except Exception as exc:                        # noqa: BLE001 — UI edge
            QMessageBox.critical(self, "Import failed", str(exc))
            return

        if text:
            self.inp_data.setPlainText(existing + "\n\n" + text if existing else text)
            self.lbl_status.setText("📂 " + report.summary())
            self.lbl_status.show()
        if report.failures:
            QMessageBox.warning(
                self, "Some files were skipped" if text else "Nothing imported",
                report.failure_text())

    def _on_ok(self):
        if not self.inp_symptom.text().strip():
            QMessageBox.warning(self, "Missing symptom",
                                "Please enter a short fault symptom description.")
            return
        if not self.inp_data.toPlainText().strip():
            QMessageBox.warning(self, "Missing data",
                                "Please paste the trend / log data to analyze.")
            return
        self.accept()

    def values(self) -> tuple[str, str]:
        return self.inp_symptom.text().strip(), self.inp_data.toPlainText().strip()


class ClaudeAssistantWidget(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._worker: AgentWorker | None = None
        self._response_started = False
        self._db_path: str = ""
        self._dcs_folder: str = ""   # DCS logic databases (one .db per controller)
        self._orb_view: NeuralOrbWidget | None = None
        self._hl_seq: int = 0
        self._doc_lookup: list[tuple[str, str]] = []  # (UPPERCASE name, path)
        self._mode: str = "chat"          # "chat" | "diagnose" | "report"
        self._resp_buffer: str = ""       # gom full text để parse JSON chẩn đoán
        self._diag_retried: bool = False  # đã thử retry JSON 1 lần chưa
        self._cur_symptom: str = ""       # triệu chứng của lượt chẩn đoán hiện tại
        # Files attached to the questions. Kept from one question to the next
        # until removed: every question here starts a fresh agent that remembers
        # nothing of the last, so a file attached once is handed over again with
        # each follow-up.
        self._attachments: list[attachments.Attachment] = []
        self._attach_dir: str = ""
        attachments.prune_scratch()

        # Where in the chat document the answer being streamed begins, so that
        # the plain text shown while it arrives can be swapped for the rendered
        # markdown once it is complete. -1 means no answer is open.
        self._ans_start: int = -1
        self._tool_counts: dict[str, int] = {}   # tools this answer used
        self._cited_codes: frozenset[str] = frozenset()  # codes that resolved
        # Every tool call of this answer, with its arguments. Web research needs
        # them: which URLs WebFetch really opened is the only way to tell a page
        # the answer read from one it merely credited.
        self._tool_calls: list[tuple[str, dict]] = []
        self._web_retried: bool = False   # asked once for a missing SOURCES block
        self._web_question: str = ""      # the question a retry has to repeat

        # The turn being answered, kept for the history from the question being
        # sent to the answer being complete -- across a retry, which is still
        # the same question. None between turns.
        self._turn: dict | None = None
        self._history_popup: HistoryPopup | None = None

        # Idle timer — sau khi hoàn thành/lỗi, orb tự về REST sau vài giây
        self._idle_timer = QTimer(self)
        self._idle_timer.setSingleShot(True)
        self._idle_timer.timeout.connect(lambda: self._set_jarvis(0))

        # Streaming intensity — đếm ký tự token, throttle 200ms đẩy 1 lần sang orb
        self._stream_chars = 0
        self._stream_timer = QTimer(self)
        self._stream_timer.setInterval(200)
        self._stream_timer.timeout.connect(self._pump_stream_intensity)

        # Sign-in state. The OAuth flow ends in the browser, so after the login
        # console opens there is nothing to wait on -- the state is polled for a
        # couple of minutes instead, and the timer stops as soon as it turns.
        self._auth_worker = AuthStatusWorker(self)
        self._auth_worker.done.connect(self._on_auth_status)
        self._auth_polls = 0
        self._auth_timer = QTimer(self)
        self._auth_timer.setInterval(4000)
        self._auth_timer.timeout.connect(self._poll_auth)

        self._build_ui()

        # Khôi phục DB / folder logic đã chọn lần trước (không ghi lại file)
        saved = _load_saved_paths()
        if saved.get("db_path"):
            self._apply_db_path(saved["db_path"], persist=False)
        if saved.get("dcs_folder"):
            self._apply_dcs_folder(saved["dcs_folder"], persist=False)

        self._refresh_auth_status()

    # ── Build UI ──────────────────────────────────────────────────────
    def _build_ui(self):
        self.setStyleSheet("ClaudeAssistantWidget { background: #f8fafc; }")

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ── Header (full width) ───────────────────────────────────
        hdr_w = QWidget()
        hdr_w.setFixedHeight(44)
        hdr_w.setStyleSheet(
            "background: #ffffff; border-bottom: 1px solid #e2e8f0;"
        )
        hdr = QHBoxLayout(hdr_w)
        hdr.setContentsMargins(12, 0, 12, 0)
        hdr.setSpacing(8)

        self._orb = PulsingOrb()

        lbl_title = QLabel("Assistant")
        lbl_title.setFont(QFont("Segoe UI", 13, QFont.Bold))
        # Indigo, the colour the pulsing dot beside it is drawn in.
        lbl_title.setStyleSheet("color: #4f46e5; background: transparent;")

        # Filled in by _on_auth_status; it has to start out saying nothing
        # either way, because the previous hardcoded tick claimed a session even
        # on a machine that had never signed in.
        self._lbl_status = QLabel("⋯  checking sign-in")
        self._lbl_status.setStyleSheet(_AUTH_STYLES["unknown"])

        self._btn_login = QPushButton("🔑 Login")
        self._btn_login.setFixedHeight(26)
        self._btn_login.setToolTip(
            "Sign in to Claude Code — opens the OAuth flow in a console window"
        )
        self._btn_login.setStyleSheet("""
            QPushButton {
                background: #eef2ff; color: #4338ca;
                border: 1px solid #c7d2fe; border-radius: 5px;
                font-size: 11px; padding: 0 8px;
            }
            QPushButton:hover { background: #e0e7ff; border-color: #a5b4fc; }
        """)
        self._btn_login.clicked.connect(self._on_login)

        hdr.addWidget(self._orb)
        hdr.addWidget(lbl_title)
        hdr.addStretch()
        hdr.addWidget(self._btn_login)
        hdr.addWidget(self._lbl_status)
        root.addWidget(hdr_w)

        # ── Splitter: Modes | Orb | Chat | Diagnosis ─────────────
        splitter = QSplitter(Qt.Horizontal)
        splitter.setHandleWidth(1)
        splitter.setStyleSheet("QSplitter::handle { background: #e2e8f0; }")

        splitter.addWidget(self._build_modes_column())
        splitter.addWidget(self._build_orb_column())

        # Right — chat panel (white)
        right = QWidget()
        right.setStyleSheet("background: #ffffff;")
        r_lay = QVBoxLayout(right)
        r_lay.setContentsMargins(10, 8, 10, 8)
        r_lay.setSpacing(6)

        # System prompt row
        sp_row = QHBoxLayout()
        sp_lbl = QLabel("System:")
        sp_lbl.setFixedWidth(52)
        sp_lbl.setStyleSheet("color: #64748b; font-size: 11px;")
        self._inp_system = QLineEdit()
        self._inp_system.setPlaceholderText(
            "You are a smart assistant. Answer in English."
        )
        self._inp_system.setStyleSheet("""
            QLineEdit {
                background: #f8fafc; border: 1px solid #e2e8f0;
                border-radius: 6px; color: #334155;
                padding: 3px 8px; font-size: 11px;
            }
            QLineEdit:focus { border-color: #6366f1; }
        """)
        sp_row.addWidget(sp_lbl)
        sp_row.addWidget(self._inp_system, 1)
        r_lay.addLayout(sp_row)

        # Chat history. A browser rather than a plain edit: answers carry
        # document codes, and only a browser reports a click on one so the file
        # behind it can be opened.
        self._chat = QTextBrowser()
        self._chat.setOpenLinks(False)        # 'doc:' is ours, not the shell's
        self._chat.setOpenExternalLinks(False)
        self._chat.anchorClicked.connect(self._on_chat_anchor)
        self._chat.setReadOnly(True)
        self._chat.setFont(QFont("Segoe UI", 12))
        self._chat.setStyleSheet("""
            QTextBrowser {
                background: #f8fafc; border: 1px solid #e2e8f0;
                border-radius: 8px; color: #1e293b; padding: 10px;
            }
        """)
        r_lay.addWidget(self._chat, 1)

        # Attached files, one chip each, just above the input; hidden while empty.
        self._attach_bar = QWidget()
        # Its own rule, or the panel's QWidget style paints a band behind it.
        self._attach_bar.setObjectName("attachBar")
        self._attach_bar.setStyleSheet("#attachBar { background: transparent; border: none; }")
        self._attach_lay = QHBoxLayout(self._attach_bar)
        self._attach_lay.setContentsMargins(0, 0, 0, 0)
        self._attach_lay.setSpacing(6)
        self._attach_bar.hide()
        r_lay.addWidget(self._attach_bar)

        # Input bar
        input_row = QHBoxLayout()
        self._btn_attach = QPushButton("📎")
        self._btn_attach.setFixedSize(36, 36)
        self._btn_attach.setToolTip(
            "Attach files to the question — PDF, pictures, text, Word, Excel.\n"
            "Or drop them on the chat. They stay attached until removed.")
        self._btn_attach.setStyleSheet("""
            QPushButton {
                background: #f1f5f9; border: 1px solid #e2e8f0;
                border-radius: 8px; color: #64748b; font-size: 14px;
            }
            QPushButton:hover {
                background: #e0e7ff; color: #4338ca; border-color: #a5b4fc;
            }
        """)
        self._btn_attach.clicked.connect(lambda: self._on_attach())
        # Dropping files: the chat and the input box both take them.
        self._chat.setAcceptDrops(True)
        self._chat.viewport().installEventFilter(self)
        self._inp_msg = QLineEdit()
        self._inp_msg.setPlaceholderText("Type a question… (Enter to send)")
        self._inp_msg.setFixedHeight(36)
        self._inp_msg.setStyleSheet("""
            QLineEdit {
                background: #ffffff; border: 1px solid #cbd5e1;
                border-radius: 8px; color: #1e293b;
                padding: 0 10px; font-size: 13px;
            }
            QLineEdit:focus { border-color: #6366f1; }
        """)
        self._inp_msg.returnPressed.connect(self._on_send)
        self._inp_msg.installEventFilter(self)

        self._btn_send = QPushButton("📤  Send")
        self._btn_send.setFixedSize(88, 36)
        self._btn_send.setStyleSheet("""
            QPushButton {
                background: #6366f1; color: white;
                border: none; border-radius: 8px;
                font-weight: 600; font-size: 13px;
            }
            QPushButton:hover    { background: #4f46e5; }
            QPushButton:pressed  { background: #4338ca; }
            QPushButton:disabled { background: #c7d2fe; color: #ffffff; }
        """)
        self._btn_send.clicked.connect(self._on_send)

        self._btn_history = QPushButton("🕘")
        self._btn_history.setFixedSize(36, 36)
        self._btn_history.setToolTip(
            "History — every question asked here, with its answer")
        self._btn_history.setStyleSheet("""
            QPushButton {
                background: #f1f5f9; border: 1px solid #e2e8f0;
                border-radius: 8px; color: #64748b; font-size: 14px;
            }
            QPushButton:hover {
                background: #e0e7ff; color: #4338ca; border-color: #a5b4fc;
            }
            QPushButton:disabled { background: #f8fafc; color: #cbd5e1; }
        """)
        self._btn_history.clicked.connect(lambda: self._open_history())

        self._btn_clear = QPushButton("🗑")
        self._btn_clear.setFixedSize(36, 36)
        self._btn_clear.setToolTip(
            "Clear the chat and the attached files — answers stay in 🕘 History")
        self._btn_clear.setStyleSheet("""
            QPushButton {
                background: #f1f5f9; border: 1px solid #e2e8f0;
                border-radius: 8px; color: #64748b; font-size: 14px;
            }
            QPushButton:hover {
                background: #fee2e2; color: #dc2626; border-color: #fca5a5;
            }
        """)
        self._btn_clear.clicked.connect(lambda: self._on_clear())

        input_row.addWidget(self._btn_attach)
        input_row.addWidget(self._inp_msg, 1)
        input_row.addWidget(self._btn_send)
        input_row.addWidget(self._btn_history)
        input_row.addWidget(self._btn_clear)
        r_lay.addLayout(input_row)

        splitter.addWidget(right)

        # Panel chẩn đoán (Co-Pilot Sự Cố) — ẩn cho tới khi vào chế độ chẩn đoán
        self._diag_panel = DiagnosisPanel()
        self._diag_panel.set_db_path(self._db_path)
        self._diag_panel.generate_report.connect(self._on_generate_report)
        self._diag_panel.hide()
        splitter.addWidget(self._diag_panel)

        self._splitter = splitter
        # Only the chat column stretches. The two left columns hold a fixed
        # layout and the orb column IS the orb's size, so growing the window
        # must not feed width into them.
        for i, stretch in enumerate((0, 0, 1, 0)):
            splitter.setStretchFactor(i, stretch)
        splitter.setSizes([_MODES_COL_W, _ORB_COL_W, _CHAT_COL_W, 0])
        root.addWidget(splitter, 1)

    def _build_modes_column(self) -> QWidget:
        """The modes, lifted out from under the orb into their own column.

        Laid out as proposal E draws them: Ask across the full width in the
        accent colour, then the rest as a two-column grid of tiles with the icon
        stacked over the label. Ask is the mode the tab opens in and the one
        every other mode falls back to, so it reads as the default rather than
        as the fourth cell of a grid.

        The tiles keep the order they have in _ACTIONS, which fills the grid the
        way E has it -- Find Docs beside Make Report, Diagnose beside Quick
        Card -- then Work Pack beside Create File, the two that end in a file,
        and Trend Data beside Web Ask. An odd tile at the end would take the
        whole last row rather than leave a hole beside it.
        """
        col = QWidget()
        # One step darker than the orb's ground, so the white tiles stand off it
        # and the rail reads as its own column rather than the orb's margin.
        col.setStyleSheet("background: #f1f5f9;")
        col.setMinimumWidth(_MODES_COL_MIN_W)
        lay = QVBoxLayout(col)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(_MODE_GAP)

        lay.addWidget(_column_header("SOURCE"))
        lay.addWidget(self._build_db_row())
        lay.addSpacing(6)
        lay.addWidget(_column_header("MODE"))

        by_label = {a[1]: a for a in _ACTIONS}
        lay.addWidget(self._build_mode_button(by_label[_PRIMARY_MODE]))

        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)  # the column's own spacing sets the gap
        grid.setSpacing(_MODE_GAP)
        rest = [a for a in _ACTIONS if a[1] != _PRIMARY_MODE]
        for i, action in enumerate(rest):
            alone = i == len(rest) - 1 and i % 2 == 0   # odd count: span the row
            grid.addWidget(self._build_mode_button(action),
                           i // 2, i % 2, 1, 2 if alone else 1)
        lay.addLayout(grid)

        lay.addStretch(1)
        return col

    def _build_mode_button(self, action: tuple) -> QWidget:
        """One mode: the primary as a wide button, the rest as grid tiles."""
        icon, label, prefix, state, mode = action
        if label == _PRIMARY_MODE:
            btn = QPushButton(f"{icon}  {label}")
            btn.setFixedHeight(_MODE_PRIMARY_H)
            btn.setStyleSheet(_PRIMARY_MODE_STYLE)
        else:
            btn = QToolButton()
            btn.setToolButtonStyle(Qt.ToolButtonTextUnderIcon)
            btn.setIcon(_emoji_icon(icon, _MODE_ICON_PX))
            btn.setIconSize(QSize(_MODE_ICON_PX + 3, _MODE_ICON_PX + 3))
            btn.setText(label)
            btn.setFixedHeight(_MODE_TILE_H)
            btn.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            btn.setStyleSheet(_MODE_STYLE)
        btn.setCursor(Qt.PointingHandCursor)
        btn.clicked.connect(
            lambda _checked=False, p=prefix, s=state, m=mode:
            self._on_action(p, s, m)
        )
        return btn

    def _build_orb_column(self) -> QWidget:
        """The orb, and under it the controls that aim it.

        Everything here is about one database: the orb is that DB laid out, and
        the band below is how you point at part of it -- a search box and a
        folder legend, both answered in the orb's own highlight. The orb is
        pinned to the top at its drawn size rather than centred, so the height
        it is not using goes to the bottom instead of to padding.

        The cited-sources panel survives for diagnoses only. A diagnosis card
        carries a section, a quote and a verified flag, none of which exist
        anywhere else; a chat answer's card carried a code the answer text had
        already printed and linked, so for chat it said nothing twice.
        """
        self._orb_view = NeuralOrbWidget()
        self._orb_view.neuron_clicked.connect(self._open_orb_file)
        self._orb_base_path = ""

        col = _OrbColumn(self._orb_view)
        # The light page colour. The orb paints its own navy panel (_BG_COLOR)
        # on it; the legend, search box and source cards below stay on this.
        col.setStyleSheet("background: #f8fafc;")
        # A minimum, not a fixed width: the splitter handle still works, so the
        # orb can be made bigger by hand as it always could. What is fixed is
        # that nothing else takes width from it on its own.
        col.setMinimumWidth(200)
        lay = QVBoxLayout(col)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        # Stretch 0: its height comes from the column's width, not from whatever
        # is left over once the panels below have taken theirs.
        lay.addWidget(self._orb_view, 0)

        self._orb_controls = OrbControls()
        self._orb_controls.search_changed.connect(self._highlight_search_hits)
        self._orb_controls.folder_picked.connect(self._highlight_folder)
        lay.addWidget(self._orb_controls, 0)

        self._sources_panel = CitedSourcesPanel()
        self._sources_panel.set_db_path(self._db_path)
        # Stretch 1 against a maximum the panel sets from its own content: it
        # grows to fit its cards and no further, and on a short window the
        # layout can still take height back from it rather than clip it.
        lay.addWidget(self._sources_panel, 1)

        # Whatever height none of the three claims ends up here, at the bottom,
        # rather than being shared out as padding between them.
        lay.addStretch(0)

        return col

    def _build_db_row(self) -> QWidget:
        """Which database everything on this tab is answering from.

        Stacked rather than in one row: at this column width a name, a count and
        two buttons side by side would leave the file name a few dozen pixels and
        nothing readable in them.
        """
        box = QWidget()
        box.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)

        self._lbl_db = QLabel("No DB selected")
        self._lbl_db.setStyleSheet(_db_label_style(*_DB_LABEL_NONE))

        # The document count, stated rather than left in a tooltip: it is what
        # separates a DB that loaded from one that opened and held nothing.
        self._lbl_db_count = QLabel("")
        self._lbl_db_count.setStyleSheet(
            "color: #475569; font-size: 10px; background: transparent;"
            "padding-left: 2px;"
        )

        self._btn_pick_db = QPushButton("📂  Select DB")
        self._btn_pick_db.setFixedHeight(26)
        self._btn_pick_db.setToolTip("Select DB")
        self._btn_pick_db.setCursor(Qt.PointingHandCursor)
        self._btn_pick_db.setStyleSheet(_DB_BTN_STYLE)
        self._btn_pick_db.clicked.connect(self._pick_db)

        self._btn_clear_db = QPushButton("✕")
        self._btn_clear_db.setFixedSize(26, 26)
        self._btn_clear_db.setToolTip("Clear DB")
        self._btn_clear_db.setCursor(Qt.PointingHandCursor)
        self._btn_clear_db.setStyleSheet(_DB_BTN_CLEAR_STYLE)
        self._btn_clear_db.clicked.connect(self._clear_db)

        btn_row = QHBoxLayout()
        btn_row.setContentsMargins(0, 0, 0, 0)
        btn_row.setSpacing(6)
        btn_row.addWidget(self._btn_pick_db, 1)
        btn_row.addWidget(self._btn_clear_db)

        lay.addWidget(self._lbl_db)
        lay.addWidget(self._lbl_db_count)
        lay.addLayout(btn_row)
        lay.addSpacing(8)
        lay.addWidget(self._build_dcs_row())
        return box

    def _build_dcs_row(self) -> QWidget:
        """Which folder of DCS engineering databases the logic tool reads.

        Kept beside the document DB rather than in its own tab: the two are
        answered from in the same turn -- the manual says what a trip is for,
        the logic databases say what actually asserts it -- and a source the
        assistant silently has is a source nobody can check.
        """
        box = QWidget()
        box.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)

        self._lbl_dcs = QLabel("No logic folder")
        self._lbl_dcs.setStyleSheet(_db_label_style(*_DB_LABEL_NONE))

        self._lbl_dcs_count = QLabel("")
        self._lbl_dcs_count.setStyleSheet(
            "color: #475569; font-size: 10px; background: transparent;"
            "padding-left: 2px;"
        )

        self._btn_pick_dcs = QPushButton("📁  Select logic")
        self._btn_pick_dcs.setFixedHeight(26)
        self._btn_pick_dcs.setToolTip("Select the folder of DCS logic databases")
        self._btn_pick_dcs.setCursor(Qt.PointingHandCursor)
        self._btn_pick_dcs.setStyleSheet(_DB_BTN_STYLE)
        self._btn_pick_dcs.clicked.connect(self._pick_dcs)

        self._btn_clear_dcs = QPushButton("✕")
        self._btn_clear_dcs.setFixedSize(26, 26)
        self._btn_clear_dcs.setToolTip("Clear logic folder")
        self._btn_clear_dcs.setCursor(Qt.PointingHandCursor)
        self._btn_clear_dcs.setStyleSheet(_DB_BTN_CLEAR_STYLE)
        self._btn_clear_dcs.clicked.connect(self._clear_dcs)

        btn_row = QHBoxLayout()
        btn_row.setContentsMargins(0, 0, 0, 0)
        btn_row.setSpacing(6)
        btn_row.addWidget(self._btn_pick_dcs, 1)
        btn_row.addWidget(self._btn_clear_dcs)

        lay.addWidget(self._lbl_dcs)
        lay.addWidget(self._lbl_dcs_count)
        lay.addLayout(btn_row)
        return box

    # ── JARVIS orb control ────────────────────────────────────────────
    def _set_jarvis(self, state: int):
        # Mọi lần đổi state đều dừng idle timer; chỉ _schedule_idle() mới hẹn về REST
        if state != 0:
            self._idle_timer.stop()
        if self._orb_view is not None:
            self._orb_view.setS(state)

    def _schedule_idle(self, delay_ms: int = 6000):
        """Hẹn orb tự về REST sau khi không còn hoạt động."""
        self._idle_timer.start(delay_ms)

    def _pump_stream_intensity(self):
        """Throttle 200ms: quy đổi số ký tự token đã nhận → cường độ orb (0..1)."""
        chars = self._stream_chars
        self._stream_chars = 0
        if chars <= 0:
            return
        intensity = min(1.0, chars / 25.0)  # ~25 ký tự/200ms = full intensity
        if self._orb_view is not None:
            self._orb_view.stream_pulse(intensity)

    # ── Helpers ───────────────────────────────────────────────────────
    def _on_action(self, prefix: str, state: int, mode: str = "chat"):
        """Bấm action button: đổi orb state + chế độ + pre-fill input."""
        # Create File starts an agent straight from its dialog, so a click while
        # an answer is still coming would start a second one -- and setting
        # _mode here would hand the running answer to the wrong renderer.
        if mode == "form" and self._busy():
            return
        self._set_jarvis(state)
        self._mode = mode

        if mode == "diagnose":
            if not self._db_path:
                self._append(
                    '<p style="color:#dc2626;margin:4px 0">'
                    '⚠️ Please select a DB file before diagnosing.</p>'
                )
            self._show_diag_panel(True)
            last = copilot.load_last_diagnosis()
            if last and last.get("causes"):
                self._diag_panel.set_diagnosis(last, restored=True)
            else:
                self._diag_panel.reset()
            self._inp_msg.clear()
            self._inp_msg.setPlaceholderText("Describe the fault symptom… (Enter to diagnose)")
        elif mode == "quickcard":
            self._show_diag_panel(False)
            if not self._db_path:
                self._append(
                    '<p style="color:#dc2626;margin:4px 0">'
                    '⚠️ Please select a DB file first.</p>'
                )
            self._inp_msg.clear()
            self._inp_msg.setPlaceholderText("Enter equipment name… (Enter to build card)")
        elif mode == "workpackage":
            self._show_diag_panel(False)
            if not self._db_path:
                self._append(
                    '<p style="color:#dc2626;margin:4px 0">'
                    '⚠️ Please select a DB file first.</p>'
                )
            self._inp_msg.clear()
            self._inp_msg.setPlaceholderText(
                "Describe the job… e.g. Replace IDF-A bearing (Enter to build package)"
            )
        elif mode == "form":
            self._show_diag_panel(False)
            if not self._db_path:
                self._mode = "chat"
                self._append(
                    '<p style="color:#dc2626;margin:4px 0">'
                    '⚠️ Please select a DB file first: the form is filled from it.</p>'
                )
                return
            dlg = CreateFileDialog(self, self._inp_msg.text().strip())
            if dlg.exec() == QDialog.Accepted:
                request, template = dlg.values()
                self._inp_msg.clear()
                self._run_create_file(request, template)
            else:
                self._mode = "chat"
                self._set_jarvis(0)
            return
        elif mode == "trend":
            if not self._db_path:
                self._mode = "chat"
                self._append(
                    '<p style="color:#dc2626;margin:4px 0">'
                    '⚠️ Please select a DB file before analyzing trend data.</p>'
                )
                return
            dlg = TrendDataDialog(self)
            if dlg.exec() == QDialog.Accepted:
                symptom, data_text = dlg.values()
                self._run_trend_diagnosis(symptom, data_text)
            else:
                self._mode = "chat"
                self._set_jarvis(0)
            return
        elif mode == "web":
            # No DB check: this mode deliberately never touches the document
            # database, so it is the one mode that works with nothing selected.
            self._show_diag_panel(False)
            self._inp_msg.clear()
            self._inp_msg.setPlaceholderText(
                "Ask the internet… answers come back with sources (Enter to send)"
            )
            self._append(
                '<p style="color:#64748b;font-size:11px;margin:4px 0">'
                '🌐 Web research — answers from the internet, not from the '
                'document DB. Every claim is cited, and each source is checked '
                'against the pages actually opened.</p>'
            )
        else:
            self._show_diag_panel(False)
            self._inp_msg.setPlaceholderText("Type a question… (Enter to send)")
            self._inp_msg.setText(prefix)
            self._inp_msg.setCursorPosition(len(prefix))

        self._inp_msg.setFocus()

    def _show_diag_panel(self, show: bool):
        """Open/close the diagnosis column, taking its width from chat only.

        The orb column keeps _ORB_COL_W in both states: it used to be squeezed
        to 260 here, which quietly shrank the orb -- and with it the click target
        on every neuron -- the moment diagnosis opened.
        """
        if show:
            self._diag_panel.show()
            self._splitter.setSizes(
                [_MODES_COL_W, _ORB_COL_W, _CHAT_COL_W_DIAG, _DIAG_COL_W]
            )
        else:
            self._diag_panel.hide()
            self._splitter.setSizes([_MODES_COL_W, _ORB_COL_W, _CHAT_COL_W, 0])

    def _apply_db_path(self, path: str, persist: bool = True):
        """Cập nhật state + UI + (tuỳ chọn) lưu xuống JSON. path='' = clear."""
        self._db_path = path
        self._diag_panel.set_db_path(path)
        self._sources_panel.set_db_path(path)

        snap = _read_db_snapshot(path) if path else _EMPTY_DB_SNAPSHOT
        self._show_db_status(path, snap)

        if persist:
            _save_path("db_path", path)
        if self._orb_view is not None:
            self._orb_base_path = snap.base_path
            self._doc_lookup = _build_doc_lookup(snap.files)
            self._orb_view.set_documents(snap.total_docs, snap.files)
            self._update_orb_legend()
            self._clear_answer_sources()

    def _show_db_status(self, path: str, snap: _DbSnapshot) -> None:
        """Put the DB label in the state the data actually justifies.

        A DB that failed to open, and one that opened with nothing indexed in
        it, must not look like a loaded DB. The orb falls back to its default
        decorative layout in both cases -- which is denser than a real small DB
        renders -- so a green "selected" label beside it would read as "loaded"
        when in fact no document is reachable.
        """
        if not path:
            text, tip, colors = "No DB selected", "", _DB_LABEL_NONE
            count = ""
        elif snap.error:
            text = f"⚠ {os.path.basename(path)}"
            tip = f"{path}\n\nCould not read this database:\n{snap.error}"
            colors = _DB_LABEL_BAD
            count = "could not be read"
        elif snap.total_docs == 0:
            text = f"⚠ {os.path.basename(path)}"
            tip = f"{path}\n\nOpened, but it contains no indexed documents."
            colors = _DB_LABEL_BAD
            count = "no documents indexed"
        else:
            text = os.path.basename(path)
            tip = f"{path}\n\n{snap.total_docs:,} documents indexed."
            colors = _DB_LABEL_OK
            count = f"{snap.total_docs:,} documents"

        # Elided against the column's own width rather than the label's: this
        # runs before the first layout, when the label does not have one yet.
        fm = QFontMetrics(self._lbl_db.font())
        self._lbl_db.setText(fm.elidedText(text, Qt.ElideMiddle, _DB_NAME_W))
        self._lbl_db.setToolTip(tip)
        self._lbl_db.setStyleSheet(_db_label_style(*colors))
        self._lbl_db_count.setText(count)
        self._lbl_db_count.setToolTip(tip)

    def _update_orb_legend(self) -> None:
        """Hand the folder breakdown to the control band under the orb."""
        legend = self._orb_view.folder_legend if self._orb_view is not None else []
        self._orb_controls.set_legend(legend)

    def _abs_source_path(self, relative_path: str) -> str:
        """Where a file the DB lists actually is on disk.

        `files.path` is stored relative to the BASE_PATH row, so a value taken
        straight from that column exists nowhere. Everything that opens a source
        file resolves it here -- the orb's neurons, the cited-source cards and
        the document codes inside an answer all read the same column, and each
        place that joined it by hand was one more place to forget to.
        """
        if not relative_path or os.path.isabs(relative_path):
            return relative_path
        return (os.path.join(self._orb_base_path, relative_path)
                if self._orb_base_path else relative_path)

    def _open_orb_file(self, name: str, relative_path: str) -> None:
        abs_path = self._abs_source_path(relative_path)
        if abs_path and os.path.exists(abs_path):
            try:
                os.startfile(abs_path)  # type: ignore[attr-defined]
            except Exception:
                pass

    def _pick_db(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Select DB file", "", "SQLite DB (*.db *.sqlite)"
        )
        if path:
            self._apply_db_path(path)

    def _clear_db(self):
        self._apply_db_path("")

    def _apply_dcs_folder(self, path: str, persist: bool = True):
        """Update state + label + (optionally) persist. path='' clears it.

        A folder with no .db in it is kept out of the system prompt entirely
        rather than handed over as a source that answers nothing: the assistant
        would then cite a tool that fails on every call.
        """
        count = 0
        if path and os.path.isdir(path):
            try:
                count = len(glob.glob(os.path.join(path, "*.db")))
            except OSError:
                count = 0

        self._dcs_folder = path if count else ""
        self._show_dcs_status(path, count)
        if persist:
            _save_path("dcs_folder", path)

    def _show_dcs_status(self, path: str, count: int) -> None:
        if not path:
            text, tip, colors, sub = "No logic folder", "", _DB_LABEL_NONE, ""
        elif not count:
            text = f"⚠ {os.path.basename(path.rstrip(os.sep))}"
            tip = f"{path}\n\nNo .db file here — no control logic to read."
            colors, sub = _DB_LABEL_BAD, "no logic database"
        else:
            text = os.path.basename(path.rstrip(os.sep))
            tip = f"{path}\n\n{count} controller databases."
            colors = _DB_LABEL_OK
            sub = f"{count} controllers"

        fm = QFontMetrics(self._lbl_dcs.font())
        self._lbl_dcs.setText(fm.elidedText(text, Qt.ElideMiddle, _DB_NAME_W))
        self._lbl_dcs.setToolTip(tip)
        self._lbl_dcs.setStyleSheet(_db_label_style(*colors))
        self._lbl_dcs_count.setText(sub)
        self._lbl_dcs_count.setToolTip(tip)

    def _pick_dcs(self):
        path = QFileDialog.getExistingDirectory(
            self, "Select the folder of DCS logic databases", self._dcs_folder or ""
        )
        if path:
            self._apply_dcs_folder(path)

    def _clear_dcs(self):
        self._apply_dcs_folder("")

    def _highlight_search_hits(self, keyword: str) -> None:
        """Light up the orb neurons holding files that match the search."""
        if self._orb_view is None:
            return
        keyword = _strip_mode_prefix(keyword.strip())
        keyword = " ".join(_extract_keywords(keyword)) or keyword.strip()
        self._hl_seq += 1
        if not (self._db_path and keyword):
            self._orb_view.clear_highlight()
            self._orb_controls.set_hits(0)
            return

        seq = self._hl_seq
        worker = _HighlightWorker(self._db_path, keyword, self)
        worker.found.connect(lambda paths, s=seq: self._on_highlight_found(paths, s))
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def _on_highlight_found(self, paths: list, seq: int) -> None:
        # Queries finish out of order; a superseded one must not repaint the orb.
        if seq != self._hl_seq or self._orb_view is None:
            return
        self._orb_view.highlight_files(paths)
        # Counted from the orb, not from len(paths): the query can return files
        # this DB's orb was never built with, and the number under it has to
        # mean the same set the gold above it does.
        self._orb_controls.set_hits(len(self._orb_view.highlight_hits()))

    def _highlight_folder(self, name: str) -> None:
        """Light the region of the orb one legend folder occupies.

        No DB query: the orb was handed every file when it was built, so a
        folder is answered from memory and lands in the same frame as the click.
        The sequence still moves, because a search fired a moment ago is still
        in flight and would otherwise arrive and overwrite this.
        """
        if self._orb_view is None:
            return
        self._hl_seq += 1
        if not name:
            self._orb_view.clear_highlight()
            self._orb_controls.set_hits(0)
            return
        self._orb_view.highlight_files(self._orb_view.folder_files(name))
        self._orb_controls.set_hits(len(self._orb_view.highlight_hits()))

    # ── Answer sources (provenance) ─────────────────────────────────────
    def _show_answer_sources(self, text: str | None = None) -> None:
        """Mark on the orb the documents the finished answer cited, so the
        numbers in it can be traced back to a file and checked. ``text`` is the
        answer when it is not the one just streamed -- a saved one reopened.

        The search highlight is dropped at the same time: it answers a different
        question (where the topic lives) and leaving both on would blur which
        documents the answer actually rests on. Only when there is something to
        drop it for, though -- an answer that cites nothing the DB holds would
        otherwise take the gold away and put nothing in its place, leaving a
        blank orb after a question that did find its topic."""
        if self._orb_view is None:
            return
        codes = _extract_doc_codes(self._resp_buffer if text is None else text)
        cited = _resolve_cited_sources(self._doc_lookup, codes) if codes else []

        # Bump the sequence so a search query still in flight cannot land after
        # this and repaint over the sources.
        self._hl_seq += 1
        resolved = self._orb_view.set_source_files([p for _, p in cited])
        if resolved:
            # Empty the control band that asked for the gold too: a box still
            # holding a word the orb is no longer showing would be claiming a
            # highlight it does not own.
            self._orb_view.clear_highlight()
            self._orb_controls.reset()

        # Only files this DB actually holds are counted, so the markers on the
        # orb and the number under it always mean the same set. A code that
        # resolves to nothing stays silent on purpose: an answer may legitimately
        # cite an external standard, and flagging those would cry wolf.
        found = set(resolved)
        shown = [(code, path) for code, path in cited if path in found]
        # A count and a tooltip, not a card each. Every code here is already
        # printed in the answer above and already opens its file when clicked;
        # what the band adds is how many of them the orange markers stand for.
        self._orb_controls.set_cited(sorted({code for code, _ in shown}))
        # Handed to the renderer so a code in the answer text becomes a link
        # only when there is a file behind it to open.
        self._cited_codes = frozenset(code for code, _ in shown)

    def _clear_answer_sources(self) -> None:
        if self._orb_view is not None:
            self._orb_view.clear_sources()
        self._orb_controls.set_cited([])
        self._sources_panel.clear()

    def _on_chat_anchor(self, url) -> None:
        """Click a link in an answer → open what it points at.

        A document code resolves through the same lookup the orb markers and the
        source cards use, so all three agree on which file a code names. A web
        source goes to the system browser: this pane renders a subset of HTML 4
        and is no place to try to show a page.
        """
        text = url.toString()
        if chat_render.is_web_link(text):
            QDesktopServices.openUrl(QUrl(text))
            return
        if text.startswith("hist:"):         # the links under a saved answer
            self._on_history_link(text)
            return
        if text.startswith("file:"):         # the .docx a saved report made
            QDesktopServices.openUrl(QUrl(text))
            return
        if text.startswith(logic_diagram.LINK_SCHEME):   # a drawn logic tree
            if not logic_diagram.open_viewer(self, text):
                QMessageBox.information(
                    self, "Diagram",
                    "This diagram is no longer held in memory. Reopen the "
                    "answer from History to draw it again.")
            return
        if not text.startswith(chat_render.DOC_LINK_SCHEME):
            return
        code = text[len(chat_render.DOC_LINK_SCHEME):]
        hits = _resolve_cited_sources(self._doc_lookup, [code])
        path = self._abs_source_path(next((p for _, p in hits if p), ""))
        if not path or not os.path.exists(path):
            QMessageBox.information(
                self, "Not found",
                f"No source file found in this DB for:\n{code}",
            )
            return
        try:
            os.startfile(path)  # type: ignore[attr-defined]
        except Exception as e:
            QMessageBox.warning(self, "Open file error", str(e))

    def _load_domain_md(self) -> str:
        """Load the plant-document domain notes used as the agent's system context.

        DATABRAIN.md holds the schema, the VP1 naming convention and the report
        workflow. CLAUDE.md used to hold those as well, alongside a codebase
        guide the agent has no use for, so it stays only as a fallback for an
        install that has not been updated yet.

        APP_DIR is tried first -- the folder holding the .exe when frozen, and
        also the agent's cwd -- so a copy left beside the .exe wins and the
        notes can be edited without rebuilding. The copy inside the bundle is
        only the fallback, so a build shipped on its own still answers with the
        domain context rather than with none.
        """
        try:
            import paths
            roots = [paths.APP_DIR]
            bundled = paths.bundle_dir()
            if bundled and bundled not in roots:
                roots.append(bundled)
            for root in roots:
                for name in ("DATABRAIN.md", "CLAUDE.md"):
                    path = os.path.join(root, name)
                    if os.path.isfile(path):
                        with open(path, "r", encoding="utf-8") as f:
                            return f.read()
        except Exception:
            pass
        return ""

    def _logic_block(self, lines: list[str]) -> str | None:
        """A fenced logic tree, drawn as a circuit; None leaves it as text.

        Sized to the pane as it is now. A drawing that fails for any reason
        falls back to the text block: the tree is evidence the answer rests on,
        and a bug in the picture must not take it off the screen.
        """
        try:
            return logic_diagram.chat_html(
                lines, self._chat.viewport().width() - 40,
                self._chat.devicePixelRatioF())
        except Exception as e:
            print(f"[logic_diagram] drawing failed, showing text: {e!r}",
                  file=sys.stderr)
            return None

    # ── Attachments ───────────────────────────────────────────────────
    def _on_attach(self):
        files, _ = QFileDialog.getOpenFileNames(
            self, "Attach files to the question", self._attach_dir,
            attachments.FILE_FILTER)
        if files:
            self._attach_dir = os.path.dirname(files[0])
            self._add_attachments(files)

    def _add_attachments(self, files: list[str]) -> None:
        """Attach files, converting the ones Read cannot take as they are.

        A file that cannot be attached is reported in the chat rather than in
        a dialog: a drop of ten files with one bad one should not stop on it.
        """
        have = {os.path.normcase(os.path.abspath(a.source)) for a in self._attachments}
        problems: list[str] = []
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            for path in files:
                key = os.path.normcase(os.path.abspath(path))
                if key in have:
                    continue
                if len(self._attachments) >= attachments.MAX_FILES:
                    problems.append(
                        f"At most {attachments.MAX_FILES} files can be attached; "
                        "the rest were left out.")
                    break
                try:
                    self._attachments.append(attachments.prepare(path))
                    have.add(key)
                except attachments.AttachmentError as e:
                    problems.append(str(e))
        finally:
            QApplication.restoreOverrideCursor()
        self._refresh_attach_bar()
        if problems:
            self._append(
                '<p style="color:#b45309;font-size:11px;margin:2px 0">📎 '
                + "<br>".join(_esc_html(p) for p in problems) + "</p>")

    def _remove_attachment(self, att) -> None:
        self._attachments = [a for a in self._attachments if a is not att]
        self._refresh_attach_bar()

    def _refresh_attach_bar(self) -> None:
        while self._attach_lay.count():
            item = self._attach_lay.takeAt(0)
            old = item.widget()
            if old is not None:
                # Off the bar now: deleteLater alone leaves it painted there
                # until the event loop next runs.
                old.setParent(None)
                old.deleteLater()
        for att in self._attachments:
            icon = "🖼" if att.kind.startswith(("picture", "scan")) else "📄"
            name = att.name if len(att.name) <= 36 else att.name[:33] + "…"
            chip = QPushButton(f"{icon} {name}   ✕")
            chip.setToolTip(
                f"{att.source}\n{att.kind}"
                + (f" · {att.detail}" if att.detail else "")
                + "\nClick to remove.")
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.setStyleSheet("""
                QPushButton {
                    background: #eef2ff; border: 1px solid #c7d2fe;
                    border-radius: 11px; color: #3730a3;
                    padding: 3px 10px; font-size: 11px;
                }
                QPushButton:hover {
                    background: #fee2e2; border-color: #fca5a5; color: #b91c1c;
                }
            """)
            chip.clicked.connect(lambda _=False, a=att: self._remove_attachment(a))
            self._attach_lay.addWidget(chip)
        self._attach_lay.addStretch(1)
        self._attach_bar.setVisible(bool(self._attachments))

    def _on_clear(self) -> None:
        """🗑: a fresh conversation -- the transcript and the attached files go."""
        self._clear_chat()
        self._attachments = []
        self._refresh_attach_bar()

    def eventFilter(self, obj, event):
        """Files dropped on the chat or on the input box become attachments."""
        kind = event.type()
        if kind in (QEvent.Type.DragEnter, QEvent.Type.DragMove, QEvent.Type.Drop):
            mime = event.mimeData()
            files = ([u.toLocalFile() for u in mime.urls() if u.isLocalFile()
                      and os.path.isfile(u.toLocalFile())]
                     if mime is not None and mime.hasUrls() else [])
            if files:
                if kind == QEvent.Type.Drop:
                    self._add_attachments(files)
                event.acceptProposedAction()
                return True
        return super().eventFilter(obj, event)

    def _append(self, html: str):
        self._chat.moveCursor(QTextCursor.End)
        self._chat.insertHtml(html)
        self._chat.moveCursor(QTextCursor.End)

    def _clear_chat(self):
        """Empty the transcript, and forget where the open answer started.

        The position is an offset into the document that just went away; left
        behind, the next answer would be written from a stale one.
        """
        self._chat.clear()
        self._ans_start = -1

    def _set_busy(self, busy: bool):
        self._inp_msg.setEnabled(not busy)
        self._btn_send.setEnabled(not busy)
        # Opening a saved answer replaces the chat, which would pull the
        # document out from under an answer still streaming into it.
        self._btn_history.setEnabled(not busy)
        self._btn_send.setText("⏳" if busy else "📤  Send")

    # ── Slots ─────────────────────────────────────────────────────────
    def _on_login(self):
        """Open the Claude Code OAuth flow in a console window of its own.

        `claude auth login` is the real subcommand. Plain `claude login` is not
        one, so the CLI read "login" as a prompt and opened a chat session: on a
        machine that had never signed in that happened to work, because the CLI
        runs the OAuth flow before any session, and on one already signed in it
        simply spent tokens on the word.

        The flow needs a console because a --windowed build has none, and it
        finishes in the browser, so the outcome is polled rather than awaited.
        """
        cli = find_claude_cli()
        try:
            if not cli:
                raise FileNotFoundError("claude")
            if sys.platform == "win32":
                subprocess.Popen(
                    [cli, "auth", "login"],
                    creationflags=subprocess.CREATE_NEW_CONSOLE,
                )
            else:
                subprocess.Popen([cli, "auth", "login"])
        except FileNotFoundError:
            self._on_auth_status({"state": "no_cli"})
            QMessageBox.warning(
                self, "Claude CLI not found",
                "Claude Code CLI is not installed on this machine, so there is "
                "nothing to sign in to.\n\n"
                f"{INSTALL_HINT}\n\n"
                "then click \U0001f511 Login again. No restart is needed.",
            )
            return

        self._auth_polls = 30          # ~2 min at 4 s, cut short once signed in
        self._auth_timer.start()
        self._refresh_auth_status()

    # ── Sign-in state ──────────────────────────────────
    def _refresh_auth_status(self):
        """Ask the CLI who is signed in. Cheap, and never more than one at once."""
        if not self._auth_worker.isRunning():
            self._auth_worker.start()

    def _poll_auth(self):
        """Re-read the state while a login console may still be open."""
        if self._auth_polls <= 0:
            self._auth_timer.stop()
            return
        self._auth_polls -= 1
        self._refresh_auth_status()

    def _on_auth_status(self, info: dict):
        """Paint the header badge from one `claude auth status` reply."""
        state = info.get("state", "unknown")
        if state == "in":
            self._auth_polls = 0
            self._auth_timer.stop()
            who = info.get("email") or info.get("authMethod") or "signed in"
            plan = info.get("subscriptionType") or ""
            text = f"✅  {who}" + (f"  ·  {plan}" if plan else "")
            tip = "Claude Code is signed in on this machine."
        elif state == "out":
            text = "⚠  not signed in"
            tip = ("Click \U0001f511 Login and finish the OAuth flow in the console "
                   "window that opens.")
        elif state == "no_cli":
            text = "⛔  Claude CLI not found"
            tip = ("Claude Code CLI is not installed on this machine.\n"
                   f"{INSTALL_HINT}\n"
                   "then click \U0001f511 Login.")
        else:
            text = "⋯  sign-in unknown"
            tip = info.get("detail") or "Could not read `claude auth status`."

        self._lbl_status.setText(text)
        self._lbl_status.setStyleSheet(
            _AUTH_STYLES.get(state, _AUTH_STYLES["unknown"]))
        self._lbl_status.setToolTip(tip)

    def _on_send(self):
        msg = self._inp_msg.text().strip()
        if not msg:
            return

        # Chế độ chẩn đoán / quick card / work package cần DB
        if self._mode in ("diagnose", "quickcard", "workpackage") and not self._db_path:
            self._append(
                '<p style="color:#dc2626;margin:4px 0">'
                '⚠️ Please select a DB file first.</p>'
            )
            return

        self._inp_msg.clear()
        # Web Ask answers from pages it can cite, and its tool set is the two
        # web tools only: an attached file has no place in it.
        attached = [] if self._mode == "web" else list(self._attachments)
        names = [a.name for a in attached]
        self._echo_user(msg, names)
        self._begin_turn(msg, self._mode, **({"attachments": names} if names else {}))
        if self._mode == "web" and self._attachments:
            self._append(
                '<p style="color:#94a3b8;font-size:11px;margin:2px 0">'
                '📎 Attached files are not used in Web Ask — they stay attached '
                'for the next question in another mode.</p>')
        # The previous answer's sources belong to the previous answer, and so
        # does anything the control band was still pointing at: the question
        # about to be sent is what the orb answers from here.
        self._clear_answer_sources()
        self._orb_controls.reset()
        # The orb highlight answers "where does this topic live in the DB", which
        # a web question is not asking: lighting it up would claim the plant's
        # documents had something to do with the answer.
        if self._mode != "web":
            self._highlight_search_hits(msg)

        system = self._inp_system.text().strip()
        domain_md = self._load_domain_md()

        if self._mode == "diagnose":
            self._diag_retried = False
            self._cur_symptom = msg
            self._diag_panel.set_analyzing(msg)
            diag_system = copilot.build_diagnosis_system_prompt(self._db_path, domain_md)
            merged_system = (diag_system + "\n" + system).strip()
            precedent = copilot.build_precedent_block(msg)   # hop ⑤ — đối chiếu ca cũ
            prompt = copilot.build_diagnosis_prompt(msg, precedent)
        elif self._mode == "quickcard":
            qc_system = copilot.build_quickcard_system_prompt(self._db_path, domain_md)
            merged_system = (qc_system + "\n" + system).strip()
            prompt = copilot.build_quickcard_prompt(msg)
        elif self._mode == "workpackage":
            wp_system = copilot.build_workpackage_system_prompt(self._db_path, domain_md)
            merged_system = (wp_system + "\n" + system).strip()
            prompt = copilot.build_workpackage_prompt(msg)
        elif self._mode == "web":
            # Nothing from the document DB goes in here, not even the domain
            # notes: this answer has to stand on pages it can show.
            self._web_retried = False
            self._web_question = msg
            web_system = web_research.build_web_system_prompt(
                date.today().isoformat())
            merged_system = (web_system + "\n" + system).strip()
            prompt = msg
        elif self._db_path:
            db_system = (
                f'Bạn là trợ lý kỹ thuật Nhà máy Nhiệt điện Van Phong 1 BOT.\n'
                f'File DB tài liệu: "{self._db_path}"\n\n'
                f'Để truy vấn DB, dùng lệnh Bash:\n'
                f'  {paths.db_query_cmd()} "{self._db_path}" "SQL query"\n\n'
                f'Ví dụ tìm tài liệu:\n'
                f'  {paths.db_query_cmd()} "{self._db_path}" "SELECT name,doc_number,system_code'
                f' FROM files WHERE id IN (SELECT rowid FROM files_fts WHERE files_fts MATCH'
                f" 'IDF*') AND name!='BASE_PATH' LIMIT 10\"\n\n"
                f'Ví dụ tìm nội dung (dùng khi làm báo cáo):\n'
                f'  {paths.db_query_cmd()} "{self._db_path}" "SELECT f.name,c.heading,c.content'
                f' FROM chunks_fts JOIN chunks c ON c.id=chunks_fts.rowid'
                f' JOIN files f ON f.id=c.file_id'
                f" WHERE chunks_fts MATCH 'IDF*' ORDER BY rank LIMIT 8\"\n\n"
                f'CHỈ dùng câu lệnh SELECT. Không chạy lệnh shell khác.\n'
            )
            if domain_md:
                db_system = domain_md + "\n\n" + db_system
            merged_system = (db_system + "\n" + system).strip()
            prompt = msg
        else:
            merged_system = system
            prompt = msg
        # The page_image command needs Bash, which make_options gives only with
        # a DB or a DCS folder; without one the agent has Read alone.
        prompt += attachments.prompt_block(
            attached, zoom=bool(self._db_path or self._dcs_folder))

        if self._mode == "web":
            options = self._web_options(merged_system)
        else:
            # Appended in every mode rather than made a mode of its own: a trip
            # is explained by the manual and asserted by the logic, and the
            # answer is only right when both are on the table. Empty when no
            # folder is set.
            options = make_options(system_prompt=self._with_tool_blocks(merged_system),
                                   db_path=self._db_path,
                                   dcs_folder=self._dcs_folder,
                                   read_paths=attachments.read_paths(attached))
        self._run_agent(prompt, options)

    def _web_options(self, system: str):
        """Options for web research: the two web tools and nothing else.

        db_path and dcs_folder are left out deliberately. They are what switch
        the agent's tool set to Bash, and a question about a standard has no
        business running shell commands -- so this is also the narrowest tool
        set any mode here hands out.
        """
        return make_options(system_prompt=system,
                            allowed_tools=["WebSearch", "WebFetch"])

    def _with_tool_blocks(self, system: str) -> str:
        """The system prompt plus the instructions for the lookups that apply:
        the control logic when a DCS folder is set, the page pictures when a
        document DB is. Each block is empty when its source is not loaded."""
        blocks = [b for b in (copilot.build_logic_block(self._dcs_folder),
                              copilot.build_page_block(self._db_path)) if b]
        return "\n".join([system, *blocks]).strip() if blocks else system

    def _run_trend_diagnosis(self, symptom: str, data_text: str):
        """📈 Trend Data: chẩn đoán kèm dữ liệu trend/log — tái dùng pipeline diagnose."""
        self._mode = "diagnose"
        self._show_diag_panel(True)

        n_lines = len([ln for ln in data_text.splitlines() if ln.strip()])
        attached = list(self._attachments)
        names = [a.name for a in attached]
        self._echo_user(f"📈 {symptom}  (+ {n_lines} lines of trend/log data)", names)
        self._begin_turn(symptom, "trend", trend_lines=n_lines,
                         **({"attachments": names} if names else {}))

        self._diag_retried = False
        self._cur_symptom = symptom
        self._diag_panel.set_analyzing(symptom)

        system = self._inp_system.text().strip()
        domain_md = self._load_domain_md()
        diag_system = copilot.build_diagnosis_system_prompt(self._db_path, domain_md)
        merged_system = (diag_system + "\n" + system).strip()
        options = make_options(system_prompt=self._with_tool_blocks(merged_system),
                               db_path=self._db_path,
                               dcs_folder=self._dcs_folder,
                               read_paths=attachments.read_paths(attached))

        precedent = copilot.build_precedent_block(symptom)
        trend = copilot.build_trend_block(data_text)
        prompt = copilot.build_diagnosis_prompt(symptom, precedent, trend)
        prompt += attachments.prompt_block(
            attached, zoom=bool(self._db_path or self._dcs_folder))
        self._run_agent(prompt, options)

    def _run_create_file(self, request: str, template: str) -> None:
        """📄 Create File: research the request, then fill a copy of the form.

        The agent is given the form's outline -- every field with an address --
        and answers with a JSON list of what goes where; _on_done writes the
        file. A PDF form is also opened to its Read, since the agent has to see
        a layout it is about to rebuild.
        """
        try:
            outline = form_fill.outline(template)
        except Exception as exc:                        # noqa: BLE001 -- a bad file
            self._mode = "chat"
            self._append(
                '<p style="color:#dc2626;margin:4px 0"><b>Could not read the form '
                f'{_esc_html(os.path.basename(template))}:</b> {_esc_html(exc)}</p>')
            return
        self._mode = "form"
        self._form_template = template
        self._form_outline = outline
        self._form_retried = False
        form_fill.mark_used(template)

        attached = list(self._attachments)
        names = [a.name for a in attached]
        self._echo_user(f"📄 {request}   ·   {os.path.basename(template)}", names)
        self._begin_turn(request, "form", template=os.path.basename(template),
                         **({"attachments": names} if names else {}))
        self._clear_answer_sources()
        self._orb_controls.reset()
        self._highlight_search_hits(request)

        system = self._inp_system.text().strip()
        form_system = form_fill.build_system_prompt(self._db_path, self._load_domain_md())
        merged_system = (form_system + "\n" + system).strip()
        prompt = form_fill.build_prompt(request, template, outline)
        prompt += attachments.prompt_block(attached, zoom=True)
        read = attachments.read_paths(attached)
        if form_fill.kind_of(template) == "pdf":
            read = [*read, template]
        options = make_options(system_prompt=self._with_tool_blocks(merged_system),
                               db_path=self._db_path,
                               dcs_folder=self._dcs_folder,
                               read_paths=read,
                               max_turns=form_fill.MAX_TURNS)
        self._run_agent(prompt, options)

    def _retry_form_json(self) -> None:
        """Ask once more for the JSON an answer left out, from that answer alone."""
        self._set_busy(True)
        self._orb.set_active(True)
        self._set_jarvis(2)
        self._append(
            '<p style="color:#94a3b8;margin:6px 0;font-size:11px">'
            '↻ The answer had no file content the app could read — asking for it…</p>'
        )
        prompt = form_fill.build_retry_prompt(
            self._resp_buffer, self._form_template, self._form_outline)
        self._resp_buffer = ""
        options = make_options(system_prompt="You return exact JSON and nothing else.")
        self._run_agent(prompt, options)

    def _render_form_from_buffer(self) -> str:
        """Write the filled form from the answer's JSON and open it. Returns the path, or ""."""
        spec = form_fill.extract_spec(self._resp_buffer)
        if not spec:
            self._append(
                '<p style="color:#dc2626;margin:6px 0">'
                '⚠️ Could not read the file content (JSON). Please try again.</p>'
            )
            return ""
        try:
            path, warnings = form_fill.fill(self._form_template, spec)
        except Exception as exc:                        # noqa: BLE001 -- shown, not raised
            self._append(
                '<p style="color:#dc2626;margin:6px 0"><b>File generation error:</b> '
                f'{_esc_html(exc)}</p>'
            )
            return ""
        self._append(
            '<p style="color:#166534;margin:6px 0">'
            f'✅ File created from {_esc_html(os.path.basename(self._form_template))}:'
            f'<br><b>{_esc_html(path)}</b></p>'
        )
        notes = [str(n) for n in (spec.get("notes") or []) if str(n).strip()]
        if warnings or notes:
            items = "".join(f"<li>{_esc_html(w)}</li>" for w in warnings + notes)
            self._append(
                '<p style="color:#b45309;margin:4px 0 0 0"><b>Check before use:</b></p>'
                f'<ul style="color:#b45309;margin:0 0 8px 0">{items}</ul>'
            )
        try:
            os.startfile(path)  # type: ignore[attr-defined]
        except Exception:
            pass
        return path

    def _on_generate_report(self, diagnosis: dict):
        """Panel yêu cầu sinh báo cáo KV-OP từ cây nguyên nhân.

        Cách C: Claude chỉ trả JSON nội dung (KHÔNG Bash, không sinh script) →
        app tự render .docx bằng report_helper trong _on_done.
        """
        self._mode = "report"
        self._echo_user("📝 Generate KV-OP report from diagnosis")
        symptom = str((diagnosis or {}).get("symptom") or "").strip()
        self._begin_turn(f"KV-OP report — {symptom}" if symptom else "KV-OP report",
                         "report")
        self._set_jarvis(3)

        prompt = copilot.build_report_content_prompt(diagnosis)
        system = (
            "Bạn là kỹ sư lập báo cáo vận hành Nhà máy Nhiệt điện Van Phong 1 BOT. "
            "Chỉ trả về JSON nội dung báo cáo, không viết script, không tạo file."
        )
        options = make_options(system_prompt=system)   # không db_path → không Bash
        self._run_agent(prompt, options)

    def _echo_user(self, msg: str, attached: list[str] | None = None):
        """Print the question as its own block and open a turn for the answer.

        Nothing is opened for the answer here: it is streamed as plain text and
        replaced by the rendered document in _finalize_answer, so the turn's
        start is recorded at the first thing that actually arrives.
        """
        self._set_busy(True)
        self._orb.set_active(True)
        self._set_jarvis(2)          # THINK — đang xử lý
        self._response_started = False
        self._resp_buffer = ""
        self._tool_counts = {}
        self._tool_calls = []
        self._cited_codes = frozenset()
        self._ans_start = -1
        self._append(chat_render.user_turn_html(msg, attached or ())
                     + chat_render.spacer_html(8))

    def _run_agent(self, prompt: str, options):
        self._stream_chars = 0
        self._stream_timer.start()        # bắt đầu nuôi orb intensity
        self._worker = AgentWorker(prompt, options)
        self._worker.text_chunk.connect(self._on_text_chunk)
        self._worker.tool_used.connect(self._on_tool_used)
        self._worker.tool_call.connect(self._on_tool_call)
        self._worker.done.connect(self._on_done)
        self._worker.error.connect(self._on_error)
        self._worker.start()

    def _mark_answer_start(self):
        """Remember where this answer begins, at the first thing it prints.

        Recorded lazily rather than in _echo_user because a retry runs the agent
        again without echoing anything, and it must get a region of its own
        instead of overwriting the answer above it.
        """
        if self._ans_start < 0:
            self._chat.moveCursor(QTextCursor.End)
            self._ans_start = self._chat.textCursor().position()

    def _on_text_chunk(self, text: str):
        self._resp_buffer += text
        self._stream_chars += len(text)   # nuôi orb intensity (throttle 200ms)
        # Streamed as plain text on purpose: markdown cannot be rendered from a
        # half-arrived table or heading. _finalize_answer replaces this whole
        # region with the rendered document once the answer is complete.
        self._mark_answer_start()
        safe = (text.replace("&", "&amp;")
                    .replace("<", "&lt;")
                    .replace(">", "&gt;")
                    .replace("\n", "<br>"))
        self._append(f'<span style="color:#1e293b">{safe}</span>')

    def _on_tool_used(self, tool_name: str):
        """Count the call, and show it on a line of its own while it happens.

        The line is live feedback only -- it sits in the region _finalize_answer
        replaces, and comes back as a single chip above the answer. It used to be
        appended into the answer's own paragraph, which put one ``⚙ Bash`` per
        call in front of the first word of the reply.
        """
        self._tool_counts[tool_name] = self._tool_counts.get(tool_name, 0) + 1
        self._mark_answer_start()
        self._append(
            f'<p style="color:#b45309;font-size:11px;margin:1px 0">'
            f'⚙️ {tool_name}</p>'
        )

    def _on_tool_call(self, tool_name: str, args: dict):
        """Keep the call with its arguments — the record the source audit reads.

        A cheap append per call and nothing on screen: _on_tool_used already
        shows that the tool ran. What this adds is *what it ran on*, so a cited
        page can be checked against the pages actually fetched.
        """
        self._tool_calls.append((tool_name, args if isinstance(args, dict) else {}))
        # The turn keeps its own copy: a web retry empties _tool_calls for the
        # audit, but the history should show every call the question cost.
        if self._turn is not None:
            self._turn["tools"].append(
                (tool_name, args if isinstance(args, dict) else {}))

    def _finalize_answer(self):
        """Swap the streamed plain text for the rendered document.

        One replacement over the region the answer occupies: the markdown is
        only complete now, and re-rendering per chunk would reflow the pane on
        every keystroke of output.
        """
        # Each attempt at the turn ends here exactly once (done or error), so
        # this is where its text joins the turn -- including an attempt a retry
        # is about to follow, which stays on screen above the retried one.
        if self._turn is not None and self._resp_buffer.strip():
            self._turn["parts"].append(self._resp_buffer)
        if self._ans_start < 0:
            return
        # A panel mode ends its answer with a ```json``` block that the panel
        # beside this pane renders in full, so printing the block here as well
        # showed the same result twice -- once as a diagnosis tree, once as raw
        # JSON long enough to bury the recommendations above it.
        #
        # Taken out of the display only, and only once the block has parsed: a
        # block that did not parse is exactly the one worth leaving on screen,
        # because then the chat is the only place the answer exists. The buffer
        # itself is never touched -- _on_done parses it after this runs, and
        # the reformat retry is built from it.
        text = self._resp_buffer
        grab = _PANEL_JSON.get(self._mode)
        stripped = grab is not None and grab(text) is not None
        if stripped:
            text = copilot.strip_json_fences(text)
        body = chat_render.markdown_to_html(text, self._cited_codes,
                                            code_block=self._logic_block)
        if stripped and not body:
            # The reformat retry answers with the block and nothing else, so
            # there is no prose left once it goes. Say where the result went
            # rather than leave the turn looking like it failed.
            body = ('<p style="color:#94a3b8;margin:4px 0;font-size:11px">'
                    'Result rendered in the panel.</p>')
        if not body and not self._tool_counts:
            self._ans_start = -1
            return
        cursor = self._chat.textCursor()
        cursor.setPosition(self._ans_start)
        cursor.movePosition(QTextCursor.End, QTextCursor.KeepAnchor)
        cursor.removeSelectedText()
        cursor.insertHtml(
            chat_render.tool_chip_html(self._tool_counts)
            + body
            + chat_render.spacer_html(14)
        )
        self._ans_start = -1
        self._chat.moveCursor(QTextCursor.End)

    def _on_done(self):
        self._stream_timer.stop()
        self._stream_chars = 0
        self._set_busy(False)
        self._orb.set_active(False)
        self._set_jarvis(1)          # FOCUS — hoàn thành
        self._schedule_idle()        # vài giây sau tự về REST
        self._inp_msg.setFocus()
        # Sources first: it resolves the cited codes against the DB, and only a
        # code that resolved is worth turning into a link in the text below.
        if self._mode == "web":
            # A web answer rests on pages, not on this plant's drawings. Marking
            # the orb and counting "cited documents" here would claim the
            # documents had something to do with it, the same reason the search
            # highlight is skipped when the question is sent.
            self._cited_codes = frozenset()
        else:
            self._show_answer_sources()  # orb marks the documents cited
        self._finalize_answer()

        # Chẩn đoán: parse khối JSON cây nguyên nhân → đổ vào panel
        if self._mode == "diagnose":
            data = copilot.extract_diagnosis_json(self._resp_buffer)
            if not data and not self._diag_retried:
                # #3 — parse fail: nhắc Claude xuất lại đúng JSON (1 lần)
                self._diag_retried = True
                self._retry_diagnosis_json()
                return
            if data:
                if not data.get("symptom"):
                    data["symptom"] = self._cur_symptom
                data = copilot.verify_diagnosis(self._db_path, data)  # #1
                copilot.append_history(data)                          # #5 lưu lịch sử
                self._diag_panel.refresh_history()
                # Diagnosis carries section, quote and a verified flag, none of
                # which a scraped code has; replace the shallow cards with it.
                self._sources_panel.set_sources(_diagnosis_sources(data))
            self._diag_panel.set_diagnosis(data or {})
            self._end_turn(extra={"diagnosis": data} if data else None)
        elif self._mode == "report":
            self._mode = "chat"
            self._end_turn(output_path=self._render_report_from_buffer())
        elif self._mode == "quickcard":
            self._mode = "chat"
            self._end_turn(output_path=self._render_quickcard_from_buffer())
        elif self._mode == "workpackage":
            self._mode = "chat"
            self._end_turn(output_path=self._render_workpackage_from_buffer())
        elif self._mode == "form":
            if form_fill.extract_spec(self._resp_buffer) is None and not self._form_retried:
                self._form_retried = True
                self._retry_form_json()
                return
            self._mode = "chat"
            self._end_turn(output_path=self._render_form_from_buffer())
        elif self._mode == "web":
            # Stays in web mode: unlike a report or a card, a web question is
            # something people ask several of in a row. Ends the turn itself,
            # unless it is asking again for sources.
            self._finish_web_answer()
        else:
            self._end_turn()

    # ── Web research ──────────────────────────────────────────────────
    def _finish_web_answer(self) -> None:
        """Check the answer's citations against what the agent actually opened.

        Three outcomes, and the difference between them is the point of the mode:
        every cited page was opened, some were cited without being opened, or
        nothing was cited at all. Only the last one is worth asking again for --
        a partly-sourced answer is still useful once the app says which parts to
        take on trust.
        """
        sources = web_research.extract_sources(self._resp_buffer)
        fetched, queries = web_research.tool_urls(self._tool_calls)

        if not sources and not self._web_retried:
            self._web_retried = True
            self._retry_web_sources()
            return

        audited = web_research.audit(sources, fetched)
        line, level = web_research.verdict(audited, queries, fetched)
        colour = {"ok": "#166534", "warn": "#b45309"}.get(level, "#dc2626")
        mark = {"ok": "✅", "warn": "⚠"}.get(level, "⚠")
        safe = line.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        self._append(
            f'<p style="color:{colour};font-size:11px;margin:2px 0 10px 0">'
            f'{mark} {safe}</p>'
        )

        # Cards carry the audit per source, where the single line above can only
        # carry the count. A page nobody opened says so on its own card.
        cards = [
            CitedSource(code=self._source_label(s), url=s.url,
                        verified=s.opened, quote=s.note)
            for s in audited
        ]
        self._sources_panel.set_sources(cards)
        self._end_turn(extra={"verdict": line, "level": level,
                              "sources": [c._asdict() for c in cards]})

    @staticmethod
    def _source_label(src) -> str:
        """"[n] Title" for a card head, falling back to the domain."""
        title = (src.title or src.domain or src.url)[:120]
        return f"[{src.n}] {title}" if src.n else title

    def _retry_web_sources(self) -> None:
        """Ask once more when an answer came back with no sources at all.

        A fresh agent run, so the question and the answer so far both have to go
        back in the prompt -- each query() is its own session and remembers
        nothing of the one before it.
        """
        self._set_busy(True)
        self._orb.set_active(True)
        self._set_jarvis(1)
        self._append(
            '<p style="color:#94a3b8;margin:6px 0;font-size:11px">'
            '↻ That answer cited nothing — asking again, with sources…</p>'
        )
        prompt = web_research.build_retry_prompt(
            self._web_question, self._resp_buffer)
        self._resp_buffer = ""
        # All three belong to the attempt being replaced: the audit must see
        # only the pages this run opens, and the tool chip above the retried
        # answer must not count the first run's calls a second time.
        self._tool_calls = []
        self._tool_counts = {}
        options = self._web_options(
            web_research.build_web_system_prompt(date.today().isoformat()))
        self._run_agent(prompt, options)

    def _render_workpackage_from_buffer(self) -> str:
        """Parse JSON work package → app render .docx → mở file. Returns the path, or ""."""
        wp = copilot.extract_workpackage_json(self._resp_buffer)
        if not wp:
            self._append(
                '<p style="color:#dc2626;margin:6px 0">'
                '⚠️ Could not read work package content (JSON). Please try again.</p>'
            )
            return ""
        try:
            path = copilot.render_workpackage(wp)
        except Exception as e:
            safe = str(e).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            self._append(
                f'<p style="color:#dc2626;margin:6px 0"><b>Work package generation error:</b> {safe}</p>'
            )
            return ""
        safe_path = path.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        self._append(
            f'<p style="color:#166534;margin:6px 0">'
            f'✅ Work package created:<br><b>{safe_path}</b></p>'
        )
        try:
            os.startfile(path)  # type: ignore[attr-defined]
        except Exception:
            pass
        return path

    def _render_quickcard_from_buffer(self) -> str:
        """Parse JSON thẻ tra cứu → app render .docx → mở file. Returns the path, or ""."""
        card = copilot.extract_quickcard_json(self._resp_buffer)
        if not card:
            self._append(
                '<p style="color:#dc2626;margin:6px 0">'
                '⚠️ Could not read card content (JSON). Please try again.</p>'
            )
            return ""
        try:
            path = copilot.render_quickcard(card)
        except Exception as e:
            safe = str(e).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            self._append(
                f'<p style="color:#dc2626;margin:6px 0"><b>Card generation error:</b> {safe}</p>'
            )
            return ""
        safe_path = path.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        self._append(
            f'<p style="color:#166534;margin:6px 0">'
            f'✅ Quick reference card created:<br><b>{safe_path}</b></p>'
        )
        try:
            os.startfile(path)  # type: ignore[attr-defined]
        except Exception:
            pass
        return path

    def _render_report_from_buffer(self) -> str:
        """Cách C: parse JSON nội dung báo cáo → app render .docx → mở file. Returns the path, or ""."""
        rep = copilot.extract_report_json(self._resp_buffer)
        if not rep:
            self._append(
                '<p style="color:#dc2626;margin:6px 0">'
                '⚠️ Could not read report content (JSON). Please try again.</p>'
            )
            return ""
        try:
            path = copilot.render_report(rep)
        except Exception as e:
            safe = str(e).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            self._append(
                f'<p style="color:#dc2626;margin:6px 0"><b>Report generation error:</b> {safe}</p>'
            )
            return ""
        safe_path = path.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        self._append(
            f'<p style="color:#166534;margin:6px 0">'
            f'✅ KV-OP report created:<br><b>{safe_path}</b></p>'
        )
        try:
            os.startfile(path)  # type: ignore[attr-defined]
        except Exception:
            pass
        return path

    def _retry_diagnosis_json(self):
        """#3 — yêu cầu Claude định dạng lại khối JSON từ câu trả lời trước."""
        self._set_busy(True)
        self._orb.set_active(True)
        self._set_jarvis(2)
        self._append(
            '<p style="color:#94a3b8;margin:6px 0;font-size:11px">'
            '↻ Reformatting result…</p>'
        )
        self._append('<p style="color:#166534;margin:2px 0"><b>Assistant:</b> ')
        prompt = copilot.build_retry_json_prompt(self._resp_buffer)
        self._resp_buffer = ""
        options = make_options(system_prompt="Bạn là trợ lý định dạng JSON chính xác.")
        self._run_agent(prompt, options)

    def _on_error(self, msg: str):
        # Render whatever did arrive before the error, and close the region:
        # left open, the next answer would replace from here and take the error
        # message down with it.
        self._finalize_answer()
        safe = msg.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        safe = safe.replace("\n", "<br>")   # keep the CLI's output lines apart
        self._append(
            f'<p style="color:#dc2626;margin:4px 0"><b>Error:</b> {safe}</p>'
        )
        self._stream_timer.stop()
        self._stream_chars = 0
        self._set_busy(False)
        self._orb.set_active(False)
        self._set_jarvis(4)          # OVERLOAD — lỗi
        self._schedule_idle(8000)    # lỗi giữ lâu hơn rồi mới về REST
        # Kept only when part of an answer arrived before the error; a turn
        # that failed before saying anything holds nothing worth reopening.
        self._end_turn(status="error", error=msg)

    # ── History ───────────────────────────────────────────────────────
    def _begin_turn(self, question: str, mode: str, **extra) -> None:
        """Open the record of one question; _end_turn files it."""
        web = mode == "web"
        self._turn = {
            "asked_at": time.time(),
            "mode": mode,
            "question": question,
            # A web answer never reads the document DB, so it is not tied to one.
            "db_path": "" if web else self._db_path,
            "dcs_folder": "" if web else self._dcs_folder,
            "parts": [],
            "tools": [],
            "extra": extra,
        }

    def _end_turn(self, status: str = "ok", error: str = "",
                  output_path: str = "", extra: dict | None = None) -> None:
        """File the turn just answered in the history.

        The cited documents are resolved here, with the revision each is at
        now, so that reopening the answer later can tell whether any of them
        has been superseded since.
        """
        turn, self._turn = self._turn, None
        if turn is None:
            return
        answer = "\n\n".join(turn["parts"]).strip()
        if not answer:
            return

        db = turn["db_path"]
        cited: list[dict] = []
        mtime = None
        if db:
            try:
                mtime = os.path.getmtime(db)
            except OSError:
                pass
            codes = _extract_doc_codes(answer)
            pairs = (_resolve_cited_sources(self._doc_lookup, codes)
                     if codes and db == self._db_path else [])[:_CITED_KEEP]
            revs = history.cited_revisions(db, [p for _, p in pairs])
            for code, path in pairs:
                doc_id, rev = revs.get(path, ("", ""))
                cited.append({"code": code, "path": path,
                              "doc_id": doc_id, "revision": rev})

        rec = {
            "asked_at": turn["asked_at"],
            "mode": turn["mode"],
            "question": turn["question"],
            "answer": answer,
            "status": status,
            "error": (error or "")[:4000],
            "seconds": round(time.time() - turn["asked_at"], 1),
            "db_path": db,
            "db_mtime": mtime,
            "dcs_folder": turn["dcs_folder"],
            "cited": cited,
            "tools": turn["tools"],
            "output_path": output_path or "",
            "extra": {**turn["extra"], **(extra or {})},
        }
        try:
            history.save(rec)
        except Exception as exc:
            self._append(
                '<p style="color:#b45309;font-size:11px;margin:2px 0 8px 0">'
                f'⚠ This answer was not saved to History: {_esc_html(exc)}</p>'
            )

    def _open_history(self) -> None:
        if self._history_popup is None:
            self._history_popup = HistoryPopup(_PREFIX_ICONS, self)
            self._history_popup.opened.connect(self._show_saved_turn)
        self._history_popup.show_above(self._btn_history, self._chat.width())

    def _busy(self) -> bool:
        return self._worker is not None and self._worker.isRunning()

    def _show_saved_turn(self, turn_id: int) -> None:
        """Put a saved question and its answer back in the chat, at no cost.

        The answer is shown as it was given. What may have changed since is said
        under it: a cited document that has a newer revision now, or a DB that
        is no longer where it was.
        """
        if self._busy():
            return
        try:
            rec = history.load(turn_id)
        except Exception as exc:
            QMessageBox.warning(self, "History", f"Could not open this answer:\n{exc}")
            return
        if rec is None:
            return

        mode = rec.get("mode") or "chat"
        answer = rec.get("answer") or ""
        extra = rec.get("extra") or {}
        db = rec.get("db_path") or ""

        self._clear_chat()
        self._clear_answer_sources()
        self._orb_controls.reset()

        when = datetime.fromtimestamp(rec["asked_at"]).strftime("%d-%m-%Y %H:%M")
        where = (os.path.basename(db) if db
                 else "the web" if mode == "web" else "no DB")
        self._append(
            '<p style="color:#94a3b8;font-size:11px;margin:0 0 6px 0">'
            f'🕘 Saved answer · {_esc_html(when)} · {_esc_html(where)}</p>'
        )
        self._append(chat_render.user_turn_html(rec.get("question") or "",
                                                extra.get("attachments") or ())
                     + chat_render.spacer_html(8))

        # Code links and orb markers resolve against the DB loaded now, the
        # same as for a fresh answer.
        if mode == "web":
            self._cited_codes = frozenset()
        else:
            self._show_answer_sources(answer)

        grab = _PANEL_JSON.get(mode)
        text = answer
        if grab is not None and grab(answer) is not None:
            text = copilot.strip_json_fences(answer)
        body = chat_render.markdown_to_html(text, self._cited_codes,
                                            code_block=self._logic_block)
        counts = dict(Counter(name for name, _args in (rec.get("tools") or [])))
        self._append(chat_render.tool_chip_html(counts) + body
                     + chat_render.spacer_html(8))

        notes: list[str] = []
        if rec.get("status") != "ok":
            notes.append(
                '<p style="color:#b45309;font-size:11px;margin:2px 0">'
                f'⚠ This answer ended with an error: {_esc_html(rec.get("error") or "")}</p>')

        out = rec.get("output_path") or ""
        if out:
            if os.path.exists(out):
                href = QUrl.fromLocalFile(out).toString()
                notes.append(
                    '<p style="color:#166534;font-size:12px;margin:2px 0">'
                    f'📄 <a href="{_esc_html(href)}" style="color:#2563eb">'
                    f'{_esc_html(out)}</a></p>')
            else:
                notes.append(
                    '<p style="color:#94a3b8;font-size:11px;margin:2px 0">'
                    f'📄 The file it made is no longer at {_esc_html(out)}</p>')

        if mode == "web" and extra.get("verdict"):
            colour = {"ok": "#166534", "warn": "#b45309"}.get(extra.get("level"), "#dc2626")
            notes.append(f'<p style="color:{colour};font-size:11px;margin:2px 0">'
                         f'{_esc_html(extra["verdict"])}</p>')
            cards = []
            for s in extra.get("sources") or []:
                try:
                    cards.append(CitedSource(**s))
                except TypeError:
                    pass
            self._sources_panel.set_sources(cards)

        diag = extra.get("diagnosis")
        if isinstance(diag, dict) and diag.get("causes"):
            self._show_diag_panel(True)
            self._diag_panel.set_diagnosis(diag)
            self._sources_panel.set_sources(_diagnosis_sources(diag))
        elif self._mode != "diagnose":
            # A cause tree left open from another saved diagnosis is not this
            # answer's; in Diagnose mode the panel is the mode's own and stays.
            self._show_diag_panel(False)

        if db:
            if self._db_path and os.path.normcase(db) != os.path.normcase(self._db_path):
                notes.append(
                    '<p style="color:#94a3b8;font-size:11px;margin:2px 0">'
                    f'Answered from {_esc_html(os.path.basename(db))}, not the DB '
                    'loaded now.</p>')
            fresh = history.freshness(db, rec.get("cited") or [])
            if fresh.error == "missing":
                notes.append(
                    '<p style="color:#94a3b8;font-size:11px;margin:2px 0">'
                    f'The DB this answer came from is no longer at {_esc_html(db)}, '
                    'so its documents could not be re-checked.</p>')
            elif fresh.error:
                notes.append(
                    '<p style="color:#94a3b8;font-size:11px;margin:2px 0">'
                    f'Could not re-check the cited documents: {_esc_html(fresh.error)}</p>')
            elif fresh.newer:
                items = ", ".join(
                    f"{code} Rev {then or '?'} → {now}" for code, then, now in fresh.newer[:8])
                more = f" and {len(fresh.newer) - 8} more" if len(fresh.newer) > 8 else ""
                n = len(fresh.newer)
                notes.append(
                    '<p style="color:#b45309;font-size:12px;margin:4px 0">'
                    f'⚠ {n} cited document{"s have" if n > 1 else " has"} a newer '
                    f'revision than when this was answered: {_esc_html(items)}{more}. '
                    'The answer may be out of date.</p>')
            elif fresh.checked:
                n = fresh.checked
                notes.append(
                    '<p style="color:#166534;font-size:11px;margin:2px 0">'
                    f'✓ The {n} cited document{"s are" if n > 1 else " is"} still at '
                    'the latest revision.</p>')

        links = []
        if mode in _REASKABLE:
            links.append(f'<a href="hist:ask:{turn_id}" style="color:#2563eb">'
                         '↻ Ask again</a>')
        n_tools = len(rec.get("tools") or [])
        if n_tools:
            links.append(f'<a href="hist:tools:{turn_id}" style="color:#2563eb">'
                         f'🔎 Show the {n_tools} tool call{"s" if n_tools > 1 else ""}</a>')
        if links:
            notes.append('<p style="font-size:12px;margin:6px 0">'
                         + " &nbsp;·&nbsp; ".join(links) + '</p>')

        if notes:
            self._append("".join(notes) + chat_render.spacer_html(10))
        self._chat.moveCursor(QTextCursor.Start)

    def _on_history_link(self, href: str) -> None:
        """hist:ask:<id> asks the saved question again; hist:tools:<id> lists
        the calls the saved answer made."""
        try:
            _scheme, action, tid = href.split(":", 2)
            rec = history.load(int(tid))
        except Exception:
            return
        if rec is None:
            return
        if action == "ask":
            if self._busy():
                return
            mode = rec.get("mode") or "chat"
            self._mode = mode
            self._show_diag_panel(mode == "diagnose")
            self._inp_msg.setText(rec.get("question") or "")
            self._on_send()
        elif action == "tools":
            lines = [_tool_line(name, args if isinstance(args, dict) else {})
                     for name, args in (rec.get("tools") or [])]
            rows = "".join(
                f'<p style="font-family:Consolas,monospace;font-size:11px;'
                f'color:#334155;margin:1px 0">{i}. {_esc_html(line)}</p>'
                for i, line in enumerate(lines, 1))
            self._chat.moveCursor(QTextCursor.End)
            self._append(
                '<p style="color:#475569;font-size:11px;margin:6px 0 2px 0">'
                f'<b>Tool calls ({len(lines)})</b></p>' + rows
                + chat_render.spacer_html(10))
