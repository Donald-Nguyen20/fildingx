"""ui/claude_assistant/new_files.py -- files Data Brain makes that no form covers.

Slides, a redrawn profile, a table to keep: asked for one in Ask, the agent writes
a script into paths.DATABRAIN_WORK and runs it with work_script.py, which can
write nowhere else, and looks at the pages with file_pages.py. take() then copies
what the script left in "out" to the reports folder, where the user's files are;
the agent never names a place for them.

Qt-free.
"""
from __future__ import annotations

import datetime
import os
import shutil

import paths

_KINDS = {".docx", ".xlsx", ".pptx", ".pdf", ".svg", ".dxf", ".png", ".jpg", ".jpeg",
          ".csv", ".txt", ".md", ".html"}


def prompt_block() -> str:
    """How to make a file, for a mode whose agent has the shell."""
    return f"""
MAKING A FILE
Only when the user asks for a file -- slides, a drawing, a document or a table to
keep. Write a Python script with the Write tool into
  {paths.DATABRAIN_WORK}
and run it with this command, allowed beside the query commands:
  {paths.work_script_cmd()} "{paths.DATABRAIN_WORK}{os.sep}<name>.py"
- It has python-docx, openpyxl, python-pptx, PyMuPDF (fitz), Pillow and PySide6. It
  cannot start another program or go online.
- It can read any file and write only inside that folder. Save what the user is to
  get, and nothing else, in its "out" folder: the app copies it to the reports and
  shows the user where. Say what the file is, not where.
- LOOK AT IT before you answer. Run
  {paths.file_pages_cmd()} "{paths.DATABRAIN_WORK}{os.sep}out{os.sep}<name>"
  and open the pictures it names with Read. Put right what a reader sees at once:
  text cut off, or running out of its box or into another; a heading or a short value
  broken over two lines; a column too narrow (####); tables and boxes that do not line
  up with the text or with each other; a slide left half empty or crammed; a last page
  with a line or two. Then look once more. If the pages cannot be shown, say in the
  answer that you have not seen them.
- It should look like an engineer's own work: an ordinary font, dark text, one quiet
  colour (red and amber only for trip and alarm), the same margins throughout; no
  emoji, no slogan, no closing page, not a word on how it was made. In Word use its
  own heading, list and table styles. In Excel use formulas for what is worked out,
  put the unit in the heading, freeze the heading row and set it to print one page
  wide.
- The facts in it come from the documents, with the document and page beside them. It
  is passed on without you to ask, so each figure is one the equipment card gave or
  you read on its page (ORIGINAL PAGES), never one taken from the text alone.
  Advice no document gives is left out, or marked as yours when they asked for it.
  Names, dates and signatures are left to be filled in.
- A file they give as an example or a template is where the script starts, so that
  its look is kept.
- Nothing is ever written into the document library or over a file of the user's.
- A CHANGE to an attached file, one you made before included: a Word or Excel file as
  CHANGING AN ATTACHED FILE says. When its list cannot say the change (a new table,
  another layout, most of the text), and for a PowerPoint, a script opens the attached
  file and saves the changed one in "out" -- the file itself, not the script that once
  made it: the user may have worked on it since. A file that is not attached, ask for.
"""


def reports_path(name: str) -> str:
    """A free name in the reports folder, "<name>_<time>.<ext>"."""
    from report_helper import REPORTS_DIR
    stem, ext = os.path.splitext(os.path.basename(name))
    stem = f"{stem}_{datetime.datetime.now():%Y%m%d-%H%M}"
    path, n = os.path.join(str(REPORTS_DIR), stem + ext), 2
    while os.path.exists(path):
        path = os.path.join(str(REPORTS_DIR), f"{stem}-{n}{ext}")
        n += 1
    return path


def take(since: float) -> list[str]:
    """Copy the files made since then to the reports. Returns where they are."""
    folder = os.path.join(paths.DATABRAIN_WORK, "out")
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        return []
    made = []
    for name in names:
        src = os.path.join(folder, name)
        if (os.path.splitext(name)[1].lower() in _KINDS and os.path.isfile(src)
                and os.path.getmtime(src) >= since):
            dst = reports_path(name)
            shutil.copyfile(src, dst)
            made.append(dst)
    return made
