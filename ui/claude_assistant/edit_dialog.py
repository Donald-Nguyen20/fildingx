"""ui/claude_assistant/edit_dialog.py -- the changes to a file, for the user to allow.

Data Brain changes a file only when asked, and only after this: every difference
between the original and the changed copy (file_edit.changes), old beside new,
with the words that differ marked. Closing it any other way than by its Save
button keeps nothing.
"""
from __future__ import annotations

import os

from PySide6.QtCore import Qt

from ui import kit, themes
from ui.claude_assistant.file_edit import Change
from ui.paper import Marked, esc, grid, muted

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
        mid = f'<span style="{style}">{esc(mid)}</span>' if mid else ""
        return (esc(before) + mid + esc(after)).replace("\n", "<br>")

    c = themes.now()
    return (show(old, f"background-color:{c.red_bg};color:{c.red};text-decoration:line-through"),
            show(new, f"background-color:{c.green_bg};color:{c.green}"))


def changes_html(changes: list[Change]) -> str:
    c, empty = themes.now(), muted("(empty)")
    lines = [f'<td width="{wide}%" style="color:{c.ink2};font-weight:600">{name}</td>'
             for name, wide in (("Where", 22), ("Now", 39), ("After", 39))]
    rows = ["".join(lines)]
    for i, change in enumerate(changes[:_SHOWN], 1):
        old, new = _marked(change)
        under = f";border-bottom:1px solid {c.line2}" if i < len(changes) else ""
        rows.append("".join(f'<td style="color:{ink}{under}">{text}</td>' for ink, text in (
            (c.ink2, esc(change.where)), (c.ink, old or empty), (c.ink, new or empty))))
    if len(changes) > _SHOWN:
        rows.append(f'<td colspan="3" style="color:{c.amber}">… and {len(changes) - _SHOWN} more changes, not listed here</td>')
    return grid("".join(f"<tr>{row}</tr>" for row in rows), c.soft)


class EditDialog(kit.Window):
    def __init__(self, parent, source: str, changes: list[Change], notes: list[str]):
        name, n = os.path.basename(source), len(changes)
        super().__init__(f"Review the changes: {name}", parent)
        self.resize(960, 620)
        self.view = Marked()
        self.view.document().setDocumentMargin(8)
        self.view.setHtml(changes_html(changes))
        sheet = kit.Card(margins=(8, 6, 6, 6))
        sheet.col.addWidget(self.view)
        self.col.addWidget(kit.label(f"{n} change{'' if n == 1 else 's'} to {name}", "title", wrap=True))
        self.col.addWidget(kit.label("Nothing has been written yet. Saving makes a changed copy in the reports folder; "
                                     "the original stays as it is.", "2", wrap=True))
        self.col.addWidget(sheet, 1)
        if notes:
            check = kit.label("Check:\n" + "\n".join(f"•  {note}" for note in notes), "amber", wrap=True)
            check.setTextFormat(Qt.PlainText)
            self.col.addWidget(check)
        # It may open while the user is typing: Enter answers neither way (kit.button).
        self.col.addLayout(kit.line(None, kit.button("Don't save", slot=self.reject),
                                    kit.button("Save changed copy", "check", self.accept, kind="primary")))
