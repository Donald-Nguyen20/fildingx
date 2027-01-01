"""
ui/notebook_talk.py — the conversations with the notebooks: the middle of the NotebookLM tab.

Each notebook has a conversation of its own, and those asked together have one between them.
While one is answering, another can be asked: an answer goes into the conversation its
question stands in, on the screen or not. What was said is kept as data (Turn) and drawn
from it, so what comes of an answer later -- a note, more questions -- finds its place under it.
"""
from __future__ import annotations

import html
import os
import re
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime

from PySide6.QtCore import QBuffer, QEvent, QIODevice, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QImage, QKeySequence
from PySide6.QtWidgets import QApplication, QFileDialog, QInputDialog, QMessageBox, QVBoxLayout, QWidget

from core import obsidian_note
from ui import kit, notebook_list, paper, themes
from ui.chat import AskCard, Chat, is_picture
from ui.claude_assistant.chat_render import clock, markdown_to_html, note_html, tables, worked_html
from ui.notebooklm_window import (_TABLE_FORMAT_HINT, ChatWorker, ImageChatWorker, MultiChatReduceWorker, MultiChatWorker,
                                  SaveNoteWorker, SuggestQuestionsWorker, _is_empty_answer, _needs_table_hint,
                                  each_citation, run)
from ui.paper import CITED, DO, esc, muted, picture

_LOOK_AT_IT = "Hãy mô tả và phân tích hình ảnh này."     # a picture sent without a question
_MANY, _FEW = 8, 5                          # more sources than the first are shown as the second until asked for
_QUOTE = 150                                # letters of a passage under the name of its document
_PICTURES = "Pictures (*.png *.jpg *.jpeg *.bmp *.webp *.gif)"


@dataclass
class Part:
    """An answer: of one notebook, or the one Claude made of several."""
    text: str
    sources: list                           # [{"text": the passage, "source": its document, "notebook": who has it}]
    notebook: str = ""                      # whose answer it is, where several were asked


@dataclass
class Turn:
    question: str
    books: list                             # those asked (notebook_list.Book)
    picture: QImage | None = None
    parts: list = field(default_factory=list)
    joined: list = field(default_factory=list)      # the notebooks whose answers Claude made one of
    apart: str = ""                         # why it could not
    silent: list = field(default_factory=list)      # the notebooks that have nothing on it
    failed: list = field(default_factory=list)      # [(notebook, why it could not be asked)]
    error: str = ""
    seconds: float = 0
    more: list = field(default_factory=list)        # questions to ask next
    unfolded: bool = False                  # all its sources are shown
    note: str = ""                          # the name of the note it was saved as
    vault: tuple = ()                       # (its file in the Obsidian vault, a link to it)


@dataclass
class Talk:
    turns: list = field(default_factory=list)
    since: float = 0                        # when the question it is answering was asked, 0 for none
    doing: str = ""


# ── What an answer says ──────────────────────────────────────────────────────

_SYMBOLS = {
    "rightarrow": "→", "to": "→", "leftarrow": "←", "leftrightarrow": "↔", "Rightarrow": "⇒", "Leftarrow": "⇐",
    "Leftrightarrow": "⇔", "leq": "≤", "le": "≤", "geq": "≥", "ge": "≥", "neq": "≠", "ne": "≠", "approx": "≈",
    "times": "×", "div": "÷", "pm": "±", "cdot": "·", "circ": "°", "infty": "∞", "sqrt": "√", "partial": "∂",
    "sum": "∑", "prod": "∏", "int": "∫", "alpha": "α", "beta": "β", "gamma": "γ", "delta": "δ", "Delta": "Δ",
    "eta": "η", "theta": "θ", "lambda": "λ", "mu": "μ", "pi": "π", "rho": "ρ", "sigma": "σ", "phi": "φ", "omega": "ω",
    "left": "", "right": "",
}
_RAISED = str.maketrans("0123456789+-", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻")
_LOWERED = str.maketrans("0123456789", "₀₁₂₃₄₅₆₇₈₉")


def _formula(m: re.Match) -> str:
    text = re.sub(r"\\(?:text|mathrm|mathbf|operatorname)\{([^{}]*)\}", r"\1", m[1])
    text = re.sub(r"\\frac\{([^{}]*)\}\{([^{}]*)\}", r"\1/\2", text)
    text = re.sub(r"\^\{?\\circ\}?", "°", text)
    text = re.sub(r"\\([A-Za-z]+)", lambda name: _SYMBOLS.get(name[1], name[0]), text)
    text = re.sub(r"\^\{?([+-]?\d+)\}?", lambda power: power[1].translate(_RAISED), text)
    text = re.sub(r"_\{?(\d+)\}?", lambda index: index[1].translate(_LOWERED), text)
    return re.sub(r"\\([%,;:! ])", lambda sign: "%" if sign[1] == "%" else " ", text)


def _in_words(text: str) -> str:
    """The formulas NotebookLM writes in LaTeX, "$\\ge 540^\\circ C$", as text: "≥ 540° C"."""
    return re.sub(r"\$(?=\S)([^$\n]+?)(?<=\S)\$(?!\d)", _formula, text)


def _part_html(which: str, part: Part) -> str:
    """The words of an answer, with the numbers of its sources as links to them; `which` is "<turn>.<part>"."""
    marked = each_citation(_in_words(part.text), len(part.sources),
                           lambda numbers: "".join(f"\u2009\x05{n}\x06" for n in numbers))

    def cited(m: re.Match) -> str:
        source = part.sources[int(m[1]) - 1]
        return paper.cited(int(m[1]), f"{which}.{int(m[1]) - 1}", "\n".join(filter(None, (source["source"], source["text"][:600]))))
    return re.sub("\u2009?\x05(\\d+)\x06", cited, markdown_to_html(marked))


def _sources_html(n: int, which: str, turn: Turn, part: Part) -> str:
    """The passages an answer rests on, each under the name of its document."""
    c, lines = themes.now(), []
    shown = part.sources if turn.unfolded or len(part.sources) <= _MANY else part.sources[:_FEW]
    for i, source in enumerate(shown):
        words = " ".join(source["text"].split())
        name = (f"<a href='{CITED}{which}.{i}' style='color:{c.accent}'>{esc(source['source'])}</a>" if source["source"]
                else muted("a source that is no longer in the notebook"))
        of = f"&nbsp; {muted(source['notebook'])}" if source.get("notebook") else ""
        quote = f"<br>{muted(words[:_QUOTE] + ('…' if len(words) > _QUOTE else ''))}" if words else ""
        # The sources of an answer Claude made have no numbers in it.
        first = picture("file-text", c.ink3, 15) if turn.joined else paper.chip(str(i + 1), c.accent, c.soft)
        lines.append((f"<span style='font-size:12px'>{first}</span>", f"<td style='font-size:13px'>{name}{of}{quote}</td>"))
    return (note_html("Sources") + paper.rows(lines, 30)
            + (note_html(_do("more", n, f"All {len(part.sources)} sources")) if len(shown) < len(part.sources) else ""))


def _do(what: str, which, words: str, sign: str = "", tip: str = "") -> str:
    """A link that does something with an answer; `sign` is a picture before it."""
    ink = themes.now().accent
    about = f" title='{esc(tip)}'" if tip else ""
    return (f"{picture(sign, ink, 15)}&nbsp; " if sign else "") + f"<a href='{DO}{what}:{which}'{about} style='color:{ink}'>{esc(words)}</a>"


def _done(words: str, link: str = "") -> str:
    """What came of a click on such a link, in its place."""
    c = themes.now()
    said = f"<a href='{html.escape(link, quote=True)}' style='color:{c.accent}'>{esc(words)}</a>" if link else esc(words)
    return f"{picture('check', c.green, 15)}&nbsp; {said}"


def _actions_html(n: int, turn: Turn) -> str:
    acts = [_done(f"Saved as note “{turn.note}”") if turn.note else
            _do("note", n, "Save as note", "sticky-note", "Keep it among the notes of the notebook. Right-click: the whole conversation."),
            _done(f"In Obsidian: {turn.vault[0]}", turn.vault[1]) if turn.vault else
            _do("vault", n, "Save to Obsidian", "notebook-pen", "Write it into your Obsidian vault. Right-click: choose the vault.")]
    if any(tables(part.text) for part in turn.parts):
        acts.append(_do("table", n, "Open the table in Excel", "sheet"))
    return note_html(" &nbsp; &nbsp; ".join(acts))


def _more_html(n: int, turn: Turn) -> str:
    """What could be asked next, one paragraph for all: whoever copies the answer leaves it out."""
    ink = themes.now().ink3
    lines = "".join(f"<br>{picture('arrow-right', ink, 13)}&nbsp; {_do('ask', f'{n}.{i}', question)}"
                    for i, question in enumerate(turn.more))
    return f"<p style='color:{ink}; font-size:14px; line-height:150%; margin:14px 0 4px 0'>Ask next{lines}</p>"


def answer_html(n: int, turn: Turn) -> str:
    """All that stands under the question of number `n`."""
    if turn.error:
        return note_html(f"<b>Error:</b> {esc(turn.error)}".replace("\n", "<br>"), "red", "warning")
    out = [worked_html({}, turn.seconds, f"{DO}copy:{n}")] if turn.parts else []
    if turn.joined:
        out.append(note_html(f"Made by Claude from the answers of {esc(_named(turn.joined))}", "2", "combine", "accent"))
    if turn.apart:
        out.append(note_html(esc(turn.apart), "amber", "warning"))
    for p, part in enumerate(turn.parts):
        if part.notebook:
            sign, tint = notebook_list.look(part.notebook)
            out.append(f"<p style='color:{themes.now().ink}; font-size:16px; font-weight:600; margin:14px 0 4px 0'>"
                       f"{picture(sign, themes.colour(tint), 18)}&nbsp; {esc(part.notebook)}</p>")
        out.append(_part_html(f"{n}.{p}", part))
        if part.sources:
            out.append(_sources_html(n, f"{n}.{p}", turn, part))
    if turn.silent:
        out.append(note_html(f"Nothing on it in {esc(_named(turn.silent))}.", *(() if turn.parts else ("amber", "warning"))))
    for title, why in turn.failed:
        out.append(note_html(f"{esc(title)} could not be asked: {esc(why)}", "amber", "warning"))
    if turn.parts:
        out.append(_actions_html(n, turn))
    if turn.more:
        out.append(_more_html(n, turn))
    return "".join(out)


def _named(titles: list) -> str:
    """"A, B and C"."""
    return " and ".join(filter(None, (", ".join(titles[:-1]), titles[-1])))


def note_text(turns: list) -> str:
    """Questions and their answers as a note: plain text, for a note of NotebookLM knows no markdown."""
    out = []
    for turn in turns:
        out.append(f"Question: {turn.question}" if turn.parts else "")
        for part in turn.parts:
            out += [part.notebook, re.sub(r"\*\*|^#{1,6}\s+", "", part.text, flags=re.M).strip()]
            out.append("\n".join(["Sources:"] * bool(part.sources) + [
                f"[{i}] " + ": ".join(filter(None, (source["source"], " ".join(source["text"].split())[:300])))
                for i, source in enumerate(part.sources, 1)]))
    return "\n\n".join(filter(None, out))


def to_excel(found: list, path: str) -> None:
    """Tables, each as its rows of cells and the head first, on a sheet each."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    book = Workbook()
    book.remove(book.active)
    for n, lines in enumerate(found, 1):
        sheet = book.create_sheet("Data" if len(found) == 1 else f"Table {n}")
        for r, line in enumerate(lines, 1):
            for c, text in enumerate(line, 1):
                cell = sheet.cell(r, c, text)
                cell.data_type = "s"            # "=10HFE11AN001" is a tag, not a formula
                cell.alignment = Alignment(wrap_text=True, vertical="top")
                if r == 1:
                    cell.font, cell.fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="2E75B6")
        for c in range(1, sheet.max_column + 1):
            sheet.column_dimensions[get_column_letter(c)].width = 28
        sheet.freeze_panes = "A2"
    book.save(path)


def open_in_excel(found: list) -> None:
    folder = os.path.join(tempfile.gettempdir(), "finder_excel")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, f"table_{datetime.now():%Y%m%d_%H%M%S}.xlsx")
    to_excel(found, path)
    os.startfile(path)


def _cell(text: str) -> str:
    """A cell of an answer's table without the marks that only the chat can draw."""
    return re.sub(r"\*\*|`", "", re.sub(r"\s*<br\s*/?>\s*", "\n", _in_words(text), flags=re.I)).strip()


# ── The conversation on the screen ───────────────────────────────────────────

class NotebookTalk(QWidget):
    open_source = Signal(str, str, str)         # a document that is cited, the passage, the id of its notebook
    note_saved = Signal(str)                    # the id of the notebook that has a new note

    def __init__(self):
        super().__init__()
        self._books: list = []                  # those the next question goes to (notebook_list.Book)
        self._talks: dict[str, Talk] = {}       # by a notebook's id; "" is of several asked together
        self._talk = Talk()                     # the one on the screen
        self._can_open = False                  # there are notebooks in the list, and none is open
        self._picture: QImage | None = None     # goes with the next question
        self._folder = ""                       # of the last picture

        self.chat = Chat()
        self.chat.anchorClicked.connect(self._follow)
        self.chat.choices = self._choices
        self._card = AskCard("image", "Ask about a picture: from a file, or paste one with Ctrl+V.\n"
                                      "Vision AI reads it (Gemini or OpenRouter, see Config LLM), and the notebook is asked with what it says.")
        self._card.sent.connect(self._send)
        self._card.attach.connect(self._from_file)
        self.input = self._card.input
        for watched in (self.chat, self.input):
            watched.installEventFilter(self)
        self._tick = QTimer(self, interval=1000, timeout=self._say_hint)

        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(kit.GAP - 2 * kit.Card.EDGE + 2)
        col.addWidget(self.chat, 1)
        col.addWidget(self._card)
        self._sync()

    # ── Which are asked ──────────────────────────────────────────────────
    def show_books(self, books: list, nothing: str = "") -> None:
        """Ask these from now on, and show what was asked of them before. `nothing` says what to do
        first where there are none."""
        self._books = books
        if len(books) == 1:
            self.chat.greet(*notebook_list.look(books[0].title), books[0].title,
                            f"Ask anything about its {notebook_list.count(books[0].sources)}. "
                            "Every answer shows the passages it rests on." if books[0].sources else
                            "It has nothing to answer from yet. Add files to it under Sources.")
        elif books:
            self.chat.greet("combine", "accent", f"{len(books)} notebooks",
                            "They are asked at once, and Claude makes one answer of theirs.")
        else:
            self.chat.greet("notebook", "accent", "NotebookLM", nothing)
        self._can_open = bool(nothing)
        talk = self._talks.setdefault(books[0].id if len(books) == 1 else "", Talk()) if books else Talk()
        if talk is not self._talk:
            self._talk = talk
            self._draw()
            self.chat.moveCursor(self.chat.textCursor().MoveOperation.End)
        self._sync()

    def forget(self, book_id: str) -> None:
        self._talks.pop(book_id, None)

    def restyle(self) -> None:
        self.chat.restyle()

    def _sync(self) -> None:
        busy = bool(self._talk.since)
        self._card.setEnabled(bool(self._books))
        self._card.set_busy(busy)
        self._tick.start() if busy else self._tick.stop()
        self._say_hint()

    def _say_hint(self) -> None:
        """What the empty input line says: who will be asked, or how long the answer is taking."""
        if self._talk.since:
            hint = f"{self._talk.doing}…  {clock(time.monotonic() - self._talk.since)}"
        elif len(self._books) > 1:
            hint = f"Ask these {len(self._books)} notebooks at once"
        elif self._books:
            hint = f"Ask about {self._books[0].title}, or paste a picture with Ctrl+V"
        else:
            hint = "Open a notebook in the list to ask it" if self._can_open else ""
        self.input.setPlaceholderText(hint)

    # ── Asking ───────────────────────────────────────────────────────────
    def _send(self) -> None:
        question = self.input.text().strip()
        if self._talk.since or not self._books or not (question or self._picture):
            return
        if self._picture and len(self._books) > 1:
            return kit.say(self.chat, "A picture goes to one notebook: open one, or take the picture off.")
        self.input.clear()
        picture = self._picture
        self._take_picture(None)
        self.ask(question or _LOOK_AT_IT, picture)

    def ask(self, question: str, picture: QImage | None = None) -> None:
        """Put a question to the notebooks that are picked."""
        if self._talk.since:
            return kit.say(self.chat, "It is still answering the question before.")
        talk, turn = self._talk, Turn(question, list(self._books), picture)
        first = turn.books[0]
        talk.turns.append(turn)
        talk.since, talk.doing = time.monotonic(), f"Asking {first.title if len(turn.books) == 1 else f'{len(turn.books)} notebooks'}"
        self._draw_turn(len(talk.turns) - 1)
        self._sync()
        sent = question + (_TABLE_FORMAT_HINT if _needs_table_hint(question) and picture is None else "")
        if len(turn.books) > 1:
            job, done = MultiChatWorker([(book.id, book.title) for book in turn.books], sent), self._on_answers
        elif picture is not None:
            job, done = ImageChatWorker(first.id, question, _png(picture)), self._on_answer
        else:
            job, done = ChatWorker(first.id, sent), self._on_answer
        run(job, done=lambda *said: done(talk, turn, *said), error=lambda why: self._on_error(talk, turn, why))

    def _on_answer(self, talk: Talk, turn: Turn, text: str, sources: list) -> None:
        turn.parts = [Part(text, sources)]
        self._finish(talk, turn)
        run(SuggestQuestionsWorker(turn.books[0].id, text), done=lambda questions: self._on_more(talk, turn, questions))

    def _on_answers(self, talk: Talk, turn: Turn, answers: list, failed: list) -> None:
        """Of several notebooks only those with something on the question count, and Claude makes one
        answer of theirs."""
        useful = [answer for answer in answers if answer[2] and not _is_empty_answer(answer[1])]
        turn.failed, turn.silent = failed, [answer[0] for answer in answers if answer not in useful]
        turn.parts = [Part(text, sources, title) for title, text, sources in useful]
        if len(useful) < 2:
            return self._finish(talk, turn)
        talk.doing = f"Claude is making one answer of {len(useful)}"
        self._say_hint()
        run(MultiChatReduceWorker(turn.question, useful), done=lambda text: self._on_joined(talk, turn, text),
            error=lambda why: self._on_apart(talk, turn))

    def _on_joined(self, talk: Talk, turn: Turn, text: str) -> None:
        sources = {}
        for part in turn.parts:
            for source in part.sources:
                sources.setdefault((source["text"], source["source"]), dict(source, notebook=part.notebook))
        turn.joined, turn.parts = [part.notebook for part in turn.parts], [Part(text, list(sources.values()))]
        self._finish(talk, turn)

    def _on_apart(self, talk: Talk, turn: Turn) -> None:
        turn.apart = ("Claude could not make one answer of these, so each notebook's stands by itself. "
                      "It has to be signed in, on the Data Brain tab.")
        self._finish(talk, turn)

    def _on_error(self, talk: Talk, turn: Turn, why: str) -> None:
        turn.error = why
        self._finish(talk, turn)

    def _finish(self, talk: Talk, turn: Turn) -> None:
        turn.seconds, talk.since = time.monotonic() - talk.since, 0
        if talk is not self._talk:
            whose = turn.books[0].title if len(turn.books) == 1 else f"The {len(turn.books)} notebooks"
            return kit.say(self.chat, f"{whose}: the answer is there")
        n = len(talk.turns) - 1
        self.chat.write(answer_html(n, turn))
        self.chat.bring_up(n)
        self._sync()
        self.input.setFocus()

    def _on_more(self, talk: Talk, turn: Turn, questions: list) -> None:
        if questions and turn is talk.turns[-1]:        # nothing else has been asked meanwhile
            turn.more = questions
            if talk is self._talk:
                self.chat.write(_more_html(len(talk.turns) - 1, turn))

    # ── Drawing ──────────────────────────────────────────────────────────
    def _draw(self) -> None:
        self.chat.clear()
        for n in range(len(self._talk.turns)):
            self._draw_turn(n)

    def _draw_turn(self, n: int) -> None:
        turn = self._talk.turns[n]
        names = [book.title for book in turn.books]
        several = "" if len(names) < 2 else f"{len(names)} notebooks: {', '.join(names[:4])}{', …' if len(names) > 4 else ''}"
        self.chat.ask(turn.question, several, picture=turn.picture)
        if under := answer_html(n, turn):
            self.chat.write(under)

    def _changed(self, talk: Talk) -> None:
        """Something has come of an answer: draw it again, where it stands."""
        if talk is self._talk:
            bar = self.chat.verticalScrollBar()
            at = bar.value()
            self._draw()
            self.chat.document().size()         # laid out to its end, so that the bar reaches there
            bar.setValue(at)

    # ── The links ────────────────────────────────────────────────────────
    def _follow(self, url: QUrl) -> None:
        link = url.toString()
        if link.startswith(CITED):
            n, p, i = map(int, link[len(CITED):].split("."))
            turn = self._talk.turns[n]
            source = turn.parts[p].sources[i]
            whose = source.get("notebook") or turn.parts[p].notebook
            book = next((book for book in turn.books if book.title == whose), turn.books[0])
            self.open_source.emit(source["source"], source["text"], book.id)
        elif link.startswith(DO):
            what, _, which = link[len(DO):].partition(":")
            n, _, i = which.partition(".")
            talk, turn = self._talk, self._talk.turns[int(n)]
            if what == "copy":
                self.chat.copy_answer(int(n))
                kit.say(self.chat, "Answer copied")
            elif what == "ask":
                self.ask(turn.more[int(i)])
            elif what == "more":
                turn.unfolded = True
                self._changed(talk)
            elif what == "note":
                self._save_note(talk, turn, [turn])
            elif what == "vault":
                self._to_vault(talk, turn)
            elif what == "table":
                self._to_excel(turn)
        else:                                   # a note in the vault, or an address in the answer
            QDesktopServices.openUrl(url)

    def _choices(self, link: str) -> list:
        """On top of the menu of the right button."""
        if link.startswith(f"{DO}note:"):
            talk, turn = self._talk, self._talk.turns[int(link.rpartition(":")[2])]
            return [("Save the whole conversation as one note…", lambda: self._save_note(talk, turn, talk.turns))]
        if link.startswith(f"{DO}vault:"):
            return [("Choose the Obsidian vault…", self._choose_vault)]
        return []

    def _to_excel(self, turn: Turn) -> None:
        found = [[[_cell(each_citation(cell, len(part.sources), lambda _numbers: "")) for cell in line] for line in table]
                 for part in turn.parts for table in tables(part.text)]
        try:
            open_in_excel(found)
        except OSError as e:
            QMessageBox.warning(self, "Excel", f"The table could not be opened:\n{e}")

    # ── A note of the notebook ───────────────────────────────────────────
    def _save_note(self, talk: Talk, turn: Turn, turns: list) -> None:
        """Save these turns as one note; it is named under `turn`."""
        book_id = turn.books[0].id
        if len(turn.books) > 1:
            book_id = notebook_list.pick(self, "Which of them is to keep the note?", turn.books)
            if not book_id:
                return
        name, ok = QInputDialog.getText(self, "Save as note", "Name of the note:")
        if not ok:
            return
        title = " — ".join(filter(None, (f"Chat {datetime.now():%Y-%m-%d %H:%M}", name.strip())))
        kit.say(self.chat, "Saving the note…")
        run(SaveNoteWorker(book_id, title, note_text(turns)), done=lambda _note: self._on_note(talk, turn, book_id, title),
            error=lambda why: QMessageBox.warning(self, "Save as note", f"The note could not be saved:\n{why}"))

    def _on_note(self, talk: Talk, turn: Turn, book_id: str, title: str) -> None:
        turn.note = title
        self._changed(talk)
        kit.say(self.chat, "The note is saved")
        self.note_saved.emit(book_id)

    # ── A note in Obsidian ───────────────────────────────────────────────
    def _choose_vault(self) -> str:
        """Ask for the vault's folder, and keep it without its drive letter; "" when none was chosen."""
        folder = QFileDialog.getExistingDirectory(self, "Choose the Obsidian vault folder")
        if not folder:
            return ""
        folder = os.path.normpath(folder)
        if not obsidian_note.is_vault(folder):
            QMessageBox.warning(self, "Obsidian", "That folder is not an Obsidian vault: it has no .obsidian folder.\n"
                                                  "Choose the vault's top folder, the one Obsidian opens.")
            return ""
        cfg = obsidian_note.load_config()
        cfg.update(vault=obsidian_note.without_drive(folder), drive=os.path.splitdrive(folder)[0].upper())
        cfg.setdefault("folder", obsidian_note.DEFAULT_FOLDER)
        try:
            obsidian_note.save_config(cfg)
        except OSError as e:
            QMessageBox.warning(self, "Obsidian", f"Could not save the vault setting:\n{e}")
            return ""
        return folder

    def _to_vault(self, talk: Talk, turn: Turn) -> None:
        """Write an answer into the vault's inbox, as the vault's notes are written."""
        cfg = obsidian_note.load_config()
        vault, drive = obsidian_note.find_vault(cfg)
        if not vault:
            if cfg.get("vault"):
                QMessageBox.information(self, "Obsidian", f"The vault \"{cfg['vault']}\" is on no drive of this computer.\n"
                                        "If it is on Google Drive, check that Google Drive is running and signed in, "
                                        "or choose the vault folder now.")
            vault = self._choose_vault()
            if not vault:
                return
            cfg = obsidian_note.load_config()
            drive = cfg.get("drive", "")
        answers, sources = [], []
        for part in turn.parts:                 # the note counts the sources of all its parts in one row
            words = each_citation(part.text, len(part.sources), lambda numbers, before=len(sources):
                                  f" [{', '.join(str(before + number) for number in numbers)}]")
            answers.append(f"### {part.notebook}\n\n{words}" if part.notebook else words)
            sources += [dict(source, notebook=source.get("notebook") or part.notebook) for source in part.sources]
        said = {"question": turn.question, "answer": "\n\n".join(answers), "citations": sources,
                "notebooks": turn.joined or [part.notebook for part in turn.parts if part.notebook] or [turn.books[0].title]}
        try:
            note = obsidian_note.save_note(said, vault, cfg.get("folder") or obsidian_note.DEFAULT_FOLDER,
                                           map_folder=cfg.get("map_folder") or obsidian_note.MAP_FOLDER)
        except OSError as e:
            QMessageBox.warning(self, "Obsidian", f"Could not save the note:\n{e}")
            return
        if drive and drive != cfg.get("drive"):
            cfg["drive"] = drive                # this machine's letter, tried first next time
            try:
                obsidian_note.save_config(cfg)
            except OSError:
                pass
        turn.vault = (os.path.relpath(note, vault).replace("\\", "/"),
                      obsidian_note.obsidian_uri(vault, note) if obsidian_note.obsidian_installed()
                      else QUrl.fromLocalFile(note).toString())
        self._changed(talk)

    # ── A picture for the question ───────────────────────────────────────
    def eventFilter(self, watched, event):
        if event.type() == QEvent.KeyPress and event.matches(QKeySequence.Paste) \
                and self._books and is_picture(QApplication.clipboard().mimeData()):
            self._take_picture(QApplication.clipboard().image())
            self.input.setFocus()
            return True
        return super().eventFilter(watched, event)

    def _from_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Ask about a picture", self._folder, _PICTURES)
        if path:
            self._folder = os.path.dirname(path)
            self._take_picture(QImage(path))
            self.input.setFocus()

    def _take_picture(self, image: QImage | None) -> None:
        """The picture that goes with the next question, or none."""
        if image is not None and image.isNull():
            return kit.say(self.chat, "That picture could not be read.")
        self._picture = image
        self._card.show_chips([] if image is None else [
            (f"Picture {image.width()}×{image.height()}", "image", "Click to take it off.", lambda: self._take_picture(None))])


def _png(image: QImage) -> bytes:
    held = QBuffer()
    held.open(QIODevice.WriteOnly)
    image.save(held, "PNG")
    return bytes(held.data())
