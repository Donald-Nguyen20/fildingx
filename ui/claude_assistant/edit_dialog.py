"""ui/claude_assistant/edit_dialog.py -- the changes to a file, for the user to allow.

Data Brain changes a file only when asked, and only after this: every difference
between the original and the changed copy (file_edit.changes), old beside new,
with the words that differ marked. Closing it any other way than by its Save
button keeps nothing.
"""
from __future__ import annotations

import html
import os

from PySide6.QtWidgets import (QDialog, QHBoxLayout, QLabel, QPushButton, QTextBrowser,
                               QVBoxLayout)

from ui.claude_assistant.file_edit import Change

_SHOWN = 400            # rows; past this nobody reads them, and Qt lays out slowly
_AROUND = 90            # characters kept on each side of the words that differ


def _marked(change: Change) -> tuple[str, str]:
    """Both texts as HTML with what differs coloured, cut to what is near it."""
    old, new = change.before, change.after
    head = len(os.path.commonprefix([old, new]))
    tail = len(os.path.commonprefix([old[head:][::-1], new[head:][::-1]]))
    # To whole words: "95" to "98" reads better than the 5 to the 8.
    while head and old[head - 1:head].strip():
        head -= 1
    while tail and old[len(old) - tail:len(old) - tail + 1].strip():
        tail -= 1

    def show(text: str, style: str) -> str:
        before, mid, after = text[:head], text[head:len(text) - tail], text[len(text) - tail:]
        if len(before) > _AROUND:
            before = "…" + before[-_AROUND:]
        if len(after) > _AROUND:
            after = after[:_AROUND] + "…"
        mid = f'<span style="{style}">{html.escape(mid)}</span>' if mid else ""
        return (html.escape(before) + mid + html.escape(after)).replace("\n", "<br>")

    gone = "background-color:#fee2e2;color:#991b1b;text-decoration:line-through"
    return show(old, gone), show(new, "background-color:#dcfce7;color:#166534")


def changes_html(changes: list[Change]) -> str:
    empty = '<span style="color:#94a3b8">(empty)</span>'
    rows = []
    for change in changes[:_SHOWN]:
        old, new = _marked(change)
        rows.append(f'<tr><td width="22%" style="color:#475569">{html.escape(change.where)}</td>'
                    f'<td width="39%">{old or empty}</td><td width="39%">{new or empty}</td></tr>')
    if len(changes) > _SHOWN:
        rows.append(f'<tr><td colspan="3" style="color:#b45309">… and {len(changes) - _SHOWN} '
                    'more changes, not listed here</td></tr>')
    return ('<table width="100%" cellspacing="0" cellpadding="6" border="1" '
            'style="border-collapse:collapse;border-color:#e2e8f0">'
            '<tr bgcolor="#f1f5f9"><td><b>Where</b></td><td><b>Now</b></td>'
            '<td><b>After</b></td></tr>' + "".join(rows) + "</table>")


class EditDialog(QDialog):
    def __init__(self, parent, source: str, changes: list[Change], notes: list[str]):
        super().__init__(parent)
        name = os.path.basename(source)
        self.setWindowTitle(f"Review the changes — {name}")
        self.resize(900, 560)
        self.setStyleSheet("QDialog{background:#ffffff}")
        lay = QVBoxLayout(self)
        lay.setSpacing(8)

        n = len(changes)
        head = QLabel(f"<b>{n} change{'' if n == 1 else 's'} to {html.escape(name)}</b><br>"
                      '<span style="color:#475569">Nothing has been written yet. Saving makes '
                      "a changed copy in the reports folder; the original stays as it is."
                      "</span>")
        head.setWordWrap(True)
        lay.addWidget(head)

        self.view = QTextBrowser()
        self.view.setStyleSheet("QTextBrowser{background:#ffffff;color:#1e293b;"
                                "border:1px solid #e2e8f0;border-radius:6px}")
        self.view.setHtml(changes_html(changes))
        lay.addWidget(self.view, 1)

        if notes:
            box = QLabel("<b>Check:</b><br>" + "<br>".join("• " + html.escape(t) for t in notes))
            box.setWordWrap(True)
            box.setStyleSheet("color:#b45309;font-size:12px")
            lay.addWidget(box)

        row = QHBoxLayout()
        row.addStretch()
        no, yes = QPushButton("Don't save"), QPushButton("Save changed copy")
        no.clicked.connect(self.reject)
        yes.clicked.connect(self.accept)
        yes.setStyleSheet("QPushButton{background:#16a34a;color:#ffffff;border:none;"
                          "border-radius:6px;padding:7px 16px;font-weight:600}"
                          "QPushButton:hover{background:#15803d}")
        # It may open while the user is typing: Enter answers neither way.
        for b in (no, yes):
            b.setAutoDefault(False)
            row.addWidget(b)
        lay.addLayout(row)
