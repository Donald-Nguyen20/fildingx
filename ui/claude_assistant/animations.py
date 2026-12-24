"""ui/claude_assistant/animations.py — the dot in Data Brain's header that
says an answer is being worked on."""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QWidget

# The dot's colour, and the colour it glows while the agent runs a Bash command
# (a query, a page picture, a logic trace) -- the slow part of most answers.
_INDIGO = (99, 102, 241)
_BASH_BLUE = (14, 165, 233)


class PulsingOrb(QWidget):
    """A dot that pulses while an answer is being worked on and rests still
    otherwise; while a Bash command runs it glows blue, brighter and faster.

    It used to breathe at 30 frames a second all the time, from the moment the
    app opened and whichever tab was shown, beside an orb that did the same at
    60 -- 4.4% of a core with Data Brain not even on screen. It now draws a
    frame only while active and visible: the timer stops when the tab is left
    (hideEvent) and starts again when it comes back."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(28, 28)
        self.setAttribute(Qt.WA_NoSystemBackground)
        self.setStyleSheet("background: transparent;")
        self._phase = 0.0
        self._active = False
        self._bash = False
        self._timer = QTimer(self)
        self._timer.setInterval(33)          # ~30 fps, while it pulses
        self._timer.timeout.connect(self._tick)

    def set_active(self, active: bool):
        self._active = bool(active)
        if not self._active:
            self._bash = False               # no answer, so no command either
            self.setToolTip("")
        self._sync()
        self.update()

    def set_bash(self, running: bool):
        """Glow blue while a Bash command runs; only within an active answer."""
        self._bash = bool(running) and self._active
        self.setToolTip("Running a command (Bash)" if self._bash else "")
        self.update()

    def _sync(self):
        if self._active and self.isVisible():
            if not self._timer.isActive():
                self._timer.start()
        else:
            self._timer.stop()
            self._phase = 0.0

    def showEvent(self, event):
        super().showEvent(event)
        self._sync()

    def hideEvent(self, event):
        super().hideEvent(event)
        self._timer.stop()

    def _tick(self):
        step = 0.2 if self._bash else 0.12
        self._phase = (self._phase + step) % (2 * math.pi)
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        cx = self.width() / 2
        cy = self.height() / 2
        pulse = (math.sin(self._phase) + 1) / 2 if self._active else 0.6
        rgb = _BASH_BLUE if self._bash else _INDIGO
        ring_a = 120 if self._bash else (70 if self._active else 22)

        # Glow rings (three)
        for i in range(3):
            r = 9 + i * 3 + pulse * 2.5
            a = int(ring_a * (1 - i / 3) * (0.3 + 0.7 * pulse))
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(*rgb, a))
            p.drawEllipse(QPointF(cx, cy), r, r)

        # Core
        core_a = int(210 * (0.6 + 0.4 * pulse)) if self._active else 120
        if self._bash:
            core_a = int(235 * (0.75 + 0.25 * pulse))
        p.setBrush(QColor(*rgb, core_a))
        p.drawEllipse(QPointF(cx, cy), 5, 5)

        # Shine
        p.setBrush(QColor(255, 255, 255, 160))
        p.drawEllipse(QPointF(cx - 1.2, cy - 1.8), 1.4, 1.4)
