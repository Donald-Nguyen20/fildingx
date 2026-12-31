"""ui/loose_files.py -- asks which file counts when one lies beside the program and
app_data has another of the same name (core/app_data.py).

It happens when settings are copied beside a new release that has run before: it has made
some of its own by then. Only the user knows which ones they want, as Windows asks when a
file is copied over another.
"""
from __future__ import annotations

import os
import time

from PySide6.QtWidgets import QMessageBox

from core import app_data


def ask(both: list[app_data.Both]) -> None:
    """Ask once for all of them, and do as told."""
    lines = []
    for name, loose, kept in both:
        lines += [f"•  {name}", f"      beside the program:  {_facts(loose)}",
                  f"      in app_data:  {_facts(kept)}"]
    box = QMessageBox(QMessageBox.Question, "Files beside the program",
                      "The app keeps its files in the app_data folder. These lie beside the "
                      "program as well, and are not the same:\n\n" + "\n".join(lines)
                      + "\n\nWhich ones should it use? The others are kept in app_data\\replaced.")
    use_loose = box.addButton("The ones beside the program", QMessageBox.AcceptRole)
    box.addButton("The ones in app_data", QMessageBox.RejectRole)
    box.exec()
    app_data.settle(both, box.clickedButton() is use_loose)


def _facts(path: str) -> str:
    """When it was last changed, and its size."""
    try:
        about = os.stat(path)
    except OSError:
        return "gone"
    changed = time.strftime("%d-%m-%Y %H:%M", time.localtime(about.st_mtime))
    return f"{changed}, {max(1, round(about.st_size / 1024)):,} KB"
