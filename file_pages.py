"""file_pages.py -- what a file the agent made looks like, as pictures it can look at.

A script lays out a slide or a page blind: the text runs out of its box, a
heading wraps in a narrow column, half a slide stays empty, and nothing says so.
This has the program that will show the file draw it -- Word, Excel or
PowerPoint, in an instance of its own -- and hands the agent the pages to look
at before the user does. For a workbook it also names the cells whose formula
gives an error, which only Excel can tell.

Usage:
    python file_pages.py "<file in the work folder>"

Prints one JSON object: {"pictures": [{"image": "<png>", "pages": "1-4"}, ..],
"pages": ..}. Failures are {"error": ...} with a non-zero exit, as the other
helpers do.

Only files in paths.DATABRAIN_WORK, where work_script.py puts them, and only to
look: they are opened read-only, with macros and links off. A Word or Excel the
user has open is another instance and is not touched. PowerPoint has only ever
one, so with theirs open the file is drawn in it, without a window.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from paths import DATABRAIN_SCRATCH, DATABRAIN_WORK          # noqa: E402

PROGRAMS = {".docx": ("Word", "WINWORD.EXE"), ".xlsx": ("Excel", "EXCEL.EXE"),
            ".pptx": ("PowerPoint", "POWERPNT.EXE")}
AS_IS = (".pdf", ".svg", ".png", ".jpg", ".jpeg")
MAX_PAGES = 16
# Pages are put together, two across, each this wide: print stays readable and a
# set of slides takes one look, not twelve.
PAGE_WIDTH = 780
GAP = 10
# Under the two minutes the agent's shell waits. An Office program stops for a
# question nobody sees when something is wrong with it or its licence.
PATIENCE = 90


class Failure(Exception):
    """A reason to give the agent instead of pictures."""


def _running(exe: str) -> set[int]:
    out = subprocess.run(["tasklist", "/fi", f"imagename eq {exe}", "/fo", "csv", "/nh"],
                         capture_output=True, text=True, errors="replace",
                         creationflags=subprocess.CREATE_NO_WINDOW).stdout
    return {int(row[1]) for row in csv.reader(io.StringIO(out))
            if len(row) > 1 and row[0].lower() == exe.lower() and row[1].isdigit()}


def _watch(program: str, started: set[int]) -> None:
    """End this helper, and the instance it started, when that does not answer."""
    time.sleep(PATIENCE)
    if len(started) == 1:
        subprocess.run(["taskkill", "/f", "/pid", str(next(iter(started)))],
                       capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
    print(json.dumps({"error": f"{program} did not answer in {PATIENCE} s. Say that you "
                               "have not seen the pages."}), flush=True)
    os._exit(1)


def _to_pdf(path: str, pdf: str) -> dict:
    """Have the file's own program print it to a PDF. Returns what else it says."""
    import win32com.client
    program, exe = PROGRAMS[os.path.splitext(path)[1].lower()]
    before, started = _running(exe), set()
    threading.Thread(target=_watch, args=(program, started), daemon=True).start()
    try:
        app = win32com.client.DispatchEx(program + ".Application")
    except Exception as exc:
        raise Failure(f"{program} cannot be started on this PC, so the pages cannot be "
                      f"shown ({exc}). Say that you have not seen them.") from exc
    started |= _running(exe) - before
    said: dict = {}
    try:
        try:
            app.AutomationSecurity = 3                      # macros off
        except Exception:                                   # noqa: BLE001 -- not every version
            pass
        if program == "Word":
            app.DisplayAlerts = 0
            doc = app.Documents.Open(path, False, True, False)
            doc.ExportAsFixedFormat(pdf, 17)
            doc.Close(False)
        elif program == "Excel":
            app.DisplayAlerts = False
            book = app.Workbooks.Open(path, 0, True)
            app.CalculateFull()
            wrong = _wrong_cells(book)
            if wrong:
                said["cells_with_errors"] = wrong
            book.ExportAsFixedFormat(0, pdf)
            book.Close(False)
        else:
            deck = app.Presentations.Open(path, True, False, False)
            deck.SaveAs(pdf, 32)
            deck.Close()
    finally:
        if started:                                         # never one of the user's
            try:
                app.Quit()
            except Exception:                               # noqa: BLE001
                pass
    return said


def _wrong_cells(book) -> list[str]:
    """The cells that show #REF!, #NAME? and the like, once worked out."""
    out: list[str] = []
    for sheet in book.Worksheets:
        try:
            cells = sheet.UsedRange.SpecialCells(-4123, 16)     # formulas, errors
        except Exception:                                       # noqa: BLE001 -- none
            continue
        for cell in cells:
            out.append(f"{sheet.Name}!{cell.Address.replace('$', '')} {cell.Text}")
            if len(out) >= 20:
                return out
    return out


def _pages(path: str) -> tuple[list, int]:
    """Its first pages as pictures PAGE_WIDTH wide, and how many it has."""
    import fitz
    from PIL import Image
    out = []
    with fitz.open(path) as doc:
        for page in list(doc.pages(0, min(len(doc), MAX_PAGES))):
            scale = PAGE_WIDTH / max(page.rect.width, 1)
            pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
            out.append(Image.frombytes("RGB", (pix.width, pix.height), pix.samples))
        return out, len(doc)


def _sheets(pages: list, stem: str) -> list[dict]:
    """The pages side by side: four to a picture lying, two standing, one alone."""
    from PIL import Image
    each = 4 if all(p.width > p.height for p in pages) else 2
    out = []
    for at in range(0, len(pages), each):
        group = pages[at:at + each]
        across = min(2, len(group))
        rows = [group[i:i + across] for i in range(0, len(group), across)]
        heights = [max(p.height for p in row) for row in rows]
        sheet = Image.new("RGB", (across * (PAGE_WIDTH + GAP) + GAP,
                                  sum(heights) + GAP * (len(rows) + 1)), "#9ca3af")
        y = GAP
        for row, height in zip(rows, heights):
            for i, page in enumerate(row):
                sheet.paste(page, (GAP + i * (PAGE_WIDTH + GAP), y))
            y += height + GAP
        image = f"{stem}_{at + 1}.png"
        sheet.save(image)
        last = at + len(group)
        out.append({"image": image, "pages": str(last) if len(group) == 1 else f"{at + 1}-{last}"})
    return out


def look(path: str) -> dict:
    path = os.path.realpath(path)
    root = os.path.realpath(DATABRAIN_WORK)
    ext = os.path.splitext(path)[1].lower()
    if not os.path.normcase(path).startswith(os.path.normcase(root) + os.sep):
        raise Failure(f"Only a file made in {DATABRAIN_WORK} is shown here.")
    if not os.path.isfile(path):
        raise Failure(f"There is no such file: {path}")
    if ext not in PROGRAMS and ext not in AS_IS:
        raise Failure(f"A {ext or 'file without an extension'} has no pages to show. Shown are "
                      + ", ".join([*PROGRAMS, *AS_IS]))
    key = hashlib.sha1(f"{path.lower()}{os.path.getmtime(path)}".encode()).hexdigest()[:10]
    folder = os.path.join(DATABRAIN_SCRATCH, "pages")
    os.makedirs(folder, exist_ok=True)
    stem = os.path.join(folder, f"made_{key}")
    said: dict = {}
    if ext in PROGRAMS:
        pdf = stem + ".pdf"
        said = _to_pdf(path, pdf)
        path = pdf
    pages, count = _pages(path)
    if not pages:
        raise Failure("The file has no pages.")
    out = {"pictures": _sheets(pages, stem), "pages": count, **said}
    if count > len(pages):
        out["note"] = f"Only the first {len(pages)} of {count} pages are shown."
    return out


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        if len(sys.argv) != 2:
            raise Failure('Usage: file_pages.py "<file in the work folder>"')
        out = look(sys.argv[1])
    except Failure as exc:
        out = {"error": str(exc)}
    except Exception as exc:                                # noqa: BLE001 -- told, not raised
        out = {"error": f"{type(exc).__name__}: {exc}"}
    print(json.dumps(out, ensure_ascii=False, indent=1), flush=True)
    sys.exit(1 if "error" in out else 0)


if __name__ == "__main__":
    main()
