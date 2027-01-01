"""ui/claude_assistant/history_card.py -- the conversations of before: the list at the left of Data Brain.

One row for a conversation, named by its first question, under the day of its last one. A click
shows all its questions with their answers in the chat, without asking Claude again, and the next
question goes on with it. The search reads every question and answer: a row found by a later
question or an answer quotes from it, so that it is clear why it is there, and a click shows the
conversation at that question.
"""
from __future__ import annotations

from datetime import date, datetime

from PySide6.QtCore import QEvent, Qt, QTimer, Signal
from PySide6.QtWidgets import QLineEdit, QMenu, QMessageBox, QTreeWidget, QTreeWidgetItem

import paths
from ui import icons, kit, rows
from ui.claude_assistant import history, modes

_ENDED = {"stopped": "stopped", "error": "failed"}


def _bucket(day: date, today: date) -> str:
    delta = (today - day).days
    if delta <= 0:
        return "Today"
    if delta == 1:
        return "Yesterday"
    if delta < 7:
        return "Last 7 days"
    if (day.year, day.month) == (today.year, today.month):
        return "Earlier this month"
    return f"{rows.MONTHS[day.month - 1]} {day.year}"


def _time_label(when: datetime, today: date) -> str:
    if (today - when.date()).days <= 1:
        return when.strftime("%H:%M")
    return rows.day(when, today)


class _Item(QTreeWidgetItem):
    """A conversation, or the day over those last asked in on it, which has none."""

    def __init__(self, row: rows.Row, talk: history.Talk | None = None):
        super().__init__([row.title])
        self.row, self.talk = row, talk
        if talk is None:
            self.setFlags(Qt.NoItemFlags)


class HistoryCard(kit.Card):
    opened = Signal(int, int)                   # the conversation to show, and the question to show it at (0: its last)
    new_asked = Signal()                        # a conversation is to begin anew
    deleted = Signal(int)                       # a conversation is gone; 0: all of them

    def __init__(self):
        super().__init__(margins=(0, 14, 0, 8), gap=10)
        self._shown: int | None = None          # the conversation on the screen
        self._stale = True                      # read when the list is first seen

        self.btn_new = kit.button("New question", "plus", self.new_asked.emit,
                                  "Begin a new conversation. The one on the screen stays in this list.", kind="primary")
        self._search = QLineEdit()
        self._search.setPlaceholderText("Search old questions")
        self._search.setToolTip("Finds words in the questions and in their answers")
        self._search.addAction(icons.icon("search", "ink3"), QLineEdit.LeadingPosition)
        self._search.setClearButtonEnabled(True)
        for widget in (self.btn_new, self._search):
            self.col.addLayout(kit.line(widget, margins=(16, 0, 16, 0)))

        self._tree = QTreeWidget()
        rows.dress(self._tree)
        self._tree.itemClicked.connect(lambda item, _column: self._open(item))
        self._tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self._tree.customContextMenuRequested.connect(self._menu)
        self._nothing = kit.label("", "3", wrap=True)
        self._nothing.setContentsMargins(20, 6, 20, 0)
        self._nothing.setAlignment(Qt.AlignTop)
        self.col.addWidget(self._tree, 1)
        self.col.addWidget(self._nothing, 1)

        self._count = kit.label("", "3")
        self._count.setToolTip(f"The last {history.KEEP} are kept, on this PC, in {paths.DATABRAIN_HISTORY}")
        self._btn_clear = kit.button("Delete all…", "", self._delete_all, kind="quiet")
        self.col.addLayout(kit.line(self._count, None, self._btn_clear, margins=(20, 0, 10, 0)))

        self._debounce = QTimer(self, singleShot=True, interval=200, timeout=self.reload)
        self._search.textChanged.connect(lambda _text: self._debounce.start())
        for watched in (self._search, self._tree):
            watched.installEventFilter(self)

    # ── What it shows ────────────────────────────────────────────────────
    def showEvent(self, event):
        super().showEvent(event)
        if self._stale:
            self.reload()

    def show_talk(self, talk: int | None) -> None:
        """Mark the conversation that is on the screen, if it is one of the list."""
        self._shown = talk
        item = next((item for item in self._items() if item.talk.id == talk), None) if talk else None
        if item is None:
            self._tree.setCurrentItem(None)
        elif item is not self._tree.currentItem():
            self._tree.setCurrentItem(item)

    def saved(self, talk: int) -> None:
        """A question of the conversation on the screen has just been kept."""
        self._shown = talk
        self._stale = True
        if self.isVisible():
            self.reload()

    def _items(self) -> list:
        """The conversations, without the days."""
        items = [self._tree.topLevelItem(i) for i in range(self._tree.topLevelItemCount())]
        return [item for item in items if item.talk is not None]

    def reload(self) -> None:
        self._stale = False
        query, at = self._search.text().strip(), self._tree.verticalScrollBar().value()
        self._tree.clear()
        try:
            talks, total = history.list_talks(query), history.count()
        except Exception as exc:          # noqa: BLE001 -- a locked or damaged file: say so, keep going
            return self._say_nothing(f"Could not read the old questions: {exc}")
        self._btn_clear.setVisible(total > 0)
        self._count.setText(f"{len(talks)} of {total}" if query else
                            f"{total} conversation{'' if total == 1 else 's'}" if total else "")
        if not talks:
            return self._say_nothing(f"Nothing matches “{query}”." if query else
                                     "No questions yet. Each conversation is kept here with its answers.")
        self._nothing.hide()
        self._tree.show()
        today, day = date.today(), None
        for talk in talks:
            when = datetime.fromtimestamp(talk.asked_at)
            if (now := _bucket(when.date(), today)) != day:
                day = now
                self._tree.addTopLevelItem(_Item(rows.Row(day, heading=True)))
            self._tree.addTopLevelItem(self._item(talk, when, today))
        self.show_talk(self._shown)
        self._tree.verticalScrollBar().setValue(at if not query else 0)

    @staticmethod
    def _item(talk: history.Talk, when: datetime, today: date) -> _Item:
        mode, words = modes.said(talk.mode, talk.question)
        more = f"{talk.questions} questions" if talk.questions > 1 else ""
        about = " · ".join(filter(None, (mode.label, more, _ENDED.get(talk.status, ""))))
        item = _Item(rows.Row(" ".join(words.split()), talk.snippet or about, mode.picture, mode.tint,
                              side="\n" + _time_label(when, today)), talk)
        words = words if len(words) <= 600 else words[:600] + "…"
        item.setToolTip(0, f"{words}\n\n{about} · last asked {when:%d-%m-%Y %H:%M}")
        return item

    def _say_nothing(self, why: str) -> None:
        self._tree.hide()
        self._nothing.setText(why)
        self._nothing.show()

    # ── What is done with a row ──────────────────────────────────────────
    def _open(self, item) -> None:
        if item is not None and item.talk is not None:
            self.opened.emit(item.talk.id, item.talk.turn)
            self.show_talk(self._shown)         # not that one, while an answer is being written

    def _delete(self, item) -> None:
        if item is None or item.talk is None:
            return
        n = item.talk.questions
        if n > 1 and QMessageBox.question(
                self, "Delete the conversation", f"Delete this conversation and its {n} answers?\n\n{item.row.title[:200]}",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        try:
            history.delete_talk(item.talk.id)
        except Exception as exc:          # noqa: BLE001
            return kit.say(self, f"Could not delete it: {exc}")
        self.deleted.emit(item.talk.id)
        self.reload()

    def _delete_all(self) -> None:
        total = history.count()
        if QMessageBox.question(
            self, "Delete all conversations",
            f"Delete all {total} conversations and their answers?\n\n"
            "This cannot be undone. Reports and cards already written as .docx files are not touched.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) != QMessageBox.Yes:
            return
        try:
            history.delete_all()
        except Exception as exc:          # noqa: BLE001
            return kit.say(self, f"Could not delete them: {exc}")
        self.deleted.emit(0)
        self.reload()

    def _menu(self, at) -> None:
        item = self._tree.itemAt(at)
        if item is None or item.talk is None:
            return
        menu = QMenu(self)
        menu.addAction(icons.icon("message-circle"), "Open").triggered.connect(lambda: self._open(item))
        menu.addAction(icons.icon("trash-2"), "Delete").triggered.connect(lambda: self._delete(item))
        menu.exec(self._tree.viewport().mapToGlobal(at))

    def eventFilter(self, watched, event):
        if event.type() == QEvent.KeyPress:
            enter = event.key() in (Qt.Key_Return, Qt.Key_Enter)
            if watched is self._search and (enter or event.key() == Qt.Key_Down):
                if first := next(iter(self._items()), None):
                    if enter:
                        self._open(first)
                    else:
                        self._tree.setFocus()
                        self._tree.setCurrentItem(first)
                return True
            if watched is self._tree and enter:
                self._open(self._tree.currentItem())
                return True
            if watched is self._tree and event.key() == Qt.Key_Delete:
                self._delete(self._tree.currentItem())
                return True
        return super().eventFilter(watched, event)
