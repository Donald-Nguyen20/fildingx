"""ui/claude_assistant/composer.py -- the card under Data Brain's chat: how to ask, the files that go
with the question, and the question itself.
"""
from __future__ import annotations

from PySide6.QtCore import QSize, Signal
from PySide6.QtWidgets import QButtonGroup

from ui import icons, kit
from ui.chat import AskCard
from ui.claude_assistant import modes

_NAME = 36                                      # letters of a file's name


class Composer(AskCard):
    picked = Signal(object)                     # the mode clicked (modes.Mode)
    stopped = Signal()
    removed = Signal(object)                    # the attached file whose chip was clicked

    def __init__(self):
        super().__init__("paperclip", "Attach files to the question: PDF, pictures, text, Word, Excel.\n"
                                      "Or drop them on the chat, or paste a screenshot with Ctrl+V.\n"
                                      "They stay attached until removed.")
        self._modes, self._buttons, group = kit.FlowBox(3, 3), {}, QButtonGroup(self)
        for mode in modes.MODES:
            b = kit.button(mode.label, "", lambda m=mode: self.picked.emit(m), mode.what, "mode", checkable=True)
            b.setIcon(icons.icon(mode.picture, mode.tint))
            b.setIconSize(QSize(20, 16))
            self._buttons[mode] = b
            group.addButton(b)
            self._modes.add(b)
        self._buttons[modes.ASK].setChecked(True)
        self._stop = kit.button("Stop", "square", self._ask_to_stop, "Stop this answer", "danger")
        self._stop.setMinimumSize(96, 36)
        self._stop.hide()

        self.col.insertWidget(0, self._modes)
        self.col.insertWidget(1, kit.rule())
        self._line.insertWidget(self._line.indexOf(self._send), self._stop)

    # ── How to ask ───────────────────────────────────────────────────────
    def mode(self) -> modes.Mode:
        """The one that is lit: how the next question is asked."""
        return next(mode for mode, b in self._buttons.items() if b.isChecked())

    def light(self, mode: modes.Mode) -> None:
        self._buttons[mode].setChecked(True)

    # ── While an answer is worked on ─────────────────────────────────────
    def set_busy(self, busy: bool) -> None:
        super().set_busy(busy)
        self._modes.setEnabled(not busy)
        self._send.setVisible(not busy)
        self._stop.setVisible(busy)
        self._stop.setEnabled(True)
        self._stop.setText("Stop")

    def stopping(self) -> bool:
        return not self._stop.isEnabled()

    def _ask_to_stop(self) -> None:
        self._stop.setEnabled(False)
        self._stop.setText("Stopping…")
        self.input.setPlaceholderText("Stopping…")
        self.stopped.emit()

    # ── The files ────────────────────────────────────────────────────────
    def show_files(self, files: list) -> None:
        """A chip for each attached file (attachments.Attachment); a click takes it off."""
        self.show_chips([(att.name if len(att.name) <= _NAME else att.name[:_NAME - 3] + "…",
                          "image" if att.kind.startswith(("picture", "scan")) else "file-text",
                          f"{att.source}\n{att.kind}" + (f" · {att.detail}" if att.detail else "") + "\nClick to take it off.",
                          lambda a=att: self.removed.emit(a)) for att in files])
