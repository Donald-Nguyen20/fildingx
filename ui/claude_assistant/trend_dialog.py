"""ui/claude_assistant/trend_dialog.py -- the 📈 Trend Data window.

A symptom, a table of data (imported or pasted) and the chart of it with its
alarm and trip levels (trend_chart.py). The chart is there to be read on its
own; Analyze hands the symptom, the rows that fit the prompt and what the app
worked out from every row to the diagnosis.

The files stay in memory as they were read: the box holds only the rows that fit
the prompt, and a chart of those would show one sample in a hundred.
"""
from __future__ import annotations

import os

from PySide6.QtCore import Qt, QThread, QTimer, Signal
from PySide6.QtWidgets import (QDialog, QFileDialog, QHBoxLayout, QLabel, QLineEdit,
                               QMessageBox, QPushButton, QStackedWidget, QTextEdit, QVBoxLayout)

from ui.claude_assistant import copilot, trend_chart, trend_import, trend_signals

_MAX = copilot.TREND_MAX_CHARS


class _ReadJob(QThread):
    """Reads files, or the table pasted, and tells its signals apart."""
    done = Signal(int, object)              # sequence number, the _ReadJob

    def __init__(self, seq: int, paths: list, before: list, pasted: str, budget: int):
        super().__init__()
        self.seq, self.paths, self.before, self.pasted, self.budget = seq, paths, before, pasted, budget
        self.files: list = []
        self.found: list = []
        self.undated: list = []             # files left off the chart
        self.text, self.report, self.error = "", None, ""

    def run(self):
        try:
            if self.pasted:
                rows, delim = trend_import.parse_text(self.pasted)
                self.files = [trend_import.Parsed("pasted data", rows, "", delim,
                                                  trend_signals.table(rows))]
            else:
                new, failures = trend_import.parse_files(self.paths)
                again = {p.path for p in new}
                self.files = [p for p in self.before if p.path not in again] + new
                self.text, self.report = trend_import.as_text(self.files, failures, self.budget)
            drawn = [p for p in self.files if p.table and p.table.times]
            # A file with a clock and no date cannot be put beside dated ones.
            dated = [p for p in drawn if trend_signals.dated(p.table.times[0])]
            if dated and len(dated) < len(drawn):
                self.undated = [os.path.basename(p.path) for p in drawn if p not in dated]
                drawn = dated
            self.found = trend_signals.signals([(p.table, p.delimiter == ",") for p in drawn])
        except Exception as exc:                        # noqa: BLE001 -- any file at all
            self.error = str(exc) or type(exc).__name__
        self.done.emit(self.seq, self)


class TrendDataDialog(QDialog):
    """Symptom + trend data -> a chart, and a diagnosis when asked for."""

    def __init__(self, parent=None, db_path: str = "", dcs_folder: str = ""):
        # On the main window, not on the tab: the theme's stylesheet reaches every
        # child of the tab, and gave the chart its gradients and bold labels.
        super().__init__(parent.window() if parent else None)
        self.setWindowTitle("Trend / Log Data")
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
        self._files: list = []              # trend_import.Parsed of what was imported
        self._auto = ""                     # the text the import put in the box
        self._pasted: list = []             # the same for a pasted table
        self._seq = 0
        self._reading = self._accept_when_ready = False

        self.setObjectName("trendDialog")
        self.setStyleSheet("""
            #trendDialog { background:#ffffff; }
            #trendDialog QLabel { color:#191919; background:transparent; }
            #trendDialog QLineEdit, #trendDialog QTextEdit { background:#ffffff; color:#191919;
                border:1px solid #d0d0d0; border-radius:4px; padding:4px 6px; }
            #trendDialog QLineEdit:focus, #trendDialog QTextEdit:focus { border-color:#257de0; }
            #trendDialog QPushButton { background:#ffffff; color:#191919; border:1px solid #d0d0d0;
                border-radius:4px; padding:4px 11px; min-height:18px; }
            #trendDialog QPushButton:hover { background:#f2f6fb; }
            #trendDialog QPushButton:checked { background:#dcebfb; border-color:#9cc4ee; }
            #trendDialog QPushButton:disabled { color:#a0a0a0; }
            #trendDialog QPushButton:default { background:#257de0; color:#ffffff; border-color:#257de0; }""")

        lay = QVBoxLayout(self)
        lay.setSpacing(8)
        top = QHBoxLayout()
        top.setSpacing(6)
        top.addWidget(QLabel("Fault symptom:"))
        self.inp_symptom = QLineEdit()
        self.inp_symptom.setPlaceholderText("e.g. IDF-A bearing vibration rising (needed for Analyze)")
        top.addWidget(self.inp_symptom, 1)
        self.btn_import = QPushButton("Import CSV…")
        self.btn_import.setToolTip(
            "Read one or more .csv / .tsv / .txt exports. The chart shows every row;\n"
            "Claude gets the rows that fit its prompt, taken across the whole time\n"
            "span with the highest and lowest values kept.")
        self.btn_text = QPushButton("Text for Claude")
        self.btn_text.setCheckable(True)
        self.btn_text.setToolTip("Show the rows that go to Claude instead of the chart")
        self.btn_clear = QPushButton("Clear")
        self.btn_clear.setToolTip("Take the data out, to start with another file")
        for b, slot in ((self.btn_import, self._on_import), (self.btn_text, self._show_page),
                        (self.btn_clear, lambda: self.inp_data.clear())):
            b.setAutoDefault(False)
            b.clicked.connect(lambda _=False, go=slot: go())
            top.addWidget(b)
        lay.addLayout(top)

        self.inp_data = QTextEdit()
        self.inp_data.setAcceptRichText(False)
        self.inp_data.setPlaceholderText(
            "Paste a table here, keeping its columns, or use Import CSV:\n\n"
            "Time\tTag\tValue\n"
            "02:00\tIDF-A brg vib\t4.2 mm/s\n"
            "02:30\tIDF-A brg vib\t6.8 mm/s")
        self.inp_data.setStyleSheet("font-family: Consolas, monospace; font-size: 12px;")
        self.chart = trend_chart.TrendView(db_path, dcs_folder)
        self.chart.ready.connect(self._on_ready)
        self._pages = QStackedWidget()
        self._pages.addWidget(self.inp_data)
        self._pages.addWidget(self.chart)
        lay.addWidget(self._pages, 1)

        low = QHBoxLayout()
        self.lbl_status = QLabel("")
        self.lbl_status.setWordWrap(True)
        self.lbl_status.setStyleSheet("color:#666666; font-size:11px")
        low.addWidget(self.lbl_status, 1)
        btn_cancel = QPushButton("Close")
        btn_cancel.setAutoDefault(False)
        btn_cancel.clicked.connect(lambda: self.reject())
        self.btn_ok = QPushButton("🔬 Analyze")
        self.btn_ok.setDefault(True)
        self.btn_ok.clicked.connect(lambda: self._on_ok())
        low.addWidget(btn_cancel)
        low.addWidget(self.btn_ok)
        lay.addLayout(low)

        self._typed = QTimer(self)          # a pasted table is read once typing rests
        self._typed.setSingleShot(True)
        self._typed.setInterval(600)
        self._typed.timeout.connect(self._read_box)
        self.inp_data.textChanged.connect(self._on_typed)
        self._sync()
        self.resize(720, 440)

    # ── the data ─────────────────────────────────────────────────────────────

    def _on_import(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Import trend / log data", "",
            "Trend data (*.csv *.tsv *.txt *.log);;All files (*)")
        if paths:
            self.import_files(paths)

    def import_files(self, paths: list) -> None:
        """Read files on top of those already there. The rows for Claude are
        chosen again over all of them; a note typed beside them stays."""
        budget = _MAX - len(self._note()) - 2
        if budget < 200:
            QMessageBox.warning(
                self, "Box already full",
                f"The text already fills what Claude can be given ({_MAX:,} characters).\n"
                "Clear or shorten it before importing.")
            return
        self._start(paths=paths, budget=budget)

    def _note(self) -> str:
        """What the box holds beside the imported rows."""
        text = self.inp_data.toPlainText()
        return (text.replace(self._auto, "") if self._auto else text).strip()

    def _on_typed(self) -> None:
        if not self.inp_data.toPlainText().strip():
            self._seq += 1                  # what is being read is not wanted any more
            self._files, self._pasted, self._auto = [], [], ""
            self._reading = False
            self.lbl_status.clear()
            self.chart.set_signals([])
            self._typed.stop()
            self._sync()
        elif not self._files:
            self._typed.start()

    def _read_box(self) -> None:
        text = self.inp_data.toPlainText().strip()
        if text and not self._files:
            self._start(pasted=text)

    def _start(self, paths=(), pasted: str = "", budget: int = 0) -> None:
        self._typed.stop()
        self._seq += 1
        self._reading = True
        if paths:
            self.lbl_status.setText("Reading…")
        job = _ReadJob(self._seq, list(paths), list(self._files), pasted, budget)
        job.done.connect(self._on_read)
        trend_chart.start(job)
        self._sync()

    def _on_read(self, seq: int, job: _ReadJob) -> None:
        if seq != self._seq:
            return
        self._reading = False
        if job.error:
            self._accept_when_ready = False
            self._sync()
            QMessageBox.critical(self, "Could not read the data", job.error)
            return
        if job.pasted:
            self._pasted = job.files
            self.lbl_status.setText("" if job.found else "No chart: no column of times was found in this text.")
        else:
            note = self._note()
            self._files, self._auto = job.files, job.text
            self.inp_data.blockSignals(True)
            self.inp_data.setPlainText("\n\n".join(t for t in (note, job.text) if t))
            self.inp_data.blockSignals(False)
            self.lbl_status.setText(
                "" if not job.text else "For Claude: " + job.report.summary()
                + ("" if job.found else "  ·  no chart: no column of times was found")
                + (f"  ·  not on the chart, no dates in it: {', '.join(job.undated)}" if job.undated else ""))
            if job.report.failures:
                QMessageBox.warning(self, "Some files were skipped" if job.text else "Nothing imported",
                                    job.report.failure_text())
        self.btn_text.setChecked(False)
        self.chart.set_signals(job.found)
        if job.found and not self.isMaximized() and self.width() < 1000:
            middle = self.geometry().center()
            trend_chart.fit(self)
            frame = self.geometry()
            frame.moveCenter(middle)
            area = self.screen().availableGeometry()
            self.move(max(area.left(), min(frame.left(), area.right() - frame.width())),
                      max(area.top() + 30, min(frame.top(), area.bottom() - frame.height())))
        self._sync()
        if not job.found:
            self._on_ready()                # there are no levels to wait for

    def _show_page(self) -> None:
        self._sync()

    def _sync(self) -> None:
        chart = bool(self.chart.found)
        self._pages.setCurrentWidget(self.chart if chart and not self.btn_text.isChecked() else self.inp_data)
        self.btn_text.setVisible(chart)
        self.btn_clear.setVisible(bool(self.inp_data.toPlainText().strip()))
        self.btn_ok.setText("Preparing…" if self._accept_when_ready else "🔬 Analyze")
        self.btn_ok.setEnabled(not self._accept_when_ready)

    # ── the answer ───────────────────────────────────────────────────────────

    def _on_ok(self) -> None:
        if not self.inp_symptom.text().strip():
            self.inp_symptom.setFocus()
            QMessageBox.warning(self, "Missing symptom",
                                "Please enter a short fault symptom description.")
            return
        if not self.inp_data.toPlainText().strip():
            QMessageBox.warning(self, "Missing data",
                                "Please paste the trend / log data to analyze, or import a file.")
            return
        if self._typed.isActive():
            self._read_box()
        if self._reading or self.chart.busy:        # Claude is told what passed first
            self._accept_when_ready = True
            self._sync()
            return
        self.accept()

    def _on_ready(self) -> None:
        if self._accept_when_ready and not self._reading:
            self.accept()

    def values(self) -> tuple[str, str, str]:
        """(symptom, the rows for the prompt, what the app worked out from all
        of them)."""
        text = self.inp_data.toPlainText().strip()
        if len(text) > _MAX and self._pasted and self._pasted[0].table:
            text = trend_import.as_text(self._pasted)[0]        # cut at its end it loses the fault
        return (self.inp_symptom.text().strip(), text,
                self.chart.summary(copilot.TREND_SUMMARY_CHARS))

    def chart_link(self) -> str:
        """A link that opens this chart again, "" when there is none."""
        return trend_chart.remember(self.values()[0], self.chart) if self.chart.found else ""
