"""ui/claude_assistant/diagnosis_panel.py -- the causes of a fault, beside the chat that found them.

The likeliest stands first, each with how sure the answer is of it. Under them is said why the
chosen one is taken for a cause, and what the documents say of it: a quote opens at its page
(open_evidence; widget.py shows it). The KV-OP report is written from what stands here.
"""
from __future__ import annotations

from PySide6.QtCore import QPoint, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QMenu, QTreeWidget, QTreeWidgetItem

from ui import icons, kit, rows, themes
from ui.claude_assistant import copilot
from ui.paper import Marked, esc, grid, muted, picture

_START = "Describe the symptom of the fault in the line under the chat."
_SEEN = 5                                       # causes shown before their list scrolls
_WORDS = 60                                     # letters of a symptom in the menu of earlier ones


def _sure(cause: dict) -> str:
    """The colour of how sure the answer is of a cause."""
    sure = cause.get("confidence", 0)
    return "green" if sure >= 60 else "amber" if sure >= 30 else "ink3"


class DiagnosisPanel(kit.Card):
    generate_report = Signal(dict)              # the diagnosis to write it from
    open_evidence = Signal(dict)                # the evidence whose page is to be shown

    def __init__(self):
        super().__init__(margins=(0, 13, 0, 14), gap=8)
        self._diagnosis: dict = {}
        self._earlier = kit.button("", "clock", self._show_earlier, "Earlier diagnoses", "quiet")
        self._about = kit.label("", "2", wrap=True)
        self._causes = QTreeWidget()
        rows.dress(self._causes, self._row)
        self._causes.currentItemChanged.connect(lambda item, _before: self._show_cause(item))
        self._rule = kit.rule()
        self._why = Marked()
        self._why.anchorClicked.connect(
            lambda url: self.open_evidence.emit(self._cause()["evidence"][int(url.toString().partition(":")[2])]))
        font = QFont(self._why.font())
        font.setPixelSize(14)
        self._why.setFont(font)
        self._why.document().setDocumentMargin(0)
        self._report = kit.button("Write the KV-OP report", "clipboard-list",
                                  lambda: self.generate_report.emit(self._diagnosis),
                                  "Claude writes the report on this diagnosis, and it opens in Word", "primary")
        self.col.addLayout(kit.line(kit.label("Fault diagnosis", "title"), None, self._earlier, margins=(18, 0, 10, 0)))
        self.col.addLayout(kit.line((self._about, 1), margins=(18, 0, 18, 2)))
        self.col.addWidget(self._causes)
        self.col.addWidget(self._rule)
        self.col.addLayout(kit.line((self._why, 1), margins=(18, 6, 18, 0)), 1)
        self.col.addLayout(kit.line(self._report, margins=(16, 0, 16, 0)))
        self.reset()

    # ── What it is told ──────────────────────────────────────────────────
    def reset(self) -> None:
        self._show({}, _START)

    def set_analyzing(self, symptom: str) -> None:
        self._show({}, f"Looking through the documents and the logic for what causes “{symptom}”…")

    def set_failed(self, why: str) -> None:
        """The analysis ended without a result."""
        self._show({}, why)

    def set_diagnosis(self, data: dict, restored: bool = False) -> None:
        """Show the causes found (copilot.extract_diagnosis_json); `restored` when they are
        those of the last time."""
        if not data.get("causes"):
            self._show({}, "No causes could be read from the answer: it stands in the chat.")
            return
        code, equipment = data.get("system_code"), data.get("equipment") or data.get("symptom") or ""
        self._show(data, ("The last diagnosis: " if restored else "") + equipment + (f" ({code})" if code else ""))

    def _show(self, data: dict, about: str) -> None:
        self._diagnosis, causes = data, data.get("causes") or []
        self._about.setText(about)
        self._causes.clear()
        self._causes.addTopLevelItems([QTreeWidgetItem([cause.get("title") or "Cause"]) for cause in causes])
        self._causes.setFixedHeight(min(len(causes), _SEEN) * rows.Rows.TWO)
        for part in (self._causes, self._rule):
            part.setVisible(bool(causes))
        self._report.setEnabled(bool(causes))
        if causes:
            self._causes.setCurrentItem(self._causes.topLevelItem(0))
        else:
            self._why.clear()

    def restyle(self) -> None:
        self._why.restyle()

    # ── The causes ───────────────────────────────────────────────────────
    def _row(self, index) -> rows.Row:
        cause = self._diagnosis["causes"][index.row()]
        cited = dict.fromkeys(e.get("doc_number") for e in cause.get("evidence") or [] if e.get("doc_number"))
        return rows.Row(cause.get("title") or "Cause", ", ".join(cited) or "no document cited", "gauge", _sure(cause),
                        chips=(f"{cause.get('confidence', 0)}%",))

    def _cause(self) -> dict:
        return self._diagnosis["causes"][self._causes.currentIndex().row()]

    def _show_cause(self, item) -> None:
        if item is None:
            return
        cause, c = self._cause(), themes.now()
        out = [f"<p style='margin:0 0 6px 0; font-size:15px'><b>{esc(cause.get('title') or '')}</b></p>",
               f"<p style='margin:0 0 10px 0; color:{c.ink2}'>{esc(cause.get('rationale') or '')}</p>"]
        for i, evidence in enumerate(cause.get("evidence") or []):
            found, named = evidence.get("verified"), evidence.get("doc_number")
            said = "" if found is None else (
                f"<br><span style='font-size:12px; color:{c.green if found else c.amber}'>"
                f"{picture('check' if found else 'warning', c.green if found else c.amber, 14)}&nbsp; "
                f"{'This is in the document' if found else 'These words were not found in the document'}</span>")
            out.append(grid(
                f"<tr><td>{f'<a href=open:{i}><b>{esc(named)}</b></a>' if named else 'No document'}"
                f"<br><span style='font-size:12px'>{muted(evidence.get('section') or '')}</span></td></tr>"
                f"<tr><td>“{esc(evidence.get('quote') or '')}”{said}</td></tr>", c.soft, 9))
        if not cause.get("evidence"):
            out.append(f"<p>{muted('No document is cited for it.')}</p>")
        self._why.document().setDefaultStyleSheet(f"a {{ color: {c.accent}; text-decoration: none }}")
        self._why.setHtml("".join(out))

    def _show_earlier(self) -> None:
        """The diagnoses made before, the newest first."""
        menu = QMenu(self)
        for record in copilot.load_history():
            made = record.get("diagnosis") or {}
            words = " ".join(str(made.get("symptom") or record.get("symptom") or "").split())
            words = words if len(words) <= _WORDS else words[:_WORDS] + "…"
            shown = "   ".join(filter(None, (record.get("time_label"), words))).replace("&", "&&")
            menu.addAction(icons.icon("stethoscope"), shown).triggered.connect(
                lambda _checked=False, made=made: self.set_diagnosis(made, restored=True))
        if menu.isEmpty():
            menu.addAction("No diagnosis yet").setEnabled(False)
        menu.exec(self._earlier.mapToGlobal(QPoint(0, self._earlier.height() + 3)))
