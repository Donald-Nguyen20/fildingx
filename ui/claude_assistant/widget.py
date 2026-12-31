"""ui/claude_assistant/widget.py — Chat UI dùng claude_agent_sdk (Claude Code session)."""
from __future__ import annotations

import dataclasses
import functools
import glob
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from collections import Counter
from contextlib import closing, contextmanager
from datetime import date, datetime
from typing import NamedTuple

import paths
from core import app_data, cited_place, llm_config

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QSplitter, QButtonGroup,
    QPushButton, QToolButton, QLabel, QLineEdit, QFileDialog, QMenu,
    QDialog, QMessageBox, QSizePolicy, QTextBrowser, QApplication,
)
from PySide6.QtCore import Qt, QEvent, QSize, QTimer, QThread, QUrl, Signal
from PySide6.QtGui import (
    QActionGroup, QDesktopServices, QFont, QFontMetrics, QIcon, QKeySequence,
    QTextBlockFormat, QTextCharFormat, QTextCursor,
)

from ui import icons
from ui.claude_assistant.agent import make_options
from ui.claude_assistant.cli_locator import INSTALL_HINT, find_claude_cli
from ui.claude_assistant.worker import OUT_OF_TURNS, AgentWorker
from ui.claude_assistant.animations import PulsingOrb
from ui.claude_assistant.diagnosis_panel import DiagnosisPanel
from ui.claude_assistant.history_popup import HistoryPopup, turn_icon_and_text
from ui.claude_assistant import (answer_check, attachments, chat_render, citations,
                                 copilot, dcs_files, file_edit, form_fill, history,
                                 new_files, own_lookup, proposal_ask, sheet_pictures,
                                 tool_steps, trend_chart, web_research)
from ui.claude_assistant.conversation import Conversation
from ui.claude_assistant.create_file_dialog import CreateFileDialog
from ui.claude_assistant.edit_dialog import EditDialog
from ui.claude_assistant.page_viewer import PageViewer
from ui.claude_assistant.proposal_dialog import ProposalDialog
from ui.claude_assistant.trend_dialog import TrendDataDialog
from ui.logic_sheet import LogicSheetWindow


def _local_files(mime) -> list[str]:
    """The files a drop or the clipboard names; none for a folder or a web link."""
    if mime is None or not mime.hasUrls():
        return []
    return [u.toLocalFile() for u in mime.urls()
            if u.isLocalFile() and os.path.isfile(u.toLocalFile())]


def _is_picture(mime) -> bool:
    """A picture and no text: Excel puts a picture of the copied cells beside
    their text, and there the text is what is wanted in a question."""
    return (mime is not None and mime.hasImage()
            and not (mime.hasFormat("text/plain") and mime.text().strip()))


def _is_attachable(mime) -> bool:
    return bool(_local_files(mime)) or _is_picture(mime)


def _load_saved() -> dict:
    """What was chosen in the tab: the DB, the DCS folder, the model and its effort."""
    try:
        with open(paths.CLAUDE_DB_FILE, "r", encoding="utf-8") as f:
            saved = json.load(f)
    except Exception:
        return {}
    return saved if isinstance(saved, dict) else {}


def _load_saved_paths() -> dict:
    """Đọc các đường dẫn đã lưu, bỏ đường dẫn không còn tồn tại."""
    return {k: v for k, v in _load_saved().items()
            if v and isinstance(v, str) and os.path.exists(v)}


def _save_choice(key: str, value: str):
    """Keep ONE choice, and every other one in the file as it is."""
    saved = _load_saved()
    saved[key] = value
    try:
        with open(paths.CLAUDE_DB_FILE, "w", encoding="utf-8") as f:
            json.dump(saved, f, ensure_ascii=False, indent=2)
    except Exception:
        pass

# Workspace splitter columns: modes | chat | diagnosis.
#
# A column between the modes and the chat held the orb until 2026-12-24, and
# for a day after it a list of the evidence behind an answer. Neither earned
# the room: the orb drew the DB as a picture nobody could check anything
# against, at a full CPU core while the tab was open, and the evidence list
# repeated what the answer already carries -- its document codes are links,
# the chip above it counts the lookups, a diagnosis has its own panel.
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
_CHAT_COL_W = 1000
# Chat and diagnosis split what is left when the diagnosis column is open.
_CHAT_COL_W_DIAG = 700
_DIAG_COL_W = 400

# Column width less its 14px side margins and the DB label's own 8px padding
# and 1px border.
_DB_NAME_W = _MODES_COL_W - 48

# (emoji, icon, label, input prefix, mode) for the mode column. The tiles draw
# the icon (ui/icons.py); the emoji is what the History list writes in front of
# a question one of the prefix buttons asked.
_ACTIONS = [
    ("🔍", "search",         "Find Docs",   "Find in document DB about: ",    "chat"),
    ("📝", "clipboard-list", "Make Report", "Create operation report about: ", "chat"),
    ("🔬", "stethoscope",    "Diagnose",    "",                                "diagnose"),
    ("💬", "message-circle", "Ask",         "",                                "chat"),
    ("📇", "id-card",        "Quick Card",  "",                                "quickcard"),
    ("🔧", "wrench",         "Work Pack",   "",                                "workpackage"),
    # Beside Work Pack, the other mode that ends in a file: this one in a form
    # of the user's own (form_fill.py), picked in a dialog of its own.
    ("📄", "file-plus",      "Create File", "",                                "form"),
    ("📈", "trending-up",    "Trend Data",  "",                                "trend"),
    # An Ask as well: the steps are said in the user's own words, and the agent tries
    # them on the DCS logic (proposal_ask.py).
    ("☑", "list-checks",     "Check Proposal",
     "Check this proposal against the DCS logic: ",                            "chat"),
    # The one mode that does not read this plant's documents at all: it answers
    # from the live web and has to show where each sentence came from. Last in
    # the list on purpose, so it sits apart from the modes that read the DB.
    ("🌐", "globe",          "Web Ask",     "",                                "web"),
]

# What each mode is for, and the hint in the empty input box while its tile is
# lit. Those that start from a dialog have no hint of their own.
_MODE_HELP = {
    "Find Docs":   ("List the documents about a subject",
                    "Find documents about… (Enter to send)"),
    "Make Report": ("An operation report on a subject, written in the chat",
                    "What the report is about… (Enter to send)"),
    "Diagnose":    ("From a symptom to its likely causes, each with its evidence",
                    "Describe the fault symptom… (Enter to diagnose)"),
    "Ask":         ("Ask the plant's documents anything. The next question may "
                    "follow up on the last answer",
                    "Type a question… (Enter to send)"),
    "Quick Card":  ("One page to carry to the machine: ratings, set points, faults "
                    "— a Word file", "Enter equipment name… (Enter to build card)"),
    "Work Pack":   ("What a job needs: procedures, drawings, set points, parts "
                    "— a Word file",
                    "Describe the job… e.g. Replace IDF-A bearing (Enter to build package)"),
    "Create File": ("Fill in a form of your own from the documents", ""),
    "Trend Data":  ("Draw exported trends with their alarm and trip levels, and "
                    "have them analysed", ""),
    "Check Proposal": ("Say in your own words what you want to do. It is tried on the DCS "
                       "logic: what trips, runs back or is refused (feedwater pumps, "
                       "mills, Hold, load changes)",
                       "Describe the proposal… e.g. run all three feed pumps at 600 MW "
                       "(Enter to send)"),
    "Web Ask":     ("Answers from the internet, not from the document DB, each with "
                    "its source", "Ask the internet… answers come back with sources (Enter to send)"),
}

# The tile each mode lights. Find Docs, Make Report and Check Proposal put words
# in front of an Ask, so once their question has gone it is Ask that is lit; a
# KV-OP report is made from a diagnosis, under Diagnose.
_MODE_TILE = {"chat": "Ask", "diagnose": "Diagnose", "report": "Diagnose",
              "quickcard": "Quick Card", "workpackage": "Work Pack",
              "form": "Create File", "trend": "Trend Data",
              "web": "Web Ask"}

# (prefix, icon) of the buttons that put an instruction in front of a question,
# so the history list can show the icon in its place.
_PREFIX_ICONS = tuple((prefix, emoji) for emoji, _i, _l, prefix, _m in _ACTIONS if prefix)
_FIND_DOCS, _CHECK_PROPOSAL = (next(prefix for _e, _i, label, prefix, _m in _ACTIONS if label == name)
                               for name in ("Find Docs", "Check Proposal"))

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
    "chat":        file_edit.extract,       # changes to an attached file (EditDialog)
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


# Given the full width of the column and its own accent colour rather than a
# slot in the grid: it is the mode the tab opens in and the one every other mode
# falls back to when it finishes or is refused.
_PRIMARY_MODE = "Ask"

# Tile geometry, from proposal E: a 44px primary over a 2-column grid of 52px
# tiles with 7px between them.
_MODE_PRIMARY_H = 44
_MODE_TILE_H = 52
_MODE_GAP = 7
_MODE_ICON_PX = 18

# Light chrome, slate on white: white tiles on the #f1f5f9 rail, labels in
# slate-600. The mode in use is lit in teal -- the primary in the full accent
# gradient, a tile in a teal tint -- so the column says which mode the next
# question goes to; it used to light Ask whatever the mode. Hover borrows a
# lighter teal. Every label clears 4.5:1 on its own fill.
_MODE_STYLE = """
    QToolButton {
        background: #ffffff; color: #475569;
        border: 1px solid #e2e8f0; border-radius: 10px;
        font-size: 11px; padding: 0 3px;
    }
    QToolButton:hover   { background: #f0fdfa; border-color: #5eead4;
                          color: #0f766e; }
    QToolButton:pressed { background: #ccfbf1; }
    QToolButton:checked { background: #ccfbf1; border: 1px solid #14b8a6;
                          color: #115e59; font-weight: 600; }
"""
_MODE_INK, _MODE_INK_ON = "#475569", "#115e59"

_PRIMARY_MODE_STYLE = """
    QPushButton {
        background: #ffffff; color: #0f766e;
        border: 1px solid #5eead4; border-radius: 10px;
        font-size: 14px; font-weight: 600;
    }
    QPushButton:hover   { background: #f0fdfa; }
    QPushButton:checked {
        background: qlineargradient(x1: 0, y1: 0, x2: 0, y2: 1,
                                    stop: 0 #2ad0b8, stop: 1 #17a894);
        color: #05201c; border: none;
    }
    QPushButton:checked:hover {
        background: qlineargradient(x1: 0, y1: 0, x2: 0, y2: 1,
                                    stop: 0 #43e0c8, stop: 1 #1cbda6);
    }
"""
_PRIMARY_INK, _PRIMARY_INK_ON = "#0f766e", "#05201c"

_DB_BTN_STYLE = """
    QPushButton {
        background: #ffffff; color: #2563eb;
        border: 1px solid #cbd5e1; border-radius: 5px; font-size: 12px;
        padding: 0 8px;
    }
    QPushButton:hover { background: #eff6ff; color: #1d4ed8;
                        border-color: #93c5fd; }
"""
_DB_BTN_INK = "#2563eb"

# The header's icon buttons (the extra instructions): flat until hovered, tinted
# while open. Padding 0, or the theme's own QToolButton padding pushes a 16px
# icon out of a 30px button and it draws nothing.
_HEADER_BTN_STYLE = """
    QToolButton { background: transparent; border: 1px solid transparent;
                  border-radius: 6px; padding: 0; }
    QToolButton:hover   { background: #eef2ff; border-color: #c7d2fe; }
    QToolButton:checked { background: #e0e7ff; border-color: #a5b4fc; }
"""

# The model button: words, and the arrow of a button that opens a menu.
_MODEL_BTN_STYLE = """
    QToolButton { background: transparent; border: 1px solid transparent;
                  border-radius: 6px; padding: 0 18px 0 8px;
                  color: #475569; font-size: 11px; }
    QToolButton:hover { background: #eef2ff; border-color: #c7d2fe; }
    QToolButton::menu-indicator { subcontrol-position: right center;
                                  subcontrol-origin: padding; right: 6px; }
"""
# Its menu says its colours itself: the theme's stylesheet reaches a menu that
# belongs to the tab, and five of the themes are dark.
_MENU_STYLE = """
    QMenu { background: #ffffff; color: #1e293b; border: 1px solid #cbd5e1;
            padding: 4px; font-size: 12px; }
    QMenu::item { padding: 5px 18px 5px 26px; border-radius: 4px; }
    QMenu::item:selected { background: #eef2ff; color: #3730a3; }
    QMenu::item:disabled { color: #94a3b8; font-size: 11px; }
    QMenu::separator { height: 1px; background: #e2e8f0; margin: 4px 6px; }
"""

# How often the piece being written is drawn again. A long one takes longer to
# draw, and is then drawn less often (_draw_live).
_LIVE_MS = 120
# Nothing is written faster than this, in letters a second: what comes faster was
# held back on its way and arrives in a lump, as the 5.6 models' answers do after
# a lookup. It is written out over about _WRITE_OUT_S, less than the 2.4-6.7 s
# that pass between the last letter and the end of the question.
_FASTEST = 1000
_WRITE_OUT_S = 2.0
# Within this many pixels of its end the chat follows what is being written;
# further up somebody is reading, and it stays where it is.
_NEAR_END = 60

# What Claude Code says of a model it is too old for, or the account has not got.
_MODEL_TROUBLE = ("does not support this model", "issue with the selected model")

# The square buttons beside the input: attach, history, clear.
_COMPOSER_BTN_STYLE = """
    QPushButton {
        background: #f1f5f9; border: 1px solid #e2e8f0; border-radius: 8px;
        padding: 0;
    }
    QPushButton:hover { background: #e0e7ff; border-color: #a5b4fc; }
    QPushButton:disabled { background: #f8fafc; }
"""
_COMPOSER_INK = "#475569"

_SEND_STYLE = """
    QPushButton {
        background: #6366f1; color: white;
        border: none; border-radius: 8px;
        font-weight: 600; font-size: 13px;
    }
    QPushButton:hover    { background: #4f46e5; }
    QPushButton:pressed  { background: #4338ca; }
"""
_STOP_STYLE = """
    QPushButton {
        background: #ffffff; color: #b91c1c;
        border: 1px solid #fca5a5; border-radius: 8px;
        font-weight: 600; font-size: 13px;
    }
    QPushButton:hover    { background: #fef2f2; border-color: #f87171; }
    QPushButton:disabled { background: #f8fafc; color: #94a3b8; border-color: #e2e8f0; }
"""

_DB_BTN_CLEAR_STYLE = """
    QPushButton {
        background: #ffffff; color: #64748b;
        border: 1px solid #e2e8f0; border-radius: 5px; font-size: 12px;
        padding: 0;
    }
    QPushButton:hover { background: #fef2f2; color: #b91c1c;
                        border-color: #fecaca; }
"""


class _DbSnapshot(NamedTuple):
    """Everything the tab needs from a DB, read in a single pass.

    `error` and `missing` are the whole point of this type: a DB that cannot be
    read, one that holds nothing and one whose contents nothing here can search
    must not look like a loaded DB in the UI. AB Drawings.db, made by the first
    indexer, reported its 6,000 documents as loaded, and every answer from it
    rested on their names alone.
    """

    files: list[citations.DocFile]
    base_path: str
    error: str = ""         # "" when the DB was read successfully
    missing: tuple = ()     # what a search of the contents needs and it lacks

    def usable(self) -> bool:
        return bool(self.files) and not self.error and not self.missing


def _missing_parts(conn: sqlite3.Connection) -> tuple:
    """What the queries of every mode rest on and this DB does not have."""
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
    out = [t for t in ("files_fts", "chunks", "chunks_fts") if t not in tables]
    if "doc_number" not in {r[1] for r in conn.execute("PRAGMA table_info(files)")}:
        out.append("files.doc_number")
    return tuple(out)


def _read_db_snapshot(db_path: str) -> _DbSnapshot:
    """Read the file list, the revisions and BASE_PATH over one connection.

    Every file is fetched, not sampled: the list is what a code cited in an
    answer is resolved against (citations.DocIndex), and a file left out would
    be a citation that never links.
    """
    try:
        with closing(sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)) as conn:
            rows = conn.execute("SELECT id, name, path FROM files").fetchall()
            missing = _missing_parts(conn)
            try:
                revs = {r[0]: r[1:] for r in conn.execute(
                    "SELECT file_id, revision, rev_rank, is_latest FROM doc_revisions")}
            except sqlite3.Error:           # a DB from before revisions were ranked
                revs = {}
    except Exception as exc:
        return _DbSnapshot([], "", str(exc) or exc.__class__.__name__)
    base, files = "", []
    for fid, name, path in rows:
        if name == "BASE_PATH":
            base = path or ""
        elif name and path:
            rev, rank, latest = revs.get(fid, ("", 0, None))
            files.append(citations.DocFile(
                fid, name, path, rev or "", None if latest is None else bool(latest), rank or 0))
    return _DbSnapshot(files, base, missing=missing)


def _file_sizes(db_path: str, ids: list[int]) -> dict:
    """{files.id: (kB, pages)}, which is what tells copies of a file apart."""
    try:
        with closing(sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)) as conn:
            return {r[0]: r[1:] for r in conn.execute(
                "SELECT id, file_size_kb, page_count FROM files"
                f" WHERE id IN ({','.join('?' * len(ids))})", ids)}
    except sqlite3.Error:
        return {}


_EMPTY_DB_SNAPSHOT = _DbSnapshot([], "")

# (text, background, border) for each state the DB label can be in. Each text
# colour clears 4.5:1 on its own fill.
_DB_LABEL_NONE = ("#64748b", "#ffffff", "#e2e8f0")  # nothing selected
_DB_LABEL_OK = ("#1e3a8a", "#eff6ff", "#bfdbfe")    # readable, has documents
_DB_LABEL_BAD = ("#92400e", "#fffbeb", "#fcd34d")   # nothing can be answered from it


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


def _icon(name: str, ink: str, ink_on: str | None = None, px: int = 16) -> QIcon:
    """An app icon (ui/icons.py) in `ink`, and in `ink_on` while its button is
    checked. The controls drew emoji until 2026-12; at 14px several were
    unreadable, and none matched the icons of the rest of the app."""
    icon = QIcon(icons.pixmap(name, ink, px))
    if ink_on:
        icon.addPixmap(icons.pixmap(name, ink_on, px), QIcon.Mode.Normal, QIcon.State.On)
    return icon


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


class ClaudeAssistantWidget(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._worker = AgentWorker(self)
        self._worker.looked_up.connect(self._on_looked_up)
        self._worker.text_delta.connect(self._on_text_delta)
        self._worker.text_chunk.connect(self._on_text_chunk)
        self._worker.tool_call.connect(self._on_tool_call)
        self._worker.tool_result.connect(self._on_tool_result)
        self._worker.session.connect(self._on_session)
        self._worker.done.connect(self._on_done)
        self._worker.error.connect(self._on_error)
        self._worker.stopped.connect(self._on_stopped)
        QApplication.instance().aboutToQuit.connect(self._worker.standby.close)
        # A Claude is started for the question to come: when the tab is opened, and again
        # at a pause in typing when something it is started with has changed.
        self._ahead = QTimer(self)
        self._ahead.setSingleShot(True)
        self._ahead.setInterval(500)
        self._ahead.timeout.connect(self._get_ready)
        self._told: Conversation | None = None       # the conversation the answer coming belongs to
        self._working = False        # from the question sent to its answer complete
        self._asked = 0.0            # when, for the time beside "Working…"
        self._db_path: str = ""
        self._dcs_folder: str = ""   # DCS logic databases (one .db per controller)
        self._dcs_count = 0          # how many of them there are
        self._signal_map: str = ""   # the map of its signal names, once it is there
        self._logic_table: str = ""  # its logic worked out, once that is there
        self._dcs_files: dcs_files.DcsFiles | None = None    # getting those two ready
        self._base_path: str = ""    # the folder the DB's file paths are relative to
        self._index = citations.DocIndex()     # the DB's files by document code
        self._viewer: PageViewer | None = None
        # What the next question carries on from: one conversation about the
        # plant's documents, whatever the mode, and one for Web Ask.
        self._talks = {"db": Conversation(), "web": Conversation()}
        self._mode_buttons: dict[str, QPushButton | QToolButton] = {}
        self._mode: str = "chat"          # a key of _MODE_TILE
        # The last answer was cut off for having taken too many steps. What is
        # typed next goes on with it, in its own mode, rather than being taken
        # for a new symptom or the name of an equipment.
        self._cut_off = False
        # Changes to a file worked out and not saved, by the link that shows them.
        self._edits: dict[str, tuple] = {}
        self._edit_count = 0
        self._edit_retried = False
        self._made: set[str] = set()      # attached files that were made here
        self._pieces: list[str] = []      # what the answer wrote, cut at each lookup
        self._resp_buffer: str = ""       # the answer, once complete (_finalize_answer)
        self._diag_retried: bool = False  # đã thử retry JSON 1 lần chưa
        self._cur_symptom: str = ""       # triệu chứng của lượt chẩn đoán hiện tại
        # Files attached to the questions, kept from one question to the next
        # until removed.
        self._attachments: list[attachments.Attachment] = []
        self._attach_dir: str = ""
        attachments.prune_scratch()

        # Where in the chat document the answer being streamed begins, so that
        # its remarks, lookups and text can be swapped for the finished answer
        # once it is complete. -1 means no answer is open.
        self._ans_start: int = -1
        self._asked_from = 0              # where the last question stands in the chat
        self._sheet_window = None         # the DCS logic sheet a picture or a card's name opens
        # The piece being written, letter by letter, and where in the chat it
        # stands: drawn over again as it grows, and once more when it is whole.
        self._live = ""
        self._live_start = -1
        self._whole = ""                  # the same piece once whole, until it is all shown
        self._shown = 0                   # how many of its letters the chat shows
        self._pace = 0.0                  # letters a second, while a lump is written out
        self._live_timer = QTimer(self)
        self._live_timer.setSingleShot(True)
        self._live_timer.setInterval(_LIVE_MS)
        self._live_timer.timeout.connect(self._draw_live)
        # Every tool call of this answer, with its arguments. Web research needs
        # them: which URLs WebFetch really opened is the only way to tell a page
        # the answer read from one it merely credited.
        self._tool_calls: list[tuple[str, dict]] = []
        self._last_step = ""              # the lookup named last in the chat
        self._web_retried: bool = False   # asked once for a missing SOURCES block
        self._web_question: str = ""      # the question a retry has to repeat

        # The turn being answered, kept for the history from the question being
        # sent to the answer being complete -- across a retry, which is still
        # the same question. None between turns.
        self._turn: dict | None = None
        self._history_popup: HistoryPopup | None = None

        # Sign-in state, read again when the login console closes and now and
        # then while it is open. It used to stop at the first "signed in", which
        # when switching accounts is the old one, read before the browser opened.
        self._auth_worker = AuthStatusWorker(self)
        self._auth_worker.done.connect(self._on_auth_status)
        self._auth = ""                   # the state it read last
        self._login: subprocess.Popen | None = None
        self._auth_polls = 0
        self._auth_timer = QTimer(self)
        self._auth_timer.setInterval(4000)
        self._auth_timer.timeout.connect(self._poll_auth)

        self._clock = QTimer(self)
        self._clock.setInterval(1000)
        self._clock.timeout.connect(self._sync_hint)

        # A model this version does not offer any more gives way to the default.
        chosen = _load_saved()
        self._model = chosen.get("model")
        if self._model not in [m[0] for m in llm_config.CLAUDE_MODELS]:
            self._model = llm_config.DEFAULT_CLAUDE_MODEL
        self._effort = chosen.get("effort")
        if self._effort not in [e[0] for e in llm_config.CLAUDE_EFFORTS]:
            self._effort = llm_config.DEFAULT_CLAUDE_EFFORT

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

        # Still while idle, glowing green while an answer is worked on: the sign
        # of work now that the orb has gone (animations.PulsingOrb).
        self._pulse = PulsingOrb()

        # The tab's own name; it said "Assistant" under a tab called Data Brain.
        lbl_title = QLabel("Data Brain")
        lbl_title.setFont(QFont("Segoe UI", 13, QFont.Bold))
        # Indigo, the colour the dot beside it rests in.
        lbl_title.setStyleSheet("color: #4f46e5; background: transparent;")

        # The extra instructions sit behind a button. As a row of its own they
        # took a line above every answer for a field few fill in, and the
        # placeholder asked for answers in English from a user who asks in
        # Vietnamese. The button's icon turns indigo while the field holds
        # text, so instructions in force are never out of sight entirely.
        self._btn_system = QToolButton()
        self._btn_system.setCheckable(True)
        self._btn_system.setFixedSize(30, 28)
        self._btn_system.setIconSize(QSize(16, 16))
        self._btn_system.setCursor(Qt.PointingHandCursor)
        self._btn_system.setStyleSheet(_HEADER_BTN_STYLE)
        self._btn_system.toggled.connect(self._show_system_row)

        # Filled in by _on_auth_status; it has to start out saying nothing
        # either way, because the previous hardcoded tick claimed a session even
        # on a machine that had never signed in.
        self._lbl_status = QLabel("⋯  checking sign-in")
        self._lbl_status.setStyleSheet(_AUTH_STYLES["unknown"])

        # Always shown: signed in, it signs in again or with another Claude
        # account. Hidden then, as it was for a while, there was no way to
        # switch accounts from the app.
        self._btn_login = QPushButton(" Login")
        self._btn_login.setIcon(_icon("log-in", "#4338ca", px=14))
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

        hdr.addWidget(self._pulse)
        hdr.addWidget(lbl_title)
        hdr.addStretch()
        hdr.addWidget(self._build_model_button())
        hdr.addWidget(self._btn_system)
        hdr.addWidget(self._btn_login)
        hdr.addWidget(self._lbl_status)
        root.addWidget(hdr_w)

        # ── Splitter: Modes | Chat | Diagnosis ────────────────────
        splitter = QSplitter(Qt.Horizontal)
        splitter.setHandleWidth(1)
        splitter.setStyleSheet("QSplitter::handle { background: #e2e8f0; }")

        splitter.addWidget(self._build_modes_column())

        # Right — chat panel (white)
        right = QWidget()
        right.setStyleSheet("background: #ffffff;")
        r_lay = QVBoxLayout(right)
        r_lay.setContentsMargins(10, 8, 10, 8)
        r_lay.setSpacing(6)

        # The extra instructions, opened from the header's button.
        self._system_row = QWidget()
        sp_row = QHBoxLayout(self._system_row)
        sp_row.setContentsMargins(0, 0, 0, 0)
        sp_lbl = QLabel("Instructions:")
        sp_lbl.setStyleSheet("color: #64748b; font-size: 11px;")
        self._inp_system = QLineEdit()
        self._inp_system.setPlaceholderText(
            "Optional — added to every question, e.g. \"Answer briefly, in Vietnamese\""
        )
        self._inp_system.setStyleSheet("""
            QLineEdit {
                background: #f8fafc; border: 1px solid #e2e8f0;
                border-radius: 6px; color: #334155;
                padding: 3px 8px; font-size: 11px;
            }
            QLineEdit:focus { border-color: #6366f1; }
        """)
        self._inp_system.textChanged.connect(lambda _t: self._sync_system_button())
        sp_row.addWidget(sp_lbl)
        sp_row.addWidget(self._inp_system, 1)
        self._system_row.hide()
        r_lay.addWidget(self._system_row)
        self._sync_system_button()

        # Chat history. A browser rather than a plain edit: answers carry
        # document codes, and only a browser reports a click on one so the file
        # behind it can be opened. It takes the pane's whole width: held to
        # 1000px and centred, it left bands of empty pane on either side.
        self._chat = QTextBrowser()
        self._chat.setOpenLinks(False)        # 'doc:' is ours, not the shell's
        self._chat.setOpenExternalLinks(False)
        self._chat.anchorClicked.connect(self._on_chat_anchor)
        self._chat.setReadOnly(True)
        # Nothing here is ever undone, and each redrawing of a piece being
        # written would be kept for it.
        self._chat.setUndoRedoEnabled(False)
        self._chat.setFont(QFont("Segoe UI", 12))
        self._chat.setStyleSheet("""
            QTextBrowser {
                background: #f8fafc; border: 1px solid #e2e8f0;
                border-radius: 8px; color: #1e293b; padding: 10px;
            }
        """)
        r_lay.addWidget(self._chat, 1)

        # The attached files and the input, as wide as the chat above them.
        composer = QWidget()
        c_lay = QVBoxLayout(composer)
        c_lay.setContentsMargins(0, 0, 0, 0)
        c_lay.setSpacing(6)

        # Attached files, one chip each, just above the input; hidden while empty.
        self._attach_bar = QWidget()
        # Its own rule, or the panel's QWidget style paints a band behind it.
        self._attach_bar.setObjectName("attachBar")
        self._attach_bar.setStyleSheet("#attachBar { background: transparent; border: none; }")
        self._attach_lay = QHBoxLayout(self._attach_bar)
        self._attach_lay.setContentsMargins(0, 0, 0, 0)
        self._attach_lay.setSpacing(6)
        self._attach_bar.hide()
        c_lay.addWidget(self._attach_bar)

        # Input bar
        input_row = QHBoxLayout()
        self._btn_attach = QPushButton()
        self._btn_attach.setIcon(_icon("paperclip", _COMPOSER_INK))
        self._btn_attach.setIconSize(QSize(17, 17))
        self._btn_attach.setFixedSize(36, 36)
        self._btn_attach.setToolTip(
            "Attach files to the question — PDF, pictures, text, Word, Excel.\n"
            "Or drop them on the chat, or paste a screenshot with Ctrl+V.\n"
            "They stay attached until removed.")
        self._btn_attach.setStyleSheet(_COMPOSER_BTN_STYLE)
        self._btn_attach.clicked.connect(lambda: self._on_attach())
        # Dropping files and pasting pictures: the chat and the input box both
        # take them. The chat's drops arrive at its viewport, its keys at itself.
        self._chat.setAcceptDrops(True)
        self._chat.viewport().installEventFilter(self)
        self._chat.installEventFilter(self)
        self._inp_msg = QLineEdit()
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
        self._inp_msg.textEdited.connect(lambda _text: self._ahead.isActive() or self._ahead.start())
        self._inp_msg.installEventFilter(self)

        # Send, and Stop while an answer is worked on.
        self._btn_send = QPushButton()
        self._btn_send.setFixedSize(96, 36)
        self._btn_send.setIconSize(QSize(15, 15))
        self._btn_send.clicked.connect(
            lambda: self._on_stop() if self._working else self._on_send())

        self._btn_history = QPushButton()
        self._btn_history.setIcon(_icon("clock", _COMPOSER_INK))
        self._btn_history.setIconSize(QSize(17, 17))
        self._btn_history.setFixedSize(36, 36)
        self._btn_history.setToolTip(
            "History — every question asked here, with its answer")
        self._btn_history.setStyleSheet(_COMPOSER_BTN_STYLE)
        self._btn_history.clicked.connect(lambda: self._open_history())

        self._btn_clear = QPushButton()
        self._btn_clear.setIcon(_icon("trash-2", _COMPOSER_INK))
        self._btn_clear.setIconSize(QSize(17, 17))
        self._btn_clear.setFixedSize(36, 36)
        self._btn_clear.setToolTip(
            "New conversation — clears the chat and the attached files.\n"
            "Answers stay in History.")
        self._btn_clear.setStyleSheet(_COMPOSER_BTN_STYLE + """
            QPushButton:hover {
                background: #fee2e2; border-color: #fca5a5;
            }
        """)
        self._btn_clear.clicked.connect(lambda: self._on_clear())

        input_row.addWidget(self._btn_attach)
        input_row.addWidget(self._inp_msg, 1)
        input_row.addWidget(self._btn_send)
        input_row.addWidget(self._btn_history)
        input_row.addWidget(self._btn_clear)
        c_lay.addLayout(input_row)
        self._set_busy(False)
        r_lay.addWidget(composer)

        splitter.addWidget(right)

        # Panel chẩn đoán (Co-Pilot Sự Cố) — ẩn cho tới khi vào chế độ chẩn đoán
        self._diag_panel = DiagnosisPanel()
        self._diag_panel.generate_report.connect(self._on_generate_report)
        self._diag_panel.open_evidence.connect(self._show_evidence)
        self._diag_panel.hide()
        splitter.addWidget(self._diag_panel)

        self._splitter = splitter
        # Only the chat column stretches: the mode column holds a fixed layout,
        # so growing the window must not feed width into it.
        for i, stretch in enumerate((0, 1, 0)):
            splitter.setStretchFactor(i, stretch)
        splitter.setSizes([_MODES_COL_W, _CHAT_COL_W, 0])
        root.addWidget(splitter, 1)

    def _build_model_button(self) -> QToolButton:
        """Which model answers and how long it thinks, from the next question on."""
        self._btn_model = QToolButton()
        self._btn_model.setFixedHeight(28)
        self._btn_model.setCursor(Qt.PointingHandCursor)
        self._btn_model.setStyleSheet(_MODEL_BTN_STYLE)
        self._btn_model.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self._btn_model.setToolTip(
            "The model that answers, and how much it thinks and looks up.\n"
            "Counts from the next question; the conversation goes on.")
        menu = QMenu(self._btn_model)
        menu.setStyleSheet(_MENU_STYLE)
        for title, key, rows in (
                ("Model", "model", [(i, f"{name}  –  {what}")
                                    for i, name, what in llm_config.CLAUDE_MODELS]),
                ("Thinking", "effort", [
                    (i, name + ("  –  usual" if i == llm_config.DEFAULT_CLAUDE_EFFORT else ""))
                    for i, name in llm_config.CLAUDE_EFFORTS])):
            if not menu.isEmpty():
                menu.addSeparator()
            menu.addAction(title).setEnabled(False)
            group = QActionGroup(menu)
            for value, text in rows:
                action = menu.addAction(text)
                action.setCheckable(True)
                action.setChecked(value == getattr(self, "_" + key))
                action.triggered.connect(
                    lambda _checked=False, k=key, v=value: self._choose(k, v))
                group.addAction(action)
        self._btn_model.setMenu(menu)
        self._sync_model_button()
        return self._btn_model

    def _choose(self, key: str, value: str) -> None:
        """Take a model or an effort from the menu, and keep it for the next run."""
        setattr(self, "_" + key, value)
        _save_choice(key, value)
        self._sync_model_button()

    def _sync_model_button(self) -> None:
        name = next(m[1] for m in llm_config.CLAUDE_MODELS if m[0] == self._model)
        self._btn_model.setText(f"{name} · {dict(llm_config.CLAUDE_EFFORTS)[self._effort]}")

    def _build_modes_column(self) -> QWidget:
        """The source and the modes, in the rail at the left.

        Laid out as proposal E draws them: Ask across the full width, then the
        rest as a two-column grid of tiles with the icon stacked over the label.
        Ask is the mode the tab opens in and the one every other mode falls
        back to, so it reads as the default rather than as the fourth cell of a
        grid. The mode the next question goes to is lit (_sync_mode_tiles).

        The tiles keep the order they have in _ACTIONS, which fills the grid the
        way E has it -- Find Docs beside Make Report, Diagnose beside Quick
        Card -- then Work Pack beside Create File and Trend Data beside Check
        Proposal. With an odd count the last tile, Web Ask, takes the whole last
        row rather than leave a hole beside it.
        """
        col = QWidget()
        # One step darker than the chat's ground, so the white tiles
        # stand off it and the rail reads as a column of its own.
        col.setStyleSheet("background: #f1f5f9;")
        col.setMinimumWidth(_MODES_COL_MIN_W)
        lay = QVBoxLayout(col)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(_MODE_GAP)

        lay.addWidget(_column_header("SOURCE"))
        lay.addWidget(self._build_db_row())
        lay.addSpacing(6)
        lay.addWidget(_column_header("MODE"))

        self._mode_group = QButtonGroup(self)
        self._mode_group.setExclusive(True)
        by_label = {a[2]: a for a in _ACTIONS}
        lay.addWidget(self._build_mode_button(by_label[_PRIMARY_MODE]))

        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)  # the column's own spacing sets the gap
        grid.setSpacing(_MODE_GAP)
        rest = [a for a in _ACTIONS if a[2] != _PRIMARY_MODE]
        for i, action in enumerate(rest):
            alone = i == len(rest) - 1 and i % 2 == 0   # odd count: span the row
            grid.addWidget(self._build_mode_button(action),
                           i // 2, i % 2, 1, 2 if alone else 1)
        lay.addLayout(grid)
        self._mode_buttons[_PRIMARY_MODE].setChecked(True)

        lay.addStretch(1)
        return col

    def _build_mode_button(self, action: tuple) -> QWidget:
        """One mode: the primary as a wide button, the rest as grid tiles. All
        of them checkable, in one exclusive group: the lit one is the mode."""
        _emoji, icon, label, prefix, mode = action
        if label == _PRIMARY_MODE:
            btn = QPushButton(f"  {label}")
            btn.setIcon(_icon(icon, _PRIMARY_INK, _PRIMARY_INK_ON, _MODE_ICON_PX))
            btn.setIconSize(QSize(_MODE_ICON_PX, _MODE_ICON_PX))
            btn.setFixedHeight(_MODE_PRIMARY_H)
            btn.setStyleSheet(_PRIMARY_MODE_STYLE)
        else:
            btn = QToolButton()
            btn.setToolButtonStyle(Qt.ToolButtonTextUnderIcon)
            btn.setIcon(_icon(icon, _MODE_INK, _MODE_INK_ON, _MODE_ICON_PX))
            btn.setIconSize(QSize(_MODE_ICON_PX, _MODE_ICON_PX))
            btn.setText(label)
            btn.setFixedHeight(_MODE_TILE_H)
            btn.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            btn.setStyleSheet(_MODE_STYLE)
        btn.setCheckable(True)
        btn.setToolTip(_MODE_HELP[label][0])
        self._mode_group.addButton(btn)
        self._mode_buttons[label] = btn
        btn.setCursor(Qt.PointingHandCursor)
        btn.clicked.connect(
            lambda _checked=False, lb=label, p=prefix, m=mode:
            self._on_action(lb, p, m)
        )
        return btn

    def _sync_mode_tiles(self, label: str | None = None) -> None:
        """Light the tile of the mode the next question goes to: `label`, or
        the one _mode stands for (_MODE_TILE)."""
        btn = self._mode_buttons.get(label or _MODE_TILE.get(self._mode, _PRIMARY_MODE))
        if btn is not None and not btn.isChecked():
            btn.setChecked(True)
        self._sync_hint()

    def _sync_hint(self) -> None:
        """The words in the empty input box: what the lit tile takes, or how long
        the answer has been worked on."""
        if self._working:
            if self._btn_send.isEnabled():
                self._inp_msg.setPlaceholderText(
                    f"Working…  {chat_render.clock(time.monotonic() - self._asked)}")
            return
        lit = next((k for k, b in self._mode_buttons.items() if b.isChecked()), _PRIMARY_MODE)
        hint = _MODE_HELP[lit][1]
        if self._cut_off:
            hint = "Send \"continue\" to go on with this answer, or pick a mode"
        elif lit == _PRIMARY_MODE and self._talks["db"]:
            hint = "Ask a follow-up, or a new question… (Enter to send)"
        elif lit == "Web Ask" and self._talks["web"]:
            hint = "Ask a follow-up on the web… (Enter to send)"
        self._inp_msg.setPlaceholderText(hint)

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

        self._btn_pick_db, self._btn_clear_db = self._source_buttons(
            "database", "Select DB", "Select the document database",
            "Clear DB", self._pick_db, self._clear_db)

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

    def _source_buttons(self, icon: str, text: str, tip: str, clear_tip: str,
                        pick, clear) -> tuple[QPushButton, QPushButton]:
        """A source's two buttons: pick it, and clear it. The clear button drew
        "✕" as text, which this font has no glyph for at this size: it showed
        as an empty box. Both now carry icons, and 28px leaves the label room
        for its descenders, which 26 cut off ("Select logic")."""
        pick_btn = QPushButton(f" {text}")
        pick_btn.setIcon(_icon(icon, _DB_BTN_INK, px=15))
        pick_btn.setIconSize(QSize(15, 15))
        pick_btn.setFixedHeight(28)
        pick_btn.setToolTip(tip)
        pick_btn.setCursor(Qt.PointingHandCursor)
        pick_btn.setStyleSheet(_DB_BTN_STYLE)
        pick_btn.clicked.connect(lambda: pick())

        clear_btn = QPushButton()
        clear_btn.setIcon(_icon("x", "#64748b", px=15))
        clear_btn.setIconSize(QSize(15, 15))
        clear_btn.setFixedSize(28, 28)
        clear_btn.setToolTip(clear_tip)
        clear_btn.setCursor(Qt.PointingHandCursor)
        clear_btn.setStyleSheet(_DB_BTN_CLEAR_STYLE)
        clear_btn.clicked.connect(lambda: clear())
        return pick_btn, clear_btn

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

        self._btn_pick_dcs, self._btn_clear_dcs = self._source_buttons(
            "cpu", "Select logic", "Select the folder of DCS logic databases",
            "Clear logic folder", self._pick_dcs, self._clear_dcs)

        btn_row = QHBoxLayout()
        btn_row.setContentsMargins(0, 0, 0, 0)
        btn_row.setSpacing(6)
        btn_row.addWidget(self._btn_pick_dcs, 1)
        btn_row.addWidget(self._btn_clear_dcs)

        lay.addWidget(self._lbl_dcs)
        lay.addWidget(self._lbl_dcs_count)
        lay.addLayout(btn_row)
        return box

    # ── Header controls ───────────────────────────────────────────────
    def _show_system_row(self, show: bool) -> None:
        self._system_row.setVisible(show)
        if show:
            self._inp_system.setFocus()

    def _sync_system_button(self) -> None:
        """The instructions button in indigo while the field holds text."""
        held = bool(self._inp_system.text().strip())
        self._btn_system.setIcon(_icon("settings", "#4338ca" if held else "#64748b"))
        self._btn_system.setToolTip(
            "Extra instructions, sent with every question: on" if held
            else "Extra instructions sent with every question")

    # ── Helpers ───────────────────────────────────────────────────────
    def _typed(self) -> str:
        """What is in the input box, less the words a prefix tile put before it."""
        text = self._inp_msg.text().strip()
        for prefix, _emoji in _PREFIX_ICONS:
            if text.startswith(prefix.strip()):
                return text[len(prefix.strip()):].strip()
        return text

    def _on_action(self, label: str, prefix: str, mode: str = "chat"):
        """A mode tile was clicked: switch to its mode. What was already typed
        stays: it is often typed first, and the mode picked after."""
        # Not while an answer is still coming: _on_done reads _mode to render
        # it, so switching here would hand that answer to the new mode's
        # renderer -- and Create File, which starts an agent straight from its
        # dialog, would start a second one.
        if self._working:
            self._sync_mode_tiles()
            return
        typed = self._typed()
        self._cut_off = False
        self._mode = mode
        self._sync_mode_tiles(label)

        if label == "Check Proposal" and not self._dcs_folder:
            self._append(
                '<p style="color:#dc2626;margin:4px 0">'
                '⚠️ Please select the DCS logic folder first: the proposal is tried on it.</p>')
        if mode != "web" and mode != "chat" and not self._db_path:
            self._append(
                '<p style="color:#dc2626;margin:4px 0">'
                '⚠️ Please select a DB file first: this mode answers from it.</p>')
        if mode in ("form", "trend"):
            if not self._db_path or not self._from_dialog(mode, typed):
                self._mode = "chat"
                self._sync_mode_tiles()
            return

        self._show_diag_panel(mode == "diagnose")
        if mode == "diagnose":
            last = copilot.load_last_diagnosis()
            if last and last.get("causes"):
                self._diag_panel.set_diagnosis(last, restored=True)
            else:
                self._diag_panel.reset()
        elif mode == "web":
            # No DB check: this mode deliberately never touches the document
            # database, so it is the one mode that works with nothing selected.
            self._append(
                '<p style="color:#64748b;font-size:11px;margin:4px 0">'
                '🌐 Web research — answers from the internet, not from the '
                'document DB. Every claim is cited, and each source is checked '
                'against the pages actually opened.</p>'
            )
        self._inp_msg.setText(prefix + typed)
        self._inp_msg.setFocus()

    def _from_dialog(self, mode: str, typed: str) -> bool:
        """The two modes that start from a dialog of their own. False: cancelled."""
        if mode == "form":
            self._show_diag_panel(False)
            dlg = CreateFileDialog(self, typed)
            if dlg.exec() != QDialog.Accepted:
                return False
            self._inp_msg.clear()
            self._run_create_file(*dlg.values())
            return True
        dlg = TrendDataDialog(self, self._db_path, self._dcs_folder)
        ran = dlg.exec() == QDialog.Accepted
        if ran:
            self._run_trend_diagnosis(*dlg.values(), dlg.chart_link())
        dlg.deleteLater()               # the data of a shift is not small
        return ran

    def _show_diag_panel(self, show: bool):
        """Open/close the diagnosis column, taking its width from chat only."""
        if show:
            self._diag_panel.show()
            self._splitter.setSizes(
                [_MODES_COL_W, _CHAT_COL_W_DIAG, _DIAG_COL_W]
            )
        else:
            self._diag_panel.hide()
            self._splitter.setSizes([_MODES_COL_W, _CHAT_COL_W, 0])

    def _apply_db_path(self, path: str, persist: bool = True):
        """Cập nhật state + UI + (tuỳ chọn) lưu xuống JSON. path='' = clear."""
        snap = _read_db_snapshot(path) if path else _EMPTY_DB_SNAPSHOT
        if path and persist and not snap.usable():
            self._refuse_db(path, snap)
            return
        # A DB restored from the last run that cannot be used is shown with the
        # reason and not used. One that only could not be read just now -- a
        # build is writing it -- stays: it may be readable by the first question.
        used = path if snap.usable() or snap.error else ""
        if persist and self._talks["db"] and used != self._db_path:
            self._note("The document DB has changed: the next question starts a new "
                       "conversation.")
        if used != self._db_path:
            self._talks["db"] = Conversation()
        self._db_path = used
        self._show_db_status(path, snap)
        if persist:
            _save_choice("db_path", path)
        self._base_path = snap.base_path
        self._index = citations.DocIndex(
            snap.files, lambda ids, db=path: _file_sizes(db, ids))
        self._sync_hint()

    def _refuse_db(self, path: str, snap: _DbSnapshot) -> None:
        """Say why a DB just picked is not taken; the one in use stays."""
        if snap.error:
            why = f"It could not be read:\n{snap.error}"
        elif snap.missing:
            why = ("Its documents can be found by name only: it has no searchable "
                   f"contents (missing: {', '.join(snap.missing)}). An older indexer "
                   "made it.\n\nMake a new one with Tools → Create DB.")
        else:
            why = "It holds no indexed documents."
        keep = (f"\n\nStill answering from {os.path.basename(self._db_path)}."
                if self._db_path else "")
        QMessageBox.warning(self, "Select DB",
                            f"{os.path.basename(path)} cannot be used here.\n\n{why}{keep}")

    def _show_db_status(self, path: str, snap: _DbSnapshot) -> None:
        """Put the DB label in the state the data actually justifies (_DbSnapshot)."""
        name, docs = os.path.basename(path), len(snap.files)
        text, colors = f"⚠ {name}", _DB_LABEL_BAD
        if not path:
            text, tip, colors, count = "No DB selected", "", _DB_LABEL_NONE, ""
        elif snap.error:
            tip = f"{path}\n\nCould not read this database:\n{snap.error}"
            count = "could not be read"
        elif snap.missing:
            tip = (f"{path}\n\nNot used: its contents cannot be searched "
                   f"(missing: {', '.join(snap.missing)}).\n"
                   "Make a new one with Tools → Create DB.")
            count = "not used: contents not searchable"
        elif not docs:
            tip = f"{path}\n\nOpened, but it contains no indexed documents."
            count = "no documents indexed"
        else:
            text, colors = name, _DB_LABEL_OK
            tip = f"{path}\n\n{docs:,} documents indexed."
            count = f"{docs:,} documents"

        # Elided against the column's own width rather than the label's: this
        # runs before the first layout, when the label does not have one yet.
        fm = QFontMetrics(self._lbl_db.font())
        self._lbl_db.setText(fm.elidedText(text, Qt.ElideMiddle, _DB_NAME_W))
        self._lbl_db.setToolTip(tip)
        self._lbl_db.setStyleSheet(_db_label_style(*colors))
        self._lbl_db_count.setText(count)
        self._lbl_db_count.setToolTip(tip)

    def _abs_source_path(self, relative_path: str) -> str:
        """Where a file the DB lists actually is on disk.

        `files.path` is stored relative to the BASE_PATH row, so a value taken
        straight from that column exists nowhere. Everything that opens a source
        file resolves it here.
        """
        if not relative_path or os.path.isabs(relative_path):
            return relative_path
        return (os.path.join(self._base_path, relative_path)
                if self._base_path else relative_path)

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

        self._dcs_folder, self._dcs_count = (path, count) if count else ("", 0)
        self._show_dcs_status(path, count)
        if persist:
            _save_choice("dcs_folder", path)
        self._signal_map = self._logic_table = ""
        self._get_dcs_files()

    def _get_dcs_files(self) -> None:
        """Get the map of the folder's signal names and its logic table ready, off the UI
        thread. One folder at a time: one picked meanwhile is taken up when the last is
        through."""
        if self._dcs_folder and self._dcs_files is None:
            files = self._dcs_files = dcs_files.DcsFiles(self._dcs_folder, self)
            files.names.connect(self._on_signal_map)
            files.making.connect(self._on_table_making)
            files.table.connect(self._on_logic_table)
            files.start()

    def _on_signal_map(self, path: str, error: str) -> None:
        if self._dcs_files.folder == self._dcs_folder:
            self._signal_map = path
            if error:
                self._note_dcs(f"No map of its signal names: {error}")

    def _on_table_making(self) -> None:
        if self._dcs_files.folder == self._dcs_folder:
            self._lbl_dcs_count.setText(f"{self._dcs_count} controllers · preparing…")

    def _on_logic_table(self, path: str, error: str) -> None:
        files, self._dcs_files = self._dcs_files, None
        files.deleteLater()
        if files.folder != self._dcs_folder:
            self._get_dcs_files()
            return
        self._logic_table = path
        self._ahead.start()
        self._lbl_dcs_count.setText(f"{self._dcs_count} controllers" + (" · ready" if path else ""))
        self._note_dcs(f"Its logic is not worked out, so the drawings are read instead: {error}" if error
                       else "Its logic is worked out, for DB Search and for questions here.")

    def _note_dcs(self, line: str) -> None:
        for label in (self._lbl_dcs, self._lbl_dcs_count):
            label.setToolTip(f"{label.toolTip()}\n{line}")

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

    # ── Answer sources (provenance) ─────────────────────────────────────
    def _as_html(self, text: str, mode: str, draw: bool = True,
                 checked: dict | None = None) -> str:
        """An answer's markdown as the chat shows it. A web answer rests on pages,
        not on this plant's drawings: linking the codes in it would claim they had
        something to do with it. draw=False leaves a logic tree as text. checked is
        what answer_check found of it."""
        index = citations.DocIndex() if mode == "web" else self._index
        return chat_render.markdown_to_html(
            text, index, code_block=self._logic_block if draw else None, checked=checked)

    def _on_chat_anchor(self, url) -> None:
        """Click a link in an answer → open what it points at.

        A web source goes to the system browser: this pane renders a subset of
        HTML 4 and is no place to try to show a page.
        """
        text = url.toString()
        if chat_render.is_web_link(text):
            QDesktopServices.openUrl(QUrl(text))
            return
        if text.startswith("hist:"):         # the links under a saved answer
            self._on_history_link(text)
            return
        if text.startswith("edit:"):         # changes that were not saved the first time
            if text in self._edits:
                self._review_edit(text)
            return
        if text.startswith("file:"):         # the .docx a saved report made
            QDesktopServices.openUrl(QUrl(text))
            return
        if text.startswith(trend_chart.LINK_SCHEME):     # the chart of a trend analysis
            if not trend_chart.open_window(self, text):
                QMessageBox.information(
                    self, "Chart",
                    "This chart is no longer held in memory. Open Trend Data and "
                    "import the file again to draw it.")
            return
        # As it was written: toString() has undone part of the encoding.
        written = bytes(url.toEncoded()).decode("ascii")
        if text.startswith(proposal_ask.LINK_SCHEME):    # a proposal tried on the DCS logic
            self._show_run(written)
        elif text.startswith(sheet_pictures.LINK_SCHEME):    # the sheet a piece of logic is drawn from
            self._draw_signal(*sheet_pictures.link_of(written))
        elif text.startswith(own_lookup.LINK_SCHEME):    # a signal the app looked up
            self._draw_signal(own_lookup.ref_of(written))
        elif text.startswith(chat_render.DOC_LINK_SCHEME):
            self._show_cite(citations.parse_href(written))

    def _draw_signal(self, ref: str, name: str = "") -> None:
        """Open the sheet of the DCS logic folder loaded now that makes the signal at `ref`,
        the signal marked on it (ui/logic_sheet.py)."""
        if not self._dcs_folder:
            QMessageBox.information(self, "DCS logic", "Please select the DCS logic folder first: "
                                    "the sheet is read from it.")
            return
        if self._sheet_window is None:
            # A child of the main window, as the page window is, or the theme's stylesheet repaints it.
            self._sheet_window = LogicSheetWindow(self.window(), properties=False)
            self._sheet_window.settled.connect(self.unsetCursor)
        if not self._sheet_window.isVisible():
            self.setCursor(Qt.BusyCursor)       # it opens once drawn, a second the first time
        self._sheet_window.show_signal(self._dcs_folder, ref, name, bring_up=True)

    def _show_run(self, link: str) -> None:
        """A proposal the answer tried, as fields, with what the DCS does second by
        second. It is run again on the DCS logic loaded now, without the model."""
        case = proposal_ask.case_of(link)
        if case is None or not self._dcs_folder:
            QMessageBox.information(
                self, "Check Proposal",
                "Please select the DCS logic folder first: the proposal is tried on it."
                if case else "This proposal can no longer be read. Ask for it again.")
            return
        dlg = ProposalDialog(self, self._dcs_folder, case)
        dlg.exec()
        dlg.deleteLater()

    def _show_cite(self, cite: citations.Cite) -> None:
        """The page a citation names, with its words framed. A Word or Excel file
        has no page to show and opens in its own program."""
        file = self._index.pick(cite.code, cite.rev)
        path = self._abs_source_path(file.path) if file else ""
        if file is None or not os.path.exists(path):
            QMessageBox.information(
                self, "Not found",
                f"The file is no longer at:\n{path}" if path else
                f"No file of this DB carries the number or the name:\n{cite.code}")
            return
        if not cited_place.is_pdf(path):
            try:
                os.startfile(path)  # type: ignore[attr-defined]
            except Exception as e:
                QMessageBox.warning(self, "Open file error", str(e))
            return
        if self._viewer is None:
            # A child of the main window, or the theme's stylesheet repaints it.
            self._viewer = PageViewer(self.window())
        self._viewer.show_cite(self._db_path, self._base_path,
                               self._index.find(cite.code), file, cite)

    def _show_evidence(self, evidence: dict) -> None:
        """The page a diagnosis's evidence was quoted from."""
        named = str(evidence.get("doc_number") or "")
        code = self._index.named(named) or named
        quote = str(evidence.get("quote") or "").strip()
        self._show_cite(citations.Cite(code, words=(quote,) if quote else ()))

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
        """A fenced logic tree, shown as the sheet of the DCS design that makes its
        signal (sheet_pictures.py); None leaves it as text.

        Sized to the pane as it is now. A picture that fails for any reason
        falls back to the text block: the tree is evidence the answer rests on,
        and a bug in the picture must not take it off the screen.
        """
        try:
            return sheet_pictures.chat_html(
                lines, self._dcs_folder, self._chat.viewport().width() - 40,
                self._chat.devicePixelRatioF())
        except Exception as e:
            print(f"[sheet_pictures] drawing failed, showing text: {e!r}",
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
        self._report_attach_problems(problems)

    def _attach_made(self, files: list[str]) -> None:
        """Attach the files just made, so that what the user does not like in them is
        said in the next message. They take the place of those made before, and of
        the file one of them is a changed version of."""
        files = [f for f in files if f.lower().endswith(
            attachments.WORD + attachments.EXCEL + attachments.SLIDES)]
        if not files:
            return
        names = {file_edit.copy_name(f) for f in files}
        self._attachments = [a for a in self._attachments if a.source not in self._made
                             and file_edit.copy_name(a.source) not in names]
        self._made = set(files)
        self._add_attachments(files)
        self._note("📎 Attached for your next message: say what to change. If you change it "
                   "yourself first, save it before you ask.")

    def _reread_changed(self) -> None:
        """Read again the attached files that were saved since they were attached."""
        for i, a in enumerate(self._attachments):
            if attachments.changed(a):
                try:
                    self._attachments[i] = attachments.prepare(a.source)
                    self._talks["db"].files.discard(a.source)       # no longer as it was read
                except attachments.AttachmentError as exc:
                    self._report_attach_problems([str(exc)])

    def _report_attach_problems(self, problems: list[str]) -> None:
        if problems:
            self._append(
                '<p style="color:#b45309;font-size:11px;margin:2px 0">📎 '
                + "<br>".join(_esc_html(p) for p in problems) + "</p>")

    def _paste_attachments(self) -> bool:
        """Attach the files or the picture on the clipboard. False when it holds
        neither, and the paste is the text box's own."""
        clipboard = QApplication.clipboard()
        mime = clipboard.mimeData()
        files = _local_files(mime)
        if files:
            self._add_attachments(files)
            return True
        if not _is_picture(mime):
            return False
        image = clipboard.image()
        path = ""
        if not image.isNull():
            try:
                path = attachments.pasted_picture_path()
            except OSError as e:
                print(f"[attachments] no folder for a pasted picture: {e!r}",
                      file=sys.stderr)
        if path and image.save(path, "PNG"):
            self._add_attachments([path])
        else:
            self._report_attach_problems(
                ["The picture on the clipboard could not be attached. Save it as "
                 "a file and attach that."])
        return True

    def _show_input_menu(self, pos) -> None:
        """The input box's own menu, with a way to paste a picture: its Paste is
        greyed out when the clipboard holds no text."""
        menu = self._inp_msg.createStandardContextMenu()
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        menu.addSeparator()
        menu.addAction("Attach from clipboard").triggered.connect(
            lambda: self._paste_attachments())
        menu.popup(pos)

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
        """Clear: a fresh conversation -- the transcript and the attached files go,
        and the next question carries on from nothing."""
        self._new_conversation()
        self._attachments = []
        self._refresh_attach_bar()

    def _new_conversation(self) -> None:
        self._clear_chat()
        self._talks = {"db": Conversation(), "web": Conversation()}
        self._cut_off = False
        self._sync_hint()

    def eventFilter(self, obj, event):
        """Files dropped or pasted on the chat or on the input box become
        attachments, and so does a pasted picture."""
        kind = event.type()
        if kind == QEvent.Type.KeyPress and event.matches(QKeySequence.StandardKey.Paste):
            # A held key repeats, and would attach the same screenshot each time.
            if event.isAutoRepeat() and _is_attachable(QApplication.clipboard().mimeData()):
                return True
            if self._paste_attachments():
                self._inp_msg.setFocus()
                return True
        elif (kind == QEvent.Type.ContextMenu and obj is self._inp_msg
                and _is_attachable(QApplication.clipboard().mimeData())):
            self._show_input_menu(event.globalPos())
            return True
        elif kind in (QEvent.Type.DragEnter, QEvent.Type.DragMove, QEvent.Type.Drop):
            files = _local_files(event.mimeData())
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

    def _end(self) -> QTextCursor:
        """The end of the chat. A cursor of its own: moving the chat's scrolls it,
        and drops what the user has selected there."""
        cursor = QTextCursor(self._chat.document())
        cursor.movePosition(QTextCursor.End)
        return cursor

    def _new_line(self) -> None:
        """Start a paragraph of its own, out of a list: insertHtml runs the first
        one it is given on from the last line of the chat."""
        cursor = self._end()
        if cursor.block().text().strip():
            cursor.insertBlock(QTextBlockFormat(), QTextCharFormat())

    def _cut_from(self, start: int) -> QTextCursor:
        """Take away the chat from `start` on; what follows goes in at the cursor."""
        cursor = self._end()
        cursor.setPosition(start, QTextCursor.KeepAnchor)
        cursor.removeSelectedText()
        # The line left behind keeps the list or the indent of what stood there.
        if cursor.currentList() is not None:
            cursor.currentList().remove(cursor.block())
        cursor.setBlockFormat(QTextBlockFormat())
        cursor.setCharFormat(QTextCharFormat())
        return cursor

    @contextmanager
    def _view_kept(self):
        """Change the answer while it may be being read: the chat follows its end
        only for a reader who is there and has nothing selected."""
        bar = self._chat.verticalScrollBar()
        at = bar.value()
        follow = at >= bar.maximum() - _NEAR_END and not self._chat.textCursor().hasSelection()
        self._chat.setUpdatesEnabled(False)
        try:
            yield
        finally:
            if follow:
                self._chat.moveCursor(QTextCursor.End)
            else:
                bar.setValue(at)
            self._chat.setUpdatesEnabled(True)

    def _note(self, text: str, colour: str = "#64748b") -> None:
        """A small line of the app's own, between the answers."""
        self._new_line()
        self._append(f'<p style="color:{colour};font-size:11px;margin:4px 0">'
                     f'{_esc_html(text)}</p>' + chat_render.spacer_html(10))

    def _append_created(self, line: str, path: str, checks: list) -> None:
        """Say which file a mode made, and what to check in it before use. In one
        piece with a break first: insertHtml runs the first paragraph of what it is
        given on from the last line of the chat."""
        html = (f'<br><span style="color:#166534">✅ {_esc_html(line)}:<br>'
                f'<b>{_esc_html(path)}</b></span>')
        if checks:
            items = "".join(f"<li>{_esc_html(c)}</li>" for c in checks)
            html += ('<p style="color:#b45309;margin:8px 0 0 0"><b>Check before use:</b></p>'
                     f'<ul style="color:#b45309;margin:0 0 8px 0">{items}</ul>')
        self._append(html)

    def _clear_chat(self):
        """Empty the transcript, and forget where the open answer started.

        The position is an offset into the document that just went away; left
        behind, the next answer would be written from a stale one.
        """
        self._chat.clear()
        self._ans_start = self._live_start = -1

    def _set_busy(self, busy: bool):
        self._working = busy
        self._pulse.set_active(busy)
        self._inp_msg.setEnabled(not busy)
        # Each of these replaces the chat or what the answer is made from, which
        # would pull it out from under an answer still arriving.
        for btn in (self._btn_history, self._btn_clear, self._btn_pick_db, self._btn_clear_db):
            btn.setEnabled(not busy)
        self._btn_send.setEnabled(True)
        self._btn_send.setText(" Stop" if busy else " Send")
        self._btn_send.setIcon(_icon("square", "#b91c1c", px=13) if busy
                               else _icon("send", "#ffffff", px=15))
        self._btn_send.setToolTip("Stop this answer" if busy else "")
        self._btn_send.setStyleSheet(_STOP_STYLE if busy else _SEND_STYLE)
        if busy:
            self._clock.start()
        else:
            self._clock.stop()
        self._sync_hint()

    def _on_stop(self) -> None:
        """End the answer now; _on_stopped follows, within about two seconds."""
        self._btn_send.setEnabled(False)
        self._btn_send.setText("Stopping…")
        self._inp_msg.setPlaceholderText("Stopping…")
        self._worker.stop()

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
            self._login = subprocess.Popen(
                [cli, "auth", "login"],
                creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
            self._worker.standby.dismiss()          # it was started with the account of before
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

        self._auth_polls = 0
        self._auth_timer.start()

    # ── Sign-in state ──────────────────────────────────
    def _refresh_auth_status(self):
        """Ask the CLI who is signed in. Cheap, and never more than one at once."""
        if not self._auth_worker.isRunning():
            self._auth_worker.start()

    def _poll_auth(self):
        """Re-read the state once the login console has closed, and every 20 s
        while it is open; one left open is given up after ten minutes."""
        self._auth_polls += 1
        ended = self._login is None or self._login.poll() is not None
        if (ended and not self._auth_worker.isRunning()) or self._auth_polls >= 150:
            self._auth_timer.stop()
            self._refresh_auth_status()
        elif self._auth_polls % 5 == 0:
            self._refresh_auth_status()

    def _on_auth_status(self, info: dict):
        """Paint the header badge from one `claude auth status` reply."""
        self._auth = state = info.get("state", "unknown")
        if state == "in":
            who = info.get("email") or info.get("authMethod") or "signed in"
            plan = info.get("subscriptionType") or ""
            text = f"✅  {who}" + (f"  ·  {plan}" if plan else "")
            tip = "Claude Code is signed in on this machine."
        elif state == "out":
            text = "⚠  not signed in"
            tip = ("Click Login and finish the OAuth flow in the console "
                   "window that opens.")
        elif state == "no_cli":
            text = "⛔  Claude CLI not found"
            tip = ("Claude Code CLI is not installed on this machine.\n"
                   f"{INSTALL_HINT}\n"
                   "then click Login.")
        else:
            text = "⋯  sign-in unknown"
            tip = info.get("detail") or "Could not read `claude auth status`."

        self._lbl_status.setText(text)
        self._lbl_status.setStyleSheet(
            _AUTH_STYLES.get(state, _AUTH_STYLES["unknown"]))
        self._lbl_status.setToolTip(tip)
        self._btn_login.setToolTip(
            "Sign in again, or with another Claude account — opens the OAuth "
            "flow in a console window" if state == "in" else
            "Sign in to Claude Code — opens the OAuth flow in a console window")

    def _on_send(self):
        msg = self._inp_msg.text().strip()
        if not msg or self._working:
            return
        if self._db_path and not self._index:
            # It could not be read when the tab opened; a build was writing it.
            self._apply_db_path(self._db_path, persist=False)
        mode = self._mode
        if mode not in ("chat", "web") and not self._db_path:
            self._append(
                '<p style="color:#dc2626;margin:4px 0">'
                '⚠️ Please select a DB file first.</p>'
            )
            return

        self._inp_msg.clear()
        self._reread_changed()
        attached = self._attached_for(mode)
        self._open_turn(msg, msg, mode, attached)
        if mode == "web" and self._attachments:
            self._note("📎 Attached files are not used in Web Ask — they stay attached "
                       "for the next question in another mode.")

        # An answer cut off is gone on with in the words typed: "continue" is
        # neither a symptom nor the name of an equipment.
        prompt = msg if self._cut_off else self._prompt_for(mode, msg)
        if mode in ("diagnose", "trend"):
            if not self._cut_off:
                self._cur_symptom = msg
            self._diag_retried = False
            self._diag_panel.set_analyzing(self._cur_symptom)
        elif mode == "web":
            self._web_retried = False
            if not self._cut_off:
                self._web_question = msg
        elif mode == "chat":
            self._edit_retried = False
        self._ask(mode, prompt, attached)
        # Find Docs, Make Report and Check Proposal only put words in front of an Ask.
        self._sync_mode_tiles()

    def _attached_for(self, mode: str) -> list:
        """The attached files a question in a mode is given.

        Web Ask answers from pages it can cite, and its tool set is the two web tools
        only: an attached file has no place in it. A file made here stays attached for
        changes to it, which are asked for in Ask; it is no evidence for a diagnosis or
        a card."""
        return [] if mode == "web" else [
            a for a in self._attachments if mode == "chat" or a.source not in self._made]

    def _open_turn(self, shown: str, question: str, mode: str, attached: list, **extra) -> None:
        """Print a question and open its record. extra goes into the history."""
        names = [a.name for a in attached]
        self._echo_user(shown, names)
        if names:
            extra.update(attachments=names, attached_files=[a.source for a in attached])
        self._begin_turn(question, mode, **extra)

    @staticmethod
    def _prompt_for(mode: str, msg: str) -> str:
        """What is asked of the agent for what was typed."""
        if mode == "diagnose":
            # hop ⑤ — đối chiếu ca cũ
            return copilot.build_diagnosis_prompt(msg, copilot.build_precedent_block(msg))
        if mode == "quickcard":
            return copilot.build_quickcard_prompt(msg)
        if mode == "workpackage":
            return copilot.build_workpackage_prompt(msg)
        return msg

    def _system_for(self, mode: str) -> str:
        """The agent's instructions in a mode, the user's own at the end."""
        db = self._db_path
        if mode == "web":
            # Nothing from the document DB goes in here, not even the domain
            # notes: this answer has to stand on pages it can show.
            text = web_research.build_web_system_prompt(date.today().isoformat())
        elif mode in ("diagnose", "trend"):
            text = copilot.build_diagnosis_system_prompt(db, self._load_domain_md())
        elif mode == "quickcard":
            text = copilot.build_quickcard_system_prompt(db, self._load_domain_md())
        elif mode == "workpackage":
            text = copilot.build_workpackage_system_prompt(db, self._load_domain_md())
        elif mode == "form":
            text = form_fill.build_system_prompt(db, self._load_domain_md())
        elif db:
            text = (
                f'Bạn là trợ lý kỹ thuật Nhà máy Nhiệt điện Van Phong 1 BOT.\n'
                f'File DB tài liệu: "{db}"\n\n'
                f'Để truy vấn DB, dùng lệnh Bash:\n'
                f'  {paths.db_query_cmd()} "{db}" "SQL query"\n\n'
                f'Ví dụ tìm tài liệu:\n'
                f'  {paths.db_query_cmd()} "{db}" "SELECT name,doc_number,system_code'
                f' FROM files WHERE id IN (SELECT rowid FROM files_fts WHERE files_fts MATCH'
                f" 'IDF*') AND name!='BASE_PATH' LIMIT 10\"\n\n"
                f'Ví dụ tìm nội dung (dùng khi làm báo cáo):\n'
                f'  {paths.db_query_cmd()} "{db}" "SELECT f.name,c.heading,c.content'
                f' FROM chunks_fts JOIN chunks c ON c.id=chunks_fts.rowid'
                f' JOIN files f ON f.id=c.file_id'
                f" WHERE chunks_fts MATCH 'IDF*' ORDER BY rank LIMIT 8\"\n\n"
                f'Với DB chỉ dùng câu lệnh SELECT. Không chạy lệnh shell nào ngoài '
                f'các lệnh nêu trong hướng dẫn này: lệnh khác bị chặn.\n'
            )
            domain_md = self._load_domain_md()
            if domain_md:
                text = domain_md + "\n\n" + text
        else:
            text = ""
        text = (text + "\n" + self._inp_system.text().strip()).strip()
        return text if mode == "web" else self._with_tool_blocks(text, mode)

    def _talk_of(self, mode: str) -> Conversation:
        """The conversation a question in a mode goes on with."""
        return self._talks["web" if mode == "web" else "db"]

    def _options_for(self, mode: str, attached: list):
        """What a question in a mode starts Claude with: instructions, tools, the files it may
        read, the model, and the session of its conversation."""
        system = self._system_for(mode)
        if mode == "web":
            options = self._web_options(system)
        else:
            read = attachments.read_paths(attached)
            if mode == "form" and form_fill.kind_of(self._form_template) == "pdf":
                read.append(self._form_template)
            options = make_options(system_prompt=system, db_path=self._db_path,
                                   dcs_folder=self._dcs_folder, read_paths=read,
                                   new_files=mode == "chat")
        options.resume = self._talk_of(mode).session or None
        return self._thinking(options)

    def _thinking(self, options):
        """The options with the model that is chosen, and how much it thinks."""
        return dataclasses.replace(options, model=self._model, effort=self._effort)

    def _get_ready(self) -> None:
        """Have a Claude started for the question that is coming (standby.py)."""
        signing_in = self._login is not None and self._login.poll() is None
        if self.isVisible() and not (self._working or signing_in or self._auth in ("out", "no_cli")):
            self._worker.standby.get_ready(
                self._options_for(self._mode, self._attached_for(self._mode)))

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._ahead.start()

    def _ask(self, mode: str, prompt: str, attached: list) -> None:
        """Send a question to the agent, in the conversation its mode belongs to."""
        options = self._options_for(mode, attached)
        look_up = self._look_up(mode)
        self._cut_off = False
        talk = self._turn["talk"] = self._talk_of(mode)
        # The page_image command needs Bash, which make_options gives only with
        # a DB or a DCS folder; without one the agent has Read alone.
        zoom = bool(self._db_path or self._dcs_folder)
        # Two wordings: one for the session that already holds the conversation,
        # one that carries it as text, for when that session is gone.
        edits = file_edit.prompt_block(attached) if mode == "chat" else ""
        scripts = zoom and mode == "chat"
        whole = talk.lead(False) + prompt + attachments.prompt_block(
            attached, zoom, scripts=scripts, made=self._made) + edits
        if talk.session:
            prompt = talk.lead(True) + prompt + attachments.prompt_block(
                attached, zoom, talk.files, scripts, self._made) + edits
        else:
            prompt = whole
        talk.files.update(a.source for a in attached)
        self._run_agent(prompt, options, whole, talk, look_up)

    def _look_up(self, mode: str):
        """What looks up in the DCS logic what the question names, for the user and for the
        agent to start from (own_lookup.py). None for the web, a list of documents, or an
        answer gone on with: those words name nothing. A proposal gets the names alone; what
        it brings about is worked out by running it."""
        question = self._turn["question"]
        if not self._signal_map or mode == "web" or self._cut_off or question.startswith(_FIND_DOCS):
            return None
        plainly = not question.startswith(_CHECK_PROPOSAL)
        for prefix, _icon in _PREFIX_ICONS:
            question = question.removeprefix(prefix)
        return functools.partial(own_lookup.look_up, self._dcs_folder, self._signal_map, question, plainly)

    def _web_options(self, system: str):
        """Options for web research: the two web tools and nothing else.

        db_path and dcs_folder are left out deliberately. They are what switch
        the agent's tool set to Bash, and a question about a standard has no
        business running shell commands -- so this is also the narrowest tool
        set any mode here hands out.
        """
        return make_options(system_prompt=system,
                            allowed_tools=["WebSearch", "WebFetch"])

    def _with_tool_blocks(self, system: str, mode: str) -> str:
        """The system prompt plus the instructions for the lookups that apply:
        the control logic when a DCS folder is set; the equipment card, the page
        pictures and the form of a citation when a document DB is. Each block is
        empty when its source is not loaded.

        Appended in every mode rather than made a mode of its own: a trip is
        explained by the manual and asserted by the logic, and the answer is only
        right when both are on the table."""
        blocks = [copilot.build_card_block(self._db_path, self._dcs_folder),
                  copilot.build_logic_block(self._dcs_folder, bool(self._logic_table)),
                  copilot.build_page_block(self._db_path),
                  copilot.build_missing_block(self._db_path)]
        if mode in ("chat", "diagnose", "trend"):       # the others answer in JSON
            blocks.append(copilot.build_cite_block(self._db_path))
        if mode == "chat" and (self._db_path or self._dcs_folder):      # it has the shell
            blocks.append(copilot.build_request_block(self._dcs_folder, bool(self._logic_table)))
            blocks.append(proposal_ask.prompt_block(self._dcs_folder))
            blocks.append(new_files.prompt_block(self._dcs_folder))
        return "\n".join([system, *filter(None, blocks)]).strip()

    def _run_trend_diagnosis(self, symptom: str, data_text: str, computed: str = "",
                             chart: str = ""):
        """📈 Trend Data: chẩn đoán kèm dữ liệu trend/log — tái dùng pipeline diagnose.

        computed is what the app read off every sample (trend_signals.summary);
        chart the link that opens the chart again.
        """
        self._show_diag_panel(True)
        n_lines = len([ln for ln in data_text.splitlines() if ln.strip()])
        attached = list(self._attachments)
        self._open_turn(f"📈 {symptom}  (+ {n_lines} lines of trend/log data)", symptom,
                        "trend", attached, trend_lines=n_lines)
        if chart:
            self._append(f'<a href="{chart}" style="color:#1d66b8;font-size:12px">'
                         'Open the chart</a>'
                         + chat_render.spacer_html(8))
        self._diag_retried = False
        self._cur_symptom = symptom
        self._diag_panel.set_analyzing(symptom)
        self._ask("trend", copilot.build_diagnosis_prompt(
            symptom, copilot.build_precedent_block(symptom),
            copilot.build_trend_block(data_text, computed)), attached)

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
            self._sync_mode_tiles()
            self._append(
                '<p style="color:#dc2626;margin:4px 0"><b>Could not read the form '
                f'{_esc_html(os.path.basename(template))}:</b> {_esc_html(exc)}</p>')
            return
        self._form_template = template
        self._form_outline = outline
        self._form_retried = False
        form_fill.mark_used(template)

        attached = list(self._attachments)
        self._open_turn(f"📄 {request}   ·   {os.path.basename(template)}", request,
                        "form", attached, template=os.path.basename(template))
        self._ask("form", form_fill.build_prompt(request, template, outline), attached)

    def _retry_form_json(self) -> None:
        """Ask once more for the JSON an answer left out, from that answer alone."""
        prompt = form_fill.build_retry_prompt(
            self._resp_buffer, self._form_template, self._form_outline)
        self._again("The answer had no file content the app could read — asking for it…")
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
        notes = [str(n) for n in (spec.get("notes") or []) if str(n).strip()]
        self._append_created(f"File created from {os.path.basename(self._form_template)}",
                             path, warnings + notes)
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
        if self._working:
            return
        self._mode = "report"
        self._echo_user("📝 Generate KV-OP report from diagnosis")
        symptom = str((diagnosis or {}).get("symptom") or "").strip()
        self._begin_turn(f"KV-OP report — {symptom}" if symptom else "KV-OP report",
                         "report")
        self._sync_mode_tiles()

        prompt = copilot.build_report_content_prompt(diagnosis)
        system = (
            "Bạn là kỹ sư lập báo cáo vận hành Nhà máy Nhiệt điện Van Phong 1 BOT. "
            "Chỉ trả về JSON nội dung báo cáo, không viết script, không tạo file."
        )
        options = make_options(system_prompt=system)   # không db_path → không Bash
        self._run_agent(prompt, options)

    def _echo_user(self, msg: str, attached: list[str] | None = None):
        """Print the question as its own block and open a turn for the answer.

        Nothing is opened for the answer here: what arrives is replaced by the
        finished answer in _finalize_answer, so the turn's start is recorded at
        the first thing that does.
        """
        self._asked = time.monotonic()
        self._set_busy(True)
        self._forget_attempt()
        self._ans_start = -1
        self._asked_from = self._end().position()
        self._append(chat_render.user_turn_html(msg, attached or ())
                     + chat_render.spacer_html(8))

    def _on_looked_up(self, card: str) -> None:
        """Show what the app has found in the DCS logic by itself, under the question. One
        longer than the chat is high is read from its beginning."""
        if self._turn is None:
            return
        self._turn["extra"]["card"] = card
        self._append(card + chat_render.spacer_html(8))
        question = self._end()
        question.setPosition(self._asked_from)
        above = self._chat.cursorRect(question).top()
        if above < 0:
            bar = self._chat.verticalScrollBar()
            bar.setValue(bar.value() + above)

    def _forget_attempt(self) -> None:
        self._pieces = []
        self._resp_buffer = ""
        self._tool_calls = []
        self._last_step = ""
        self._live_start = -1
        self._forget_live()

    def _forget_live(self) -> None:
        self._live = self._whole = ""
        self._shown = 0
        self._pace = 0.0

    def _again(self, why: str) -> None:
        """Clear what one attempt at an answer left, for a second one."""
        self._set_busy(True)
        self._new_line()
        self._append('<p style="color:#94a3b8;margin:6px 0;font-size:11px">'
                     f'↻ {_esc_html(why)}</p>' + chat_render.spacer_html(4))
        # The calls belong to the attempt being replaced: the source audit must
        # see only the pages the next one opens, and the chip above its answer
        # must not count the first one's a second time.
        self._forget_attempt()

    def _run_agent(self, prompt: str, options, lost_prompt: str = "",
                   talk: Conversation | None = None, look_up=None):
        """Start the agent. talk is the conversation the question belongs to; an
        attempt to reformat an answer, or a report, belongs to none."""
        self._told = talk
        self._worker.ask(prompt, self._thinking(options), lost_prompt,
                         functools.partial(sheet_pictures.filled, folder=self._dcs_folder), look_up)

    def _on_session(self, session: str) -> None:
        if self._told is not None:
            self._told.began(session)

    def _mark_answer_start(self):
        """Remember where this answer begins, at the first thing it prints.

        Recorded lazily rather than in _echo_user because a retry runs the agent
        again without echoing anything, and it must get a region of its own
        instead of overwriting the answer above it.
        """
        if self._ans_start < 0:
            self._ans_start = self._end().position()

    def _on_text_delta(self, text: str) -> None:
        self._settle()                    # the piece before may still be being written out
        self._live += text
        if not self._live_timer.isActive():
            self._live_timer.start()

    def _live_end(self) -> int:
        """How many letters of the piece are for reading: a panel's block is not."""
        block = self._live.find("```json") if self._mode in _PANEL_JSON else -1
        return len(self._live) if block < 0 else block

    def _in_a_lump(self) -> bool:
        """More has come since the last drawing than anybody writes in that time."""
        return self._live_end() - self._shown > _FASTEST * self._live_timer.interval() / 1000

    def _draw_live(self) -> None:
        """Show the piece being written, as far as it has got; a lump, bit by bit."""
        if not self._live:
            return
        began = time.monotonic()
        end = self._live_end()
        if self._pace or self._in_a_lump():
            self._pace = max(self._pace, (end - self._shown) / _WRITE_OUT_S)
            self._shown += int(self._pace * self._live_timer.interval() / 1000) + 1
        else:
            self._shown = end
        behind = self._shown < end
        if not behind:
            self._shown, self._pace = end, 0.0
            if self._whole:
                self._settle()
                return
        self._show_piece(self._live[:self._shown] if behind else self._live)
        # At most about a sixth of the time goes into drawing.
        self._live_timer.setInterval(max(_LIVE_MS, int(6000 * (time.monotonic() - began))))
        if behind:
            self._live_timer.start()

    def _show_piece(self, text: str) -> None:
        """Draw a piece of the answer where it stands, over what it was before."""
        block = ""
        if self._mode in _PANEL_JSON:
            # The block the panel draws, or the list of changes: long, and for the
            # program to read. _finalize_answer shows it if it turns out unusable.
            text, block, _rest = text.partition("```json")
        with self._view_kept():
            if self._live_start < 0:
                self._mark_answer_start()
                self._new_line()
                self._live_start = self._end().position()
            self._cut_from(self._live_start).insertHtml(
                self._as_html(chat_render.half_written(text), self._mode, draw=False)
                + (chat_render.step_html("Writing out the result") if block else ""))

    def _take_piece(self, text: str) -> None:
        # What is written after a lookup is a piece of its own: a heading run on
        # from the line before it is no heading.
        if self._last_step or not self._pieces:
            self._pieces.append(text)
        else:
            self._pieces[-1] += text
        self._last_step = ""
        self._forget_live()

    def _on_text_chunk(self, text: str):
        """A piece of the answer is complete: this, not its letters, is kept."""
        self._settle()
        self._whole = text
        self._live = self._live or text
        if not self._pace and not self._in_a_lump():
            self._settle()
        elif not self._live_timer.isActive():
            self._live_timer.start()

    def _settle(self) -> None:
        """Show a complete piece whole, however far it had been written out."""
        if not self._whole:
            return
        self._live_timer.stop()
        self._show_piece(self._whole)
        self._live_start = -1
        self._take_piece(self._whole)

    def _on_tool_call(self, name: str, args: dict):
        """Say what is being looked up, on a line of its own, and keep the call.

        The line is live feedback only -- it sits in the region _finalize_answer
        replaces, and comes back as a single chip above the answer. The call is
        what the source audit of a web answer reads.
        """
        self._settle()
        self._tool_calls.append((name, args))
        # The turn keeps its own copy: a second attempt empties _tool_calls, but
        # the history should show every call the question cost.
        if self._turn is not None:
            self._turn["tools"].append((name, args))
        step = tool_steps.describe(name, args, self._index)
        if step != self._last_step:         # several calls on one page read as one
            self._last_step = step
            with self._view_kept():
                self._mark_answer_start()
                self._new_line()
                self._end().insertHtml(chat_render.step_html(step))

    def _on_tool_result(self, name: str, args: dict, printed: str):
        """Keep the proposals a call tried on the DCS logic: they are linked under the answer."""
        runs = proposal_ask.runs_in(name, args, printed)
        if runs and self._turn is not None:
            extra = self._turn["extra"]
            extra["runs"] = proposal_ask.with_runs(extra.get("runs") or [], runs)

    def _finalize_answer(self):
        """Swap what was shown while it was worked on -- remarks, lookups, the text
        as it came -- for the finished answer, its logic trees drawn."""
        self._live_timer.stop()
        if self._live:                  # not all shown yet, or ended in the middle of a piece
            text = self._whole or self._live
            if not self._whole and self._mode in _PANEL_JSON:
                text = text.partition("```json")[0]        # half a block is of no use
            self._mark_answer_start()                      # it may not have been drawn yet
            self._take_piece(text)
        self._live_start = -1
        self._resp_buffer = tool_steps.answer(self._pieces, not self._last_step)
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
        body = self._as_html(text, self._mode, checked=self._check_answer(text))
        if stripped and not body:
            # The reformat retry answers with the block and nothing else, so
            # there is no prose left once it goes. Say where the result went
            # rather than leave the turn looking like it failed.
            where = ("The changes are listed for review." if self._mode == "chat"
                     else "Result rendered in the panel.")
            body = f'<p style="color:#94a3b8;margin:4px 0;font-size:11px">{where}</p>'
        if not body and not self._tool_calls:
            self._ans_start = -1
            return
        with self._view_kept():
            self._cut_from(self._ans_start).insertHtml(
                chat_render.tool_chip_html(Counter(name for name, _a in self._tool_calls),
                                           time.monotonic() - self._asked)
                + body
                + chat_render.spacer_html(14)
            )
        self._ans_start = -1

    def _check_answer(self, text: str) -> dict | None:
        """Look the figures of an answer of Ask up on the pages it cites, and keep
        what was found with the turn. The other modes check their own (Web Ask its
        sources, Diagnose its quotes) or make a file."""
        turn = self._turn
        if not answer_check.ON or self._mode != "chat" or turn is None or not turn["db_path"]:
            return None
        talk = turn["talk"] or Conversation()
        asked = "\n".join([*(question for question, _answer in talk.turns), turn["question"]])
        try:
            checked = answer_check.check(
                text, asked, self._index, turn["db_path"],
                attached=bool(talk.files or turn["extra"].get("attachments")))
        except Exception:               # noqa: BLE001 -- the answer is shown without it
            return None
        if checked:
            turn["extra"]["check"] = checked
        return checked

    def _on_done(self):
        self._set_busy(False)
        self._inp_msg.setFocus()
        self._finalize_answer()

        # Chẩn đoán: parse khối JSON cây nguyên nhân → đổ vào panel
        if self._mode in ("diagnose", "trend"):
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
            self._diag_panel.set_diagnosis(data or {})
            # The panel stays open, and what is typed next is a question about
            # this diagnosis: a new symptom is one click on Diagnose away.
            self._mode = "chat"
            self._end_turn(extra={"diagnosis": data} if data else None)
        elif self._mode == "report":
            self._mode = "chat"
            self._end_made(self._render_report_from_buffer())
        elif self._mode == "quickcard":
            self._mode = "chat"
            self._end_made(self._render_quickcard_from_buffer())
        elif self._mode == "workpackage":
            self._mode = "chat"
            self._end_made(self._render_workpackage_from_buffer())
        elif self._mode == "form":
            if form_fill.extract_spec(self._resp_buffer) is None and not self._form_retried:
                self._form_retried = True
                self._retry_form_json()
                return
            self._mode = "chat"
            self._end_made(self._render_form_from_buffer())
        elif self._mode == "web":
            # Stays in web mode: unlike a report or a card, a web question is
            # something people ask several of in a row. Ends the turn itself,
            # unless it is asking again for sources.
            self._finish_web_answer()
        else:
            self._finish_chat()

    # ── Files: changes to an attached one, and new ones ───────────────
    def _end_made(self, path: str) -> None:
        """End a turn that made a Word or Excel file, "" when it could not."""
        self._attach_made([path] if path else [])
        self._end_turn(output_path=path)

    def _finish_chat(self) -> None:
        """An answer may bring changes to an attached file, which the user allows
        or not, or files made for them."""
        spec = file_edit.extract(self._resp_buffer)
        if spec is None and file_edit.tried(self._resp_buffer) and not self._edit_retried:
            self._edit_retried = True
            prompt = file_edit.RETRY + self._resp_buffer[-60_000:]
            self._again("The list of changes could not be read — asking for it again…")
            self._run_agent(prompt, make_options(
                system_prompt="You return exact JSON and nothing else."))
            return
        runs = proposal_ask.links_html(self._turn["extra"].get("runs") if self._turn else [])
        if runs:
            self._new_line()
            self._append(runs + chat_render.spacer_html(8))
        made = []
        try:
            made = new_files.take(self._turn["asked_at"]) if self._turn else []
        except OSError as exc:
            self._note(f"⚠ A file was made but could not be copied to the reports: {exc}")
        for path in made:
            self._append_created("File created", path, [])
        self._attach_made(made)
        if len(made) == 1:
            self._open_file(made[0])
        if spec is not None:
            made += filter(None, [self._offer_edit(spec)])
        elif file_edit.tried(self._resp_buffer):
            self._note("⚠ The list of changes still could not be read. Nothing was written: "
                       "ask for the change again.")
        self._end_turn(output_path=made[0] if made else "",
                       extra={"made": made} if len(made) > 1 else None)

    def _offer_edit(self, spec: dict) -> str:
        """Work the changes into a copy in the scratch folder and show what they
        do. Returns where the copy was saved, "" when it was not."""
        given = (self._turn or {}).get("extra", {}).get("attached_files") or []
        source = file_edit.target(spec, given)
        if not source:
            self._note(f"⚠ The changes are for “{spec.get('edit_file')}”, which is not among "
                       "the attached Word and Excel files. Attach it with 📎 and ask again. "
                       "Nothing was written.")
            return ""
        self._edit_count += 1
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            changed = os.path.join(attachments.folder_for(source),
                                   f"changed_{self._edit_count}{os.path.splitext(source)[1]}")
            left_out = file_edit.apply(source, spec, changed)
            changes = file_edit.changes(source, changed)
        except Exception as exc:                        # noqa: BLE001 -- shown, not raised
            self._note(f"⚠ The changes to {os.path.basename(source)} could not be worked "
                       f"out: {exc}. Nothing was written.")
            return ""
        finally:
            QApplication.restoreOverrideCursor()
        asked = spec.get("notes")
        notes = left_out + [str(n) for n in (asked if isinstance(asked, list) else [])
                            if str(n).strip()]
        if not changes:
            self._note("⚠ The answer changes nothing in "
                       f"{os.path.basename(source)}. " + " ".join(notes))
            return ""
        link = f"edit:{self._edit_count}"
        self._edits[link] = (source, changed, changes, notes)
        return self._review_edit(link)

    def _review_edit(self, link: str) -> str:
        """Ask the user about the changes, and save the copy if they agree. This is
        the one place a changed file is written where they keep theirs."""
        source, changed, changes, notes = self._edits[link]
        name = os.path.basename(source)
        # A child of the main window, or the theme's stylesheet repaints it.
        dlg = EditDialog(self.window(), source, changes, notes)
        agreed = dlg.exec() == QDialog.Accepted
        dlg.deleteLater()
        if not agreed:
            self._new_line()
            self._append('<p style="color:#64748b;font-size:12px;margin:4px 0">'
                         f'Not saved: {_esc_html(name)} is as it was. '
                         f'<a href="{link}" style="color:#2563eb">Review the changes again'
                         '</a></p>')
            return ""
        try:
            path = new_files.reports_path(file_edit.copy_name(source))
            shutil.copyfile(changed, path)
        except OSError as exc:
            self._note(f"⚠ The changed copy could not be saved: {exc}")
            return ""
        del self._edits[link]
        n = len(changes)
        self._append_created(f"Changed copy of {name} saved, {n} change{'' if n == 1 else 's'}. "
                             "The original is as it was", path, notes)
        # A next change goes on from this copy, not from the original again.
        try:
            copy = attachments.prepare(path)
        except attachments.AttachmentError:
            copy = None
        if copy is not None and any(a.source == source for a in self._attachments):
            self._attachments = [copy if a.source == source else a for a in self._attachments]
            if source in self._made:
                self._made.add(path)
            self._refresh_attach_bar()
            self._note("📎 The copy is attached in its place, for a next change.")
        self._open_file(path)
        return path

    @staticmethod
    def _open_file(path: str) -> None:
        try:
            os.startfile(path)  # type: ignore[attr-defined]
        except OSError:
            pass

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

        # The line above names the cited pages nobody opened, by their number in
        # the answer's SOURCES block. The audit is kept with the saved answer in
        # the form the source cards stored it in.
        kept = [{"code": self._source_label(s), "path": "", "section": "",
                 "quote": s.note, "verified": s.opened, "url": s.url}
                for s in audited]
        self._end_turn(extra={"verdict": line, "level": level, "sources": kept})

    @staticmethod
    def _source_label(src) -> str:
        """"[n] Title" for a cited page, falling back to the domain."""
        title = (src.title or src.domain or src.url)[:120]
        return f"[{src.n}] {title}" if src.n else title

    def _retry_web_sources(self) -> None:
        """Ask once more when an answer came back with no sources at all.

        Part of the conversation, so that a follow-up rests on the answer with
        its sources. The question and the answer so far go back in the prompt all
        the same: they are what is to be done over.
        """
        prompt = web_research.build_retry_prompt(
            self._web_question, self._resp_buffer)
        self._again("That answer cited nothing — asking again, with sources…")
        self._ask("web", prompt, [])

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
        prompt = copilot.build_retry_json_prompt(self._resp_buffer)
        self._again("Reformatting result…")
        options = make_options(system_prompt="Bạn là trợ lý định dạng JSON chính xác.")
        self._run_agent(prompt, options)

    def _on_error(self, msg: str):
        # Render whatever did arrive before the error, and close the region:
        # left open, the next answer would replace from here and take the error
        # message down with it.
        self._finalize_answer()
        cut = msg == OUT_OF_TURNS and self._mode != "report"
        if cut:
            self._note("⚠ " + msg, "#b45309")
        else:
            safe = _esc_html(msg).replace("\n", "<br>")   # keep the CLI's lines apart
            self._append(
                f'<p style="color:#dc2626;margin:4px 0"><b>Error:</b> {safe}</p>'
                + chat_render.spacer_html(10))
            if any(words in msg for words in _MODEL_TROUBLE):
                self._note(f"Choose another model with the {self._btn_model.text()} button "
                           "at the top right of this tab, and send the question again.",
                           "#b45309")
        self._unfinished("error", "⚠ This diagnosis was cut off." if cut else
                         "⚠ The diagnosis ended with an error — see the chat.", msg, cut)

    def _on_stopped(self) -> None:
        self._finalize_answer()
        self._note("■ Stopped.")
        self._unfinished("stopped", "■ Stopped.")

    def _unfinished(self, status: str, panel: str, error: str = "", cut: bool = False) -> None:
        """What is left after an answer that did not get to its end.

        The question goes back into the box, to be sent again or reworded, unless
        the answer was only cut off: then the mode stays, and what is typed next
        goes on with it."""
        if self._mode in ("diagnose", "trend"):
            self._diag_panel.set_failed(panel)
        asked = self._turn["question"] if self._turn is not None else ""
        self._cut_off = cut
        if not cut:
            if self._mode not in ("report", "trend") and not self._inp_msg.text():
                self._inp_msg.setText(asked)
            # These start from a dialog or a button, not from a typed question:
            # left in one, the next question would be taken for its missing JSON.
            if self._mode in ("form", "report", "trend"):
                self._mode = "chat"
        self._set_busy(False)
        self._inp_msg.setFocus()
        # Kept only when part of an answer had arrived; a turn that ended before
        # saying anything holds nothing worth reopening.
        self._end_turn(status=status, error=error)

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
            "talk": None,           # the Conversation it is part of
        }

    def _end_turn(self, status: str = "ok", error: str = "",
                  output_path: str = "", extra: dict | None = None) -> None:
        """File the turn just answered in the history.

        The cited documents are resolved here, with the revision each is at
        now, so that reopening the answer later can tell whether any of them
        has been superseded since.

        Every question ends here, whatever its mode and however it ended, so the
        lit tile is set here to the mode the next question goes to.
        """
        turn, self._turn = self._turn, None
        self._sync_mode_tiles()
        self._ahead.start()
        if turn is None:
            return
        answer = "\n\n".join(turn["parts"]).strip()
        if not answer:
            return
        talk = turn["talk"]
        if talk is not None:
            talk.add(turn["question"], answer)
            if turn["mode"] == "web":       # the document conversation may lean on it
                self._talks["db"].unseen.append((turn["question"], answer))
            turn["extra"]["session"] = talk.session
            self._sync_hint()

        db = turn["db_path"]
        cited: list[dict] = []
        mtime = None
        if db:
            try:
                mtime = os.path.getmtime(db)
            except OSError:
                pass
            pairs = [(code, self._index.find(code)[0].path)
                     for code in citations.cited(answer, self._index)][:_CITED_KEEP]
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

    def _show_saved_turn(self, turn_id: int) -> None:
        """Put a saved question and its answer back in the chat, at no cost.

        The answer is shown as it was given. What may have changed since is said
        under it: a cited document that has a newer revision now, or a DB that
        is no longer where it was. The next question carries on from it.
        """
        if self._working:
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

        self._new_conversation()
        self._carry_on_from(rec)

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
        if extra.get("card"):
            self._append(extra["card"] + chat_render.spacer_html(8))

        grab = _PANEL_JSON.get(mode)
        text = answer
        if grab is not None and grab(answer) is not None:
            text = copilot.strip_json_fences(answer)
        # Code links resolve against the DB loaded now, the same as for a fresh
        # answer.
        body = self._as_html(text, mode, checked=extra.get("check"))
        counts = dict(Counter(name for name, _args in (rec.get("tools") or [])))
        self._append(chat_render.tool_chip_html(counts, rec.get("seconds") or 0) + body
                     + chat_render.spacer_html(8))

        notes: list[str] = []
        if rec.get("status") == "stopped":
            notes.append('<p style="color:#b45309;font-size:11px;margin:2px 0">'
                         '■ This answer was stopped before it was finished.</p>')
        elif rec.get("status") != "ok":
            notes.append(
                '<p style="color:#b45309;font-size:11px;margin:2px 0">'
                f'⚠ This answer ended with an error: {_esc_html(rec.get("error") or "")}</p>')

        notes.extend(filter(None, [proposal_ask.links_html(extra.get("runs"))]))
        for out in map(app_data.now_at, extra.get("made") or filter(None, [rec.get("output_path")])):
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

        diag = extra.get("diagnosis")
        if isinstance(diag, dict) and diag.get("causes"):
            self._show_diag_panel(True)
            self._diag_panel.set_diagnosis(diag)
        else:
            # A cause tree left open from another diagnosis is not this answer's.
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

        # The calls the answer made are not listed: the chip above it counts
        # them, and its document codes are the citations.
        if mode in _REASKABLE:
            notes.append('<p style="font-size:12px;margin:6px 0">'
                         f'<a href="hist:ask:{turn_id}" style="color:#2563eb">'
                         '↻ Ask again</a>'
                         '<span style="color:#94a3b8;font-size:11px">'
                         ' &nbsp;·&nbsp; or type a question to follow up on this answer'
                         '</span></p>')

        if notes:
            self._append("".join(notes) + chat_render.spacer_html(10))
        self._chat.moveCursor(QTextCursor.Start)

    def _carry_on_from(self, rec: dict) -> None:
        """Make a saved answer the one the next question follows.

        In its Claude Code session when it was the last of it, so the agent still
        has what it read. A session that went on after it would answer about its
        own last answer, and one that worked on another DB would read that: there
        the question and the answer are handed over as text."""
        web = rec.get("mode") == "web"
        self._mode = "web" if web else "chat"
        extra, db = rec.get("extra") or {}, rec.get("db_path") or ""
        session = str(extra.get("session") or "")
        if session and not (
                (web or os.path.normcase(db) == os.path.normcase(self._db_path))
                and history.last_of_session(session) == rec["id"]):
            session = ""
        self._talks["web" if web else "db"] = Conversation(
            session, [(rec.get("question") or "", rec.get("answer") or "")],
            files=set(extra.get("attached_files") or ()) if session else set())
        self._sync_mode_tiles()

    def _on_history_link(self, href: str) -> None:
        """hist:ask:<id> asks the saved question again."""
        try:
            _scheme, action, tid = href.split(":", 2)
            rec = history.load(int(tid))
        except Exception:
            return
        if rec is None:
            return
        if action == "ask":
            if self._working:
                return
            # The question alone, as it was asked: not a follow-up on its answer.
            self._talks = {"db": Conversation(), "web": Conversation()}
            self._cut_off = False
            mode = rec.get("mode") or "chat"
            self._mode = mode
            self._sync_mode_tiles()
            self._show_diag_panel(mode == "diagnose")
            self._inp_msg.setText(rec.get("question") or "")
            if self._attach_again(rec.get("extra") or {}):
                self._on_send()
            self._inp_msg.setFocus()

    def _attach_again(self, extra: dict) -> bool:
        """Attach the files a saved question was asked with. False when some are
        gone: the question then waits in the box, for the answer would be to
        another question without them."""
        names = extra.get("attachments") or []
        sources = extra.get("attached_files") or []
        found = [p for p in sources if os.path.isfile(p)]
        if found:
            self._add_attachments(found)
        have = {os.path.basename(p) for p in found}
        gone = [n for n in names if n not in have]
        if gone:
            self._note(f"📎 This question was asked with {', '.join(gone)} attached, which "
                       "is not there any more. Attach it again, or press Send to ask "
                       "without it.", "#b45309")
        return not gone
