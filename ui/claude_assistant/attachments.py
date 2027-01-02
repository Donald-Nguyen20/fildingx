"""ui/claude_assistant/attachments.py — files the user hands Data Brain with a question.

The agent reads an attachment with Claude Code's Read tool, which takes a PDF,
a PNG/JPEG/GIF/WebP picture or a text file as it is. Everything else is turned
into one of those first, into paths.DATABRAIN_SCRATCH: Word, Excel and
PowerPoint into text, a TIFF or BMP scan into PNG pages -- and a long PDF gets
its text layer beside it, since reading one in parts needs a program Windows
seldom has (LONG_PDF). What the agent is
given is then a list of paths it can open, described in the prompt -- never the
file's content pasted in, which would spend the whole prompt on one workbook
before the question is even read.

Qt-free on purpose: paths in, descriptions out, so it can be exercised from a
plain script.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import time
from dataclasses import dataclass, field

import paths

MAX_FILES = 10
# Read reads these as they are.
PDF = (".pdf",)
PICTURES = (".png", ".jpg", ".jpeg", ".gif", ".webp")
TEXT = (".txt", ".csv", ".tsv", ".log", ".md", ".json", ".xml", ".ini", ".cfg",
        ".yaml", ".yml", ".htm", ".html", ".sql")
# Converted first.
SCANS = (".tif", ".tiff", ".bmp")
WORD = (".docx",)
EXCEL = (".xlsx", ".xlsm")
SLIDES = (".pptx",)
SUPPORTED = PDF + PICTURES + TEXT + SCANS + WORD + EXCEL + SLIDES

FILE_FILTER = (
    "Files Data Brain can read (%s);;All files (*)"
    % " ".join("*" + e for e in SUPPORTED))

# A workbook export can hold millions of cells. Read pages through a text file
# 2,000 lines at a time, so size is not a hard limit -- but past this the
# conversion itself takes long enough to look like a hang.
MAX_TEXT_CHARS = 5_000_000
MAX_SCAN_PAGES = 30
# Read takes a PDF whole, every page costing as much as a picture, or a range
# of at most 20 pages with `pages` -- which Claude Code renders with poppler's
# pdftoppm, and few Windows machines have it: without it `pages` simply fails.
# So a PDF longer than this also gets its text layer as a text file, page by
# page, which can be read cheaply and in parts on any machine.
LONG_PDF = 10
# A page with less text than this is a scan or a drawing: a page number and a
# stamp, no more.
_THIN_PAGE = 40
SCAN_LONG_SIDE = 2400
_STALE_AFTER = 24 * 3600


class AttachmentError(Exception):
    """A file that cannot be attached, with the reason worded for the user."""


@dataclass
class Attachment:
    source: str                      # what the user picked
    kind: str                        # "PDF", "picture", "Excel workbook", ...
    detail: str = ""                 # "34 pages", "3 sheets", ...
    read_paths: list = field(default_factory=list)   # what the agent opens

    @property
    def name(self) -> str:
        return os.path.basename(self.source)

    @property
    def converted(self) -> bool:
        return self.read_paths != [self.source]


def folder_for(source: str) -> str:
    """A scratch folder of its own for one source file's converted copies.

    Named after the path and its modification time, so attaching the same file
    twice reuses the copy, and an edited file gets a fresh one.
    """
    try:
        stamp = str(os.path.getmtime(source))
    except OSError:
        stamp = ""
    key = hashlib.sha1((os.path.abspath(source).lower() + stamp).encode()).hexdigest()[:12]
    folder = os.path.join(paths.DATABRAIN_SCRATCH, "attachments", key)
    os.makedirs(folder, exist_ok=True)
    return folder


def changed(att: Attachment) -> bool:
    """The file was saved again since it was attached, and its copy is old."""
    return (att.converted and os.path.isfile(att.source)
            and os.path.dirname(att.read_paths[-1]) != folder_for(att.source))


def pasted_picture_path() -> str:
    """Where a picture pasted into the chat is saved, to be attached like a file.

    Named by the time, which is what tells two screenshots apart on their chips.
    prune_scratch drops it after a day, like a converted copy.
    """
    folder = os.path.join(paths.DATABRAIN_SCRATCH, "attachments")
    os.makedirs(folder, exist_ok=True)
    stem = time.strftime("pasted_%Y%m%d_%H%M%S")
    path, n = os.path.join(folder, stem + ".png"), 1
    while os.path.exists(path):
        n += 1
        path = os.path.join(folder, "%s_%d.png" % (stem, n))
    return path


def prune_scratch() -> None:
    """Drop converted copies, pasted pictures, rendered pages, long prompts, the
    agent's scripts and the runs of the logic more than a day old."""
    for sub in ("attachments", "pages", "prompts", "work", "runs"):
        root = os.path.join(paths.DATABRAIN_SCRATCH, sub)
        if not os.path.isdir(root):
            continue
        cutoff = time.time() - _STALE_AFTER
        for name in os.listdir(root):
            path = os.path.join(root, name)
            try:
                if os.path.getmtime(path) >= cutoff:
                    continue
                if os.path.isdir(path):
                    shutil.rmtree(path, ignore_errors=True)
                else:
                    os.remove(path)
            except OSError:
                pass


def prepare(source: str) -> Attachment:
    """An Attachment for one file, converting it if Read cannot take it as is."""
    source = os.path.abspath(source)
    if not os.path.isfile(source):
        raise AttachmentError("Not a file: %s" % source)
    ext = os.path.splitext(source)[1].lower()
    if ext in (".doc", ".xls", ".ppt"):
        raise AttachmentError(
            "%s is an old binary Office file. Save it as %sx and attach that."
            % (os.path.basename(source), ext))
    if ext not in SUPPORTED:
        raise AttachmentError(
            "%s: Data Brain cannot read %s files." % (os.path.basename(source), ext or "extension-less"))

    if ext in PDF:
        return _prepare_pdf(source)
    if ext in PICTURES:
        return Attachment(source, "picture", "", [source])
    if ext in TEXT:
        return Attachment(source, "text", _size(source), [source])
    if ext in SCANS:
        pages = _scan_to_png(source)
        detail = "%d page%s" % (len(pages), "" if len(pages) == 1 else "s")
        return Attachment(source, "scan, as PNG", detail, pages)
    if ext in WORD:
        out, detail = _word_to_text(source)
        return Attachment(source, "Word document, as text", detail, [out])
    if ext in EXCEL:
        out, detail = _excel_to_text(source)
        return Attachment(source, "Excel workbook, as text", detail, [out])
    out, detail = _slides_to_text(source)
    return Attachment(source, "PowerPoint, as text", detail, [out])


def _size(path: str) -> str:
    n = os.path.getsize(path)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return ("%d %s" if unit == "B" else "%.1f %s") % (n, unit)
        n /= 1024
    return ""


def _prepare_pdf(source: str) -> Attachment:
    try:
        import fitz
        with fitz.open(source) as pdf:
            n = len(pdf)
            # Blank lines dropped: a form's empty cells come out as dozens.
            texts = (["\n".join(ln.rstrip() for ln in page.get_text().splitlines()
                                if ln.strip()) for page in pdf]
                     if n > LONG_PDF else [])
    except Exception:
        return Attachment(source, "PDF", _size(source), [source])
    detail = "%d page%s" % (n, "" if n == 1 else "s")
    thin = [i for i, t in enumerate(texts, 1) if len(t) < _THIN_PAGE]
    if not texts or len(thin) == len(texts):        # short, or a scan throughout
        return Attachment(source, "PDF", detail, [source])
    parts = []
    for i, text in enumerate(texts, 1):
        head = ("=== page %d (little or no text: a scan or a drawing -- look at "
                "the page itself) ===" % i if i in thin else "=== page %d ===" % i)
        parts.append(head + ("\n" + text if text else ""))
    detail += ", with its text layer page by page"
    if thin:
        detail += " (%d page%s without text)" % (len(thin), "" if len(thin) == 1 else "s")
    return Attachment(source, "PDF", detail, [source, _write_text(source, "\n\n".join(parts))])


def _scan_to_png(source: str) -> list:
    from PIL import Image
    folder = folder_for(source)
    stem = os.path.splitext(os.path.basename(source))[0]
    out = []
    try:
        with Image.open(source) as img:
            frames = min(getattr(img, "n_frames", 1) or 1, MAX_SCAN_PAGES)
            for i in range(frames):
                img.seek(i)
                page = img.convert("RGB")
                side = max(page.size)
                if side > SCAN_LONG_SIDE:
                    fit = SCAN_LONG_SIDE / side
                    page = page.resize((max(1, int(page.width * fit)),
                                        max(1, int(page.height * fit))),
                                       Image.Resampling.LANCZOS)
                path = os.path.join(folder, "%s_p%d.png" % (stem, i + 1))
                page.save(path, "PNG")
                out.append(path)
    except Exception as e:
        raise AttachmentError("Could not read %s: %s" % (os.path.basename(source), e))
    if not out:
        raise AttachmentError("%s holds no image." % os.path.basename(source))
    return out


def _write_text(source: str, text: str) -> str:
    if len(text) > MAX_TEXT_CHARS:
        text = (text[:MAX_TEXT_CHARS]
                + "\n\n[... cut here: the rest of this file is longer than %s "
                  "characters and was not converted]" % f"{MAX_TEXT_CHARS:,}")
    path = os.path.join(folder_for(source), os.path.basename(source) + ".txt")
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


def _word_to_text(source: str) -> tuple[str, str]:
    """Paragraphs and tables in the order they stand in the document."""
    try:
        from docx import Document
        from docx.table import Table
        from docx.text.paragraph import Paragraph
        doc = Document(source)
        lines: list[str] = []
        paras = tables = 0
        for child in doc.element.body.iterchildren():
            tag = child.tag.rsplit("}", 1)[-1]
            if tag == "p":
                text = Paragraph(child, doc).text
                if text.strip():
                    paras += 1
                    lines.append(text)
            elif tag == "tbl":
                tables += 1
                lines.append("")
                for row in Table(child, doc).rows:
                    lines.append(" | ".join(c.text.strip().replace("\n", " ")
                                            for c in row.cells))
                lines.append("")
    except Exception as e:
        raise AttachmentError("Could not read %s: %s" % (os.path.basename(source), e))
    detail = "%d paragraph%s" % (paras, "" if paras == 1 else "s")
    if tables:
        detail += ", %d table%s" % (tables, "" if tables == 1 else "s")
    return _write_text(source, "\n".join(lines)), detail


def _excel_to_text(source: str) -> tuple[str, str]:
    """Each sheet as tab-separated rows, columns kept in place.

    Empty cells stay as empty fields, unlike the indexer's reading: a reader
    that drops them shifts every value after a gap into the wrong column, and a
    trend sheet with a missing sample then reads as a different tag's value.
    """
    try:
        from openpyxl import load_workbook
        wb = load_workbook(source, read_only=True, data_only=True)
        lines: list[str] = []
        sheets = 0
        for ws in wb.worksheets:
            sheets += 1
            lines.append("## Sheet: %s" % ws.title)
            for row in ws.iter_rows(values_only=True):
                cells = ["" if v is None else str(v).replace("\t", " ").replace("\n", " ")
                         for v in row]
                while cells and not cells[-1]:
                    cells.pop()
                if cells:
                    lines.append("\t".join(cells))
            lines.append("")
        wb.close()
    except Exception as e:
        raise AttachmentError("Could not read %s: %s" % (os.path.basename(source), e))
    return (_write_text(source, "\n".join(lines)),
            "%d sheet%s" % (sheets, "" if sheets == 1 else "s"))


def _slides_to_text(source: str) -> tuple[str, str]:
    try:
        from pptx import Presentation
        prs = Presentation(source)
        lines: list[str] = []
        count = 0
        for no, slide in enumerate(prs.slides, 1):
            count += 1
            lines.append("## Slide %d" % no)
            for shape in slide.shapes:
                text = getattr(shape, "text", "") or ""
                if text.strip():
                    lines.append(text)
            lines.append("")
    except ImportError:
        raise AttachmentError("PowerPoint files need python-pptx, which is not "
                              "installed. Save the slides as PDF and attach that.")
    except Exception as e:
        raise AttachmentError("Could not read %s: %s" % (os.path.basename(source), e))
    return (_write_text(source, "\n".join(lines)),
            "%d slide%s" % (count, "" if count == 1 else "s"))


def read_paths(items: list[Attachment]) -> list[str]:
    return [p for a in items for p in a.read_paths]


def prompt_block(items: list[Attachment], zoom: bool = False,
                 given: set[str] | frozenset[str] = frozenset(), scripts: bool = False,
                 made: set[str] | frozenset[str] = frozenset()) -> str:
    """What the agent is told about the attachments, appended to the question.

    given -- the sources already handed over earlier in this conversation: the
    agent may still hold what it read there, and need not read it again.

    zoom -- the agent has Bash, so it can run page_image.py on an attachment to
    see a page larger or in pieces. Without that command it read a drawing whole,
    where the print is lost, and then wrote render scripts of its own, a turn
    each, until the question ran out of turns.

    scripts -- it may also write a script to make a file (new_files.py), which
    opens the Office file itself, not the text made from it.

    made -- the sources Data Brain made itself, attached for changes to them: an
    answer that cited one would be quoting an earlier answer.
    """
    if not items:
        return ""
    lines = ["", "", "ATTACHED FILES",
             "The user attached these files to this question. Open them with the "
             "Read tool, at the paths given."]
    for i, a in enumerate(items, 1):
        what = a.kind + (", " + a.detail if a.detail else "")
        if not a.converted:
            lines.append('  %d. "%s"  (%s)' % (i, a.source, what))
            continue
        # The PDF itself stays readable beside its text, so its path is given;
        # and page_image works on a TIFF itself, at its own resolution -- the
        # PNG pages are cut down to 2400 px -- so with zoom it needs the path.
        ext = _ext(a.source)
        shown = ('"%s"' % a.source if ext in PDF or (zoom and ext in SCANS)
                 else a.name)
        lines.append('  %d. %s  (%s) -- read it at:' % (i, shown, what))
        lines += ['       "%s"' % p for p in a.read_paths]
        if scripts and ext in WORD + EXCEL + SLIDES:
            lines.append('       (for a script, the file itself: "%s")' % a.source)
    before = [i for i, a in enumerate(items, 1) if a.source in given]
    if before:
        lines.append(
            "- %s also attached to an earlier question of this conversation: open it "
            "again only for what you have not read yet."
            % ("These were" if len(before) == len(items) > 1
               else "This one was" if len(items) == 1
               else "Number " + ", ".join(map(str, before)) + (
                   " was" if len(before) == 1 else " were")))
    own = [str(i) for i, a in enumerate(items, 1) if a.source in made]
    if own:
        lines.append(
            "- Number %s %s made in this conversation, and stays attached for the changes "
            "the user may ask for. It is not a source: never answer from it or cite it."
            % (", ".join(own), "was" if len(own) == 1 else "were"))
    pdfs = [a for a in items if _ext(a.source) in PDF]
    if pdfs and shutil.which("pdftoppm"):
        lines.append(
            "- A PDF of more than 10 pages must be read with `pages`, at most 20 "
            "pages per call. Read the pages the question needs, not the whole file.")
    elif pdfs:
        lines.append(
            "- Read takes a PDF whole. Do not pass `pages`: it needs pdftoppm, "
            "which this machine does not have, and fails. Every page of a whole "
            "PDF costs as much as a picture.")
    if any(a.converted for a in pdfs):
        lines.append(
            "- A long PDF also comes as its text layer, page by page (=== page N "
            "===): read that first, and look at a page itself only where its text "
            "falls short -- %s." % ("with the page_image command below" if zoom
                                   else "by reading the PDF"))
    lines += [
        "- A long text file is read 2,000 lines at a time with `offset`.",
        "- When the question is about these files, answer from them first and "
        "name the file -- and the page, for a PDF -- each fact comes from. The "
        "document DB is still there for whatever the files leave open.",
    ]
    if zoom and any(_ext(a.source) in PDF + PICTURES + SCANS for a in items):
        lines += [
            "- To look closer at a page of an attached PDF or picture -- a drawing "
            "above all -- run:",
            '    %s --file "<attached file>" <page> [tile]' % paths.page_image_cmd(),
            '  It prints JSON whose "image" is a PNG: open that with Read. This '
            "command is allowed beside the query commands. Look at the whole page "
            "first; if its print is too small, a tile cuts it into pieces: 2x2:1 "
            "to 2x2:4, or 3x3:1 to 3x3:9, left to right, top to bottom. A picture "
            "counts as page 1, and a TIFF's pages are its frames: give the TIFF "
            "itself, not its PNG pages. Do not write scripts of your own to "
            "render pages.",
        ]
    return "\n".join(lines)


def _ext(path: str) -> str:
    return os.path.splitext(path)[1].lower()
