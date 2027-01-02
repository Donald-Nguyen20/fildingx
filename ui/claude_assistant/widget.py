"""ui/claude_assistant/widget.py -- Data Brain: questions about the plant, answered by Claude.

At the left stand the questions asked before (history_card.py). Over the chat is said what is
answered from, the document DB and the folder of DCS logic, and by which model; under it is the
line a question is typed in, with the ways of asking (composer.py, modes.py). A diagnosis opens
a panel with its causes beside the chat (diagnosis_panel.py).

What is here is the way of a question from being sent to being filed: what the agent is told and
given (agent.py, copilot.py), its words shown as they are written, the changes it proposes and
the files it makes, and the record that is kept (history.py). The asking runs on a thread of its
own (worker.py).
"""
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
from contextlib import closing
from datetime import date, datetime
from typing import NamedTuple

from PySide6.QtCore import QEvent, QPoint, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QActionGroup, QDesktopServices, QKeySequence
from PySide6.QtWidgets import (QApplication, QDialog, QFileDialog, QLineEdit, QMenu, QMessageBox, QSplitter, QVBoxLayout,
                               QWidget)

import paths
from core import app_data, cited_place, llm_config, long_paths
from ui import icons, kit, themes
from ui.chat import Chat, is_picture
from ui.claude_assistant import (answer_check, attachments, chat_render, citations, copilot, dcs_files, file_edit, form_fill,
                                 history, modes, new_files, own_lookup, run_ask, run_chart, sheet_pictures,
                                 tool_steps, trend_chart, web_research)
from ui.claude_assistant.agent import make_options
from ui.claude_assistant.cli_locator import INSTALL_HINT, find_claude_cli
from ui.claude_assistant.composer import Composer
from ui.claude_assistant.conversation import Conversation
from ui.claude_assistant.create_file_dialog import CreateFileDialog
from ui.claude_assistant.diagnosis_panel import DiagnosisPanel
from ui.claude_assistant.edit_dialog import EditDialog
from ui.claude_assistant.history_card import HistoryCard
from ui.claude_assistant.page_viewer import PageViewer
from ui.claude_assistant.trend_dialog import TrendDataDialog
from ui.claude_assistant.worker import OUT_OF_TURNS, AgentWorker
from ui.logic_sheet import LogicSheetWindow
from ui.paper import esc, grid, muted, picture

# The modes that end in a Word file the app writes: what it is, and what reads its contents
# out of the answer and writes it.
_MAKES = {
    "report":      ("KV-OP report", copilot.extract_report_json, copilot.render_report),
    "quickcard":   ("Quick reference card", copilot.extract_quickcard_json, copilot.render_quickcard),
    "workpackage": ("Work package", copilot.extract_workpackage_json, copilot.render_workpackage),
}

# An answer in one of these modes ends with a ```json``` block that the panel, or the file made
# from it, shows in full: the chat leaves the block out once it parses. Trend Data is a diagnosis
# with data attached, and its block is a diagnosis.
_PANEL_JSON = {
    "diagnose": copilot.extract_diagnosis_json,
    "trend":    copilot.extract_diagnosis_json,
    "form":     form_fill.extract_spec,
    "chat":     file_edit.extract,              # changes to an attached file (EditDialog)
    **{mode: read for mode, (_what, read, _write) in _MAKES.items()},
}

# Saved turns that "Ask again" can repeat from the question alone. A report is built from a
# diagnosis and Trend Data from a pasted export, neither of which the question carries.
_REASKABLE = {"chat", "diagnose", "quickcard", "workpackage", "web"}

# Cited documents recorded with a saved answer. An answer citing more is a list, not a set of
# sources, and the first ones are the ones it leaned on.
_CITED_KEEP = 100

# How often the piece being written is drawn again. A long one takes longer to draw, and is then
# drawn less often (_draw_live).
_LIVE_MS = 120
# Nothing is written faster than this, in letters a second: what comes faster was held back on
# its way and arrives in a lump, as the 5.6 models' answers do after a lookup. It is written out
# over about _WRITE_OUT_S, less than the 2.4-6.7 s that pass between the last letter and the end
# of the question.
_FASTEST = 1000
_WRITE_OUT_S = 2.0

# What Claude Code says of a model it is too old for, or the account has not got.
_MODEL_TROUBLE = ("does not support this model", "issue with the selected model")

# How a web answer's sources came out: the ink and the sign of the line that says so.
_VERDICTS = {"ok": ("green", "check"), "warn": ("amber", "warning"), "bad": ("red", "warning")}

_NEEDS_DB = "Select a document DB first, at the top of this tab: this mode answers from it."
_NEEDS_LOGIC = "Select the DCS logic folder first, at the top of this tab."
_READ_LONG = 8000                               # ms: a message that takes some reading


def _local_files(mime) -> list[str]:
    """The files a drop or the clipboard names; none for a folder or a web link."""
    if mime is None or not mime.hasUrls():
        return []
    return [u.toLocalFile() for u in mime.urls()
            if u.isLocalFile() and os.path.isfile(u.toLocalFile())]


def _is_attachable(mime) -> bool:
    return bool(_local_files(mime)) or is_picture(mime)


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


def _attached(names) -> str:
    """The line in a question's bubble that names its files."""
    return "Attached: " + ", ".join(names) if names else ""


def _file_html(what: str, path: str, checks=()) -> str:
    """A file that was made: its name as a link, what and where it is, and what to check in it
    before use."""
    c = themes.now()
    shown = grid(
        f"<tr><td width='26'>{picture('file-text', c.green, 22)}</td>"
        f"<td><a href='{esc(QUrl.fromLocalFile(path).toString())}'><b>{esc(os.path.basename(path))}</b></a>"
        f"<br><span style='font-size:13px'>{muted(f'{what} · {os.path.dirname(path)}')}</span></td></tr>", padding=10)
    if checks:
        shown += chat_render.note_html("Check before use:", "amber", "warning") + "<ul style='margin:0 0 8px 0'>" + "".join(
            f"<li style='color:{c.ink2}'>{esc(check)}</li>" for check in checks) + "</ul>"
    return shown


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

# Keeps a console from flashing over a --windowed build. 0 on anything but
# Windows, where subprocess rejects a non-zero value.
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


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


class _Source(kit.Pill):
    """Something the answers rest on. A click chooses it, or another, or none."""
    picked = Signal()
    cleared = Signal()

    def __init__(self, picture: str, nothing: str, tip: str):
        super().__init__(picture)
        self._path, self._nothing, self._tip = "", nothing, tip
        self.clicked.connect(self._on_click)
        self.show_source("")

    def show_source(self, path: str, more: str = "", tip: str = "", trouble: bool = False) -> None:
        self._path = path
        self.say(os.path.basename(path.rstrip("\\/")) or self._nothing, more if path else "",
                 "3" if not path else "amber" if trouble else "")
        self.setToolTip(f"{path}\n\n{tip}" if path else self._tip)

    def _on_click(self) -> None:
        if not self._path:
            self.picked.emit()
            return
        menu = QMenu(self)
        menu.addAction(icons.icon("folder-open"), "Select another…").triggered.connect(lambda: self.picked.emit())
        menu.addAction(icons.icon("x"), "Do not use it").triggered.connect(lambda: self.cleared.emit())
        menu.exec(self.mapToGlobal(QPoint(0, self.height() + 3)))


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
        self._ahead = QTimer(self, singleShot=True, interval=500, timeout=self._get_ready)
        self._told: Conversation | None = None  # the conversation the answer coming belongs to
        self._working = False                   # from the question sent to its answer complete
        self._asked = 0.0                       # when, for the time beside "Working…"

        self._db_path = ""
        self._base_path = ""                    # the folder the DB's file paths are relative to
        self._index = citations.DocIndex()      # the DB's files by document code
        self._dcs_shown = ""                    # the folder of DCS logic that was chosen
        self._dcs_folder = ""                   # the same, when there is logic in it: one .db for a controller
        self._dcs_count = 0                     # how many of them there are
        self._dcs_state = ""                    # "preparing…", then "ready"
        self._dcs_notes: list[str] = []         # what came of making the two files below
        self._signal_map = ""                   # the map of its signal names, once it is there
        self._logic_table = ""                  # its logic worked out, once that is there
        self._dcs_files: dcs_files.DcsFiles | None = None       # getting those two ready

        # What the next question carries on from: one conversation about the plant's
        # documents, whatever the mode, and one for Web Ask.
        self._talks = {"db": Conversation(), "web": Conversation()}
        self._talk_id: int | None = None        # the conversation on the screen, as it is kept; None before it is
        self._mode = "chat"                     # the kind of turn being made, or the next one (modes.Mode.key)
        # The last answer was cut off for having taken too many steps. What is typed next
        # goes on with it, in its own mode, rather than being taken for a new symptom or the
        # name of an equipment.
        self._cut_off = False
        # The turn being answered, kept for the history from the question being sent to the
        # answer being complete -- across a retry, which is still the same question. None
        # between turns.
        self._turn: dict | None = None
        self._symptom = ""                      # of the diagnosis being made
        self._diag_retried = False              # asked once more for a block that could not be read
        self._edit_retried = False
        self._form_retried = False
        self._web_retried = False               # asked once more for the sources left out
        self._web_question = ""                 # what that has to repeat
        self._form_template = self._form_outline = ""

        self._attachments: list[attachments.Attachment] = []    # kept from one question to the next until removed
        self._attach_dir = ""
        self._made: set[str] = set()            # those of them that were made here
        self._edits: dict[str, tuple] = {}      # changes worked out and not saved, by the link that shows them
        self._edit_count = 0
        attachments.prune_scratch()

        # The answer as it comes: cut at each lookup into pieces, and swapped for the finished
        # one once it is complete.
        self._pieces: list[str] = []
        self._resp_buffer = ""                  # the answer, once complete (_finalize_answer)
        self._ans_start: int | None = None      # where in the chat it begins; None while there is none
        # Every tool call of it, with its arguments. Web research needs them: which URLs
        # WebFetch really opened is the only way to tell a page the answer read from one it
        # merely credited.
        self._tool_calls: list[tuple[str, dict]] = []
        self._last_step = ""                    # the lookup named last in the chat
        # The piece being written, letter by letter, and where in the chat it stands: drawn
        # over again as it grows, and once more when it is whole.
        self._live = ""
        self._live_start: int | None = None
        self._whole = ""                        # the same piece once whole, until it is all shown
        self._shown = 0                         # how many of its letters the chat shows
        self._pace = 0.0                        # letters a second, while a lump is written out
        self._live_timer = QTimer(self, singleShot=True, interval=_LIVE_MS, timeout=self._draw_live)
        self._clock = QTimer(self, interval=1000, timeout=self._sync_hint)

        # Sign-in state, read again when the login console closes and now and then while it is
        # open. It used to stop at the first "signed in", which when switching accounts is the
        # old one, read before the browser opened.
        self._auth_worker = AuthStatusWorker(self)
        self._auth_worker.done.connect(self._on_auth_status)
        self._auth = ""                         # the state it read last
        self._login: subprocess.Popen | None = None
        self._auth_polls = 0
        self._auth_timer = QTimer(self, interval=4000, timeout=self._poll_auth)

        self._viewer: PageViewer | None = None
        self._sheet_window = None               # the DCS logic sheet that a picture or a card's name opens
        self._run_window = None                 # a case run on the DCS logic, which the chart under an answer opens
        self._sims: dict = {}                   # {its number: run} of the charts in the chat

        # A model this version does not offer any more gives way to the default.
        chosen = _load_saved()
        self._model = chosen.get("model")
        if self._model not in [m[0] for m in llm_config.CLAUDE_MODELS]:
            self._model = llm_config.DEFAULT_CLAUDE_MODEL
        self._effort = chosen.get("effort")
        if self._effort not in [e[0] for e in llm_config.CLAUDE_EFFORTS]:
            self._effort = llm_config.DEFAULT_CLAUDE_EFFORT

        self._build_ui()

        # The DB and the logic folder of the last time, which are not written again.
        saved = _load_saved_paths()
        if saved.get("db_path"):
            self._apply_db_path(saved["db_path"], persist=False)
        if saved.get("dcs_folder"):
            self._apply_dcs_folder(saved["dcs_folder"], persist=False)

        self._refresh_auth_status()

    # ── What it is made of ────────────────────────────────────────────
    def _build_ui(self):
        self._history = HistoryCard()
        self._history.new_asked.connect(self._on_new)
        self._history.opened.connect(self._show_talk)
        self._history.deleted.connect(self._on_deleted)

        self._chat = Chat()
        self._chat.anchorClicked.connect(self._on_chat_anchor)
        self._composer = Composer()
        self._composer.picked.connect(self._on_mode)
        self._composer.sent.connect(self._on_send)
        self._composer.stopped.connect(self._worker.stop)       # _on_stopped follows, within about two seconds
        self._composer.attach.connect(self._on_attach)
        self._composer.removed.connect(self._remove_attachment)
        self._composer.input.textEdited.connect(lambda _text: self._ahead.isActive() or self._ahead.start())
        # Files dropped and pictures pasted: the chat and the input line both take them. The
        # chat's drops arrive at its viewport, its keys at itself.
        self._chat.setAcceptDrops(True)
        for watched in (self._chat, self._chat.viewport(), self._composer.input):
            watched.installEventFilter(self)

        talk = QWidget()
        col = QVBoxLayout(talk)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(kit.GAP - 2 * kit.Card.EDGE + 2)
        col.addWidget(self._chat, 1)
        col.addWidget(self._composer)

        self._diag_panel = DiagnosisPanel()     # beside the chat while there is a diagnosis
        self._diag_panel.generate_report.connect(self._on_generate_report)
        self._diag_panel.open_evidence.connect(self._show_evidence)
        self._diag_panel.hide()
        self._beside = QSplitter(Qt.Horizontal)
        self._beside.setHandleWidth(kit.GAP)
        self._beside.setChildrenCollapsible(False)
        self._beside.addWidget(talk)
        self._beside.addWidget(self._diag_panel)
        self._beside.setStretchFactor(0, 1)

        right = QWidget()
        col = QVBoxLayout(right)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(kit.GAP - kit.Card.EDGE)
        col.addLayout(self._build_header())
        # The extra instructions, opened by the button over them. As a row of its own they took
        # a line above every answer for a field few fill in.
        self._inp_system = QLineEdit()
        self._inp_system.setPlaceholderText("Added to every question, e.g. Answer briefly, in Vietnamese")
        self._inp_system.textChanged.connect(lambda _text: self._sync_system_button())
        self._inp_system.hide()
        self._sync_system_button()
        col.addWidget(self._inp_system)
        col.addWidget(self._beside, 1)

        splitter = kit.FoldSplitter(share=0.2, least=270, most=360)
        splitter.addWidget(self._history)
        splitter.addWidget(right)
        splitter.setCollapsible(1, False)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.addWidget(splitter)
        self._light(modes.ASK)

    def _build_header(self):
        """What the answers rest on, at the left; the model that gives them and the account it
        is paid by, at the right."""
        self._db_source = _Source("database", "No document DB", "Select the database of documents to answer from")
        self._db_source.picked.connect(self._pick_db)
        self._db_source.cleared.connect(self._clear_db)
        self._dcs_source = _Source("cpu", "No logic folder", "Select the folder of DCS logic databases to answer from")
        self._dcs_source.picked.connect(self._pick_dcs)
        self._dcs_source.cleared.connect(self._clear_dcs)

        self._model_pill = kit.Pill("brain")
        self._model_pill.setToolTip("The model that answers, and how much it thinks and looks up.\n"
                                    "Counts from the next question; the conversation goes on.")
        self._model_pill.setMenu(self._model_menu())
        self._say_model()
        self._btn_system = kit.button("", "settings", kind="quiet", checkable=True)
        self._btn_system.toggled.connect(self._show_system_row)

        # The button is always there: signed in, it signs in again or with another Claude
        # account. Hidden then, as it was for a while, there was no way to switch accounts
        # from the app.
        self._who = kit.Elided("checking sign-in…")
        self._who.setProperty("ink", "3")
        self._who.setMaximumWidth(240)
        self._btn_login = kit.button("Login", "log-in", self._on_login,
                                     "Sign in to Claude Code: opens the OAuth flow in a console window")
        edge = kit.Card.EDGE
        return kit.line(self._db_source, self._dcs_source, None, self._model_pill, self._btn_system, self._who,
                        self._btn_login, gap=8, margins=(edge, edge, edge, 0))

    def _model_menu(self) -> QMenu:
        """Which model answers and how long it thinks, from the next question on."""
        menu = QMenu(self)
        for title, key, rows in (
                ("Model", "model", [(i, f"{name}  –  {what}") for i, name, what in llm_config.CLAUDE_MODELS]),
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
                action.triggered.connect(lambda _checked=False, k=key, v=value: self._choose(k, v))
                group.addAction(action)
        return menu

    def _choose(self, key: str, value: str) -> None:
        """Take a model or an effort from the menu, and keep it for the next run."""
        setattr(self, "_" + key, value)
        _save_choice(key, value)
        self._say_model()

    def _say_model(self) -> None:
        self._model_pill.say(next(m[1] for m in llm_config.CLAUDE_MODELS if m[0] == self._model),
                             dict(llm_config.CLAUDE_EFFORTS)[self._effort])

    def _show_system_row(self, show: bool) -> None:
        self._inp_system.setVisible(show)
        if show:
            self._inp_system.setFocus()

    def _sync_system_button(self) -> None:
        """The button of the instructions is lit while the field holds some, open or not."""
        held = bool(self._inp_system.text().strip())
        self._btn_system.setIcon(icons.icon("settings", "accent" if held else "ink2", "accent"))
        self._btn_system.setToolTip("Extra instructions, sent with every question" + (": on" if held else ""))

    def restyle(self) -> None:
        self._chat.restyle()
        self._diag_panel.restyle()

    # ── How the next question is asked ────────────────────────────────
    def _light(self, mode: modes.Mode) -> None:
        """Say which mode the next question goes by."""
        self._composer.light(mode)
        self._chat.greet(mode.picture, mode.tint, mode.label, mode.what)
        self._sync_hint()

    def _sync_hint(self) -> None:
        """The words in the empty input line: what the lit mode takes, or how long the answer
        has been worked on."""
        lit = self._composer.mode()
        if self._working:
            if self._composer.stopping():
                return
            hint = f"Working…  {chat_render.clock(time.monotonic() - self._asked)}"
        elif self._cut_off:
            hint = "Send \"continue\" to go on with this answer, or pick a mode"
        elif lit is modes.ASK and self._talks["db"]:
            hint = "Ask a follow-up, or a new question"
        elif lit is modes.WEB_ASK and self._talks["web"]:
            hint = "Ask a follow-up on the web"
        else:
            hint = lit.hint
        self._composer.input.setPlaceholderText(hint)

    def _on_mode(self, mode: modes.Mode) -> None:
        """A mode was clicked. What was already typed stays: it is often typed first, and the
        mode picked after."""
        typed = self._composer.input.text().strip()
        self._cut_off = False
        self._mode = mode.key
        self._light(mode)
        if mode.key not in ("chat", "web") and not self._db_path:
            kit.say(self._chat, _NEEDS_DB)
        if mode in (modes.CREATE_FILE, modes.TREND_DATA):
            if not self._db_path or not self._from_dialog(mode, typed):
                self._mode = "chat"
                self._light(modes.ASK)
            return

        self._show_diag_panel(mode is modes.DIAGNOSE)
        if mode is modes.DIAGNOSE:
            last = copilot.load_last_diagnosis()
            if last and last.get("causes"):
                self._diag_panel.set_diagnosis(last, restored=True)
            else:
                self._diag_panel.reset()
        self._composer.input.setFocus()

    def _from_dialog(self, mode: modes.Mode, typed: str) -> bool:
        """The two modes that start from a dialog of their own. False: cancelled."""
        if mode is modes.CREATE_FILE:
            self._show_diag_panel(False)
            dlg = CreateFileDialog(self, typed)
            if dlg.exec() != QDialog.Accepted:
                return False
            self._composer.input.clear()
            self._run_create_file(*dlg.values())
            return True
        dlg = TrendDataDialog(self, self._db_path, self._dcs_folder)
        ran = dlg.exec() == QDialog.Accepted
        if ran:
            self._run_trend_diagnosis(*dlg.values(), dlg.chart_link())
        dlg.deleteLater()               # the data of a shift is not small
        return ran

    def _show_diag_panel(self, show: bool) -> None:
        """Open or close the causes of a diagnosis, beside the chat."""
        if show and self._diag_panel.isHidden():
            wide = self._beside.width()
            self._diag_panel.show()
            self._beside.setSizes([int(wide * 0.64), int(wide * 0.36)])
        self._diag_panel.setVisible(show)

    # ── What is answered from ─────────────────────────────────────────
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
        if used != self._db_path and self._talks["db"]:
            if persist:
                self._note("The document DB has changed: the next question starts a new "
                           "conversation.")
            self._talk_id = None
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
        """Say of the DB what its contents justify (_DbSnapshot)."""
        if snap.error:
            more, tip = "could not be read", f"Could not read this database:\n{snap.error}"
        elif snap.missing:
            more = "not used: contents not searchable"
            tip = (f"Not used: its contents cannot be searched (missing: {', '.join(snap.missing)}).\n"
                   "Make a new one with Tools → Create DB.")
        elif not snap.files:
            more, tip = "no documents", "Opened, but it contains no indexed documents."
        else:
            more = f"{len(snap.files):,} documents"
            tip = f"{more} indexed."
        self._db_source.show_source(path, more, tip, trouble=not snap.usable())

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

    def _pick_db(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Select the document DB", "", "SQLite DB (*.db *.sqlite)")
        if path:
            self._apply_db_path(path)

    def _clear_db(self) -> None:
        self._apply_db_path("")

    def _apply_dcs_folder(self, path: str, persist: bool = True) -> None:
        """Answer from this folder of DCS logic; "" for none.

        A folder with no .db in it is kept out of the system prompt entirely rather than
        handed over as a source that answers nothing: the assistant would then cite a tool
        that fails on every call."""
        count = len(glob.glob(os.path.join(glob.escape(path), "*.db"))) if path else 0
        self._dcs_shown, self._dcs_count = path, count
        self._dcs_folder = path if count else ""
        self._dcs_state, self._dcs_notes = "", []
        self._show_dcs_status()
        if persist:
            _save_choice("dcs_folder", path)
        self._signal_map = self._logic_table = ""
        self._get_dcs_files()

    def _show_dcs_status(self) -> None:
        n = self._dcs_count
        self._dcs_source.show_source(
            self._dcs_shown, " · ".join(filter(None, (f"{n} controllers", self._dcs_state))) if n else "no logic database",
            "\n".join([f"{n} controller databases." if n else "No .db file here: no control logic to read.", *self._dcs_notes]),
            trouble=not n)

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
                self._dcs_notes.append(f"No map of its signal names: {error}")
                self._show_dcs_status()

    def _on_table_making(self) -> None:
        if self._dcs_files.folder == self._dcs_folder:
            self._dcs_state = "preparing…"
            self._show_dcs_status()

    def _on_logic_table(self, path: str, error: str) -> None:
        files, self._dcs_files = self._dcs_files, None
        files.deleteLater()
        if files.folder != self._dcs_folder:
            self._get_dcs_files()
            return
        self._logic_table = path
        self._ahead.start()
        self._dcs_state = "ready" if path else ""
        self._dcs_notes.append(f"Its logic is not worked out, so the drawings are read instead: {error}" if error
                               else "Its logic is worked out, for DB Search and for questions here.")
        self._show_dcs_status()

    def _pick_dcs(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Select the folder of DCS logic databases", self._dcs_folder)
        if path:
            self._apply_dcs_folder(path)

    def _clear_dcs(self) -> None:
        self._apply_dcs_folder("")

    # ── What a link in the chat opens ─────────────────────────────────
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

        A web source goes to the system browser: this pane renders a subset of HTML 4 and is
        no place to try to show a page."""
        text = url.toString()
        # As it was written: toString() has undone part of the encoding.
        written = bytes(url.toEncoded()).decode("ascii")
        if chat_render.is_web_link(text) or text.startswith("file:"):        # a file that was made
            QDesktopServices.openUrl(QUrl(text))
        elif text.startswith("copy:"):          # the picture at the top of an answer
            self._chat.copy_answer(int(text[5:]))
            kit.say(self._chat, "Answer copied")
        elif text.startswith("again:"):         # under a saved answer
            self._ask_again(int(text[6:]))
        elif text.startswith("edit:"):          # changes that were not saved the first time
            if text in self._edits:
                self._review_edit(text)
        elif text.startswith(trend_chart.LINK_SCHEME):          # the chart of a trend analysis
            if not trend_chart.open_window(self, text):
                kit.say(self._chat, "This chart is no longer held in memory. Open Trend Data and import the file again "
                                    "to draw it.", _READ_LONG)
        elif text.startswith(run_ask.LINK_SCHEME):              # a case run on it in time
            self._show_sim(*(self._sims[number] for number in text.removeprefix(run_ask.LINK_SCHEME).split("+")))
        elif text.startswith(sheet_pictures.LINK_SCHEME):       # the sheet a piece of logic is drawn from
            self._draw_signal(*sheet_pictures.link_of(written))
        elif text.startswith(own_lookup.LINK_SCHEME):           # a signal the app looked up
            self._draw_signal(own_lookup.ref_of(written))
        elif text.startswith(chat_render.DOC_LINK_SCHEME):
            self._show_cite(citations.parse_href(written))

    def _draw_signal(self, ref: str, name: str = "") -> None:
        """Open the sheet of the DCS logic folder loaded now that makes the signal at `ref`,
        the signal marked on it (ui/logic_sheet.py)."""
        if window := self._sheets():
            window.show_signal(self._dcs_folder, ref, name, bring_up=True)

    def _sheets(self) -> LogicSheetWindow | None:
        """The window of the logic sheets, about to show one; None when no folder is chosen."""
        if not self._dcs_folder:
            kit.say(self._chat, _NEEDS_LOGIC + " The sheet is read from it.")
            return None
        if self._sheet_window is None:
            self._sheet_window = LogicSheetWindow(self.window(), cards=False)
            self._sheet_window.settled.connect(self.unsetCursor)
        if not self._sheet_window.isVisible():
            self.setCursor(Qt.BusyCursor)       # it opens once drawn, a second the first time
        return self._sheet_window

    def _show_sim(self, run: dict, other: dict | None = None) -> None:
        """A case the answer ran on the DCS logic: its curves and its events, and the curves of
        the one it is compared with."""
        if self._run_window is None:
            self._run_window = run_chart.RunWindow(self.window())
            self._run_window.sheet.connect(self._show_sim_sheet)
        self._run_window.show_run(run, other)

    def _show_sim_sheet(self, ref: str, name: str, case: str, until: float) -> None:
        """A sheet with Simulate on, as that case leaves the plant at that time."""
        if window := self._sheets():
            window.show_case(self._dcs_folder, ref, name, case, until)

    def _sims_html(self, extra: dict) -> str:
        """The charts of the cases an answer ran."""
        runs = extra.get("sims") or []
        self._sims.update((run["id"], run) for run in runs)
        return run_chart.html(runs, self._chat.room(), self._chat.devicePixelRatioF())

    def _show_cite(self, cite: citations.Cite) -> None:
        """The page a citation names, with its words framed. A Word or Excel file has no page
        to show and opens in its own program."""
        file = self._index.pick(cite.code, cite.rev)
        path = self._abs_source_path(file.path) if file else ""
        if file is None or not long_paths.exists(path):
            QMessageBox.information(
                self, "Not found", f"The file is no longer at:\n{path}" if path else
                f"No file of this DB carries the number or the name:\n{cite.code}")
            return
        if not cited_place.is_pdf(path):
            self._open_file(path)
            return
        if self._viewer is None:
            self._viewer = PageViewer(self.window())
        self._viewer.show_cite(self._db_path, self._base_path, self._index.find(cite.code), file, cite)

    def _show_evidence(self, evidence: dict) -> None:
        """The page a diagnosis's evidence was quoted from."""
        named = str(evidence.get("doc_number") or "")
        code = self._index.named(named) or named
        quote = str(evidence.get("quote") or "").strip()
        self._show_cite(citations.Cite(code, words=(quote,) if quote else ()))

    def _open_file(self, path: str) -> None:
        try:
            long_paths.start(path)
        except OSError as exc:
            kit.say(self._chat, f"Could not open {os.path.basename(path)}: {exc.strerror or exc}", _READ_LONG)

    def _logic_block(self, lines: list[str]) -> str | None:
        """A fenced logic tree, shown as the sheet of the DCS design that makes its signal
        (sheet_pictures.py); None leaves it as text.

        Sized to the chat as it is now. A picture that fails for any reason falls back to the
        text block: the tree is evidence the answer rests on, and a bug in the picture must not
        take it off the screen."""
        try:
            return sheet_pictures.chat_html(lines, self._dcs_folder, self._chat.room(), self._chat.devicePixelRatioF())
        except Exception as e:                  # noqa: BLE001 -- see above
            print(f"[sheet_pictures] drawing failed, showing text: {e!r}", file=sys.stderr)
            return None

    # ── Attached files ────────────────────────────────────────────────
    def _on_attach(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(self, "Attach files to the question", self._attach_dir,
                                                attachments.FILE_FILTER)
        if files:
            self._attach_dir = os.path.dirname(files[0])
            self._add_attachments(files)

    def _add_attachments(self, files: list[str]) -> None:
        """Attach files, converting the ones Read cannot take as they are.

        A file that cannot be attached is told of in passing rather than in a dialog: a drop
        of ten files with one bad one should not stop on it."""
        have = {os.path.normcase(os.path.abspath(a.source)) for a in self._attachments}
        problems: list[str] = []
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            for path in files:
                key = os.path.normcase(os.path.abspath(path))
                if key in have:
                    continue
                if len(self._attachments) >= attachments.MAX_FILES:
                    problems.append(f"At most {attachments.MAX_FILES} files can be attached; the rest were left out.")
                    break
                try:
                    self._attachments.append(attachments.prepare(path))
                    have.add(key)
                except attachments.AttachmentError as e:
                    problems.append(str(e))
        finally:
            QApplication.restoreOverrideCursor()
        self._composer.show_files(self._attachments)
        self._say_not_attached(problems)

    def _say_not_attached(self, problems: list[str]) -> None:
        if problems:
            kit.say(self._chat, "\n".join(problems), _READ_LONG)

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
        self._note("Attached for your next message: say what to change. If you change it "
                   "yourself first, save it before you ask.", sign="paperclip")

    def _reread_changed(self) -> None:
        """Read again the attached files that were saved since they were attached."""
        for i, a in enumerate(self._attachments):
            if attachments.changed(a):
                try:
                    self._attachments[i] = attachments.prepare(a.source)
                    self._talks["db"].files.discard(a.source)       # no longer as it was read
                except attachments.AttachmentError as exc:
                    self._say_not_attached([str(exc)])

    def _paste_attachments(self) -> bool:
        """Attach the files or the picture on the clipboard. False when it holds
        neither, and the paste is the text box's own."""
        clipboard = QApplication.clipboard()
        mime = clipboard.mimeData()
        files = _local_files(mime)
        if files:
            self._add_attachments(files)
            return True
        if not is_picture(mime):
            return False
        image = clipboard.image()
        path = ""
        if not image.isNull():
            try:
                path = attachments.pasted_picture_path()
            except OSError as e:
                print(f"[attachments] no folder for a pasted picture: {e!r}", file=sys.stderr)
        if path and image.save(path, "PNG"):
            self._add_attachments([path])
        else:
            self._say_not_attached(["The picture on the clipboard could not be attached. Save it as a file and attach that."])
        return True

    def _show_input_menu(self, pos) -> None:
        """The input line's own menu, with a way to paste a picture: its Paste is
        greyed out when the clipboard holds no text."""
        menu = self._composer.input.createStandardContextMenu()
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        menu.addSeparator()
        menu.addAction("Attach from clipboard").triggered.connect(lambda: self._paste_attachments())
        menu.popup(pos)

    def _remove_attachment(self, att) -> None:
        self._attachments = [a for a in self._attachments if a is not att]
        self._composer.show_files(self._attachments)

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
            self._note(f"This question was asked with {', '.join(gone)} attached, which is not there any more. "
                       "Attach it again, or press Send to ask without it.", "amber", "paperclip")
        return not gone

    def eventFilter(self, obj, event):
        """Files dropped or pasted on the chat or on the input line become
        attachments, and so does a pasted picture."""
        kind = event.type()
        if kind == QEvent.Type.KeyPress and event.matches(QKeySequence.StandardKey.Paste):
            # A held key repeats, and would attach the same screenshot each time.
            if event.isAutoRepeat() and _is_attachable(QApplication.clipboard().mimeData()):
                return True
            if self._paste_attachments():
                self._composer.input.setFocus()
                return True
        elif (kind == QEvent.Type.ContextMenu and obj is self._composer.input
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

    # ── The conversation on the screen ────────────────────────────────
    def _on_new(self) -> None:
        """A fresh conversation: the chat and the attached files go, and the next question
        carries on from nothing."""
        self._new_conversation()
        self._show_diag_panel(self._composer.mode() is modes.DIAGNOSE)
        self._attachments = []
        self._composer.show_files([])
        self._composer.input.setFocus()

    def _new_conversation(self) -> None:
        self._chat.clear()
        self._ans_start = self._live_start = None       # places in what has just gone
        self._talks = {"db": Conversation(), "web": Conversation()}
        self._talk_id = None
        self._cut_off = False
        self._history.show_talk(None)
        self._sync_hint()

    def _on_deleted(self, talk: int) -> None:
        """A conversation was deleted from the list, or all were. The one on the screen goes with
        it; while it is being answered, the answer begins a conversation of its own."""
        if self._talk_id is None or talk not in (0, self._talk_id):
            return
        if self._working:
            self._talk_id = None
        else:
            self._on_new()

    def _note(self, text: str, ink: str = "3", sign: str = "") -> None:
        """A small line of the app's own, under an answer."""
        self._chat.write(chat_render.note_html(esc(text), ink, sign))

    def _set_busy(self, busy: bool) -> None:
        self._working = busy
        self._composer.set_busy(busy)
        # Each of these replaces the chat or what the answer is made from, which would pull it
        # out from under an answer still arriving.
        for part in (self._history.btn_new, self._db_source, self._dcs_source):
            part.setEnabled(not busy)
        if busy:
            self._clock.start()
        else:
            self._clock.stop()
        self._sync_hint()

    # ── Who is signed in ──────────────────────────────────────────────
    def _on_login(self) -> None:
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
                "Claude Code CLI is not installed on this machine, so there is nothing to sign in to.\n\n"
                f"{INSTALL_HINT}\n\n"
                "then click Login again. No restart is needed.")
            return

        self._auth_polls = 0
        self._auth_timer.start()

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

    def _on_auth_status(self, info: dict) -> None:
        """Say who is signed in, from one `claude auth status` reply."""
        self._auth = state = info.get("state", "unknown")
        if state == "in":
            who = info.get("email") or info.get("authMethod") or "signed in"
            text, ink = " · ".join(filter(None, (who, info.get("subscriptionType")))), "3"
            tip = "Claude Code is signed in on this machine."
        elif state == "out":
            text, ink = "not signed in", "amber"
            tip = "Click Login and finish the OAuth flow in the console window that opens."
        elif state == "no_cli":
            text, ink = "Claude CLI not found", "red"
            tip = f"Claude Code CLI is not installed on this machine.\n{INSTALL_HINT}\nthen click Login."
        else:
            text, ink = "sign-in unknown", "3"
            tip = info.get("detail") or "Could not read `claude auth status`."

        self._who.setText(text)
        self._who.setToolTip(tip)
        kit.set_ink(self._who, ink)
        self._btn_login.setToolTip(
            "Sign in again, or with another Claude account: opens the OAuth flow in a console window" if state == "in"
            else "Sign in to Claude Code: opens the OAuth flow in a console window")

    # ── Sending a question ────────────────────────────────────────────
    def _on_send(self) -> None:
        typed = self._composer.input.text().strip()
        if not typed or self._working:
            return
        if self._db_path and not self._index:
            # It could not be read when the tab opened; a build was writing it.
            self._apply_db_path(self._db_path, persist=False)
        lit, mode = self._composer.mode(), self._mode
        if mode not in ("chat", "web") and not self._db_path:
            kit.say(self._chat, _NEEDS_DB)
            return

        # An answer cut off is gone on with in the words typed: "continue" is
        # neither a symptom nor the name of an equipment.
        question = typed if self._cut_off else lit.before + typed
        prompt = question if self._cut_off else self._prompt_for(mode, question)
        self._composer.input.clear()
        self._reread_changed()
        attached = self._attached_for(mode)
        self._open_turn(typed, question, mode, attached, "" if lit is modes.ASK else lit.label)
        if mode == "web" and self._attachments:
            self._note("Attached files are not used in Web Ask. They stay attached for the next question in "
                       "another mode.", sign="paperclip")

        if mode in ("diagnose", "trend"):
            if not self._cut_off:
                self._symptom = typed
            self._diag_retried = False
            self._diag_panel.set_analyzing(self._symptom)
        elif mode == "web":
            self._web_retried = False
            if not self._cut_off:
                self._web_question = typed
        elif mode == "chat":
            self._edit_retried = False
        self._ask(mode, prompt, attached)

    def _attached_for(self, mode: str) -> list:
        """The attached files a question in a mode is given.

        Web Ask answers from pages it can cite, and its tool set is the two web tools
        only: an attached file has no place in it. A file made here stays attached for
        changes to it, which are asked for in Ask; it is no evidence for a diagnosis or
        a card."""
        return [] if mode == "web" else [
            a for a in self._attachments if mode == "chat" or a.source not in self._made]

    def _open_turn(self, shown: str, question: str, mode: str, attached: list, how: str = "", **extra) -> None:
        """Show a question, `how` it is asked in small letters under it, and open its record.
        extra goes into the history.

        Nothing is opened for the answer here: what arrives is replaced by the finished answer
        in _finalize_answer, so where it starts is recorded at the first thing that does."""
        names = [a.name for a in attached]
        if names:
            extra.update(attachments=names, attached_files=[a.source for a in attached])
        self._asked = time.monotonic()
        self._set_busy(True)
        self._forget_attempt()
        self._ans_start = None
        self._chat.ask(shown, how, _attached(names))
        self._begin_turn(question, mode, **extra)

    @staticmethod
    def _prompt_for(mode: str, msg: str) -> str:
        """What is asked of the agent for what was typed."""
        if mode == "diagnose":              # beside the diagnoses made before of something like it
            return copilot.build_diagnosis_prompt(msg, copilot.build_precedent_block(msg))
        if mode == "quickcard":
            return copilot.build_quickcard_prompt(msg)
        if mode == "workpackage":
            return copilot.build_workpackage_prompt(msg)
        return msg

    @staticmethod
    def _load_domain_md() -> str:
        """What the agent is told of the plant's documents: the schema, the VP1 naming
        convention and the report workflow (DATABRAIN.md).

        CLAUDE.md used to hold those as well, alongside a codebase guide the agent has no use
        for, so it stays only as a fallback for an install that has not been updated yet.
        APP_DIR is tried first -- the folder holding the .exe when frozen, and also the agent's
        cwd -- so a copy left beside the .exe wins and the notes can be edited without
        rebuilding. The copy inside the bundle is for a build shipped on its own."""
        for root in filter(None, (paths.APP_DIR, paths.bundle_dir())):
            for name in ("DATABRAIN.md", "CLAUDE.md"):
                try:
                    with open(os.path.join(root, name), encoding="utf-8") as f:
                        return f.read()
                except OSError:
                    pass
        return ""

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
        answer gone on with: those words name nothing."""
        way, words = modes.said(mode, self._turn["question"])
        if not self._signal_map or mode == "web" or self._cut_off or way is modes.FIND_DOCS:
            return None
        return functools.partial(own_lookup.look_up, self._dcs_folder, self._signal_map, words)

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
            blocks.append(run_ask.prompt_block(self._dcs_folder, bool(self._logic_table)))
            blocks.append(new_files.prompt_block(self._dcs_folder))
        return "\n".join([system, *filter(None, blocks)]).strip()

    def _run_trend_diagnosis(self, symptom: str, data_text: str, computed: str = "", chart: str = "") -> None:
        """Trend Data: a diagnosis with the data attached to it.

        computed is what the app read off every sample (trend_signals.summary); chart the link
        that opens the chart again."""
        self._show_diag_panel(True)
        n = len([ln for ln in data_text.splitlines() if ln.strip()])
        attached = list(self._attachments)
        self._open_turn(symptom, symptom, "trend", attached, f"Trend Data · {n} lines of data", trend_lines=n)
        if chart:
            self._chat.write(chat_render.note_html(f'<a href="{chart}">Open the chart</a>', "2", "trending-up", "accent"))
        self._diag_retried = False
        self._symptom = symptom
        self._diag_panel.set_analyzing(symptom)
        self._ask("trend", copilot.build_diagnosis_prompt(
            symptom, copilot.build_precedent_block(symptom),
            copilot.build_trend_block(data_text, computed)), attached)

    def _run_create_file(self, request: str, template: str) -> None:
        """Create File: research the request, then fill a copy of the form.

        The agent is given the form's outline -- every field with an address -- and answers
        with a JSON list of what goes where; _on_done writes the file. A PDF form is also
        opened to its Read, since the agent has to see a layout it is about to rebuild."""
        name = os.path.basename(template)
        try:
            outline = form_fill.outline(template)
        except Exception as exc:                        # noqa: BLE001 -- a bad file
            self._mode = "chat"
            self._light(modes.ASK)
            QMessageBox.warning(self, "Create File", f"Could not read the form {name}:\n{exc}")
            return
        self._form_template, self._form_outline, self._form_retried = template, outline, False
        form_fill.mark_used(template)

        attached = list(self._attachments)
        self._open_turn(request, request, "form", attached, f"Create File · {name}", template=name)
        self._ask("form", form_fill.build_prompt(request, template, outline), attached)

    def _on_generate_report(self, diagnosis: dict) -> None:
        """The KV-OP report on the diagnosis in the panel. Claude writes its contents as JSON,
        without a tool, and _on_done makes the file."""
        if self._working:
            return
        self._mode = "report"
        symptom = str((diagnosis or {}).get("symptom") or "").strip()
        question = f"KV-OP report — {symptom}" if symptom else "KV-OP report"
        self._open_turn(question, question, "report", [])
        prompt = copilot.build_report_content_prompt(diagnosis)
        system = (
            "Bạn là kỹ sư lập báo cáo vận hành Nhà máy Nhiệt điện Van Phong 1 BOT. "
            "Chỉ trả về JSON nội dung báo cáo, không viết script, không tạo file."
        )
        self._run_agent(prompt, make_options(system_prompt=system))       # no db_path, so no Bash

    def _on_looked_up(self, card: str) -> None:
        """Show what the app has found in the DCS logic by itself, under the question. One
        longer than the chat is high is read from its beginning."""
        if self._turn is None:
            return
        self._turn["extra"].update(card=card, colours=themes.now().key)
        self._chat.write(card)
        self._chat.bring_up(self._chat.asked() - 1)

    def _forget_attempt(self) -> None:
        self._pieces = []
        self._resp_buffer = ""
        self._tool_calls = []
        self._last_step = ""
        self._live_start = None
        self._forget_live()

    def _forget_live(self) -> None:
        self._live = self._whole = ""
        self._shown = 0
        self._pace = 0.0

    def _again(self, why: str) -> None:
        """Clear what one attempt at an answer left, for a second one."""
        self._set_busy(True)
        self._note(why, sign="refresh-cw")
        # The calls belong to the attempt being replaced: the source audit must
        # see only the pages the next one opens, and the count above its answer
        # must not hold the first one's a second time.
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

    # ── The answer as it comes ────────────────────────────────────────
    def _mark_answer_start(self) -> None:
        """Remember where this answer begins, at the first thing it prints.

        Recorded lazily rather than with the question because a retry runs the agent again
        without a question, and must get a region of its own instead of overwriting the
        answer above it."""
        if self._ans_start is None:
            self._ans_start = self._chat.end()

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
        if self._live_start is None:
            self._mark_answer_start()
            self._live_start = self._chat.end()
        self._chat.write(self._as_html(chat_render.half_written(text), self._mode, draw=False)
                         + (chat_render.step_html("Writing out the result") if block else ""), self._live_start)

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
        self._live_start = None
        self._take_piece(self._whole)

    def _on_tool_call(self, name: str, args: dict) -> None:
        """Say what is being looked up, on a line of its own, and keep the call.

        The line is live feedback only: it stands in the region _finalize_answer replaces, and
        comes back as the count at the top of the answer. The call is what the source audit of a
        web answer reads."""
        self._settle()
        self._tool_calls.append((name, args))
        # The turn keeps its own copy: a second attempt empties _tool_calls, but
        # the history should show every call the question cost.
        if self._turn is not None:
            self._turn["tools"].append((name, args))
        step = tool_steps.describe(name, args, self._index)
        if step != self._last_step:         # several calls on one page read as one
            self._last_step = step
            self._mark_answer_start()
            self._chat.write(chat_render.step_html(step))

    def _on_tool_result(self, name: str, args: dict, printed: str):
        """Keep the cases a call ran on the DCS logic: they stand under the answer."""
        if self._turn is None:
            return
        if more := run_ask.runs_in(name, args, printed):
            extra = self._turn["extra"]
            extra["sims"] = run_ask.with_runs(extra.get("sims") or [], more)

    def _finalize_answer(self) -> None:
        """Swap what was shown while it was worked on -- remarks, lookups, the text as it came --
        for the finished answer, its logic trees drawn."""
        self._live_timer.stop()
        if self._live:                  # not all shown yet, or ended in the middle of a piece
            text = self._whole or self._live
            if not self._whole and self._mode in _PANEL_JSON:
                text = text.partition("```json")[0]        # half a block is of no use
            self._mark_answer_start()                      # it may not have been drawn yet
            self._take_piece(text)
        self._live_start = None
        self._resp_buffer = tool_steps.answer(self._pieces, not self._last_step)
        # Each attempt at the turn ends here exactly once (done or error), so this is where its
        # text joins the turn -- including an attempt a retry is about to follow, which stays on
        # screen above the retried one.
        if self._turn is not None and self._resp_buffer.strip():
            self._turn["parts"].append(self._resp_buffer)
        start, self._ans_start = self._ans_start, None
        if start is None:
            return
        # A panel mode ends its answer with a ```json``` block that the panel beside the chat, or
        # the file made from it, shows in full: printed here as well, it buried what stands above
        # it. It is left out only once it has parsed, for of one that did not the chat is the only
        # place it exists. The buffer keeps it: _on_done reads it after this, and the retry is
        # built from it.
        text = self._resp_buffer
        grab = _PANEL_JSON.get(self._mode)
        stripped = grab is not None and grab(text) is not None
        if stripped:
            text = copilot.strip_json_fences(text)
        body = self._as_html(text, self._mode, checked=self._check_answer(text))
        if stripped and not body:
            # The retry answers with the block and nothing else. Say where the result went,
            # rather than leave the question looking unanswered.
            body = chat_render.note_html("The changes are listed for review." if self._mode == "chat"
                                         else "The result is in the panel at the right." if self._mode in ("diagnose", "trend")
                                         else "The contents of the file are ready.")
        if body or self._tool_calls:
            self._chat.write(chat_render.worked_html(
                Counter(name for name, _args in self._tool_calls), time.monotonic() - self._asked,
                f"copy:{self._chat.asked() - 1}") + body, start)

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

    def _on_done(self) -> None:
        self._set_busy(False)
        self._composer.input.setFocus()
        self._finalize_answer()
        mode = self._mode
        if mode in ("diagnose", "trend"):
            data = copilot.extract_diagnosis_json(self._resp_buffer)
            if not data and not self._diag_retried:
                self._diag_retried = True
                self._retry_diagnosis_json()
                return
            if data:
                if not data.get("symptom"):
                    data["symptom"] = self._symptom
                data = copilot.verify_diagnosis(self._db_path, data)
                copilot.append_history(data)
            self._diag_panel.set_diagnosis(data or {})
            # The panel stays open, and what is typed next is a question about
            # this diagnosis: a new symptom is one click on Diagnose away.
            self._mode = "chat"
            self._end_turn(extra={"diagnosis": data} if data else None)
        elif mode in _MAKES:
            self._mode = "chat"
            self._end_made(self._make_file(mode))
        elif mode == "form":
            if form_fill.extract_spec(self._resp_buffer) is None and not self._form_retried:
                self._form_retried = True
                self._retry_form_json()
                return
            self._mode = "chat"
            self._end_made(self._make_form())
        elif mode == "web":
            # Stays in web mode: unlike a report or a card, a web question is something people
            # ask several of in a row.
            self._finish_web_answer()
        else:
            self._finish_chat()

    def _retry_diagnosis_json(self) -> None:
        """Ask once more for the JSON of a diagnosis, from the answer that lacked it."""
        self._again("Its result could not be read — asking for it again…")
        self._run_agent(copilot.build_retry_json_prompt(self._resp_buffer),
                        make_options(system_prompt="Bạn là trợ lý định dạng JSON chính xác."))

    # ── Files: changes to an attached one, and new ones ───────────────
    def _made_file(self, what: str, path: str, checks=()) -> None:
        """Say of a file that was made what and where it is, and open it."""
        self._chat.write(_file_html(what, path, checks))
        self._open_file(path)

    def _not_made(self, what: str, why: object = "") -> str:
        self._note(f"{what} was not made: {why}" if why else
                   f"{what} was not made: the answer had no contents the app could read. Please try again.", "red", "warning")
        return ""

    def _make_file(self, mode: str) -> str:
        """Write the Word file whose contents the answer gave. Returns the path, "" when it could not."""
        what, read, write = _MAKES[mode]
        contents = read(self._resp_buffer)
        if not contents:
            return self._not_made(what)
        try:
            path = write(contents)
        except Exception as exc:                        # noqa: BLE001 -- shown, not raised
            return self._not_made(what, exc)
        self._made_file(what, path)
        return path

    def _retry_form_json(self) -> None:
        """Ask once more for the JSON an answer left out, from that answer alone."""
        prompt = form_fill.build_retry_prompt(self._resp_buffer, self._form_template, self._form_outline)
        self._again("The answer had no file content the app could read — asking for it…")
        self._run_agent(prompt, make_options(system_prompt="You return exact JSON and nothing else."))

    def _make_form(self) -> str:
        """Fill a copy of the form with what the answer gave. Returns the path, "" when it could not."""
        what = f"A file from {os.path.basename(self._form_template)}"
        spec = form_fill.extract_spec(self._resp_buffer)
        if not spec:
            return self._not_made(what)
        try:
            path, warnings = form_fill.fill(self._form_template, spec)
        except Exception as exc:                        # noqa: BLE001 -- shown, not raised
            return self._not_made(what, exc)
        self._made_file(what, path, warnings + [str(n) for n in (spec.get("notes") or []) if str(n).strip()])
        return path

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
            self._run_agent(prompt, make_options(system_prompt="You return exact JSON and nothing else."))
            return
        extra = self._turn["extra"] if self._turn else {}
        if runs := self._sims_html(extra):
            self._chat.write(runs)
        made = []
        try:
            made = new_files.take(self._turn["asked_at"]) if self._turn else []
        except OSError as exc:
            self._note(f"A file was made but could not be copied to the reports: {exc}", "red", "warning")
        for path in made:
            self._chat.write(_file_html("New file", path))
        self._attach_made(made)
        if len(made) == 1:
            self._open_file(made[0])
        if spec is not None:
            made += filter(None, [self._offer_edit(spec)])
        elif file_edit.tried(self._resp_buffer):
            self._note("The list of changes still could not be read. Nothing was written: ask for the change again.",
                       "amber", "warning")
        self._end_turn(output_path=made[0] if made else "",
                       extra={"made": made} if len(made) > 1 else None)

    def _offer_edit(self, spec: dict) -> str:
        """Work the changes into a copy in the scratch folder and show what they
        do. Returns where the copy was saved, "" when it was not."""
        given = (self._turn or {}).get("extra", {}).get("attached_files") or []
        source = file_edit.target(spec, given)
        if not source:
            self._note(f"The changes are for “{spec.get('edit_file')}”, which is not among the attached Word and "
                       "Excel files. Attach it and ask again. Nothing was written.", "amber", "warning")
            return ""
        self._edit_count += 1
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            changed = os.path.join(attachments.folder_for(source),
                                   f"changed_{self._edit_count}{os.path.splitext(source)[1]}")
            left_out = file_edit.apply(source, spec, changed)
            changes = file_edit.changes(source, changed)
        except Exception as exc:                        # noqa: BLE001 -- shown, not raised
            self._note(f"The changes to {os.path.basename(source)} could not be worked out: {exc}. Nothing was written.",
                       "amber", "warning")
            return ""
        finally:
            QApplication.restoreOverrideCursor()
        asked = spec.get("notes")
        notes = left_out + [str(n) for n in (asked if isinstance(asked, list) else [])
                            if str(n).strip()]
        if not changes:
            self._note(f"The answer changes nothing in {os.path.basename(source)}. " + " ".join(notes), "amber", "warning")
            return ""
        link = f"edit:{self._edit_count}"
        self._edits[link] = (source, changed, changes, notes)
        return self._review_edit(link)

    def _review_edit(self, link: str) -> str:
        """Ask the user about the changes, and save the copy if they agree. This is
        the one place a changed file is written where they keep theirs."""
        source, changed, changes, notes = self._edits[link]
        name = os.path.basename(source)
        dlg = EditDialog(self.window(), source, changes, notes)
        agreed = dlg.exec() == QDialog.Accepted
        dlg.deleteLater()
        if not agreed:
            self._chat.write(chat_render.note_html(
                f'Not saved: {esc(name)} is as it was. <a href="{link}">Review the changes again</a>', "2"))
            return ""
        try:
            path = new_files.reports_path(file_edit.copy_name(source))
            shutil.copyfile(changed, path)
        except OSError as exc:
            self._note(f"The changed copy could not be saved: {exc}", "red", "warning")
            return ""
        del self._edits[link]
        n = len(changes)
        self._chat.write(_file_html(f"Changed copy of {name}, {n} change{'' if n == 1 else 's'}; the original is as it was",
                                    path, notes))
        # A next change goes on from this copy, not from the original again.
        try:
            copy = attachments.prepare(path)
        except attachments.AttachmentError:
            copy = None
        if copy is not None and any(a.source == source for a in self._attachments):
            self._attachments = [copy if a.source == source else a for a in self._attachments]
            if source in self._made:
                self._made.add(path)
            self._composer.show_files(self._attachments)
            self._note("The copy is attached in its place, for a next change.", sign="paperclip")
        self._open_file(path)
        return path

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
        self._note(line, *_VERDICTS.get(level, _VERDICTS["bad"]))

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

    # ── An answer that did not get to its end ─────────────────────────
    def _on_error(self, msg: str) -> None:
        # Show whatever did arrive before the error, and close the region: left open, the next
        # answer would replace from here and take the error message down with it.
        self._finalize_answer()
        cut = msg == OUT_OF_TURNS and self._mode != "report"
        if cut:
            self._note(msg, "amber", "warning")
        else:
            said = esc(msg).replace("\n", "<br>")           # keep the CLI's lines apart
            self._chat.write(chat_render.note_html(f"<b>Error:</b> {said}", "red", "warning"))
            if any(words in msg for words in _MODEL_TROUBLE):
                self._note("Choose another model at the top right of this tab, and send the question again.", "amber")
        self._unfinished("error", "This diagnosis was cut off." if cut else
                         "The diagnosis ended with an error: the chat says which.", msg, cut)

    def _on_stopped(self) -> None:
        self._finalize_answer()
        self._note("Stopped.")
        self._unfinished("stopped", "Stopped.")

    def _unfinished(self, status: str, panel: str, error: str = "", cut: bool = False) -> None:
        """What is left after an answer that did not get to its end.

        The question goes back into the line, to be sent again or reworded, in the mode it was
        asked in, unless the answer was only cut off: then what is typed next goes on with it."""
        if self._mode in ("diagnose", "trend"):
            self._diag_panel.set_failed(panel)
        self._cut_off = cut
        if not cut:
            if self._turn is not None and self._mode not in ("report", "trend") and not self._composer.input.text():
                self._composer.input.setText(modes.said(self._turn["mode"], self._turn["question"])[1])
            # These start from a dialog or a button, not from a typed question:
            # left in one, the next question would be taken for its missing JSON.
            if self._mode in ("form", "report", "trend"):
                self._mode = "chat"
                self._light(modes.ASK)
        self._set_busy(False)
        self._composer.input.setFocus()
        # Kept only when part of an answer had arrived; a turn that ended before
        # saying anything holds nothing worth reopening.
        self._end_turn(status=status, error=error)

    # ── The questions kept ────────────────────────────────────────────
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

    def _end_turn(self, status: str = "ok", error: str = "", output_path: str = "", extra: dict | None = None) -> None:
        """File the question just answered in the history.

        The cited documents are resolved here, with the revision each is at now, so that
        reopening the answer later can tell whether any of them has been superseded since.

        Every question ends here, whatever its mode and however it ended. One answered lights
        the mode that the next question goes by; the words a mode puts in front are for one
        question only."""
        turn, self._turn = self._turn, None
        if status == "ok":
            self._light(modes.of(self._mode))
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
            "talk": self._talk_id,
        }
        try:
            self._talk_id = history.save(rec)
            self._history.saved(self._talk_id)
        except Exception as exc:                        # noqa: BLE001 -- the answer stands in the chat all the same
            self._note(f"This answer was not kept in the list at the left: {exc}", "amber", "warning")

    def _show_talk(self, talk: int, turn: int = 0) -> None:
        """Put a saved conversation back in the chat, every question with its answer, at no cost,
        at the question `turn`, or at its last one.

        The answers are shown as they were given. What may have changed since is said under each:
        a cited document that has a newer revision now, or a DB that is no longer where it was.
        The next question goes on with the conversation and is kept in it."""
        if self._working:
            kit.say(self._chat, "An answer is being written. Open this one when it is done, or press Stop.")
            return
        try:
            recs = history.load_talk(talk)
        except Exception as exc:                        # noqa: BLE001 -- a locked or damaged file
            QMessageBox.warning(self, "Old questions", f"Could not open this conversation:\n{exc}")
            return
        if not recs:
            self._history.reload()
            return
        self._new_conversation()
        self._talk_id = talk
        self._carry_on_from(recs)
        self._history.show_talk(talk)
        for number, rec in enumerate(recs):
            self._show_saved(rec, number, number == len(recs) - 1)

        diagnosis = next((d for rec in reversed(recs) if isinstance(d := (rec.get("extra") or {}).get("diagnosis"), dict)
                          and d.get("causes")), None)
        self._show_diag_panel(diagnosis is not None)    # causes left open from another one are not this conversation's
        if diagnosis is not None:
            self._diag_panel.set_diagnosis(diagnosis)
        at = next((number for number, rec in enumerate(recs) if rec["id"] == turn), len(recs) - 1)
        self._chat.verticalScrollBar().setValue(self._chat.verticalScrollBar().maximum())
        self._chat.bring_up(at)

    def _show_saved(self, rec: dict, number: int, last: bool) -> None:
        """One saved question with its answer, the question `number` of the chat."""
        kind, answer, extra = rec.get("mode") or "chat", rec.get("answer") or "", rec.get("extra") or {}
        mode, words = modes.said(kind, rec.get("question") or "")
        self._chat.ask(words, f"{mode.label} · {datetime.fromtimestamp(rec['asked_at']):%d-%m-%Y %H:%M}",
                       _attached(extra.get("attachments")))
        if extra.get("card"):
            self._chat.write(themes.turned(extra["card"], extra.get("colours", "")))
        grab = _PANEL_JSON.get(kind)
        text = copilot.strip_json_fences(answer) if grab is not None and grab(answer) is not None else answer
        # Codes are links into the DB loaded now, the same as in a fresh answer.
        self._chat.write(chat_render.worked_html(
            Counter(name for name, _args in (rec.get("tools") or [])), rec.get("seconds") or 0, f"copy:{number}")
            + self._as_html(text, kind, checked=extra.get("check")))
        if under := "".join(self._under_saved(rec, number == 0, last)):
            self._chat.write(under)

    def _under_saved(self, rec: dict, first: bool, last: bool) -> list[str]:
        """What is said under a saved answer: how it ended, what it made, and what has changed
        since. Under the first of its conversation, that it can be asked again, as the later ones,
        which lean on it, cannot; under the last, that a question typed goes on with it. The calls
        it made are not listed: the line at its top counts them, and its document codes are the
        citations."""
        note, extra, db = chat_render.note_html, rec.get("extra") or {}, rec.get("db_path") or ""
        out = []
        if rec.get("status") == "stopped":
            out.append(note("This answer was stopped before it was finished.", "amber", "warning"))
        elif rec.get("status") != "ok":
            out.append(note(f"This answer ended with an error: {esc(rec.get('error') or '')}", "amber", "warning"))
        out.append(self._sims_html(extra))
        for path in map(app_data.now_at, extra.get("made") or filter(None, [rec.get("output_path")])):
            out.append(_file_html("Made with this answer", path) if os.path.exists(path) else
                       note(f"The file it made is no longer at {esc(path)}", sign="file-text"))
        if extra.get("verdict"):
            out.append(note(esc(extra["verdict"]), *_VERDICTS.get(extra.get("level"), _VERDICTS["bad"])))
        if db:
            if self._db_path and os.path.normcase(db) != os.path.normcase(self._db_path):
                out.append(note(f"Answered from {esc(os.path.basename(db))}, not the DB loaded now."))
            fresh = history.freshness(db, rec.get("cited") or [])
            if fresh.error == "missing":
                out.append(note(f"The DB this answer came from is no longer at {esc(db)}, so its documents could "
                                "not be checked again."))
            elif fresh.error:
                out.append(note(f"Could not check the cited documents again: {esc(fresh.error)}"))
            elif fresh.newer:
                n = len(fresh.newer)
                items = ", ".join(f"{code} Rev {then or '?'} → {now}" for code, then, now in fresh.newer[:8])
                out.append(note(f"{n} cited document{'s have' if n > 1 else ' has'} a newer revision than when this was "
                                f"answered: {esc(items)}{f' and {n - 8} more' if n > 8 else ''}. "
                                "The answer may be out of date.", "amber", "warning"))
            elif n := fresh.checked:
                out.append(note(f"The {n} cited document{'s are' if n > 1 else ' is'} still at the latest revision.",
                                "green", "check"))
        again = f'<a href="again:{rec["id"]}">Ask again</a>' if first and (rec.get("mode") or "chat") in _REASKABLE else ""
        if last:
            out.append(note(f"{again}, or type a question to go on with this conversation." if again else
                            "Type a question to go on with this conversation.", sign="refresh-cw", sign_ink="accent"))
        elif again:
            out.append(note(again, sign="refresh-cw", sign_ink="accent"))
        return out

    def _carry_on_from(self, recs: list[dict]) -> None:
        """Make a saved conversation the one the next question goes on with, as it went on when
        it was asked: the document questions in one conversation with Claude, the web ones in
        another, and the web answers since the last document question handed on with the next.

        In the Claude Code session of its last question, when that was the last of the session
        and on the DB loaded now, so the agent still has what it read. A session that went on
        elsewhere would answer about its own last answer, and one that worked on another DB would
        read that: there the last questions and their answers are handed over as text. A KV-OP
        report was never part of either conversation."""
        def held(rec: dict, web: bool) -> str:
            session = str((rec.get("extra") or {}).get("session") or "")
            same_db = web or os.path.normcase(rec.get("db_path") or "") == os.path.normcase(self._db_path)
            return session if session and same_db and history.last_of_session(session) == rec["id"] else ""

        def said(part: list[dict]) -> list[tuple[str, str]]:
            return [(rec.get("question") or "", rec.get("answer") or "") for rec in part]

        web = [rec for rec in recs if rec.get("mode") == "web"]
        docs = [rec for rec in recs if rec.get("mode") not in ("web", "report")]
        db = Conversation()
        if docs:
            session = held(docs[-1], False)
            files = {f for rec in docs for f in (rec.get("extra") or {}).get("attached_files") or ()}
            db = Conversation(session, said(docs), files=files if session else set())
        db.unseen = said([rec for rec in web if not docs or rec["id"] > docs[-1]["id"]])
        self._talks = {"db": db, "web": Conversation(held(web[-1], True), said(web)) if web else Conversation()}
        self._mode = "web" if recs[-1].get("mode") == "web" else "chat"
        self._light(modes.of(self._mode))

    def _ask_again(self, turn_id: int) -> None:
        """Ask a saved question again: alone, as it was asked, not as a follow-up on its answer,
        so in a new conversation."""
        rec = None if self._working else history.load(turn_id)
        if rec is None:
            return
        self._new_conversation()
        self._attachments = []
        self._composer.show_files([])
        mode, words = modes.said(rec.get("mode") or "chat", rec.get("question") or "")
        self._mode = mode.key
        self._light(mode)
        self._show_diag_panel(mode is modes.DIAGNOSE)
        self._composer.input.setText(words)
        if self._attach_again(rec.get("extra") or {}):
            self._on_send()
        self._composer.input.setFocus()
